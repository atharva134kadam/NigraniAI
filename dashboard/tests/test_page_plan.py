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


if __name__ == "__main__":
    unittest.main(verbosity=1)
