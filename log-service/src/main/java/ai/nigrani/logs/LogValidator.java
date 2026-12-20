package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Duration;
import java.time.Instant;
import java.util.Set;

/**
 * Checks one mapped line against the NigraniAI Log Format, masks personal data, fills the columns the
 * service owns, and returns the final row in table column order. Bad lines are rejected one by one with a
 * reason; the rest of the batch is still accepted.
 */
public final class LogValidator {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    /** Thrown for a line that cannot be stored; the message goes back to the client. */
    public static final class Rejected extends Exception {
        public Rejected(String reason) { super(reason); }
    }

    /** Validate, mask and complete `in` (already mapped), from an app (source "app"). `now` is the ingest time. */
    public static ObjectNode finish(ObjectNode in, Instant now) throws Rejected {
        return finish(in, now, LogFormat.DEFAULT_SOURCE);
    }

    /** As above, for a line that arrived from `source` (contract C9, section 2). */
    public static ObjectNode finish(ObjectNode in, Instant now, String source) throws Rejected {
        for (String f : LogFormat.REQUIRED) {
            if (!in.hasNonNull(f)) throw new Rejected("missing required field '" + f + "'");
        }
        String level = in.get("level").asText();
        if (!LogFormat.LEVELS.contains(level)) throw new Rejected("level must be INFO, WARN or ERROR (got '" + cut(level) + "')");
        String kind = in.get("kind").asText();
        if (!LogFormat.KINDS.contains(kind)) throw new Rejected("kind must be one of " + LogFormat.KINDS + " (got '" + cut(kind) + "')");
        String service = in.get("service").asText().trim();
        if (service.isEmpty() || service.length() > 100) throw new Rejected("service must be 1-100 characters");
        Instant at;
        try {
            at = Instant.parse(in.get("logged_at").asText());
        } catch (java.time.format.DateTimeParseException ex) {
            throw new Rejected("logged_at is not a valid time");
        }
        if (at.isAfter(now.plus(Duration.ofDays(1)))) throw new Rejected("logged_at is more than a day in the future");

        if (in.hasNonNull("actor_type") && !LogFormat.ACTOR_TYPES.contains(in.get("actor_type").asText())) {
            throw new Rejected("actor_type must be one of " + LogFormat.ACTOR_TYPES + " (got '" + cut(in.get("actor_type").asText()) + "'); map it with value_map");
        }
        if (in.hasNonNull("http_status")) {
            int s = in.get("http_status").asInt();
            if (s < 100 || s > 599) throw new Rejected("http_status must be 100-599");
        }
        if (in.hasNonNull("duration_ms") && in.get("duration_ms").asLong() < 0) throw new Rejected("duration_ms cannot be negative");
        if (in.hasNonNull("line_no") && in.get("line_no").asLong() < 0) throw new Rejected("line_no cannot be negative");
        if (in.hasNonNull("severity") && !LogFormat.SEVERITIES.contains(in.get("severity").asText())) {
            throw new Rejected("severity must be one of " + LogFormat.SEVERITIES);
        }
        if (in.hasNonNull("is_demo") && !in.get("is_demo").isBoolean()) throw new Rejected("is_demo must be true or false");
        if (in.hasNonNull("details") && !in.get("details").isObject()) throw new Rejected("details must be a JSON object");
        JsonNode risks = in.get("risk_indicators");
        if (risks != null && !risks.isNull()) {
            if (!risks.isArray()) throw new Rejected("risk_indicators must be a list of strings");
            for (JsonNode r : risks) if (!r.isTextual()) throw new Rejected("risk_indicators must be a list of strings");
        }

        ObjectNode details = in.hasNonNull("details") ? (ObjectNode) in.get("details") : F.objectNode();
        String message = in.get("message").asText();
        if (message.length() > LogFormat.MAX_MESSAGE_CHARS) {
            message = message.substring(0, LogFormat.MAX_MESSAGE_CHARS);
            details.put("message_truncated", true);
        }

        // Personal data never leaves this method unmasked.
        Set<String> found = new java.util.TreeSet<>();
        PiiMasker.Result m = PiiMasker.mask(message);
        message = m.text();
        found.addAll(m.kinds());
        for (String f : new String[]{"route", "actor_ref", "scenario"}) {
            if (in.hasNonNull(f)) {
                PiiMasker.Result r = PiiMasker.mask(in.get(f).asText());
                in.put(f, r.text());
                found.addAll(r.kinds());
            }
        }
        found.addAll(PiiMasker.maskTree(details));

        ArrayNode tags = risks == null || risks.isNull() ? F.arrayNode() : (ArrayNode) risks;
        tagMasked(tags, !found.isEmpty(), source);

        ObjectNode out = F.objectNode();
        for (String col : LogFormat.COLUMNS) {
            switch (col) {
                case "id" -> out.put("id", Ids.newLogId(now));
                case "ingested_at" -> out.put("ingested_at", now.toString());
                case "severity" -> out.put("severity", in.hasNonNull("severity") ? in.get("severity").asText() : severityFor(level));
                case "source" -> out.put("source", source);
                case "risk_indicators" -> out.set("risk_indicators", tags);
                case "is_demo" -> out.put("is_demo", in.path("is_demo").asBoolean(false));
                case "pii_masked" -> out.put("pii_masked", !found.isEmpty());
                case "masked_pii_types" -> {
                    ArrayNode a = out.putArray("masked_pii_types");
                    found.forEach(a::add);
                }
                case "message" -> out.put("message", message);
                case "details" -> out.set("details", details);
                case "source_file" -> out.put("source_file", in.hasNonNull("source_file") ? in.get("source_file").asText() : "log-service");
                case "line_no" -> out.put("line_no", in.path("line_no").asLong(0));
                case "processing_status" -> out.put("processing_status", "pending");
                case "service" -> out.put("service", service);
                default -> out.set(col, in.hasNonNull(col) ? in.get(col) : F.nullNode());
            }
        }
        return out;
    }

    /**
     * The pii_pattern_masked tag (contract C9, section 5): on when personal data was masked in the line, never on
     * the wizard's test lines, and never sent in by a client for a line that had nothing masked.
     */
    static void tagMasked(ArrayNode tags, boolean masked, String source) {
        for (int i = tags.size() - 1; i >= 0; i--) {
            if (LogFormat.PII_TAG.equals(tags.get(i).asText())) tags.remove(i);
        }
        if (masked && !"test".equals(source)) tags.add(LogFormat.PII_TAG);
    }

    static String severityFor(String level) {
        return switch (level) {
            case "WARN" -> "low";
            case "ERROR" -> "medium";
            default -> "info";
        };
    }

    private static String cut(String s) {
        return s.length() > 40 ? s.substring(0, 40) + "…" : s;
    }

    private LogValidator() {}
}
