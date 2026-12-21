# C8 Connector calls v2

**Owner:** Member 2 · **Used by:** Member 1 (retention, erasure, data map, people lookup, the wizard's dry run)

C4 gave every connector the same basic calls: `test`, `schema`, `foreign_keys`, `primary_key`, `count` and
`select`. C8 adds four calls for big tables and for people reached through other tables:

- `estimate`: about how many rows a table has, without counting them.
- `page`: reads a table page by page in key order.
- `linked`: the rows that belong to given people, following a C6 link path.
- `count_linked`: how many such rows each person has.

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
