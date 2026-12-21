package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Duration;
import java.time.Instant;
import java.util.Locale;
import java.util.Set;
import java.util.TreeSet;

/**
 * The database-activity counterpart of LogValidator (contract C9): checks one mapped {@code kind: "db"} line,
 * turns any SQL into a template without values, masks personal data, fills the columns the service owns, and
 * returns the row in nigrani.database_logs column order.
 */
public final class DbValidator {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    /** Validate, strip values from SQL, mask and complete `in` (already mapped). */
    public static ObjectNode finish(ObjectNode in, Instant now, String source) throws LogValidator.Rejected {
        return finish(in, now, source, SqlTemplate.Dialect.POSTGRES);
    }

    public static ObjectNode finish(ObjectNode in, Instant now, String source, SqlTemplate.Dialect dialect) throws LogValidator.Rejected {
        for (String f : DbLogFormat.REQUIRED) {
            if (!in.hasNonNull(f) || in.get(f).asText().isBlank()) throw new LogValidator.Rejected("missing required field '" + f + "'");
        }
        String level = in.get("level").asText();
        if (!LogFormat.LEVELS.contains(level)) throw new LogValidator.Rejected("level must be INFO, WARN or ERROR (got '" + cut(level) + "')");
        String event = in.get("event").asText().trim().toLowerCase(Locale.ROOT);
        if (!DbLogFormat.EVENTS.contains(event)) throw new LogValidator.Rejected("event must be one of " + new TreeSet<>(DbLogFormat.EVENTS) + " (got '" + cut(event) + "')");
        String operation = in.get("operation").asText().trim().toUpperCase(Locale.ROOT);
        if (!DbLogFormat.OPERATIONS.contains(operation)) throw new LogValidator.Rejected("operation must be one of " + new TreeSet<>(DbLogFormat.OPERATIONS) + " (got '" + cut(operation) + "')");
        String service = in.get("service").asText().trim();
        if (service.isEmpty() || service.length() > 100) throw new LogValidator.Rejected("service must be 1-100 characters");
        Instant at;
        try {
            at = Instant.parse(in.get("logged_at").asText());
        } catch (java.time.format.DateTimeParseException ex) {
            throw new LogValidator.Rejected("logged_at is not a valid time");
        }
        if (at.isAfter(now.plus(Duration.ofDays(1)))) throw new LogValidator.Rejected("logged_at is more than a day in the future");
        for (String f : DbLogFormat.INT_COLUMNS) {
            if (in.hasNonNull(f) && in.get(f).asLong() < 0) throw new LogValidator.Rejected(f + " cannot be negative");
        }
        for (String f : DbLogFormat.BOOL_COLUMNS) {
            if (in.hasNonNull(f) && !in.get(f).isBoolean()) throw new LogValidator.Rejected(f + " must be true or false");
        }
        String status = in.hasNonNull("status") ? in.get("status").asText().trim().toLowerCase(Locale.ROOT) : null;
        if (status != null && !DbLogFormat.STATUSES.contains(status)) throw new LogValidator.Rejected("status must be ok or error");
        String sqlState = in.hasNonNull("sql_state") ? in.get("sql_state").asText().trim() : null;
        if (sqlState != null && sqlState.length() != 5) throw new LogValidator.Rejected("sql_state must be 5 characters");
        if (status == null) status = sqlState != null && !sqlState.startsWith("00") ? "error" : "ok";
        if (status.equals("error") && level.equals("INFO")) level = "ERROR";
        String change = in.hasNonNull("schema_change") ? in.get("schema_change").asText().trim().toLowerCase(Locale.ROOT) : null;
        if (change != null && !DbLogFormat.SCHEMA_CHANGES.contains(change)) throw new LogValidator.Rejected("schema_change must be one of " + new TreeSet<>(DbLogFormat.SCHEMA_CHANGES));
        if (event.equals("db_schema_change") && change == null) throw new LogValidator.Rejected("a db_schema_change line needs schema_change");
        if (in.hasNonNull("details") && !in.get("details").isObject()) throw new LogValidator.Rejected("details must be a JSON object");
        JsonNode risks = in.get("risk_indicators");
        if (risks != null && !risks.isNull()) {
            if (!risks.isArray()) throw new LogValidator.Rejected("risk_indicators must be a list of strings");
            for (JsonNode r : risks) if (!r.isTextual()) throw new LogValidator.Rejected("risk_indicators must be a list of strings");
        }

        // Fields that belong to activity logs only, or that we don't know, are kept in details.
        ObjectNode details = in.hasNonNull("details") ? ((ObjectNode) in.get("details")).deepCopy() : F.objectNode();
        in.fields().forEachRemaining(e -> {
            String k = e.getKey();
            if (!DbLogFormat.COLUMNS.contains(k) && !k.equals("kind") && !k.equals("details") && !e.getValue().isNull()) details.set(k, e.getValue());
        });

        // Section 4: no values in SQL. A raw statement (in sql_template or under a raw key in details) becomes a template.
        String raw = in.hasNonNull("sql_template") ? in.get("sql_template").asText() : null;
        for (String k : DbLogFormat.RAW_SQL_KEYS) {
            JsonNode v = details.remove(k);
            if (raw == null && v != null && v.isTextual() && (k.equals("statement") || k.equals("sql") || k.equals("query"))) raw = v.asText();
        }
        String template = null;
        if (raw != null && !raw.isBlank()) {
            template = SqlTemplate.of(raw, dialect);
            if (template == null) {
                details.put("sql_unparsed", true);
            } else if (template.length() > DbLogFormat.MAX_TEMPLATE_CHARS) {
                template = template.substring(0, DbLogFormat.MAX_TEMPLATE_CHARS);
                details.put("sql_truncated", true);
            }
        }

        // The tables, when the line names none but its statement does.
        if (template != null && !in.hasNonNull("db_table")) {
            java.util.List<String> named = SqlTemplate.tables(template);
            if (!named.isEmpty()) {
                in.put("db_table", named.get(0));
                if (!in.hasNonNull("tables")) in.put("tables", String.join(",", named));
            }
        }

        String message = in.hasNonNull("message") && !in.get("message").asText().isBlank()
                ? in.get("message").asText() : messageFor(operation, in, change);
        if (message.length() > LogFormat.MAX_MESSAGE_CHARS) {
            message = message.substring(0, LogFormat.MAX_MESSAGE_CHARS);
            details.put("message_truncated", true);
        }

        // Personal data never leaves this method unmasked.
        Set<String> found = new TreeSet<>();
        PiiMasker.Result m = PiiMasker.mask(message);
        message = m.text();
        found.addAll(m.kinds());
        if (template != null) {
            PiiMasker.Result t = PiiMasker.mask(template);
            template = t.text();
            found.addAll(t.kinds());
        }
        ObjectNode text = F.objectNode();
        for (String f : DbLogFormat.TEXT_TO_MASK) {
            if (in.hasNonNull(f)) {
                PiiMasker.Result r = PiiMasker.mask(in.get(f).asText());
                text.put(f, r.text());
                found.addAll(r.kinds());
            }
        }
        found.addAll(PiiMasker.maskTree(details));

        ArrayNode tags = risks == null || risks.isNull() ? F.arrayNode() : (ArrayNode) risks;
        LogValidator.tagMasked(tags, !found.isEmpty(), source);
        Long duration = in.hasNonNull("duration_ms") ? in.get("duration_ms").asLong() : null;

        ObjectNode out = F.objectNode();
        for (String col : DbLogFormat.COLUMNS) {
            switch (col) {
                case "id" -> out.put("id", Ids.newLogId(now));
                case "ingested_at" -> out.put("ingested_at", now.toString());
                case "source" -> out.put("source", source);
                case "service" -> out.put("service", service);
                case "level" -> out.put("level", level);
                case "event" -> out.put("event", event);
                case "operation" -> out.put("operation", operation);
                case "status" -> out.put("status", status);
                case "sql_state" -> out.put("sql_state", sqlState);
                case "slow" -> out.put("slow", in.hasNonNull("slow") ? in.get("slow").asBoolean() : duration != null && duration >= DbLogFormat.SLOW_MS);
                case "sql_template" -> out.put("sql_template", template);
                case "query_fingerprint" -> out.put("query_fingerprint", template == null ? null : SqlTemplate.fingerprint(template));
                case "schema_change" -> out.put("schema_change", change);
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
                default -> out.set(col, text.has(col) ? text.get(col) : in.hasNonNull(col) ? in.get(col) : F.nullNode());
            }
        }
        return out;
    }

    /** "SELECT on public.guests by app_backend, 12 rows" from the fields, when the line has no message. */
    static String messageFor(String operation, JsonNode in, String change) {
        StringBuilder s = new StringBuilder(operation);
        if (in.hasNonNull("db_table")) s.append(" on ").append(in.get("db_table").asText());
        if (in.hasNonNull("db_user")) s.append(" by ").append(in.get("db_user").asText());
        if (change != null && in.hasNonNull("schema_column")) s.append(": ").append(change.replace('_', ' ')).append(' ').append(in.get("schema_column").asText());
        if (in.hasNonNull("row_count")) {
            long n = in.get("row_count").asLong();
            s.append(", ").append(n).append(n == 1 ? " row" : " rows");
        }
        if (in.hasNonNull("sql_state")) s.append(", failed (").append(in.get("sql_state").asText()).append(')');
        return s.toString();
    }

    private static String cut(String s) {
        return s.length() > 40 ? s.substring(0, 40) + "…" : s;
    }

    private DbValidator() {}
}
