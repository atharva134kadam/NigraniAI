"""Tests for log_store.py: PostgREST queries -> ClickHouse SQL. Run: python3 consent_service/test_log_store.py

The SQL tests need nothing running. The live tests run only when LOG_STORE_TEST_URL is set to a ClickHouse
holding nigrani.activity_logs (e.g. http://localhost:8123 from log-service/docker-compose.yml).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import log_store as ls  # noqa: E402


def sql(pairs):
    s, c, p, _ = ls.build(pairs, "shopsmart")
    return s, p


class Translate(unittest.TestCase):
    def test_telemetry_page(self):
        s, p = sql([("select", "id,logged_at,message"), ("order", "logged_at.desc,id.desc"), ("limit", "100"),
                    ("service", "eq.api-gateway"), ("level", "in.(WARN,ERROR)"), ("logged_at", "gte.2026-12-01T00:00:00.000Z"),
                    ("message", "ilike.*timeout*"), ("and", "(or(event.is.null,event.not.like.db_*))")])
        self.assertIn("SELECT id, logged_at, message FROM nigrani.activity_logs WHERE client_id = {p1:String}", s)
        self.assertIn("service = {p2:String}", s)
        self.assertIn("level IN {p3:Array(String)}", s)
        self.assertIn("logged_at >= parseDateTime64BestEffort({p4:String}, 6, 'UTC')", s)
        self.assertIn("message ILIKE {p5:String}", s)
        self.assertIn("(isNull(event) OR NOT (event LIKE {p6:String}))", s)
        self.assertTrue(s.endswith("ORDER BY logged_at DESC, id DESC LIMIT 100 OFFSET 0"))
        self.assertEqual(p["p3"], "['WARN','ERROR']")
        self.assertEqual(p["p5"], "%timeout%")
        self.assertEqual(p["p6"], "db_%")

    def test_keyset_paging_with_quoted_times(self):
        s, p = sql([("and", '(or(logged_at.lt."2026-12-03T10:00:00.123+00:00",and(logged_at.eq."2026-12-03T10:00:00.123+00:00",id.lt."ls-019")))')])
        self.assertIn("(logged_at < parseDateTime64BestEffort({p2:String}, 6, 'UTC') OR (logged_at = parseDateTime64BestEffort({p3:String}, 6, 'UTC') AND id < {p4:String}))", s)
        self.assertEqual(p["p2"], "2026-12-03T10:00:00.123+00:00")
        self.assertEqual(p["p4"], "ls-019")

    def test_flags_and_lists(self):
        s, p = sql([("and", "(or(pii_masked.is.true,risk_indicators.neq.{}))"), ("risk_indicators", "cs.{personal_data_category}"),
                    ("masked_pii_types", "neq.{}"), ("id", 'in.("a1","b,2")')])
        self.assertIn("(pii_masked = true OR notEmpty(risk_indicators))", s)
        self.assertIn("hasAll(risk_indicators, {p2:Array(String)})", s)
        self.assertIn("notEmpty(masked_pii_types)", s)
        self.assertEqual(p["p3"], "['a1','b,2']")

    def test_numbers_and_caps(self):
        s, p = sql([("http_status", "gte.500"), ("limit", "50000"), ("offset", "2000")])
        self.assertIn("http_status >= {p2:Int64}", s)
        self.assertTrue(s.endswith(f"LIMIT {ls.MAX_ROWS} OFFSET 2000"), "a page is never larger than Supabase's")

    def test_every_client_sees_only_its_own_rows(self):
        s, p = sql([("or", "(level.eq.INFO,level.eq.WARN)")])
        self.assertTrue(s.split(" WHERE ")[1].startswith("client_id = {p1:String} AND "))
        self.assertEqual(p["p1"], "shopsmart")

    def test_nothing_reaches_the_sql_text(self):
        evil = "x' OR 1=1 --"
        s, p = sql([("service", f"eq.{evil}"), ("message", f"like.*{evil}*"), ("id", f'in.("{evil}")')])
        self.assertNotIn("OR 1=1", s)
        self.assertIn(evil, "".join(p.values()), "the value travels as a parameter")
        for bad in [("service; DROP TABLE x", "eq.1"), ("select", "id,1;DROP"), ("order", "message);DROP.desc")]:
            with self.assertRaises(ls.QueryError):
                sql([bad])

    def test_unsupported_queries_are_refused_clearly(self):
        for pair in [("level", "fts.hello"), ("http_status", "eq.abc"), ("is_demo", "eq.maybe"), ("details", "eq.x"),
                     ("limit", "-1"), ("and", "(level.eq.INFO"), ("risk_indicators", "eq.{a}")]:
            with self.assertRaises(ls.QueryError, msg=str(pair)):
                sql([pair])

    def test_times_match_supabase_spelling(self):
        self.assertEqual(ls._pg_time("2026-10-14T15:33:26.622Z"), "2026-10-14T15:33:26.622+00:00")
        self.assertEqual(ls._pg_time("2026-10-14T17:28:14.570000Z"), "2026-10-14T17:28:14.57+00:00")
        self.assertEqual(ls._pg_time("2026-10-14T17:28:14.000Z"), "2026-10-14T17:28:14+00:00")

    def test_content_range(self):
        self.assertEqual(ls.content_range([1, 2, 3], 120, 0), "0-2/120")
        self.assertEqual(ls.content_range([], 0, 0), "*/0")


@unittest.skipUnless(os.getenv("LOG_STORE_TEST_URL"), "set LOG_STORE_TEST_URL to run against ClickHouse")
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.update(CLICKHOUSE_URL=os.environ["LOG_STORE_TEST_URL"], LOG_STORE="clickhouse")
        os.environ.setdefault("CLICKHOUSE_PASSWORD", "nigrani-local")

    def test_page_and_count(self):
        rows, total = ls.select([("select", "id,logged_at,ingested_at,level,details,http_status,risk_indicators"),
                                 ("order", "logged_at.desc,id.desc"), ("limit", "5")], "shopsmart", count=True)
        self.assertLessEqual(len(rows), 5)
        self.assertGreaterEqual(total, len(rows))
        if rows:
            r = rows[0]
            self.assertRegex(r["logged_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d*[1-9])?\+00:00$", "times are spelled exactly as Supabase does")
            self.assertTrue(r["details"] is None or isinstance(r["details"], dict))
            self.assertIsInstance(r["risk_indicators"], list)
            older, _ = ls.select([("select", "id"), ("and", f'(or(logged_at.lt."{r["logged_at"]}",and(logged_at.eq."{r["logged_at"]}",id.lt."{r["id"]}")))'),
                                  ("order", "logged_at.desc,id.desc"), ("limit", "5")], "shopsmart")
            self.assertNotIn(r["id"], [x["id"] for x in older])

    def test_other_clients_see_nothing(self):
        rows, total = ls.select([("select", "id")], "no-such-client", count=True)
        self.assertEqual((rows, total), ([], 0))


if __name__ == "__main__":
    unittest.main(verbosity=1)
