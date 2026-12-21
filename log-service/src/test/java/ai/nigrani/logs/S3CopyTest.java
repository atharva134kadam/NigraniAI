package ai.nigrani.logs;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class S3CopyTest {

    /** AWS's own worked example for Signature Version 4 on S3 ("GET Object"). */
    @Test
    void signatureMatchesTheAwsExample() {
        Map<String, String> h = new TreeMap<>();
        h.put("host", "examplebucket.s3.amazonaws.com");
        h.put("range", "bytes=0-9");
        h.put("x-amz-content-sha256", S3Copy.EMPTY_SHA256);
        h.put("x-amz-date", "20130524T000000Z");
        String auth = S3Copy.authorization("GET", "/test.txt", h, S3Copy.EMPTY_SHA256,
                "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1");
        assertEquals("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request,"
                + "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date,"
                + "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41", auth);
    }

    @Test
    void keysAreEncodedSegmentBySegment() {
        assertEquals("nigrani-archive/shop/2026/01/2026-01-02_x.ndjson.gz", S3Copy.encodePath("nigrani-archive/shop/2026/01/2026-01-02_x.ndjson.gz"));
        assertEquals("a%20b/c%2Bd", S3Copy.encodePath("a b/c+d"));
    }

    @Test
    void offWithoutABucket() {
        assertNull(S3Copy.fromEnv(Map.of()));
        assertThrows(IllegalArgumentException.class, () -> S3Copy.fromEnv(Map.of("NIGRANI_ARCHIVE_S3_BUCKET", "b-ok")));
        assertThrows(IllegalArgumentException.class, () -> S3Copy.fromEnv(Map.of("NIGRANI_ARCHIVE_S3_BUCKET", "Bad_Name",
                "AWS_ACCESS_KEY_ID", "k", "AWS_SECRET_ACCESS_KEY", "s")));
    }

    // ------------------------------------------------------------- a tiny stand-in for S3

    HttpServer server;
    final Map<String, byte[]> objects = new ConcurrentHashMap<>();
    final Map<String, String> lastHeaders = new ConcurrentHashMap<>();
    volatile int failWith;

    @BeforeEach
    void start() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", ex -> {
            String path = ex.getRequestURI().getRawPath();
            ex.getRequestHeaders().forEach((k, v) -> lastHeaders.put(k.toLowerCase(), v.get(0)));
            if (failWith != 0) {
                ex.sendResponseHeaders(failWith, -1);
            } else if (ex.getRequestMethod().equals("PUT")) {
                byte[] body = ex.getRequestBody().readAllBytes();
                String md5;
                try {
                    md5 = Base64.getEncoder().encodeToString(MessageDigest.getInstance("MD5").digest(body));
                } catch (Exception e) {
                    throw new IOException(e);
                }
                if (!md5.equals(ex.getRequestHeaders().getFirst("Content-MD5"))) {
                    ex.sendResponseHeaders(400, -1);
                } else {
                    objects.put(path, body);
                    ex.sendResponseHeaders(200, -1);
                }
            } else if (ex.getRequestMethod().equals("DELETE")) {
                objects.remove(path);
                ex.sendResponseHeaders(204, -1);
            } else if (ex.getRequestMethod().equals("HEAD")) {
                byte[] b = objects.get(path);
                if (b == null) ex.sendResponseHeaders(404, -1);
                else {
                    ex.getResponseHeaders().add("Content-Length", Integer.toString(b.length));
                    ex.sendResponseHeaders(200, -1);
                }
            } else {
                ex.sendResponseHeaders(405, -1);
            }
            ex.close();
        });
        server.start();
    }

    @AfterEach
    void stop() {
        server.stop(0);
    }

    S3Copy s3() {
        return new S3Copy("test-bucket", "ap-south-1", "arch", null, "http://127.0.0.1:" + server.getAddress().getPort(),
                "AKIDTEST", "secret", null);
    }

    @Test
    void putSendsTheFileSignedEncryptedAndChecked(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("a.ndjson.gz");
        Files.write(f, "hello archive\n".getBytes());
        S3Copy s3 = s3();
        String key = s3.key("shop/2026/01/a.ndjson.gz");
        assertEquals("arch/shop/2026/01/a.ndjson.gz", key);
        s3.put(key, f);
        assertArrayEquals(Files.readAllBytes(f), objects.get("/test-bucket/arch/shop/2026/01/a.ndjson.gz"));
        assertEquals("AES256", lastHeaders.get("x-amz-server-side-encryption"));
        assertEquals("STANDARD_IA", lastHeaders.get("x-amz-storage-class"));
        assertTrue(lastHeaders.get("authorization").startsWith("AWS4-HMAC-SHA256 Credential=AKIDTEST/"));
        assertTrue(lastHeaders.get("authorization").contains("/ap-south-1/s3/aws4_request"));
        assertEquals(14, s3.size(key));
        s3.delete(key);
        assertEquals(-1, s3.size(key));
    }

    @Test
    void aRefusalIsAnError(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("a");
        Files.writeString(f, "x");
        failWith = 403;
        IOException e = assertThrows(IOException.class, () -> s3().put("k", f));
        assertTrue(e.getMessage().contains("403"));
    }
}
