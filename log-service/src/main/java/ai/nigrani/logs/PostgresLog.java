package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Instant;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads the PostgreSQL server log ({@code ?format=postgres_log} or {@code ?format=pgaudit}, contract C9):
 * <ul>
 *   <li>text lines with a log_line_prefix that starts with the time: {@code '%m [%p] %q%u@%d '} (recommended,
 *       Debian's default), {@code '%m [%p] '} (Docker's default, no user), Amazon RDS's {@code '%t:%r:%u@%d:[%p]:'},
 *       or any prefix with {@code user=…,db=…}. A line that doesn't start with a time continues the one before.</li>
 *   <li>jsonlog records (PostgreSQL 15 and later), one JSON object per line.</li>
 * </ul>
 * Kept: pgAudit records (source {@code pgaudit}); errors (db_error, with the failing statement from the
 * STATEMENT line that follows); statements logged by log_statement or log_min_duration_statement (db_query);
 * connections (db_connect). Everything else (checkpoints, autovacuum, DETAIL lines) is dropped. DETAIL and the
 * remote address are never read: they can hold values and IP addresses.
 */
final class PostgresLog {

    static final String SOURCE = "postgres_log", AUDIT_SOURCE = "pgaudit";

    private static final String TIME = "\\d{4}-\\d{2}-\\d{2}[ T]\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?: ?(?:[A-Z]{2,5}|[+-]\\d{2}(?::?\\d{2})?))?";
    private static final Pattern LINE = Pattern.compile("^(" + TIME + ")(.*?)\\b(LOG|ERROR|FATAL|PANIC|WARNING|NOTICE|INFO|DEBUG[1-5]?|DETAIL|HINT|STATEMENT|CONTEXT|QUERY|LOCATION):\\s+(.*)$");
    private static final Pattern PID = Pattern.compile("\\[(\\d+)(?:-\\d+)?\\]");
    private static final Pattern USER_AT_DB = Pattern.compile("(?:^|[\\s:\\]])((?:\\[unknown\\]|[\\w$.-]+)?)@((?:\\[unknown\\]|[\\w$.-]+)?)(?=[\\s:\\[]|$)");
    private static final Pattern USER_EQ = Pattern.compile("\\buser=([\\w$.-]+)");
    private static final Pattern DB_EQ = Pattern.compile("\\b(?:db|database)=([\\w$.-]+)");
    private static final Pattern LOGGED_STATEMENT = Pattern.compile("(?s)^(?:statement|execute [^:]*): (.+)$");
    private static final Pattern CONNECT_FAILED = Pattern.compile("^(?:password authentication failed|no pg_hba\\.conf entry|role \"[^\"]*\" does not exist|database \"[^\"]*\" does not exist|Ident authentication failed|PAM authentication failed|certificate authentication failed)");
    private static final Set<String> ERRORS = Set.of("ERROR", "FATAL", "PANIC");
    private static final Set<String> FOLLOWERS = Set.of("DETAIL", "HINT", "CONTEXT", "QUERY", "LOCATION");

    /** One log entry, before it is read. */
    private static final class Raw {
        final int index;
        final StringBuilder key = new StringBuilder();
        String time, pid, user, db, severity, state, statement;
        StringBuilder message;
        boolean json;

        Raw(int index) { this.index = index; }
    }

    static ServerLogs.Result read(List<Object> records, ZoneId zone) {
        List<Raw> raws = new ArrayList<>();
        List<IngestService.Reject> rejected = new ArrayList<>();
        int dropped = 0;
        Raw cur = null;
        for (int i = 0; i < records.size(); i++) {
            Object r = records.get(i);
            if (r instanceof JsonNode j) {
                if (!j.has("error_severity")) {
                    rejected.add(new IngestService.Reject(i, "not a PostgreSQL log line (send the text log or jsonlog)"));
                    continue;
                }
                Raw x = new Raw(i);
                x.json = true;
                x.time = text(j, "timestamp");
                x.pid = text(j, "pid");
                x.user = text(j, "user");
                x.db = text(j, "dbname");
                x.severity = text(j, "error_severity");
                x.state = text(j, "state_code");
                x.statement = text(j, "statement");
                x.message = new StringBuilder(text(j, "message") == null ? "" : text(j, "message"));
                x.key.append(j);
                raws.add(x);
                cur = null;
                continue;
            }
            if (!(r instanceof String s)) {
                rejected.add(new IngestService.Reject(i, "no log line in this record"));
                continue;
            }
            for (String line : s.split("\\r?\\n")) {
                Matcher m = LINE.matcher(line);
                if (m.matches()) {
                    cur = new Raw(i);
                    cur.time = m.group(1);
                    String prefix = m.group(2);
                    Matcher p = PID.matcher(prefix);
                    if (p.find()) cur.pid = p.group(1);
                    Matcher u = USER_AT_DB.matcher(prefix);
                    if (u.find()) {
                        cur.user = u.group(1);
                        cur.db = u.group(2);
                    } else {
                        Matcher ue = USER_EQ.matcher(prefix), de = DB_EQ.matcher(prefix);
                        if (ue.find()) cur.user = ue.group(1);
                        if (de.find()) cur.db = de.group(1);
                    }
                    cur.severity = m.group(3);
                    cur.message = new StringBuilder(m.group(4));
                    cur.key.append(line);
                    raws.add(cur);
                } else if (cur != null && (line.startsWith("\t") || line.startsWith(" ")) && !line.isBlank()) {
                    // PostgreSQL indents the later lines of a multi-line statement with a tab
                    cur.message.append('\n').append(line.startsWith("\t") ? line.substring(1) : line);
                    cur.key.append('\n').append(line);
                } else if (!line.isBlank()) {
                    dropped++;                                  // a line we can't place
                }
            }
        }

        List<ServerLogs.Entry> out = new ArrayList<>();
        ServerLogs.Entry lastError = null;
        String lastErrorPid = null;
        java.util.Map<String, ServerLogs.Entry> connected = new java.util.HashMap<>();   // pid -> its db_connect
        for (Raw x : raws) {
            String sev = x.severity == null ? "" : x.severity.toUpperCase(Locale.ROOT);
            if (sev.equals("STATEMENT")) {
                // The statement an ERROR line was about: the same process, right after it.
                if (lastError != null && !lastError.mapped().has("sql_template") && x.pid != null && x.pid.equals(lastErrorPid)) {
                    lastError.mapped().put("sql_template", ServerLogs.statement(x.message.toString()));
                    String op = ServerLogs.operation(ServerLogs.statement(x.message.toString()));
                    if (lastError.mapped().path("operation").asText().equals("OTHER")) lastError.mapped().put("operation", op);
                } else {
                    dropped++;
                }
                continue;
            }
            if (FOLLOWERS.contains(sev)) {
                dropped++;
                continue;
            }
            lastError = null;
            Instant at = ServerLogs.time(x.time, zone);
            if (at == null) {
                rejected.add(new IngestService.Reject(x.index, "can't read the time '" + cut(x.time) + "' (set log_timezone = 'UTC')"));
                continue;
            }
            String user = ServerLogs.known(x.user), db = ServerLogs.known(x.db);
            String msg = x.message.toString();
            ObjectNode o;
            String source = SOURCE;
            if (PgAudit.isAudit(msg)) {
                try {
                    o = PgAudit.read(msg, user, db);
                    source = AUDIT_SOURCE;
                } catch (PgAudit.NotAudit e) {
                    rejected.add(new IngestService.Reject(x.index, e.getMessage()));
                    continue;
                }
            } else if (ERRORS.contains(sev)) {
                String stmt = x.statement == null ? null : ServerLogs.statement(x.statement);
                String op = CONNECT_FAILED.matcher(msg).find() ? "CONNECT" : stmt != null ? ServerLogs.operation(stmt) : "OTHER";
                o = ServerLogs.dbLine("db_error", op, user, db, "postgres");
                o.put("level", "ERROR");
                o.put("status", "error");
                if (x.state != null && x.state.length() == 5) o.put("sql_state", x.state);
                else if (op.equals("CONNECT")) o.put("sql_state", "28000");
                o.put("message", SupabaseLogs.withoutValues(ServerLogs.firstLine(msg)));
                if (stmt != null && !stmt.isEmpty()) o.put("sql_template", stmt);
            } else {
                Matcher slow = SupabaseLogs.SLOW.matcher(msg);
                Matcher logged = LOGGED_STATEMENT.matcher(msg);
                Matcher conn = SupabaseLogs.CONNECTED.matcher(msg);
                if (slow.find()) {
                    o = ServerLogs.query(slow.group(2), user, db, "postgres");
                    if (o != null) {
                        o.put("duration_ms", Math.round(Double.parseDouble(slow.group(1))));
                        o.put("slow", true);
                    }
                } else if (logged.find()) {
                    o = ServerLogs.query(logged.group(1), user, db, "postgres");
                } else if (conn.find()) {
                    String who = conn.group(1);
                    o = SupabaseLogs.INTERNAL_ROLES.contains(who) ? null : ServerLogs.dbLine("db_connect", "CONNECT", who, conn.group(2) != null ? conn.group(2) : db, "postgres");
                    if (o != null) o.put("message", "connection by " + who + (o.get("service").asText().equals("postgres") ? "" : " to " + o.get("service").asText()));
                } else {
                    o = null;                                   // checkpoints, autovacuum, disconnections…
                }
                if (o == null) {
                    dropped++;
                    continue;
                }
            }
            o.put("logged_at", at.toString());
            o.put("source_file", x.json ? "postgres_jsonlog" : SOURCE);
            ServerLogs.Entry e = new ServerLogs.Entry(o, source, x.index, x.key.toString());
            // PostgreSQL can log "connection authorized" and then refuse the login (role missing): one failed login.
            if (o.path("operation").asText().equals("CONNECT") && o.path("event").asText().equals("db_error") && x.pid != null) {
                ServerLogs.Entry ok = connected.remove(x.pid);
                if (ok != null && out.remove(ok)) dropped++;
            }
            if (o.path("event").asText().equals("db_connect") && x.pid != null) connected.put(x.pid, e);
            out.add(e);
            if (ERRORS.contains(sev)) {
                lastError = e;
                lastErrorPid = x.pid;
            }
        }
        return new ServerLogs.Result(out, rejected, dropped);
    }

    private static String text(JsonNode j, String f) {
        JsonNode v = j.get(f);
        return v == null || v.isNull() ? null : v.asText();
    }

    private static String cut(String s) {
        return s == null ? "" : s.length() > 40 ? s.substring(0, 40) : s;
    }

    private PostgresLog() {}
}
