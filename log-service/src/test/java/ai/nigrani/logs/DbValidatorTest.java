package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class DbValidatorTest {

    private static final Instant NOW = Instant.parse("2027-01-19T09:16:00Z");
    private static final Path EXAMPLES = Path.of("..", "docs", "contracts", "examples");

    private static ObjectNode line(String json) throws Exception {
        return LogMapper.identity().map(Json.MAPPER.readTree(json));
    }

    private static final String OK = "{\"logged_at\":\"2027-01-19T09:15:02.120Z\",\"service\":\"booking-api\",\"level\":\"INFO\",\"kind\":\"db\","
            + "\"event\":\"db_query\",\"operation\":\"select\",\"db_table\":\"public.guests\",\"db_user\":\"app_backend\",\"row_count\":12}";

    private static ObjectNode finish(String json) throws Exception {
        return DbValidator.finish(line(json), NOW, "app");
    }

    private static String with(String extra) {
        return OK.substring(0, OK.length() - 1) + "," + extra + "}";
    }

    @Test
    void completesALineInColumnOrder() throws Exception {
        ObjectNode out = finish(OK);
        List<String> cols = new ArrayList<>();
        out.fieldNames().forEachRemaining(cols::add);
        assertEquals(DbLogFormat.COLUMNS, cols);
        assertTrue(out.get("id").asText().startsWith("ls-"));
        assertEquals("app", out.get("source").asText());
        assertEquals("SELECT", out.get("operation").asText());
        assertEquals("ok", out.get("status").asText());
        assertFalse(out.get("slow").asBoolean());
        assertEquals("SELECT on public.guests by app_backend, 12 rows", out.get("message").asText(), "built when not sent");
        assertFalse(out.has("kind"), "every row in this table is db");
        assertEquals("pending", out.get("processing_status").asText());
    }

    @Test
    void theContractExampleFromAnAppIsStoredAsShown() throws Exception {
        JsonNode input = Json.MAPPER.readTree(Files.readAllLines(EXAMPLES.resolve("db-activity.input.ndjson")).get(0)).get("body");
        JsonNode want = Json.MAPPER.readTree(Files.readAllLines(EXAMPLES.resolve("db-activity.stored.ndjson")).get(0));
        ObjectNode out = DbValidator.finish(LogMapper.identity().map(input), NOW, "app");
        for (String f : List.of("source", "service", "level", "event", "operation", "db_table", "tables", "db_user", "row_count",
                "duration_ms", "slow", "status", "sql_template", "query_fingerprint", "trace_id", "risk_indicators", "pii_masked", "message", "details")) {
            assertEquals(want.get(f), out.get(f), f);
        }
    }

    @Test
    void neverKeepsValuesOrRawStatements() throws Exception {
        ObjectNode out = finish(with("\"sql_template\":\"SELECT * FROM guests WHERE phone = '9876543210'\""));
        assertEquals("SELECT * FROM guests WHERE phone = ?", out.get("sql_template").asText());
        assertEquals(SqlTemplate.fingerprint("SELECT * FROM guests WHERE phone = ?"), out.get("query_fingerprint").asText());

        out = finish(with("\"statement\":\"DELETE FROM p WHERE email = 'asha.patil@gmail.com'\",\"parameters\":[\"x\"]"));
        assertEquals("DELETE FROM p WHERE email = ?", out.get("sql_template").asText(), "a raw statement sent another way");
        assertFalse(out.get("details").has("statement"));
        assertFalse(out.get("details").has("parameters"));
        assertFalse(out.toString().contains("asha"));

        out = finish(with("\"sql_template\":\"SELECT * FROM t WHERE a = 'unclosed\""));
        assertNull(out.get("sql_template").textValue());
        assertNull(out.get("query_fingerprint").textValue());
        assertTrue(out.at("/details/sql_unparsed").asBoolean());
        assertFalse(out.toString().contains("unclosed"));
    }

    @Test
    void masksPersonalDataAndTagsTheLine() throws Exception {
        ObjectNode out = finish(with("\"message\":\"lookup for asha.patil@gmail.com\",\"details\":{\"called\":\"+91 9876543210\"}"));
        assertEquals("lookup for [EMAIL]", out.get("message").asText());
        assertTrue(out.get("pii_masked").asBoolean());
        assertEquals("[\"email\",\"phone\"]", out.get("masked_pii_types").toString());
        assertEquals("[\"pii_pattern_masked\"]", out.get("risk_indicators").toString());

        ObjectNode test = DbValidator.finish(line(with("\"message\":\"lookup for asha.patil@gmail.com\"")), NOW, "test");
        assertTrue(test.get("pii_masked").asBoolean());
        assertEquals("[]", test.get("risk_indicators").toString(), "never on the wizard's test lines");

        ObjectNode claimed = finish(with("\"risk_indicators\":[\"pii_pattern_masked\",\"bulk_export\"]"));
        assertEquals("[\"bulk_export\"]", claimed.get("risk_indicators").toString(), "a client can't set the tag itself");
    }

    @Test
    void failuresAndSlowStatements() throws Exception {
        ObjectNode out = finish(with("\"sql_state\":\"42501\",\"duration_ms\":2500"));
        assertEquals("error", out.get("status").asText());
        assertEquals("ERROR", out.get("level").asText(), "a failed statement is never INFO");
        assertTrue(out.get("slow").asBoolean());
        assertTrue(out.get("message").asText().endsWith("failed (42501)"));
        assertEquals("ok", finish(with("\"sql_state\":\"00000\"")).get("status").asText());
    }

    @Test
    void activityOnlyFieldsGoToDetails() throws Exception {
        ObjectNode out = finish(with("\"http_status\":200,\"route\":\"/guests\",\"source\":\"pgaudit\""));
        assertEquals(200, out.at("/details/http_status").asInt());
        assertEquals("/guests", out.at("/details/route").asText());
        assertEquals("pgaudit", out.at("/details/client_source").asText(), "the client's own source is kept, not used");
        assertEquals("app", out.get("source").asText());
    }

    @Test
    void schemaChanges() throws Exception {
        ObjectNode out = finish("{\"logged_at\":\"2027-01-19T09:20:01Z\",\"service\":\"postgres\",\"level\":\"INFO\",\"kind\":\"db\",\"event\":\"db_schema_change\","
                + "\"operation\":\"DDL\",\"db_table\":\"public.guests\",\"db_user\":\"postgres\",\"schema_change\":\"add_column\",\"schema_column\":\"passport_no\",\"column_type\":\"text\"}");
        assertEquals("DDL on public.guests by postgres: add column passport_no", out.get("message").asText());
        assertThrows(LogValidator.Rejected.class, () -> finish(OK.replace("db_query", "db_schema_change")));
    }

    @Test
    void rejectsBadLines() {
        assertThrows(LogValidator.Rejected.class, () -> finish(OK.replace(",\"operation\":\"select\"", "")));
        assertThrows(LogValidator.Rejected.class, () -> finish(OK.replace("select", "READ")));
        assertThrows(LogValidator.Rejected.class, () -> finish(OK.replace("db_query", "query")));
        assertThrows(LogValidator.Rejected.class, () -> finish(with("\"row_count\":-1").replace("\"row_count\":12,", "")));
        assertThrows(LogValidator.Rejected.class, () -> finish(with("\"sql_state\":\"4250\"")));
        assertThrows(LogValidator.Rejected.class, () -> finish(with("\"status\":\"failed\"")));
        assertThrows(LogValidator.Rejected.class, () -> finish(with("\"slow\":\"yes\"")));
        assertThrows(LogValidator.Rejected.class, () -> finish(OK.replace("2027-01-19T09:15:02.120Z", "2027-01-25T00:00:00Z")));
    }
}
