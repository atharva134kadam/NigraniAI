package ai.nigrani.logs;

import org.apache.kafka.clients.producer.MockProducer;
import org.apache.kafka.common.serialization.StringSerializer;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.HexFormat;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class MetricsTest {

    @Test
    void rendersThePrometheusTextFormat() {
        Metrics.add("nigrani_lines_accepted_total", 3, "client", "metrics-a", "table", "activity_logs");
        Metrics.add("nigrani_lines_accepted_total", 2, "client", "metrics-a", "table", "activity_logs");
        Metrics.inc("nigrani_lines_rejected_total", "client", "we\"ird\\name");
        Metrics.read("nigrani_writer_lag_rows", () -> 12.0);
        String page = Metrics.render();
        assertTrue(page.contains("# HELP nigrani_lines_accepted_total "));
        assertTrue(page.contains("# TYPE nigrani_lines_accepted_total counter\n"));
        assertTrue(page.contains("nigrani_lines_accepted_total{client=\"metrics-a\",table=\"activity_logs\"} 5\n"), page);
        assertTrue(page.contains("nigrani_lines_rejected_total{client=\"we\\\"ird\\\\name\"} 1\n"), "label values are escaped");
        assertTrue(page.contains("# TYPE nigrani_writer_lag_rows gauge\nnigrani_writer_lag_rows 12\n"));
        assertTrue(page.indexOf("# TYPE nigrani_lines_accepted_total") < page.indexOf("nigrani_lines_accepted_total{"), "TYPE comes before the values");
        assertTrue(page.contains("nigrani_up_seconds "));
    }

    @Test
    void aSummaryKeepsSumAndCountUnderOneHeader() {
        Metrics.read("nigrani_ingest_seconds_sum", () -> 1.25);
        Metrics.inc("nigrani_ingest_seconds_count");
        String page = Metrics.render();
        int header = page.indexOf("# TYPE nigrani_ingest_seconds summary");
        assertTrue(header >= 0, page);
        assertTrue(page.indexOf("nigrani_ingest_seconds_count ") > header && page.indexOf("nigrani_ingest_seconds_sum 1.250") > header);
        assertEquals(page.indexOf("# HELP nigrani_ingest_seconds "), page.lastIndexOf("# HELP nigrani_ingest_seconds "));
    }

    @Test
    void ingestCountsWhatKafkaConfirmed() throws Exception {
        MockProducer<String, String> p = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        IngestService svc = new IngestService(p, "t");
        var client = new ClientRegistry.Client("metrics-b", HexFormat.of().parseHex("00".repeat(32)), 100_000, LogMapper.identity());
        String app = "{\"logged_at\":\"2026-12-03T09:00:00Z\",\"service\":\"api\",\"level\":\"INFO\",\"kind\":\"request\",\"message\":\"mail priya@gmail.com\"}";
        String db = "{\"logged_at\":\"2026-12-03T09:00:00Z\",\"service\":\"db\",\"level\":\"INFO\",\"kind\":\"db\",\"event\":\"db_query\",\"operation\":\"SELECT\"}";
        svc.ingest(client, (app + "\n" + db + "\n{\"level\":\"INFO\"}\n").getBytes(StandardCharsets.UTF_8), null);
        assertEquals(1, Metrics.value("nigrani_lines_accepted_total", "client", "metrics-b", "table", "activity_logs"));
        assertEquals(1, Metrics.value("nigrani_lines_accepted_total", "client", "metrics-b", "table", "database_logs"));
        assertEquals(1, Metrics.value("nigrani_lines_rejected_total", "client", "metrics-b"));
        assertEquals(1, Metrics.value("nigrani_lines_masked_total", "client", "metrics-b"));

        svc.ingestRaw(client, "2026-12-21 10:15:06.000 UTC [61] LOG:  checkpoint starting: time\n".getBytes(StandardCharsets.UTF_8), null, "postgres_log", false, java.time.ZoneOffset.UTC);
        assertEquals(1, Metrics.value("nigrani_lines_dropped_total", "client", "metrics-b", "format", "postgres_log"));
        assertFalse(Metrics.render().contains("priya"), "nothing from a line reaches the page");
    }

    @Test
    void onlyThisMachineReadsTheMetricsWithoutAToken() {
        assertTrue(Receiver.local("127.0.0.1"));
        assertTrue(Receiver.local("0:0:0:0:0:0:0:1"));
        assertTrue(Receiver.local("[0:0:0:0:0:0:0:1]"));
        assertTrue(Receiver.local("::ffff:127.0.0.1"));
        assertFalse(Receiver.local("localhost"), "a name is never looked up");
        assertFalse(Receiver.local("10.0.0.5"));
        assertFalse(Receiver.local(null));
    }
}
