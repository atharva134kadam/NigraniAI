package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import org.apache.kafka.clients.consumer.Consumer;
import org.apache.kafka.clients.consumer.ConsumerRebalanceListener;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.ConsumerRecords;
import org.apache.kafka.clients.consumer.OffsetAndMetadata;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.errors.WakeupException;
import org.apache.kafka.common.header.Header;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Takes rows off the Kafka topic and stores them through a Sink, in batches of up to 1,000 rows or every
 * 500 ms. Kafka offsets are committed only after the sink has stored the batch, so a crash at any point
 * means the batch is read again (and the sink skips the ids it already has): nothing lost, nothing doubled.
 * If the sink fails, the writer pauses reading and retries the same batch with backoff (0.5 s up to 30 s).
 */
public final class Writer implements Runnable {
    private static final Logger LOG = LoggerFactory.getLogger(Writer.class);

    static final int BATCH_ROWS = 1000;
    static final long BATCH_MS = 500;

    private final Consumer<String, String> consumer;
    private final String topic;
    private final Sink sink;
    private final List<ConsumerRecord<String, String>> buffer = new ArrayList<>();
    private final AtomicBoolean running = new AtomicBoolean(true);
    private final AtomicLong written = new AtomicLong(), skipped = new AtomicLong(), failures = new AtomicLong();
    private long batchStarted;

    public Writer(Consumer<String, String> consumer, String topic, Sink sink) {
        this.consumer = consumer;
        this.topic = topic;
        this.sink = sink;
    }

    @Override
    public void run() {
        try {
            subscribe();
            while (running.get()) {
                pollOnce(Duration.ofMillis(200));
            }
        } catch (WakeupException e) {
            if (running.get()) throw e;
        } finally {
            try {
                flushUntilStored();
            } finally {
                consumer.close(Duration.ofSeconds(5));
            }
        }
    }

    void subscribe() {
        consumer.subscribe(List.of(topic), new ConsumerRebalanceListener() {
            @Override
            public void onPartitionsRevoked(Collection<TopicPartition> parts) {
                // Store what we hold before another writer takes over. If the sink is down, drop the buffer:
                // its offsets were never committed, so the next owner reads those rows again.
                if (buffer.isEmpty()) return;
                try {
                    flush();
                } catch (IOException e) {
                    LOG.warn("sink down during rebalance; {} rows will be read again by the next owner", buffer.size());
                    buffer.clear();
                }
            }

            @Override
            public void onPartitionsAssigned(Collection<TopicPartition> parts) {}
        });
    }

    /** One poll + flush-if-due step (also used by the tests). */
    void pollOnce(Duration timeout) {
        ConsumerRecords<String, String> recs = consumer.poll(timeout);
        lag = lagOf(consumer);
        for (ConsumerRecord<String, String> r : recs) {
            if (buffer.isEmpty()) batchStarted = System.currentTimeMillis();
            buffer.add(r);
        }
        if (buffer.size() >= BATCH_ROWS || (!buffer.isEmpty() && System.currentTimeMillis() - batchStarted >= BATCH_MS)) {
            flushUntilStored();
        }
    }

    /** Store the buffer, retrying with backoff while the sink is down; then commit the offsets. */
    void flushUntilStored() {
        if (buffer.isEmpty()) return;
        long backoff = 500;
        while (true) {
            try {
                flush();
                return;
            } catch (IOException e) {
                failures.incrementAndGet();
                LOG.warn("sink write failed ({}), retrying in {} ms", e.getMessage(), backoff);
                if (!running.get() && backoff >= 30_000) {
                    LOG.error("shutting down with {} rows not stored; they stay in Kafka and are written on the next start", buffer.size());
                    buffer.clear();
                    return;
                }
                consumer.pause(consumer.assignment());
                sleepPolling(backoff);
                consumer.resume(consumer.assignment());
                backoff = Math.min(backoff * 2, 30_000);
            }
        }
    }

    private void flush() throws IOException {
        List<Sink.Row> rows = new ArrayList<>(buffer.size());
        Map<TopicPartition, OffsetAndMetadata> offsets = new HashMap<>();
        for (ConsumerRecord<String, String> r : buffer) {
            offsets.put(new TopicPartition(r.topic(), r.partition()), new OffsetAndMetadata(r.offset() + 1));
            Sink.Row row = toRow(r);
            if (row != null) rows.add(row);
        }
        int fresh = sink.write(rows);
        consumer.commitSync(offsets);
        written.addAndGet(fresh);
        skipped.addAndGet(rows.size() - fresh);
        if (rows.size() > fresh) LOG.info("skipped {} rows already stored (replay after a restart)", rows.size() - fresh);
        buffer.clear();
    }

    static Sink.Row toRow(ConsumerRecord<String, String> r) {
        String client = r.key();
        Header h = r.headers().lastHeader(IngestService.CLIENT_HEADER);
        if (h != null) client = new String(h.value(), StandardCharsets.UTF_8);
        Header t = r.headers().lastHeader(IngestService.TABLE_HEADER);
        String table = t != null && IngestService.DATABASE.equals(new String(t.value(), StandardCharsets.UTF_8))
                ? IngestService.DATABASE : IngestService.ACTIVITY;
        try {
            JsonNode n = Json.MAPPER.readTree(r.value());
            String id = n.path("id").asText(null);
            if (client == null || id == null) {
                LOG.warn("skipping a message without client or id at {}-{}@{}", r.topic(), r.partition(), r.offset());
                return null;
            }
            return new Sink.Row(client, id, r.value(), table);
        } catch (IOException e) {
            LOG.warn("skipping a message that is not JSON at {}-{}@{}", r.topic(), r.partition(), r.offset());
            return null;
        }
    }

    /** Wait while paused, still calling poll so Kafka keeps us in the group (paused partitions return nothing). */
    private void sleepPolling(long ms) {
        long until = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < until) {
            consumer.poll(Duration.ofMillis(Math.min(200, Math.max(1, until - System.currentTimeMillis()))));
        }
    }

    public void stop() {
        running.set(false);
        consumer.wakeup();
    }

    public long written() { return written.get(); }

    /** Lines waiting in Kafka (largest partition), as the consumer last saw it; NaN before the first poll. */
    public double lag() { return lag; }

    private volatile double lag = Double.NaN;

    private static double lagOf(Consumer<String, String> c) {
        try {
            for (var e : c.metrics().entrySet()) {
                if (e.getKey().name().equals("records-lag-max") && e.getKey().tags().get("topic") == null) {
                    Object v = e.getValue().metricValue();
                    if (v instanceof Double d && !d.isNaN() && d >= 0) return d;
                }
            }
        } catch (RuntimeException ignored) {
            // the mock consumer in tests has no metrics
        }
        return Double.NaN;
    }

    public long skipped() { return skipped.get(); }

    public long failures() { return failures.get(); }
}
