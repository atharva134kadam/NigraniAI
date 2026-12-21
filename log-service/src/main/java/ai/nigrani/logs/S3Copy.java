package ai.nigrani.logs;

import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.InvalidKeyException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Base64;
import java.util.HexFormat;
import java.util.Map;
import java.util.TreeMap;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * A second copy of the archive files in Amazon S3 (or anything that speaks S3, such as MinIO). Plain HTTPS with
 * AWS Signature Version 4; no AWS library. Every upload sends the file's MD5, so S3 refuses a file that arrived
 * damaged, and is stored encrypted (SSE-S3).
 * <p>Settings (environment): NIGRANI_ARCHIVE_S3_BUCKET (turns it on), NIGRANI_ARCHIVE_S3_REGION (default
 * ap-south-1), NIGRANI_ARCHIVE_S3_PREFIX (default "nigrani-archive/"), NIGRANI_ARCHIVE_S3_STORAGE_CLASS (default
 * STANDARD_IA), NIGRANI_ARCHIVE_S3_ENDPOINT (only for an S3-compatible store; path-style), and the usual
 * AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (/ AWS_SESSION_TOKEN).
 */
public final class S3Copy {

    private static final DateTimeFormatter AMZ_DATE = DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'").withZone(ZoneOffset.UTC);
    static final String EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

    private final String bucket, region, prefix, storageClass, endpoint, accessKey, secretKey, sessionToken;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(15)).build();

    public S3Copy(String bucket, String region, String prefix, String storageClass, String endpoint,
                  String accessKey, String secretKey, String sessionToken) {
        if (bucket == null || !bucket.matches("[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")) throw new IllegalArgumentException("NIGRANI_ARCHIVE_S3_BUCKET is not a valid bucket name");
        if (accessKey == null || accessKey.isBlank() || secretKey == null || secretKey.isBlank()) {
            throw new IllegalArgumentException("the S3 copy needs AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY");
        }
        this.bucket = bucket;
        this.region = region == null || region.isBlank() ? "ap-south-1" : region;
        String p = prefix == null ? "nigrani-archive/" : prefix;
        this.prefix = p.isEmpty() || p.endsWith("/") ? p : p + "/";
        this.storageClass = storageClass == null || storageClass.isBlank() ? "STANDARD_IA" : storageClass;
        this.endpoint = endpoint == null || endpoint.isBlank() ? null : endpoint.replaceAll("/+$", "");
        this.accessKey = accessKey;
        this.secretKey = secretKey;
        this.sessionToken = sessionToken == null || sessionToken.isBlank() ? null : sessionToken;
    }

    /** From the environment, or null when NIGRANI_ARCHIVE_S3_BUCKET is not set (the archive stays local only). */
    public static S3Copy fromEnv(Map<String, String> env) {
        String bucket = env.get("NIGRANI_ARCHIVE_S3_BUCKET");
        if (bucket == null || bucket.isBlank()) return null;
        return new S3Copy(bucket.trim(), env.get("NIGRANI_ARCHIVE_S3_REGION"), env.getOrDefault("NIGRANI_ARCHIVE_S3_PREFIX", "nigrani-archive/"),
                env.get("NIGRANI_ARCHIVE_S3_STORAGE_CLASS"), env.get("NIGRANI_ARCHIVE_S3_ENDPOINT"),
                env.get("AWS_ACCESS_KEY_ID"), env.get("AWS_SECRET_ACCESS_KEY"), env.get("AWS_SESSION_TOKEN"));
    }

    /** "s3://bucket/prefix", for messages. */
    public String where() {
        return "s3://" + bucket + "/" + prefix;
    }

    public String key(String relativePath) {
        return prefix + relativePath.replace('\\', '/');
    }

    /** Upload a file; S3 checks its MD5. Throws if S3 didn't confirm it whole. */
    public void put(String key, Path file) throws IOException {
        byte[][] h = hashes(file);
        String sha = HexFormat.of().formatHex(h[0]), md5 = Base64.getEncoder().encodeToString(h[1]);
        Map<String, String> headers = new TreeMap<>();
        headers.put("content-md5", md5);
        headers.put("x-amz-server-side-encryption", "AES256");
        headers.put("x-amz-storage-class", storageClass);
        HttpResponse<String> r = send("PUT", key, headers, sha, HttpRequest.BodyPublishers.ofFile(file));
        if (r.statusCode() != 200) throw new IOException("S3 refused " + key + ": HTTP " + r.statusCode() + " " + cut(r.body()));
        String etag = r.headers().firstValue("ETag").orElse("").replace("\"", "");
        if (!etag.isEmpty() && etag.length() == 32 && !etag.equalsIgnoreCase(HexFormat.of().formatHex(h[1]))) {
            throw new IOException("S3 stored " + key + " with a different checksum (" + etag + ")");
        }
    }

    /** Delete an object (fine if it isn't there). */
    public void delete(String key) throws IOException {
        HttpResponse<String> r = send("DELETE", key, new TreeMap<>(), EMPTY_SHA256, HttpRequest.BodyPublishers.noBody());
        if (r.statusCode() != 204 && r.statusCode() != 200 && r.statusCode() != 404) {
            throw new IOException("S3 refused to delete " + key + ": HTTP " + r.statusCode() + " " + cut(r.body()));
        }
    }

    /** The object's size, or -1 if it isn't there. */
    public long size(String key) throws IOException {
        HttpResponse<String> r = send("HEAD", key, new TreeMap<>(), EMPTY_SHA256, HttpRequest.BodyPublishers.noBody());
        if (r.statusCode() == 404) return -1;
        if (r.statusCode() != 200) throw new IOException("S3: HEAD " + key + ": HTTP " + r.statusCode());
        return r.headers().firstValueAsLong("Content-Length").orElse(-1);
    }

    private HttpResponse<String> send(String method, String key, Map<String, String> headers, String payloadSha,
                                      HttpRequest.BodyPublisher body) throws IOException {
        URI uri = uri(key);
        Map<String, String> h = new TreeMap<>(headers);
        h.put("host", uri.getPort() > 0 ? uri.getHost() + ":" + uri.getPort() : uri.getHost());
        h.put("x-amz-content-sha256", payloadSha);
        h.put("x-amz-date", AMZ_DATE.format(Instant.now()));
        if (sessionToken != null) h.put("x-amz-security-token", sessionToken);
        String auth = authorization(method, uri.getRawPath(), h, payloadSha, accessKey, secretKey, region);
        HttpRequest.Builder b = HttpRequest.newBuilder(uri).timeout(Duration.ofMinutes(10)).method(method, body).header("Authorization", auth);
        h.forEach((k, v) -> {
            if (!k.equals("host")) b.header(k, v);                    // HttpClient sets Host from the address
        });
        try {
            return http.send(b.build(), HttpResponse.BodyHandlers.ofString());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted", e);
        }
    }

    private URI uri(String key) {
        String path = encodePath(key);
        return URI.create(endpoint != null
                ? endpoint + "/" + bucket + "/" + path
                : "https://" + bucket + ".s3." + region + ".amazonaws.com/" + path);
    }

    // ---------------------------------------------------------------- Signature Version 4

    /**
     * The Authorization header for one request. {@code headers}: lower-case names → values, all of them signed
     * (they must include host, x-amz-content-sha256 and x-amz-date). No query string is used.
     */
    static String authorization(String method, String rawPath, Map<String, String> headers, String payloadSha,
                                String accessKey, String secretKey, String region) {
        Map<String, String> h = new TreeMap<>();
        headers.forEach((k, v) -> h.put(k.toLowerCase(java.util.Locale.ROOT), v.trim().replaceAll(" +", " ")));
        StringBuilder canonHeaders = new StringBuilder();
        h.forEach((k, v) -> canonHeaders.append(k).append(':').append(v).append('\n'));
        String signed = String.join(";", h.keySet());
        String canonical = method + "\n" + (rawPath.isEmpty() ? "/" : rawPath) + "\n\n" + canonHeaders + "\n" + signed + "\n" + payloadSha;
        String amzDate = h.get("x-amz-date");
        String day = amzDate.substring(0, 8);
        String scope = day + "/" + region + "/s3/aws4_request";
        String toSign = "AWS4-HMAC-SHA256\n" + amzDate + "\n" + scope + "\n" + hex(sha256(canonical.getBytes(StandardCharsets.UTF_8)));
        byte[] k = hmac(("AWS4" + secretKey).getBytes(StandardCharsets.UTF_8), day);
        k = hmac(k, region);
        k = hmac(k, "s3");
        k = hmac(k, "aws4_request");
        String sig = hex(hmac(k, toSign));
        return "AWS4-HMAC-SHA256 Credential=" + accessKey + "/" + scope + ",SignedHeaders=" + signed + ",Signature=" + sig;
    }

    /** Each path segment URI-encoded the way S3 wants (unreserved characters kept, '/' between segments). */
    static String encodePath(String key) {
        StringBuilder out = new StringBuilder();
        for (byte b : key.getBytes(StandardCharsets.UTF_8)) {
            int c = b & 0xff;
            if (c >= 'A' && c <= 'Z' || c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c == '-' || c == '_' || c == '.' || c == '~' || c == '/') {
                out.append((char) c);
            } else {
                out.append('%').append(String.format("%02X", c));
            }
        }
        return out.toString();
    }

    /** SHA-256 and MD5 of a file, read once. */
    private static byte[][] hashes(Path file) throws IOException {
        try {
            MessageDigest sha = MessageDigest.getInstance("SHA-256"), md5 = MessageDigest.getInstance("MD5");
            byte[] buf = new byte[1 << 16];
            try (InputStream in = Files.newInputStream(file)) {
                int n;
                while ((n = in.read(buf)) > 0) {
                    sha.update(buf, 0, n);
                    md5.update(buf, 0, n);
                }
            }
            return new byte[][]{sha.digest(), md5.digest()};
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static byte[] sha256(byte[] b) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(b);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static byte[] hmac(byte[] key, String data) {
        try {
            Mac m = Mac.getInstance("HmacSHA256");
            m.init(new SecretKeySpec(key, "HmacSHA256"));
            return m.doFinal(data.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException | InvalidKeyException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String hex(byte[] b) {
        return HexFormat.of().formatHex(b);
    }

    private static String cut(String s) {
        return s == null ? "" : s.length() > 300 ? s.substring(0, 300) : s;
    }
}
