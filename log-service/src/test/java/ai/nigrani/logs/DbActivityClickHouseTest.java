package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.stream.Stream;
import java.util.zip.GZIPInputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Database activity (contract C9) in the ClickHouse from docker-compose.yml: stored in its own table, kept
 * apart by client, written once, archived, and the wizard's test lines removed after a day.
 * Runs when NIGRANI_TEST_CLICKHOUSE=1; each test uses its own client id and archive folder.
 */
class DbActivityClickHouseTest {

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
        client = "dbtest-" + UUID.randomUUID().toString().substring(0, 8);
    }

    @AfterEach
    void removeTestRows() throws Exception {
        if (ch == null) return;
        for (String t : ClickHouseSink.TABLES) ch.query("DELETE FROM " + t + " WHERE client_id = {c:String}", Map.of("c", client));
    }

    Sink.Row dbRow(String forClient, int daysAgo, String source, String sql) throws Exception {
        return dbRow(forClient, daysAgo, source, sql, Instant.now());
    }

    Sink.Row dbRow(String forClient, int daysAgo, String source, String sql, Instant ingested) throws Exception {
        String at = TODAY.minusDays(daysAgo).atTime(9, 16, 40, 511_000_000).toInstant(ZoneOffset.UTC).toString();
        ObjectNode in = LogMapper.identity().map(Json.MAPPER.readTree(
                "{\"logged_at\":\"" + at + "\",\"service\":\"hotel_db\",\"level\":\"INFO\",\"kind\":\"db\",\"event\":\"db_query\","
                        + "\"operation\":\"SELECT\",\"db_table\":\"public.guests\",\"db_user\":\"reports_user\",\"row_count\":3,\"duration_ms\":12,"
                        + "\"sql_template\":" + Json.MAPPER.writeValueAsString(sql) + ",\"details\":{\"statement_id\":41}}"));
        ObjectNode out = DbValidator.finish(in, ingested, source);
        return new Sink.Row(forClient, out.get("id").asText(), out.toString(), IngestService.DATABASE);
    }

    Sink.Row appRow(int daysAgo, String source) throws Exception {
        return appRow(daysAgo, source, Instant.now());
    }

    Sink.Row appRow(int daysAgo, String source, Instant ingested) throws Exception {
        String at = TODAY.minusDays(daysAgo).atTime(10, 0).toInstant(ZoneOffset.UTC).toString();
        ObjectNode in = LogMapper.identity().map(Json.MAPPER.readTree(
                "{\"logged_at\":\"" + at + "\",\"service\":\"booking-api\",\"level\":\"INFO\",\"kind\":\"request\",\"message\":\"GET /rooms 200\"}"));
        ObjectNode out = LogValidator.finish(in, ingested, source);
        return new Sink.Row(client, out.get("id").asText(), out.toString());
    }

    List<JsonNode> rows(String table, String forClient) throws Exception {
        String out = ch.query("SELECT * FROM " + table + " FINAL WHERE client_id = {c:String} ORDER BY logged_at FORMAT JSONEachRow", Map.of("c", forClient));
        return out.lines().filter(l -> !l.isBlank()).map(l -> {
            try {
                return Json.MAPPER.readTree(l);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }).toList();
    }

    @Test
    void storesDatabaseActivityOnceInItsOwnTable() throws Exception {
        Sink.Row db = dbRow(client, 0, "app", "SELECT * FROM public.guests WHERE phone = '9876543210'");
        Sink.Row app = appRow(0, "app");
        assertEquals(2, ch.write(List.of(db, app)));
        assertEquals(0, ch.write(List.of(db, app)), "a replayed batch is skipped in both tables");

        List<JsonNode> stored = rows(ClickHouseSink.DB_TABLE, client);
        assertEquals(1, stored.size());
        JsonNode r = stored.get(0);
        assertEquals(db.id(), r.get("id").asText());
        assertEquals("SELECT * FROM public.guests WHERE phone = ?", r.get("sql_template").asText());
        assertEquals(SqlTemplate.fingerprint(r.get("sql_template").asText()), r.get("query_fingerprint").asText());
        assertEquals("app", r.get("source").asText());
        assertEquals(3, r.get("row_count").asInt());
        assertFalse(r.get("slow").asBoolean());
        assertEquals("ok", r.get("status").asText());
        assertEquals(41, Json.MAPPER.readTree(r.get("details").asText()).get("statement_id").asInt());

        List<JsonNode> activity = rows(ClickHouseSink.TABLE, client);
        assertEquals(1, activity.size(), "the app line went to activity_logs, not database_logs");
        assertEquals("app", activity.get(0).get("source").asText());
    }

    @Test
    void clientsNeverSeeEachOthersActivity() throws Exception {
        String other = client + "-b";
        try {
            assertEquals(2, ch.write(List.of(dbRow(client, 0, "app", "SELECT 1"), dbRow(other, 0, "app", "SELECT 2"))));
            assertEquals(1, rows(ClickHouseSink.DB_TABLE, client).size());
            assertEquals(1, rows(ClickHouseSink.DB_TABLE, other).size());
        } finally {
            ch.query("DELETE FROM " + ClickHouseSink.DB_TABLE + " WHERE client_id = {c:String}", Map.of("c", other));
        }
    }

    @Test
    void archivesOldDatabaseActivityInItsOwnFiles() throws Exception {
        Sink.Row old = dbRow(client, 100, "app", "SELECT * FROM public.guests WHERE id = 5");
        Sink.Row recent = dbRow(client, 3, "app", "SELECT 1");
        Sink.Row oldApp = appRow(100, "app");
        assertEquals(3, ch.write(List.of(old, recent, oldApp)));

        Archiver a = new Archiver(ch, dir, 90, 400, Clock.systemUTC());
        Archiver.Result dry = a.run(client, true);
        String day = TODAY.minusDays(100).toString();
        assertTrue(dry.days().contains(client + " " + day), dry.days().toString());
        assertTrue(dry.days().contains(client + " " + day + " database"), dry.days().toString());

        Archiver.Result r = a.run(client, false);
        assertEquals(2, r.files());
        assertEquals(2, r.rows());
        assertEquals(List.of(recent.id()), rows(ClickHouseSink.DB_TABLE, client).stream().map(n -> n.get("id").asText()).toList());

        Path file;
        try (Stream<Path> s = Files.walk(dir)) {
            file = s.filter(p -> p.getFileName().toString().matches(day + "_database_.*\\.ndjson\\.gz")).findFirst().orElseThrow();
        }
        try (BufferedReader in = new BufferedReader(new InputStreamReader(new GZIPInputStream(Files.newInputStream(file)), StandardCharsets.UTF_8))) {
            List<String> lines = in.lines().filter(l -> !l.isBlank()).toList();
            assertEquals(1, lines.size());
            JsonNode archived = Json.MAPPER.readTree(lines.get(0));
            assertEquals(old.id(), archived.get("id").asText());
            assertEquals("SELECT * FROM public.guests WHERE id = ?", archived.get("sql_template").asText());
            assertTrue(archived.get("details").isObject(), "details archived as an object again");
        }
        JsonNode manifest = Json.MAPPER.readTree(file.resolveSibling(file.getFileName().toString().replace(".ndjson.gz", ".json")).toFile());
        assertEquals("nigrani.database_logs", manifest.get("table").asText());
        assertEquals("done", manifest.get("status").asText());
    }

    @Test
    void dropsTheWizardsTestLinesAfterADay() throws Exception {
        Instant twoDaysAgo = Instant.now().minus(java.time.Duration.ofDays(2));
        Sink.Row oldTest = dbRow(client, 3, "test", "SELECT 1", twoDaysAgo);
        Sink.Row newTest = dbRow(client, 0, "test", "SELECT 3");
        Sink.Row keep = dbRow(client, 3, "app", "SELECT 2", twoDaysAgo);
        Sink.Row oldAppTest = appRow(3, "test", twoDaysAgo);
        assertEquals(4, ch.write(List.of(oldTest, newTest, keep, oldAppTest)));
        new Archiver(ch, dir, 90, 400, Clock.systemUTC()).run(client, false);
        assertEquals(List.of(keep.id(), newTest.id()), rows(ClickHouseSink.DB_TABLE, client).stream().map(n -> n.get("id").asText()).toList(),
                "test lines older than a day are gone; app lines and today's test line stay");
        assertEquals(0, rows(ClickHouseSink.TABLE, client).size());
    }
}
