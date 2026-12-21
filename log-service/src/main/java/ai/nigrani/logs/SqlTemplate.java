package ai.nigrani.logs;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Turns a SQL statement into a template with every value replaced by {@code ?} (contract C9, section 4), so a
 * statement like {@code WHERE phone = '9876543210'} is never stored with the number in it.
 * <ul>
 *   <li>Replaced: '…' strings (also E'…', N'…', X'…', B'…'), $tag$…$tag$ bodies, numbers standing on their own,
 *       0x… hex, and $1 / :name / @name parameters. MySQL: "…" strings too.</li>
 *   <li>Kept: names, including "quoted" (PostgreSQL) and `back-quoted` ones, keywords and operators.</li>
 *   <li>Removed: comments, which can hold anything. Runs of white space become one space.</li>
 *   <li>A list of values, {@code IN (?, ?, ?)}, becomes {@code IN (?)}, so the same statement groups together.</li>
 * </ul>
 * A statement that can't be read (an unclosed quote or comment) gives {@code null}: no SQL is kept at all.
 */
public final class SqlTemplate {

    public enum Dialect { POSTGRES, MYSQL }

    private static final Pattern LIST = Pattern.compile("\\(\\s*\\?(?:\\s*,\\s*\\?)+\\s*\\)");
    private static final Pattern ROWS = Pattern.compile("\\(\\?\\)(?:\\s*,\\s*\\(\\?\\))+");

    /** The template, or null if the statement can't be read. */
    public static String of(String sql, Dialect dialect) {
        if (sql == null) return null;
        StringBuilder out = new StringBuilder(Math.min(sql.length(), 8192));
        int n = sql.length();
        int i = 0;
        while (i < n) {
            char c = sql.charAt(i);
            char next = i + 1 < n ? sql.charAt(i + 1) : 0;
            if (c == '-' && next == '-' || c == '#' && dialect == Dialect.MYSQL) {        // line comment
                int e = sql.indexOf('\n', i);
                i = e < 0 ? n : e;
                space(out);
            } else if (c == '/' && next == '*') {                                        // block comment
                int e = sql.indexOf("*/", i + 2);
                if (e < 0) return null;
                i = e + 2;
                space(out);
            } else if (c == '\'' || c == '"' && dialect == Dialect.MYSQL) {              // string
                int e = endOfQuoted(sql, i, c, dialect == Dialect.MYSQL || escapePrefix(sql, i));
                if (e < 0) return null;
                dropPrefix(out);
                out.append('?');
                i = e;
            } else if (c == '"' || c == '`') {                                           // quoted name: kept
                int e = endOfQuoted(sql, i, c, false);
                if (e < 0) return null;
                out.append(sql, i, e);
                i = e;
            } else if (c == '$' && Character.isDigit(next)) {                            // $1 parameter
                int e = i + 1;
                while (e < n && Character.isDigit(sql.charAt(e))) e++;
                out.append('?');
                i = e;
            } else if (c == '$' && dialect == Dialect.POSTGRES && dollarTag(sql, i) != null) {   // $tag$ … $tag$
                String tag = dollarTag(sql, i);
                int e = sql.indexOf(tag, i + tag.length());
                if (e < 0) return null;
                out.append('?');
                i = e + tag.length();
            } else if ((c == ':' && next != ':' && prev(out) != ':' || c == '@' && dialect == Dialect.MYSQL && next != '@' && prev(out) != '@')
                    && i + 1 < n && Character.isLetter(next)) {                         // :name or @name parameter
                int e = i + 1;
                while (e < n && (Character.isLetterOrDigit(sql.charAt(e)) || sql.charAt(e) == '_')) e++;
                out.append('?');
                i = e;
            } else if (Character.isDigit(c) && !partOfName(out)) {                      // number
                int e = i;
                if (c == '0' && (next == 'x' || next == 'X')) {
                    e += 2;
                    while (e < n && Character.digit(sql.charAt(e), 16) >= 0) e++;
                } else {
                    while (e < n && (Character.isDigit(sql.charAt(e)) || sql.charAt(e) == '.')) e++;
                    if (e < n && (sql.charAt(e) == 'e' || sql.charAt(e) == 'E')) {
                        int f = e + 1;
                        if (f < n && (sql.charAt(f) == '+' || sql.charAt(f) == '-')) f++;
                        if (f < n && Character.isDigit(sql.charAt(f))) {
                            e = f;
                            while (e < n && Character.isDigit(sql.charAt(e))) e++;
                        }
                    }
                }
                if (e < n && (Character.isLetter(sql.charAt(e)) || sql.charAt(e) == '_')) { // 1st_col: a name
                    while (e < n && (Character.isLetterOrDigit(sql.charAt(e)) || sql.charAt(e) == '_')) e++;
                    out.append(sql, i, e);
                } else {
                    out.append('?');
                }
                i = e;
            } else if (Character.isWhitespace(c)) {
                space(out);
                i++;
            } else {
                out.append(c);
                i++;
            }
        }
        String t = out.toString().strip();
        t = LIST.matcher(t).replaceAll("(?)");
        t = ROWS.matcher(t).replaceAll("(?)");
        return t.isEmpty() ? null : t;
    }

    private static final String PART = "(?:\"(?:[^\"]|\"\")+\"|`(?:[^`]|``)+`|[A-Za-z_][\\w$]*)";
    private static final Pattern TABLE_REF = Pattern.compile("(?i)\\b(FROM|JOIN|INTO|UPDATE|TRUNCATE|COPY|TABLE)\\s+"
            + "(?:(?:ONLY|LOW_PRIORITY|IGNORE|TABLE|IF\\s+(?:NOT\\s+)?EXISTS)\\s+)*(" + PART + "(?:\\." + PART + ")?)");
    /** FROM inside EXTRACT(… FROM x), SUBSTRING(… FROM …) and the like is not a table. */
    private static final Pattern IN_FUNCTION = Pattern.compile("(?i)\\b(?:EXTRACT|SUBSTRING|TRIM|POSITION|OVERLAY)\\s*\\([^()]*$");
    private static final Set<String> NOT_TABLES = Set.of("SELECT", "SET", "VALUES", "LATERAL", "UNNEST", "DUAL", "ONLY", "WHERE", "ON");

    /**
     * The tables a statement (or its template) names after FROM, JOIN, INTO, UPDATE, TRUNCATE or COPY, in order,
     * without quotes: {@code public.guests}, {@code shop.orders}. Empty if none can be read.
     */
    public static List<String> tables(String sql) {
        Set<String> out = new LinkedHashSet<>();
        if (sql == null) return new ArrayList<>(out);
        Matcher m = TABLE_REF.matcher(sql);
        while (m.find()) {
            String word = m.group(1).toUpperCase(Locale.ROOT);
            String before = sql.substring(0, m.start()).stripTrailing().toUpperCase(Locale.ROOT);
            if (word.equals("FROM") && (before.endsWith("DISTINCT") || IN_FUNCTION.matcher(sql.substring(0, m.start())).find())) continue;
            if (word.equals("UPDATE") && (before.endsWith(" DO") || before.endsWith(" KEY") || before.endsWith(" FOR"))) continue;
            String name = m.group(2).replace("\"", "").replace("`", "");
            if (NOT_TABLES.contains(name.toUpperCase(Locale.ROOT))) continue;
            out.add(name);
        }
        return new ArrayList<>(out);
    }

    /** First 16 hex characters of the template's SHA-256. */
    public static String fingerprint(String template) {
        try {
            byte[] h = MessageDigest.getInstance("SHA-256").digest(template.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(h).substring(0, 16);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Index just past the closing quote, or -1. A doubled quote is an escaped quote; backslash escapes if asked. */
    private static int endOfQuoted(String s, int start, char q, boolean backslash) {
        int i = start + 1;
        while (i < s.length()) {
            char c = s.charAt(i);
            if (backslash && c == '\\') {
                i += 2;
            } else if (c == q) {
                if (i + 1 < s.length() && s.charAt(i + 1) == q) i += 2;
                else return i + 1;
            } else {
                i++;
            }
        }
        return -1;
    }

    /** E'…' (PostgreSQL) allows backslash escapes. */
    private static boolean escapePrefix(String s, int quote) {
        return quote > 0 && (s.charAt(quote - 1) == 'E' || s.charAt(quote - 1) == 'e')
                && (quote == 1 || !Character.isLetterOrDigit(s.charAt(quote - 2)) && s.charAt(quote - 2) != '_');
    }

    /** Drop a one-letter string prefix just written (E, N, X, B, U&), so E'x' becomes ? and not E?. */
    private static void dropPrefix(StringBuilder out) {
        int n = out.length();
        if (n >= 2 && out.charAt(n - 1) == '&' && (out.charAt(n - 2) == 'U' || out.charAt(n - 2) == 'u')
                && (n == 2 || !isNameChar(out.charAt(n - 3)))) {
            out.setLength(n - 2);
        } else if (n >= 1 && "EeNnXxBb".indexOf(out.charAt(n - 1)) >= 0 && (n == 1 || !isNameChar(out.charAt(n - 2)))) {
            out.setLength(n - 1);
        }
    }

    private static String dollarTag(String s, int i) {
        int e = i + 1;
        while (e < s.length() && (Character.isLetterOrDigit(s.charAt(e)) || s.charAt(e) == '_')) e++;
        if (e < s.length() && s.charAt(e) == '$' && (e == i + 1 || !Character.isDigit(s.charAt(i + 1)))) return s.substring(i, e + 1);
        return null;
    }

    private static boolean partOfName(StringBuilder out) {
        return out.length() > 0 && (isNameChar(out.charAt(out.length() - 1)) || out.charAt(out.length() - 1) == '$');
    }

    private static boolean isNameChar(char c) {
        return Character.isLetterOrDigit(c) || c == '_';
    }

    private static char prev(StringBuilder out) {
        return out.length() == 0 ? 0 : out.charAt(out.length() - 1);
    }

    private static void space(StringBuilder out) {
        if (out.length() > 0 && out.charAt(out.length() - 1) != ' ') out.append(' ');
    }

    private SqlTemplate() {}
}
