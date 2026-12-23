package ai.nigrani.logs;

import io.javalin.Javalin;
import io.javalin.http.Context;
import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.Producer;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.common.serialization.StringSerializer;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.TimeUnit;

/**
 * The HTTP front door.
 * <ul>
 *   <li>POST /ingest — Authorization: Bearer &lt;client key&gt;; body = one JSON object, a JSON array or NDJSON
 *       (gzip allowed). 202 {"accepted", "rejected": [{"index", "reason"}]} once Kafka holds every accepted line.
 *       401 bad key · 413 too big · 429 rate limit · 503 Kafka unavailable (retry). Lines with kind "db" are
 *       database activity (contract C9). ?test=1 marks the wizard's sample lines (source "test").
 *       ?format=pgaudit|postgres_log|mysql_audit|mysql_log: raw database log lines as a log shipper sends them
 *       (text lines, or Fluent Bit / Vector JSON records), read by ServerLogs; the reply adds "dropped" (lines
 *       that are not activity) and is 202 even if nothing was stored. ?tz=+05:30 is the zone for times written
 *       without one (default UTC).</li>
 *   <li>GET /health — {"ok", "kafka", "topic", "accepted_total", "rejected_total"}.</li>
 *   <li>GET /metrics — counts and timings for monitoring (Metrics), from this machine or with NIGRANI_METRICS_TOKEN.</li>
 * </ul>
 */
public final class Receiver implements AutoCloseable {

    private final Config cfg;
    private final java.util.function.Supplier<ClientRegistry> clients;
    private final Producer<String, String> producer;
    private final IngestService ingest;
    private final Admin admin;
    private Javalin app;
    private final java.util.concurrent.atomic.DoubleAdder ingestSeconds = new java.util.concurrent.atomic.DoubleAdder();
    /** NIGRANI_METRICS_TOKEN: if set, GET /metrics needs it as a Bearer token; if not, it answers this machine only. */
    private final String metricsToken = System.getenv("NIGRANI_METRICS_TOKEN");
    private volatile long kafkaCheckedAt;
    private volatile boolean kafkaUp;

    public Receiver(Config cfg, ClientRegistry clients) {
        this(cfg, () -> clients);
    }

    /** With the live list from ClientStore: clients added or changed through the admin API apply at once. */
    public Receiver(Config cfg, java.util.function.Supplier<ClientRegistry> clients) {
        this.cfg = cfg;
        this.clients = clients;
        this.producer = producer(cfg.kafka());
        this.ingest = new IngestService(producer, cfg.topic());
        this.admin = Topics.admin(cfg.kafka());
    }

    static Producer<String, String> producer(String bootstrap) {
        Properties p = new Properties();
        p.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, bootstrap);
        p.put(ProducerConfig.ACKS_CONFIG, "all");                 // stored by Kafka before we say "accepted"
        p.put(ProducerConfig.ENABLE_IDEMPOTENCE_CONFIG, true);    // Kafka-side retries never duplicate a line
        p.put(ProducerConfig.LINGER_MS_CONFIG, 5);
        p.put(ProducerConfig.COMPRESSION_TYPE_CONFIG, "lz4");
        p.put(ProducerConfig.MAX_BLOCK_MS_CONFIG, 5000);
        p.put(ProducerConfig.REQUEST_TIMEOUT_MS_CONFIG, 5000);
        p.put(ProducerConfig.DELIVERY_TIMEOUT_MS_CONFIG, 15000);
        p.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        p.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        return new KafkaProducer<>(KafkaSecurity.apply(p));
    }

    /** The ingest service, for the admin API's per-client status. */
    public IngestService ingestService() {
        return ingest;
    }

    public Receiver start() {
        app = Javalin.create(c -> {
            c.showJavalinBanner = false;
            c.useVirtualThreads = true;
            c.http.maxRequestSize = 5L * 1024 * 1024;
        });
        app.post("/ingest", this::ingest);
        app.get("/health", this::health);
        app.get("/metrics", this::metrics);
        Metrics.read("nigrani_kafka_up", () -> kafkaUp() ? 1 : 0);
        Metrics.read("nigrani_ingest_seconds_sum", ingestSeconds::sum);
        app.start(cfg.port());
        return this;
    }

    private void ingest(Context ctx) {
        long t0 = System.nanoTime();
        try {
            ingestOnce(ctx);
        } finally {
            ingestSeconds.add((System.nanoTime() - t0) / 1e9);
            Metrics.inc("nigrani_ingest_seconds_count");
            Metrics.inc("nigrani_ingest_requests_total", "status", Integer.toString(ctx.statusCode()));
        }
    }

    private void ingestOnce(Context ctx) {
        String auth = ctx.header("Authorization");
        String key = auth != null && auth.regionMatches(true, 0, "Bearer ", 0, 7) ? auth.substring(7) : null;
        var client = clients.get().authenticate(key);
        if (client.isEmpty()) {
            ctx.status(401).json(Map.of("error", "missing or wrong API key"));
            return;
        }
        String format = ctx.queryParam("format");
        boolean raw = format != null && !format.isBlank() && !format.equals("json");
        if (raw && !ServerLogs.FORMATS.contains(format)) {
            ctx.status(400).json(Map.of("error", "format '" + (format.length() > 40 ? format.substring(0, 40) : format)
                    + "' is not known; use json, " + String.join(", ", new java.util.TreeSet<>(ServerLogs.FORMATS)), "accepted", 0, "rejected", java.util.List.of()));
            return;
        }
        String tz = ctx.queryParam("tz");                       // an unencoded + arrives as a space
        java.time.ZoneId zone = ServerLogs.zoneOf(tz == null ? null : tz.replace(' ', '+'), java.time.ZoneOffset.UTC);
        if (zone == null) {
            ctx.status(400).json(Map.of("error", "tz must be an offset like +05:30 or a zone like Asia/Kolkata", "accepted", 0, "rejected", java.util.List.of()));
            return;
        }
        boolean test = "1".equals(ctx.queryParam("test")) || "true".equals(ctx.queryParam("test"));
        IngestService.Outcome o = raw
                ? ingest.ingestRaw(client.get(), ctx.bodyAsBytes(), ctx.header("Content-Encoding"), format, test, zone)
                : ingest.ingest(client.get(), ctx.bodyAsBytes(), ctx.header("Content-Encoding"), test ? "test" : LogFormat.DEFAULT_SOURCE);
        if (o.status() == 429 || o.status() == 503) ctx.header("Retry-After", o.status() == 429 ? "1" : "5");
        Map<String, Object> body = new LinkedHashMap<>();
        if (o.error() != null) body.put("error", o.error());
        body.put("accepted", o.accepted());
        body.put("rejected", o.rejected().stream().limit(100).map(r -> Map.of("index", r.index(), "reason", r.reason())).toList());
        if (o.rejected().size() > 100) body.put("rejected_total", o.rejected().size());
        if (raw) body.put("dropped", o.dropped());
        ctx.status(o.status()).json(body);
    }

    private void health(Context ctx) {
        boolean up = kafkaUp();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("ok", up);
        body.put("kafka", up ? "up" : "down");
        body.put("topic", cfg.topic());
        body.put("accepted_total", ingest.acceptedTotal());
        body.put("rejected_total", ingest.rejectedTotal());
        ctx.status(up ? 200 : 503).json(body);
    }

    /**
     * GET /metrics: counts and timings in the Prometheus text format (Metrics). With NIGRANI_METRICS_TOKEN set it
     * needs that token; without it, only requests from this machine are answered (client ids are in the labels).
     */
    private void metrics(Context ctx) {
        if (metricsToken != null && !metricsToken.isBlank()) {
            String auth = ctx.header("Authorization");
            byte[] want = ("Bearer " + metricsToken.trim()).getBytes(java.nio.charset.StandardCharsets.UTF_8);
            if (auth == null || !java.security.MessageDigest.isEqual(want, auth.getBytes(java.nio.charset.StandardCharsets.UTF_8))) {
                ctx.status(401).json(Map.of("error", "GET /metrics needs the metrics token"));
                return;
            }
        } else if (!local(ctx.req().getRemoteAddr())) {
            ctx.status(403).json(Map.of("error", "GET /metrics answers this machine only (set NIGRANI_METRICS_TOKEN to read it from elsewhere)"));
            return;
        }
        ctx.contentType("text/plain; version=0.0.4; charset=utf-8").result(Metrics.render());
    }

    /** A loopback address, as the server writes it: 127.0.0.1, ::1, [0:0:0:0:0:0:0:1], ::ffff:127.0.0.1. */
    static boolean local(String addr) {
        if (addr == null || addr.isBlank()) return false;
        String a = addr.startsWith("[") && addr.endsWith("]") ? addr.substring(1, addr.length() - 1) : addr;
        if (!a.matches("[0-9a-fA-F:.]+")) return false;          // an address only, never a name to look up
        try {
            return java.net.InetAddress.getByName(a).isLoopbackAddress();
        } catch (java.net.UnknownHostException e) {
            return false;
        }
    }

    /** Kafka reachability, checked at most every 5 seconds. */
    private boolean kafkaUp() {
        long now = System.currentTimeMillis();
        if (now - kafkaCheckedAt > 5000) {
            try {
                kafkaUp = !admin.describeCluster().nodes().get(2, TimeUnit.SECONDS).isEmpty();
            } catch (Exception e) {
                kafkaUp = false;
            }
            kafkaCheckedAt = now;
        }
        return kafkaUp;
    }

    @Override
    public void close() {
        if (app != null) app.stop();
        producer.close(java.time.Duration.ofSeconds(5));
        admin.close();
    }
}
