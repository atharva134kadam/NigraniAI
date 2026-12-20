package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpServer;
import org.apache.kafka.clients.producer.MockProducer;
import org.apache.kafka.common.serialization.StringSerializer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** The puller against a fake Supabase logs API that filters and pages the way the real one is documented to. */
class SupabasePullerTest {

    static final String REF = "fakeprojectref0001";
    static final String TOKEN = "sbp_test_token";
    static final Instant NOW = Instant.parse("2027-01-19T10:00:00Z");

    HttpServer server;
    final List<ObjectNode> logs = Collections.synchronizedList(new ArrayList<>());   // the fake project's logs
    final List<Map<String, String>> requests = new CopyOnWriteArrayList<>();
    volatile int failWith;                                                            // HTTP status to answer, 0 = normal
    MockProducer<String, String> producer;
    IngestService ingest;
    Clock clock = Clock.fixed(NOW, ZoneOffset.UTC);

    @TempDir
    Path state;

    @BeforeEach
    void start() throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", ex -> {
            Map<String, String> q = new LinkedHashMap<>();
            for (String kv : ex.getRequestURI().getRawQuery().split("&")) {
                String[] p = kv.split("=", 2);
                q.put(p[0], URLDecoder.decode(p[1], StandardCharsets.UTF_8));
            }
            q.put("path", ex.getRequestURI().getPath());
            q.put("auth", ex.getRequestHeaders().getFirst("Authorization"));
            requests.add(q);
            byte[] body;
            int status = failWith != 0 ? failWith : 200;
            if (status == 429) ex.getResponseHeaders().add("X-RateLimit-Reset", "7");
            if (status != 200) {
                body = "{\"message\":\"no\"}".getBytes(StandardCharsets.UTF_8);
            } else {
                body = answer(q).toString().getBytes(StandardCharsets.UTF_8);
            }
            ex.sendResponseHeaders(status, body.length);
            ex.getResponseBody().write(body);
            ex.close();
        });
        server.start();
        producer = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        ingest = new IngestService(producer, "t");
    }

    @AfterEach
    void stop() {
        server.stop(0);
    }

    static final Pattern SOURCE = Pattern.compile("source = '(\\w+)'");
    static final Pattern FROM = Pattern.compile("timestamp >= '([^']+)'");
    static final Pattern LIMIT = Pattern.compile("LIMIT (\\d+)");

    /** What the real endpoint does with our query: filter by source and time window, order, limit. */
    ObjectNode answer(Map<String, String> q) {
        String sql = q.get("sql");
        Matcher s = SOURCE.matcher(sql), f = FROM.matcher(sql), l = LIMIT.matcher(sql);
        assertTrue(s.find() && f.find() && l.find(), sql);
        Instant from = LocalDateTime.parse(f.group(1), DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSSSSS")).toInstant(ZoneOffset.UTC);
        Instant start = Instant.parse(q.get("iso_timestamp_start")), end = Instant.parse(q.get("iso_timestamp_end"));
        assertTrue(Duration.between(start, end).compareTo(Duration.ofHours(24)) <= 0, "window over 24 h: " + start + " to " + end);
        List<ObjectNode> hits = new ArrayList<>();
        synchronized (logs) {
            for (ObjectNode r : logs) {
                Instant at = SupabaseLogs.time(r.get("timestamp"));
                if (r.get("_source").asText().equals(s.group(1)) && !at.isBefore(from) && !at.isBefore(start) && at.isBefore(end)) hits.add(r);
            }
        }
        hits.sort((a, b) -> {
            int c = SupabaseLogs.time(a.get("timestamp")).compareTo(SupabaseLogs.time(b.get("timestamp")));
            return c != 0 ? c : a.get("id").asText().compareTo(b.get("id").asText());
        });
        ObjectNode out = Json.MAPPER.createObjectNode();
        ArrayNode result = out.putArray("result");
        hits.stream().limit(Integer.parseInt(l.group(1))).forEach(r -> {
            ObjectNode copy = r.deepCopy();
            copy.remove("_source");
            result.add(copy);
        });
        out.putNull("error");
        return out;
    }

    void addApi(String id, Instant at, int status) {
        ObjectNode r = Json.MAPPER.createObjectNode();
        r.put("_source", "edge_logs");
        r.put("id", id);
        r.put("timestamp", at.getEpochSecond() * 1_000_000 + at.getNano() / 1000);
        r.put("method", "GET");
        r.put("path", "/rest/v1/rooms");
        r.put("status", String.valueOf(status));
        logs.add(r);
    }

    void addPostgres(String id, Instant at, String message, String user) {
        ObjectNode r = Json.MAPPER.createObjectNode();
        r.put("_source", "postgres_logs");
        r.put("id", id);
        r.put("timestamp", at.getEpochSecond() * 1_000_000 + at.getNano() / 1000);
        r.put("event_message", message);
        r.put("user_name", user);
        r.put("database_name", "postgres");
        r.put("error_severity", "LOG");
        logs.add(r);
    }

    SupabasePuller puller(String... kinds) throws Exception {
        ObjectNode cfg = Json.MAPPER.createObjectNode();
        cfg.put("project_ref", REF);
        cfg.put("token_env", "NIGRANI_SUPABASE_TOKEN_HOTEL");
        ArrayNode k = cfg.putArray("logs");
        for (String s : kinds.length == 0 ? new String[]{"api", "postgres"} : kinds) k.add(s);
        return new SupabasePuller("hotel", SupabasePuller.Settings.of(cfg), TOKEN,
                new SupabaseLogs("http://127.0.0.1:" + server.getAddress().getPort()), ingest, state, clock);
    }

    List<JsonNode> queued() {
        return producer.history().stream().map(r -> {
            try {
                return Json.MAPPER.readTree(r.value());
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }).toList();
    }

    Set<String> ids() {
        Set<String> s = new HashSet<>();
        for (JsonNode n : queued()) s.add(n.get("id").asText());
        return s;
    }

    @Test
    void fetchesEachLineOnceAndRoutesIt() throws Exception {
        addApi("e1", NOW.minusSeconds(300), 200);
        addApi("e2", NOW.minusSeconds(200), 500);
        addPostgres("p1", NOW.minusSeconds(100), "AUDIT: SESSION,1,1,READ,SELECT,TABLE,public.guests,\"SELECT * FROM public.guests WHERE id = 5\",<not logged>", "reports_user");
        addPostgres("p2", NOW.minusSeconds(90), "checkpoint starting: time", "postgres");
        SupabasePuller p = puller();
        assertEquals(3, p.pollOnce(), "the checkpoint line is dropped");
        assertEquals(3, producer.history().size());
        assertEquals("activity_logs", new String(producer.history().get(0).headers().lastHeader("table").value(), StandardCharsets.UTF_8));
        assertEquals("database_logs", new String(producer.history().get(2).headers().lastHeader("table").value(), StandardCharsets.UTF_8));
        JsonNode db = queued().get(2);
        assertEquals("supabase_postgres", db.get("source").asText());
        assertEquals("SELECT * FROM public.guests WHERE id = ?", db.get("sql_template").asText());
        assertEquals("supabase_api", queued().get(0).get("source").asText());
        assertEquals(p.idFor(SupabaseLogs.Kind.API, "e1"), queued().get(0).get("id").asText(), "the id comes from Supabase's id");

        Map<String, String> first = requests.get(0);
        assertEquals("/v1/projects/" + REF + "/analytics/endpoints/logs", first.get("path"));
        assertEquals("Bearer " + TOKEN, first.get("auth"));
        assertEquals("2027-01-19T09:00:00Z", first.get("iso_timestamp_start"), "first run looks back backfill_hours (1)");

        assertEquals(0, p.pollOnce(), "polling again finds nothing new");
        assertEquals(3, producer.history().size());
    }

    @Test
    void carriesOnAfterARestartWithoutRepeats() throws Exception {
        addApi("e1", NOW.minusSeconds(30), 200);
        assertEquals(1, puller("api").pollOnce());
        assertTrue(Files.exists(state.resolve("supabase-hotel.json")));

        clock = Clock.fixed(NOW.plusSeconds(120), ZoneOffset.UTC);
        addApi("e2", NOW.plusSeconds(10), 200);
        addApi("e3", NOW.minusSeconds(10), 201);          // recorded late by Supabase: inside the 2-minute overlap
        SupabasePuller again = puller("api");               // a new process, reading the saved bookmark
        assertEquals(2, again.pollOnce());
        assertEquals(3, ids().size(), "e1 is not fetched again");
        String start = requests.get(requests.size() - 1).get("iso_timestamp_start");
        assertEquals("2027-01-19T09:57:00Z", start, "starts 2 minutes before the bookmark (rounded to the minute)");
    }

    @Test
    void keepsItsPlaceWhenKafkaIsDown() throws Exception {
        producer = new MockProducer<>(false, new StringSerializer(), new StringSerializer());
        ingest = new IngestService(producer, "t");
        addApi("e1", NOW.minusSeconds(30), 200);
        SupabasePuller p = puller("api");
        Thread failer = new Thread(() -> {
            while (producer.history().isEmpty()) Thread.onSpinWait();
            producer.errorNext(new RuntimeException("broker down"));
        });
        failer.start();
        assertThrows(java.io.IOException.class, p::pollOnce);
        failer.join();
        assertTrue(p.mark(SupabaseLogs.Kind.API).seen.isEmpty(), "nothing is marked read");

        producer = new MockProducer<>(true, new StringSerializer(), new StringSerializer());
        ingest = new IngestService(producer, "t");
        assertEquals(1, puller("api").pollOnce(), "fetched again after a restart");
        assertEquals(p.idFor(SupabaseLogs.Kind.API, "e1"), queued().get(0).get("id").asText(), "with the same id, so ClickHouse stores it once");
    }

    @Test
    void pagesThroughBusyMinutesAndCatchesUpOverDays() throws Exception {
        Instant t = NOW.minusSeconds(600);
        for (int i = 0; i < 2500; i++) addApi(String.format("b%05d", i), t.plusMillis(i / 3), 200);   // three lines per millisecond
        assertEquals(2500, puller("api").pollOnce());
        assertEquals(2500, ids().size());
        assertTrue(requests.size() >= 3, "several pages");

        // Three days later: one query per 24 hours.
        requests.clear();
        clock = Clock.fixed(NOW.plus(Duration.ofDays(3)), ZoneOffset.UTC);
        addApi("late1", NOW.plus(Duration.ofDays(1)), 200);
        addApi("late2", NOW.plus(Duration.ofDays(2)).plusSeconds(5), 200);
        assertEquals(2, puller("api").pollOnce());
        assertTrue(requests.size() >= 3, "a window per day: " + requests.size());
    }

    @Test
    void aBadTokenOrRateLimitIsReportedClearly() throws Exception {
        failWith = 401;
        SupabaseLogs.Refused r = assertThrows(SupabaseLogs.Refused.class, () -> puller("api").pollOnce());
        assertTrue(r.getMessage().contains("Logs: read only"));
        assertFalse(r.getMessage().contains(TOKEN), "the token is never written to a log");
        failWith = 429;
        SupabaseLogs.Busy b = assertThrows(SupabaseLogs.Busy.class, () -> puller("api").pollOnce());
        assertEquals(Duration.ofSeconds(7), b.wait);
        failWith = 500;
        assertThrows(java.io.IOException.class, () -> puller("api").pollOnce());
        failWith = 0;
        assertEquals(0, puller("api").pollOnce());
    }

    @Test
    void settingsAreChecked() {
        ObjectNode c = Json.MAPPER.createObjectNode();
        c.put("project_ref", "Bad Ref!");
        c.put("token_env", "X");
        assertThrows(IllegalArgumentException.class, () -> SupabasePuller.Settings.of(c));
        c.put("project_ref", REF);
        c.put("token_env", "lowercase");
        assertThrows(IllegalArgumentException.class, () -> SupabasePuller.Settings.of(c));
        c.put("token_env", "NIGRANI_SUPABASE_TOKEN");
        c.putArray("logs").add("storage");
        assertThrows(IllegalArgumentException.class, () -> SupabasePuller.Settings.of(c));
        c.remove("logs");
        SupabasePuller.Settings s = SupabasePuller.Settings.of(c);
        assertEquals(3, s.kinds().size());
        assertEquals(60, s.everySeconds());
        c.put("every_seconds", 5);
        assertThrows(IllegalArgumentException.class, () -> SupabasePuller.Settings.of(c));
    }
}
