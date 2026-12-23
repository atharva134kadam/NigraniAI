package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.Optional;

/**
 * The clients allowed to send logs (config/clients.json):
 * <pre>
 * { "clients": [ { "client_id": "shopsmart", "key_sha256": "…", "rate_limit_per_sec": 2000,
 *                  "mapping_file": "mappings/shopsmart.json",
 *                  "supabase": { "project_ref": "abcd…", "token_env": "NIGRANI_SUPABASE_TOKEN_SHOPSMART",
 *                                "logs": ["api", "auth", "postgres"], "every_seconds": 60, "backfill_hours": 1 } } ] }
 * </pre>
 * The optional "supabase" block makes the log service fetch that project's logs itself (SupabasePuller). The
 * access token is read from the named environment variable, never from this file.
 * "enabled": false switches a client off: its key is refused, but its entry, mapping and stored logs stay
 * (AdminApi's disable). "key_hint" and "key_created_at" are written by ClientStore; they are not secret.
 * Only the SHA-256 of each key is stored, so the file never holds a usable key. Keys are compared in
 * constant time, against every client, so timing reveals nothing.
 */
public final class ClientRegistry {

    public static final class Client {
        public final String id;
        final byte[] keyHash;
        public final LogMapper mapper;
        /** Where to fetch this client's Supabase logs, or null. */
        public final SupabasePuller.Settings supabase;
        /** False when the client was switched off: its key is refused. */
        public final boolean enabled;
        private final double ratePerSec;
        private double tokens;
        private long lastNanos = System.nanoTime();

        Client(String id, byte[] keyHash, int ratePerSec, LogMapper mapper) {
            this(id, keyHash, ratePerSec, mapper, null, true);
        }

        Client(String id, byte[] keyHash, int ratePerSec, LogMapper mapper, SupabasePuller.Settings supabase) {
            this(id, keyHash, ratePerSec, mapper, supabase, true);
        }

        Client(String id, byte[] keyHash, int ratePerSec, LogMapper mapper, SupabasePuller.Settings supabase, boolean enabled) {
            this.id = id;
            this.enabled = enabled;
            this.supabase = supabase;
            this.keyHash = keyHash;
            this.ratePerSec = ratePerSec;
            this.tokens = ratePerSec * 2.0;
            this.mapper = mapper;
        }

        /** Token bucket: up to 2 seconds' worth in one burst, refilled at rate_limit_per_sec lines a second. */
        public synchronized boolean tryAcquire(int lines) {
            long now = System.nanoTime();
            tokens = Math.min(ratePerSec * 2.0, tokens + (now - lastNanos) / 1e9 * ratePerSec);
            lastNanos = now;
            if (tokens < Math.min(lines, ratePerSec * 2.0)) return false;
            tokens -= lines;
            return true;
        }
    }

    private final List<Client> clients;

    ClientRegistry(List<Client> clients) {
        this.clients = List.copyOf(clients);
    }

    /** Client ids: lowercase letters, digits, - and _, starting with a letter or digit. */
    public static final String ID_PATTERN = "[a-z0-9][a-z0-9_-]{0,62}";

    public static ClientRegistry load(Path file) throws IOException {
        return load(file, false);
    }

    /**
     * Read clients.json. With {@code allowEmpty} (the admin API is on, so clients can be added while running) a
     * missing file or an empty list gives a registry with no clients instead of an error.
     */
    public static ClientRegistry load(Path file, boolean allowEmpty) throws IOException {
        if (allowEmpty && !Files.exists(file)) return new ClientRegistry(List.of());
        if (!Files.exists(file)) {
            throw new IOException(file + " not found. Copy config/clients.example.json to config/clients.json "
                    + "and add a key with: java -jar target/log-service.jar keygen <client_id>");
        }
        JsonNode root = Json.MAPPER.readTree(Files.readString(file));
        Path base = file.toAbsolutePath().getParent();
        List<Client> out = new ArrayList<>();
        for (JsonNode c : root.path("clients")) {
            String id = c.path("client_id").asText("");
            String hash = c.path("key_sha256").asText("");
            if (!id.matches(ID_PATTERN)) throw new IOException(file + ": client_id '" + id + "' must be lowercase letters, digits, - or _");
            if (!hash.matches("[0-9a-f]{64}")) throw new IOException(file + ": key_sha256 of '" + id + "' must be 64 hex characters");
            int rate = c.path("rate_limit_per_sec").asInt(1000);
            LogMapper mapper = c.hasNonNull("mapping_file") ? LogMapper.load(base.resolve(c.get("mapping_file").asText())) : LogMapper.identity();
            SupabasePuller.Settings sb = null;
            if (c.hasNonNull("supabase")) {
                try {
                    sb = SupabasePuller.Settings.of(c.get("supabase"));
                } catch (IllegalArgumentException e) {
                    throw new IOException(file + ": supabase settings of '" + id + "': " + e.getMessage());
                }
            }
            if (out.stream().anyMatch(o -> o.id.equals(id))) throw new IOException(file + ": client_id '" + id + "' is listed twice");
            out.add(new Client(id, HexFormat.of().parseHex(hash), rate, mapper, sb, c.path("enabled").asBoolean(true)));
        }
        if (out.isEmpty() && !allowEmpty) throw new IOException(file + ": no clients configured");
        return new ClientRegistry(out);
    }

    public List<Client> all() {
        return clients;
    }

    /** The client with this id, switched on or off. */
    public Optional<Client> find(String id) {
        return clients.stream().filter(c -> c.id.equals(id)).findFirst();
    }

    /** The switched-on client whose key this is, if any. Every client is compared, whatever matches first. */
    public Optional<Client> authenticate(String key) {
        if (key == null || key.isBlank()) return Optional.empty();
        byte[] h = sha256(key.trim());
        Client found = null;
        for (Client c : clients) {
            if (MessageDigest.isEqual(h, c.keyHash) && c.enabled && found == null) found = c;
        }
        return Optional.ofNullable(found);
    }

    public static byte[] sha256(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** A new random ingest key (shown once) and the hash that goes into clients.json. */
    public static String[] newKey() {
        byte[] b = new byte[32];
        new SecureRandom().nextBytes(b);
        String key = "nlk_" + Base64.getUrlEncoder().withoutPadding().encodeToString(b);
        return new String[]{key, HexFormat.of().formatHex(sha256(key))};
    }
}
