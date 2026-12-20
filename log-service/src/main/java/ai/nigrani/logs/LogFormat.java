package ai.nigrani.logs;

import java.util.List;
import java.util.Set;

/** The NigraniAI Log Format: the columns of guardrail.activity_logs, in table order (see docs/log-format.md). */
public final class LogFormat {

    public static final List<String> COLUMNS = List.of(
            "id", "logged_at", "ingested_at", "source", "service", "level", "kind", "event", "trace_id", "http_method", "route",
            "http_status", "duration_ms", "actor_type", "actor_ref", "data_category", "purpose", "consent_status",
            "severity", "risk_indicators", "is_demo", "scenario", "pii_masked", "masked_pii_types", "message",
            "details", "source_file", "line_no", "processing_status");

    /** Columns the service fills itself; a client's value for them is ignored (kept in details where useful). */
    public static final Set<String> SERVER_OWNED = Set.of("id", "ingested_at", "source", "pii_masked", "masked_pii_types", "processing_status");

    public static final Set<String> REQUIRED = Set.of("logged_at", "service", "level", "kind", "message");
    public static final Set<String> LEVELS = Set.of("INFO", "WARN", "ERROR");
    public static final Set<String> KINDS = Set.of("request", "business", "system", "error", "privacy", "security");
    public static final Set<String> ACTOR_TYPES = Set.of("customer", "system", "anonymous", "staff");
    public static final List<String> SEVERITIES = List.of("info", "low", "medium", "high", "critical");
    public static final Set<String> INT_COLUMNS = Set.of("http_status", "duration_ms", "line_no");

    public static final int MAX_MESSAGE_CHARS = 8192;

    /** Where a line came from (contract C9, section 2). Set by the service from how the line arrived. */
    public static final Set<String> SOURCES = Set.of("app", "pgaudit", "mysql_audit", "postgres_log", "mysql_log",
            "supabase_api", "supabase_auth", "supabase_postgres", "import", "test");
    public static final String DEFAULT_SOURCE = "app";
    /** Added to risk_indicators when personal data had to be masked in a line (C9, section 5). */
    public static final String PII_TAG = "pii_pattern_masked";

    private LogFormat() {}
}
