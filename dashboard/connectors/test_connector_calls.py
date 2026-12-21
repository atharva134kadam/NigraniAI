"""Connector calls v2 (contract C8): estimate, page, linked, count_linked. Run from dashboard/:

    python -m unittest connectors.test_connector_calls -v

The first group runs on an in-memory connector (no database). The live group runs when CONNECTOR_TEST_DB=1,
against the clinic databases (test-apps/clinic) on PostgreSQL and MySQL; with test-apps/clinic/big_table.sql
loaded it also checks the 1-million-row table. Every check that has both a one-statement version (SQL) and the
hop-by-hop version (what Supabase uses) runs both and expects the same answer.
"""

import os
import threading
import time
import unittest

from connectors import from_settings
from connectors.base import Connector, ConnectorError, FALSE, normalise_path, simplify_where, validate_where
from connectors.compat import page_all

PG_READER = os.getenv("CLINIC_PG_URL", "postgresql://nigrani_reader:reader_secret@127.0.0.1:54320/clinic")
MY_READER = os.getenv("CLINIC_MYSQL_URL", "mysql://nigrani_reader:reader_secret@127.0.0.1:33061/clinic")

# invoice -> patient (1 hop), prescription -> appointment -> patient (2 hops), in both C6 forms
LAB = [{"table": "lab_results", "column": "patient_id", "to": "patients.id"}]
RX = [{"table": "prescriptions", "column": "appointment_id", "to": "appointments.id"},
      {"table": "appointments", "column": "patient_id", "to": "patients.id"}]
RX_READ = [{"table": "prescriptions", "column": "appointment_id", "to_table": "appointments", "to_column": "id"},
           {"table": "appointments", "column": "patient_id", "to_table": "patients", "to_column": "id"}]


class Memory(Connector):
    """A connector over Python lists, with the same filter meaning as the real ones."""
    kind = "memory"

    def __init__(self, tables, keys):
        self.tables, self.keys, self.selects = tables, keys, 0

    def test(self):
        return {"ok": True, "read_only": True, "server": "memory", "problems": []}

    def schema(self):
        return {t: [{"name": c, "type": "x", "nullable": True} for c in rows[0]] for t, rows in self.tables.items()}

    def foreign_keys(self):
        return []

    def primary_key(self, table):
        return list(self.keys.get(table, []))

    def _match(self, row, where):
        for cl in where:
            if isinstance(cl, dict):
                if not any(self._match(row, [a]) for a in cl["any"]):
                    return False
                continue
            c, op, v = cl
            x = row[c]
            ok = {"eq": lambda: x == v, "neq": lambda: x != v, "gt": lambda: x is not None and x > v,
                  "gte": lambda: x is not None and x >= v, "lt": lambda: x is not None and x < v,
                  "lte": lambda: x is not None and x <= v, "in": lambda: x in v,
                  "is_null": lambda: x is None, "not_null": lambda: x is not None}[op]()
            if not ok:
                return False
        return True

    def _rows(self, table, where):
        validate_where(where)
        where = simplify_where(where)
        if where is FALSE:
            return []
        return [r for r in self.tables[table] if self._match(r, where)]

    def count(self, table, where=None):
        return len(self._rows(table, where))

    def select(self, table, columns="*", where=None, order=None, limit=None, offset=0):
        self.selects += 1
        rows = self._rows(table, where)
        if order:
            keys = [o.strip().split()[0] for o in order.split(",")]
            rows = sorted(rows, key=lambda r: [r[k] for k in keys])
        rows = rows[offset:offset + (limit or 1000)]
        if columns != "*":
            cols = columns if isinstance(columns, list) else [c.strip() for c in columns.split(",")]
            rows = [{c: r[c] for c in cols} for r in rows]
        return [dict(r) for r in rows]


def clinic_in_memory():
    patients = [{"id": i, "email": f"p{i}@x.test"} for i in range(1, 6)]
    appts = [{"id": 10 + i, "patient_id": 1 + i % 5} for i in range(20)]            # 4 per patient
    rx = [{"id": 100 + i, "appointment_id": 10 + i % 20, "medicine": f"m{i}"} for i in range(50)]
    stock = [{"shelf": s, "slot": n, "qty": s * n} for s in range(1, 5) for n in range(1, 8)]   # two-column key
    loose = [{"note": f"n{i}"} for i in range(9)]                                      # no key at all
    return Memory({"patients": patients, "appointments": appts, "prescriptions": rx, "stock": stock, "loose": loose},
                  {"patients": ["id"], "appointments": ["id"], "prescriptions": ["id"], "stock": ["shelf", "slot"]})


class Offline(unittest.TestCase):
    def setUp(self):
        self.db = clinic_in_memory()

    def walk(self, table, limit, columns="*", where=None):
        rows, after, pages = [], None, 0
        while True:
            pg = self.db.page(table, columns, where, after, limit)
            rows += pg["rows"]
            pages += 1
            after = pg["next"]
            if after is None:
                return rows, pages

    def test_page_by_key_reads_every_row_once_in_order(self):
        for limit in (1, 3, 7, 50):
            rows, _ = self.walk("prescriptions", limit, ["medicine"])
            self.assertEqual([r["medicine"] for r in rows], [f"m{i}" for i in range(50)], limit)
            self.assertTrue(all(set(r) == {"medicine"} for r in rows), "only the columns asked for")

    def test_page_with_a_two_column_key(self):
        for limit in (1, 2, 5, 6, 40):
            rows, _ = self.walk("stock", limit)
            self.assertEqual([(r["shelf"], r["slot"]) for r in rows],
                             [(s, n) for s in range(1, 5) for n in range(1, 8)], limit)

    def test_page_with_a_filter(self):
        rows, _ = self.walk("stock", 4, where=[["slot", "gte", 6]])
        self.assertEqual([(r["shelf"], r["slot"]) for r in rows], [(s, n) for s in range(1, 5) for n in (6, 7)])

    def test_page_without_a_key_falls_back_to_offsets(self):
        pg = self.db.page("loose", "*", None, None, 4)
        self.assertEqual(pg["next"], {"offset": 4})
        rows, _ = self.walk("loose", 4)
        self.assertEqual(len(rows), 9)

    def test_bad_cursors_are_refused(self):
        for bad in ("x", {"after": 5}, {"after": [1, 2]}, {"other": 1}, {"after": [1], "offset": 2}):
            with self.assertRaises(ConnectorError, msg=repr(bad)):
                self.db.page("prescriptions", "*", None, bad, 10)

    def test_linked_follows_two_hops(self):
        rows = self.db.linked(RX, [1, 2], ["id", "medicine"])
        want = {(r["id"], 1 + (r["appointment_id"] - 10) % 5) for r in self.db.tables["prescriptions"]}
        want = {x for x in want if x[1] in (1, 2)}
        self.assertEqual({(r["id"], r["_person"]) for r in rows}, want)
        self.assertTrue(all(set(r) == {"id", "medicine", "_person"} for r in rows))
        self.assertEqual(rows, self.db.linked(RX_READ, [1, 2], ["id", "medicine"]), "both path forms")

    def test_linked_keeps_the_callers_key_and_filters_the_first_table(self):
        rows = self.db.linked(RX, [3], ["id"], where=[["id", "lt", 120]])
        self.assertTrue(rows and all(r["_person"] == 3 and r["id"] < 120 for r in rows))
        self.assertEqual(self.db.linked(RX, [99], "*"), [], "nobody linked")
        self.assertEqual(self.db.linked(RX, [], "*"), [])
        self.assertEqual(len(self.db.linked(RX, [1, 2, 3, 4, 5], "*", limit=7)), 7)

    def test_count_linked(self):
        self.assertEqual(self.db.count_linked(RX, [1, 2, 99]), {"1": 10, "2": 10, "99": 0})
        self.assertEqual(self.db.count_linked(LAB[:0] + [{"table": "appointments", "column": "patient_id", "to": "patients.id"}], [5]), {"5": 4})

    def test_estimate_counts_small_tables(self):
        self.assertEqual(self.db.estimate("prescriptions"), {"rows": 50, "exact": True})

    def test_bad_paths_and_people_are_refused(self):
        bad_paths = [[], "x", [{"table": "a", "column": "b"}], [{"table": "a", "column": "b", "to": "nodot"}],
                     RX[1:] + RX[:1], [RX[0]] * 5]
        for bad in bad_paths:
            with self.assertRaises(ConnectorError, msg=repr(bad)):
                self.db.linked(bad, [1])
        for bad in ("1", [None], [{"a": 1}], [True], list(range(1001))):
            with self.assertRaises(ConnectorError, msg=repr(bad)[:40]):
                self.db.linked(RX, bad)
        with self.assertRaises(ConnectorError):
            self.db.linked(RX, [1], ["id", "_person"])

    def test_schema_qualified_to(self):
        self.assertEqual(normalise_path([{"table": "a", "column": "b_id", "to": "public.b.id"}]),
                         [{"table": "a", "column": "b_id", "to_table": "b", "to_column": "id"}])


@unittest.skipUnless(os.getenv("CONNECTOR_TEST_DB") == "1", "set CONNECTOR_TEST_DB=1 with test-apps/clinic running")
class Live(unittest.TestCase):
    """PostgreSQL and MySQL: each SQL one-statement call against the hop-by-hop version, and against plain SQL."""

    @classmethod
    def setUpClass(cls):
        cls.dbs = {"postgres": from_settings({"DB_KIND": "postgres", "DB_URL": PG_READER}),
                   "mysql": from_settings({"DB_KIND": "mysql", "DB_URL": MY_READER})}
        cls.big = "visit_events" in cls.dbs["postgres"].schema()

    @classmethod
    def tearDownClass(cls):
        for c in cls.dbs.values():
            c.close()

    def truth(self, c, sql):
        return {str(k): int(n) for k, n in c._query(sql)[1]}

    def test_linked_matches_plain_sql_on_both_databases(self):
        people = [1, 2, 3, 150, 299, 300, 999]
        sql = ("SELECT a.patient_id, COUNT(*) FROM prescriptions p JOIN appointments a ON p.appointment_id = a.id "
               "WHERE a.patient_id IN (1, 2, 3, 150, 299, 300, 999) GROUP BY a.patient_id")
        for name, c in self.dbs.items():
            want = {str(p): 0 for p in people} | self.truth(c, sql)
            self.assertEqual(c.count_linked(RX, people), want, name)
            self.assertEqual(Connector.count_linked(c, RX, people), want, name + " hop by hop")
            rows = c.linked(RX, people, ["id", "medicine"])
            walked = Connector.linked(c, RX, people, ["id", "medicine"])
            key = lambda r: (r["id"], r["_person"])
            self.assertEqual(sorted(rows, key=key), sorted(walked, key=key), name)
            self.assertEqual(len(rows), sum(want.values()), name)
            self.assertTrue(all(isinstance(r["_person"], int) for r in rows), "the caller's key comes back")

    def test_linked_with_string_keys_and_a_filter(self):
        for name, c in self.dbs.items():
            rows = c.linked(LAB, ["5", "6"], "*", where=[["test_name", "neq", "zzz"]])
            walked = Connector.linked(c, LAB, ["5", "6"], "*", where=[["test_name", "neq", "zzz"]])
            self.assertEqual(len(rows), len(walked), name)
            self.assertTrue(all(r["_person"] in ("5", "6") for r in rows))
            self.assertEqual({r["patient_id"] for r in rows} <= {5, 6}, True)

    def test_both_databases_answer_the_same(self):
        pg, my = self.dbs["postgres"], self.dbs["mysql"]
        people = list(range(1, 301, 7))
        self.assertEqual(pg.count_linked(RX, people), my.count_linked(RX, people))
        self.assertEqual(pg.estimate("patients"), my.estimate("patients"))
        a = page_all(pg, "appointments", ["id", "patient_id"], page_size=13)
        b = page_all(my, "appointments", ["id", "patient_id"], page_size=13)
        self.assertEqual(a, b)

    def test_the_contract_examples(self):
        """docs/contracts/examples/connector-calls.clinic.json: every example call gives its answer on both databases."""
        import json
        from pathlib import Path
        ex = json.loads((Path(__file__).resolve().parents[2] / "docs/contracts/examples/connector-calls.clinic.json").read_text())
        for name, c in self.dbs.items():
            for e in ex["estimate"]:
                if e["call"]["table"] in c.schema():
                    self.assertEqual(c.estimate(**e["call"]), e["answer"], name)
            for e in ex["page"]:
                if e["call"]["table"] in c.schema():
                    self.assertEqual(c.page(**e["call"]), e["answer"], name)
            for e in ex["linked"]:
                self.assertEqual(c.linked(**e["call"]), e["answer"], name)
            for e in ex["count_linked"]:
                self.assertEqual(c.count_linked(**e["call"]), e["answer"], name)

    def test_ends_with(self):
        for name, c in self.dbs.items():
            mobile = c.select("patients", ["id", "mobile"], [["mobile", "not_null", None]], "id", 1)[0]
            rows = c.select("patients", ["id"], [["mobile", "ends_with", mobile["mobile"][-6:]]])
            self.assertIn(mobile["id"], [r["id"] for r in rows], name)
            self.assertEqual(c.count("patients", [["id", "ends_with", "7"]]), len([i for i in range(1, 301) if str(i).endswith("7")]), name)
            for bad in ("", "5%", "a_b", "*1", "\\"):
                with self.assertRaises(ConnectorError, msg=bad):
                    c.select("patients", "*", [["mobile", "ends_with", bad]])

    def test_names_that_dont_exist_are_refused(self):
        for c in self.dbs.values():
            for bad in ([{"table": "nope", "column": "x", "to": "patients.id"}],
                        [{"table": "lab_results", "column": "nope", "to": "patients.id"}],
                        [{"table": "lab_results", "column": "patient_id", "to": "patients.nope"}],
                        [{"table": "lab_results", "column": "patient_id; DROP TABLE x", "to": "patients.id"}]):
                with self.assertRaises(ConnectorError, msg=repr(bad)):
                    c.linked(bad, [1])

    def test_values_cannot_inject(self):
        # Keys are sent as values, never as SQL: MySQL finds no such patient, PostgreSQL refuses text for a number.
        for name, c in self.dbs.items():
            try:
                self.assertEqual(c.linked(LAB, ["1) OR (1=1", "1' OR '1'='1"], "*"), [], name)
            except ConnectorError as exc:
                self.assertIn("invalid input syntax for type integer", str(exc), name)
            self.assertEqual(c.count("patients"), 300)

    def test_big_table(self):
        if not self.big:
            self.skipTest("load test-apps/clinic/big_table.sql for the 1-million-row checks")
        c = self.dbs["postgres"]
        t = time.monotonic()
        est = c.estimate("visit_events")
        self.assertFalse(est["exact"])
        self.assertTrue(900_000 < est["rows"] < 1_100_000, est)
        self.assertLess(time.monotonic() - t, 1.0, "an estimate, not a count")

        # Late pages are as fast as early ones: key paging, not OFFSET.
        first = c.page("visit_events", ["id"], None, None, 1000)
        late = c.page("visit_events", ["id"], None, {"after": [990_000]}, 1000)
        self.assertEqual(late["rows"][0]["id"], 990_001)
        self.assertIsNone(c.page("visit_events", ["id"], None, {"after": [999_500]}, 1000)["next"])
        t = time.monotonic()
        for _ in range(5):
            c.page("visit_events", ["id"], None, {"after": [995_000]}, 1000)
        self.assertLess((time.monotonic() - t) / 5, 0.5, "a late page")
        self.assertEqual(first["next"], {"after": [1000]})

        # A person's rows in the big table, and counts for 300 people at once, well under the 20 s limit.
        path = [{"table": "visit_events", "column": "patient_id", "to": "patients.id"}]
        t = time.monotonic()
        counts = c.count_linked(path, list(range(1, 301)))
        self.assertEqual(sum(counts.values()), 1_000_000)
        rows = c.linked(path, [7], ["id", "kind"], limit=100000)
        self.assertEqual(len(rows), counts["7"])
        self.assertLess(time.monotonic() - t, 20)

    def test_never_more_than_four_connections(self):
        c = self.dbs["postgres"]
        errors = []

        def hit():
            try:
                c.count_linked(RX, list(range(1, 301)))
                c.page("appointments", "*", None, None, 50)
            except Exception as exc:          # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=hit) for _ in range(16)]
        for th in threads:
            th.start()
        peak = 0
        while any(th.is_alive() for th in threads):
            n = c._query("SELECT count(*) FROM pg_stat_activity WHERE usename = 'nigrani_reader'")[1][0][0]
            peak = max(peak, n)
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(peak, 4)


if __name__ == "__main__":
    unittest.main()
