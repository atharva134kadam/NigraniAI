package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.channels.OverlappingFileLockException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Clock;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;

/**
 * Moves logs older than {@code hotDays} (default 90) out of ClickHouse into compressed daily files, and deletes
 * archive files older than {@code keepDays} (default 400; never below 365, the DPDP one-year minimum).
 * <pre>
 *   {archiveDir}/{client}/{yyyy}/{mm}/{yyyy-mm-dd}_{stamp}.ndjson.gz   one line per log, NigraniAI Log Format
 *   {archiveDir}/{client}/{yyyy}/{mm}/{yyyy-mm-dd}_{stamp}.json        manifest: rows, sha256, status
 *   {archiveDir}/{client}/{yyyy}/{mm}/{yyyy-mm-dd}_database_{stamp}.…  the same for database activity (contract C9)
 * </pre>
 * The wizard's sample test lines (source "test") are removed after one day instead of being archived.
 * For each client and day, safely:
 * <ol>
 *   <li>the ids to archive are saved in ClickHouse (nigrani.archive_batches), so every later step works on
 *       exactly those rows, even if a late line for that day arrives meanwhile (it goes in the next file);</li>
 *   <li>those rows are written to a temporary file, flushed to disk, read back and counted, then renamed;</li>
 *   <li>the manifest is written (status "written"); only then are exactly those ids deleted from ClickHouse,
 *       checked gone, and the manifest marked "done".</li>
 * </ol>
 * A crash at any point loses nothing: a file without a manifest is removed (its rows are still in ClickHouse),
 * and a manifest still "written" has its delete finished on the next run. One archiver runs at a time
 * (a lock file in the archive folder).
 * <p>With an {@link S3Copy} (NIGRANI_ARCHIVE_S3_BUCKET), every finished file and its manifest are also copied to
 * S3 under the same path, and the manifest records it ({@code "s3": "copied"}). A copy that fails is retried on
 * the next run; S3 being down never stops the archive itself. Pruning deletes the S3 copy first, then the local
 * file, so nothing is left behind in S3 past the keep period.
 */
public final class Archiver {
    private static final Logger LOG = LoggerFactory.getLogger(Archiver.class);
    static final String BATCHES = "nigrani.archive_batches";
    static final int LEGAL_MIN_KEEP_DAYS = 365;
    private static final Pattern NAME = Pattern.compile("(\\d{4}-\\d\\d-\\d\\d)_(?:database_)?[0-9TZ]+\\.(ndjson\\.gz|json|ndjson\\.gz\\.tmp|json\\.tmp)");
    private static final Pattern SAFE_CLIENT = Pattern.compile("[A-Za-z0-9_.-]{1,64}");
    private static final DateTimeFormatter STAMP = DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmssSSS'Z'").withZone(ZoneOffset.UTC);
    private static final String DAY_RANGE = "client_id = {c:String} AND logged_at >= toDateTime64({day:Date}, 3, 'UTC') "
            + "AND logged_at < toDateTime64({day:Date} + 1, 3, 'UTC')";
    private static final String IN_BATCH = " AND id IN (SELECT id FROM " + BATCHES + " WHERE batch = {b:String})";

    /** What one run did (or, for a dry run, would do). */
    public record Result(List<String> days, int files, long rows, int resumed, int pruned, int copied, int copyPending) {
        Result(List<String> days, int files, long rows, int resumed, int pruned) {
            this(days, files, rows, resumed, pruned, 0, 0);
        }
    }

    private final ClickHouseSink ch;
    private final Path dir;
    private final int hotDays, keepDays;
    private final Clock clock;
    /** Test hook: stop after the manifest is written, before the delete (as if the process died there). */
    boolean crashBeforeDelete;
    private S3Copy s3;
    private volatile int copyPending;

    public Archiver(ClickHouseSink ch, Path dir, int hotDays, int keepDays, Clock clock) {
        if (hotDays < 1) throw new IllegalArgumentException("NIGRANI_HOT_DAYS must be at least 1");
        if (keepDays < LEGAL_MIN_KEEP_DAYS) {
            throw new IllegalArgumentException("NIGRANI_ARCHIVE_KEEP_DAYS must be at least " + LEGAL_MIN_KEEP_DAYS
                    + " (DPDP Rules: processing logs are kept for one year)");
        }
        this.ch = ch;
        this.dir = dir;
        this.hotDays = hotDays;
        this.keepDays = keepDays;
        this.clock = clock;
    }

    /** Also keep a copy of every archive file in S3 (null: local only). */
    public Archiver withS3(S3Copy s3) {
        this.s3 = s3;
        return this;
    }

    /** Archive files not yet copied to S3 after the last run (0 without S3). */
    public int copyPending() {
        return copyPending;
    }

    /** Archive every client (client == null) or one client. With dryRun nothing is written or deleted. */
    public Result run(String client, boolean dryRun) throws IOException {
        LocalDate today = LocalDate.now(clock.withZone(ZoneOffset.UTC));
        LocalDate cutoff = today.minusDays(hotDays);
        if (dryRun) {
            List<String> days = new ArrayList<>();
            for (String table : ClickHouseSink.TABLES) days.addAll(label(table, plan(table, client, cutoff)));
            return new Result(days, 0, 0, 0, 0);
        }

        Files.createDirectories(dir);
        try (FileChannel lockFile = FileChannel.open(dir.resolve(".archive.lock"), StandardOpenOption.CREATE, StandardOpenOption.WRITE);
             FileLock lock = tryLock(lockFile)) {
            if (lock == null) {
                LOG.info("archive: another archiver is running on {}; skipping", dir.toAbsolutePath());
                return new Result(List.of(), 0, 0, 0, 0);
            }
            int resumed = cleanUpAndResume();
            dropTestLines();
            List<String> days = new ArrayList<>();
            int files = 0;
            long rows = 0;
            for (String table : ClickHouseSink.TABLES) {
                List<String> tableDays = plan(table, client, cutoff);
                for (String d : tableDays) {
                    String[] cd = d.split(" ");
                    long n = archiveDay(table, cd[0], LocalDate.parse(cd[1]));
                    if (n > 0) {
                        files++;
                        rows += n;
                    }
                }
                days.addAll(label(table, tableDays));
            }
            int pruned = prune(today.minusDays(keepDays));
            int copied = copyToS3();
            if (files + resumed + pruned + copied > 0) {
                LOG.info("archive: {} rows in {} new files, {} unfinished files completed, {} files past {} days removed, {} copied to S3 ({})",
                        rows, files, resumed, pruned, keepDays, copied, dir.toAbsolutePath());
            }
            return new Result(days, files, rows, resumed, pruned, copied, copyPending);
        }
    }

    private static FileLock tryLock(FileChannel ch) throws IOException {
        try {
            return ch.tryLock();
        } catch (OverlappingFileLockException e) {
            return null;
        }
    }

    /** Days of database activity are listed as "client day database". */
    private static List<String> label(String table, List<String> days) {
        return table.equals(ClickHouseSink.TABLE) ? days : days.stream().map(d -> d + " database").toList();
    }

    /** The wizard's sample test lines are only kept for a day (contract C9, section 2). */
    private void dropTestLines() throws IOException {
        for (String table : ClickHouseSink.TABLES) {
            ch.query("DELETE FROM " + table + " WHERE source = 'test' AND ingested_at < now64(6) - INTERVAL 1 DAY", Map.of());
        }
    }

    /** "client day" for every day before the cutoff that still has rows in the table. */
    private List<String> plan(String table, String client, LocalDate cutoff) throws IOException {
        Map<String, String> p = new LinkedHashMap<>();
        p.put("cutoff", cutoff.toString());
        String where = "logged_at < toDateTime64({cutoff:Date}, 3, 'UTC')";
        if (client != null) {
            where += " AND client_id = {c:String}";
            p.put("c", client);
        }
        String out = ch.query("SELECT client_id, toString(toDate(logged_at, 'UTC')) AS day FROM " + table
                + " WHERE " + where + " GROUP BY client_id, day ORDER BY client_id, day FORMAT TabSeparated", p);
        List<String> days = new ArrayList<>();
        for (String line : out.split("\n")) {
            if (line.isBlank()) continue;
            String[] f = line.split("\t");
            if (!SAFE_CLIENT.matcher(f[0]).matches()) {
                LOG.warn("archive: client id {} can't be a folder name; its old logs stay in ClickHouse", f[0]);
                continue;
            }
            days.add(f[0] + " " + f[1]);
        }
        return days;
    }

    /** Archive one client's day of activity logs; returns the number of rows archived (0 if none). */
    long archiveDay(String client, LocalDate day) throws IOException {
        return archiveDay(ClickHouseSink.TABLE, client, day);
    }

    /** Archive one client's day of one table; returns the number of rows archived (0 if none). */
    long archiveDay(String table, String client, LocalDate day) throws IOException {
        String batch = UUID.randomUUID().toString();
        Map<String, String> p = Map.of("c", client, "day", day.toString(), "b", batch);
        ch.query("INSERT INTO " + BATCHES + " (batch, client_id, id) SELECT {b:String}, client_id, id FROM "
                + table + " FINAL WHERE " + DAY_RANGE, p);
        long expected = Long.parseLong(ch.query("SELECT count() FROM " + BATCHES + " WHERE batch = {b:String}", p).strip());
        if (expected == 0) return 0;

        Path monthDir = dir.resolve(client).resolve(String.format("%04d", day.getYear())).resolve(String.format("%02d", day.getMonthValue()));
        Files.createDirectories(monthDir);
        boolean db = table.equals(ClickHouseSink.DB_TABLE);
        String base = day + "_" + (db ? "database_" : "") + STAMP.format(clock.instant());
        Path file = monthDir.resolve(base + ".ndjson.gz");
        Path tmp = monthDir.resolve(base + ".ndjson.gz.tmp");

        long written = export(table, p, tmp);
        Verified v = verify(tmp);
        if (written != expected || v.lines != expected) {
            Files.deleteIfExists(tmp);
            throw new IOException("archive " + client + " " + day + ": expected " + expected + " rows, wrote " + written + ", read back " + v.lines + "; nothing deleted");
        }
        Files.move(tmp, file, StandardCopyOption.ATOMIC_MOVE);
        syncDir(monthDir);

        ObjectNode m = Json.MAPPER.createObjectNode();
        m.put("client_id", client);
        m.put("table", table);
        m.put("day", day.toString());
        m.put("file", file.getFileName().toString());
        m.put("rows", expected);
        m.put("bytes", Files.size(file));
        m.put("sha256", v.sha256);
        m.put("batch", batch);
        m.put("archived_at", clock.instant().toString());
        m.put("status", "written");
        Path manifest = monthDir.resolve(base + ".json");
        writeManifest(manifest, m);

        if (crashBeforeDelete) throw new IOException("test: stopped before the delete");
        removeFromClickHouse(m, manifest);
        LOG.info("archive: {} {} → {} ({} rows)", client, day, dir.relativize(file), expected);
        return expected;
    }

    /** Stream exactly the batch's rows into a gzip file, one NigraniAI-format line each; returns the line count. */
    private long export(String table, Map<String, String> p, Path tmp) throws IOException {
        String sql = "SELECT * FROM " + table + " FINAL WHERE " + DAY_RANGE + IN_BATCH
                + " ORDER BY logged_at, id SETTINGS date_time_output_format = 'iso', output_format_json_quote_64bit_integers = 0"
                + " FORMAT JSONEachRow";
        long n = 0;
        try (InputStream in = ch.stream(sql, p);
             BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
             OutputStream fileOut = Files.newOutputStream(tmp, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
             GZIPOutputStream gz = new GZIPOutputStream(fileOut, 1 << 16);
             BufferedWriter w = new BufferedWriter(new OutputStreamWriter(gz, StandardCharsets.UTF_8), 1 << 16)) {
            String line;
            while ((line = r.readLine()) != null) {
                if (line.isBlank()) continue;
                ObjectNode row = (ObjectNode) Json.MAPPER.readTree(line);
                JsonNode d = row.get("details");
                if (d != null && d.isTextual()) {                       // stored as JSON text; archived as an object again
                    try {
                        row.set("details", Json.MAPPER.readTree(d.asText()));
                    } catch (IOException ignored) {
                        // not JSON: keep the text as it is
                    }
                }
                w.write(row.toString());
                w.write('\n');
                n++;
            }
            w.flush();
            gz.finish();
        }
        try (FileChannel c = FileChannel.open(tmp, StandardOpenOption.WRITE)) {
            c.force(true);
        }
        return n;
    }

    private record Verified(long lines, String sha256) {}

    /** Read the whole file back through gzip (proves it is complete) and hash it. */
    private static Verified verify(Path f) throws IOException {
        MessageDigest sha;
        try {
            sha = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
        long lines = 0;
        try (InputStream raw = new DigestInputStream(Files.newInputStream(f), sha);
             BufferedReader r = new BufferedReader(new InputStreamReader(new GZIPInputStream(raw, 1 << 16), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) if (!line.isBlank()) lines++;
            raw.transferTo(OutputStream.nullOutputStream());              // hash any bytes after the gzip end too
        }
        return new Verified(lines, HexFormat.of().formatHex(sha.digest()));
    }

    /** Delete exactly the archived ids from ClickHouse, check they are gone, mark the manifest done. */
    private void removeFromClickHouse(ObjectNode m, Path manifest) throws IOException {
        Map<String, String> p = Map.of("c", m.get("client_id").asText(), "day", m.get("day").asText(), "b", m.get("batch").asText());
        String table = m.path("table").asText(ClickHouseSink.TABLE);          // manifests from before C9 have no table
        if (!ClickHouseSink.TABLES.contains(table)) throw new IOException("archive: unknown table " + table + " in " + manifest);
        ch.query("DELETE FROM " + table + " WHERE " + DAY_RANGE + IN_BATCH, p);
        long left = Long.parseLong(ch.query("SELECT count() FROM " + table + " WHERE " + DAY_RANGE + IN_BATCH, p).strip());
        if (left != 0) throw new IOException("archive: " + left + " archived rows still in ClickHouse for " + m.get("client_id").asText() + " " + m.get("day").asText());
        m.put("status", "done");
        m.put("removed_from_clickhouse_at", clock.instant().toString());
        writeManifest(manifest, m);
        ch.query("DELETE FROM " + BATCHES + " WHERE batch = {b:String}", p);
    }

    /** After a crash: drop half-written files, finish deletes that were cut off. Returns how many were finished. */
    private int cleanUpAndResume() throws IOException {
        int resumed = 0;
        for (Path f : archiveFiles()) {
            String name = f.getFileName().toString();
            if (name.endsWith(".tmp")) {
                Files.deleteIfExists(f);
            } else if (name.endsWith(".ndjson.gz") && !Files.exists(manifestOf(f))) {
                LOG.warn("archive: {} has no manifest (stopped while writing); removing it, its rows are still in ClickHouse", f);
                Files.delete(f);
            } else if (name.endsWith(".json")) {
                ObjectNode m = (ObjectNode) Json.MAPPER.readTree(f.toFile());
                if ("written".equals(m.path("status").asText())) {
                    LOG.info("archive: finishing {} (stopped before its rows were removed from ClickHouse)", f.getFileName());
                    removeFromClickHouse(m, f);
                    resumed++;
                }
            }
        }
        return resumed;
    }

    /**
     * Copy every finished archive file (and then its manifest) that isn't in S3 yet. The manifest's S3 copy is the
     * last thing written, so a manifest in S3 means its file is there whole. Returns how many files were copied.
     */
    private int copyToS3() throws IOException {
        if (s3 == null) return 0;
        int copied = 0, pending = 0;
        for (Path f : archiveFiles()) {
            if (!f.getFileName().toString().endsWith(".json")) continue;
            ObjectNode m = (ObjectNode) Json.MAPPER.readTree(f.toFile());
            if (!"done".equals(m.path("status").asText()) || "copied".equals(m.path("s3").asText())) continue;
            Path gz = f.resolveSibling(m.path("file").asText());
            if (!Files.isRegularFile(gz)) continue;
            try {
                s3.put(s3.key(dir.relativize(gz).toString()), gz);
                ObjectNode copy = m.deepCopy();
                copy.put("s3", "copied");
                copy.put("s3_key", s3.key(dir.relativize(gz).toString()));
                copy.put("s3_copied_at", clock.instant().toString());
                Path tmp = f.resolveSibling(f.getFileName() + ".tmp");
                Files.writeString(tmp, Json.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(copy) + "\n");
                try {
                    s3.put(s3.key(dir.relativize(f).toString()), tmp);
                } finally {
                    Files.deleteIfExists(tmp);
                }
                writeManifest(f, copy);
                copied++;
            } catch (IOException e) {
                pending++;
                LOG.warn("archive: copy of {} to {} failed, retrying on the next run: {}", dir.relativize(gz), s3.where(), e.getMessage());
            }
        }
        copyPending = pending;
        return copied;
    }

    /** Remove archive files (and manifests) for days before {@code oldest}; with S3, the S3 copy goes first. */
    private int prune(LocalDate oldest) throws IOException {
        int n = 0;
        for (Path f : archiveFiles()) {
            Matcher mt = NAME.matcher(f.getFileName().toString());
            if (mt.matches() && LocalDate.parse(mt.group(1)).isBefore(oldest)) {
                if (s3 != null && !f.getFileName().toString().endsWith(".tmp")) {
                    try {
                        s3.delete(s3.key(dir.relativize(f).toString()));
                    } catch (IOException e) {
                        LOG.warn("archive: could not delete the S3 copy of {}; keeping the local file, retrying on the next run: {}", dir.relativize(f), e.getMessage());
                        continue;
                    }
                }
                Files.delete(f);
                if (f.getFileName().toString().endsWith(".ndjson.gz")) n++;
            }
        }
        return n;
    }

    private List<Path> archiveFiles() throws IOException {
        if (!Files.isDirectory(dir)) return List.of();
        try (Stream<Path> s = Files.walk(dir)) {
            return s.filter(Files::isRegularFile).filter(f -> NAME.matcher(f.getFileName().toString()).matches()).sorted().toList();
        }
    }

    private static Path manifestOf(Path gz) {
        String n = gz.getFileName().toString();
        return gz.resolveSibling(n.substring(0, n.length() - ".ndjson.gz".length()) + ".json");
    }

    private static void writeManifest(Path manifest, ObjectNode m) throws IOException {
        Path tmp = manifest.resolveSibling(manifest.getFileName() + ".tmp");
        try (FileChannel c = FileChannel.open(tmp, StandardOpenOption.CREATE, StandardOpenOption.WRITE, StandardOpenOption.TRUNCATE_EXISTING)) {
            c.write(java.nio.ByteBuffer.wrap((Json.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(m) + "\n").getBytes(StandardCharsets.UTF_8)));
            c.force(true);
        }
        Files.move(tmp, manifest, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        syncDir(manifest.getParent());
    }

    private static void syncDir(Path d) {
        try (FileChannel c = FileChannel.open(d, StandardOpenOption.READ)) {
            c.force(true);
        } catch (IOException | UnsupportedOperationException e) {
            // Windows can't open a folder this way; the rename itself is still atomic there
        }
    }
}
