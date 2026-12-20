package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SupabaseLogsTest {

    private static final Instant NOW = Instant.parse("2027-01-19T10:00:00Z");

    private static JsonNode row(String json) throws Exception {
        return Json.MAPPER.readTree(json);
    }

    private static ObjectNode stored(SupabaseLogs.Kind k, String json) throws Exception {
        SupabaseLogs.Line l = SupabaseLogs.toLine(k, row(json));
        return l.database() ? DbValidator.finish(l.mapped(), NOW, k.source()) : LogValidator.finish(l.mapped(), NOW, k.source());
    }

    @Test
    void neverAsksForPersonalFields() {
        for (SupabaseLogs.Kind k : SupabaseLogs.Kind.values()) {
            String sql = SupabaseLogs.sql(k, NOW).toLowerCase();
            for (String personal : List.of("email", "remote_addr", "connection_from", "cf.", "user_agent", "ip", "headers", "select *", "phone")) {
                assertFalse(sql.contains(personal), k + " asks for " + personal + ": " + sql);
            }
            assertTrue(sql.contains("from logs where source = '" + k.table + "'"));
            assertTrue(sql.contains("timestamp >= '2027-01-19 10:00:00.000000'"));
            assertTrue(sql.endsWith("limit " + SupabaseLogs.PAGE));
        }
    }

    @Test
    void apiRequests() throws Exception {
        ObjectNode out = stored(SupabaseLogs.Kind.API, """
                {"id":"e1","timestamp":1800350401123456,"method":"get","path":"/rest/v1/guests","status":"503","origin_time":"87","request_id":"r-1","trace_id":"t-1"}""");
        assertEquals("supabase_api", out.get("source").asText());
        assertEquals("request", out.get("kind").asText());
        assertEquals("supabase-api", out.get("service").asText());
        assertEquals("GET /rest/v1/guests 503", out.get("message").asText());
        assertEquals("ERROR", out.get("level").asText());
        assertEquals(503, out.get("http_status").asInt());
        assertEquals(87, out.get("duration_ms").asInt());
        assertEquals("2027-01-19T09:20:01.123456Z", out.get("logged_at").asText());
        assertEquals("t-1", out.get("trace_id").asText());
        assertEquals("r-1", out.at("/details/request_id").asText());
        assertEquals("supabase", out.get("source_file").asText());
        assertEquals("WARN", stored(SupabaseLogs.Kind.API, "{\"id\":\"e2\",\"timestamp\":\"2027-01-19 09:20:01.5\",\"status\":\"404\"}").get("level").asText());
    }

    @Test
    void authEvents() throws Exception {
        ObjectNode out = stored(SupabaseLogs.Kind.AUTH, """
                {"id":"a1","timestamp":"2027-01-19T09:21:00Z","level":"warning","msg":"Invalid login for asha.patil@gmail.com","path":"/token",
                 "method":"POST","status":"400","duration":"12500000","action":"login","actor_id":"6b1f…-uuid"}""");
        assertEquals("supabase_auth", out.get("source").asText());
        assertEquals("security", out.get("kind").asText());
        assertEquals("WARN", out.get("level").asText());
        assertEquals("login", out.get("event").asText());
        assertEquals("Invalid login for [EMAIL]", out.get("message").asText());
        assertEquals("[\"pii_pattern_masked\"]", out.get("risk_indicators").toString(), "Supabase wrote an email into its log");
        assertEquals(13, out.get("duration_ms").asInt(), "nanoseconds to milliseconds");
        assertEquals("/token", out.get("route").asText());
        assertEquals("6b1f…-uuid", out.get("actor_ref").asText());
    }

    @Test
    void postgresErrorsSlowStatementsAndConnections() throws Exception {
        ObjectNode err = stored(SupabaseLogs.Kind.POSTGRES, """
                {"id":"p1","timestamp":1800350402000000,"event_message":"duplicate key value violates unique constraint \\"guests_email_key\\": Key (email)=(asha@x.in) already exists; name 'Asha Patil'",
                 "user_name":"authenticator","error_severity":"ERROR","sql_state":"23505","database_name":"postgres","command_tag":"INSERT"}""");
        assertEquals("supabase_postgres", err.get("source").asText());
        assertEquals("db_error", err.get("event").asText());
        assertEquals("INSERT", err.get("operation").asText());
        assertEquals("error", err.get("status").asText());
        assertEquals("ERROR", err.get("level").asText());
        assertEquals("23505", err.get("sql_state").asText());
        assertEquals("duplicate key value violates unique constraint \"guests_email_key\": Key (email)=(?) already exists; name ?", err.get("message").asText());
        assertFalse(err.toString().contains("Asha"), "values in errors are taken out, names included");

        ObjectNode slow = stored(SupabaseLogs.Kind.POSTGRES, """
                {"id":"p2","timestamp":1800350403000000,"event_message":"duration: 2350.512 ms  statement: SELECT * FROM guests WHERE phone = '9876543210'","user_name":"app","database_name":"postgres"}""");
        assertEquals("db_query", slow.get("event").asText());
        assertEquals("SELECT", slow.get("operation").asText());
        assertEquals(2351, slow.get("duration_ms").asInt());
        assertTrue(slow.get("slow").asBoolean());
        assertEquals("SELECT * FROM guests WHERE phone = ?", slow.get("sql_template").asText());

        ObjectNode conn = stored(SupabaseLogs.Kind.POSTGRES, """
                {"id":"p3","timestamp":1800350404000000,"event_message":"connection authorized: user=reports_user database=postgres","user_name":"reports_user","database_name":"postgres"}""");
        assertEquals("db_connect", conn.get("event").asText());
        assertEquals("CONNECT", conn.get("operation").asText());
        assertEquals("connection by reports_user to postgres", conn.get("message").asText());

        assertNull(SupabaseLogs.toLine(SupabaseLogs.Kind.POSTGRES, row("""
                {"id":"p4","timestamp":1800350404000000,"event_message":"connection authorized: user=supabase_admin database=postgres","user_name":"supabase_admin"}""")),
                "Supabase's own routine connections are not the client's activity");
        assertNull(SupabaseLogs.toLine(SupabaseLogs.Kind.POSTGRES, row("""
                {"id":"p5","timestamp":1800350404000000,"event_message":"checkpoint complete: wrote 12 buffers","error_severity":"LOG"}""")));
        assertNull(SupabaseLogs.toLine(SupabaseLogs.Kind.API, row("{\"id\":\"x\",\"timestamp\":\"not a time\"}")));
    }

    @Test
    void theContractsSupabaseExampleIsStoredAsShown() throws Exception {
        Path ex = Path.of("..", "docs", "contracts", "examples");
        JsonNode body = Json.MAPPER.readTree(Files.readAllLines(ex.resolve("db-activity.input.ndjson")).get(3)).get("body");
        JsonNode want = Json.MAPPER.readTree(Files.readAllLines(ex.resolve("db-activity.stored.ndjson")).get(3));
        // The example shows Supabase's fields as they appear in the log explorer; the puller asks for them by name.
        JsonNode parsed = body.at("/metadata/0/parsed/0");
        ObjectNode row = Json.MAPPER.createObjectNode();
        row.put("id", "sb-1");
        row.set("timestamp", body.get("timestamp"));
        row.set("event_message", body.get("event_message"));
        row.set("user_name", parsed.get("user_name"));
        row.set("database_name", parsed.get("database_name"));
        row.set("error_severity", parsed.get("error_severity"));
        ObjectNode out = stored(SupabaseLogs.Kind.POSTGRES, row.toString());
        for (String f : List.of("logged_at", "source", "service", "level", "event", "operation", "db_table", "tables", "db_user", "sql_template",
                "query_fingerprint", "schema_change", "schema_column", "column_type", "message", "details", "source_file", "pii_masked")) {
            if (f.equals("logged_at")) assertEquals(Instant.parse(want.get(f).asText()), Instant.parse(out.get(f).asText()), f);
            else assertEquals(want.get(f).toString(), out.get(f).toString(), f);
        }
    }

    @Test
    void readsSupabaseTimes() {
        assertEquals(Instant.parse("2027-01-19T09:20:01.123456Z"), SupabaseLogs.time(Json.MAPPER.getNodeFactory().numberNode(1800350401123456L)));
        assertEquals(Instant.parse("2027-01-19T09:20:01.123Z"), SupabaseLogs.time(Json.MAPPER.getNodeFactory().numberNode(1800350401123L)));
        assertEquals(Instant.parse("2027-01-19T09:20:01Z"), SupabaseLogs.time(Json.MAPPER.getNodeFactory().textNode("1800350401")));
        assertEquals(Instant.parse("2027-01-19T09:20:01.5Z"), SupabaseLogs.time(Json.MAPPER.getNodeFactory().textNode("2027-01-19 09:20:01.5")));
        assertEquals(Instant.parse("2027-01-19T09:20:01Z"), SupabaseLogs.time(Json.MAPPER.getNodeFactory().textNode("2027-01-19T14:50:01+05:30")));
        assertNull(SupabaseLogs.time(Json.MAPPER.getNodeFactory().textNode("soon")));
    }
}
