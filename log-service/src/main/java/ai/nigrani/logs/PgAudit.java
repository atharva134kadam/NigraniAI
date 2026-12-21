package ai.nigrani.logs;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads one pgAudit record into a database-activity line (contract C9), ready for DbValidator:
 * <pre>
 *   AUDIT: SESSION,41,1,READ,SELECT,TABLE,public.guests,"SELECT * FROM public.guests WHERE id = 812",&lt;not logged&gt;
 *          type    stmt sub class command object  name   statement                                   parameter
 * </pre>
 * The statement goes to sql_template as it is; DbValidator replaces its values with ? before anything is
 * queued. The parameter field is never read.
 */
public final class PgAudit {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;
    private static final String MARK = "AUDIT: ";
    /** A table or column name, maybe schema-qualified: plain, "double-quoted" (PostgreSQL) or `backticked` (MySQL). */
    private static final String PART = "(?:\"(?:[^\"]|\"\")+\"|`(?:[^`]|``)+`|[\\w$]+)";
    private static final String NAME = PART + "(?:\\." + PART + ")*";
    private static final Pattern ADD = Pattern.compile("(?is)^\\s*ALTER\\s+TABLE\\s+(?:IF\\s+EXISTS\\s+)?(?:ONLY\\s+)?(" + NAME + ")\\s+ADD\\s+(?:COLUMN\\s+)?(?:IF\\s+NOT\\s+EXISTS\\s+)?(" + NAME + ")\\s+([\\w\" ]+?(?:\\([^)]*\\))?(?:\\[\\])?)\\s*(?:[,;]|$|\\s(?:NOT|NULL|DEFAULT|PRIMARY|UNIQUE|REFERENCES|CHECK|CONSTRAINT|COLLATE|GENERATED)\\b)");
    private static final Pattern DROP_COL = Pattern.compile("(?is)^\\s*ALTER\\s+TABLE\\s+(?:IF\\s+EXISTS\\s+)?(?:ONLY\\s+)?(" + NAME + ")\\s+DROP\\s+(?:COLUMN\\s+)?(?:IF\\s+EXISTS\\s+)?(?!CONSTRAINT\\b)(" + NAME + ")");
    private static final Pattern ALTER_COL = Pattern.compile("(?is)^\\s*ALTER\\s+TABLE\\s+(?:IF\\s+EXISTS\\s+)?(?:ONLY\\s+)?(" + NAME + ")\\s+ALTER\\s+(?:COLUMN\\s+)?(" + NAME + ")\\s+(?:SET\\s+DATA\\s+)?TYPE\\s+([\\w\" ]+?(?:\\([^)]*\\))?)\\s*(?:[,;]|$|\\s(?:USING|COLLATE)\\b)");
    /** MySQL: ALTER TABLE t MODIFY [COLUMN] c type. */
    private static final Pattern MODIFY_COL = Pattern.compile("(?is)^\\s*ALTER\\s+TABLE\\s+(" + NAME + ")\\s+MODIFY\\s+(?:COLUMN\\s+)?(" + NAME + ")\\s+([\\w ]+?(?:\\([^)]*\\))?)\\s*(?:[,;]|$|\\s(?:NOT|NULL|DEFAULT|UNSIGNED|COLLATE|CHARACTER|COMMENT|AFTER|FIRST)\\b)");
    private static final Pattern CREATE = Pattern.compile("(?is)^\\s*CREATE\\s+(?:(?:GLOBAL|LOCAL|TEMP|TEMPORARY|UNLOGGED)\\s+)*TABLE\\s+(?:IF\\s+NOT\\s+EXISTS\\s+)?(" + NAME + ")");
    private static final Pattern DROP = Pattern.compile("(?is)^\\s*DROP\\s+TABLE\\s+(?:IF\\s+EXISTS\\s+)?(" + NAME + ")");

    /** A line that isn't a pgAudit record, or can't be read. */
    public static final class NotAudit extends Exception {
        public NotAudit(String why) { super(why); }
    }

    /** True if this log message carries a pgAudit record. */
    public static boolean isAudit(String message) {
        return message != null && message.contains(MARK);
    }

    /**
     * The mapped line for the record inside {@code message}. {@code user} and {@code database} come from the
     * log line around it (log_line_prefix, jsonlog or Supabase's parsed fields); either may be null.
     */
    public static ObjectNode read(String message, String user, String database) throws NotAudit {
        int at = message == null ? -1 : message.indexOf(MARK);
        if (at < 0) throw new NotAudit("no AUDIT: record in the line");
        List<String> f = csv(message.substring(at + MARK.length()).strip());
        if (f.size() < 8) throw new NotAudit("an AUDIT: record has at least 8 fields, this one has " + f.size());
        String cls = f.get(3).trim().toUpperCase(Locale.ROOT);
        String command = f.get(4).trim().toUpperCase(Locale.ROOT).replaceAll("\\s+", " ");
        String object = f.get(6).trim();
        String statement = f.get(7);
        boolean logged = !statement.isBlank() && !statement.equals("<not logged>");

        String operation = switch (cls) {
            case "READ", "WRITE" -> {
                String first = command.split(" ")[0];
                yield DbLogFormat.OPERATIONS.contains(first) ? first : "OTHER";
            }
            case "DDL" -> "DDL";
            case "ROLE" -> "ROLE";
            default -> "OTHER";
        };

        ObjectNode out = F.objectNode();
        out.put("kind", DbLogFormat.KIND);
        out.put("level", "INFO");
        out.put("operation", operation);
        if (!object.isEmpty()) {
            out.put("db_table", object);
            out.put("tables", object);
        }
        if (user != null && !user.isBlank()) out.put("db_user", user);
        out.put("service", database != null && !database.isBlank() ? database : "postgres");
        if (logged) out.put("sql_template", ServerLogs.statement(statement));   // "…;" and "…" group together

        String event = cls.equals("DDL") && logged ? schemaChange(out, statement) : "db_query";
        out.put("event", event);

        StringBuilder msg = new StringBuilder(command.isEmpty() ? operation : command);
        if (out.hasNonNull("db_table")) msg.append(" on ").append(out.get("db_table").asText());
        if (out.hasNonNull("db_user")) msg.append(" by ").append(out.get("db_user").asText());
        if (out.hasNonNull("schema_change") && out.hasNonNull("schema_column")) {
            msg.append(": ").append(out.get("schema_change").asText().replace('_', ' ')).append(' ').append(out.get("schema_column").asText());
        }
        out.put("message", msg.toString());

        ObjectNode details = out.putObject("details");
        details.put("pgaudit_class", cls);
        try {
            details.put("statement_id", Long.parseLong(f.get(1).trim()));
        } catch (NumberFormatException ignored) {
            // not a number: left out
        }
        if (!f.get(0).trim().equalsIgnoreCase("SESSION")) details.put("pgaudit_type", f.get(0).trim().toUpperCase(Locale.ROOT));
        return out;
    }

    /**
     * For a DDL statement: fills schema_change, schema_column, column_type (and db_table / tables if the line has
     * none) and returns "db_schema_change"; returns "db_schema" for other DDL. Also used for MySQL statements.
     */
    static String schemaChange(ObjectNode out, String statement) {
        Matcher m;
        String change = null, column = null;
        if ((m = ADD.matcher(statement)).find()) {
            change = "add_column";
            column = m.group(2);
            out.put("column_type", m.group(3).trim());
        } else if ((m = DROP_COL.matcher(statement)).find()) {
            change = "drop_column";
            column = m.group(2);
        } else if ((m = ALTER_COL.matcher(statement)).find() || (m = MODIFY_COL.matcher(statement)).find()) {
            change = "alter_column";
            column = m.group(2);
            out.put("column_type", m.group(3).trim());
        } else if ((m = CREATE.matcher(statement)).find()) {
            change = "create_table";
        } else if ((m = DROP.matcher(statement)).find()) {
            change = "drop_table";
        }
        if (change == null) return "db_schema";
        if (!out.hasNonNull("db_table")) {
            String table = unquoteAll(m.group(1));
            out.put("db_table", table);
            out.put("tables", table);
        }
        out.put("schema_change", change);
        if (column != null) out.put("schema_column", unquote(column));
        return "db_schema_change";
    }

    /** pgAudit's CSV: fields split on commas, "quoted" fields may hold commas and "" for a quote. */
    static List<String> csv(String s) {
        List<String> out = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        boolean quoted = false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (quoted) {
                if (c == '"' && i + 1 < s.length() && s.charAt(i + 1) == '"') {
                    cur.append('"');
                    i++;
                } else if (c == '"') {
                    quoted = false;
                } else {
                    cur.append(c);
                }
            } else if (c == '"' && cur.isEmpty()) {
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

    private static String unquote(String name) {
        if (name.length() > 1 && name.startsWith("\"") && name.endsWith("\"")) return name.substring(1, name.length() - 1).replace("\"\"", "\"");
        if (name.length() > 1 && name.startsWith("`") && name.endsWith("`")) return name.substring(1, name.length() - 1).replace("``", "`");
        return name;
    }

    /** `shop`.`orders` becomes shop.orders; PostgreSQL names stay as written. */
    private static String unquoteAll(String name) {
        return name.indexOf('`') >= 0 ? name.replace("`", "") : name;
    }

    private PgAudit() {}
}
