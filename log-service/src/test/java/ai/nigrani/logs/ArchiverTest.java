package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.stream.Stream;
import java.util.zip.GZIPInputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * The archive, against the ClickHouse from docker-compose.yml (NIGRANI_TEST_CLICKHOUSE=1; skipped otherwise).
 * Every test uses its own client id and archive folder, so real data is never touched.
 */
class ArchiverTest {

    static ClickHouseSink ch;
    static final LocalDate TODAY = LocalDate.now(ZoneOffset.UTC);

    @TempDir
    Path dir;
    String client;

    @BeforeAll
    static void connect() throws Exception {
        assumeTrue("1".equals(System.getenv("NIGRANI_TEST_CLICKHOUSE")), "set NIGRANI_TEST_CLICKHOUSE=1 to run against ClickHouse");
        ch = new ClickHouseSink("http://localhost:8123", "nigrani", "nigrani-local", Path.of("target/dead")).ensureSchema();
    }

    @BeforeEach
    void newClient() {
        client = "archtest-" + UUID.randomUUID().toString().substring(0, 8);
    }

    @org.junit.jupiter.api.AfterEach
    void removeTestRows() throws Exception {
        if (ch != null) ch.query("DELETE FROM " + ClickHouseSink.TABLE + " WHERE client_id = {c:String}", Map.of("c", client));
    }

    Archiver archiver() {
        return new Archiver(ch, dir, 90, 400, Clock.systemUTC());
    }

    /** Store one log line for {@code daysAgo} days back, as the writer would. Returns its id. */
    String log(int daysAgo, String message) throws Exception {
        String at = TODAY.minusDays(daysAgo).atTime(10, 15, 30, 123_000_000).toInstant(ZoneOffset.UTC).toString();
        ObjectNode in = LogMapper.identity().map(Json.MAPPER.readTree(
                "{\"logged_at\":\"" + at + "\",\"service\":\"checkout\",\"level\":\"INFO\",\"kind\":\"request\",\"http_status\":200,"
                        + "\"message\":\"" + message + "\",\"details\":{\"order\":42}}"));
        ObjectNode out = LogValidator.finish(in, Instant.now());
        Sink.Row row = new Sink.Row(client, out.get("id").asText(), out.toString());
        assertEquals(1, ch.write(List.of(row)));
        return row.id();
    }

    long inClickHouse(int minDaysAgo) throws Exception {
        return Long.parseLong(ch.query("SELECT count() FROM " + ClickHouseSink.TABLE + " WHERE client_id = {c:String} AND logged_at < now() - INTERVAL {d:UInt32} DAY",
                Map.of("c", client, "d", String.valueOf(minDaysAgo))).strip());
    }

    long allInClickHouse() throws Exception {
        return Long.parseLong(ch.query("SELECT count() FROM " + ClickHouseSink.TABLE + " WHERE client_id = {c:String}", Map.of("c", client)).strip());
    }

    List<Path> files(String suffix) throws Exception {
        try (Stream<Path> s = Files.walk(dir)) {
            return s.filter(f -> f.getFileName().toString().endsWith(suffix)).sorted().toList();
        }
    }

    static List<JsonNode> lines(Path gz) throws Exception {
        List<JsonNode> out = new ArrayList<>();
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new GZIPInputStream(Files.newInputStream(gz)), StandardCharsets.UTF_8))) {
            for (String l; (l = r.readLine()) != null; ) out.add(Json.MAPPER.readTree(l));
        }
        return out;
    }

    @Test
    void movesOldDaysToFilesAndLeavesRecentLogs() throws Exception {
        String a = log(100, "card 4111 1111 1111 1111 paid"), b = log(100, "second"), c = log(120, "older");
        log(10, "recent");
        log(89, "inside the 90 days");

        Archiver.Result r = archiver().run(client, false);

        assertEquals(2, r.files());
        assertEquals(3, r.rows());
        assertEquals(0, inClickHouse(90), "archived rows are gone from ClickHouse");
        assertEquals(2, allInClickHouse(), "logs inside the 90 days stay");

        List<Path> gz = files(".ndjson.gz");
        assertEquals(2, gz.size());
        LocalDate d100 = TODAY.minusDays(100);
        Path day100 = gz.stream().filter(f -> f.getFileName().toString().startsWith(d100.toString())).findFirst().orElseThrow();
        assertEquals(dir.resolve(client).resolve(String.format("%04d", d100.getYear())).resolve(String.format("%02d", d100.getMonthValue())), day100.getParent());

        List<JsonNode> rows = lines(day100);
        assertEquals(List.of(a, b).stream().sorted().toList(), rows.stream().map(n -> n.get("id").asText()).sorted().toList());
        JsonNode first = rows.stream().filter(n -> n.get("id").asText().equals(a)).findFirst().orElseThrow();
        assertEquals("card [CARD] paid", first.get("message").asText(), "archived as stored: masked");
        assertEquals(42, first.get("details").get("order").asInt(), "details is an object again");
        assertTrue(first.get("logged_at").asText().matches("\\d{4}-\\d\\d-\\d\\dT10:15:30\\.123Z"), first.get("logged_at").asText());
        assertEquals(200, first.get("http_status").asInt());

        JsonNode m = Json.MAPPER.readTree(Files.readString(Path.of(day100.toString().replace(".ndjson.gz", ".json"))));
        assertEquals("done", m.get("status").asText());
        assertEquals(2, m.get("rows").asInt());
        assertEquals(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(day100))), m.get("sha256").asText());
        assertTrue(lines(gz.stream().filter(f -> f != day100).findFirst().orElseThrow()).get(0).get("id").asText().equals(c));
    }

    @Test
    void runningAgainChangesNothing() throws Exception {
        log(100, "one");
        archiver().run(client, false);
        Archiver.Result again = archiver().run(client, false);
        assertEquals(0, again.files());
        assertEquals(1, files(".ndjson.gz").size());
    }

    @Test
    void aLateLineForAnArchivedDayGoesInANewFile() throws Exception {
        log(100, "first");
        archiver().run(client, false);
        Path firstFile = files(".ndjson.gz").get(0);
        byte[] before = Files.readAllBytes(firstFile);

        String late = log(100, "arrived late");
        Archiver.Result r = archiver().run(client, false);
        assertEquals(1, r.files());
        assertEquals(2, files(".ndjson.gz").size());
        assertTrue(java.util.Arrays.equals(before, Files.readAllBytes(firstFile)), "an archived file is never rewritten");
        Path second = files(".ndjson.gz").stream().filter(f -> !f.equals(firstFile)).findFirst().orElseThrow();
        assertEquals(late, lines(second).get(0).get("id").asText());
        assertEquals(0, allInClickHouse());
    }

    @Test
    void aCrashBeforeTheDeleteIsFinishedNextTimeWithoutDuplicates() throws Exception {
        log(100, "one");
        log(100, "two");
        Archiver crashing = archiver();
        crashing.crashBeforeDelete = true;
        assertThrows(java.io.IOException.class, () -> crashing.run(client, false));
        assertEquals(2, allInClickHouse(), "nothing deleted yet");
        assertTrue(Files.readString(files(".json").get(0)).contains("\"written\""));

        Archiver.Result r = archiver().run(client, false);
        assertEquals(1, r.resumed());
        assertEquals(0, r.files(), "the rows are not archived a second time");
        assertEquals(0, allInClickHouse());
        assertEquals(1, files(".ndjson.gz").size());
        assertEquals(2, lines(files(".ndjson.gz").get(0)).size());
        assertTrue(Files.readString(files(".json").get(0)).contains("\"done\""));
    }

    @Test
    void aHalfWrittenFileIsDroppedAndRedone() throws Exception {
        log(100, "one");
        LocalDate d = TODAY.minusDays(100);
        Path month = dir.resolve(client).resolve(String.format("%04d", d.getYear())).resolve(String.format("%02d", d.getMonthValue()));
        Files.createDirectories(month);
        Files.writeString(month.resolve(d + "_20260101T000000000Z.ndjson.gz"), "cut off");           // no manifest
        Files.writeString(month.resolve(d + "_20260101T000000001Z.ndjson.gz.tmp"), "cut off");

        Archiver.Result r = archiver().run(client, false);
        assertEquals(1, r.files());
        assertEquals(1, files(".ndjson.gz").size());
        assertEquals(1, lines(files(".ndjson.gz").get(0)).size());
        assertEquals(0, files(".tmp").size());
    }

    @Test
    void filesPastTheKeepTimeAreRemoved() throws Exception {
        Path month = dir.resolve(client).resolve("2025").resolve("01");
        Files.createDirectories(month);
        LocalDate old = TODAY.minusDays(401), kept = TODAY.minusDays(399);
        for (LocalDate d : List.of(old, kept)) {
            Files.writeString(month.resolve(d + "_20260101T000000000Z.ndjson.gz"), "x");
            Files.writeString(month.resolve(d + "_20260101T000000000Z.json"), "{\"status\":\"done\"}");
        }
        Archiver.Result r = archiver().run(client, false);
        assertEquals(1, r.pruned());
        assertFalse(Files.exists(month.resolve(old + "_20260101T000000000Z.ndjson.gz")));
        assertTrue(Files.exists(month.resolve(kept + "_20260101T000000000Z.ndjson.gz")));
    }

    @Test
    void dryRunOnlyLists() throws Exception {
        log(100, "one");
        Archiver.Result r = archiver().run(client, true);
        assertEquals(List.of(client + " " + TODAY.minusDays(100)), r.days());
        assertEquals(1, allInClickHouse());
        assertFalse(Files.exists(dir.resolve(client)));
    }

    /**
     * The S3 copy, against MinIO (NIGRANI_TEST_S3_ENDPOINT, e.g. http://localhost:9000, bucket nigrani-test,
     * user/password from NIGRANI_TEST_S3_KEY / NIGRANI_TEST_S3_SECRET).
     */
    @Test
    void filesAreCopiedToS3AndPrunedThereToo() throws Exception {
        String endpoint = System.getenv("NIGRANI_TEST_S3_ENDPOINT");
        assumeTrue(endpoint != null, "set NIGRANI_TEST_S3_ENDPOINT to run against MinIO");
        S3Copy s3 = new S3Copy("nigrani-test", "us-east-1", "t-" + client, "STANDARD", endpoint,
                System.getenv("NIGRANI_TEST_S3_KEY"), System.getenv("NIGRANI_TEST_S3_SECRET"), null);
        log(100, "one");
        log(100, "two");

        Archiver.Result r = archiver().withS3(s3).run(client, false);
        assertEquals(1, r.files());
        assertEquals(1, r.copied());
        assertEquals(0, r.copyPending());
        Path gz = files(".ndjson.gz").get(0);
        Path manifest = files(".json").get(0);
        String gzKey = s3.key(dir.relativize(gz).toString()), mKey = s3.key(dir.relativize(manifest).toString());
        assertEquals(Files.size(gz), s3.size(gzKey));
        assertTrue(s3.size(mKey) > 0);
        JsonNode m = Json.MAPPER.readTree(manifest.toFile());
        assertEquals("copied", m.get("s3").asText());
        assertEquals(gzKey, m.get("s3_key").asText());

        // a second run copies nothing again
        assertEquals(0, archiver().withS3(s3).run(client, false).copied());

        // S3 down: the archive still works, the copy waits for the next run
        log(101, "three");
        S3Copy down = new S3Copy("nigrani-test", "us-east-1", "t-" + client, "STANDARD", "http://127.0.0.1:9",
                "k", "s", null);
        Archiver.Result r2 = archiver().withS3(down).run(client, false);
        assertEquals(1, r2.files());
        assertEquals(1, r2.copyPending());
        assertEquals(1, archiver().withS3(s3).run(client, false).copied());

        // past the keep time: gone from S3 first, then locally
        Archiver old = new Archiver(ch, dir, 90, 365, Clock.offset(Clock.systemUTC(), java.time.Duration.ofDays(300))).withS3(s3);
        Archiver.Result r3 = old.run(client, false);
        assertEquals(2, r3.pruned());
        assertEquals(-1, s3.size(gzKey));
        assertEquals(-1, s3.size(mKey));
        assertEquals(0, files(".ndjson.gz").size());
    }

    @Test
    void keepingLessThanAYearIsRefused() {
        assertThrows(IllegalArgumentException.class, () -> new Archiver(ch, dir, 90, 300, Clock.systemUTC()));
    }
}
