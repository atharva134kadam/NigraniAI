package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Runs against the ClickHouse from docker-compose.yml when NIGRANI_TEST_CLICKHOUSE=1
 * (mvn test with that variable set); skipped otherwise, so the build works without Docker.
 * Each run uses its own client id, so it never touches other data.
 */
class ClickHouseSinkTest {

    static ClickHouseSink sink;
    static String client;

    @TempDir
    static Path tmp;

    @BeforeAll
    static void connect() throws Exception {
        assumeTrue("1".equals(System.getenv("NIGRANI_TEST_CLICKHOUSE")), "set NIGRANI_TEST_CLICKHOUSE=1 to run against ClickHouse");
        sink = new ClickHouseSink("http://localhost:8123", "nigrani", "nigrani-local", tmp.resolve("dead")).ensureSchema();
        client = "test-" + UUID.randomUUID().toString().substring(0, 8);
    }

    @org.junit.jupiter.api.AfterAll
    static void removeTestRows() throws Exception {
        if (sink != null) sink.query("DELETE FROM " + ClickHouseSink.TABLE + " WHERE client_id = {c:String}", Map.of("c", client));
    }

    private static Sink.Row row(String message) throws Exception {
        ObjectNode in = LogMapper.identity().map(Json.MAPPER.readTree(
                "{\"logged_at\":\"2026-12-03T09:00:00.123Z\",\"service\":\"api-gateway\",\"level\":\"WARN\",\"kind\":\"request\","
                        + "\"http_status\":503,\"message\":\"" + message + "\",\"details\":{\"region\":\"ap-south-1\"}}"));
        ObjectNode out = LogValidator.finish(in, Instant.now());
        return new Sink.Row(client, out.get("id").asText(), out.toString());
    }

    private static List<JsonNode> stored() throws Exception {
        String out = sink.query("SELECT * FROM " + ClickHouseSink.TABLE + " FINAL WHERE client_id = {c:String} ORDER BY id FORMAT JSONEachRow", Map.of("c", client));
        return out.lines().filter(l -> !l.isBlank()).map(l -> {
            try {
                return Json.MAPPER.readTree(l);
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }).toList();
    }

    @Test
    void storesEachRowOnceWithAllFields() throws Exception {
        Sink.Row a = row("upstream timeout for priya@gmail.com"), b = row("second");
        assertEquals(2, sink.write(List.of(a, b)));
        assertEquals(0, sink.write(List.of(a, b)), "a replayed batch is skipped");
        assertEquals(1, sink.write(List.of(a, b, row("third"))));
        List<JsonNode> rows = stored();
        assertEquals(3, rows.size());
        JsonNode first = rows.stream().filter(r -> r.get("id").asText().equals(a.id())).findFirst().orElseThrow();
        assertEquals("upstream timeout for [EMAIL]", first.get("message").asText());
        assertEquals(503, first.get("http_status").asInt());
        assertEquals("2026-12-03 09:00:00.123", first.get("logged_at").asText());
        assertTrue(first.get("pii_masked").asBoolean());
        assertEquals("ap-south-1", Json.MAPPER.readTree(first.get("details").asText()).get("region").asText());
    }

    @Test
    void setsAsideARowClickHouseRefuses() throws Exception {
        Sink.Row good = row("fine");
        ObjectNode broken = (ObjectNode) Json.MAPPER.readTree(row("broken").json());
        broken.put("logged_at", "not a time");                   // ClickHouse cannot parse it
        // (an out-of-range number is NOT refused: ClickHouse wraps it. The validator stops those earlier.)
        Sink.Row bad = new Sink.Row(client, broken.get("id").asText(), broken.toString());
        assertEquals(1, sink.write(List.of(good, bad)));
        Path dead = tmp.resolve("dead").resolve(client + ".ndjson");
        assertTrue(Files.exists(dead), "the refused row is kept with its reason");
        assertTrue(Files.readString(dead).contains(bad.id()));
    }
}
