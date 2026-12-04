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

Logins (this computer only; the ports are not reachable from the network):

| Login | Password | Rights |
|---|---|---|
| `nigrani_reader` | `reader_secret` | SELECT only: what NigraniAI should be given |
| `nigrani_admin` | `admin_secret` | owner: for loading data, and for checking that `test()` flags it |

Connector tests, from `dashboard/` (`pip install -r requirements.txt` first):

```bash
python -m unittest connectors.test_connectors -v                        # no database needed
CONNECTOR_TEST_DB=1 python -m unittest connectors.test_connectors -v    # also against these two databases
```

`docker compose -p clinic down -v` removes the databases.
