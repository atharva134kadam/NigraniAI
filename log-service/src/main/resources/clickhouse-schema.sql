-- The log store. Created by the log service on start (IF NOT EXISTS), so it never needs running by hand.
-- Columns follow the NigraniAI Log Format (docs/log-format.md), plus client_id so many clients share one table.

CREATE DATABASE IF NOT EXISTS nigrani;

CREATE TABLE IF NOT EXISTS nigrani.activity_logs
(
    client_id         LowCardinality(String),
    id                String,
    logged_at         DateTime64(3, 'UTC'),
    ingested_at       DateTime64(6, 'UTC'),
    source            LowCardinality(String) DEFAULT 'app',  -- where the line came from (contract C9)
    service           LowCardinality(String),
    level             LowCardinality(String),
    kind              LowCardinality(String),
    event             LowCardinality(Nullable(String)),
    trace_id          Nullable(String),
    http_method       LowCardinality(Nullable(String)),
    route             Nullable(String),
    http_status       Nullable(UInt16),
    duration_ms       Nullable(Int64),
    actor_type        LowCardinality(Nullable(String)),
    actor_ref         Nullable(String),
    data_category     LowCardinality(Nullable(String)),
    purpose           LowCardinality(Nullable(String)),
    consent_status    LowCardinality(Nullable(String)),
    severity          LowCardinality(String),
    risk_indicators   Array(String),
    is_demo           Bool,
    scenario          Nullable(String),
    pii_masked        Bool,
    masked_pii_types  Array(LowCardinality(String)),
    message           String CODEC(ZSTD(3)),
    details           String CODEC(ZSTD(3)),          -- JSON text
    source_file       LowCardinality(String),
    line_no           UInt64,
    processing_status LowCardinality(String),

    INDEX idx_service service TYPE set(256) GRANULARITY 4,
    INDEX idx_kind    kind    TYPE set(16)  GRANULARITY 4,
    INDEX idx_level   level   TYPE set(8)   GRANULARITY 4,
    INDEX idx_trace   trace_id TYPE bloom_filter GRANULARITY 4
)
ENGINE = ReplacingMergeTree(ingested_at)                     -- a row stored twice by accident collapses to one
PARTITION BY toYYYYMM(logged_at)                             -- one part per month: old months drop cheaply
ORDER BY (client_id, logged_at, id)                          -- each client's logs together, in time order
TTL toDateTime(logged_at) + INTERVAL 400 DAY                 -- kept over a year (DPDP Rules, Rule 8(3)), then removed
SETTINGS index_granularity = 8192, fsync_after_insert = 1;   -- an acknowledged insert is on disk

-- Tables made before contract C9 get the source column; their rows read as 'app'. Changes no stored data.
ALTER TABLE nigrani.activity_logs ADD COLUMN IF NOT EXISTS source LowCardinality(String) DEFAULT 'app' AFTER ingested_at;

-- Database activity (contract C9, docs/contracts/C9-database-activity.md): who read or changed which table.
-- The columns of guardrail.database_logs, plus client_id, source, db_user, risk_indicators and the masking columns.
-- sql_template never holds values: the log service replaces them with ? before anything is queued.
CREATE TABLE IF NOT EXISTS nigrani.database_logs
(
    client_id         LowCardinality(String),
    id                String,
    logged_at         DateTime64(3, 'UTC'),
    ingested_at       DateTime64(6, 'UTC'),
    source            LowCardinality(String) DEFAULT 'app',
    service           LowCardinality(String),
    level             LowCardinality(String),
    event             LowCardinality(String),
    operation         LowCardinality(String),
    db_table          LowCardinality(Nullable(String)),
    tables            Nullable(String),
    db_user           LowCardinality(Nullable(String)),
    row_count         Nullable(UInt64),
    duration_ms       Nullable(Int64),
    slow              Bool DEFAULT false,
    status            LowCardinality(String) DEFAULT 'ok',
    sql_state         LowCardinality(Nullable(String)),
    sql_template      Nullable(String) CODEC(ZSTD(3)),
    query_fingerprint Nullable(String),
    schema_change     LowCardinality(Nullable(String)),
    schema_column     Nullable(String),
    column_type       Nullable(String),
    data_category     LowCardinality(Nullable(String)),
    personal_data     Nullable(Bool),
    classification    Nullable(String),
    registered        Nullable(Bool),
    trace_id          Nullable(String),
    risk_indicators   Array(String),
    is_demo           Bool,
    scenario          Nullable(String),
    pii_masked        Bool,
    masked_pii_types  Array(LowCardinality(String)),
    message           String CODEC(ZSTD(3)),
    details           String CODEC(ZSTD(3)),          -- JSON text
    source_file       LowCardinality(String),
    line_no           UInt64,
    processing_status LowCardinality(String),

    INDEX idx_table     db_table          TYPE set(1024) GRANULARITY 4,
    INDEX idx_operation operation         TYPE set(16)   GRANULARITY 4,
    INDEX idx_fp        query_fingerprint TYPE bloom_filter GRANULARITY 4,
    INDEX idx_trace     trace_id          TYPE bloom_filter GRANULARITY 4
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(logged_at)
ORDER BY (client_id, logged_at, id)
TTL toDateTime(logged_at) + INTERVAL 400 DAY
SETTINGS index_granularity = 8192, fsync_after_insert = 1;

-- The archiver's working list: the exact ids it put in one archive file, so it deletes those rows and no
-- others (a late line for the same day stays for the next file). Emptied after each file; 30 days as a backstop.
CREATE TABLE IF NOT EXISTS nigrani.archive_batches
(
    batch      String,
    client_id  LowCardinality(String),
    id         String,
    created_at DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (batch, id)
TTL created_at + INTERVAL 30 DAY;
