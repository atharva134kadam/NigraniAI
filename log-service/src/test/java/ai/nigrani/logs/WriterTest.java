package ai.nigrani.logs;

import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.MockConsumer;
import org.apache.kafka.clients.consumer.OffsetAndMetadata;
import org.apache.kafka.clients.consumer.OffsetResetStrategy;
import org.apache.kafka.common.TopicPartition;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class WriterTest {

    private static final String TOPIC = "nigrani.logs";
    private static final TopicPartition TP = new TopicPartition(TOPIC, 0);

    /** A sink that keeps rows in memory and can be told to fail the next N writes. */
    static final class MemorySink implements Sink {
        final List<Row> rows = new ArrayList<>();
        int failNext;

        @Override
        public int write(List<Row> batch) throws IOException {
            if (failNext > 0) {
                failNext--;
                throw new IOException("disk unavailable");
            }
            rows.addAll(batch);
            return batch.size();
        }

        @Override
        public void close() {}
    }

    @SuppressWarnings("deprecation")
    private static MockConsumer<String, String> consumer() {
        MockConsumer<String, String> c = new MockConsumer<>(OffsetResetStrategy.EARLIEST);
        return c;
    }

    private static void start(Writer w, MockConsumer<String, String> c) {
        w.subscribe();
        c.rebalance(List.of(TP));
        c.updateBeginningOffsets(Map.of(TP, 0L));
    }

    private static ConsumerRecord<String, String> rec(long offset, String id) {
        ConsumerRecord<String, String> r = new ConsumerRecord<>(TOPIC, 0, offset, "shopsmart", "{\"id\":\"" + id + "\"}");
        r.headers().add(IngestService.CLIENT_HEADER, "shopsmart".getBytes(StandardCharsets.UTF_8));
        return r;
    }

    @Test
    void storesThenCommits() {
        MockConsumer<String, String> c = consumer();
        MemorySink sink = new MemorySink();
        Writer w = new Writer(c, TOPIC, sink);
        start(w, c);
        c.addRecord(rec(0, "a"));
        c.addRecord(rec(1, "b"));
        w.pollOnce(Duration.ofMillis(10));
        assertNull(c.committed(Set.of(TP)).get(TP), "nothing committed before the batch is stored");
        w.flushUntilStored();
        assertEquals(2, sink.rows.size());
        assertEquals("shopsmart", sink.rows.get(0).clientId());
        assertEquals(new OffsetAndMetadata(2), c.committed(Set.of(TP)).get(TP));
        assertEquals(2, w.written());
    }

    @Test
    void retriesTheSameBatchWhenTheSinkFails() {
        MockConsumer<String, String> c = consumer();
        MemorySink sink = new MemorySink();
        sink.failNext = 1;
        Writer w = new Writer(c, TOPIC, sink);
        start(w, c);
        c.addRecord(rec(0, "a"));
        w.pollOnce(Duration.ofMillis(10));
        w.flushUntilStored();                      // fails once, waits 0.5 s, succeeds
        assertEquals(1, sink.rows.size());
        assertEquals(1, w.failures());
        assertEquals(new OffsetAndMetadata(1), c.committed(Set.of(TP)).get(TP));
        assertTrue(c.paused().isEmpty(), "reading resumes after the retry");
    }

    @Test
    void skipsMessagesThatAreNotRows() {
        MockConsumer<String, String> c = consumer();
        MemorySink sink = new MemorySink();
        Writer w = new Writer(c, TOPIC, sink);
        start(w, c);
        c.addRecord(new ConsumerRecord<>(TOPIC, 0, 0, "shopsmart", "not json"));
        c.addRecord(rec(1, "b"));
        w.pollOnce(Duration.ofMillis(10));
        w.flushUntilStored();
        assertEquals(1, sink.rows.size());
        assertEquals(new OffsetAndMetadata(2), c.committed(Set.of(TP)).get(TP), "a bad message is passed over, not retried forever");
    }
}
