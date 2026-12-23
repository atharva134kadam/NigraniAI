package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import org.apache.kafka.clients.producer.MockProducer;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.clients.producer.RecordMetadata;
import org.apache.kafka.common.serialization.StringSerializer;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HexFormat;
import java.util.concurrent.Future;
import java.util.zip.GZIPOutputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class IngestServiceTest {

    private static final String LINE = "{\"@timestamp\":\"2026-12-03T09:00:00Z\",\"log.level\":\"info\",\"service.name\":\"api-gateway\",\"event.category\":\"request\",\"message\":\"%s\"}";

    private static ClientRegistry.Client client() throws Exception {
        return new ClientRegistry.Client("shopsmart", HexFormat.of().parseHex("00".repeat(32)), 100_000, LogMapperTest.shopsmart());
    }

    private static byte[] ndjson(int n) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < n; i++) sb.append(LINE.formatted("line " + i)).append('\n');
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    @Test
    void acceptsNdjsonAndQueuesMaskedRows() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "nigrani.logs");
        byte[] body = (new String(ndjson(3), StandardCharsets.UTF_8)
                + LINE.formatted("contact priya@gmail.com") + "\n"
                + "{broken\n"
                + "{\"log.level\":\"info\"}\n").getBytes(StandardCharsets.UTF_8);
        IngestService.Outcome o = svc.ingest(client(), body, null);
        assertEquals(202, o.status());
        assertEquals(4, o.accepted());
        assertEquals(2, o.rejected().size());
        assertEquals(4, o.rejected().get(0).index());
        assertEquals("not valid JSON", o.rejected().get(0).reason());
        assertEquals(4, p.history().size());
        ProducerRecord<String, String> last = p.history().get(3);
        assertEquals("shopsmart", last.key());
        JsonNode row = Json.MAPPER.readTree(last.value());
        assertEquals("contact [EMAIL]", row.get("message").asText());
        assertFalse(last.value().contains("priya"), "personal data never reaches Kafka");
        assertEquals("shopsmart", new String(last.headers().lastHeader("client").value(), StandardCharsets.UTF_8));
    }

    @Test
    void acceptsAnArrayASingleObjectAndGzip() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        String arr = "[" + LINE.formatted("a") + "," + LINE.formatted("b") + "]";
        assertEquals(2, svc.ingest(client(), arr.getBytes(StandardCharsets.UTF_8), null).accepted());
        assertEquals(1, svc.ingest(client(), LINE.formatted("one").getBytes(StandardCharsets.UTF_8), null).accepted());
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        try (GZIPOutputStream gz = new GZIPOutputStream(bos)) {
            gz.write(ndjson(5));
        }
        assertEquals(5, svc.ingest(client(), bos.toByteArray(), "gzip").accepted());
        assertEquals(8, svc.acceptedTotal());
    }

    @Test
    void refusesOversizeAndEmptyBodies() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        assertEquals(413, svc.ingest(client(), ndjson(IngestService.MAX_LINES + 1), null).status());
        assertEquals(400, svc.ingest(client(), "  ".getBytes(StandardCharsets.UTF_8), null).status());
        assertEquals(400, svc.ingest(client(), "{\"log.level\":\"info\"}".getBytes(StandardCharsets.UTF_8), null).status(), "nothing valid: 400 with the reasons");
        assertTrue(p.history().isEmpty());
    }

    @Test
    void reports503WhenKafkaIsDown() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer()) {
            @Override
            public synchronized Future<RecordMetadata> send(ProducerRecord<String, String> record) {
                throw new org.apache.kafka.common.errors.TimeoutException("no broker");
            }
        };
        IngestService.Outcome o = new IngestService(p, "t").ingest(client(), ndjson(2), null);
        assertEquals(503, o.status());
        assertEquals(0, o.accepted());
    }

    @Test
    void databaseLinesGoToTheirOwnTableWithASource() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        String db = "{\"logged_at\":\"2026-12-03T09:00:00Z\",\"service\":\"booking-api\",\"level\":\"INFO\",\"kind\":\"db\","
                + "\"event\":\"db_query\",\"operation\":\"SELECT\",\"db_table\":\"public.guests\","
                + "\"sql_template\":\"SELECT * FROM public.guests WHERE phone = '9876543210'\"}";
        byte[] body = (LINE.formatted("app line") + "\n" + db + "\n").getBytes(StandardCharsets.UTF_8);
        IngestService.Outcome o = svc.ingest(client(), body, null);
        assertEquals(202, o.status());
        assertEquals(2, o.accepted());
        assertEquals("activity_logs", new String(p.history().get(0).headers().lastHeader("table").value(), StandardCharsets.UTF_8));
        assertEquals("database_logs", new String(p.history().get(1).headers().lastHeader("table").value(), StandardCharsets.UTF_8));
        JsonNode row = Json.MAPPER.readTree(p.history().get(1).value());
        assertEquals("SELECT * FROM public.guests WHERE phone = ?", row.get("sql_template").asText());
        assertFalse(p.history().get(1).value().contains("9876543210"), "no values from SQL reach Kafka");
        assertEquals("app", Json.MAPPER.readTree(p.history().get(0).value()).get("source").asText());
    }

    @Test
    void theWizardsTestLinesAreMarked() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        IngestService.Outcome o = svc.ingest(client(), LINE.formatted("hi priya@gmail.com").getBytes(StandardCharsets.UTF_8), null, "test");
        assertEquals(1, o.accepted());
        JsonNode row = Json.MAPPER.readTree(p.history().get(0).value());
        assertEquals("test", row.get("source").asText());
        assertTrue(row.get("pii_masked").asBoolean());
        assertEquals(0, row.get("risk_indicators").size());
    }

    @Test
    void rawServerLogLinesAreReadAndGetFixedIds() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        byte[] body = PostgresLogTest.LOG.getBytes(StandardCharsets.UTF_8);
        IngestService.Outcome o = svc.ingestRaw(client(), body, null, "postgres_log", false, java.time.ZoneOffset.UTC);
        assertEquals(202, o.status());
        assertEquals(7, o.accepted());
        assertEquals(4, o.dropped());
        for (var rec : p.history()) {
            assertEquals("database_logs", new String(rec.headers().lastHeader("table").value(), StandardCharsets.UTF_8));
            assertFalse(rec.value().contains("priya") || rec.value().contains("9876543210"), rec.value());
        }
        String firstId = Json.MAPPER.readTree(p.history().get(0).value()).get("id").asText();
        assertTrue(firstId.startsWith("ls-"));

        // The shipper resends the same lines: the same ids, so ClickHouse keeps one copy.
        svc.ingestRaw(client(), body, null, "postgres_log", false, java.time.ZoneOffset.UTC);
        assertEquals(firstId, Json.MAPPER.readTree(p.history().get(7).value()).get("id").asText());
    }

    @Test
    void rawLinesThatCantBeStoredStillAnswer202SoTheShipperMovesOn() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        byte[] body = "2026-12-21 10:15:06.000 UTC [61] LOG:  checkpoint starting: time\nnot a log line\n".getBytes(StandardCharsets.UTF_8);
        IngestService.Outcome o = svc.ingestRaw(client(), body, null, "postgres_log", false, java.time.ZoneOffset.UTC);
        assertEquals(202, o.status());
        assertEquals(0, o.accepted());
        assertEquals(2, o.dropped());
        assertEquals(0, p.history().size());
    }

    @Test
    void rawTestLinesAndMysqlTemplates() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        byte[] body = "20261221 10:15:02,db1,app,10.0.0.5,12,345,QUERY,shop,'SELECT * FROM customers WHERE name = \"Priya\"',0\n".getBytes(StandardCharsets.UTF_8);
        IngestService.Outcome o = svc.ingestRaw(client(), body, null, "mysql_audit", true, java.time.ZoneOffset.UTC);
        assertEquals(1, o.accepted());
        JsonNode row = Json.MAPPER.readTree(p.history().get(0).value());
        assertEquals("test", row.get("source").asText());
        assertEquals("SELECT * FROM customers WHERE name = ?", row.get("sql_template").asText(), "MySQL dialect: \"…\" is a value");
    }

    @Test
    void countsEachClientsLinesWithTestLinesApart() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        assertEquals(0, svc.stats("shopsmart").accepted());
        assertEquals(null, svc.stats("shopsmart").lastAcceptedAt());
        svc.ingest(client(), ndjson(2), null, "test");
        svc.ingest(client(), (new String(ndjson(3), StandardCharsets.UTF_8) + "{broken\n").getBytes(StandardCharsets.UTF_8), null);
        IngestService.ClientStats s = svc.stats("shopsmart");
        assertEquals(3, s.accepted());
        assertEquals(2, s.acceptedTest());
        assertEquals(1, s.rejected());
        assertEquals("not valid JSON", s.lastRejectReason());
        assertTrue(s.lastAcceptedAt() != null && s.lastTestAt() != null);
        assertEquals(0, svc.stats("someone-else").accepted(), "counts are per client");
    }
}
