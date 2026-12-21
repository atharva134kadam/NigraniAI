package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.time.DateTimeException;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Raw database log lines sent with {@code POST /ingest?format=…} (contract C9, section 1), read into
 * database-activity lines for DbValidator. A shipper (Fluent Bit, Vector) only tails a file and posts what it
 * reads; the reading happens here:
 * <ul>
 *   <li>{@code pgaudit}, {@code postgres_log}: the PostgreSQL server log, as text or jsonlog ({@link PostgresLog}).</li>
 *   <li>{@code mysql_audit}: MariaDB / Amazon RDS server_audit, Percona and MySQL Enterprise JSON audit ({@link MySqlLogs}).</li>
 *   <li>{@code mysql_log}: the MySQL / MariaDB error log and slow query log ({@link MySqlLogs}).</li>
 * </ul>
 * The raw line is never stored: only what is read from it, with SQL made into a template by DbValidator.
 */
public final class ServerLogs {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    public static final Set<String> FORMATS = Set.of("pgaudit", "postgres_log", "mysql_audit", "mysql_log");

    /**
     * One line read: the mapped line, its source, the request record it started in (for rejects), and the text
     * its fixed id is made from, so a line the shipper sends twice is stored once.
     */
    public record Entry(ObjectNode mapped, String source, int index, String key) {}

    /** What one request gave: lines to store, lines refused (with why), and lines dropped as not activity. */
    public record Result(List<Entry> entries, List<IngestService.Reject> rejected, int dropped) {}

    /** Read the records of one request in the given format. {@code zone} is for times written without one. */
    public static Result read(String format, List<Object> records, ZoneId zone) {
        Result r = switch (format) {
            case "pgaudit", "postgres_log" -> PostgresLog.read(records, zone);
            case "mysql_audit" -> MySqlLogs.audit(records, zone);
            case "mysql_log" -> MySqlLogs.serverLog(records, zone);
            default -> throw new IllegalArgumentException("unknown format " + format);
        };
        r.rejected().sort(java.util.Comparator.comparingInt(IngestService.Reject::index));
        return r;
    }

    // ---------------------------------------------------------------- the request body

    /**
     * The records of a request body: plain text (one line each), NDJSON, or a JSON array. A JSON record from a
     * shipper carries the line in {@code log} (Fluent Bit) or {@code message} (Vector); a record that is itself a
     * parsed log record (PostgreSQL jsonlog, a JSON audit record) is kept whole. Each record is a String or an
     * ObjectNode; null for a JSON value that holds no line.
     */
    static List<Object> records(byte[] body) throws IOException {
        String s = new String(body, StandardCharsets.UTF_8);
        if (s.startsWith("\uFEFF")) s = s.substring(1);
        String t = s.strip();
        List<Object> out = new ArrayList<>();
        if (t.isEmpty()) return out;
        if (t.startsWith("[")) {
            try {
                JsonNode arr = Json.MAPPER.readTree(t);
                if (arr.isArray()) {
                    for (JsonNode n : arr) out.add(unwrap(n));
                    return out;
                }
            } catch (IOException notJson) {
                // a text line that starts with [ (or a MySQL audit file fragment): read line by line
            }
        }
        if (t.startsWith("{")) {
            try {
                out.add(unwrap(Json.MAPPER.readTree(t)));       // one (possibly pretty-printed) object
                return out;
            } catch (IOException notOne) {
                // NDJSON or text
            }
        }
        for (String line : s.split("\\r?\\n")) {
            if (line.isBlank()) continue;
            String l = line.strip();
            if (l.startsWith("{")) {
                try {
                    out.add(unwrap(Json.MAPPER.readTree(trimJsonListMarks(l))));
                    continue;
                } catch (IOException notJson) {
                    // text that starts with {
                }
            }
            out.add(line);
            if (out.size() > IngestService.MAX_LINES) break;
        }
        return out;
    }

    /** The line inside one shipper record. */
    static Object unwrap(JsonNode n) {
        if (n == null || n.isNull()) return null;
        if (n.isTextual()) return textOrJson(n.asText());
        if (!n.isObject()) return null;
        if (isRecord(n)) return n;
        for (String k : new String[]{"log", "message", "MESSAGE", "msg"}) {
            JsonNode v = n.get(k);
            if (v == null) continue;
            if (v.isTextual()) return textOrJson(v.asText());
            if (v.isObject()) return v;
        }
        return null;
    }

    /** A parsed log record we can read whole: PostgreSQL jsonlog, Percona or MySQL Enterprise JSON audit. */
    private static boolean isRecord(JsonNode n) {
        return n.has("error_severity") || n.has("audit_record") || n.has("class") && n.has("timestamp") && n.has("event");
    }

    private static Object textOrJson(String s) {
        String t = s.strip();
        if (t.startsWith("{")) {
            try {
                JsonNode inner = Json.MAPPER.readTree(trimJsonListMarks(t));
                if (inner.isObject() && isRecord(inner)) return inner;
            } catch (IOException notJson) {
                // keep as text
            }
        }
        return s;
    }

    /** A MySQL Enterprise audit file is one JSON list: "{…}," lines. */
    private static String trimJsonListMarks(String s) {
        String t = s.strip();
        if (t.endsWith(",")) t = t.substring(0, t.length() - 1);
        return t;
    }

    // ---------------------------------------------------------------- times

    private static final Pattern TIME = Pattern.compile(
            "^(\\d{4})-?(\\d{2})-?(\\d{2})[T ]\\s*(\\d{1,2}):(\\d{2}):(\\d{2})(?:[.,](\\d{1,9}))?\\s*(Z|[A-Za-z][A-Za-z0-9/_+-]*|[+-]\\d{2}(?::?\\d{2})?)?$");
    /** MariaDB / old MySQL slow log: 261221 10:15:02. */
    private static final Pattern SHORT_TIME = Pattern.compile("^(\\d{2})(\\d{2})(\\d{2})\\s+(\\d{1,2}):(\\d{2}):(\\d{2})$");

    /**
     * A time as database logs write it: 2026-12-21 10:15:02.123 UTC, 2026-12-21T10:15:02.123456Z,
     * 20261221 10:15:02, 261221 10:15:02, +05:30 or a zone name (IST is India), or epoch seconds / ms / µs.
     * {@code zone} is used when the text has none. Null if it can't be read.
     */
    static Instant time(String text, ZoneId zone) {
        if (text == null) return null;
        String s = text.strip();
        try {
            if (s.matches("\\d{10,19}(\\.\\d+)?")) {
                BigDecimal n = new BigDecimal(s);
                BigDecimal micros = n.compareTo(BigDecimal.valueOf(100_000_000_000_000L)) > 0 ? n
                        : n.compareTo(BigDecimal.valueOf(100_000_000_000L)) > 0 ? n.movePointRight(3) : n.movePointRight(6);
                long us = micros.longValue();
                return Instant.ofEpochSecond(Math.floorDiv(us, 1_000_000L), Math.floorMod(us, 1_000_000L) * 1000L);
            }
            Matcher m = TIME.matcher(s);
            if (m.matches()) {
                String frac = m.group(7) == null ? "0" : (m.group(7) + "000000000").substring(0, 9);
                LocalDateTime t = LocalDateTime.of(Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2)), Integer.parseInt(m.group(3)),
                        Integer.parseInt(m.group(4)), Integer.parseInt(m.group(5)), Integer.parseInt(m.group(6)), Integer.parseInt(frac));
                ZoneId z = zoneOf(m.group(8), zone);
                return z == null ? null : t.atZone(z).toInstant();
            }
            m = SHORT_TIME.matcher(s);
            if (m.matches()) {
                LocalDateTime t = LocalDateTime.of(2000 + Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2)), Integer.parseInt(m.group(3)),
                        Integer.parseInt(m.group(4)), Integer.parseInt(m.group(5)), Integer.parseInt(m.group(6)));
                return t.atZone(zone).toInstant();
            }
        } catch (DateTimeException | NumberFormatException | ArithmeticException e) {
            return null;
        }
        return null;
    }

    /** The zone a log wrote, or {@code fallback} if it wrote none. Null if unknown. */
    static ZoneId zoneOf(String token, ZoneId fallback) {
        if (token == null || token.isBlank()) return fallback;
        String t = token.strip();
        switch (t.toUpperCase(Locale.ROOT)) {
            case "Z", "UTC", "GMT", "UCT" -> {
                return ZoneOffset.UTC;
            }
            case "IST" -> {
                return ZoneOffset.ofHoursMinutes(5, 30);    // India (ZoneId's IST is the same)
            }
            default -> {
                // numeric or a named zone below
            }
        }
        try {
            if (t.startsWith("+") || t.startsWith("-")) return ZoneOffset.of(t.length() == 5 && t.indexOf(':') < 0 ? t.substring(0, 3) + ":" + t.substring(3) : t);
            return ZoneId.of(t, ZoneId.SHORT_IDS);
        } catch (DateTimeException e) {
            return null;
        }
    }

    // ---------------------------------------------------------------- statements

    /** Statements that are housekeeping, not activity: transactions, session settings, pings. */
    private static final Set<String> ROUTINE = Set.of("BEGIN", "COMMIT", "ROLLBACK", "START", "END", "SET", "SHOW", "USE",
            "SAVEPOINT", "RELEASE", "DISCARD", "DEALLOCATE", "RESET", "LISTEN", "UNLISTEN", "PREPARE", "XA", "PING");
    private static final Pattern MAIN_VERB = Pattern.compile("(?is)\\)\\s*(SELECT|INSERT|UPDATE|DELETE|MERGE)\\b");
    private static final Pattern LEADING_COMMENT = Pattern.compile("(?s)^\\s*(?:/\\*.*?\\*/\\s*|--[^\\n]*\\n\\s*)*");

    /** The statement without a trailing ; and leading comments. */
    static String statement(String sql) {
        String s = LEADING_COMMENT.matcher(sql).replaceFirst("").strip();
        while (s.endsWith(";")) s = s.substring(0, s.length() - 1).stripTrailing();
        return s;
    }

    /** First keyword, upper case ("" if none). */
    static String verb(String sql) {
        Matcher m = Pattern.compile("^([A-Za-z]+)").matcher(sql);
        return m.find() ? m.group(1).toUpperCase(Locale.ROOT) : "";
    }

    /** The C9 operation of a statement: its command, DDL, ROLE, or OTHER. WITH … SELECT counts as SELECT. */
    static String operation(String sql) {
        String v = verb(sql);
        if (v.equals("WITH")) {
            Matcher m = MAIN_VERB.matcher(sql);
            String last = null;
            while (m.find()) last = m.group(1).toUpperCase(Locale.ROOT);
            return last == null ? "OTHER" : last;
        }
        if (v.equals("REPLACE")) return "INSERT";
        return SupabaseLogs.operationOf(v);
    }

    /**
     * A db_query line for one statement the database logged, or null for housekeeping (BEGIN, SET, SHOW…). DDL
     * that adds, drops or changes a column or table becomes db_schema_change.
     */
    static ObjectNode query(String sql, String user, String database, String fallbackService) {
        String s = statement(sql);
        if (s.isEmpty()) return null;
        String v = verb(s);
        if (ROUTINE.contains(v)) return null;
        String op = operation(s);
        ObjectNode o = dbLine("db_query", op, user, database, fallbackService);
        o.put("sql_template", s);
        if (op.equals("DDL")) o.put("event", PgAudit.schemaChange(o, s));
        return o;
    }

    /** A bare database-activity line. */
    static ObjectNode dbLine(String event, String operation, String user, String database, String fallbackService) {
        ObjectNode o = F.objectNode();
        o.put("kind", DbLogFormat.KIND);
        o.put("level", "INFO");
        o.put("event", event);
        o.put("operation", operation);
        o.put("service", database != null ? database : fallbackService);
        if (user != null) o.put("db_user", user);
        return o;
    }

    /** "", "[unknown]" and the like mean "not known". */
    static String known(String s) {
        if (s == null) return null;
        String t = s.strip();
        return t.isEmpty() || t.equals("[unknown]") || t.equals("unknown") || t.equals("-") ? null : t;
    }

    /** The first line of a message, cut to the message limit. */
    static String firstLine(String s) {
        int nl = s.indexOf('\n');
        String t = (nl < 0 ? s : s.substring(0, nl)).strip();
        return t.length() > LogFormat.MAX_MESSAGE_CHARS ? t.substring(0, LogFormat.MAX_MESSAGE_CHARS) : t;
    }

    private ServerLogs() {}
}
