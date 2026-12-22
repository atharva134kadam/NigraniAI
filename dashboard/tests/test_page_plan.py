"""Tests for consent_service/page_plan.py (contract C7). Run from the dashboard folder:

    python tests/test_page_plan.py
"""

import copy
import json
import sys
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DASHBOARD / "consent_service"))
import page_plan as pp  # noqa: E402

EXAMPLE = json.loads((DASHBOARD.parent / "docs/contracts/examples/page-plan.hotel.json").read_text(encoding="utf-8"))


class PagePlan(unittest.TestCase):
    def problems(self, change):
        d = copy.deepcopy(EXAMPLE)
        change(d)
        return " | ".join(pp.check_page_plan(d))

    def page(self, d, pid):
        return next(p for p in d["pages"] if p["id"] == pid)

    def test_example_is_valid(self):
        self.assertEqual(pp.check_page_plan(EXAMPLE), [])

    def test_states_match_their_reasons(self):
        self.assertIn("a full page has nothing missing", self.problems(
            lambda d: self.page(d, "telemetry").update(state="full")))
        self.assertIn("an unavailable page says what is missing", self.problems(
            lambda d: self.page(d, "anomaly").update(state="unavailable")))
        self.assertIn("a limited page lists what is off", self.problems(
            lambda d: self.page(d, "consent").update(state="limited")))
        self.assertIn("iam is always full", self.problems(
            lambda d: self.page(d, "iam").update(state="limited", off=[{"part": "x", "text": "y", "fix_step": "logs"}])))

    def test_every_page_source_and_detector_once(self):
        self.assertIn("$.pages: must list each page once", self.problems(lambda d: d["pages"].pop()))
        self.assertIn("$.sources: must list each", self.problems(lambda d: d["sources"].pop()))
        self.assertIn("$.detectors: must list each", self.problems(lambda d: d["detectors"].pop()))

    def test_reasons_use_the_vocabulary(self):
        self.assertIn("need: must be one of", self.problems(
            lambda d: self.page(d, "consent")["missing"][0].update(need="consent")))
        self.assertIn("fix_step: must be one of", self.problems(
            lambda d: self.page(d, "consent")["missing"][0].update(fix_step="wizard")))
        self.assertIn("text: must be non-empty", self.problems(
            lambda d: self.page(d, "consent")["missing"][0].update(text="")))
        self.assertIn("a detector that is off says what is missing", self.problems(
            lambda d: d["detectors"][2].update(missing=[])))
        self.assertIn("unknown key", self.problems(lambda d: d.update(client="hotel")))


DETECTORS = [{"id": f"D{i}", "source": "database_logs" if i in (4, 6) else "activity_logs"} for i in range(1, 8)]
FULL = {"database": {"state": "connected", "tables": 12, "kind": "Supabase"},
        "app_logs": {"state": "connected", "last_ago": "1 minute ago"}, "db_logs": {"state": "off"},
        "db_activity": {"state": "connected", "last_ago": "2 minutes ago"}, "people": "Customers",
        "consent_mapping": True, "erasure_columns": True, "activity_signals": True, "retention_rules": True,
        "detectors": DETECTORS}


class BuildPlan(unittest.TestCase):
    def plan(self, **change):
        f = copy.deepcopy(FULL)
        f.update(change)
        out = pp.build_plan(f, "2026-12-06T10:00:00Z", "start")
        self.assertEqual(pp.check_page_plan(out), [], "every built plan follows C7")
        return {p["id"]: p for p in out["pages"]}, {d["id"]: d for d in out["detectors"]}, out

    def test_everything_connected(self):
        pages, dets, out = self.plan()
        self.assertEqual({p["state"] for p in pages.values()}, {"full"})
        self.assertTrue(all(d["on"] for d in dets.values()))
        self.assertEqual(out["sources"][0]["text"], "Reading 12 tables, read-only (Supabase)")

    def test_like_the_hotel(self):
        pages, dets, _ = self.plan(app_logs={"state": "off"}, db_activity={"state": "off"}, consent_mapping=False,
                                   erasure_columns=False)
        self.assertEqual(pages["telemetry"]["state"], "unavailable")
        self.assertEqual(pages["consent"]["missing"][0]["need"], "consent_mapping")
        self.assertEqual([o["part"] for o in pages["retention"]["off"]], ["erasure_tracking"])
        self.assertEqual(pages["breach"]["missing"][0]["need"], "app_logs", "no log source at all")
        self.assertEqual(pages["anomaly"]["state"], "unavailable")
        self.assertFalse(any(d["on"] for d in dets.values()))

    def test_only_app_logs(self):
        pages, dets, _ = self.plan(db_activity={"state": "off"})
        self.assertEqual([d for d in dets if not dets[d]["on"]], ["D4", "D6"])
        self.assertEqual(pages["breach"]["off"][0]["text"], "2 of 8 checks are off: see the list")
        self.assertEqual(pages["datamap"]["off"][0]["part"], "who_reads")

    def test_unnamed_event_turns_its_detector_off(self):
        f = copy.deepcopy(FULL)
        for d in f["detectors"]:
            if d["id"] == "D5":
                d["event"] = "A staff member opened the full list of people at once"
        out = pp.build_plan(f, "2026-12-06T10:00:00Z", "edit")
        self.assertEqual(pp.check_page_plan(out), [])
        d5 = next(d for d in out["detectors"] if d["id"] == "D5")
        self.assertFalse(d5["on"])
        self.assertEqual([(m["need"], m["fix_step"]) for m in d5["missing"]], [("event_mapping", "pages")])
        self.assertIn("opened the full list", d5["missing"][0]["text"])
        breach = next(p for p in out["pages"] if p["id"] == "breach")
        self.assertEqual((breach["state"], breach["off"][0]["fix_step"]), ("limited", "pages"))

    def test_unnamed_event_and_no_logs_lists_both(self):
        dets_in = [dict(d, event="list viewed") if d["id"] == "D5" else d for d in copy.deepcopy(FULL["detectors"])]
        pages, dets, _ = self.plan(app_logs={"state": "off"}, detectors=dets_in)
        self.assertEqual([m["need"] for m in dets["D5"]["missing"]], ["app_logs", "event_mapping"])

    def test_database_down_and_no_people(self):
        pages, _, out = self.plan(database={"state": "error", "tables": 0, "kind": "MySQL"})
        self.assertEqual(pages["consent"]["missing"][0]["fix_step"], "connect")
        self.assertEqual(pages["retention"]["missing"][0]["need"], "database")
        self.assertEqual(out["sources"][0]["state"], "error")
        pages, _, _ = self.plan(people=None)
        self.assertEqual(pages["retention"]["missing"][0]["need"], "people")

    def test_children_found_but_no_age_column(self):
        pages, _, _ = self.plan(children={"found": True, "checked": False})
        self.assertEqual(pages["consent"]["state"], "limited")
        self.assertEqual((pages["consent"]["off"][0]["part"], pages["consent"]["off"][0]["fix_step"]), ("children", "consent"))
        for kids in ({"found": True, "checked": True}, {"found": False, "checked": False}):
            self.assertEqual(self.plan(children=kids)[0]["consent"]["state"], "full")

    def test_template_checks_follow_their_sources(self):
        dets = DETECTORS + [{"id": "T1", "source": "database_logs"}, {"id": "T3", "source": "activity_logs", "event": "Staff exported the guest register"}]
        _, d, out = self.plan(detectors=dets, db_activity={"state": "off"})
        self.assertEqual((d["T1"]["on"], d["T1"]["missing"][0]["need"]), (False, "db_activity"))
        self.assertEqual(d["T3"]["missing"][0]["need"], "event_mapping")
        bad = copy.deepcopy(out)
        bad["detectors"][-2]["id"] = "X1"
        self.assertIn("then any template checks", " | ".join(pp.check_page_plan(bad)))

    def test_waiting_and_ago(self):
        _, _, out = self.plan(app_logs={"state": "waiting"})
        self.assertEqual(out["sources"][1]["text"], "Set up, no app log lines yet")
        self.assertEqual([pp.ago(s) for s in (5, 60, 7200, 3 * 86400)], ["just now", "1 minute ago", "2 hours ago", "3 days ago"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
