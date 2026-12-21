"""Supabase through its database (connectors/supabase_db.py). Run from dashboard/:

    python -m unittest connectors.test_supabase_db -v

The first group needs nothing running. The live group runs when SUPABASE_SIM_URL is set: a PostgreSQL loaded with
test-apps/clinic/supabase_like.sql (its row-level security cases), as nigrani_reader. SUPABASE_SIM_ADMIN_URL
(the postgres login) lets it also apply the fix SQL and check that everything is then visible.
"""

import os
import unittest

from connectors import from_settings
from connectors.base import ConnectorError
from connectors.supabase_db import supabase_url

SIM = os.getenv("SUPABASE_SIM_URL")
SIM_ADMIN = os.getenv("SUPABASE_SIM_ADMIN_URL")


class Urls(unittest.TestCase):
    def test_tls_is_required_for_supabase_hosts(self):
        u = supabase_url("postgresql://nigrani_reader.abc:pw@aws-0-ap-south-1.pooler.supabase.com:5432/postgres")
        self.assertTrue(u.endswith("?sslmode=require"), u)
        u = supabase_url("postgresql://nigrani_reader:pw@db.abc.supabase.co:5432/postgres?sslmode=verify-full")
        self.assertIn("sslmode=verify-full", u)
        with self.assertRaises(ConnectorError):
            supabase_url("postgresql://u:pw@db.abc.supabase.co:5432/postgres?sslmode=disable")

    def test_transaction_pooler_is_refused(self):
        with self.assertRaises(ConnectorError) as e:
            supabase_url("postgresql://u.abc:pw@aws-0-ap-south-1.pooler.supabase.com:6543/postgres")
        self.assertIn("session pooler", str(e.exception))

    def test_other_hosts_are_left_alone_and_bad_urls_refused(self):
        self.assertEqual(supabase_url("postgresql://u:pw@localhost:5432/db"), "postgresql://u:pw@localhost:5432/db")
        for bad in ("https://abc.supabase.co", "mysql://u:pw@h/db", ""):
            with self.assertRaises(ConnectorError):
                supabase_url(bad)

    def test_the_factory_picks_the_login_over_the_api(self):
        with self.assertRaises(ConnectorError) as e:          # goes to the database path (and fails to connect)
            from_settings({"DB_KIND": "supabase", "DB_URL": "postgresql://u:pw@127.0.0.1:1/db"})
        self.assertNotIn("Supabase URL is required", str(e.exception))


@unittest.skipUnless(SIM, "set SUPABASE_SIM_URL to a database loaded with test-apps/clinic/supabase_like.sql")
class Live(unittest.TestCase):
    def setUp(self):
        self.c = from_settings({"DB_KIND": "supabase", "DB_URL": SIM})

    def tearDown(self):
        self.c.close()

    def test_each_case_is_told_apart(self):
        v = self.c.visibility()
        self.assertFalse(v["bypass_rls"])
        self.assertEqual({t: v["tables"][t] for t in ("rooms", "guests", "bookings", "notices", "payments")},
                         {"rooms": "visible", "guests": "filtered", "bookings": "hidden", "notices": "visible", "payments": "no_select"})

    def test_test_reports_them_with_the_fix(self):
        r = self.c.test()
        self.assertTrue(r["ok"], r)
        self.assertIs(r["read_only"], True, r)
        self.assertIs(r["rows_visible"], False)
        self.assertTrue(r["server"].startswith("Supabase (PostgreSQL"), r["server"])
        blocked = {x["table"]: x["why"] for x in r["tables_blocked"]}
        self.assertEqual(blocked, {"guests": "filtered", "bookings": "hidden", "payments": "no_select"})
        self.assertIn("3 tables", " ".join(r["problems"]))
        sql = r["fix_sql"]
        self.assertIn('GRANT SELECT ON "public"."payments" TO "nigrani_reader";', sql)
        self.assertIn('CREATE POLICY nigrani_read ON "public"."bookings" FOR SELECT TO "nigrani_reader" USING (true);', sql)
        self.assertIn('CREATE POLICY nigrani_read ON "public"."guests" FOR SELECT TO "nigrani_reader" USING (true);', sql)
        self.assertNotIn("rooms", sql)
        self.assertEqual(self.c.count("bookings"), 0, "what the pages would see before the fix")

    def test_it_is_still_read_only(self):
        for sql in ("INSERT INTO rooms (name) VALUES ('x')", "CREATE TABLE x (a int)"):
            with self.assertRaises(ConnectorError):
                self.c._query(sql)

    @unittest.skipUnless(SIM_ADMIN, "set SUPABASE_SIM_ADMIN_URL to apply the fix")
    def test_after_the_fix_every_row_is_visible_to_this_login_only(self):
        import psycopg
        fix = self.c.test()["fix_sql"]
        with psycopg.connect(SIM_ADMIN, autocommit=True) as admin:
            admin.execute(fix)
            try:
                r = self.c.test()
                self.assertIs(r["rows_visible"], True, r)
                self.assertEqual(r["tables_blocked"], [])
                self.assertEqual(self.c.count("bookings"), 40)
                self.assertEqual(self.c.count("guests"), 40)
                admin.execute("SET ROLE authenticated")
                self.assertEqual(admin.execute("SELECT count(*) FROM guests").fetchone()[0], 0,
                                 "other roles still see only their own rows")
            finally:
                admin.execute("RESET ROLE")
                for t in ("bookings", "guests"):
                    admin.execute(f"DROP POLICY IF EXISTS nigrani_read ON {t}")
                admin.execute("REVOKE SELECT ON payments FROM nigrani_reader")
                admin.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM nigrani_reader")

    def test_a_supabase_own_role_is_not_accepted(self):
        if not SIM_ADMIN:
            self.skipTest("needs SUPABASE_SIM_ADMIN_URL")
        c = from_settings({"DB_KIND": "supabase", "DB_URL": SIM_ADMIN})
        try:
            r = c.test()
            self.assertIs(r["read_only"], False)
            self.assertTrue(any("Supabase's own roles" in p or "superuser" in p for p in r["problems"]), r["problems"])
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()
