package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.nio.file.Path;
import java.time.Instant;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LogMapperTest {

    static LogMapper shopsmart() throws Exception {
        return LogMapper.load(Path.of("config/mappings/shopsmart.json"));
    }

    private static JsonNode json(String s) throws Exception {
        return Json.MAPPER.readTree(s);
    }

    @Test
    void mapsShopSmartSpringLog() throws Exception {
        ObjectNode out = shopsmart().map(json("""
                {"@timestamp":"2026-11-25T05:43:25.516+00:00","log.level":"warn","service.name":"customer-service",
                 "event.category":"error","event.action":"retention_sweep_failed",
                 "http":{"request":{"method":"GET"},"response":{"status_code":"500"}},"url.path":"/api/customers",
                 "event.duration_ms":12.6,"message":"sweep failed","log.file":"customer-service.log","log.line":2828,
                 "labels":{"error":"InvalidDataAccessResourceUsageException"},"thread":"main"}"""));
        assertEquals("2026-11-25T05:43:25.516Z", out.get("logged_at").asText());
        assertEquals("WARN", out.get("level").asText());
        assertEquals("customer-service", out.get("service").asText());
        assertEquals("error", out.get("kind").asText());
        assertEquals("retention_sweep_failed", out.get("event").asText());
        assertEquals("GET", out.get("http_method").asText());
        assertEquals(500, out.get("http_status").asInt());
        assertEquals(13, out.get("duration_ms").asInt());
        assertEquals(2828, out.get("line_no").asInt());
        assertEquals("InvalidDataAccessResourceUsageException", out.at("/details/error").asText());
        assertEquals("main", out.at("/details/thread").asText(), "unknown fields are kept in details");
        assertFalse(out.has("http"), "an emptied nested object is not left behind");
    }

    @Test
    void appliesDefaultsAndValueMap() throws Exception {
        LogMapper m = LogMapper.of(json("""
                {"config_version":1,"fields":{"ts":"logged_at","svc":"service","lvl":"level","msg":"message","who":"actor_type"},
                 "defaults":{"kind":"request"},"value_map":{"actor_type":{"patient":"customer"}},"timezone":"Asia/Kolkata"}"""), "test");
        ObjectNode out = m.map(json("{\"ts\":\"2026-11-25 11:13:25,516\",\"svc\":\"clinic-api\",\"lvl\":\"WARNING\",\"msg\":\"hi\",\"who\":\"Patient\"}"));
        assertEquals("2026-11-25T05:43:25.516Z", out.get("logged_at").asText(), "no zone: the mapping's timezone is used");
        assertEquals("WARN", out.get("level").asText());
        assertEquals("request", out.get("kind").asText());
        assertEquals("customer", out.get("actor_type").asText());
    }

    @Test
    void parsesEpochTimes() throws Exception {
        LogMapper m = LogMapper.identity();
        assertEquals(Instant.ofEpochMilli(1764049405516L), m.time(json("1764049405516")));
        assertEquals(Instant.ofEpochSecond(1764049405), m.time(json("1764049405")));
        assertEquals(Instant.ofEpochMilli(1764049405516L), m.time(json("\"1764049405516\"")));
    }

    @Test
    void rejectsBadValues() throws Exception {
        LogMapper m = LogMapper.identity();
        assertThrows(LogMapper.MappingException.class, () -> m.map(json("{\"logged_at\":\"yesterday\"}")));
        assertThrows(LogMapper.MappingException.class, () -> m.map(json("{\"http_status\":\"oops\"}")));
        assertThrows(LogMapper.MappingException.class, () -> m.map(json("[1,2]")));
    }

    @Test
    void clientCannotSetServerOwnedFields() throws Exception {
        ObjectNode out = LogMapper.identity().map(json("{\"id\":\"abc\",\"pii_masked\":true,\"processing_status\":\"done\"}"));
        assertFalse(out.has("id"));
        assertFalse(out.has("pii_masked"));
        assertFalse(out.has("processing_status"));
        assertEquals("abc", out.at("/details/client_log_id").asText());
    }

    @Test
    void badMappingFilesAreRefused() {
        assertThrows(IllegalArgumentException.class, () -> LogMapper.of(json("{\"config_version\":2}"), "x"));
        assertThrows(IllegalArgumentException.class, () -> LogMapper.of(json("{\"config_version\":1,\"fields\":{\"a\":\"nope\"}}"), "x"));
        assertTrue(true);
    }
}
