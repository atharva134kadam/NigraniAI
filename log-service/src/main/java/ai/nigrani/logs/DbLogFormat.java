package ai.nigrani.logs;

import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Database activity: the columns of nigrani.database_logs, in table order (contract C9,
 * docs/contracts/C9-database-activity.md). The same columns as guardrail.database_logs, plus source, db_user,
 * risk_indicators and the masking columns. client_id is added by the sink, as for activity logs.
 */
public final class DbLogFormat {

    public static final String KIND = "db";

    public static final List<String> COLUMNS = List.of(
            "id", "logged_at", "ingested_at", "source", "service", "level", "event", "operation", "db_table", "tables",
            "db_user", "row_count", "duration_ms", "slow", "status", "sql_state", "sql_template", "query_fingerprint",
            "schema_change", "schema_column", "column_type", "data_category", "personal_data", "classification",
            "registered", "trace_id", "risk_indicators", "is_demo", "scenario", "pii_masked", "masked_pii_types",
            "message", "details", "source_file", "line_no", "processing_status");

    public static final Set<String> REQUIRED = Set.of("logged_at", "service", "level", "event", "operation");
    public static final Set<String> EVENTS = Set.of("db_query", "db_error", "db_connect", "db_schema_change", "db_schema_snapshot", "db_schema");
    public static final Set<String> OPERATIONS = Set.of("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "COPY", "DDL", "ROLE", "CONNECT", "OTHER");
    public static final Set<String> SCHEMA_CHANGES = Set.of("add_column", "drop_column", "alter_column", "create_table", "drop_table");
    public static final Set<String> STATUSES = Set.of("ok", "error");
    public static final Set<String> INT_COLUMNS = Set.of("row_count", "duration_ms", "line_no");
    public static final Set<String> BOOL_COLUMNS = Set.of("slow", "personal_data", "registered", "is_demo");
    /** Free text that is masked like an activity log's message. */
    public static final List<String> TEXT_TO_MASK = List.of("db_user", "db_table", "tables", "trace_id", "scenario", "schema_column", "classification");
    /** Keys under which a client may send a raw statement or its parameters; never stored as they are. */
    public static final Set<String> RAW_SQL_KEYS = Set.of("statement", "sql", "query", "parameter", "parameters");

    public static final int MAX_TEMPLATE_CHARS = 4096;
    public static final long SLOW_MS = 1000;

    /** Every field name a mapped line may carry, activity or database. */
    public static final Set<String> ALL_FIELDS;

    static {
        Set<String> all = new LinkedHashSet<>(LogFormat.COLUMNS);
        all.addAll(COLUMNS);
        ALL_FIELDS = Set.copyOf(all);
    }

    private DbLogFormat() {}
}
