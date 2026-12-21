package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.math.BigDecimal;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads a Supabase project's logs through the Management API (contract C9, source supabase_*):
 * {@code GET {api}/v1/projects/{ref}/analytics/endpoints/logs?sql=…&iso_timestamp_start=…&iso_timestamp_end=…}
 * with a project-scoped access token that only has "Logs: read only". Every log is a row in one table, logs,
 * with a source column and its fields in the string map log_attributes. A query may cover at most 24 hours.
 * <p>
 * Each query names exactly the fields NigraniAI uses, so emails, IP addresses, countries and user agents are
 * never fetched at all. Rows become mapped lines for LogValidator (API, Auth) or DbValidator (Postgres).
 */
public final class SupabaseLogs {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;
    public static final int PAGE = 1000;
    static final Duration MAX_WINDOW = Duration.ofHours(24).minusMinutes(1);
    private static final DateTimeFormatter SQL_TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSSSSS").withZone(ZoneOffset.UTC);

    /** The three kinds of Supabase log we read, with the C9 source each becomes. */
    public enum Kind {
        API("edge_logs", "supabase_api",
                "log_attributes['request.method'] AS method, log_attributes['request.path'] AS path, "
                        + "log_attributes['response.status_code'] AS status, log_attributes['response.origin_time'] AS origin_time, "
                        + "log_attributes['request_id'] AS request_id, log_attributes['trace_id'] AS trace_id"),
        AUTH("auth_logs", "supabase_auth",
                "log_attributes['level'] AS level, log_attributes['msg'] AS msg, log_attributes['path'] AS path, "
                        + "log_attributes['method'] AS method, log_attributes['status'] AS status, log_attributes['duration'] AS duration, "
                        + "log_attributes['auth_event.action'] AS action, log_attributes['auth_event.actor_id'] AS actor_id, "
                        + "log_attributes['request_id'] AS request_id"),
        POSTGRES("postgres_logs", "supabase_postgres",
                "event_message, log_attributes['parsed.user_name'] AS user_name, log_attributes['parsed.error_severity'] AS error_severity, "
                        + "log_attributes['parsed.sql_state_code'] AS sql_state, log_attributes['parsed.database_name'] AS database_name, "
                        + "log_attributes['parsed.command_tag'] AS command_tag, log_attributes['trace_id'] AS trace_id");

        final String table, source, fields;

        Kind(String table, String source, String fields) {
            this.table = table;
            this.source = source;
            this.fields = fields;
        }

        public String source() { return source; }

        public static Kind of(String name) {
            return switch (name.toLowerCase(Locale.ROOT)) {
                case "api", "edge_logs", "supabase_api" -> API;
                case "auth", "auth_logs", "supabase_auth" -> AUTH;
                case "postgres", "postgres_logs", "supabase_postgres" -> POSTGRES;
                default -> throw new IllegalArgumentException("unknown Supabase log '" + name + "' (use api, auth or postgres)");
            };
        }
    }

    /** The token was refused (401/403): retrying won't help until it is fixed. */
    public static final class Refused extends IOException {
        public Refused(String m) { super(m); }
    }

    /** Too many requests (429): wait this long. */
    public static final class Busy extends IOException {
        public final Duration wait;

        public Busy(Duration wait) {
            super("Supabase asks to slow down; waiting " + wait.toSeconds() + " s");
            this.wait = wait;
        }
    }

    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
    private final URI api;

    public SupabaseLogs(String apiBase) {
        this.api = URI.create(apiBase.endsWith("/") ? apiBase : apiBase + "/");
    }

    /** The query for one page: rows of this kind with timestamp at or after {@code from}, oldest first. */
    static String sql(Kind k, Instant from) {
        return "SELECT id, timestamp, " + k.fields + " FROM logs WHERE source = '" + k.table + "' AND timestamp >= '"
                + SQL_TIME.format(from) + "' ORDER BY timestamp ASC, id ASC LIMIT " + PAGE;
    }

    /** One page of rows between {@code from} and {@code to} (at most 24 hours apart). */
    public List<JsonNode> page(String ref, String token, Kind k, Instant from, Instant to) throws IOException {
        if (!ref.matches("[a-z0-9]{10,40}")) throw new IllegalArgumentException("project_ref must be the project's id (letters and digits)");
        String q = "v1/projects/" + ref + "/analytics/endpoints/logs?sql=" + enc(sql(k, from))
                + "&iso_timestamp_start=" + enc(from.truncatedTo(ChronoUnit.MINUTES).toString())
                + "&iso_timestamp_end=" + enc(to.truncatedTo(ChronoUnit.MINUTES).plus(Duration.ofMinutes(1)).toString());
        HttpRequest req = HttpRequest.newBuilder(api.resolve(q))
                .timeout(Duration.ofSeconds(60))
                .header("Authorization", "Bearer " + token)
                .header("Accept", "application/json")
                .GET().build();
        HttpResponse<String> res;
        try {
            res = http.send(req, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted", e);
        }
        int s = res.statusCode();
        if (s == 401 || s == 403) {
            throw new Refused("Supabase refused the access token (HTTP " + s + "). It needs access to project " + ref + " with Logs: read only");
        }
        if (s == 429) {
            long secs = res.headers().firstValueAsLong("X-RateLimit-Reset").orElse(60);
            if (secs > 3600) secs = Math.max(1, secs - Instant.now().getEpochSecond());    // an epoch time, not seconds
            throw new Busy(Duration.ofSeconds(Math.min(Math.max(secs, 1), 300)));
        }
        if (s != 200) throw new IOException("Supabase logs API answered HTTP " + s + ": " + cut(res.body()));
        JsonNode body = Json.MAPPER.readTree(res.body());
        JsonNode err = body.get("error");
        if (err != null && !err.isNull() && !(err.isTextual() && err.asText().isBlank())) {
            throw new IOException("Supabase logs query failed: " + cut(err.isTextual() ? err.asText() : err.path("message").asText(err.toString())));
        }
        List<JsonNode> rows = new ArrayList<>();
        body.path("result").forEach(r -> { if (r != null && r.isObject()) rows.add(r); });
        return rows;
    }

    // ---------------------------------------------------------------------------------------------------------
    // Rows → mapped lines

    /** A row turned into a line: which validator it goes to, or null if the row isn't worth keeping. */
    public record Line(ObjectNode mapped, boolean database) {}

    /** Supabase's own roles: their routine connections are not the client's activity. Their errors still count. */
    static final Set<String> INTERNAL_ROLES = Set.of("supabase_admin", "supabase_auth_admin", "supabase_storage_admin",
            "supabase_replication_admin", "supabase_read_only_user", "supabase_realtime_admin", "supabase_functions_admin",
            "authenticator", "pgbouncer", "supabase_etl_admin", "supabase_privileged_role");
    static final Pattern SLOW = Pattern.compile("(?s)^duration: ([0-9.]+) ms\\s+(?:statement|execute [^:]*): (.+)$");
    static final Pattern CONNECTED = Pattern.compile("^connection authorized: user=(\\S+)(?: database=(\\S+))?");
    private static final Pattern QUOTED = Pattern.compile("'(?:[^']|'')*'");
    private static final Pattern KEY_VALUES = Pattern.compile("\\)=\\((?:[^()]|\\([^()]*\\))*\\)");
    /** invalid input syntax for type integer: "abc" quotes the value in double quotes. */
    private static final Pattern INPUT_VALUE = Pattern.compile("(?i)(invalid input (?:syntax|value) for [^:\"]*):\\s*\"(?:[^\"]|\"\")*\"");

    public static Line toLine(Kind k, JsonNode r) {
        Instant at = time(r.get("timestamp"));
        if (at == null) return null;
        return switch (k) {
            case API -> api(r, at);
            case AUTH -> auth(r, at);
            case POSTGRES -> postgres(r, at);
        };
    }

    private static Line api(JsonNode r, Instant at) {
        ObjectNode o = base(at, "supabase-api", "request");
        String method = text(r, "method"), path = text(r, "path");
        Integer status = integer(text(r, "status"));
        if (method != null) o.put("http_method", method.toUpperCase(Locale.ROOT));
        if (path != null) o.put("route", path);
        if (status != null) o.put("http_status", status);
        Long ms = number(text(r, "origin_time"));
        if (ms != null) o.put("duration_ms", ms);
        o.put("level", status == null ? "INFO" : status >= 500 ? "ERROR" : status >= 400 ? "WARN" : "INFO");
        o.put("message", String.join(" ", nonNull(method == null ? null : method.toUpperCase(Locale.ROOT), path, status == null ? null : status.toString())).strip());
        if (o.get("message").asText().isEmpty()) o.put("message", "API request");
        trace(o, r);
        return new Line(o, false);
    }

    private static Line auth(JsonNode r, Instant at) {
        ObjectNode o = base(at, "supabase-auth", "security");
        String level = text(r, "level");
        o.put("level", level == null ? "INFO" : switch (level.toLowerCase(Locale.ROOT)) {
            case "warn", "warning" -> "WARN";
            case "error", "fatal", "panic" -> "ERROR";
            default -> "INFO";
        });
        String action = text(r, "action"), msg = text(r, "msg");
        if (action != null) o.put("event", action);
        String path = text(r, "path"), method = text(r, "method");
        if (path != null) o.put("route", path);
        if (method != null) o.put("http_method", method.toUpperCase(Locale.ROOT));
        Integer status = integer(text(r, "status"));
        if (status != null && status >= 100 && status <= 599) o.put("http_status", status);
        Long ns = number(text(r, "duration"));
        if (ns != null) o.put("duration_ms", Math.round(ns / 1_000_000.0));
        String actor = text(r, "actor_id");
        if (actor != null) o.put("actor_ref", actor);
        o.put("message", msg != null ? msg : action != null ? action : "auth event");
        trace(o, r);
        return new Line(o, false);
    }

    private static Line postgres(JsonNode r, Instant at) {
        String message = text(r, "event_message");
        if (message == null) return null;
        String user = text(r, "user_name"), db = text(r, "database_name");
        String severity = text(r, "error_severity");
        ObjectNode o;
        if (PgAudit.isAudit(message)) {
            try {
                o = PgAudit.read(message, user, db);
            } catch (PgAudit.NotAudit e) {
                return null;
            }
        } else if (severity != null && Set.of("ERROR", "FATAL", "PANIC").contains(severity.toUpperCase(Locale.ROOT))) {
            o = dbLine("db_error", operationOf(text(r, "command_tag")), user, db);
            o.put("level", "ERROR");
            o.put("status", "error");
            String state = text(r, "sql_state");
            if (state != null && state.length() == 5) o.put("sql_state", state);
            o.put("message", withoutValues(message));
        } else if (SLOW.matcher(message).find()) {
            Matcher m = SLOW.matcher(message);
            m.find();
            String statement = m.group(2).strip();
            o = dbLine("db_query", operationOf(statement.split("\\s+", 2)[0]), user, db);
            o.put("duration_ms", Math.round(Double.parseDouble(m.group(1))));
            o.put("slow", true);
            o.put("sql_template", statement);
        } else if (CONNECTED.matcher(message).find()) {
            if (user == null || INTERNAL_ROLES.contains(user)) return null;
            o = dbLine("db_connect", "CONNECT", user, db);
            o.put("message", "connection by " + user + (db == null ? "" : " to " + db));
        } else {
            return null;                                     // checkpoints, autovacuum and the like (C9 section 1)
        }
        o.put("logged_at", at.toString());
        o.put("source_file", "supabase");
        trace(o, r);
        return new Line(o, true);
    }

    private static ObjectNode dbLine(String event, String operation, String user, String db) {
        ObjectNode o = F.objectNode();
        o.put("kind", DbLogFormat.KIND);
        o.put("level", "INFO");
        o.put("event", event);
        o.put("operation", operation);
        o.put("service", db != null ? db : "postgres");
        if (user != null) o.put("db_user", user);
        return o;
    }

    /** A database message with the values it quotes taken out: 'text', Key (email)=(…) and input "…" become ?. */
    static String withoutValues(String message) {
        String m = INPUT_VALUE.matcher(message).replaceAll("$1: ?");
        return KEY_VALUES.matcher(QUOTED.matcher(m).replaceAll("?")).replaceAll(")=(?)");
    }

    static String operationOf(String tag) {
        if (tag == null) return "OTHER";
        String t = tag.trim().toUpperCase(Locale.ROOT);
        if (t.startsWith("CREATE") || t.startsWith("ALTER") || t.startsWith("DROP") || t.startsWith("COMMENT")) return "DDL";
        if (t.startsWith("GRANT") || t.startsWith("REVOKE")) return "ROLE";
        if (t.equals("AUTHENTICATION") || t.equals("STARTUP")) return "CONNECT";
        String first = t.split("\\s+")[0];
        return DbLogFormat.OPERATIONS.contains(first) ? first : "OTHER";
    }

    private static ObjectNode base(Instant at, String service, String kind) {
        ObjectNode o = F.objectNode();
        o.put("logged_at", at.toString());
        o.put("service", service);
        o.put("kind", kind);
        o.put("source_file", "supabase");
        return o;
    }

    private static void trace(ObjectNode o, JsonNode r) {
        String trace = text(r, "trace_id");
        if (trace != null) o.put("trace_id", trace);
        String req = text(r, "request_id");
        if (req != null) o.putObject("details").put("request_id", req);
    }

    /** Supabase's timestamp: epoch microseconds (or ms, s), or a time in text. */
    static Instant time(JsonNode v) {
        if (v == null || v.isNull()) return null;
        try {
            if (v.isNumber() || v.asText().matches("\\d{9,19}(\\.\\d+)?")) {
                BigDecimal n = new BigDecimal(v.asText());
                BigDecimal micros = n.compareTo(BigDecimal.valueOf(100_000_000_000_000L)) > 0 ? n            // µs
                        : n.compareTo(BigDecimal.valueOf(100_000_000_000L)) > 0 ? n.movePointRight(3)      // ms
                        : n.movePointRight(6);                                                            // s
                long us = micros.longValue();
                return Instant.ofEpochSecond(Math.floorDiv(us, 1_000_000), Math.floorMod(us, 1_000_000) * 1000L);
            }
            String s = v.asText().trim().replace(' ', 'T');
            if (s.matches(".*[zZ]$|.*[+-]\\d\\d:?\\d\\d$")) return OffsetDateTime.parse(s.replaceFirst("([+-]\\d\\d)(\\d\\d)$", "$1:$2")).toInstant();
            return LocalDateTime.parse(s).toInstant(ZoneOffset.UTC);
        } catch (RuntimeException e) {
            return null;
        }
    }

    private static String text(JsonNode r, String f) {
        JsonNode v = r.get(f);
        if (v == null || v.isNull()) return null;
        String s = v.asText().trim();
        return s.isEmpty() ? null : s;
    }

    private static Integer integer(String s) {
        Long n = number(s);
        return n == null || n > Integer.MAX_VALUE || n < 0 ? null : n.intValue();
    }

    private static Long number(String s) {
        if (s == null) return null;
        try {
            return Math.round(Double.parseDouble(s));
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static List<String> nonNull(String... parts) {
        List<String> out = new ArrayList<>();
        for (String p : parts) if (p != null) out.add(p);
        return out;
    }

    private static String enc(String s) {
        return URLEncoder.encode(s, StandardCharsets.UTF_8);
    }

    private static String cut(String s) {
        s = s == null ? "" : s.strip();
        return s.length() > 300 ? s.substring(0, 300) + "…" : s;
    }
}
