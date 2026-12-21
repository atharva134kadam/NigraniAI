package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Instant;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads MySQL and MariaDB logs (contract C9):
 * <ul>
 *   <li>{@code ?format=mysql_audit}: the MariaDB server_audit plugin's CSV (also Amazon RDS for MySQL and MariaDB,
 *       and Aurora), Percona's JSON audit log, and MySQL Enterprise's JSON audit log. Kept: statements (QUERY)
 *       and connections, failed ones as db_error. Disconnects and per-table events (READ, WRITE: the QUERY line
 *       already says it) are dropped.</li>
 *   <li>{@code ?format=mysql_log}: the error log (failed logins and errors are kept, notes dropped) and the slow
 *       query log (every entry is a slow db_query). A slow-log entry spans several lines; a shipper should send
 *       it as one record, but lines sent one by one in the same request are joined here too.</li>
 * </ul>
 * The client's address (host, ip) is never read.
 */
final class MySqlLogs {

    static final String AUDIT = "mysql_audit", LOG = "mysql_log";

    // ---------------------------------------------------------------- audit

    static ServerLogs.Result audit(List<Object> records, ZoneId zone) {
        List<ServerLogs.Entry> out = new ArrayList<>();
        List<IngestService.Reject> rejected = new ArrayList<>();
        int dropped = 0;
        for (int i = 0; i < records.size(); i++) {
            Object r = records.get(i);
            try {
                if (r instanceof JsonNode j) {
                    ObjectNode o = j.has("audit_record") ? percona(j.get("audit_record"), zone) : enterprise(j, zone);
                    if (o == null) dropped++;
                    else out.add(new ServerLogs.Entry(o, AUDIT, i, j.toString()));
                } else if (r instanceof String s) {
                    for (String line : s.split("\\r?\\n")) {
                        if (line.isBlank()) continue;
                        ObjectNode o = serverAudit(line, zone);
                        if (o == null) dropped++;
                        else out.add(new ServerLogs.Entry(o, AUDIT, i, line));
                    }
                } else {
                    rejected.add(new IngestService.Reject(i, "no log line in this record"));
                }
            } catch (Unreadable e) {
                rejected.add(new IngestService.Reject(i, e.getMessage()));
            }
        }
        return new ServerLogs.Result(out, rejected, dropped);
    }

    static final class Unreadable extends Exception {
        Unreadable(String why) { super(why); }
    }

    /**
     * MariaDB server_audit: timestamp,serverhost,username,host,connectionid,queryid,operation,database,object,retcode
     * <pre>20261221 10:15:02,db1,app,10.0.0.5,12,345,QUERY,shop,'SELECT * FROM orders WHERE id=5',0</pre>
     */
    static ObjectNode serverAudit(String line, ZoneId zone) throws Unreadable {
        List<String> f = csv(line);
        if (f.size() < 10) throw new Unreadable("a server_audit line has 10 fields, this one has " + f.size());
        Instant at = ServerLogs.time(f.get(0), zone);
        if (at == null) throw new Unreadable("can't read the time '" + cut(f.get(0)) + "'");
        String user = ServerLogs.known(f.get(2)), db = ServerLogs.known(f.get(7));
        String op = f.get(6).trim().toUpperCase(Locale.ROOT);
        int code = code(f.get(9));
        ObjectNode o;
        if (op.equals("CONNECT") || op.equals("FAILED_CONNECT")) {
            o = connect(user, db, code != 0 || op.equals("FAILED_CONNECT"), code);
        } else if (op.startsWith("QUERY")) {
            o = statement(f.get(8), user, db, code);
        } else {
            return null;                                        // DISCONNECT, READ, WRITE, CREATE… (the QUERY says it)
        }
        if (o != null) o.put("logged_at", at.toString());
        return o;
    }

    /** Percona: {"audit_record":{"name":"Query","timestamp":"2026-12-21T10:15:02 UTC","sqltext":"…","user":"app[app] @ localhost []","db":"shop","status":0}}. */
    static ObjectNode percona(JsonNode a, ZoneId zone) throws Unreadable {
        Instant at = ServerLogs.time(text(a, "timestamp"), zone);
        if (at == null) throw new Unreadable("can't read the time '" + cut(text(a, "timestamp")) + "'");
        String name = text(a, "name") == null ? "" : text(a, "name").toUpperCase(Locale.ROOT);
        String user = accountUser(text(a, "user")), db = ServerLogs.known(text(a, "db"));
        int code = code(text(a, "status"));
        ObjectNode o = switch (name) {
            case "CONNECT" -> connect(user, db, code != 0, code);
            case "QUERY", "EXECUTE" -> text(a, "sqltext") == null ? null : statement(text(a, "sqltext"), user, db, code);
            default -> null;                                    // Quit, Change user, NoAudit…
        };
        if (o != null) o.put("logged_at", at.toString());
        return o;
    }

    /** MySQL Enterprise (audit_log_format=JSON): {"timestamp":"2026-12-21 10:15:02","class":"general","event":"status","account":{"user":"app"},"general_data":{"query":"…","status":0}}. */
    static ObjectNode enterprise(JsonNode j, ZoneId zone) throws Unreadable {
        if (!j.has("class")) throw new Unreadable("not a MySQL audit record");
        Instant at = ServerLogs.time(text(j, "timestamp"), zone);
        if (at == null) throw new Unreadable("can't read the time '" + cut(text(j, "timestamp")) + "'");
        String cls = text(j, "class"), event = text(j, "event");
        String user = ServerLogs.known(j.path("account").path("user").asText(null));
        if (user == null) user = ServerLogs.known(j.path("login").path("user").asText(null));
        ObjectNode o = null;
        if ("connection".equals(cls) && "connect".equals(event)) {
            int code = code(j.path("connection_data").path("status").asText("0"));
            o = connect(user, ServerLogs.known(j.path("connection_data").path("db").asText(null)), code != 0, code);
        } else if ("general".equals(cls) && "status".equals(event)) {
            JsonNode g = j.path("general_data");
            String q = g.path("query").asText(null);
            if (q != null && !q.isBlank()) o = statement(q, user, null, code(g.path("status").asText("0")));
        }
        if (o != null) o.put("logged_at", at.toString());
        return o;
    }

    /** A logged statement: db_query, or db_error if it failed. Null for housekeeping (SET, SHOW, COMMIT…). */
    private static ObjectNode statement(String sql, String user, String db, int code) {
        ObjectNode o = ServerLogs.query(sql, user, db, "mysql");
        if (o == null || code == 0) return o;
        o.put("event", "db_error");
        o.put("level", "ERROR");
        o.put("status", "error");
        o.putObject("details").put("mysql_error", code);
        return o;
    }

    private static ObjectNode connect(String user, String db, boolean failed, int code) {
        ObjectNode o = ServerLogs.dbLine(failed ? "db_error" : "db_connect", "CONNECT", user, db, "mysql");
        String who = user == null ? "unknown user" : user;
        if (failed) {
            o.put("level", "WARN");
            o.put("status", "error");
            if (code == 1045 || code == 1044 || code == 1698) o.put("sql_state", code == 1044 ? "42000" : "28000");
            if (code != 0) o.putObject("details").put("mysql_error", code);
            o.put("message", "login failed for " + who);
        } else {
            o.put("message", "connection by " + who + (db == null ? "" : " to " + db));
        }
        return o;
    }

    /** server_audit's CSV: 'quoted' fields use backslash escapes (\' \\ \n). */
    static List<String> csv(String s) {
        List<String> out = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        boolean quoted = false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (quoted) {
                if (c == '\\' && i + 1 < s.length()) {
                    char n = s.charAt(++i);
                    cur.append(switch (n) {
                        case 'n' -> '\n';
                        case 'r' -> '\r';
                        case 't' -> '\t';
                        default -> n;
                    });
                } else if (c == '\'' && i + 1 < s.length() && s.charAt(i + 1) == '\'') {
                    cur.append('\'');
                    i++;
                } else if (c == '\'') {
                    quoted = false;
                } else {
                    cur.append(c);
                }
            } else if (c == '\'' && cur.isEmpty()) {
                quoted = true;
            } else if (c == ',') {
                out.add(cur.toString());
                cur.setLength(0);
            } else {
                cur.append(c);
            }
        }
        out.add(cur.toString());
        return out;
    }

    // ---------------------------------------------------------------- error log and slow log

    /** 2026-12-21T10:15:02.123456Z 12 [Warning] [MY-010055] [Server] … (MySQL 8) · 2026-12-21  4:15:02 0 [Note] … (MariaDB pads the hour with a space; MySQL 5.x). */
    private static final Pattern ERROR_LINE = Pattern.compile(
            "^(\\d{4}-\\d{2}-\\d{2}(?:T| {1,2})\\d{1,2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})?)\\s+(\\d+)\\s+\\[(\\w+)\\](?:\\s+\\[(MY-\\d+)\\])?(?:\\s+\\[\\w+\\])?\\s+(.*)$");
    private static final Pattern ACCESS_DENIED = Pattern.compile("^Access denied for user '([^']*)'@'[^']*'(?: to database '([^']*)')?");
    private static final Pattern SLOW_TIME = Pattern.compile("^# Time:\\s*(.+?)\\s*$");
    private static final Pattern SLOW_USER = Pattern.compile("^# User@Host:\\s*([^\\[\\s]*)\\[");
    private static final Pattern SLOW_STATS = Pattern.compile("^# Query_time:\\s*([0-9.]+)\\s+Lock_time:\\s*([0-9.]+)\\s+Rows_sent:\\s*(\\d+)\\s+Rows_examined:\\s*(\\d+)");
    /** MariaDB and Percona write these on lines of their own. */
    private static final Pattern SLOW_SCHEMA = Pattern.compile("\\bSchema:\\s*([\\w$]+)");
    private static final Pattern SLOW_AFFECTED = Pattern.compile("\\bRows_affected:\\s*(\\d+)");
    private static final Pattern USE = Pattern.compile("(?i)^use\\s+`?([\\w$]+)`?;?\\s*$");
    private static final Pattern SET_TIMESTAMP = Pattern.compile("(?i)^SET\\s+timestamp=(\\d+);?\\s*$");
    private static final Pattern FILE_HEADER = Pattern.compile("^(?:\\S*mysqld.*Version:|Tcp port:|Time\\s+Id\\s+Command)");

    /** One slow-log entry being read. */
    private static final class Slow {
        final int index;
        final StringBuilder key = new StringBuilder(), sql = new StringBuilder();
        String time, user, db;
        long stamp = -1;
        double seconds = -1, lock = -1;
        long sent = -1, examined = -1, affected = -1;

        Slow(int index) { this.index = index; }
    }

    static ServerLogs.Result serverLog(List<Object> records, ZoneId zone) {
        List<ServerLogs.Entry> out = new ArrayList<>();
        List<IngestService.Reject> rejected = new ArrayList<>();
        int[] dropped = {0};
        Slow cur = null;
        String lastTime = null;
        for (int i = 0; i < records.size(); i++) {
            if (!(records.get(i) instanceof String s)) {
                rejected.add(new IngestService.Reject(i, "send the MySQL error log or slow log as text lines"));
                continue;
            }
            for (String line : s.split("\\r?\\n")) {
                if (line.isBlank()) continue;
                Matcher m;
                if ((m = SLOW_TIME.matcher(line)).find()) {
                    finish(cur, out, rejected, dropped, zone);
                    cur = new Slow(i);
                    cur.time = m.group(1);
                    lastTime = cur.time;
                    cur.key.append(line);
                } else if (line.startsWith("# User@Host:")) {
                    if (cur == null || cur.user != null) {
                        finish(cur, out, rejected, dropped, zone);
                        cur = new Slow(i);
                        cur.time = lastTime;                    // MariaDB writes # Time once per second
                    }
                    Matcher u = SLOW_USER.matcher(line);
                    if (u.find()) cur.user = ServerLogs.known(u.group(1));
                    cur.key.append('\n').append(line);
                } else if (line.startsWith("#")) {
                    if (cur != null) {
                        if ((m = SLOW_STATS.matcher(line)).find()) {
                            cur.seconds = Double.parseDouble(m.group(1));
                            cur.lock = Double.parseDouble(m.group(2));
                            cur.sent = Long.parseLong(m.group(3));
                            cur.examined = Long.parseLong(m.group(4));
                        }
                        if ((m = SLOW_SCHEMA.matcher(line)).find()) cur.db = m.group(1);
                        if ((m = SLOW_AFFECTED.matcher(line)).find()) cur.affected = Long.parseLong(m.group(1));
                        cur.key.append('\n').append(line);
                    }
                } else if ((m = ERROR_LINE.matcher(line)).matches()) {
                    finish(cur, out, rejected, dropped, zone);
                    cur = null;
                    ObjectNode o = errorLine(m, zone);
                    if (o == null) {
                        dropped[0]++;
                    } else if (!o.hasNonNull("logged_at")) {
                        rejected.add(new IngestService.Reject(i, "can't read the time '" + cut(m.group(1)) + "'"));
                    } else {
                        out.add(new ServerLogs.Entry(o, LOG, i, line));
                    }
                } else if (FILE_HEADER.matcher(line).find()) {
                    // the slow log's file header
                } else if (cur != null) {
                    if ((m = USE.matcher(line.strip())).find()) cur.db = m.group(1);
                    else if ((m = SET_TIMESTAMP.matcher(line.strip())).find()) cur.stamp = Long.parseLong(m.group(1));
                    else cur.sql.append(cur.sql.isEmpty() ? "" : "\n").append(line);
                    cur.key.append('\n').append(line);
                } else {
                    dropped[0]++;
                }
            }
        }
        finish(cur, out, rejected, dropped, zone);
        return new ServerLogs.Result(out, rejected, dropped[0]);
    }

    private static void finish(Slow s, List<ServerLogs.Entry> out, List<IngestService.Reject> rejected, int[] dropped, ZoneId zone) {
        if (s == null) return;
        if (s.sql.isEmpty()) {
            dropped[0]++;
            return;
        }
        Instant at = s.stamp >= 0 ? Instant.ofEpochSecond(s.stamp) : ServerLogs.time(s.time, zone);
        if (at == null) {
            rejected.add(new IngestService.Reject(s.index, "a slow-log entry without a readable time"));
            return;
        }
        ObjectNode o = ServerLogs.query(s.sql.toString(), s.user, s.db, "mysql");
        if (o == null) {
            dropped[0]++;
            return;
        }
        o.put("logged_at", at.toString());
        o.put("slow", true);
        if (s.seconds >= 0) o.put("duration_ms", Math.round(s.seconds * 1000));
        boolean select = o.get("operation").asText().equals("SELECT");
        if (select && s.sent >= 0) o.put("row_count", s.sent);
        else if (!select && s.affected >= 0) o.put("row_count", s.affected);
        ObjectNode d = o.putObject("details");
        if (s.examined >= 0) d.put("rows_examined", s.examined);
        if (s.lock >= 0) d.put("lock_ms", Math.round(s.lock * 1000));
        o.put("source_file", "mysql_slow_log");
        out.add(new ServerLogs.Entry(o, LOG, s.index, s.key.toString()));
    }

    /** A failed login or an error from the error log; null for notes, warnings and startup lines. */
    private static ObjectNode errorLine(Matcher m, ZoneId zone) {
        String level = m.group(3).toUpperCase(Locale.ROOT), msg = m.group(5);
        Matcher denied = ACCESS_DENIED.matcher(msg);
        ObjectNode o;
        if (denied.find()) {
            String user = ServerLogs.known(denied.group(1)), db = denied.group(2);
            o = connect(user, db, true, db == null ? 1045 : 1044);
        } else if (level.equals("ERROR")) {
            o = ServerLogs.dbLine("db_error", "OTHER", null, null, "mysql");
            o.put("level", "ERROR");
            o.put("status", "error");
            o.put("message", SupabaseLogs.withoutValues(ServerLogs.firstLine(msg)));
        } else {
            return null;
        }
        if (m.group(4) != null) {
            ObjectNode d = o.has("details") ? (ObjectNode) o.get("details") : o.putObject("details");
            d.put("mysql_code", m.group(4));
        }
        o.put("source_file", "mysql_error_log");
        Instant at = ServerLogs.time(m.group(1), zone);
        if (at != null) o.put("logged_at", at.toString());
        return o;
    }

    // ---------------------------------------------------------------- helpers

    /** "app[app] @ localhost [10.0.0.5]" or "app" → app. */
    static String accountUser(String s) {
        if (s == null) return null;
        String t = s.strip();
        int cut = t.indexOf('[');
        if (cut < 0) cut = t.indexOf(' ');
        if (cut < 0) cut = t.indexOf('@');
        return ServerLogs.known(cut < 0 ? t : t.substring(0, cut));
    }

    private static int code(String s) {
        try {
            return s == null ? 0 : Integer.parseInt(s.strip());
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    private static String text(JsonNode j, String f) {
        JsonNode v = j.get(f);
        return v == null || v.isNull() ? null : v.asText();
    }

    private static String cut(String s) {
        return s == null ? "" : s.length() > 40 ? s.substring(0, 40) : s;
    }

    private MySqlLogs() {}
}
