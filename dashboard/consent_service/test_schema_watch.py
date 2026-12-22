"""Tests for schema_watch.py (the nightly re-scan and its change report). Run from the dashboard folder:

    python consent_service/test_schema_watch.py

No database: the scans are made up from the hotel example (docs/contracts/examples/entity-map.hotel.json).
"""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import page_plan  # noqa: E402
import schema_watch as sw  # noqa: E402
import setup_api  # noqa: E402

EM = json.loads((HERE.parent.parent / "docs" / "contracts" / "examples" / "entity-map.hotel.json").read_text(encoding="utf-8"))
VIEW = setup_api.entity_view({"entity_map": copy.deepcopy(EM), "client": {"principal_label": {"singular": "Customer", "plural": "Customers"}}})
REFS = sw.setup_refs(VIEW, {"consented_at": "consented_at"})
TABLES = {
    "profiles": ["id", "full_name", "email", "phone", "avatar_url", "created_at", "consented_at"],
    "booking_guests": ["id", "booking_id", "full_name", "email", "phone", "id_number", "age", "gender", "created_at"],
    "bookings": ["id", "user_id", "room_id", "special_request", "created_at"],
    "payments": ["id", "user_id", "booking_id", "gateway_payment_id", "created_at"],
    "reviews": ["id", "user_id", "room_id", "comment", "created_at"],
    "rooms": ["id", "name"],
    "old_promo_signups": ["id", "email"],
}
PERSONAL = {"profiles.full_name": "name", "profiles.email": "contact", "booking_guests.id_number": "government_id",
            "old_promo_signups.email": "contact"}


def snap(tables=None, personal=None, at="2026-12-20T21:00:00+00:00"):
    return {"at": at, "tables": copy.deepcopy(tables or TABLES), "personal": dict(personal if personal is not None else PERSONAL)}


class Refs(unittest.TestCase):
    def test_every_table_and_column_the_setup_reads(self):
        by = {(r["table"], r["column"]): r for r in REFS}
        self.assertEqual(by[("profiles", "id")]["uses"][0], "person")
        self.assertIn("links", by[("bookings", "user_id")]["uses"])
        self.assertIn("activity", by[("bookings", "user_id")]["uses"])
        self.assertEqual(by[("booking_guests", "booking_id")]["pages"], ["retention"])
        self.assertEqual(by[("profiles", "consented_at")]["pages"], ["consent"])
        self.assertEqual(by[("reviews", "comment")]["pages"], ["datamap"])
        self.assertEqual(len(by), len(REFS), "one entry per column")


class Compare(unittest.TestCase):
    def test_nothing_changed(self):
        self.assertEqual(sw.compare(snap(), snap(), REFS), [])

    def test_the_first_scan_is_the_baseline(self):
        self.assertEqual(sw.compare(snap(), None, REFS), [])

    def test_a_renamed_column_is_guessed(self):
        t = copy.deepcopy(TABLES)
        t["profiles"] = [c if c != "phone" else "phone_number" for c in t["profiles"]]
        ch = sw.compare(snap(t), snap(), REFS)
        self.assertEqual([(c["type"], c["table"], c["column"], c["to"]) for c in ch], [("renamed_column", "profiles", "phone", "phone_number")])
        self.assertEqual(ch[0]["severity"], "high")
        self.assertEqual(ch[0]["pages"], ["consent", "datamap", "retention"])
        self.assertIn("the people table", ch[0]["text"])

    def test_a_dropped_column_with_no_lookalike(self):
        t = copy.deepcopy(TABLES)
        t["profiles"].remove("consented_at")
        ch = sw.compare(snap(t), snap(), REFS)
        self.assertEqual([(c["type"], c["column"], c["pages"]) for c in ch], [("missing_column", "consented_at", ["consent"])])

    def test_a_renamed_and_a_missing_table(self):
        t = copy.deepcopy(TABLES)
        t["guests_on_booking"] = t.pop("booking_guests")
        t.pop("reviews")
        ch = {c["type"]: c for c in sw.compare(snap(t), snap(), REFS)}
        self.assertEqual(ch["renamed_table"]["to"], "guests_on_booking")
        self.assertEqual(ch["missing_table"]["table"], "reviews")
        self.assertNotIn("new_table", ch, "the renamed table isn't also reported as new")

    def test_news_the_setup_doesnt_read(self):
        t = copy.deepcopy(TABLES)
        t.pop("old_promo_signups")
        t["rooms"].append("manager_phone")
        t["loyalty_members"] = ["id", "email", "dob"]
        p = {k: v for k, v in PERSONAL.items() if not k.startswith("old_promo")}
        p.update({"rooms.manager_phone": "contact", "loyalty_members.email": "contact", "loyalty_members.dob": "other"})
        ch = {c["type"]: c for c in sw.compare(snap(t, p), snap(), REFS)}
        self.assertEqual(set(ch), {"dropped_table", "new_table", "new_personal"})
        self.assertEqual((ch["dropped_table"]["severity"], ch["dropped_table"]["pages"]), ("medium", ["datamap"]))
        self.assertIn("2 personal columns", ch["new_table"]["text"])
        self.assertEqual(ch["new_personal"]["column"], "manager_phone", "columns of the new table aren't listed again")


class Report(unittest.TestCase):
    def test_open_changes_limit_pages_until_dealt_with(self):
        t = copy.deepcopy(TABLES)
        t["profiles"].remove("consented_at")
        t["rooms"].append("manager_phone")
        p = dict(PERSONAL, **{"rooms.manager_phone": "contact"})
        rep = sw.report(snap(t, p), snap(), REFS, [])
        self.assertEqual(rep["open"], 2)
        self.assertEqual(sorted(rep["limited_pages"]), ["consent", "datamap"])
        fix = {c["type"]: c["fix"] for c in rep["changes"]}
        self.assertEqual(fix, {"missing_column": "edit", "new_personal": "confirm"})
        rep2 = sw.report(snap(t, p), snap(), REFS, ["new_personal:rooms:manager_phone:"])
        self.assertEqual(sorted(rep2["limited_pages"]), ["consent"], "confirmed news no longer limits the data map")
        rep3 = sw.report(snap(t, p), snap(), REFS, [c["id"] for c in rep["changes"]])
        self.assertEqual(rep3["open"], 1, "what the setup reads can't be confirmed away: Edit setup has to change it")

    def test_no_scan_yet(self):
        self.assertEqual(sw.report(None, None, REFS, [])["open"], 0)


class Plan(unittest.TestCase):
    FACTS = {"database": {"state": "connected", "tables": 7, "kind": "PostgreSQL"}, "app_logs": {"state": "connected", "last_ago": "now"},
             "db_logs": {"state": "off"}, "db_activity": {"state": "off"}, "people": "Customers", "consent_mapping": True,
             "erasure_columns": True, "activity_signals": True, "retention_rules": True,
             "detectors": [{"id": f"D{i}", "source": "activity_logs"} for i in range(1, 8)]}

    def test_pages_become_limited_and_the_plan_stays_valid(self):
        t = copy.deepcopy(TABLES)
        t["profiles"].remove("consented_at")
        rep = sw.report(snap(t), snap(), REFS, [])
        plan = page_plan.build_plan({**self.FACTS, "schema_changes": sw.plan_facts(rep)}, "2026-12-21T00:00:00+00:00", "nightly")
        self.assertEqual(page_plan.check_page_plan(plan), [])
        pages = {p["id"]: p for p in plan["pages"]}
        self.assertEqual(pages["consent"]["state"], "limited")
        self.assertEqual(pages["consent"]["off"][0]["part"], "schema_change")
        self.assertIn("profiles.consented_at isn't in the database", pages["consent"]["off"][0]["text"])
        self.assertEqual(pages["retention"]["state"], "full")

    def test_unavailable_and_always_full_pages_stay_as_they_are(self):
        facts = {**self.FACTS, "people": None, "schema_changes": [{"pages": ["consent", "iam"], "text": "The database changed: x"}]}
        pages = {p["id"]: p for p in page_plan.build_plan(facts, "2026-12-21T00:00:00+00:00", "nightly")["pages"]}
        self.assertEqual(pages["consent"]["state"], "unavailable")
        self.assertEqual(pages["iam"]["state"], "full")

    def test_long_lists_are_summed_up(self):
        f = sw.plan_facts({"limited_pages": {"datamap": ["New personal data: a.b (contact)"] * 5}})
        self.assertEqual(f, [{"pages": ["datamap"], "text": "The database changed: New personal data: a.b (contact) (+4 more)"}])


class Storage(unittest.TestCase):
    def test_baseline_confirm_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = sw.Store(Path(tmp))
            rep_of = lambda cur, base, ok: sw.report(cur, base, REFS, ok)
            self.assertEqual(st.save_scan(snap(), rep_of)["open"], 0)
            self.assertEqual(st.baseline["at"], snap()["at"], "the first scan is the baseline")
            t = copy.deepcopy(TABLES)
            t["rooms"].append("manager_phone")
            t["profiles"].remove("consented_at")
            later = snap(t, dict(PERSONAL, **{"rooms.manager_phone": "contact"}), at="2026-12-21T21:00:00+00:00")
            rep = st.save_scan(later, rep_of)
            self.assertEqual(rep["open"], 2)
            self.assertEqual(st.confirm(["missing_column:profiles:consented_at:", "nope"], rep), [], "only news can be confirmed")
            self.assertEqual(st.confirm(["new_personal:rooms:manager_phone:"], rep), ["new_personal:rooms:manager_phone:"])
            self.assertEqual(st.baseline["at"], later["at"], "nothing left to confirm: the latest scan is the new baseline")
            self.assertEqual(st.confirmed, [])
            self.assertEqual(rep_of(st.latest, st.baseline, st.confirmed)["open"], 1)
            self.assertEqual([h["open"] for h in st.history()], [0, 2])
            self.assertNotIn("@", (Path(tmp) / "latest.json").read_text(encoding="utf-8"), "names only")


class Due(unittest.TestCase):
    def at(self, s):
        return datetime.fromisoformat(s).astimezone(timezone.utc)

    def test_once_a_day_after_the_hour(self):
        self.assertTrue(sw.due(None, self.at("2026-12-22T10:00:00+05:30")))
        self.assertFalse(sw.due("2026-12-22T02:05:00+05:30", self.at("2026-12-22T23:00:00+05:30")))
        self.assertTrue(sw.due("2026-12-22T02:05:00+05:30", self.at("2026-12-23T02:01:00+05:30")))
        self.assertFalse(sw.due("2026-12-22T02:05:00+05:30", self.at("2026-12-23T01:30:00+05:30")), "not before 2 am")
        self.assertTrue(sw.due("2026-12-20T03:00:00+05:30", self.at("2026-12-22T01:30:00+05:30")), "missed a night: run now")


if __name__ == "__main__":
    unittest.main(verbosity=1)
