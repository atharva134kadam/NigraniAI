# Clinic test databases

A made-up clinic (patients, appointments, prescriptions, lab results, invoices) in PostgreSQL and MySQL,
for testing the database connectors in `dashboard/connectors/`. All data is fake (`seed.py`, fixed seed);
the names differ from ShopSmart's on purpose.

```bash
cd test-apps/clinic
docker compose -p clinic up -d                       # Postgres on 127.0.0.1:54320, MySQL on 127.0.0.1:33061
python3 seed.py                                      # writes seed_data.sql (git-ignored)
docker exec -i clinic-postgres-1 psql -q -U nigrani_admin -d clinic < seed_data.sql
docker exec -i clinic-mysql-1 mysql -unigrani_admin -padmin_secret clinic < seed_data.sql
```

For the speed checks, add one table of 1 million rows to PostgreSQL. It takes about 15 seconds; contract C8
uses it:

```bash
docker exec -i clinic-postgres-1 psql -q -U nigrani_admin -d clinic < big_table.sql
```

`supabase_like.sql` makes a PostgreSQL behave like a Supabase project, with row-level security and five tables
covering each case the Supabase login's Test must tell apart. It is for `connectors/test_supabase_db.py`:

```bash
docker run -d --name sbsim -p 127.0.0.1:54330:5432 -e POSTGRES_PASSWORD=admin_secret postgres:16
docker exec -i sbsim psql -q -U postgres -d postgres < supabase_like.sql
SUPABASE_SIM_URL=postgresql://nigrani_reader:reader_secret@127.0.0.1:54330/postgres \
SUPABASE_SIM_ADMIN_URL=postgresql://postgres:admin_secret@127.0.0.1:54330/postgres \
  python -m unittest connectors.test_supabase_db -v        # from dashboard/
```

Logins (this computer only; the ports are not reachable from the network):

| Login | Password | Rights |
|---|---|---|
| `nigrani_reader` | `reader_secret` | SELECT only: what NigraniAI should be given |
| `nigrani_admin` | `admin_secret` | owner: for loading data, and for checking that `test()` flags it |

Connector tests, from `dashboard/` (`pip install -r requirements.txt` first):

```bash
python -m unittest connectors.test_connectors -v                        # no database needed
CONNECTOR_TEST_DB=1 python -m unittest connectors.test_connectors -v    # also against these two databases
CONNECTOR_TEST_DB=1 python -m unittest connectors.test_connector_calls -v   # contract C8 calls (+ big table if loaded)
```

`docker compose -p clinic down -v` removes the databases.
