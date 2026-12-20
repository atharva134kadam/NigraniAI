package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.math.BigDecimal;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeParseException;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Turns one log line in a client's own shape into the NigraniAI Log Format, using that client's
 * log-mapping.json (Shared contract C5):
 * <pre>
 * { "config_version": 1,
 *   "fields":    { "their.field": "our_field", ... },   dotted names: a literal key first, then a nested path
 *   "defaults":  { "service": "clinic-api" },           used when the line has no value
 *   "level_map": { "warning": "WARN" },                  case-insensitive
 *   "value_map": { "actor_type": { "patient": "customer" } },
 *   "timezone":  "Asia/Kolkata" }                        for timestamps written without a zone (default UTC)
 * </pre>
 * A field that is neither mapped nor already one of ours goes into details, so nothing the client sent is lost.
 */
public final class LogMapper {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    private final Map<String, String> fields;
    private final Map<String, JsonNode> defaults;
    private final Map<String, String> levelMap;
    private final Map<String, Map<String, String>> valueMap;
    private final ZoneId zone;

    private LogMapper(Map<String, String> fields, Map<String, JsonNode> defaults, Map<String, String> levelMap,
                      Map<String, Map<String, String>> valueMap, ZoneId zone) {
        this.fields = fields;
        this.defaults = defaults;
        this.levelMap = levelMap;
        this.valueMap = valueMap;
        this.zone = zone;
    }

    /** A mapping that changes nothing: for clients that already send the NigraniAI Log Format. */
    public static LogMapper identity() {
        return new LogMapper(Map.of(), Map.of(), Map.of(), Map.of(), ZoneId.of("UTC"));
    }

    public static LogMapper load(Path file) throws IOException {
        return of(Json.MAPPER.readTree(Files.readString(file)), file.toString());
    }

    public static LogMapper of(JsonNode cfg, String source) {
        if (!cfg.isObject()) throw new IllegalArgumentException(source + ": must be a JSON object");
        int version = cfg.path("config_version").asInt(0);
        if (version != 1) throw new IllegalArgumentException(source + ": config_version must be 1 (found " + cfg.path("config_version") + ")");
        Map<String, String> fields = new LinkedHashMap<>();
        cfg.path("fields").fields().forEachRemaining(e -> {
            String ours = e.getValue().asText();
            if (!DbLogFormat.ALL_FIELDS.contains(ours)) throw new IllegalArgumentException(source + ": fields." + e.getKey() + " maps to unknown field '" + ours + "'");
            fields.put(e.getKey(), ours);
        });
        Map<String, JsonNode> defaults = new LinkedHashMap<>();
        cfg.path("defaults").fields().forEachRemaining(e -> {
            if (!DbLogFormat.ALL_FIELDS.contains(e.getKey())) throw new IllegalArgumentException(source + ": defaults." + e.getKey() + " is not a NigraniAI field");
            defaults.put(e.getKey(), e.getValue());
        });
        Map<String, String> levels = new LinkedHashMap<>();
        cfg.path("level_map").fields().forEachRemaining(e -> levels.put(e.getKey().toLowerCase(Locale.ROOT), e.getValue().asText().toUpperCase(Locale.ROOT)));
        Map<String, Map<String, String>> values = new LinkedHashMap<>();
        cfg.path("value_map").fields().forEachRemaining(e -> {
            Map<String, String> m = new LinkedHashMap<>();
            e.getValue().fields().forEachRemaining(v -> m.put(v.getKey().toLowerCase(Locale.ROOT), v.getValue().asText()));
            values.put(e.getKey(), m);
        });
        ZoneId zone;
        try {
            zone = ZoneId.of(cfg.path("timezone").asText("UTC"));
        } catch (RuntimeException ex) {
            throw new IllegalArgumentException(source + ": unknown timezone " + cfg.path("timezone"));
        }
        return new LogMapper(fields, defaults, levels, values, zone);
    }

    /** Thrown when a line cannot be mapped (the reason is sent back to the client). */
    public static final class MappingException extends Exception {
        public MappingException(String reason) { super(reason); }
    }

    public ObjectNode map(JsonNode in) throws MappingException {
        if (in == null || !in.isObject()) throw new MappingException("not a JSON object");
        ObjectNode rest = in.deepCopy();
        ObjectNode out = F.objectNode();
        ObjectNode details = F.objectNode();

        for (Map.Entry<String, String> e : fields.entrySet()) {
            JsonNode v = take(rest, e.getKey());
            if (v == null || v.isNull()) continue;
            if (e.getValue().equals("details")) {
                if (v.isObject()) details.setAll((ObjectNode) v);
                else details.set(e.getKey(), v);
            } else {
                out.set(e.getValue(), v);
            }
        }
        // Leftovers: our own field names pass through, anything else is kept in details.
        Iterator<Map.Entry<String, JsonNode>> it = rest.fields();
        while (it.hasNext()) {
            Map.Entry<String, JsonNode> e = it.next();
            String k = e.getKey();
            JsonNode v = e.getValue();
            if (v.isNull()) continue;
            if (k.equals("details") && v.isObject()) {
                details.setAll((ObjectNode) v);
            } else if (k.equals("id")) {
                details.set("client_log_id", v);
            } else if (k.equals("source")) {
                details.set("client_source", v);              // the service sets source from how the line arrived
            } else if (DbLogFormat.ALL_FIELDS.contains(k) && !LogFormat.SERVER_OWNED.contains(k)) {
                if (!out.has(k)) out.set(k, v);
            } else if (!LogFormat.SERVER_OWNED.contains(k)) {
                details.set(k, v);
            }
        }
        defaults.forEach((k, v) -> { if (!out.hasNonNull(k)) out.set(k, v.deepCopy()); });

        for (Map.Entry<String, Map<String, String>> vm : valueMap.entrySet()) {
            JsonNode v = out.get(vm.getKey());
            if (v != null && v.isValueNode()) {
                String to = vm.getValue().get(v.asText().toLowerCase(Locale.ROOT));
                if (to != null) out.put(vm.getKey(), to);
            }
        }
        if (out.hasNonNull("level")) out.put("level", level(out.get("level").asText()));
        if (out.hasNonNull("kind")) out.put("kind", out.get("kind").asText().trim().toLowerCase(Locale.ROOT));
        if (out.hasNonNull("logged_at")) out.put("logged_at", time(out.get("logged_at")).toString());
        for (String k : java.util.List.of("http_status", "duration_ms", "line_no", "row_count")) {
            if (out.hasNonNull(k)) out.set(k, integer(k, out.get(k)));
        }
        if (out.has("message") && !out.get("message").isTextual()) {
            out.put("message", out.get("message").isNull() ? "" : out.get("message").toString());
        }
        if (!details.isEmpty()) out.set("details", details);
        return out;
    }

    /** Remove and return the value at `path`: a literal key first, then a dotted nested path. */
    private static JsonNode take(ObjectNode node, String path) {
        if (node.has(path)) return node.remove(path);
        if (!path.contains(".")) return null;
        String[] parts = path.split("\\.");
        ObjectNode cur = node;
        for (int i = 0; i < parts.length - 1; i++) {
            JsonNode next = cur.get(parts[i]);
            if (next == null || !next.isObject()) return null;
            cur = (ObjectNode) next;
        }
        JsonNode v = cur.remove(parts[parts.length - 1]);
        if (v != null) prune(node, parts, 0);
        return v;
    }

    /** Drop objects left empty after a nested value was taken out. */
    private static boolean prune(ObjectNode node, String[] parts, int i) {
        if (i >= parts.length - 1) return node.isEmpty();
        JsonNode child = node.get(parts[i]);
        if (child instanceof ObjectNode c && prune(c, parts, i + 1)) node.remove(parts[i]);
        return node.isEmpty();
    }

    private String level(String raw) {
        String s = raw.trim();
        String mapped = levelMap.get(s.toLowerCase(Locale.ROOT));
        if (mapped != null) return mapped;
        return switch (s.toUpperCase(Locale.ROOT)) {
            case "WARNING", "WARN" -> "WARN";
            case "ERR", "ERROR", "FATAL", "SEVERE", "CRITICAL", "CRIT", "ALERT", "EMERGENCY", "PANIC" -> "ERROR";
            case "INFO", "INFORMATION", "NOTICE", "DEBUG", "TRACE", "FINE", "FINER", "FINEST", "VERBOSE" -> "INFO";
            default -> s.toUpperCase(Locale.ROOT);   // the validator rejects anything else, with the value in the reason
        };
    }

    /** ISO-8601 (with or without a zone), "yyyy-MM-dd HH:mm:ss[.SSS|,SSS]", epoch seconds or epoch milliseconds. */
    Instant time(JsonNode v) throws MappingException {
        if (v.isNumber()) return epoch(v.decimalValue());
        String s = v.asText().trim();
        if (s.matches("\\d{9,16}(\\.\\d+)?")) return epoch(new BigDecimal(s));
        String iso = s.replace(',', '.');
        if (iso.length() > 10 && iso.charAt(10) == ' ') iso = iso.substring(0, 10) + 'T' + iso.substring(11);
        iso = iso.replaceFirst(" ?(UTC|GMT)$", "Z").replaceFirst("([+-]\\d{2})(\\d{2})$", "$1:$2");
        try {
            return OffsetDateTime.parse(iso).toInstant();
        } catch (DateTimeParseException ignored) {
            // no zone: fall through
        }
        try {
            return LocalDateTime.parse(iso).atZone(zone).toInstant();
        } catch (DateTimeParseException ex) {
            throw new MappingException("logged_at: unrecognised time '" + s + "'");
        }
    }

    private static Instant epoch(BigDecimal n) {
        // 1e11 seconds is the year 5138, so anything larger is milliseconds
        if (n.compareTo(BigDecimal.valueOf(100_000_000_000L)) > 0) return Instant.ofEpochMilli(n.longValue());
        long secs = n.longValue();
        long nanos = n.subtract(BigDecimal.valueOf(secs)).movePointRight(9).longValue();
        return Instant.ofEpochSecond(secs, nanos);
    }

    private static JsonNode integer(String field, JsonNode v) throws MappingException {
        if (v.isIntegralNumber()) return v;
        if (v.isNumber()) return F.numberNode(Math.round(v.doubleValue()));
        String s = v.asText().trim();
        try {
            return F.numberNode(Math.round(Double.parseDouble(s)));
        } catch (NumberFormatException ex) {
            throw new MappingException(field + ": not a number ('" + (s.length() > 40 ? s.substring(0, 40) + "…" : s) + "')");
        }
    }
}
