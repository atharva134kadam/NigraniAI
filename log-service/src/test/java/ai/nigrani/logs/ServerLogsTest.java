package ai.nigrani.logs;

import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ServerLogsTest {

    private static final ZoneId UTC = ZoneOffset.UTC;

    @Test
    void readsTheTimesDatabasesWrite() {
        Instant t = Instant.parse("2026-12-21T10:15:02Z");
        assertEquals(t, ServerLogs.time("2026-12-21 10:15:02 UTC", UTC));
        assertEquals(t.plusMillis(123), ServerLogs.time("2026-12-21 10:15:02.123 UTC", UTC));
        assertEquals(t, ServerLogs.time("2026-12-21 15:45:02 IST", UTC));
        assertEquals(t, ServerLogs.time("2026-12-21 15:45:02+0530", UTC));
        assertEquals(t, ServerLogs.time("2026-12-21 15:45:02 +05:30", UTC));
        assertEquals(t, ServerLogs.time("2026-12-21T10:15:02.000000Z", UTC));
        assertEquals(t, ServerLogs.time("20261221 15:45:02", ZoneOffset.ofHoursMinutes(5, 30)), "no zone written: ?tz");
        assertEquals(t, ServerLogs.time("261221 10:15:02", UTC));
        assertEquals(t, ServerLogs.time("1797848102", UTC));
        assertEquals(t, ServerLogs.time("1797848102000000", UTC), "Aurora writes microseconds");
        assertNull(ServerLogs.time("2026-12-21 10:15:02 XYZT", UTC));
        assertNull(ServerLogs.time("yesterday", UTC));
        assertEquals(ZoneId.of("Asia/Kolkata"), ServerLogs.zoneOf("Asia/Kolkata", UTC));
        assertNull(ServerLogs.zoneOf("Mars/Base", UTC));
    }

    @Test
    void readsShipperBodies() throws Exception {
        // Fluent Bit json, Fluent Bit json_lines, Vector json, plain text.
        assertEquals(List.of("a", "b"), ServerLogs.records("[{\"date\":1.0,\"log\":\"a\"},{\"date\":2.0,\"log\":\"b\"}]".getBytes(StandardCharsets.UTF_8)));
        assertEquals(List.of("a", "b"), ServerLogs.records("{\"log\":\"a\"}\n{\"log\":\"b\"}\n".getBytes(StandardCharsets.UTF_8)));
        assertEquals(List.of("a"), ServerLogs.records("{\"message\":\"a\",\"file\":\"/var/log/x.log\",\"host\":\"db1\"}".getBytes(StandardCharsets.UTF_8)));
        assertEquals(List.of("[a] one", "two"), ServerLogs.records("[a] one\ntwo\n".getBytes(StandardCharsets.UTF_8)));
        List<Object> jsonlog = ServerLogs.records("{\"timestamp\":\"x\",\"error_severity\":\"LOG\",\"message\":\"m\"}".getBytes(StandardCharsets.UTF_8));
        assertTrue(jsonlog.get(0) instanceof com.fasterxml.jackson.databind.JsonNode, "a jsonlog record is kept whole, not just its message");
    }

    @Test
    void housekeepingStatementsAreNotActivity() {
        assertNull(ServerLogs.query("BEGIN", "a", "b", "postgres"));
        assertNull(ServerLogs.query("SET NAMES utf8mb4;", "a", "b", "mysql"));
        assertNull(ServerLogs.query("/* ping */ SHOW VARIABLES", "a", "b", "mysql"));
        assertEquals("SELECT", ServerLogs.query("WITH x AS (SELECT 1) SELECT * FROM x", "a", "b", "p").get("operation").asText());
        assertEquals("INSERT", ServerLogs.query("REPLACE INTO t VALUES (1)", "a", "b", "p").get("operation").asText());
    }
}
