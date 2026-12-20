package ai.nigrani.logs;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LogValidatorTest {

    private static final Instant NOW = Instant.parse("2026-12-03T10:00:00Z");

    private static ObjectNode line(String json) throws Exception {
        return LogMapper.identity().map(Json.MAPPER.readTree(json));
    }

    private static final String OK = "{\"logged_at\":\"2026-12-03T09:00:00Z\",\"service\":\"api-gateway\",\"level\":\"INFO\",\"kind\":\"request\",\"message\":\"GET /health 200\"}";

    @Test
    void completesAValidLineInColumnOrder() throws Exception {
        ObjectNode out = LogValidator.finish(line(OK), NOW);
        List<String> cols = new ArrayList<>();
        out.fieldNames().forEachRemaining(cols::add);
        assertEquals(LogFormat.COLUMNS, cols);
        assertTrue(out.get("id").asText().startsWith("ls-"));
        assertEquals("2026-12-03T10:00:00Z", out.get("ingested_at").asText());
        assertEquals("info", out.get("severity").asText());
        assertEquals("pending", out.get("processing_status").asText());
        assertEquals("log-service", out.get("source_file").asText());
        assertFalse(out.get("pii_masked").asBoolean());
        assertTrue(out.get("risk_indicators").isArray());
    }

    @Test
    void derivesSeverityFromLevel() throws Exception {
        assertEquals("low", LogValidator.finish(line(OK.replace("INFO", "WARN")), NOW).get("severity").asText());
        assertEquals("medium", LogValidator.finish(line(OK.replace("INFO", "ERROR")), NOW).get("severity").asText());
    }

    @Test
    void masksBeforeStoring() throws Exception {
        ObjectNode out = LogValidator.finish(line(OK.replace("GET /health 200", "signup by priya.k@gmail.com 9876543210")
                .replace("}", ",\"route\":\"/users/priya.k@gmail.com\",\"details\":{\"phone\":\"9876543210\"}}")), NOW);
        assertEquals("signup by [EMAIL] [PHONE]", out.get("message").asText());
        assertEquals("/users/[EMAIL]", out.get("route").asText());
        assertEquals("[PHONE]", out.at("/details/phone").asText());
        assertTrue(out.get("pii_masked").asBoolean());
        assertEquals("[\"email\",\"phone\"]", out.get("masked_pii_types").toString());
        assertFalse(out.toString().contains("priya"));
    }

    @Test
    void rejectsBadLines() throws Exception {
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("\"service\":\"api-gateway\",", "")), NOW));
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("INFO", "LOUD")), NOW));
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("request", "gossip")), NOW));
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("2026-12-03T09", "2026-12-09T09")), NOW));
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("}", ",\"http_status\":999}")), NOW));
        assertThrows(LogValidator.Rejected.class, () -> LogValidator.finish(line(OK.replace("}", ",\"actor_type\":\"robot\"}")), NOW));
    }

    @Test
    void truncatesVeryLongMessages() throws Exception {
        ObjectNode out = LogValidator.finish(line(OK.replace("GET /health 200", "x".repeat(10_000))), NOW);
        assertEquals(LogFormat.MAX_MESSAGE_CHARS, out.get("message").asText().length());
        assertTrue(out.at("/details/message_truncated").asBoolean());
    }

    @Test
    void setsTheSourceAndTagsMaskedLines() throws Exception {
        assertEquals("app", LogValidator.finish(line(OK), NOW).get("source").asText());
        assertEquals("import", LogValidator.finish(line(OK), NOW, "import").get("source").asText());
        ObjectNode clean = LogValidator.finish(line(OK), NOW);
        assertEquals(0, clean.get("risk_indicators").size());
        ObjectNode masked = LogValidator.finish(line(OK.replace("GET /health 200", "reset for priya@gmail.com")), NOW);
        assertEquals("[\"pii_pattern_masked\"]", masked.get("risk_indicators").toString());
        ObjectNode claimed = LogValidator.finish(line(OK.replace("}", ",\"risk_indicators\":[\"pii_pattern_masked\"]}")), NOW);
        assertEquals(0, claimed.get("risk_indicators").size(), "only the service sets the tag");
    }

    @Test
    void aClientsOwnSourceIsKeptInDetails() throws Exception {
        ObjectNode out = LogValidator.finish(line(OK.replace("}", ",\"source\":\"pgaudit\"}")), NOW);
        assertEquals("app", out.get("source").asText());
        assertEquals("pgaudit", out.at("/details/client_source").asText());
    }
}
