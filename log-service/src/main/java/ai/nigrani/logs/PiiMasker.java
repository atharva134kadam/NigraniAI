package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.fasterxml.jackson.databind.node.TextNode;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Finds personal data in free text and replaces it with a token such as [EMAIL]. A Java port of
 * scan_text() in dashboard/consent_service/pii_engine.py, so the log service and the dashboard agree:
 * every match is validated (Luhn, Verhoeff, GSTIN check character, IP ranges) and checked against its
 * context, so timestamps, ids, hashes and versions are left alone.
 */
public final class PiiMasker {

    private record Kind(String name, String token, Pattern rx) {}

    private static final List<Kind> PATTERNS = List.of(
            new Kind("email", "[EMAIL]", Pattern.compile("(?<![\\w.%+-])[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\\.[A-Za-z0-9-]+)*\\.[A-Za-z]{2,24}(?![\\w-])")),
            new Kind("phone", "[PHONE]", Pattern.compile("(?<![\\w+])(?:\\+91[\\s-]?|0)?[6-9]\\d{4}[\\s-]?\\d{5}(?!\\d)")),
            new Kind("card", "[CARD]", Pattern.compile("(?<!\\d)(?:\\d[ -]?){12,18}\\d(?!\\d)")),
            new Kind("aadhaar", "[AADHAAR]", Pattern.compile("(?<!\\d)[2-9]\\d{3}[ -]?\\d{4}[ -]?\\d{4}(?!\\d)")),
            new Kind("pan", "[PAN]", Pattern.compile("(?<![A-Z0-9])[A-Z]{3}[ABCFGHLJPTK][A-Z]\\d{4}[A-Z](?![A-Z0-9])")),
            new Kind("gstin", "[GSTIN]", Pattern.compile("(?<![A-Z0-9])\\d{2}[A-Z]{5}\\d{4}[A-Z][1-9A-Z]Z[0-9A-Z](?![A-Z0-9])")),
            new Kind("ifsc", "[IFSC]", Pattern.compile("(?<![A-Z0-9])[A-Z]{4}0[A-Z0-9]{6}(?![A-Z0-9])")),
            new Kind("upi", "[UPI]", Pattern.compile("(?<![\\w.-])[A-Za-z0-9._-]{2,64}@(?:ok)?(?:upi|ybl|paytm|okaxis|okhdfcbank|okicici|oksbi|ibl|axl|apl|fbl|icici|sbi|hdfcbank|axisbank|kotak|yesbank|idfcbank|pnb|boi|barodampay|unionbank)(?![\\w.-])", Pattern.CASE_INSENSITIVE)),
            new Kind("jwt", "[JWT]", Pattern.compile("eyJ[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}")),
            new Kind("ip", "[IP]", Pattern.compile("(?<![\\d.])(?:\\d{1,3}\\.){3}\\d{1,3}(?![\\d.])")));

    /**
     * A label that says the number right after it is not personal ("timestamp=1732…", "took 9876543210",
     * "orderId: 9822…"). It must sit immediately before the number: in "durationMs=265 callback 9822012345"
     * the phone number is still masked. (Stricter than pii_engine.py, which looks 24 characters back.)
     */
    private static final Pattern CONTEXT_FP = Pattern.compile("(?:time ?stamp|epoch|millis|nanos|duration|elapsed|took|latency|trace|span|request[_-]?id|order[_-]?id|uuid|version|port|pid|thread|offset|count|size|bytes)(?:[_ -]?(?:ms|id|no|num|nr))?[\\s:=\"'#]{0,3}$", Pattern.CASE_INSENSITIVE);
    private static final Pattern NONPII_KEY = Pattern.compile("(sha|hash|digest|checksum|uuid|guid|(^|_|[a-z])(id|ids)$|Id$|trace|span|time|stamp|ts$|_at$|At$|nanos|millis|micros|duration|elapsed|latency|count|size|bytes|length|version|port|pid|seq|offset|index|line|code|status|amount|price|total|quantity|qty)", Pattern.CASE_INSENSITIVE);
    private static final Pattern KEY_BEFORE = Pattern.compile("\"([A-Za-z_]\\w*)\"\\s*:\\s*\"?[^\",{}]{0,6}$");
    private static final Pattern UUID_RE = Pattern.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", Pattern.CASE_INSENSITIVE);
    private static final Pattern LONG_HEX = Pattern.compile("[0-9a-f]{16,}", Pattern.CASE_INSENSITIVE);
    private static final Pattern EMAIL_FULL = Pattern.compile("[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)*\\.[A-Za-z]{2,24}");
    private static final Pattern UPI_FULL = Pattern.compile("[A-Za-z0-9._-]{2,256}@[A-Za-z]{2,64}");
    private static final Pattern TEST_DOMAIN = Pattern.compile("@(example|test|localhost|domain)\\.", Pattern.CASE_INSENSITIVE);
    private static final Pattern HAS_LETTER = Pattern.compile("[A-Za-z]");
    private static final Set<String> CONTEXT_CHECKED = Set.of("card", "aadhaar", "phone", "ip", "pan", "ifsc", "gstin");

    /** Text with personal data replaced, and the kinds that were found. */
    public record Result(String text, Set<String> kinds) {}

    private record Hit(Kind kind, int start, int end) {}

    public static Result mask(String text) {
        if (text == null || text.isEmpty()) return new Result(text, Set.of());
        List<Hit> hits = new ArrayList<>();
        for (Kind k : PATTERNS) {
            Matcher m = k.rx.matcher(text);
            while (m.find()) {
                int a = m.start(), b = m.end();
                if (overlaps(hits, a, b)) continue;
                if (valid(k.name, text, a, b, m.group())) hits.add(new Hit(k, a, b));
            }
        }
        if (hits.isEmpty()) return new Result(text, Set.of());
        hits.sort(Comparator.comparingInt(Hit::start));
        StringBuilder sb = new StringBuilder(text.length());
        Set<String> kinds = new TreeSet<>();
        int pos = 0;
        for (Hit h : hits) {
            sb.append(text, pos, h.start).append(h.kind.token);
            kinds.add(h.kind.name);
            pos = h.end;
        }
        sb.append(text, pos, text.length());
        return new Result(sb.toString(), kinds);
    }

    /** Mask every string inside a JSON value (objects and arrays, any depth). Returns the kinds found. */
    public static Set<String> maskTree(JsonNode node) {
        Set<String> kinds = new TreeSet<>();
        if (node instanceof ObjectNode obj) {
            Iterator<Map.Entry<String, JsonNode>> it = obj.fields();
            List<Map.Entry<String, JsonNode>> entries = new ArrayList<>();
            it.forEachRemaining(entries::add);
            for (Map.Entry<String, JsonNode> e : entries) {
                JsonNode v = e.getValue();
                if (v.isTextual()) {
                    Result r = mask(v.asText());
                    if (!r.kinds.isEmpty()) {
                        obj.set(e.getKey(), TextNode.valueOf(r.text));
                        kinds.addAll(r.kinds);
                    }
                } else if (v.isContainerNode()) {
                    kinds.addAll(maskTree(v));
                }
            }
        } else if (node instanceof ArrayNode arr) {
            for (int i = 0; i < arr.size(); i++) {
                JsonNode v = arr.get(i);
                if (v.isTextual()) {
                    Result r = mask(v.asText());
                    if (!r.kinds.isEmpty()) {
                        arr.set(i, TextNode.valueOf(r.text));
                        kinds.addAll(r.kinds);
                    }
                } else if (v.isContainerNode()) {
                    kinds.addAll(maskTree(v));
                }
            }
        }
        return kinds;
    }

    private static boolean overlaps(List<Hit> hits, int a, int b) {
        for (Hit h : hits) if (!(b <= h.start || a >= h.end)) return true;
        return false;
    }

    private static boolean valid(String kind, String text, int a, int b, String s) {
        String before = text.substring(Math.max(0, a - 24), a);
        if (CONTEXT_CHECKED.contains(kind) && embedded(text, a, b, kind)) return false;
        switch (kind) {
            case "email":
                if (UPI_FULL.matcher(s).matches() && !EMAIL_FULL.matcher(s).matches()) return false;
                return !TEST_DOMAIN.matcher(s).find();
            case "phone": {
                String d = s.replaceAll("[\\s\\-().]", "");
                d = d.substring(Math.max(0, d.length() - 10));
                return !CONTEXT_FP.matcher(before).find() && distinct(d) > 2;
            }
            case "card": {
                String raw = s.replaceAll("[ -]", "");
                return raw.length() >= 13 && raw.length() <= 19 && luhnOk(raw) && "23456".indexOf(raw.charAt(0)) >= 0
                        && !isEpochMs(raw) && !CONTEXT_FP.matcher(before).find() && distinct(raw) > 1;
            }
            case "aadhaar": {
                String raw = s.replaceAll("[ -]", "");
                return verhoeffOk(raw) && !CONTEXT_FP.matcher(before).find() && !isEpochMs(raw);
            }
            case "gstin":
                return gstinOk(s);
            case "ip":
                return publicIp(s) && !CONTEXT_FP.matcher(before).find();
            default:
                return true;   // pan, ifsc, upi, jwt: the pattern itself is specific enough
        }
    }

    /** The match is part of a larger token (an id, a hash, a code) or the value of a non-personal JSON key. */
    private static boolean embedded(String text, int a, int b, String kind) {
        int i = a, j = b;
        while (i > 0 && (Character.isLetterOrDigit(text.charAt(i - 1)) || "-_.".indexOf(text.charAt(i - 1)) >= 0)) i--;
        while (j < text.length() && (Character.isLetterOrDigit(text.charAt(j)) || "-_.".indexOf(text.charAt(j)) >= 0)) j++;
        String tok = strip(text.substring(i, j), "-_.");
        if (UUID_RE.matcher(tok).matches() || LONG_HEX.matcher(tok).matches()) return true;
        if (Set.of("card", "aadhaar", "phone").contains(kind) && !tok.isEmpty() && HAS_LETTER.matcher(tok.replace("+91", "")).find()) return true;
        Matcher m = KEY_BEFORE.matcher(text.substring(Math.max(0, a - 48), a));
        return m.find() && NONPII_KEY.matcher(m.group(1)).find() && Set.of("card", "aadhaar", "phone", "ip").contains(kind);
    }

    private static String strip(String s, String chars) {
        int i = 0, j = s.length();
        while (i < j && chars.indexOf(s.charAt(i)) >= 0) i++;
        while (j > i && chars.indexOf(s.charAt(j - 1)) >= 0) j--;
        return s.substring(i, j);
    }

    private static long distinct(String s) {
        return s.chars().distinct().count();
    }

    static boolean isEpochMs(String d) {
        if (d.length() != 13 || !d.chars().allMatch(Character::isDigit)) return false;
        long v = Long.parseLong(d);
        return v >= 978_307_200_000L && v <= 2_208_988_800_000L;
    }

    static boolean luhnOk(String digits) {
        int total = 0;
        boolean alt = false;
        for (int i = digits.length() - 1; i >= 0; i--) {
            int d = digits.charAt(i) - '0';
            if (alt) {
                d *= 2;
                if (d > 9) d -= 9;
            }
            total += d;
            alt = !alt;
        }
        return total % 10 == 0;
    }

    private static final int[][] VD = {
            {0, 1, 2, 3, 4, 5, 6, 7, 8, 9}, {1, 2, 3, 4, 0, 6, 7, 8, 9, 5}, {2, 3, 4, 0, 1, 7, 8, 9, 5, 6}, {3, 4, 0, 1, 2, 8, 9, 5, 6, 7},
            {4, 0, 1, 2, 3, 9, 5, 6, 7, 8}, {5, 9, 8, 7, 6, 0, 4, 3, 2, 1}, {6, 5, 9, 8, 7, 1, 0, 4, 3, 2}, {7, 6, 5, 9, 8, 2, 1, 0, 4, 3},
            {8, 7, 6, 5, 9, 3, 2, 1, 0, 4}, {9, 8, 7, 6, 5, 4, 3, 2, 1, 0}};
    private static final int[][] VP = {
            {0, 1, 2, 3, 4, 5, 6, 7, 8, 9}, {1, 5, 7, 6, 2, 8, 3, 0, 9, 4}, {5, 8, 0, 3, 7, 9, 6, 1, 4, 2}, {8, 9, 1, 6, 0, 4, 3, 5, 2, 7},
            {9, 4, 5, 3, 1, 2, 6, 8, 7, 0}, {4, 2, 8, 6, 5, 7, 3, 9, 0, 1}, {2, 7, 9, 3, 8, 0, 6, 4, 1, 5}, {7, 0, 4, 6, 9, 1, 3, 2, 5, 8}};

    static boolean verhoeffOk(String digits) {
        int c = 0;
        for (int i = 0; i < digits.length(); i++) {
            int d = digits.charAt(digits.length() - 1 - i) - '0';
            c = VD[c][VP[i % 8][d]];
        }
        return c == 0;
    }

    private static final String B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";

    static boolean gstinOk(String g) {
        if (!g.matches("\\d{2}[A-Z]{5}\\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")) return false;
        int state = Integer.parseInt(g.substring(0, 2));
        if (!((state >= 1 && state <= 38) || state == 97 || state == 99)) return false;
        int total = 0;
        for (int i = 0; i < 14; i++) {
            int v = B36.indexOf(g.charAt(i)) * (i % 2 == 1 ? 2 : 1);
            total += v / 36 + v % 36;
        }
        return B36.charAt((36 - total % 36) % 36) == g.charAt(14);
    }

    /** A routable public IPv4 address (private, loopback, link-local, shared, multicast and reserved ranges are not personal). */
    static boolean publicIp(String s) {
        String[] p = s.split("\\.");
        if (p.length != 4) return false;
        int[] o = new int[4];
        for (int i = 0; i < 4; i++) {
            if (p[i].length() > 1 && p[i].startsWith("0")) return false;   // leading zeros: not a normal address
            o[i] = Integer.parseInt(p[i]);
            if (o[i] > 255) return false;
        }
        if (o[0] == 0 || o[0] == 10 || o[0] == 127 || o[0] >= 224) return false;
        if (o[0] == 169 && o[1] == 254) return false;
        if (o[0] == 172 && o[1] >= 16 && o[1] <= 31) return false;
        if (o[0] == 192 && o[1] == 168) return false;
        if (o[0] == 100 && o[1] >= 64 && o[1] <= 127) return false;
        if (o[0] == 192 && o[1] == 0 && (o[2] == 0 || o[2] == 2)) return false;
        if (o[0] == 198 && (o[1] == 18 || o[1] == 19)) return false;
        if (o[0] == 198 && o[1] == 51 && o[2] == 100) return false;
        if (o[0] == 203 && o[1] == 0 && o[2] == 113) return false;
        return true;
    }

    private PiiMasker() {}
}
