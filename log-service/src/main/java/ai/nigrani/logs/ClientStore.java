package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicReference;

/**
 * The live client list, and the only place that changes clients.json while the service runs (AdminApi).
 * <ul>
 *   <li>Each change is written to a new file next to the old one and then moved over it, so a crash never leaves
 *       a half-written clients.json or mapping.</li>
 *   <li>The new list is read back before it goes live; if it can't be read, the old files are put back and the
 *       running list is unchanged.</li>
 *   <li>A key is returned once, when it is made, and only its SHA-256 is saved, with its last 4 characters
 *       ("key_hint") so people can tell keys apart.</li>
 *   <li>Fields this class doesn't know (a client's "supabase" block, "_about") are kept as they are.</li>
 * </ul>
 * Mappings go to mappings/&lt;client_id&gt;.json next to clients.json.
 */
public final class ClientStore {

    /** The rate limit a new client gets when none is given, and the highest one the admin API accepts. */
    public static final int DEFAULT_RATE = 1000, MAX_RATE = 20_000;

    /** What a change returns: {@code key} is the new key (shown once), or null when the key did not change. */
    public record Result(String clientId, boolean created, String key, String keyHint) {}

    /** A change that was refused (bad id, bad mapping, unknown client); the message is safe to show. */
    public static final class Refused extends Exception {
        public final int status;

        Refused(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    private final Path file;
    private final Clock clock;
    private final AtomicReference<ClientRegistry> live;

    private ClientStore(Path file, Clock clock, ClientRegistry registry) {
        this.file = file.toAbsolutePath();
        this.clock = clock;
        this.live = new AtomicReference<>(registry);
    }

    /** Open clients.json; a missing file is fine (the first client added creates it). */
    public static ClientStore open(Path file) throws IOException {
        return open(file, Clock.systemUTC());
    }

    static ClientStore open(Path file, Clock clock) throws IOException {
        return new ClientStore(file, clock, ClientRegistry.load(file, true));
    }

    /** The current list; the receiver asks for it on every request, so changes apply at once. */
    public ClientRegistry registry() {
        return live.get();
    }

    /**
     * Add a client with its mapping, or change an existing client's mapping and rate limit. A new client gets a
     * key; an existing one keeps its key. {@code rate} null keeps the current limit (or the default).
     */
    public synchronized Result register(String id, JsonNode mapping, Integer rate) throws IOException, Refused {
        checkId(id);
        if (rate != null && (rate < 1 || rate > MAX_RATE)) throw new Refused(400, "rate_limit_per_sec must be between 1 and " + MAX_RATE);
        if (mapping == null || !mapping.isObject()) throw new Refused(400, "mapping must be a JSON object (the client's log-mapping.json)");
        try {
            LogMapper.of(mapping, "mapping");
        } catch (IllegalArgumentException e) {
            throw new Refused(400, e.getMessage());
        }
        ObjectNode root = readRoot();
        ObjectNode entry = find(root, id);
        boolean created = entry == null;
        String key = null, hint;
        if (created) {
            entry = Json.MAPPER.createObjectNode();
            entry.put("client_id", id);
            String[] k = ClientRegistry.newKey();
            key = k[0];
            putKey(entry, k);
            entry.put("rate_limit_per_sec", rate == null ? DEFAULT_RATE : rate);
            entry.put("enabled", true);
            ((ArrayNode) root.withArray("clients")).add(entry);
        } else if (rate != null) {
            entry.put("rate_limit_per_sec", rate);
        }
        hint = entry.path("key_hint").asText(null);
        String mappingFile = "mappings/" + id + ".json";
        entry.put("mapping_file", mappingFile);
        commit(root, mappingFile, mapping);
        return new Result(id, created, key, hint);
    }

    /** A new key for an existing client; the old key stops working at once. */
    public synchronized Result newKey(String id) throws IOException, Refused {
        checkId(id);
        ObjectNode root = readRoot();
        ObjectNode entry = existing(root, id);
        String[] k = ClientRegistry.newKey();
        putKey(entry, k);
        commit(root, null, null);
        return new Result(id, false, k[0], entry.path("key_hint").asText());
    }

    /** Switch a client on or off. Off: its key is refused; its entry, mapping and stored logs stay. */
    public synchronized void setEnabled(String id, boolean on) throws IOException, Refused {
        checkId(id);
        ObjectNode root = readRoot();
        existing(root, id).put("enabled", on);
        commit(root, null, null);
    }

    /** The facts about one client that are safe to show: never the key or its hash. */
    public synchronized Optional<ObjectNode> describe(String id) throws IOException {
        ObjectNode entry = find(readRoot(), id);
        return entry == null ? Optional.empty() : Optional.of(publicFacts(entry));
    }

    /** {@link #describe} for every client. */
    public synchronized List<ObjectNode> list() throws IOException {
        List<ObjectNode> out = new ArrayList<>();
        for (JsonNode c : readRoot().path("clients")) out.add(publicFacts(c));
        return out;
    }

    private static ObjectNode publicFacts(JsonNode c) {
        ObjectNode o = Json.MAPPER.createObjectNode();
        o.put("client_id", c.path("client_id").asText());
        o.put("enabled", c.path("enabled").asBoolean(true));
        o.put("rate_limit_per_sec", c.path("rate_limit_per_sec").asInt(1000));
        o.put("mapping_file", c.path("mapping_file").asText(null));
        o.put("key_hint", c.path("key_hint").asText(null));
        o.put("key_created_at", c.path("key_created_at").asText(null));
        o.put("supabase", c.hasNonNull("supabase"));
        return o;
    }

    private void putKey(ObjectNode entry, String[] k) {
        entry.put("key_sha256", k[1]);
        entry.put("key_hint", k[0].substring(k[0].length() - 4));
        entry.put("key_created_at", Instant.now(clock).toString());
    }

    private static void checkId(String id) throws Refused {
        if (id == null || !id.matches(ClientRegistry.ID_PATTERN)) {
            throw new Refused(400, "client_id must be 1-63 lowercase letters, digits, - or _, starting with a letter or digit");
        }
    }

    private ObjectNode readRoot() throws IOException {
        if (!Files.exists(file)) {
            ObjectNode root = Json.MAPPER.createObjectNode();
            root.putArray("clients");
            return root;
        }
        JsonNode root = Json.MAPPER.readTree(Files.readString(file));
        if (!root.isObject() || (root.has("clients") && !root.get("clients").isArray())) {
            throw new IOException(file + ": must be an object with a \"clients\" list");
        }
        if (!root.has("clients")) ((ObjectNode) root).putArray("clients");
        return (ObjectNode) root;
    }

    private static ObjectNode find(ObjectNode root, String id) {
        for (JsonNode c : root.path("clients")) {
            if (id.equals(c.path("client_id").asText()) && c.isObject()) return (ObjectNode) c;
        }
        return null;
    }

    private static ObjectNode existing(ObjectNode root, String id) throws Refused {
        ObjectNode e = find(root, id);
        if (e == null) throw new Refused(404, "no client '" + id + "'");
        return e;
    }

    /**
     * Write the mapping (if any) and clients.json, then read the new list back and make it live. If reading it
     * back fails, both files are put back as they were and the running list stays as it is.
     */
    private void commit(ObjectNode root, String mappingFile, JsonNode mapping) throws IOException {
        Path dir = file.getParent();
        Files.createDirectories(dir);
        Path mapPath = mappingFile == null ? null : dir.resolve(mappingFile).normalize();
        if (mapPath != null && !mapPath.startsWith(dir.resolve("mappings"))) throw new IOException("mapping outside " + dir.resolve("mappings"));
        byte[] oldClients = Files.exists(file) ? Files.readAllBytes(file) : null;
        byte[] oldMapping = mapPath != null && Files.exists(mapPath) ? Files.readAllBytes(mapPath) : null;
        try {
            if (mapPath != null) {
                Files.createDirectories(mapPath.getParent());
                replace(mapPath, Json.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsBytes(mapping));
            }
            replace(file, Json.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsBytes(root));
            live.set(ClientRegistry.load(file, true));
        } catch (IOException | RuntimeException e) {
            restore(file, oldClients);
            if (mapPath != null) restore(mapPath, oldMapping);
            throw e instanceof IOException io ? io : new IOException(e.getMessage(), e);
        }
    }

    private static void restore(Path p, byte[] old) {
        try {
            if (old == null) Files.deleteIfExists(p);
            else replace(p, old);
        } catch (IOException ignored) {
            // the original error is the one worth reporting
        }
    }

    /** Write next to the target, flush to disk, then move over it in one step. */
    static void replace(Path target, byte[] bytes) throws IOException {
        Path tmp = target.resolveSibling("." + target.getFileName() + ".tmp");
        try (var ch = java.nio.channels.FileChannel.open(tmp, java.nio.file.StandardOpenOption.CREATE,
                java.nio.file.StandardOpenOption.TRUNCATE_EXISTING, java.nio.file.StandardOpenOption.WRITE)) {
            ch.write(java.nio.ByteBuffer.wrap(bytes));
            ch.force(true);
        }
        try {
            Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    /** For tests and messages. */
    Path file() {
        return file;
    }
}
