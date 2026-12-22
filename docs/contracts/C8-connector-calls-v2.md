# C8 Connector calls v2

**Owner:** Member 2 · **Used by:** Member 1 (retention, erasure, data map, people lookup, the wizard's dry run)

C4 gave every connector the same basic calls: `test`, `schema`, `foreign_keys`, `primary_key`, `count` and
`select`. C8 adds four calls for big tables and for people reached through other tables:

- `estimate`: about how many rows a table has, without counting them.
- `page`: reads a table page by page in key order.
- `linked`: the rows that belong to given people, following a C6 link path.
- `count_linked`: how many such rows each person has.

It also fixes the shape of the scan result the wizard gets (see "The scan result").

They work the same on Supabase, PostgreSQL and MySQL. None of them can write, and none takes a table or column
name that isn't checked against the database first.

**Example:** [examples/connector-calls.clinic.json](examples/connector-calls.clinic.json), with real calls and
answers from the clinic test database.

**Checker:** the connector tests. `test_the_contract_examples` runs every call in the example file on
PostgreSQL and MySQL and expects its answer. Run them from `dashboard/`:

```bash
python -m unittest connectors.test_connector_calls -v                         # no database needed
CONNECTOR_TEST_DB=1 python -m unittest connectors.test_connector_calls -v     # also on the clinic databases
```

## The limits (every call)

- **Time:** no statement runs longer than 20 seconds. The database stops it, and the call raises `ConnectorError`.
- **Connections:** never more than 4 per connector. Extra requests wait their turn for up to 30 s.
- **Rows:** `limit` defaults to 1,000 and is capped at 100,000. Supabase also stops a single request at its own
  max-rows (1,000 by default).
- **Names:** every table and column is checked against the database's catalogue, then quoted. Every value is
  sent as a parameter, never as SQL.

## estimate(table)

```python
db.estimate("visit_events")      # {"rows": 1000000, "exact": False}
db.estimate("patients")          # {"rows": 300, "exact": True}
```

The answer comes from the database's own statistics. If the statistics say the table has fewer than 100,000
rows, or have nothing yet, the table is counted exactly instead and `exact` is `true`.

- **PostgreSQL:** reads `pg_class.reltuples`.
- **MySQL:** reads `information_schema.TABLES.TABLE_ROWS`.
- **Supabase:** PostgREST's `count=estimated`.

Use it for sizes shown on pages and for deciding how to scan. Use `count` when the number must be exact, for
example "rows still to erase".

## page(table, columns="*", where=None, after=None, limit=1000)

```python
p = db.page("appointments", ["id", "patient_id"], None, None, 1000)
# {"rows": [...], "next": {"after": [1000]}}
p = db.page("appointments", ["id", "patient_id"], None, p["next"], 1000)
# ... until "next" is None
```

- **Order:** rows come in primary-key order.
- **Cursor:** each page starts after the last key seen. The cursor `next` is opaque: pass it back unchanged as
  `after`. It is `None` when there are no more rows.
- **Speed:** page 1,000 is as fast as page 1. On the 1-million-row test table, a page of 1,000 rows near the
  end takes about 4 ms by key and about 80 ms by offset. Reading every id, 10,000 at a time, takes 1.2 s.
- **No row skipped or repeated:** even while rows are being added. Offsets skip rows when rows are added in
  front.
- **Composite primary keys** work. `(a, b) > (x, y)` is asked as plain filters, so Supabase needs nothing special.
- **No primary key:** the call falls back to offsets, and the cursor is `{"offset": n}`.
- **Filters:** `where` is a C4 filter.
- **Columns:** `columns` lists the columns to return. The key columns are read too, but only the columns asked
  for come back.
- `connectors.compat.page_all()` reads a whole table with this. Every server read of "all rows" goes through it.

## linked(path, persons, columns="*", where=None, limit=1000)

```python
path = [{"table": "prescriptions", "column": "appointment_id", "to": "appointments.id"},
        {"table": "appointments",  "column": "patient_id",     "to": "patients.id"}]
db.linked(path, [5, 6], ["id", "medicine"])
# [{"id": 109, "medicine": "Atorvastatin", "_person": 6}, {"id": 129, "medicine": "Paracetamol", "_person": 5}]
```

- **Rows returned:** the rows of the path's first table that lead to one of `persons`. Each row gets
  `_person`, the person key it reached, exactly as the caller gave it (`"5"` comes back as `"5"`).
- **Paths:**
  - `path` is a C6 path of 1 to 4 hops. It is accepted in the file form (`"to": "table.column"`, including
    `schema.table.column`) or as `client_config` reads it (`to_table`, `to_column`).
  - Each hop must start at the table where the one before ended.
- **People:** `persons` is at most 1,000 keys, each a string or a number.
- **Filters:** `where` filters the first table only.
- **Order:** rows come in the first table's primary-key order.
- **A row linked to two people** comes back once for each.
- **Names:** a table with its own `_person` column is refused, and so is asking for `_person` as a column.
- **How it runs:**
  - **PostgreSQL / MySQL:** one statement, `FROM t0 JOIN t1 … WHERE t_last.column IN (…)`.
  - **Supabase:** hop by hop from the people back to the first table, 500 keys per request, each request
    paged by key. Both ways give the same rows; the tests compare them.

## count_linked(path, persons, where=None)

```python
db.count_linked(path, [5, 6, 999])      # {"5": 1, "6": 1, "999": 0}
```

- Returns how many rows of the first table belong to each person.
- The answer is keyed by `str(person key)`. Every person asked about is in it, with 0 when nothing links to them.
- **PostgreSQL / MySQL:** one `GROUP BY` statement.
- On the 1-million-row table, counts for 300 people take about 70 ms.

## The ends_with filter

`["phone", "ends_with", "9876543210"]` matches text ending with the value. The people lookup uses it to find a
phone number written as `+91 98765 43210`, `09876543210` and so on.

- Allowed in any `where`, on every database:
  - **PostgreSQL:** `CAST(col AS TEXT) LIKE '%…'`.
  - **MySQL:** `CAST(col AS CHAR) LIKE '%…'`.
  - **Supabase:** `like.*…`.
- The value must be non-empty text without `%`, `_`, `*` or a backslash. Nothing needs escaping, so it means the
  same everywhere.

## Supabase: a read-only database login

Supabase's API keys can't be limited to reading. So the wizard recommends a database login instead: the
`nigrani_reader` role, which can only read, connected through Supabase's session pooler
(`postgresql://nigrani_reader.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`).

- **Settings:** `DB_KIND=supabase` plus `DB_URL` selects it (`connectors/supabase_db.py`). `SUPABASE_URL` plus
  `SUPABASE_SERVICE_KEY` still selects the API, as before.
- **Same calls:** it is the PostgreSQL connector, so every call above works the same, and read-only is proven by
  `test()`.
- **TLS** is required for Supabase's hosts (`sslmode=require` is added).
- **Port 6543** (the transaction pooler) is refused. It can't keep the session's read-only setting.
- **Supabase's own roles** (`postgres`, `service_role`, …) are reported as not read-only.
- **Hidden rows:** `test()` also reports tables whose rows this login can't see, in `tables_blocked`. The causes
  are:
  - `no_select`: the table was made after the GRANT;
  - `hidden`: row-level security is on, and no policy applies to this login;
  - `filtered`: a policy applies but hides every row, such as `auth.uid() = id`.
- **The fix:** `fix_sql` is the SQL for the client's admin. It holds a GRANT, or a `FOR SELECT TO nigrani_reader
  USING (true)` policy for each table. Only this login gains read access; nobody else's access changes. The
  wizard shows it on Connect database.
- **Tests:** `connectors/test_supabase_db.py`, against `test-apps/clinic/supabase_like.sql`, a PostgreSQL with
  each case.

## The scan result

The wizard's scan (step 3, `POST /api/setup/discover`) and the nightly re-scan use these calls to judge each
column on three things:
- its name;
- its type;
- a sample of up to 200 values, read with one `select(table, "*", limit=200)` per table.

The values are checked in memory with the data map's validators and then dropped. These are the validators:
- the Aadhaar Verhoeff check;
- the PAN holder letter;
- the Indian mobile format;
- the email format;
- the card Luhn check;
- the GSTIN check character;
- the age and gender checks.

Only counts and evidence text are kept. Code: `dashboard/consent_service/db_scan.py`. Send `"sample": false`
to judge by names only.

```json
{
  "tables": [{"name": "patients", "columns": [...], "personal": true, "about_people": true,
              "rows": 300, "rows_exact": true, "sampled": 200}],
  "personal_columns": [
    {"table": "patients", "column": "aadhaar_number", "kind": "government_id", "label": "Aadhaar number",
     "category": "government_id", "confidence": 95, "verdict": "confirmed", "sampled": 200,
     "evidence": ["80% of 200 sampled values match: aadhaar number (Verhoeff check)"]},
    {"table": "patients", "column": "date_of_birth", "kind": "birth_date", "category": "children", ...},
    {"table": "patients", "column": "consented_at", "kind": "consent", "confidence": 80}
  ],
  "not_personal": [{"table": "rooms", "column": "name", "why": "a name in a table that isn't about people (rooms, products): not a person's name"}],
  "foreign_keys": [...],
  "principal_candidates": [{"table": "patients", "score": 14.5,
                            "reason": "Has email, phone, a sign-in link, an ID number and names; 5 other tables point to it"}],
  "scan": {"version": 2, "values_sampled": true, "sample_size": 200, "tables_unreadable": []}
}
```

**`category`** uses the C6 categories, so the wizard can store it as it is:

| Category | What goes in it |
|---|---|
| `name` | People's names |
| `contact` | Email, phone, address, PIN code |
| `government_id` | Aadhaar, PAN, passport, voter ID |
| `financial` | Card, bank account, UPI, IFSC, GSTIN |
| `health` | Health data |
| `children` | A parent's or guardian's details, or a birth date or age column where a sampled person is under 18 |
| `location` | IP address, coordinates |
| `free_text` | Notes, comments, reasons |
| `other` | Birth date, age, gender |

**Tables come in three kinds:**
- **About people:** an email, phone, ID number, birth date or gender was found in it, or its name says people
  (`patients`, `guests`, `staff`).
- **Linked:** it points at a person, directly or through other tables (bookings → guests).
- **Neither:** rooms, products, amenities.

**What the table kind changes:**
- A bare `name` column counts as a person's name only in a table about people.
- A name column with a person word in it (`reviewer_name`, `ship_full_name`) also counts in a linked table.
- Free text counts only in tables about people or linked to them.
- Text in a medical table linked to a person (`lab_results`, `prescriptions`) is health data.

**The people ranking** puts the likely main people table first:

| Signal | Points |
|---|---|
| An email column | 3 |
| A phone column | 3 |
| A sign-in link | 4 |
| An ID number | 1 |
| Names | 1 |
| Each table pointing at it | 0.5, up to 6 tables |

A sign-in link is one of these:
- an `auth_user_id` column;
- a `user_id` pointing at it;
- a login or session table pointing at it;
- a password column.

**Never in the result:** any sampled value. The tests check that no sampled value reaches the result or the
saved `discover.json`.

**Tests:** `consent_service/test_db_scan.py` (no database needed), and the live checks in
`tests/test_setup_api.py` (`SETUP_TEST_DB=1`).

**Measured, read-only:**
- clinic PostgreSQL, 9 tables (one has 1M rows): 0.7 s;
- clinic MySQL: 0.45 s;
- ShopSmart's Supabase, 17 tables through the API: 5.4 s.

## The nightly re-scan

**Code:** `dashboard/consent_service/schema_watch.py`. It runs the same scan every night, after 2:00 India
time, and compares it with two things:
- **The entity map:** every table and column the setup reads, and what each is for (people, consent, erasure,
  link paths, sessions, activity, personal data).
- **The baseline:** the last scan the root user confirmed. The first scan becomes the baseline.

A server that was off at 2:00 runs the scan when it starts. Settings: `NIGRANI_RESCAN=0` switches it off, and
`NIGRANI_RESCAN_HOUR` changes the hour.

**The change report** (`GET /api/setup/rescan`, root user):

| Change | Severity | Pages limited | Dealt with by |
|---|---|---|---|
| `missing_column`, `renamed_column`: a column the setup reads is gone (the report guesses the new name) | high | the pages that read it | Edit setup: change the setup, then apply |
| `missing_table`, `renamed_table`: a table the setup reads is gone | high | the pages that read it | Edit setup |
| `new_personal`: a personal column the setup doesn't list | medium | Data map | Confirm |
| `dropped_table`: a table that held personal data is gone | medium | Data map | Confirm |
| `new_table`: a table with personal columns appeared | medium | Data map | Confirm |
| `dropped_table`, `new_table` with no personal data | low | none | Confirm |

**Pages:**
- People columns limit the Consent and Retention pages.
- Consent columns limit Consent.
- Erasure columns, link paths, sessions and activity times limit Retention.
- The personal data list limits the Data map.

Each open change limits its pages (C7 part `schema_change`), and each page's banner opens Edit setup at Scan
review.

**What the root user does:**
- **Confirm** (`POST /api/setup/rescan/confirm`, `{"all": true}` or `{"ids": [...]}`). Once nothing that can
  be confirmed is left, the latest scan becomes the new baseline.
- **Fix in Edit setup.** A change to something the setup reads can't be confirmed away. It goes when an
  applied edit stops reading the old name.
- **Scan now** (`POST /api/setup/rescan`).

**Stored** in `data/setup/rescan/`:
- `latest.json` and `baseline.json`: table names, column names and categories only;
- `confirmed.json`;
- `history.jsonl`: one line per run, the last 60.

No value is stored. Each run is written to the audit log.

**Tests:** `consent_service/test_schema_watch.py`.

**Measured:** ShopSmart's Supabase, 17 tables, 5.4 s per run.

## What is not in C8

- **Writes of any kind.** NigraniAI checks that erasures happened. It never makes them.
- **Joins the client didn't describe.** `linked` follows only the path it is given (from the entity map, or
  suggested by the wizard and confirmed by the admin).
- **Arbitrary SQL.**

## Test databases

`test-apps/clinic` contains the following:
- PostgreSQL and MySQL databases with the same seeded data.
- `big_table.sql`, which adds `visit_events`: 1,000,000 rows on PostgreSQL, for the speed checks.

The Supabase side was checked read-only against ShopSmart's project:
- every table paged by key gave the same rows as offsets;
- the estimates matched the counts;
- a two-hop path (order line → order → customer) matched a count done by hand.
