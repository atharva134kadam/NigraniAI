# The NigraniAI Log Format

This is the shape every log line has once it is inside NigraniAI. It matches the columns of the
`guardrail.activity_logs` table that the dashboard reads. Client apps don't have to send this shape: they
send their own logs to the log service, and a per-client **log mapping** translates them
(see [log-service/README.md](../log-service/README.md#3-connect-a-client-the-log-mapping)).

Database activity (who read or changed which table) has its own shape and table, `database_logs`: see
[contract C9](contracts/C9-database-activity.md). A mapped line with `kind: "db"` goes there.

## Fields a client sends (after mapping)

| Field | Type | Required | Meaning |
|---|---|---|---|
| `logged_at` | time | **yes** | When it happened. ISO-8601 (`2026-11-25T05:43:25.516Z`), `2026-11-25 05:43:25,516`, epoch seconds or epoch milliseconds. Times without a zone use the mapping's `timezone`. |
| `service` | text, 1-100 chars | **yes** | The app or microservice that wrote it, e.g. `customer-service`. |
| `level` | `INFO` · `WARN` · `ERROR` | **yes** | `warning`, `fatal`, `debug` and similar are translated automatically. |
| `kind` | `request` · `business` · `system` · `error` · `privacy` · `security` | **yes** | What sort of event it is. |
| `message` | text | **yes** | The log message. Cut at 8,192 characters (`details.message_truncated` is then set). |
| `event` | text | | A short event name, e.g. `order_placed`, `retention_sweep_failed`. |
| `trace_id` | text | | Request / trace id. |
| `http_method`, `route`, `http_status`, `duration_ms` | text, text, 100-599, ≥ 0 | | For request logs. |
| `actor_type` | `customer` · `system` · `anonymous` · `staff` | | Who acted. Map your own words (e.g. `patient`) with `value_map`. |
| `actor_ref` | text | | A reference to that actor (an internal id, never a name or email). |
| `data_category`, `purpose`, `consent_status` | text | | What personal data was used, why, and the consent state. |
| `severity` | `info` · `low` · `medium` · `high` · `critical` | | Default from level: INFO → info, WARN → low, ERROR → medium. |
| `risk_indicators` | list of text | | Tags such as `bulk_export`. |
| `is_demo`, `scenario` | true/false, text | | Marks generated demo traffic. |
| `source_file`, `line_no` | text, ≥ 0 | | Where the line came from. Default `log-service`, `0`. |
| `details` | JSON object | | Anything else. Fields the mapping doesn't know are kept here, so nothing is lost. |

## Fields the log service fills

| Field | Value |
|---|---|
| `id` | `ls-` + a time-ordered UUIDv7, made when the line is accepted. A client's own `id` is kept as `details.client_log_id`. |
| `source` | Where the line came from: `app`, a database audit or server log, a Supabase log, `import` or `test` ([C9](contracts/C9-database-activity.md#2-source-where-a-line-came-from)). Set from how the line arrived; a client's own `source` is kept as `details.client_source`. |
| `ingested_at` | When the log service accepted the line. |
| `pii_masked`, `masked_pii_types` | Whether personal data was found and masked, and which kinds. When it was, `risk_indicators` also gets `pii_pattern_masked`. |
| `processing_status` | `pending` (the dashboard's analysis picks it up from there). |

## Personal data is masked before anything is stored

Before a line goes to Kafka, the log service replaces personal data in `message`, `route`, `actor_ref`,
`scenario` and every text value inside `details`:

| Found | Replaced with | Checked by |
|---|---|---|
| Email address | `[EMAIL]` | format (test domains like example.com are left alone) |
| Indian mobile number | `[PHONE]` | 10 digits starting 6-9, optional +91 |
| Payment card | `[CARD]` | 13-19 digits passing the Luhn check |
| Aadhaar | `[AADHAAR]` | 12 digits passing the Verhoeff check |
| PAN | `[PAN]` | format with a valid holder type |
| GSTIN | `[GSTIN]` | check character |
| IFSC | `[IFSC]` | format |
| UPI id | `[UPI]` | name@bank handle |
| Access token (JWT) | `[JWT]` | format |
| Public IP address | `[IP]` | private and reserved ranges are left alone |

Numbers that only look like personal data are left alone: epoch-millisecond timestamps, numbers right after
a label such as `timestamp=`, `took`, `orderId:`, UUIDs, hashes and other ids.

## Example

A ShopSmart service logs:

```json
{"@timestamp":"2026-11-25T05:43:25.516+00:00","log.level":"warn","service.name":"customer-service",
 "event.category":"error","event.action":"retention_sweep_failed","message":"sweep failed for asha.patil@gmail.com",
 "log.file":"customer-service.log","log.line":2828,"labels":{"error":"InvalidDataAccessResourceUsageException"}}
```

and NigraniAI stores:

```json
{"id":"ls-019ae5…","logged_at":"2026-11-25T05:43:25.516Z","ingested_at":"2026-12-03T18:20:26.106Z",
 "service":"customer-service","level":"WARN","kind":"error","event":"retention_sweep_failed", "…": "…",
 "severity":"low","risk_indicators":[],"is_demo":false,"pii_masked":true,"masked_pii_types":["email"],
 "message":"sweep failed for [EMAIL]","details":{"error":"InvalidDataAccessResourceUsageException"},
 "source_file":"customer-service.log","line_no":2828,"processing_status":"pending"}
```
