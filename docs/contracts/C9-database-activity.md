# C9 Database activity format

**Owner:** Member 3 · **Used by:** Member 1 (detectors, Data map, page plan), Member 2 (audit setup guides)

Database activity is "who read or changed which table, when, and how many rows". It comes from the client's
database audit (pgAudit on PostgreSQL and Supabase, the audit log on MySQL), the database's own server log, and
Supabase's log API. This contract fixes how those lines reach the log service, the one shape they are stored
in, and the `source` field that every stored line, app or database, now carries.

Examples: [examples/db-activity.input.ndjson](examples/db-activity.input.ndjson) (what is sent) and
[examples/db-activity.stored.ndjson](examples/db-activity.stored.ndjson) (what is stored).

**Checker:** `python3 log-service/tools/check_db_activity.py <file.ndjson>` checks stored rows and prints the
problems (none = valid). In code: `check_row(row)` returns a list of problems. Tests:
`python3 log-service/tools/test_check_db_activity.py`.

## 1. How lines arrive

Everything still goes to `POST /ingest` with the client's API key. There is no second endpoint.

| Sent as | How the log service knows it is database activity | `source` |
|---|---|---|
| JSON lines from the client's app, already in this shape | the mapped line has `kind: "db"` | `app` |
| The PostgreSQL server log, with its pgAudit lines | `POST /ingest?format=postgres_log` (or `format=pgaudit`, the same reader) | `pgaudit` for pgAudit records, `postgres_log` for the rest |
| MySQL / MariaDB audit lines | `POST /ingest?format=mysql_audit` | `mysql_audit` |
| The MySQL / MariaDB error log and slow query log | `?format=mysql_log` | `mysql_log` |
| Supabase logs, fetched by the log service's own puller | the puller (no client action) | `supabase_api`, `supabase_auth`, `supabase_postgres` |

- The `format` readers are built into the log service, so a shipper (Fluent Bit, Vector) only tails a file and
  posts the lines. Ready-made configs: [`log-service/shippers/`](../../log-service/shippers/README.md).
- The body is plain text (one line each) or the shipper's JSON records: the line is read from `log` (Fluent
  Bit) or `message` (Vector); a record that is itself a jsonlog or JSON audit record is read whole. Lines of
  one entry (a multi-line statement, a slow-log entry) sent one by one in the same request are joined.
- PostgreSQL text lines need a `log_line_prefix` that starts with the time. `'%m [%p] %q%u@%d '` is
  recommended, so the user and database are known; Docker's `'%m [%p] '` and Amazon RDS's
  `'%t:%r:%u@%d:[%p]:'` also work. `jsonlog` (PostgreSQL 15 and later) needs nothing extra.
- Kept from the PostgreSQL log: pgAudit records, errors (with the failing statement from the `STATEMENT` line
  after them), statements logged by `log_statement` or `log_min_duration_statement`, and connections. A login
  that PostgreSQL authorizes and then refuses is one failed login. `DETAIL` lines are never read: they hold values.
- MySQL audit: the MariaDB `server_audit` CSV (also Amazon RDS for MySQL / MariaDB and Aurora), Percona's JSON
  and MySQL Enterprise's JSON. Statements and logins are kept; disconnects and per-table events are dropped
  (the statement line already says it). From the error log: failed logins and errors. From the slow log:
  every entry, as a slow `db_query`.
- Times written without a zone (the MySQL audit and slow logs, server time) are read in UTC, or in the zone
  given with `&tz=+05:30` / `&tz=Asia/Kolkata`. `IST` in a PostgreSQL log is India time.
- Housekeeping statements (`BEGIN`, `COMMIT`, `SET`, `SHOW`, `USE`…) are dropped.
- A raw line gets a fixed `id` made from its own text, so a line the shipper sends again is stored once.
- The reply adds `dropped` (lines read and left out as not activity) and is `202` even when nothing could be
  stored, so a shipper never resends lines that will never be stored.
- A pgAudit line that arrives inside a Supabase Postgres log is parsed as pgAudit, with `source` still
  `supabase_postgres`.
- Lines of the server log that are not about a statement (checkpoints, autovacuum) are dropped, not stored.

## 2. `source`: where a line came from

A new column on **both** tables, `activity_logs` and `database_logs`. The log service sets it from how the
line arrived (the table above); a `source` in the client's own line is ignored and kept as
`details.client_source`. Two more values exist:

| Value | Meaning |
|---|---|
| `import` | Copied from NigraniAI's shared Supabase log tables (`tools/import_supabase.py`, ShopSmart) |
| `test` | The wizard's sample test line, sent with `POST /ingest?test=1`. Pages and detectors ignore it; the daily archive run removes it after 1 day |

Rows stored before this contract read as `app` (the column's default), so nothing old needs rewriting.

## 3. The stored row: `nigrani.database_logs`

The same columns as the existing `guardrail.database_logs` table, so the dashboard reads both the same way,
plus `client_id`, `source`, `db_user`, `risk_indicators` and the masking columns. `kind` is not a column: every
row here is `db`.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `client_id` | text | filled | From the API key, never from the line. |
| `id` | text | filled | `ls-` + time-ordered UUIDv7, as in activity logs. Lines read from a raw log or fetched from Supabase get a fixed id from the line itself instead (section 1). |
| `logged_at` | time | **yes** | When the statement ran. Same time formats as the log format. |
| `ingested_at` | time | filled | When the log service accepted it. |
| `source` | text | filled | Section 2. |
| `service` | text, 1-100 | **yes** | The app that ran it if known, otherwise the database name (`hotel_db`). |
| `level` | `INFO` · `WARN` · `ERROR` | **yes** | `ERROR` when the statement failed. |
| `event` | text | **yes** | `db_query`, `db_error`, `db_connect`, `db_schema_change`, `db_schema_snapshot`, `db_schema`. |
| `operation` | text | **yes** | `SELECT` `INSERT` `UPDATE` `DELETE` `MERGE` `TRUNCATE` `COPY` `DDL` `ROLE` `CONNECT` `OTHER`. pgAudit `READ`/`WRITE` lines use their command; its `DDL`, `ROLE`, `MISC` classes map to `DDL`, `ROLE`, `OTHER`. |
| `db_table` | text | | The main table, `schema.table` (`public.guests`). |
| `tables` | text | | Every table touched, comma-separated. |
| `db_user` | text | | The database role (`app_backend`, `nigrani_reader`). Never a person's name or email: masked like any text. |
| `row_count` | integer ≥ 0 | | Rows returned or changed, when the source says. |
| `duration_ms` | integer ≥ 0 | | |
| `slow` | true/false | | Over the client's slow-statement limit (default 1,000 ms). |
| `status` | `ok` · `error` | | |
| `sql_state` | text, 5 chars | | The error code when `status` is `error`. |
| `sql_template` | text, ≤ 4,096 | | The statement with **every literal replaced by `?`** (section 4). |
| `query_fingerprint` | text | | First 16 hex characters of the SHA-256 of `sql_template`, so the same statement groups together. |
| `schema_change`, `schema_column`, `column_type` | text | | For `db_schema_change`: `add_column`, `drop_column`, `alter_column`, `create_table`, `drop_table`. |
| `data_category`, `personal_data` | text, true/false | | Usually left empty here. The dashboard fills them when reading, from the entity map's `personal_data` (C6), so the log service never needs the client's schema. |
| `classification`, `registered` | text, true/false | | Kept for ShopSmart's imported rows. |
| `trace_id` | text | | When the app passes one through (for example in a SQL comment `/* trace_id=… */`). |
| `risk_indicators` | list of text | | Tags. See `pii_pattern_masked` (section 5). |
| `is_demo`, `scenario` | true/false, text | | Generated demo traffic. |
| `pii_masked`, `masked_pii_types` | filled | | As in the log format. |
| `message` | text | filled if not sent | When the line has none, built from the fields, e.g. `SELECT on public.guests by app_backend, 12 rows`. |
| `details` | JSON object | | Anything else, e.g. `{"pgaudit_class": "READ", "statement_id": 41}`. Never a raw statement. |
| `source_file`, `line_no` | text, ≥ 0 | | Where the line came from. |
| `processing_status` | `pending` | filled | |

The ClickHouse table follows `activity_logs`: `ReplacingMergeTree(ingested_at)`, partitioned by month, ordered
by `(client_id, logged_at, id)`, kept 400 days, archived after 90 days to the same archive folder, with
`database_logs` in the file name. Lines of both kinds travel through the same Kafka topic; the writer puts each
row in its table.

## 4. No personal data in statements

A SQL statement can hold personal data in its values (`WHERE phone = '9876543210'`). So:

1. **Raw statements are never stored.** The log service turns every statement into `sql_template` by
   replacing string, number, date, list and `$1` parameter values with `?`. pgAudit's parameter field is
   dropped. This happens before Kafka, like masking.
2. `message`, `db_user`, `details` and every other text field are then masked by the same masker as app logs.
3. A client may send `sql_template` already made; the log service still replaces literals in it.
4. A line whose statement cannot be parsed keeps no SQL at all: `sql_template` is empty and
   `details.sql_unparsed` is `true`.

## 5. The `pii_pattern_masked` tag

When the masker finds personal data in a line (of either table), the log service adds `pii_pattern_masked` to
that line's `risk_indicators`, next to `pii_masked: true`. The tag means "this client's system wrote personal
data into a log", which is itself a DPDP finding: the dashboard can count it per service and a detector can
alert on it. It is never added to the wizard's sample test lines.

## 6. Rejected lines

Rejected one by one with a reason; the rest of the batch is accepted (as today). A `kind: "db"` line is
rejected when a required field is missing, `operation` or `event` is not in the lists above, `row_count` or
`duration_ms` is negative, or `sql_state` is not 5 characters. A raw line that a `format` reader can't read is
rejected with the reason (for example a time it can't read: `set log_timezone = 'UTC'`); a raw line that is
readable but not activity (a checkpoint, a `SET`) is dropped and counted in `dropped`, not rejected.

## 7. What changes for the others

- **Member 1 (done in the dashboard, `log_store.py`):** detectors with `source: "database_logs"`, the Data map,
  evidence and the pages read ClickHouse's `database_logs` for clients whose `client.json` has
  `"logs": {"source": "log_service"}`. `personal_data` and `data_category` are filled at read time from the
  client's own schema (the data map's column rules) when a row has none. The page plan's `db_activity` source
  turns `ok` when a `database_logs` row arrives whose `source` is not `test`; `test` rows are left out of
  every page and scan.
- **Member 2:** the audit setup guides (pgAudit, MySQL audit) end with the `log_line_prefix` above and the
  shipper config to use.
- **ShopSmart:** nothing changes. It keeps reading NigraniAI's shared Supabase tables.

## 8. Turning database activity on (the setup guides)

The wizard's Logs step (step 8) shows ready-to-run steps for the client's own database:
- **Code:** `dashboard/consent_service/audit_guides.py`.
- **Route:** `POST /api/setup/audit-guide`, with `{"db_kind", "kind", "tables"}`.

The tables are the client's people tables and every table with a personal column marked on Scan review. They
must be in the last scan, and they are checked and quoted before they go into the SQL.

| Guide | What it turns on | How the lines arrive |
|---|---|---|
| `postgres` | pgAudit object logging on exactly the personal-data tables: a `nigrani_auditor` role that can't sign in holds `SELECT, INSERT, UPDATE, DELETE` on them, with `pgaudit.role` pointing at it. `pgaudit.log = 'ddl, role'` adds schema changes and grants. `log_parameter` is off, and the `log_line_prefix` is the one above | Fluent Bit or Vector `postgres` config → `?format=postgres_log` |
| `supabase` | The same, set per role, as Supabase requires: `pgaudit.role` and `pgaudit.log` on `authenticator` (the API) and `postgres` (the SQL editor) | The Supabase puller, with a token limited to "Logs: read only" |
| `mariadb` | The `server_audit` plugin: `CONNECT,QUERY_DML,QUERY_DDL`, with the same settings in `my.cnf` so they survive a restart | `mysql` config → `?format=mysql_audit` |
| `percona` | Percona Server 8.0 `audit_log`, JSON | `mysql` config → `?format=mysql_audit` |
| `mysql` | MySQL Community has no audit plugin: the slow query log and the error log only. The pages that need database activity stay Limited | `mysql` config → `?format=mysql_log` |

**What every guide has in common:**
- NigraniAI's own login, `nigrani_reader`, is left out. On PostgreSQL its `pgaudit.role` is set to `''`. On
  Supabase it gets no setting. On MariaDB and Percona it is in the exclude list.
- Each guide has a check step and an undo step.
- NigraniAI never asks for an admin login. The client runs these steps.

**Tested on real databases:**
- **PostgreSQL 16 with pgAudit 16:**
  - an app login's insert, read and update of an audited table each gave an `AUDIT: OBJECT` line;
  - a table that isn't audited gave none;
  - `nigrani_reader`'s read gave none;
  - `ALTER TABLE` and `GRANT` gave `AUDIT: SESSION` lines;
  - the undo removed everything.
- **The Supabase SQL**, on the same server with an `authenticator` login that does `SET ROLE authenticated`:
  the API's read was recorded and `nigrani_reader`'s wasn't. It hasn't been run on a real Supabase project yet.
- **MariaDB 11.4:**
  - the app's queries and a failed sign-in were recorded;
  - `nigrani_reader`'s queries were left out, though its connects still appear;
  - the `my.cnf` block kept the plugin on after a restart.
- **MySQL 8.4:** a slow statement reached the slow log, a failed sign-in reached the error log, and the settings
  survived a restart.
- **Percona Server:** not run.
