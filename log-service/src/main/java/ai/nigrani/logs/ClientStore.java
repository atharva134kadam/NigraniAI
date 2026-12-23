package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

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
 * <p>
 * Hand edits apply without a restart too: {@link #watch} checks clients.json and the mapping files it names every
 * few seconds and loads them when they change. A hand edit that can't be read is logged and the running list is
 * kept. Whoever needs to follow the list (the Supabase pullers) registers with {@link #onChange}.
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

    private static final Logger LOG = LoggerFactory.getLogger(ClientStore.class);

    private final Path file;
    private final Clock clock;
    private final boolean allowEmpty;
    private final AtomicReference<ClientRegistry> live;
    private final List<Consumer<ClientRegistry>> listeners = new CopyOnWriteArrayList<>();
    private String loadedPrint, refusedPrint;

    private ClientStore(Path file, Clock clock, boolean allowEmpty, ClientRegistry registry) {
        this.file = file.toAbsolutePath();
        this.clock = clock;
        this.allowEmpty = allowEmpty;
        this.live = new AtomicReference<>(registry);
    }

    /** Open clients.json; a missing file or empty list is fine (the first client added creates it). */
    public static ClientStore open(Path file) throws IOException {
        return open(file, true);
    }

    /** As above; without {@code allowEmpty} (no admin API) the file must list at least one client. */
    public static ClientStore open(Path file, boolean allowEmpty) throws IOException {
        return open(file, Clock.systemUTC(), allowEmpty);
    }

    static ClientStore open(Path file, Clock clock) throws IOException {
        return open(file, clock, true);
    }

    static ClientStore open(Path file, Clock clock, boolean allowEmpty) throws IOException {
        ClientStore s = new ClientStore(file, clock, allowEmpty, ClientRegistry.load(file, allowEmpty));
        s.loadedPrint = s.fingerprint();
        return s;
    }

    /** Call {@code l} with the new list after every change: through this class or a hand edit. */
    public void onChange(Consumer<ClientRegistry> l) {
        listeners.add(l);
    }

    /**
     * Load clients.json again if it or a mapping file it names changed since the last load. A file that can't be
     * read is logged once and the running list is kept. Returns true when a new list went live.
     */
    public synchronized boolean reloadIfChanged() {
        String print;
        try {
            print = fingerprint();
        } catch (IOException e) {
            return false;                                   // e.g. a file mid-copy; looked at again next time
        }
        if (print.equals(loadedPrint)) return false;
        ClientRegistry next;
        try {
            next = ClientRegistry.load(file, allowEmpty);
        } catch (IOException | RuntimeException e) {
            if (!print.equals(refusedPrint)) LOG.warn("{} changed but can't be used, so the running client list is kept: {}", file, e.getMessage());
            refusedPrint = print;
            return false;
        }
        live.set(next);
        loadedPrint = print;
        refusedPrint = null;
        LOG.info("{} changed: {} clients now ({} switched on)", file, next.all().size(), next.all().stream().filter(c -> c.enabled).count());
        tell(next);
        return true;
    }

    /** Check for hand edits every {@code every}, on a background thread, until the returned handle is closed. */
    public AutoCloseable watch(Duration every) {
        ScheduledExecutorService ex = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "clients-watch");
            t.setDaemon(true);
            return t;
        });
        ex.scheduleWithFixedDelay(() -> {
            try {
                reloadIfChanged();
            } catch (RuntimeException e) {
                LOG.warn("checking {} failed: {}", file, e.toString());
            }
        }, every.toMillis(), every.toMillis(), TimeUnit.MILLISECONDS);
        return ex::shutdownNow;
    }

    private void tell(ClientRegistry reg) {
        for (Consumer<ClientRegistry> l : listeners) {
            try {
                l.accept(reg);
            } catch (RuntimeException e) {
                LOG.warn("a client-list listener failed: {}", e.toString());
            }
        }
    }

    /** SHA-256 of clients.json and every mapping file it names (a missing file counts as its own state). */
    private String fingerprint() throws IOException {
        MessageDigest md;
        try {
            md = MessageDigest.getInstance("SHA-256");
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
        if (!Files.exists(file)) return "missing";
        byte[] clients = Files.readAllBytes(file);
        md.update(clients);
        try {
            Path dir = file.getParent();
            for (JsonNode c : Json.MAPPER.readTree(clients).path("clients")) {
                String m = c.path("mapping_file").asText("");
                if (m.isEmpty()) continue;
                Path mp = dir.resolve(m);
                md.update(("\0" + m).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                md.update(Files.exists(mp) ? Files.readAllBytes(mp) : new byte[]{-1});
            }
        } catch (com.fasterxml.jackson.core.JacksonException e) {
            md.update(new byte[]{-2});                     // not JSON: still a new state, which reload will refuse
        }
        return java.util.HexFormat.of().formatHex(md.digest());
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
        return register(id, mapping, rate, null);
    }

    /**
     * As above, and also where to fetch the client's own Supabase logs. {@code supabase}: null (left out) keeps
     * what is there; a JSON null removes it; an object sets it: {project_ref, logs?, every_seconds?,
     * backfill_hours?, token_env?}. Without token_env the token is read from
     * NIGRANI_SUPABASE_TOKEN_&lt;CLIENT_ID&gt; (an environment variable or a file of that name in the secrets
     * folder). The token itself never comes through here.
     */
    public synchronized Result register(String id, JsonNode mapping, Integer rate, JsonNode supabase) throws IOException, Refused {
        checkId(id);
        ObjectNode sbBlock = supabase == null || supabase.isNull() ? null : supabaseBlock(id, supabase);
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
        if (sbBlock != null) entry.set("supabase", sbBlock);
        else if (supabase != null) entry.remove("supabase");
        hint = entry.path("key_hint").asText(null);
        String mappingFile = "mappings/" + id + ".json";
        entry.put("mapping_file", mappingFile);
        commit(root, mappingFile, mapping);
        return new Result(id, created, key, hint);
    }

    /** The token variable a client's Supabase block uses when it names none: NIGRANI_SUPABASE_TOKEN_SHOP_SMART. */
    public static String defaultTokenEnv(String id) {
        return "NIGRANI_SUPABASE_TOKEN_" + id.toUpperCase(java.util.Locale.ROOT).replace('-', '_');
    }

    /** Check a Supabase block and keep only the fields the puller reads. */
    private static ObjectNode supabaseBlock(String id, JsonNode in) throws Refused {
        if (!in.isObject()) throw new Refused(400, "supabase must be a JSON object, or null to stop fetching Supabase logs");
        ObjectNode b = ((ObjectNode) in).deepCopy();
        if (!b.hasNonNull("token_env") || b.get("token_env").asText("").isBlank()) b.put("token_env", defaultTokenEnv(id));
        if (b.has("logs") && !b.get("logs").isArray()) throw new Refused(400, "supabase.logs must be a list: api, auth and/or postgres");
        SupabasePuller.Settings s;
        try {
            s = SupabasePuller.Settings.of(b);
        } catch (IllegalArgumentException e) {
            throw new Refused(400, "supabase: " + e.getMessage());
        }
        return settingsJson(s);
    }

    static ObjectNode settingsJson(SupabasePuller.Settings s) {
        ObjectNode o = Json.MAPPER.createObjectNode();
        o.put("project_ref", s.projectRef());
        o.put("token_env", s.tokenEnv());
        ArrayNode logs = o.putArray("logs");
        s.kinds().forEach(k -> logs.add(k.name().toLowerCase(java.util.Locale.ROOT)));
        o.put("every_seconds", s.everySeconds());
        o.put("backfill_hours", s.backfillHours());
        return o;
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
        // where its Supabase logs are fetched from, or null (no token here: only the variable's name)
        JsonNode sb = c.get("supabase");
        if (sb == null || sb.isNull()) {
            o.putNull("supabase");
        } else {
            try {
                o.set("supabase", settingsJson(SupabasePuller.Settings.of(sb)));
            } catch (IllegalArgumentException e) {
                o.putNull("supabase");
            }
        }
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
            loadedPrint = fingerprint();
        } catch (IOException | RuntimeException e) {
            restore(file, oldClients);
            if (mapPath != null) restore(mapPath, oldMapping);
            throw e instanceof IOException io ? io : new IOException(e.getMessage(), e);
        }
        tell(live.get());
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
