"""Tests for consent_service/shop_db.py: link paths, retention checks and the people lookup, on an in-memory
database (no network). Run from the dashboard folder:

    python tests/test_shop_db.py
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DASHBOARD))
sys.path.insert(0, str(DASHBOARD / "consent_service"))
import client_config as cc  # noqa: E402
import shop_db  # noqa: E402

NOW = datetime.now(timezone.utc)
ago = lambda days: (NOW - timedelta(days=days)).isoformat()


class FakeDB:
    """The part of ShopDB that shop_db's functions use, over a dict of tables."""

    kind = "postgres"

    def __init__(self, tables):
        self.t = tables
        self.reads = []

    def columns(self, table):
        return sorted({k for r in self.t.get(table, []) for k in r})

    def _match(self, r, where):
        for c in where or []:
            if isinstance(c, dict):
                if not any(self._match(r, [x]) for x in c["any"]):
                    return False
                continue
            col, op, val = c
            v = r.get(col)
            ok = {"eq": lambda: str(v) == str(val), "in": lambda: str(v) in {str(x) for x in val},
                  "not_null": lambda: v is not None, "is_null": lambda: v is None}[op]()
            if not ok:
                return False
        return True

    def all_rows(self, table, columns="*", where=None):
        self.reads.append(table)
        rows = [r for r in self.t[table] if self._match(r, where)]
        return [dict(r) if columns == "*" else {c: r.get(c) for c in columns} for r in rows]

    def rows_in(self, table, columns, column, values):
        return self.all_rows(table, columns, [[column, "in", list(values)]])

    def select(self, table, columns="*", where=None, order=None, limit=None, offset=0):
        return self.all_rows(table, columns, where)[:limit]

    def ends_with(self, table, columns, column, suffix):
        return [{columns: r[columns]} for r in self.t[table] if str(r.get(column) or "").endswith(suffix)]


def entity_map(data):
    return cc._entity_map(cc._Data("entity-map.json", data), "Customer")


SHOP = entity_map({
    "config_version": 1,
    "principal": {"table": "customers", "id": "id", "name": "name", "email": "email", "phone": "phone",
                  "auth_link": {"column": "auth_user_id", "table": "auth_users", "id": "id"}},
    "erasure": {"requested_at": "deletion_requested_at", "erased_at": "erased_at", "anonymised_name": "erased customer"},
    "linked": [{"table": "addresses", "via": "customer_id", "label": "Addresses", "on_erasure": "delete"},
               {"table": "orders", "via": "customer_id", "label": "Orders", "on_erasure": "keep", "hold": "L1"}],
    "sessions": {"table": "tokens", "via_auth": "user_id", "revoked": "revoked", "expires_at": "expires_at"},
    "activity_signals": [{"table": "tokens", "via_auth": "user_id", "time": "created_at", "label": "Sign-in"},
                         {"table": "orders", "via": "customer_id", "time": "created_at", "label": "Order"}],
})

DATA = {
    "customers": [
        {"id": 1, "name": "erased customer", "email": "erased-1@x.invalid", "phone": None, "auth_user_id": "u1",
         "deletion_requested_at": ago(40), "erased_at": ago(35)},
        {"id": 2, "name": "Asha", "email": "asha@example.com", "phone": "+919876543210", "auth_user_id": "u2",
         "deletion_requested_at": ago(10), "erased_at": None},
        {"id": 3, "name": "Ravi", "email": "ravi@example.com", "phone": "9123456789", "auth_user_id": None,
         "deletion_requested_at": None, "erased_at": None},
    ],
    "addresses": [{"id": 10, "customer_id": 2}, {"id": 11, "customer_id": 2}, {"id": 12, "customer_id": 3}],
    "orders": [{"id": 20, "customer_id": 2, "created_at": ago(100)}, {"id": 21, "customer_id": 3, "created_at": ago(5)}],
    "tokens": [{"id": 30, "user_id": "u2", "revoked": False, "expires_at": (NOW + timedelta(days=1)).isoformat(), "created_at": ago(3)},
               {"id": 31, "user_id": "u1", "revoked": True, "expires_at": ago(1), "created_at": ago(60)}],
    "auth_users": [{"id": "u1"}, {"id": "u2"}],
}


class Times(unittest.TestCase):
    def test_a_time_without_a_zone_is_utc(self):
        self.assertEqual(shop_db._ts("2026-01-02 10:00:00"), datetime(2026, 1, 2, 10, tzinfo=timezone.utc))
        self.assertEqual(shop_db._ts("2026-01-02T10:00:00+05:30").utcoffset(), timedelta(hours=5, minutes=30))
        self.assertIsNone(shop_db._ts("not a time"))


class ErasureTables(unittest.TestCase):
    def test_from_the_entity_map(self):
        self.assertEqual(shop_db.erasure_tables(SHOP), ["customers", "addresses", "tokens"], "kept links are left out")

    def test_shopsmart_unchanged(self):
        em = cc.load_client(DASHBOARD.parent / "clients" / "shopsmart")["entity_map"]
        self.assertEqual(shop_db.erasure_tables(em), ["customers", "customer_addresses", "customer_wishlist", "auth_refresh_tokens"])


class Paths(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB(DATA)
        self.p = shop_db.first_person(SHOP)

    def test_one_hop_and_through_the_sign_in_table(self):
        people = DATA["customers"]
        addr = shop_db.rows_by_person(self.db, self.p, SHOP["links"][0]["path"], people, ["id"])
        self.assertEqual({k: len(v) for k, v in addr.items()}, {"2": 2, "3": 1})
        tok = shop_db.rows_by_person(self.db, self.p, SHOP["session_tables"][0]["path"], people, ["revoked"])
        self.assertEqual({k: len(v) for k, v in tok.items()}, {"1": 1, "2": 1}, "tokens reach people through auth_user_id")

    def test_two_hops(self):
        em = entity_map({
            "config_version": 2,
            "people": [{"id": "customer", "table": "profiles", "key": "id"}],
            "links": [{"person": "customer", "label": "Guests", "on_erasure": "delete", "path": [
                {"table": "guests", "column": "booking_id", "to": "bookings.id"},
                {"table": "bookings", "column": "user_id", "to": "profiles.id"}]}],
        })
        db = FakeDB({"profiles": [{"id": "a"}, {"id": "b"}],
                     "bookings": [{"id": 1, "user_id": "a"}, {"id": 2, "user_id": "a"}, {"id": 3, "user_id": "b"}],
                     "guests": [{"id": 9, "booking_id": 1}, {"id": 8, "booking_id": 2}, {"id": 7, "booking_id": 2},
                                {"id": 6, "booking_id": 99}]})
        p = shop_db.first_person(em)
        got = shop_db.rows_by_person(db, p, em["links"][0]["path"], [{"id": "a"}], ["id"])
        self.assertEqual(sorted(r["id"] for r in got["a"]), [7, 8, 9], "only a's bookings, and no orphan guest")
        self.assertEqual(db.reads, ["bookings", "guests"], "walks from the person back to the data")

    def test_no_people_reads_nothing(self):
        self.assertEqual(shop_db.rows_by_person(self.db, self.p, SHOP["links"][0]["path"], [], ["id"]), {})
        self.assertEqual(self.db.reads, [])


class Retention(unittest.TestCase):
    def test_erasure_checklist(self):
        out = shop_db.erasure_status(FakeDB(DATA), SHOP, {}, 30 * 86400, "")
        by = {r["id"]: r for r in out["requests"]}
        self.assertEqual(set(by), {"1", "2"}, "only people who asked or were erased")
        self.assertEqual(by["1"]["status"], "completed")
        self.assertTrue(all(v for v in by["1"]["checks"].values() if v is not None))
        self.assertEqual(by["2"]["status"], "pending")
        self.assertEqual(by["2"]["checks"]["addresses_deleted"], False)
        self.assertEqual(by["2"]["remaining"], {"addresses": 2, "active_sessions": 1}, "kept links are not counted")
        self.assertEqual(set(by["2"]["checks"]), {"profile_anonymised", "email_replaced", "phone_removed", "marketing_off",
                                                  "addresses_deleted", "sessions_revoked"})

    def test_erasure_without_columns(self):
        em = entity_map({"config_version": 2, "people": [{"id": "guest", "table": "customers", "key": "id"}]})
        out = shop_db.erasure_status(FakeDB(DATA), em, {}, 0, "")
        self.assertEqual((out["requests"], out["unavailable"]), ([], "erasure_columns"))

    def test_inactivity(self):
        out = shop_db.inactivity_status(FakeDB(DATA), SHOP, 30, 48)
        self.assertEqual(out["customers"], 2, "the erased person is left out")
        self.assertEqual(out["counts"], {"overdue": 0, "notify": 0, "ok": 2, "no_activity": 0})
        self.assertEqual(out["next"]["id"], "3", "the earliest deadline: last order 5 days ago")
        out = shop_db.inactivity_status(FakeDB(DATA), SHOP, 4, 48)
        by = {r["id"]: r for r in out["attention"]}
        self.assertEqual((by["3"]["status"], by["2"]["status"]), ("overdue", "notify"))
        self.assertTrue(by["2"]["last_activity"].startswith(ago(3)[:16]), "sign-in 3 days ago beats the order 100 days ago")


class Lookup(unittest.TestCase):
    def test_email_and_phone(self):
        db = FakeDB(DATA)
        self.assertEqual(shop_db.lookup_people(db, SHOP, "Asha@Example.com"), ("email", [2]), "tries lower case too")
        self.assertEqual(shop_db.lookup_people(db, SHOP, "098765-43210"), ("phone", [2]), "last 10 digits")
        for bad in ("asha", "12345", "98765*"):
            with self.assertRaises(ValueError):
                shop_db.lookup_people(db, SHOP, bad)

    def test_needs_the_column(self):
        em = entity_map({"config_version": 2, "people": [{"id": "guest", "table": "customers", "key": "id"}]})
        with self.assertRaises(ValueError) as e:
            shop_db.lookup_people(FakeDB(DATA), em, "a@b.co")
        self.assertIn("no email column", str(e.exception))


class StubConnector:
    """Records what ShopDB asks for; refuses what PostgREST can't parse, as Supabase does."""

    def __init__(self):
        self.asked = []

    def select(self, table, columns="*", where=None, order=None, limit=None, offset=0):
        self.asked.append(columns)
        if columns != "*" and any("(" in c or "." in c for c in columns):
            raise AssertionError(f"Supabase can't parse {columns}")
        return [{"id": 1, "consent_notice_version(2)": "v2", "2.Terms_updated_at(2)": "x", "other": 5}]

    def primary_key(self, table):
        return ["id"]


class OddColumnNames(unittest.TestCase):
    """ShopSmart has columns like consent_notice_version(2): Supabase gets select=* and the columns are kept here."""

    def setUp(self):
        import os
        os.environ["ODD_DB_KIND"] = "supabase"
        self.db = shop_db.ShopDB("ODD_")
        self.db._conn = StubConnector()

    def test_odd_names_ask_for_everything(self):
        rows = self.db.all_rows("customers", ["id", "consent_notice_version(2)"])
        self.assertEqual(self.db.conn.asked, ["*"])
        self.assertEqual(rows, [{"id": 1, "consent_notice_version(2)": "v2"}])

    def test_plain_names_are_asked_for(self):
        self.db.select("customers", ["id", "other"], limit=5)
        self.assertEqual(self.db.conn.asked, [["id", "other"]])

    def test_count_only_reads_no_rows(self):
        self.assertEqual(self.db.select("customers", ["id"], limit=0), [])
        self.assertEqual(self.db.conn.asked, [], "limit 0 never reaches the database")



class BirthDates(unittest.TestCase):
    """DPDP s.9: only the date each person turns 18 leaves the server, never the date of birth."""

    def test_dates_of_birth_become_the_adult_date(self):
        rows = [{"dob": "2010-05-04"}, {"dob": "1990-01-01T00:00:00"}, {"dob": "2005-08-11"}, {"dob": "2008-02-29"},
                {"dob": None}, {"dob": "not a date"}, {"dob": ""}]
        shop_db.minimise_birth_dates(rows, "dob")
        self.assertEqual([r["dob"] for r in rows], ["2028-05-04", "adult", "adult", "2026-03-01", None, None, ""])
        self.assertEqual(shop_db.adult_on("2007-06-30", 21).isoformat(), "2028-06-30")


if __name__ == "__main__":
    unittest.main(verbosity=1)
