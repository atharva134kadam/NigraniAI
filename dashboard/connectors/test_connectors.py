"""Tests for the database connectors. Run from dashboard/:

    python -m unittest connectors.test_connectors -v

The first group needs nothing running. The live group runs when CONNECTOR_TEST_DB=1, against the clinic
databases from test-apps/clinic (docker compose up -d, then load seed_data.sql; see that folder).
"""

import datetime as dt
import decimal
import json
import os
import threading
import unittest
import uuid
from urllib.parse import urlparse

from connectors import from_settings
from connectors.base import FALSE, ConnectorError, json_value, simplify_where, validate_where
from connectors.compat import _legacy_filters_to_c4, _split_list, page_all
from connectors.mysql import grant_privileges, grant_roles, writes_in_grants
from connectors.supabase import SupabaseConnector

PG_READER = os.getenv("CLINIC_PG_URL", "postgresql://nigrani_reader:reader_secret@127.0.0.1:54320/clinic")
PG_ADMIN = os.getenv("CLINIC_PG_ADMIN_URL", "postgresql://nigrani_admin:admin_secret@127.0.0.1:54320/clinic")
MY_READER = os.getenv("CLINIC_MYSQL_URL", "mysql://nigrani_reader:reader_secret@127.0.0.1:33061/clinic")
MY_ADMIN = os.getenv("CLINIC_MYSQL_ADMIN_URL", "mysql://nigrani_admin:admin_secret@127.0.0.1:33061/clinic")
MY_ROOT_PASSWORD = os.getenv("CLINIC_MYSQL_ROOT_PASSWORD", "root_secret")


class Filters(unittest.TestCase):
    def test_same_meaning_everywhere(self):
        self.assertEqual(simplify_where([["a", "eq", None], ["b", "neq", None]]),
                         [["a", "is_null", None], ["b", "not_null", None]])
        self.assertIs(simplify_where([["a", "eq", 1], ["b", "in", []]]), FALSE, "an empty in matches nothing")
        self.assertEqual(simplify_where([{"any": [["b", "in", []], ["c", "eq", 2]]}]), [{"any": [["c", "eq", 2]]}])
        self.assertIs(simplify_where([{"any": [["b", "in", []]]}]), FALSE)
        self.assertEqual(simplify_where(None), [])

    def test_bad_where_is_refused(self):
        for bad in ["x", [["a", "like", "x"]], [["a", "gt", None]], [["a", "in", "x"]], [{"all": []}], [{"any": []}], [["a", "eq"]]]:
            with self.assertRaises(ConnectorError, msg=repr(bad)):
                validate_where(bad)

    def test_values_are_json_ready(self):
        row = {"d": decimal.Decimal("2707.90"), "i": decimal.Decimal("12"), "t": dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc),
               "day": dt.date(2026, 1, 2), "u": uuid.UUID(int=1), "b": b"\x01\xff", "j": {"k": [decimal.Decimal("1.5")]}}
        out = {k: json_value(v) for k, v in row.items()}
        self.assertEqual(out["d"], 2707.9)
        self.assertEqual(out["i"], 12)
        self.assertEqual(out["t"], "2026-01-02T03:04:05+00:00")
        self.assertEqual(out["day"], "2026-01-02")
        self.assertEqual(out["b"], "\\x01ff")
        self.assertEqual(out["j"], {"k": [1.5]})
        json.dumps(out)


class Legacy(unittest.TestCase):
    def test_postgrest_filters(self):
        self.assertEqual(_legacy_filters_to_c4([("or", "(deletion_requested_at.not.is.null,erased_at.not.is.null)")]),
                         [{"any": [["deletion_requested_at", "not_null", None], ["erased_at", "not_null", None]]}])
        self.assertEqual(_legacy_filters_to_c4([("customer_id", "in.(1,2,3)"), ("age", "gte.18")]),
                         [["customer_id", "in", ["1", "2", "3"]], ["age", "gte", "18"]])

    def test_quoted_values_keep_commas_and_dots(self):
        self.assertEqual(_split_list('"a,b",c,"d.e"'), ["a,b", "c", "d.e"])
        self.assertEqual(_legacy_filters_to_c4([("name", 'in.("Rao, K","Iyer")')]), [["name", "in", ["Rao, K", "Iyer"]]])
        self.assertEqual(_legacy_filters_to_c4([("or", '(city.eq."Pune, MH",city.eq.Mumbai)')]),
                         [{"any": [["city", "eq", "Pune, MH"], ["city", "eq", "Mumbai"]]}])
        with self.assertRaises(ConnectorError):
            _split_list('"open')


class MySQLGrants(unittest.TestCase):
    def test_reading_grants(self):
        self.assertEqual(grant_privileges("GRANT SELECT ON `clinic`.* TO `nigrani_reader`@`%`"), ["SELECT"])
        self.assertEqual(grant_privileges("GRANT SELECT (`id`, `name`), INSERT ON `db`.`t` TO `u`@`%`"), ["SELECT", "INSERT"])
        self.assertEqual(writes_in_grants(["GRANT USAGE ON *.* TO `u`@`%`", "GRANT SELECT ON `index_db`.* TO `u`@`%`"]), [],
                         "a database named index_db is not an INDEX privilege")
        self.assertEqual(writes_in_grants(["GRANT ALL PRIVILEGES ON `clinic`.* TO `u`@`%`"]), ["ALL PRIVILEGES"])
        self.assertEqual(writes_in_grants(["GRANT SELECT ON `c`.* TO `u`@`%` WITH GRANT OPTION"]), ["GRANT OPTION"])
        self.assertEqual(writes_in_grants(["GRANT BACKUP_ADMIN ON *.* TO `u`@`%`"]), ["BACKUP_ADMIN"])

    def test_roles_are_followed(self):
        self.assertEqual(grant_roles("GRANT `writer`@`%`,`r2`@`localhost` TO `u`@`%`"), [("writer", "%"), ("r2", "localhost")])
        self.assertEqual(grant_roles("GRANT SELECT ON `c`.* TO `u`@`%`"), [])


class SupabaseOffline(unittest.TestCase):
    def setUp(self):
        self.c = SupabaseConnector("https://example.supabase.co", "key")
        self.c._openapi_cache = {"definitions": {"patients": {"required": ["id"], "properties": {
            "id": {"type": "integer", "description": "Note:\nThis is a Primary Key.<pk/>"},
            "city": {"type": "string"}, "erased_at": {"type": "string", "format": "timestamp with time zone"}}}}}
        self.sent = []
        self.c._request = lambda path, params=None, headers=None: (self.sent.append(params) or [], {})

    def test_filters_and_paging_order(self):
        self.assertEqual(self.c.primary_key("patients"), ["id"])
        self.c.select("patients", ["id"], where=[["erased_at", "eq", None], {"any": [["city", "eq", "Pune, MH"], ["id", "in", []]]}], order="id")
        self.assertIn(("erased_at", "is.null"), self.sent[0])
        self.assertIn(("or", '(city.eq."Pune, MH")'), self.sent[0])
        self.assertIn(("order", "id.asc"), self.sent[0])

    def test_nothing_to_ask_for(self):
        self.assertEqual(self.c.select("patients", where=[["id", "in", []]]), [])
        self.assertEqual(self.c.count("patients", where=[["id", "in", []]]), 0)
        self.assertEqual(self.sent, [], "answered without a request")

    def test_unknown_names_are_refused(self):
        with self.assertRaises(ConnectorError):
            self.c.select("patients", ["id; drop"])
        with self.assertRaises(ConnectorError):
            self.c.select("nope")


@unittest.skipUnless(os.getenv("CONNECTOR_TEST_DB") == "1", "set CONNECTOR_TEST_DB=1 with test-apps/clinic running")
class Live(unittest.TestCase):
    """The same checks on PostgreSQL and MySQL."""

    @classmethod
    def setUpClass(cls):
        cls.dbs = {
            "postgres": from_settings({"DB_KIND": "postgres", "DB_URL": PG_READER}),
            "mysql": from_settings({"DB_KIND": "mysql", "DB_URL": MY_READER}),
        }

    @classmethod
    def tearDownClass(cls):
        for c in cls.dbs.values():
            c.close()

    def each(self):
        return list(self.dbs.items())

    def test_reader_is_read_only_and_admin_is_not(self):
        for name, c in self.each():
            r = c.test()
            self.assertTrue(r["ok"], r)
            self.assertIs(r["read_only"], True, r)
        for kind, url in (("postgres", PG_ADMIN), ("mysql", MY_ADMIN)):
            admin = from_settings({"DB_KIND": kind, "DB_URL": url})
            try:
                r = admin.test()
                self.assertIs(r["read_only"], False, r)
                self.assertTrue(r["problems"])
            finally:
                admin.close()

    def test_even_a_login_that_can_write_gets_a_read_only_session(self):
        for kind, url in (("postgres", PG_ADMIN), ("mysql", MY_ADMIN)):
            admin = from_settings({"DB_KIND": kind, "DB_URL": url})
            try:
                with self.assertRaises(ConnectorError, msg=kind) as e:
                    admin._query("UPDATE doctors SET name = name WHERE id = 1")
                self.assertRegex(str(e.exception).lower(), "read.only")
            finally:
                admin.close()

    def test_schema_keys_and_types(self):
        for name, c in self.each():
            s = c.schema()
            self.assertIn("patients", s)
            self.assertIn("aadhaar_number", [col["name"] for col in s["patients"]])
            self.assertEqual(c.primary_key("patients"), ["id"])
            self.assertIn({"table": "appointments", "column": "patient_id", "ref_table": "patients", "ref_column": "id"}, c.foreign_keys())

    def test_values_match_supabase_shape(self):
        for name, c in self.each():
            row = c.select("patients", ["id", "created_at", "sms_reminders_opt_in", "date_of_birth"], order="id", limit=1)[0]
            self.assertRegex(row["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00$", "a UTC time with its offset")
            self.assertIsInstance(row["sms_reminders_opt_in"], bool)
            inv = c.select("invoices", ["amount_inr"], order="id", limit=1)[0]
            self.assertIsInstance(inv["amount_inr"], (int, float))
            json.dumps(row)

    def test_both_databases_answer_the_same(self):
        queries = [
            [["erased_at", "eq", None]],
            [["erased_at", "neq", None]],
            [["id", "in", []]],
            [{"any": [["city", "eq", "Pune"], ["id", "in", []]]}],
            [["id", "in", [1, 2, 3]], ["gender", "not_null", None]],
            [{"any": [["id", "lte", 10], {"any": [["id", "gt", 295]]}]}],
        ]
        for w in queries:
            counts = {name: c.count("patients", w) for name, c in self.dbs.items()}
            ids = {name: [r["id"] for r in c.select("patients", ["id"], where=w, order="id", limit=1000)] for name, c in self.dbs.items()}
            self.assertEqual(len(set(counts.values())), 1, f"{w}: {counts}")
            self.assertEqual(ids["postgres"], ids["mysql"], w)
            self.assertEqual(counts["postgres"], len(ids["postgres"]))
        self.assertEqual(self.dbs["postgres"].count("patients", [["id", "in", []]]), 0)

    def test_values_cannot_inject(self):
        for name, c in self.each():
            before = c.count("patients")
            for evil in ["1 OR 1=1", "x'; DROP TABLE patients; --", 'x" OR "1"="1', "\\'; --"]:
                self.assertEqual(c.select("patients", ["id"], where=[["full_name", "eq", evil]]), [])
            self.assertEqual(c.count("patients"), before)
            for bad in [lambda: c.select("patients", ["id); DROP TABLE x; --"]), lambda: c.select("patients; --"),
                        lambda: c.select("patients", order="id; DROP TABLE x"), lambda: c.count("patients", [["nope", "eq", 1]])]:
                with self.assertRaises(ConnectorError):
                    bad()

    def test_many_requests_at_once(self):
        for name, c in self.each():
            errors, wrong = [], []

            def hit():
                for _ in range(20):
                    try:
                        if len(c.select("patients", ["id"], where=[["id", "lte", 50]], limit=100)) != 50:
                            wrong.append(1)
                    except Exception as exc:
                        errors.append(str(exc))

            threads = [threading.Thread(target=hit) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual((errors[:3], len(wrong)), ([], 0))

    def test_survives_the_server_dropping_connections(self):
        import psycopg
        import pymysql

        for name, c in self.each():
            c.count("patients")                        # a pooled connection exists
            if name == "postgres":
                with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
                    admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'nigrani_reader'")
            else:
                admin = urlparse(MY_ADMIN)
                root = pymysql.connect(host=admin.hostname, port=admin.port or 3306, user="root", password=MY_ROOT_PASSWORD, autocommit=True)
                with root.cursor() as cur:
                    cur.execute("SELECT id FROM information_schema.PROCESSLIST WHERE USER = 'nigrani_reader'")
                    for (pid,) in cur.fetchall():
                        cur.execute(f"KILL {int(pid)}")
                root.close()
            self.assertEqual(c.count("patients"), 300, "reconnected and answered")
            self.assertEqual(c.count("patients"), 300)

    def test_paging_reads_every_row_once(self):
        for name, c in self.each():
            rows = page_all(c, "appointments", "id", page_size=7)
            ids = [r["id"] for r in rows]
            self.assertEqual(len(ids), c.count("appointments"))
            self.assertEqual(len(ids), len(set(ids)))

    def test_schema_is_cached(self):
        c = self.dbs["postgres"]
        c.schema()
        calls = []
        real = c._schema_rows
        c._schema_rows = lambda cur: calls.append(1) or real(cur)
        try:
            for _ in range(5):
                c.select("patients", ["id", "city", "email"], where=[["city", "eq", "Pune"], ["id", "gt", 3]], limit=5)
            self.assertEqual(calls, [], "no catalogue reads while the cache is fresh")
        finally:
            del c._schema_rows


if __name__ == "__main__":
    unittest.main()
