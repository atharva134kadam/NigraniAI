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
import java.util.Map;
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

    /** The outcome of one request. {@code dropped}: raw log lines read and left out as not activity (C9). */
    public record Outcome(int status, int accepted, List<Reject> rejected, String error, int dropped) {
        public Outcome(int status, int accepted, List<Reject> rejected, String error) {
            this(status, accepted, rejected, error, 0);
        }
    }

    private final Producer<String, String> producer;
    private final String topic;
    private long acceptedTotal, rejectedTotal;
    private final Map<String, Stats> perClient = new java.util.HashMap<>();

    /** One client's lines since this process started, for the admin API's status (AdminApi). */
    public record ClientStats(long accepted, long acceptedTest, long rejected, Instant lastAcceptedAt,
                              Instant lastTestAt, String lastRejectReason) {}

    private static final class Stats {
        long accepted, acceptedTest, rejected;
        Instant lastAcceptedAt, lastTestAt;
        String lastRejectReason;
    }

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
        note(client.id, rows.size(), "test".equals(source), rejected);
        int db = 0, masked = 0;
        for (int i = 0; i < rows.size(); i++) {
            if (DATABASE.equals(tables.get(i))) db++;
            if (rows.get(i).path("pii_masked").asBoolean(false)) masked++;
        }
        counted(client.id, rows.size() - db, db, rejected.size(), masked, 0, null);
        return new Outcome(rows.isEmpty() ? 400 : 202, rows.size(), rejected, null);
    }

    /**
     * Raw database log lines (POST /ingest?format=…, contract C9 section 1): read them in {@code format}, then
     * check, mask and queue them like any other line. Answers 202 even when every line was refused or dropped,
     * so a log shipper never resends lines that can't be stored. Each line gets a fixed id made from its text, so
     * a line the shipper resends is stored once. {@code test} marks the wizard's sample lines.
     */
    public Outcome ingestRaw(ClientRegistry.Client client, byte[] body, String contentEncoding, String format, boolean test, java.time.ZoneId zone) {
        List<Object> records;
        try {
            records = ServerLogs.records(unzip(body, contentEncoding));
        } catch (TooLarge e) {
            return new Outcome(413, 0, List.of(), e.getMessage());
        } catch (IOException e) {
            return new Outcome(400, 0, List.of(), "body can't be read: " + e.getMessage());
        }
        if (records.size() > MAX_LINES) return new Outcome(413, 0, List.of(), "at most " + MAX_LINES + " lines per request");
        if (records.isEmpty()) return new Outcome(400, 0, List.of(), "no log lines in the body");
        if (!client.tryAcquire(records.size())) return new Outcome(429, 0, List.of(), "rate limit reached, retry shortly");

        ServerLogs.Result read = ServerLogs.read(format, records, zone);
        Instant now = Instant.now();
        List<Reject> rejected = new ArrayList<>(read.rejected());
        List<ProducerRecord<String, String>> recs = new ArrayList<>(read.entries().size());
        int masked = 0;
        for (ServerLogs.Entry e : read.entries()) {
            String source = test ? "test" : e.source();
            SqlTemplate.Dialect dialect = e.source().startsWith("mysql") ? SqlTemplate.Dialect.MYSQL : SqlTemplate.Dialect.POSTGRES;
            try {
                ObjectNode row = DbValidator.finish(e.mapped(), now, source, dialect);
                row.put("id", Ids.fixed(client.id, e.source(), e.key()));
                if (row.path("pii_masked").asBoolean(false)) masked++;
                ProducerRecord<String, String> rec = new ProducerRecord<>(topic, client.id, row.toString());
                rec.headers().add(CLIENT_HEADER, client.id.getBytes(StandardCharsets.UTF_8));
                rec.headers().add(TABLE_HEADER, DATABASE.getBytes(StandardCharsets.UTF_8));
                recs.add(rec);
            } catch (LogValidator.Rejected ex) {
                rejected.add(new Reject(e.index(), ex.getMessage()));
            }
        }
        rejected.sort(java.util.Comparator.comparingInt(Reject::index));      // reader and validator refusals together
        try {
            send(recs);
        } catch (IOException ex) {
            return new Outcome(503, 0, rejected, "the log queue is unavailable, retry shortly");
        }
        synchronized (this) {
            acceptedTotal += recs.size();
            rejectedTotal += rejected.size();
        }
        note(client.id, recs.size(), test, rejected);
        counted(client.id, 0, recs.size(), rejected.size(), masked, read.dropped(), format);
        return new Outcome(202, recs.size(), rejected, null, read.dropped());
    }

    /** Send and wait until Kafka confirms every record. */
    private void send(List<ProducerRecord<String, String>> recs) throws IOException {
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
        int db = 0, masked = 0;
        for (int i = 0; i < lines.size(); i++) {
            Pulled p = lines.get(i);
            try {
                ObjectNode row = p.database() ? DbValidator.finish(p.mapped(), now, p.source(), p.source().startsWith("mysql") ? SqlTemplate.Dialect.MYSQL : SqlTemplate.Dialect.POSTGRES)
                        : LogValidator.finish(p.mapped(), now, p.source());
                row.put("id", p.id());
                if (p.database()) db++;
                if (row.path("pii_masked").asBoolean(false)) masked++;
                ProducerRecord<String, String> rec = new ProducerRecord<>(topic, clientId, row.toString());
                rec.headers().add(CLIENT_HEADER, clientId.getBytes(StandardCharsets.UTF_8));
                rec.headers().add(TABLE_HEADER, (p.database() ? DATABASE : ACTIVITY).getBytes(StandardCharsets.UTF_8));
                recs.add(rec);
            } catch (LogValidator.Rejected e) {
                rejected.add(new Reject(i, e.getMessage()));
            }
        }
        send(recs);
        synchronized (this) {
            acceptedTotal += recs.size();
            rejectedTotal += rejected.size();
        }
        note(clientId, recs.size(), false, rejected);
        counted(clientId, recs.size() - db, db, rejected.size(), masked, 0, null);
        return recs.size();
    }

    /** The numbers for GET /metrics, once Kafka has confirmed the lines. */
    private static void counted(String client, int activity, int database, int rejected, int masked, int dropped, String format) {
        Metrics.add("nigrani_lines_accepted_total", activity, "client", client, "table", ACTIVITY);
        Metrics.add("nigrani_lines_accepted_total", database, "client", client, "table", DATABASE);
        Metrics.add("nigrani_lines_rejected_total", rejected, "client", client);
        Metrics.add("nigrani_lines_masked_total", masked, "client", client);
        if (format != null) Metrics.add("nigrani_lines_dropped_total", dropped, "client", client, "format", format);
    }

    /** Count one request's lines for {@code client}: accepted ones (test lines apart) and the last refusal. */
    private synchronized void note(String client, int accepted, boolean test, List<Reject> rejected) {
        Stats st = perClient.computeIfAbsent(client, k -> new Stats());
        Instant now = Instant.now();
        if (accepted > 0) {
            if (test) {
                st.acceptedTest += accepted;
                st.lastTestAt = now;
            } else {
                st.accepted += accepted;
                st.lastAcceptedAt = now;
            }
        }
        st.rejected += rejected.size();
        if (!rejected.isEmpty()) {
            String r = rejected.get(rejected.size() - 1).reason();
            st.lastRejectReason = r == null ? null : r.length() > 200 ? r.substring(0, 200) : r;
        }
    }

    /** {@code client}'s counts since this process started (all zero if it has sent nothing). */
    public synchronized ClientStats stats(String client) {
        Stats st = perClient.get(client);
        if (st == null) return new ClientStats(0, 0, 0, null, null, null);
        return new ClientStats(st.accepted, st.acceptedTest, st.rejected, st.lastAcceptedAt, st.lastTestAt, st.lastRejectReason);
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
