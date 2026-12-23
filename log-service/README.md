# NigraniAI log service

Receives a client's application logs in the client's own format, masks personal data, queues them in
**Kafka**, and stores them in **ClickHouse** in the [NigraniAI Log Format](../docs/log-format.md). Java 21.

```
client app ──POST /ingest──► RECEIVER ──► Kafka topic ──► WRITER ──► ClickHouse  nigrani.activity_logs
              (API key)      check key        "nigrani.logs"   batches of 1,000 / 0.5 s     (last 90 days)
                             map fields       7 days / 1 GB     skips ids already stored          │ daily
                             validate                           commits to Kafka only after       ▼
                             mask personal data                 ClickHouse has it on disk   archive files
                                                                                            (.ndjson.gz, 400 days)
```

Why this shape scales: Kafka absorbs bursts and lets more writers run side by side; ClickHouse stores logs
compressed (ShopSmart's logs take 1/17 of their size) and counts or searches billions of rows quickly. Many
clients share one table, kept apart by `client_id`. ClickHouse holds the last 90 days; older logs move once a
day to compressed archive files that are kept 400 days (DPDP Rules, Rule 8(3) asks for one year), then removed
(section 7).

**Nothing is lost and nothing is doubled.** The receiver says "accepted" only after Kafka has stored every
line (`acks=all`, idempotent producer). The writer tells Kafka a batch is done only after ClickHouse has it on
disk. After a crash it re-reads the unfinished batch and skips ids ClickHouse already holds. If ClickHouse is
down, logs wait in Kafka and the writer retries until it is back.

The dashboard reads these logs when its `.env` has `LOG_STORE=clickhouse` (see `dashboard/README.md` §11). For
machines without Docker, `NIGRANI_SINK=file` writes local NDJSON files instead of ClickHouse.

## 1. What you need

| Tool | Version | Check |
|---|---|---|
| Java (JDK) | 21 | `java -version` |
| Maven | 3.9+ | `mvn -v` |
| Docker Desktop | any recent, **running** | `docker info` |
| Python | 3.10+ (only for the test tools) | `python3 --version` (Windows: `py --version`) |

Give Docker Desktop **4 GB** of memory (Settings → Resources). While running: Kafka about 0.5 GB, Kafka UI
0.2 GB, ClickHouse 0.3-1.5 GB (capped at 2 GB; `clickhouse/low-memory*.xml` trim its caches and threads for
small machines; it refuses work below about 1 GB), the log service 0.3 GB. On disk, about 4-5 GB including
Docker itself.

## 2. Run it

From the `log-service/` folder. Windows PowerShell commands are the same unless shown. This section is for a
laptop. **For a server, use [deploy/README.md](deploy/README.md)**, which adds Kafka TLS and a password, a real
ClickHouse password and the S3 copy.

```bash
docker compose up -d                 # Kafka, Kafka UI, ClickHouse (first time: downloads ~1.2 GB)
mvn -q package                       # builds target/log-service.jar and runs the tests

java -jar target/log-service.jar keygen shopsmart
#  → prints an API key (nlk_…) and a line for config/clients.json

cp config/clients.example.json config/clients.json      # Windows: copy config\clients.example.json config\clients.json
#  → paste the key_sha256 that keygen printed into config/clients.json

java -jar target/log-service.jar all # receiver + writer → http://localhost:8095
```

| Open | What you see |
|---|---|
| http://localhost:8095/health | `{"ok":true,"kafka":"up",…}` |
| http://localhost:8080 | Kafka UI: topic `nigrani.logs`, its messages, and the `nigrani-writer` group's lag |
| http://localhost:8123/play | ClickHouse query page (user `nigrani`, password `nigrani-local`), e.g. `SELECT service, count() FROM nigrani.activity_logs GROUP BY service` |

All three listen on this computer only (127.0.0.1). The ClickHouse password in `docker-compose.yml` is for a
laptop; set a real one anywhere else.

Stop: Ctrl+C, then `docker compose down` (keeps queued logs) or `docker compose down -v` (deletes them).

The receiver and writer can also run as two processes: `java -jar target/log-service.jar receiver` and
`… writer`.

### Adding clients while it runs: the admin API

With `NIGRANI_ADMIN_TOKEN` set (32+ random characters, e.g. `openssl rand -hex 24`), the receiver also starts a
small admin API on its own port, `127.0.0.1:8096` by default. The NigraniAI dashboard uses it when the setup
wizard activates a client: it sends the client's mapping and gets the client's API key back, and the key works at
once, with no keygen, no editing of `clients.json` and no restart. The service may then start with no clients.

```bash
T=<admin token>
curl -X PUT -H "Authorization: Bearer $T" --data-binary '{"mapping": {…}, "rate_limit_per_sec": 1000}' \
     localhost:8096/admin/clients/hotel-one      # 201 {"key": "nlk_…", "key_hint": "…"} (the key is shown only here)
curl -H "Authorization: Bearer $T" localhost:8096/admin/clients/hotel-one/status    # lines since start, last line
curl -X POST -H "Authorization: Bearer $T" localhost:8096/admin/clients/hotel-one/key      # new key; old one stops
curl -X POST -H "Authorization: Bearer $T" localhost:8096/admin/clients/hotel-one/disable  # stop accepting its logs
```

| Call | Does |
|---|---|
| `GET /admin/clients`, `GET /admin/clients/{id}` | the clients: id, on/off, rate limit, mapping file, the key's last 4 characters and date (never the key or its hash) |
| `PUT /admin/clients/{id}` | add a client (201, with its key) or change its mapping and rate limit (200, key unchanged); an optional `supabase` block sets where its Supabase logs are fetched from (`null` stops it, leaving it out keeps it) |
| `POST /admin/clients/{id}/key` | a new key, shown once; the old key is refused from then on |
| `POST /admin/clients/{id}/disable`, `…/enable` | stop or resume accepting its logs; its entry and stored logs stay |
| `GET /admin/clients/{id}/status` | lines accepted (wizard test lines apart) and refused since the service started, the last line's time, the last refusal; with a `supabase` block, its puller: token found, running, last fetch, last error, lines |

**Hand edits apply too.** The service checks `clients.json` and the mapping files it names every 5 seconds
(`NIGRANI_CLIENTS_CHECK_SECONDS`) and loads them when they change: a new client's key works, a removed or
`"enabled": false` client's key is refused, and Supabase pullers start, stop or restart with their client's
`supabase` block. No restart. A half-saved or broken file is logged once and the running list is kept.

Rules: the admin port is for the dashboard's server only; never publish it (only `/ingest` is public). Each change
is written to a new file and moved over `clients.json` and `mappings/<id>.json` in one step, then read back before
it goes live; a bad mapping or id is refused and nothing changes. Hand-made entries and fields it doesn't know
(such as a `supabase` block) are kept. A new key appears only in the reply, never in `clients.json` or the log.

## 3. Connect a client: the log mapping

Each client has a mapping file in `config/mappings/` that turns its field names into ours.
`config/mappings/shopsmart.json` is the example:

```json
{ "config_version": 1,
  "fields":    { "@timestamp": "logged_at", "log.level": "level", "service.name": "service", "...": "..." },
  "defaults":  { "kind": "system" },
  "level_map": { "warning": "WARN" },
  "value_map": { "actor_type": { "patient": "customer" } },
  "timezone":  "UTC" }
```

- `fields`: their name → our name. A dotted name matches a literal key first (`"log.level"`), then a nested
  path (`{"log": {"level": …}}`).
- Fields that aren't mapped and aren't ours already are kept in `details`.
- `timezone` is used for timestamps written without a zone.

Try a mapping on a log file before going live. It needs no Kafka:

```bash
java -jar target/log-service.jar check config/mappings/shopsmart.json some-logs.ndjson
#  2000 lines: 2000 would be accepted, 0 rejected; 99 with personal data masked {card=27, email=19, …}
```

## 4. Sending logs

```
POST http://localhost:8095/ingest
Authorization: Bearer nlk_…
Content-Type: application/x-ndjson          (or application/json)
Content-Encoding: gzip                      (optional)
```

The body is one JSON object, a JSON array of objects, or NDJSON (one object per line). Limits: 5 MB per
request (20 MB unzipped) and 10,000 lines.

| Reply | Meaning |
|---|---|
| `202 {"accepted": 498, "rejected": [{"index": 7, "reason": "missing required field 'service'"}]}` | Stored in Kafka. Bad lines are listed; the rest is kept. |
| `400` | Not JSON, empty, or every line rejected (reasons listed). |
| `401` | Missing or wrong API key. |
| `413` | Body too large or too many lines. |
| `429` + `Retry-After` | The client's `rate_limit_per_sec` was reached. |
| `503` + `Retry-After` | Kafka unavailable. Send again; if part of the batch had already gone through, those lines are stored twice (with different ids). |

```bash
curl -X POST http://localhost:8095/ingest -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"@timestamp":"2026-12-03T10:00:00Z","log.level":"info","service.name":"api-gateway","event.category":"request","message":"GET /health 200"}'
```

### Database activity

Who read or changed which table goes to its own table, `nigrani.database_logs`, in the shape of
[contract C9](../docs/contracts/C9-database-activity.md). Send it to the same `/ingest` with `"kind": "db"`:

```bash
curl -X POST http://localhost:8095/ingest -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"logged_at":"2027-01-19T09:15:02Z","service":"booking-api","level":"INFO","kind":"db","event":"db_query",
          "operation":"UPDATE","db_table":"public.bookings","db_user":"app_backend","row_count":1,
          "sql_template":"UPDATE public.bookings SET status = '"'"'checked_in'"'"' WHERE guest_id = 812"}'
```

- **No values from SQL are kept.** The statement is stored as `UPDATE public.bookings SET status = ? WHERE guest_id = ?`
  with a fingerprint, so the same statement groups together. A statement sent as `sql`, `statement` or `query`
  is handled the same way; parameters are dropped. One that can't be read keeps no SQL (`details.sql_unparsed`).
- `message`, `status` and `slow` are filled when not sent (a failed statement is `ERROR`; slow is 1 second or more).
- Every stored line, app or database, has a `source` (`app` here, `test` for `?test=1`, `import` for lines
  copied from Supabase). Rows from before read as `app`.
- When personal data had to be masked in a line, it gets the tag `pii_pattern_masked` in `risk_indicators`.
- Raw database logs are read too: `?format=postgres_log` (with pgAudit), `mysql_audit`, `mysql_log`. A log
  shipper tails the database's log file and posts the lines; see [shippers/](shippers/README.md).

## 5. Test with ShopSmart's real logs

```bash
# 1. Read-only export of ShopSmart's newest 2,000 log lines from Supabase (needs the dashboard .env)
python3 tools/export_shopsmart_sample.py --env ../dashboard/.env --rows 2000

# 2. Send them, adding made-up personal data to 100 lines to watch it being masked
python3 tools/send_logs.py data/shopsmart-sample.ndjson --key nlk_… --inject-pii 100

# 3. Compare what ClickHouse holds with the originals
python3 tools/verify_output.py --clickhouse shopsmart
#  missing 0 · duplicate ids 0 · field mismatches 0 · possible unmasked PII 0 · RESULT PASS
```

Tested this way: 2,000 ShopSmart lines with made-up personal data in 100; 20,000 lines with the writer killed
3 times while catching up (2 replays caught, 0 duplicates); and 20,000 lines with ClickHouse switched off for
20 seconds mid-stream (all arrived once it was back). To start clean:
`curl -u nigrani:nigrani-local localhost:8123 --data-binary "TRUNCATE TABLE nigrani.activity_logs"`.

`data/` is git-ignored: the samples can hold the test shop's personal data.

## 6. Move a client's existing logs from Supabase

```bash
python3 tools/import_supabase.py --env ../dashboard/.env --client shopsmart            # once
python3 tools/import_supabase.py --env ../dashboard/.env --client shopsmart --follow   # and keep copying
```

Reads `guardrail.activity_logs` (never writes to Supabase) and copies it into ClickHouse with the same ids,
skipping rows already there; progress is kept in `data/import-<client>.json`. ShopSmart's 44,935 lines took
52 seconds. `--follow` bridges the time until the client's apps send to `/ingest` themselves.

### Fetch a client's Supabase logs (no change on their side)

For a client on Supabase, the log service can fetch the project's own logs itself, every minute: **API**
requests (`supabase_api`), **Auth** events (`supabase_auth`) and **Postgres** logs (`supabase_postgres`:
errors, slow statements, logins by the client's own roles, and pgAudit records if pgAudit is on). See
[contract C9](../docs/contracts/C9-database-activity.md).

1. The client makes a **Supabase access token** (Account → Access Tokens) that only has their project and
   **Logs: read only**. Nothing else is needed: no service key, no database password.
2. Put the token on the log service's server, never in git and never in the dashboard. Either in its
   environment, `NIGRANI_SUPABASE_TOKEN_HOTEL=sbp_…`, or as a file named like the variable in the secrets
   folder (`config/secrets/` next to `clients.json`, or `NIGRANI_SECRETS_DIR`), holding only the token:
   ```bash
   install -d -m 700 config/secrets
   (umask 077; printf '%s\n' 'sbp_…' > config/secrets/NIGRANI_SUPABASE_TOKEN_HOTEL)
   ```
   A file is picked up within 30 seconds, without a restart. In Docker the folder is
   `${NIGRANI_CONFIG_DIR}/secrets`, owned by user 10001.
3. Turn it on in the **setup wizard** (Logs step: "Also fetch this project's logs"), which sends the block
   below through the admin API on Activate or Edit setup. The token's name is then
   `NIGRANI_SUPABASE_TOKEN_<CLIENT_ID>` (capitals, `-` as `_`). Or add the block to the client in
   `config/clients.json` by hand:

```json
{ "client_id": "hotel", "key_sha256": "…", "rate_limit_per_sec": 2000,
  "supabase": { "project_ref": "abcdefghijklmnopqrst", "token_env": "NIGRANI_SUPABASE_TOKEN_HOTEL",
                "logs": ["api", "auth", "postgres"], "every_seconds": 60, "backfill_hours": 1 } }
```

`all` (or `puller` on its own) then starts one puller per such client.
- **Only needed fields:** each query names exactly the fields NigraniAI uses. Emails, IP addresses,
  countries and user agents are never fetched. Anything personal left in a message (an email in an Auth
  message, a value in a Postgres error) is masked as usual, and values in SQL become `?`.
- **Nothing missed:** a bookmark per kind of log is kept in `data/state/supabase-<client>.json`. It is saved
  only after Kafka has the lines, and each fetch re-reads the 2 minutes before it for lines Supabase records
  late. After a stop it catches up 24 hours per query. Supabase keeps 1 day of logs on Free and 7 on Pro, so
  a longer stop loses the oldest ones (the log says so).
- **Nothing doubled:** each line's id is made from Supabase's own id, so a line fetched twice is stored once.
- **Errors:** a refused token is logged once and retried every 15 minutes (the token is never logged). A
  rate limit waits for the time Supabase asks. Other errors are retried with a growing wait, up to 10 minutes.
- **Dropped lines:** routine Supabase housekeeping (checkpoints, Supabase's own roles connecting) is dropped.

## 7. Archive: logs older than 90 days

The writer moves logs older than 90 days out of ClickHouse once a day (a minute after it starts, then every
24 hours), into one compressed file per client per day:

```
data/archive/shopsmart/2026/08/2026-08-14_20261204T173832720Z.ndjson.gz   the logs, one JSON line each (NigraniAI Log Format)
data/archive/shopsmart/2026/08/2026-08-14_20261204T173832720Z.json        manifest: rows, sha256, status "done"
```

```bash
java -jar target/log-service.jar archive --dry-run          # which client-days would move
java -jar target/log-service.jar archive                    # move them now
java -jar target/log-service.jar archive --client shopsmart # one client only
```

**Nothing is lost or archived twice.** For each day the archiver saves the exact ids it is moving
(`nigrani.archive_batches`), writes them to a temporary file, reads the whole file back and counts it, renames
it, writes the manifest, and only then deletes exactly those ids from ClickHouse and checks they are gone. A
log that arrives late for an archived day stays in ClickHouse and goes into a second file for that day the next
night; files are never rewritten. If the process dies at any step, the next run removes a half-written file
(its rows are still in ClickHouse) or finishes a delete that was cut off. Tested by killing it at six points
during a 44,935-line run: every line ended up in exactly one file.

**Kept 400 days**, then the files are removed. `NIGRANI_ARCHIVE_KEEP_DAYS` can be raised but not set below 365:
the DPDP Rules require processing logs for one year.

**Searching the archive** without loading it back: ClickHouse reads the folder (read-only, mounted in
`docker-compose.yml`). In http://localhost:8123/play:

```sql
SELECT logged_at, service, level, message
FROM file('archive/shopsmart/2026/08/*.ndjson.gz', 'JSONEachRow')
WHERE message ILIKE '%refund%'
ORDER BY logged_at
```

Use `toDate(parseDateTime64BestEffort(logged_at))` to group by day. Without ClickHouse: `gzip -dc <file> | grep …`.

**Size:** ShopSmart's 44,935 lines are 4.6 MB archived (about 100 bytes a line), written in 4.5 s with 170 MB of
memory. The dashboard (with `LOG_STORE=clickhouse`) shows only the last 90 days; archived days are reached
with the query above.

**On a server:** the archiver also copies every finished file and its manifest to S3 when
`NIGRANI_ARCHIVE_S3_BUCKET` is set. Uploads are checked with MD5 and stored encrypted, and a failed copy is
retried on the next run. When a file passes 400 days, it is deleted from S3 first and then from this disk. See
[deploy/README.md](deploy/README.md) section 5 for the bucket, its lifecycle rule and the IAM policy.

## 8. Watching it: `/metrics` and the load test

`GET /metrics` shows the service's numbers in the Prometheus text format, which any monitoring tool reads (and a
person can too): requests and how long they took, lines accepted per client and table, refused, dropped (raw
database lines that are not activity) and masked, whether Kafka answers, rows the writer stored, replays it
skipped, failed writes (each is retried), lines still waiting in Kafka, and each Supabase puller's lines and
time since its last fetch. Labels are client ids, tables, formats and statuses, never anything from a log line.
It answers this machine only, unless `NIGRANI_METRICS_TOKEN` is set: then it needs that token as a Bearer token.
Run `all` (or `receiver` with the writer in the same process) to see the writer's numbers.

```bash
curl -s localhost:8095/metrics | grep -v '^#'
```

**Load test** (`tools/load_test.py`, standard library only): sends lines at a steady rate (one in ten is database
activity, one in twenty carries an email), retries 429 / 503 as a shipper would, then counts that run's rows in
ClickHouse and fails if any accepted line is missing or the rate didn't hold.

```bash
NIGRANI_KEY=<key> python3 tools/load_test.py --client <client_id> --rate 2000 --minutes 10
python3 tools/load_test.py --client <client_id> --cleanup <run id>       # remove that run's rows
```

Result on a laptop (Apple M-series, one Kafka broker, one ClickHouse, all in Docker; 21 Dec 2026): **1,200,000
lines at 2,000 a second for 10 minutes, all 1,200,000 stored, 0 lost, 0 retries**; POST /ingest (200 lines)
took 9 ms at the median, 24 ms at p95, 108 ms at p99; the writer kept up (4,280 lines waiting in Kafka when checked mid-run, all stored seconds after the last line).
Every one of the 60,000 emails was masked and every database statement stored without its values.

## 9. Settings (environment variables, all optional)

| Variable | Default | |
|---|---|---|
| `NIGRANI_KAFKA` | `localhost:9092` | Kafka bootstrap servers |
| `NIGRANI_TOPIC` | `nigrani.logs` | topic name |
| `NIGRANI_TOPIC_PARTITIONS` | `3` | partitions when the topic is first created |
| `NIGRANI_PORT` | `8095` | receiver HTTP port |
| `NIGRANI_CLIENTS` | `config/clients.json` | client keys and mappings |
| `NIGRANI_SINK` | `clickhouse` | `clickhouse`, or `file` for local NDJSON files |
| `NIGRANI_CLICKHOUSE_URL` | `http://localhost:8123` | ClickHouse HTTP address |
| `NIGRANI_CLICKHOUSE_USER` / `_PASSWORD` | `nigrani` / `nigrani-local` | ClickHouse login |
| `NIGRANI_OUT` | `data/out` | file sink folder; refused rows go to `data/dead-letter/` |
| `NIGRANI_ARCHIVE` | `daily` | `off` stops the writer's daily archive (the `archive` command still works) |
| `NIGRANI_ARCHIVE_DIR` | `data/archive` | where archive files go (ClickHouse reads `data/archive` for searches) |
| `NIGRANI_HOT_DAYS` | `90` | logs older than this move from ClickHouse to the archive |
| `NIGRANI_ARCHIVE_KEEP_DAYS` | `400` | archive files older than this are removed (at least 365) |
| `NIGRANI_STATE_DIR` | `data/state` | the Supabase pullers' bookmarks |
| `NIGRANI_SUPABASE_API` | `https://api.supabase.com` | Supabase Management API address |
| the client's `token_env` | | that client's Supabase access token (Logs: read only); or a file of that name in the secrets folder |
| `NIGRANI_SECRETS_DIR` | `secrets` next to `clients.json` | where token files are looked for when the variable is empty |
| `NIGRANI_ADMIN_TOKEN` | | turns on the admin API (32+ characters); without it, clients come only from `clients.json` at start-up |
| `NIGRANI_CLIENTS_CHECK_SECONDS` | `5` | how often hand edits of `clients.json` and mappings are looked for (0 = only at start-up) |
| `NIGRANI_ADMIN_HOST` / `_PORT` | `127.0.0.1` / `8096` | where the admin API listens; keep it off the public internet |
| `NIGRANI_METRICS_TOKEN` | | if set, `GET /metrics` needs it (Bearer); if not, only this machine can read it |
| `NIGRANI_KAFKA_SECURITY` | `PLAINTEXT` | `SASL_SSL` in production (also `SSL`, `SASL_PLAINTEXT`) |
| `NIGRANI_KAFKA_SASL_MECHANISM` | `SCRAM-SHA-512` | or `SCRAM-SHA-256`, `PLAIN` (the production compose uses PLAIN inside TLS) |
| `NIGRANI_KAFKA_USER` / `_PASSWORD` | | Kafka sign-in (needed with SASL) |
| `NIGRANI_KAFKA_CA` | | PEM file of the CA that signed Kafka's certificate (not needed for a public CA) |
| `NIGRANI_PRODUCTION` | | `1`: refuse to start with laptop settings (no Kafka TLS, ClickHouse password `nigrani-local` or under 16 characters, no metrics token) |
| `NIGRANI_ARCHIVE_S3_BUCKET` | | turns on the S3 copy of the archive |
| `NIGRANI_ARCHIVE_S3_REGION` | `ap-south-1` | the bucket's region |
| `NIGRANI_ARCHIVE_S3_PREFIX` | `nigrani-archive/` | folder in the bucket |
| `NIGRANI_ARCHIVE_S3_STORAGE_CLASS` | `STANDARD_IA` | S3 storage class |
| `NIGRANI_ARCHIVE_S3_ENDPOINT` | | only for an S3-compatible store that isn't AWS (path-style) |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | | the S3 user (put, get and delete on that prefix only); `AWS_SESSION_TOKEN` if temporary |

## 10. Code map

| File | Does |
|---|---|
| `Receiver.java` | HTTP: `POST /ingest`, `GET /health` (Javalin, virtual threads) |
| `IngestService.java` | parse body → map → validate → mask → send to Kafka, wait for Kafka's confirmation |
| `ClientRegistry.java` | API keys (SHA-256 only), rate limits, each client's mapping, switched-off clients |
| `ClientStore.java` | the live client list; adds and changes clients while running, writing files safely, and follows hand edits |
| `Pullers.java` | one Supabase puller per client, started and stopped as the client list changes |
| `Secrets.java` | reads Supabase tokens kept as files in the secrets folder |
| `AdminApi.java` | the admin API (add a client, new key, on/off, status) on its own port |
| `LogMapper.java` | client fields → NigraniAI fields, times, levels |
| `LogValidator.java` | checks a line, masks it, fills server fields, puts columns in table order |
| `DbValidator.java`, `DbLogFormat.java` | the same for database activity (`kind: "db"`, contract C9) |
| `SqlTemplate.java` | replaces every value in a SQL statement with `?`; the fingerprint |
| `PgAudit.java` | reads a pgAudit record into a database-activity line (schema changes too) |
| `ServerLogs.java` | `?format=…`: the request body (text or shipper JSON), times, statements → lines |
| `PostgresLog.java` | the PostgreSQL server log (text with any common prefix, or jsonlog) |
| `MySqlLogs.java` | MySQL / MariaDB audit (server_audit, Percona, Enterprise), error log, slow log |
| `shippers/` | Fluent Bit and Vector configs for database logs and app log files |
| `SupabaseLogs.java` | the Supabase logs API: the query for each kind of log, rows → lines |
| `SupabasePuller.java` | one client's Supabase logs every minute: bookmark, overlap, paging, retries |
| `PiiMasker.java` | finds and masks personal data (port of `dashboard/consent_service/pii_engine.py`) |
| `Writer.java` | Kafka → sink in batches; commits offsets only after the sink stored them |
| `Sink.java` | where rows go |
| `ClickHouseSink.java` | batch insert into ClickHouse (each row into its table), skips ids already stored, sets refused rows aside |
| `Archiver.java` | daily move of logs older than 90 days to `.ndjson.gz` files (both tables); removes files after 400 days and test lines after 1 day |
| `S3Copy.java` | the archive's copy in S3: signed uploads (Signature Version 4, no AWS library), MD5-checked and encrypted |
| `KafkaSecurity.java` | Kafka TLS and sign-in settings; the `NIGRANI_PRODUCTION` check |
| `Dockerfile`, `deploy/` | the log service image; the production compose file, `make-secrets.sh` and the runbook |
| `FileSink.java` | local NDJSON files (no Docker needed) |
| `clickhouse-schema.sql` | the ClickHouse tables (created on start) |
| `Topics.java` | creates the topic with its 7-day / 1 GB limit |
| `Check.java` | the `check` dry run |
| `Metrics.java` | the counters behind `GET /metrics` |
| `tools/load_test.py` | the load test (section 8) |

Tests: `mvn test` (124 tests: masking, mapping, validation, database activity, SQL templates, pgAudit, the
PostgreSQL, MySQL and MariaDB log readers, metrics, the Supabase puller against a fake logs API, keys, file sink, writer retries, ingest, the admin API, safe client-list changes, hand edits and pullers following the list,
Kafka sign-in settings and the production check, S3 signing against AWS's published example and a fake S3), and with ClickHouse running `NIGRANI_TEST_CLICKHOUSE=1 mvn test` (14 more against the real
ClickHouse: storing rows in both tables, clients kept apart, and the archive: old days moved, recent ones kept, late
lines, crashes, half-written files, removal after 400 days, test lines after 1 day). Add
`NIGRANI_TEST_S3_ENDPOINT`, `NIGRANI_TEST_S3_KEY` and `NIGRANI_TEST_S3_SECRET` for an S3-compatible store with a
bucket `nigrani-test` to also run the S3 copy end to end: copy, retry after an outage, and removal after the keep time.

## Not done yet

- **Supabase puller on a real project:** built and tested against a fake of the documented logs API; the
  first run with a real token still has to confirm the field names and time format.
- **S3 copy and production setup on real AWS:** built and tested locally ([deploy/README.md](deploy/README.md)
  section 7). The first real bucket and a server with at least 4 GB still need to be set up.
- **An OpenTelemetry Collector example** next to the Fluent Bit and Vector ones.
- **Shippers for cloud databases** that keep logs in the cloud's own log store (Amazon CloudWatch, Google
  Cloud Logging): today the shipper has to read the log file.
- **More than one Kafka broker:** production Kafka has TLS and a password ([deploy/](deploy/)), but it is a
  single broker. That is fine for the pilot. Three brokers are needed before many clients depend on it.
