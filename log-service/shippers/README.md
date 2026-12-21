# Log shippers: send a database's or an app's log files to NigraniAI

A log shipper is a small program on the client's server that follows a log file and posts each new line to
NigraniAI's `POST /ingest`. Two common ones work out of the box: **Fluent Bit** and **Vector**. Use whichever
the client already runs; if they run neither, Fluent Bit is the smaller one.

The shipper reads files and sends lines; nothing else. All the reading (what a line means, removing values from
SQL, masking personal data) happens in the log service ([contract C9](../../docs/contracts/C9-database-activity.md)).

| Logs | Fluent Bit | Vector | Sent to |
|---|---|---|---|
| PostgreSQL server log, with pgAudit | [fluent-bit/postgres.conf](fluent-bit/postgres.conf) | [vector/postgres.toml](vector/postgres.toml) | `/ingest?format=postgres_log` |
| MySQL / MariaDB audit, slow query and error logs | [fluent-bit/mysql.conf](fluent-bit/mysql.conf) | [vector/mysql.toml](vector/mysql.toml) | `/ingest?format=mysql_audit`, `?format=mysql_log` |
| The client's app log file (one JSON object per line) | [fluent-bit/app.conf](fluent-bit/app.conf) | [vector/app.toml](vector/app.toml) | `/ingest` |

`fluent-bit/parsers_multiline.conf` and `fluent-bit/parsers.conf` go in the same folder as the Fluent Bit configs.

## Settings

Each config reads its settings from environment variables, so the files are the same for every client:

| Variable | Fluent Bit | Vector | Example |
|---|---|---|---|
| Where the log service is | `NIGRANI_HOST`, `NIGRANI_PORT`, `NIGRANI_TLS` (`On`/`Off`) | `NIGRANI_URL` | `logs.example.com`, `443`, `On` / `https://logs.example.com` |
| The client's API key | `NIGRANI_KEY` | `NIGRANI_KEY` | from `keygen`; never put it in the file |
| The app log file (app config only) | `APP_LOG_PATH` | `APP_LOG_PATH` | `/var/log/myapp/*.log` |

The file paths in the configs are the usual ones on Debian / Ubuntu (`/var/log/postgresql/`,
`/var/log/mysql/`). Change `Path` / `include` if the client's logs are elsewhere.

## Database settings

Each config starts with the database settings it needs, in comments. In short:

- **PostgreSQL:** `logging_collector = on`, `log_line_prefix = '%m [%p] %q%u@%d '`, `log_timezone = 'UTC'`, and
  pgAudit (`shared_preload_libraries = 'pgaudit'`, `pgaudit.log = 'read, write, ddl, role'`). PostgreSQL 15 and
  later can write `jsonlog` instead; both are read.
- **MariaDB, Amazon RDS for MySQL / MariaDB:** the `server_audit` plugin with
  `server_audit_events = 'CONNECT,QUERY_DML,QUERY_DDL'`.
- **Percona Server / MySQL Enterprise:** the audit log with `audit_log_format = JSON`. MySQL Enterprise writes each
  record over several lines: add a multiline rule that starts at `{` (Fluent Bit) or use Vector's `multiline`
  with `start_pattern = '^\s*\{'`.
- **Any MySQL or MariaDB:** the slow query log (`slow_query_log = 1`, `long_query_time = 1`) and the error log.
- The MySQL audit and slow logs write the server's local time without a zone. If the server isn't on UTC, add
  `&tz=+05:30` (or its offset) to those URIs.

## What the client sees

Nothing changes in their app or database beyond the settings above. In NigraniAI, the lines appear in
`database_logs` (database activity) or `activity_logs` (app logs) within a few seconds. Each POST is answered
with how many lines were stored, refused (with the reason) and dropped (read but not activity, such as
checkpoints or `SET` statements). A refused or dropped line is never retried, so a bad line can't block the shipper.

Both shippers remember how far they have read (`DB` / `data_dir`), keep unsent lines on disk while the log
service is down, and retry. A line sent twice is stored once: database lines get an id made from the line itself.

## Tested with

Fluent Bit 3.2 and Vector 0.43 with these configs, unchanged except for the settings, against PostgreSQL 16 with
pgAudit 16 (text log and jsonlog), MariaDB 11.4 (server_audit, slow log, error log) and MySQL 8.4 (slow log,
error log): app activity, a failed login, a duplicate-key error, a slow statement and an added column all
arrived; no email, phone number, password or client address was stored; replaying every file a second time
stored nothing twice. The app configs were tested with a JSON app log.
