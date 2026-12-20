package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.apache.kafka.clients.producer.Producer;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.clients.producer.RecordMetadata;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.zip.GZIPInputStream;

/**
 * What POST /ingest does, without the HTTP: parse the body, map / validate / mask each line, and put the
 * accepted lines on the Kafka topic. It only reports success after Kafka has confirmed every line, so an
 * accepted line is never lost.
 */
public final class IngestService {

    public static final int MAX_LINES = 10_000;
    public static final int MAX_UNZIPPED_BYTES = 20 * 1024 * 1024;
    public static final String CLIENT_HEADER = "client";
    /** Kafka header naming the table a row goes to; absent means activity_logs (rows queued before C9). */
    public static final String TABLE_HEADER = "table";
    public static final String ACTIVITY = "activity_logs", DATABASE = "database_logs";

    /** One rejected line: its position in the request and why. */
    public record Reject(int index, String reason) {}

    /** The outcome of one request. */
    public record Outcome(int status, int accepted, List<Reject> rejected, String error) {}

    private final Producer<String, String> producer;
    private final String topic;
    private long acceptedTotal, rejectedTotal;

    public IngestService(Producer<String, String> producer, String topic) {
        this.producer = producer;
        this.topic = topic;
    }

    public Outcome ingest(ClientRegistry.Client client, byte[] body, String contentEncoding) {
        return ingest(client, body, contentEncoding, LogFormat.DEFAULT_SOURCE);
    }

    /** As above, for lines that arrived from `source` (contract C9, section 2: "app", or "test" for the wizard). */
    public Outcome ingest(ClientRegistry.Client client, byte[] body, String contentEncoding, String source) {
        List<JsonNode> lines;
        try {
            lines = parse(unzip(body, contentEncoding));
        } catch (TooLarge e) {
            return new Outcome(413, 0, List.of(), e.getMessage());
        } catch (IOException e) {
            return new Outcome(400, 0, List.of(), "body is not JSON, a JSON array or NDJSON: " + e.getMessage());
        }
        if (lines.size() > MAX_LINES) return new Outcome(413, 0, List.of(), "at most " + MAX_LINES + " lines per request");
        if (lines.isEmpty()) return new Outcome(400, 0, List.of(), "no log lines in the body");
        if (!client.tryAcquire(lines.size())) return new Outcome(429, 0, List.of(), "rate limit reached, retry shortly");

        Instant now = Instant.now();
        List<ObjectNode> rows = new ArrayList<>(lines.size());
        List<String> tables = new ArrayList<>(lines.size());
        List<Reject> rejected = new ArrayList<>();
        for (int i = 0; i < lines.size(); i++) {
            JsonNode line = lines.get(i);
            if (line == null) {
                rejected.add(new Reject(i, "not valid JSON"));
                continue;
            }
            try {
                ObjectNode mapped = client.mapper.map(line);
                boolean db = DbLogFormat.KIND.equals(mapped.path("kind").asText(null));
                rows.add(db ? DbValidator.finish(mapped, now, source) : LogValidator.finish(mapped, now, source));
                tables.add(db ? DATABASE : ACTIVITY);
            } catch (LogMapper.MappingException | LogValidator.Rejected e) {
                rejected.add(new Reject(i, e.getMessage()));
            }
        }

        List<Future<RecordMetadata>> sent = new ArrayList<>(rows.size());
        try {
            for (int i = 0; i < rows.size(); i++) {
                ProducerRecord<String, String> rec = new ProducerRecord<>(topic, client.id, rows.get(i).toString());
                rec.headers().add(CLIENT_HEADER, client.id.getBytes(StandardCharsets.UTF_8));
                rec.headers().add(TABLE_HEADER, tables.get(i).getBytes(StandardCharsets.UTF_8));
                sent.add(producer.send(rec));
            }
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
            for (Future<RecordMetadata> f : sent) {
                f.get(Math.max(1, deadline - System.nanoTime()), TimeUnit.NANOSECONDS);
            }
        } catch (ExecutionException | TimeoutException | RuntimeException e) {
            return new Outcome(503, 0, rejected, "the log queue is unavailable, retry shortly");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return new Outcome(503, 0, rejected, "interrupted, retry shortly");
        }
        synchronized (this) {
            acceptedTotal += rows.size();
            rejectedTotal += rejected.size();
        }
        return new Outcome(rows.isEmpty() ? 400 : 202, rows.size(), rejected, null);
    }

    /** One line the log service fetched itself (the Supabase puller): already mapped, with a fixed id. */
    public record Pulled(ObjectNode mapped, boolean database, String source, String id) {}

    /**
     * Check, mask and queue lines the service fetched itself. Returns how many were queued; a line that fails
     * its checks is skipped (its reason in {@code rejected}). Throws if Kafka did not confirm every line, so
     * the caller keeps its place and fetches them again. Fixed ids make a line fetched twice stored once.
     */
    public int queue(String clientId, List<Pulled> lines, List<Reject> rejected) throws IOException {
        return queue(clientId, lines, rejected, Instant.now());
    }

    /** As above, with the time the lines are accepted (the puller's clock). */
    public int queue(String clientId, List<Pulled> lines, List<Reject> rejected, Instant now) throws IOException {
        List<ProducerRecord<String, String>> recs = new ArrayList<>(lines.size());
        for (int i = 0; i < lines.size(); i++) {
            Pulled p = lines.get(i);
            try {
                ObjectNode row = p.database() ? DbValidator.finish(p.mapped(), now, p.source()) : LogValidator.finish(p.mapped(), now, p.source());
                row.put("id", p.id());
                ProducerRecord<String, String> rec = new ProducerRecord<>(topic, clientId, row.toString());
                rec.headers().add(CLIENT_HEADER, clientId.getBytes(StandardCharsets.UTF_8));
                rec.headers().add(TABLE_HEADER, (p.database() ? DATABASE : ACTIVITY).getBytes(StandardCharsets.UTF_8));
                recs.add(rec);
            } catch (LogValidator.Rejected e) {
                rejected.add(new Reject(i, e.getMessage()));
            }
        }
        List<Future<RecordMetadata>> sent = new ArrayList<>(recs.size());
        try {
            for (ProducerRecord<String, String> r : recs) sent.add(producer.send(r));
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
            for (Future<RecordMetadata> f : sent) f.get(Math.max(1, deadline - System.nanoTime()), TimeUnit.NANOSECONDS);
        } catch (ExecutionException | TimeoutException | RuntimeException e) {
            throw new IOException("the log queue is unavailable", e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted", e);
        }
        synchronized (this) {
            acceptedTotal += recs.size();
            rejectedTotal += rejected.size();
        }
        return recs.size();
    }

    public synchronized long acceptedTotal() { return acceptedTotal; }

    public synchronized long rejectedTotal() { return rejectedTotal; }

    static final class TooLarge extends IOException {
        TooLarge(String m) { super(m); }
    }

    static byte[] unzip(byte[] body, String encoding) throws IOException {
        if (encoding == null || !encoding.trim().equalsIgnoreCase("gzip")) return body;
        try (InputStream in = new GZIPInputStream(new ByteArrayInputStream(body))) {
            byte[] out = in.readNBytes(MAX_UNZIPPED_BYTES + 1);
            if (out.length > MAX_UNZIPPED_BYTES) throw new TooLarge("unzipped body is larger than 20 MB");
            return out;
        }
    }

    /** One JSON object, a JSON array of objects, or NDJSON (one object per line; a bad line is rejected alone). */
    static List<JsonNode> parse(byte[] body) throws IOException {
        String s = new String(body, StandardCharsets.UTF_8).strip();
        if (s.startsWith("﻿")) s = s.substring(1);
        List<JsonNode> out = new ArrayList<>();
        if (s.isEmpty()) return out;
        if (s.startsWith("[")) {
            JsonNode arr = Json.MAPPER.readTree(s);
            arr.forEach(out::add);
            return out;
        }
        try {
            out.add(Json.MAPPER.readTree(s));       // a single (possibly pretty-printed) object
            return out;
        } catch (IOException notOne) {
            // NDJSON
        }
        for (String line : s.split("\\r?\\n")) {
            if (line.isBlank()) continue;
            try {
                out.add(Json.MAPPER.readTree(line));
            } catch (IOException bad) {
                out.add(null);
            }
            if (out.size() > MAX_LINES) break;
        }
        return out;
    }
}
