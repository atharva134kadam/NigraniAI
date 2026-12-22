# C7 Page plan

**Owner:** Member 1 · **Used by:** Member 4 (every page, the wizard's "Pages and alerts" step, Edit setup)

The page plan says, for this client, what each dashboard page and detector can show, and when something is
missing, why and which setup step fixes it. Pages use it instead of failing or showing empty charts.

Example: [examples/page-plan.hotel.json](examples/page-plan.hotel.json).

**Checker:** `page_plan.check_page_plan(doc)` returns a list of problems (empty = valid). Tests:
`python dashboard/tests/test_page_plan.py`.

## The route

`GET /api/capabilities`, for any signed-in user. It names no tables, columns or connection settings: every
`text` is written in the client's own words.

- **How it's worked out:** `page_plan.build_plan()` turns facts about the client into the plan.
  `server.capability_facts()` collects those facts: whether the database can be read, the newest line of each
  log source, and the setup (people, consent and erasure columns, activity signals, retention rules, detectors).
- **Caching:** the result is kept for 5 minutes. `trigger` is `start` for the first plan after the service
  starts and `refresh` after that. `activate`, `edit` and `nightly` come with Edit setup and the nightly re-scan.
- **The nightly re-scan** (`schema_watch.py`) adds facts too. Each open change limits the pages it affects with
  the part `schema_change` (fix step `scan`). The plan worked out after a re-scan has the trigger `nightly`.
  Unavailable pages and the always-full ones stay as they are. See C8, "The nightly re-scan".
- **Children (DPDP s.9):** when the last scan marked children's data but the setup names no age column, the
  consent page is `limited` with the part `children` (fix step `consent`): the parent's consent check (R9) and
  the no-tracking check (R10) can't run without each person's age.
- **Which logs count:** NigraniAI's shared Supabase log tables have no client column, so they count only for a
  client whose `client.json` says `"logs": {"source": "guardrail_tables"}` (ShopSmart). A client using the log
  service (`log_service`) counts only its own lines in ClickHouse. Until those arrive, `app_logs` is `waiting`
  and `db_activity` is `off`.
- **A detector's `on`** means it has the data it needs. Whether the admin switched it off is still in the
  breach settings.

## The reply

```json
{
  "version": 1,
  "computed_at": "2026-12-06T10:00:00Z",
  "trigger": "start | refresh | activate | edit | nightly",
  "sources":   [ { "id", "state", "text" } ],                  each source once
  "pages":     [ { "id", "state", "missing": [], "off": [] } ], each page once
  "detectors": [ { "id", "on", "missing": [] } ]               each detector once
}
```

### sources[]

| `id` | What |
|---|---|
| `database` | The client's database, through the connectors |
| `app_logs` | The client's app logs, through the log service |
| `db_logs` | The database's own logs (Supabase API, Auth and Postgres logs; PostgreSQL / MySQL server logs) |
| `db_activity` | Who read or changed which table (pgAudit, MySQL audit log) |

`state` is one of `connected`, `waiting` (set up, no lines yet), `off` (not set up) or `error`. `text`
says it in a sentence: `Supabase API and sign-in logs, last line 1 minute ago`.

### pages[]

Page ids are the dashboard's views: `dashboard`, `telemetry`, `consent`, `datamap`, `retention`, `breach`,
`anomaly`, `ai`, `iam`, `usage`, `readiness`, `evidence`, `account`.

| `state` | Meaning | Must have |
|---|---|---|
| `full` | Everything it needs is there | empty `missing` and `off` |
| `limited` | Works, with named parts switched off | `off` not empty, `missing` empty |
| `unavailable` | Shows one card: what is missing and the step that adds it | `missing` not empty |

`iam`, `usage` and `account` are always `full`: they read NigraniAI's own data.

- **`missing[]` item:** `{"need", "text", "fix_step"}`. The `need` values are `database`, `people`,
  `consent_mapping`, `erasure_columns`, `retention_rules`, `app_logs`, `db_logs`, `db_activity`,
  `history` (not enough log history yet) and `event_mapping`.
- **`off[]` item:** `{"part", "text", "fix_step"}`, where `part` is a short id the page uses to hide that part
  (`erasure_tracking`, `who_reads`, `children`, `schema_change`).
- **`fix_step`:** the wizard / Edit setup step to send the admin to: `company`, `connect`, `scan`, `people`,
  `links`, `consent`, `retention`, `logs` or `pages`.

### detectors[]

One entry each for `D1`–`D7` and `ML` (the anomaly model), then the industry template's own checks, `T1`,
`T2` ... (for example Hospitality's "Bulk read of guest ID records"). `on: true` has an empty `missing`.
`on: false` lists what is missing, in the same shape as a page's `missing[]`.

**Template checks.** A template's `extra_detectors` (see `templates/schema.json`) join the starting breach
rules at setup and are locked by the DPDP baseline like D1–D7. A check with a `table_pattern` watches the
client's matching tables, as database logs name them (`schema.table` and bare); it is left out when no table
matches. A check on an event works like D5 and D7: the template declares the event, and the admin gives its
name in the wizard's Pages and alerts step.

**Detectors that watch the client's own events.** D5 ("a staff member opened the full list of people at once")
and D7 ("an erasure or retention job failed") look for an event that every client names differently in its
logs. In the breach rules such a detector carries `"event": "<event id>"`, and its one `event equals`
condition holds the client's name for it (ShopSmart: `CUSTOMER_LIST_VIEWED`). The events are described in the
breach rules' top-level `events` map, `{"list_viewed": {"text": "...", "example": "CUSTOMER_LIST_VIEWED"}}`.

- **Named in setup.** The wizard reads `GET /api/setup/events` (each event's text, an example name, the
  detectors that need it, and the name in the draft so far) and saves the names in the draft as
  `"events": {"list_viewed": "PATIENT_LIST_OPENED"}`. Names may hold letters, digits, spaces and `: . + - _`,
  at most 64 characters.
- **Not named.** The condition is left empty. The detector isn't run, and the plan shows it off with
  `{"need": "event_mapping", "text": "Needs the name your logs use for: <event text>", "fix_step": "pages"}`.
- **Locked after activation.** The DPDP baseline fixes every detector's conditions, so a name is changed
  through Edit setup, not in the Breach page's detector editor.

## What Member 4 builds against it

- **Nav:** a small marker on `limited` and `unavailable` pages.
- **Unavailable page:** shows only the explanation card with a button to `fix_step`.
- **Limited page:** shows one banner listing `off[]`, and hides each part by its `part` id.
- **Dashboard:** shows cards only for `full` and `limited` pages.
- **Breach Response:** lists the detectors that are off, with the reason.

**Built** in `dashboard/frontend/pageplan.js`: it reads the plan after sign-in and every 5 minutes, and `show()`
calls `PagePlan.apply(view)` before a page loads, so an unavailable page makes no requests. A page marks a part it
can switch off with `data-pp-part="<part>"`, and `style.css` hides it under `.pp-off-<part>` (Retention:
`erasure_tracking`, `inactivity`). Dashboard cards carry `data-pp-page="<page>"`. If the plan can't be read,
every page is treated as `full`. Until the Edit setup page exists, the card and banner name the setup step in
words rather than linking to it.

The route is live; the example file is still a handy fixture for tests.
