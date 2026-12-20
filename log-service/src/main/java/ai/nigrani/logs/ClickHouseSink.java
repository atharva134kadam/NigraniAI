package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Stores rows in ClickHouse over its HTTP interface: nigrani.activity_logs, and nigrani.database_logs for
 * database activity (contract C9); see clickhouse-schema.sql.
 * <ul>
 *   <li>Write once: before inserting, it asks ClickHouse which of the batch's ids it already holds (by
 *       client and time range, so the lookup uses the table's sort order) and skips them. A batch replayed
 *       after a crash is therefore not stored twice. The table is also a ReplacingMergeTree on id.</li>
 *   <li>Durable: the insert returns only when ClickHouse has written it to disk (fsync_after_insert).</li>
 *   <li>Server down or slow: an IOException, and the writer retries the batch with backoff.</li>
 *   <li>A row ClickHouse refuses (bad data): the batch is retried row by row, refused rows go to
 *       {deadLetterDir}/{client}.ndjson with the reason, and the rest is stored.</li>
 * </ul>
 */
public final class ClickHouseSink implements Sink {
    private static final Logger LOG = LoggerFactory.getLogger(ClickHouseSink.class);
    static final String TABLE = "nigrani.activity_logs";
    static final String DB_TABLE = "nigrani.database_logs";
    static final List<String> TABLES = List.of(TABLE, DB_TABLE);

    static String tableOf(Row r) {
        return r.database() ? DB_TABLE : TABLE;
    }

    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private final URI base;
    private final String user, password;
    private final Path deadLetterDir;

    public ClickHouseSink(String url, String user, String password, Path deadLetterDir) {
        this.base = URI.create(url.endsWith("/") ? url : url + "/");
        this.user = user;
        this.password = password;
        this.deadLetterDir = deadLetterDir;
    }

    /** Create the database and table if they don't exist (waits up to 2 minutes for ClickHouse to start). */
    public ClickHouseSink ensureSchema() throws IOException, InterruptedException {
        String sql;
        try (InputStream in = ClickHouseSink.class.getResourceAsStream("/clickhouse-schema.sql")) {
            sql = new String(in.readAllBytes(), StandardCharsets.UTF_8).replaceAll("--[^\n]*", "");
        }
        long until = System.currentTimeMillis() + 120_000;
        while (true) {
            try {
                for (String stmt : sql.split(";")) {
                    if (!stmt.isBlank()) query(stmt.strip(), Map.of());
                }
                LOG.info("ClickHouse ready at {} (tables {})", base, TABLES);
                return this;
            } catch (IOException e) {
                if (System.currentTimeMillis() > until) throw new IOException("ClickHouse at " + base + " is not reachable: " + e.getMessage(), e);
                LOG.info("waiting for ClickHouse at {} …", base);
                Thread.sleep(3000);
            }
        }
    }

    @Override
    public int write(List<Row> rows) throws IOException {
        if (rows.isEmpty()) return 0;
        Map<String, Map<String, List<Row>>> byTable = new LinkedHashMap<>();
        for (Row r : rows) {
            byTable.computeIfAbsent(tableOf(r), k -> new LinkedHashMap<>()).computeIfAbsent(r.clientId(), k -> new ArrayList<>()).add(r);
        }
        int stored = 0;
        for (Map.Entry<String, Map<String, List<Row>>> t : byTable.entrySet()) {
            List<String> fresh = new ArrayList<>();
            for (Map.Entry<String, List<Row>> e : t.getValue().entrySet()) {
                Set<String> have = existing(t.getKey(), e.getKey(), e.getValue());
                Set<String> inBatch = new HashSet<>();
                for (Row r : e.getValue()) {
                    if (have.contains(r.id()) || !inBatch.add(r.id())) continue;
                    fresh.add(toClickHouse(r));
                }
            }
            if (fresh.isEmpty()) continue;
            try {
                insert(t.getKey(), fresh);
                stored += fresh.size();
            } catch (Refused refused) {
                stored += insertOneByOne(t.getKey(), fresh, refused.getMessage());
            }
        }
        return stored;
    }

    /** Ids from this batch that ClickHouse already holds. */
    private Set<String> existing(String table, String client, List<Row> rows) throws IOException {
        Instant min = null, max = null;
        StringBuilder ids = new StringBuilder();
        for (Row r : rows) {
            Instant at = loggedAt(r);
            if (at != null) {
                if (min == null || at.isBefore(min)) min = at;
                if (max == null || at.isAfter(max)) max = at;
            }
            if (ids.length() > 0) ids.append(',');
            ids.append(quote(r.id()));
        }
        String where = "client_id = {client:String} AND id IN (" + ids + ")";
        Map<String, String> params = new LinkedHashMap<>();
        params.put("client", client);
        if (min != null) {
            where += " AND logged_at BETWEEN parseDateTime64BestEffort({min:String}, 3) AND parseDateTime64BestEffort({max:String}, 3)";
            params.put("min", min.toString());
            params.put("max", max.toString());
        }
        String out = query("SELECT id FROM " + table + " WHERE " + where + " FORMAT TabSeparated", params);
        Set<String> have = new HashSet<>();
        for (String line : out.split("\n")) if (!line.isBlank()) have.add(line.strip());
        return have;
    }

    private static Instant loggedAt(Row r) {
        try {
            JsonNode n = Json.MAPPER.readTree(r.json());
            return n.hasNonNull("logged_at") ? Instant.parse(n.get("logged_at").asText()) : null;
        } catch (IOException | RuntimeException e) {
            return null;
        }
    }

    /** A row in the shape the table wants: client_id added, details as JSON text. */
    static String toClickHouse(Row r) throws IOException {
        ObjectNode n = (ObjectNode) Json.MAPPER.readTree(r.json());
        ObjectNode out = Json.MAPPER.createObjectNode();
        out.put("client_id", r.clientId());
        out.setAll(n);
        JsonNode d = n.get("details");
        out.put("details", d == null || d.isNull() ? "{}" : d.toString());
        return out.toString();
    }

    static final class Refused extends IOException {
        Refused(String m) { super(m); }
    }

    private void insert(String table, List<String> jsonRows) throws IOException {
        String body = String.join("\n", jsonRows) + "\n";
        String q = "INSERT INTO " + table + " SETTINGS date_time_input_format='best_effort', input_format_skip_unknown_fields=1 FORMAT JSONEachRow";
        send(q, Map.of(), body);
    }

    private int insertOneByOne(String table, List<String> jsonRows, String firstError) throws IOException {
        LOG.warn("ClickHouse refused a batch for {} ({}); storing row by row", table, firstError);
        int ok = 0;
        for (String row : jsonRows) {
            try {
                insert(table, List.of(row));
                ok++;
            } catch (Refused r) {
                deadLetter(row, r.getMessage());
            }
        }
        return ok;
    }

    private void deadLetter(String row, String reason) throws IOException {
        JsonNode n = Json.MAPPER.readTree(row);
        String client = n.path("client_id").asText("unknown");
        Files.createDirectories(deadLetterDir);
        ObjectNode entry = Json.MAPPER.createObjectNode();
        entry.put("at", Instant.now().toString());
        entry.put("reason", reason.length() > 500 ? reason.substring(0, 500) : reason);
        entry.set("row", n);
        Files.writeString(deadLetterDir.resolve(client + ".ndjson"), entry + "\n", StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        LOG.warn("row {} refused by ClickHouse, kept in {}: {}", n.path("id").asText(), deadLetterDir.resolve(client + ".ndjson"), entry.get("reason").asText());
    }

    /** Run a statement and return the response body. */
    String query(String sql, Map<String, String> params) throws IOException {
        return send(sql, params, null);
    }

    /** Run a query and stream its result (for results too big to hold in memory). The caller closes it. */
    InputStream stream(String sql, Map<String, String> params) throws IOException {
        HttpRequest req = request(sql, params, null, Duration.ofMinutes(30));
        HttpResponse<InputStream> res;
        try {
            res = http.send(req, HttpResponse.BodyHandlers.ofInputStream());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted", e);
        }
        if (res.statusCode() == 200) return res.body();
        try (InputStream err = res.body()) {
            throw new IOException("HTTP " + res.statusCode() + ": " + new String(err.readAllBytes(), StandardCharsets.UTF_8).strip());
        }
    }

    private HttpRequest request(String sql, Map<String, String> params, String body, Duration timeout) {
        StringBuilder q = new StringBuilder("?wait_end_of_query=1");
        if (body != null) q.append("&query=").append(URLEncoder.encode(sql, StandardCharsets.UTF_8));
        params.forEach((k, v) -> q.append("&param_").append(k).append('=').append(URLEncoder.encode(v, StandardCharsets.UTF_8)));
        return HttpRequest.newBuilder(base.resolve(q.toString()))
                .timeout(timeout)
                .header("X-ClickHouse-User", user)
                .header("X-ClickHouse-Key", password)
                .POST(HttpRequest.BodyPublishers.ofString(body != null ? body : sql, StandardCharsets.UTF_8))
                .build();
    }

    private String send(String sql, Map<String, String> params, String body) throws IOException {
        HttpRequest req = request(sql, params, body, Duration.ofSeconds(60));
        HttpResponse<String> res;
        try {
            res = http.send(req, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted", e);
        }
        int s = res.statusCode();
        if (s == 200) return res.body();
        String msg = "HTTP " + s + ": " + res.body().strip();
        if (s == 400 || s == 404 || s == 413) throw new Refused(msg);      // the data or query is wrong: don't retry as is
        throw new IOException(msg);                                          // 5xx, auth, overload: retry with backoff
    }

    private static String quote(String s) {
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'";
    }

    @Override
    public void close() {}
}
