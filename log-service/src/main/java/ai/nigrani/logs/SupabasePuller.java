package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.EnumMap;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Fetches one client's Supabase logs every minute (contract C9: sources supabase_api, supabase_auth,
 * supabase_postgres) and queues them like lines sent to /ingest.
 * <ul>
 *   <li><b>Nothing missed:</b> a bookmark per kind of log (the newest time read) is saved in
 *       {stateDir}/supabase-{client}.json only after Kafka has stored the lines. Each fetch starts 2 minutes
 *       before the bookmark, so lines Supabase records late are still read. After a stop, it carries on from
 *       the bookmark, 24 hours at a time (Supabase keeps 1 day of logs on Free, 7 on Pro).</li>
 *   <li><b>Nothing doubled:</b> ids already read in the overlap are skipped, and each line's id is made from
 *       Supabase's own id, so a line fetched twice (say, after a crash) is stored once.</li>
 *   <li><b>Read only, and only what is needed:</b> the token needs only "Logs: read only"; emails, IP
 *       addresses and the like are never requested (SupabaseLogs).</li>
 * </ul>
 */
public final class SupabasePuller implements Runnable {
    private static final Logger LOG = LoggerFactory.getLogger(SupabasePuller.class);
    static final Duration OVERLAP = Duration.ofMinutes(2);

    /** A client's "supabase" block in clients.json. */
    public record Settings(String projectRef, String tokenEnv, List<SupabaseLogs.Kind> kinds, int everySeconds, int backfillHours) {
        public static Settings of(JsonNode c) {
            String ref = c.path("project_ref").asText("");
            if (!ref.matches("[a-z0-9]{10,40}")) throw new IllegalArgumentException("project_ref must be the project's id, e.g. the abcd… in abcd….supabase.co");
            String env = c.path("token_env").asText("");
            if (!env.matches("[A-Z_][A-Z0-9_]{0,99}")) throw new IllegalArgumentException("token_env must name an environment variable (capital letters, digits, _)");
            List<SupabaseLogs.Kind> kinds = new ArrayList<>();
            if (c.has("logs")) {
                for (JsonNode k : c.get("logs")) {
                    SupabaseLogs.Kind kind = SupabaseLogs.Kind.of(k.asText());
                    if (!kinds.contains(kind)) kinds.add(kind);
                }
            } else {
                kinds.addAll(List.of(SupabaseLogs.Kind.values()));
            }
            if (kinds.isEmpty()) throw new IllegalArgumentException("logs is empty: name api, auth and/or postgres");
            int every = c.path("every_seconds").asInt(60);
            if (every < 15 || every > 3600) throw new IllegalArgumentException("every_seconds must be 15-3600");
            int back = c.path("backfill_hours").asInt(1);
            if (back < 0 || back > 24 * 7) throw new IllegalArgumentException("backfill_hours must be 0-168");
            return new Settings(ref, env, List.copyOf(kinds), every, back);
        }
    }

    /** Where one kind of log has been read up to, and the ids read in the overlap. */
    static final class Mark {
        Instant cursor;
        final Map<String, Instant> seen = new HashMap<>();
    }

    private final String client;
    private final Settings settings;
    private final String token;
    private final SupabaseLogs api;
    private final IngestService ingest;
    private final Path stateFile;
    private final Clock clock;
    private final Map<SupabaseLogs.Kind, Mark> marks = new EnumMap<>(SupabaseLogs.Kind.class);
    private final AtomicBoolean running = new AtomicBoolean(true);
    private volatile Instant lastSuccess;
    private volatile String lastError;
    private volatile long queuedTotal;

    public SupabasePuller(String client, Settings settings, String token, SupabaseLogs api, IngestService ingest, Path stateDir, Clock clock) throws IOException {
        this.client = client;
        this.settings = settings;
        this.token = token;
        this.api = api;
        this.ingest = ingest;
        this.stateFile = stateDir.resolve("supabase-" + client + ".json");
        this.clock = clock;
        load();
    }

    /** Fetch every kind of log once; returns how many lines were queued. */
    public int pollOnce() throws IOException {
        int n = 0;
        for (SupabaseLogs.Kind k : settings.kinds()) n += poll(k);
        lastSuccess = clock.instant();
        lastError = null;
        return n;
    }

    /** Fetch one kind of log up to now, page by page and at most 24 hours per query. */
    int poll(SupabaseLogs.Kind k) throws IOException {
        Mark mark = marks.computeIfAbsent(k, x -> new Mark());
        Instant end = clock.instant();
        Instant lower = mark.cursor == null ? end.minus(Duration.ofHours(settings.backfillHours())) : mark.cursor.minus(OVERLAP);
        if (mark.cursor != null && Duration.between(mark.cursor, end).compareTo(Duration.ofHours(24)) > 0) {
            LOG.warn("supabase {} {}: catching up from {}; logs older than Supabase keeps (1 day on Free, 7 on Pro) can't be fetched",
                    client, k.source(), mark.cursor);
        }
        int queued = 0;
        while (running.get()) {
            Instant to = lower.plus(SupabaseLogs.MAX_WINDOW).isBefore(end) ? lower.plus(SupabaseLogs.MAX_WINDOW) : end;
            List<JsonNode> rows = api.page(settings.projectRef(), token, k, lower, to);
            List<IngestService.Pulled> lines = new ArrayList<>();
            Map<String, Instant> fresh = new HashMap<>();
            Instant newest = null, last = null;
            for (JsonNode r : rows) {
                String id = r.path("id").asText(null);
                Instant at = SupabaseLogs.time(r.get("timestamp"));
                if (id == null || at == null) continue;
                last = at;
                if (newest == null || at.isAfter(newest)) newest = at;
                if (mark.seen.containsKey(id) || fresh.containsKey(id)) continue;
                fresh.put(id, at);
                SupabaseLogs.Line line = SupabaseLogs.toLine(k, r);
                if (line != null) lines.add(new IngestService.Pulled(line.mapped(), line.database(), k.source(), idFor(k, id)));
            }
            List<IngestService.Reject> rejected = new ArrayList<>();
            queued += lines.isEmpty() ? 0 : ingest.queue(client, lines, rejected, clock.instant());      // throws: the bookmark stays put
            if (!rejected.isEmpty()) {
                LOG.warn("supabase {} {}: {} lines skipped, e.g. {}", client, k.source(), rejected.size(), rejected.get(0).reason());
            }
            mark.seen.putAll(fresh);
            if (newest != null && (mark.cursor == null || newest.isAfter(mark.cursor))) mark.cursor = newest;
            boolean windowDone = rows.size() < SupabaseLogs.PAGE;
            if (windowDone) {
                // The whole window is read: next time start near its end, even if it held nothing.
                Instant safe = to.minus(OVERLAP);
                if (mark.cursor == null || mark.cursor.isBefore(safe)) mark.cursor = safe;
            }
            save();

            if (!windowDone && last != null) {
                // A full page: carry on from its last time. If the whole page shared one time, step past it.
                lower = last.isAfter(lower) ? last : lower.plusNanos(1000);
            } else if (to.isBefore(end)) {
                lower = to;
            } else {
                break;
            }
        }
        if (mark.cursor != null) {
            Instant keepFrom = mark.cursor.minus(OVERLAP.multipliedBy(2));
            mark.seen.values().removeIf(at -> at.isBefore(keepFrom));
        }
        save();
        queuedTotal += queued;
        return queued;
    }

    /** Supabase's id, made into a log id that is the same every time this line is fetched. */
    String idFor(SupabaseLogs.Kind k, String supabaseId) {
        return "ls-" + UUID.nameUUIDFromBytes((client + "|" + k.source() + "|" + supabaseId).getBytes(StandardCharsets.UTF_8));
    }

    @Override
    public void run() {
        long backoff = 0;
        while (running.get()) {
            long wait = settings.everySeconds() * 1000L;
            try {
                int n = pollOnce();
                if (n > 0) LOG.info("supabase {}: {} lines queued", client, n);
                backoff = 0;
            } catch (SupabaseLogs.Refused e) {
                lastError = e.getMessage();
                LOG.error("supabase {}: {}; trying again in 15 minutes", client, e.getMessage());
                wait = Duration.ofMinutes(15).toMillis();
            } catch (SupabaseLogs.Busy e) {
                lastError = e.getMessage();
                LOG.warn("supabase {}: {}", client, e.getMessage());
                wait = e.wait.toMillis();
            } catch (IOException | RuntimeException e) {
                lastError = e.getMessage();
                backoff = Math.min(Math.max(backoff * 2, wait), Duration.ofMinutes(10).toMillis());
                wait = backoff;
                LOG.warn("supabase {}: fetch failed ({}); retrying in {} s", client, e.getMessage(), wait / 1000);
            }
            sleep(wait);
        }
    }

    public void stop() {
        running.set(false);
    }

    public Instant lastSuccess() { return lastSuccess; }

    public String lastError() { return lastError; }

    public long queuedTotal() { return queuedTotal; }

    Mark mark(SupabaseLogs.Kind k) {
        return marks.get(k);
    }

    private void sleep(long ms) {
        long until = System.currentTimeMillis() + ms;
        while (running.get() && System.currentTimeMillis() < until) {
            try {
                Thread.sleep(Math.min(500, Math.max(1, until - System.currentTimeMillis())));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private void load() throws IOException {
        if (!Files.exists(stateFile)) return;
        JsonNode root = Json.MAPPER.readTree(Files.readString(stateFile));
        for (SupabaseLogs.Kind k : SupabaseLogs.Kind.values()) {
            JsonNode m = root.get(k.source());
            if (m == null) continue;
            Mark mark = new Mark();
            if (m.hasNonNull("cursor")) mark.cursor = Instant.parse(m.get("cursor").asText());
            m.path("seen").fields().forEachRemaining(e -> mark.seen.put(e.getKey(), Instant.parse(e.getValue().asText())));
            marks.put(k, mark);
        }
    }

    /** Written to a temporary file and renamed, so a crash never leaves half a bookmark. */
    private void save() throws IOException {
        ObjectNode root = Json.MAPPER.createObjectNode();
        marks.forEach((k, m) -> {
            ObjectNode o = root.putObject(k.source());
            o.put("cursor", m.cursor == null ? null : m.cursor.toString());
            ObjectNode seen = o.putObject("seen");
            m.seen.forEach((id, at) -> seen.put(id, at.toString()));
        });
        Files.createDirectories(stateFile.getParent());
        Path tmp = stateFile.resolveSibling(stateFile.getFileName() + ".tmp");
        Files.writeString(tmp, root.toString(), StandardCharsets.UTF_8);
        Files.move(tmp, stateFile, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    }
}
