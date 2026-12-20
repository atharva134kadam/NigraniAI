#!/usr/bin/env python3
"""Tests for check_db_activity.py (contract C9). Run: python3 tools/test_check_db_activity.py"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_db_activity import check_row, leftover_values  # noqa: E402

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "contracts", "examples")


def stored():
    with open(os.path.join(EXAMPLES, "db-activity.stored.ndjson"), encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class Examples(unittest.TestCase):
    def test_every_example_row_is_valid(self):
        rows = stored()
        self.assertGreaterEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(check_row(row), [], row["id"])

    def test_examples_cover_each_way_in(self):
        self.assertEqual({r["source"] for r in stored()}, {"app", "pgaudit", "mysql_audit", "supabase_postgres"})

    def test_each_input_has_a_stored_row(self):
        with open(os.path.join(EXAMPLES, "db-activity.input.ndjson"), encoding="utf-8") as f:
            inputs = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(inputs), len(stored()))


def row(**change):
    r = copy.deepcopy(stored()[0])
    r.update(change)
    return r


class Rules(unittest.TestCase):
    def assertProblem(self, r, words):
        problems = check_row(r)
        self.assertTrue(any(words in p for p in problems), f"expected '{words}' in {problems}")

    def test_required_and_lists(self):
        self.assertProblem(row(operation=None), "missing operation")
        self.assertProblem(row(source="kafka"), "source")
        self.assertProblem(row(operation="READ"), "operation")
        self.assertProblem(row(event="query"), "event")
        self.assertProblem(row(level="warning"), "level")
        self.assertProblem(row(kind="db"), "unknown field kind")

    def test_numbers_and_codes(self):
        self.assertProblem(row(row_count=-1), "row_count")
        self.assertProblem(row(duration_ms=1.5), "duration_ms")
        self.assertProblem(row(row_count=True), "row_count")
        self.assertProblem(row(sql_state="42P0"), "sql_state")
        self.assertProblem(row(status="error", sql_state="42501"), "level WARN or ERROR")
        self.assertEqual(check_row(row(status="error", level="ERROR", event="db_error", sql_state="42501")), [])
        self.assertProblem(row(logged_at="yesterday"), "logged_at")

    def test_schema_change_needs_its_kind(self):
        self.assertProblem(row(event="db_schema_change"), "needs schema_change")

    def test_values_left_in_statements(self):
        self.assertProblem(row(sql_template="SELECT * FROM guests WHERE phone = '9876543210'"), "still has values")
        self.assertProblem(row(sql_template="SELECT * FROM guests WHERE id = 812"), "still has values")
        self.assertProblem(row(sql_template="SELECT * FROM guests WHERE id = $1"), "still has values")
        self.assertProblem(row(sql_template="SELECT * FROM t WHERE x IN (1, 2)"), "still has values")

    def test_names_are_not_values(self):
        for ok in ('SELECT col1, "order 2" FROM public.t2 WHERE id = ?',
                   "SELECT * FROM `table 9` LIMIT ?",
                   "ALTER TABLE public.guests ADD COLUMN passport_no varchar(?)"):
            self.assertEqual(leftover_values(ok), [], ok)

    def test_fingerprint_matches_template(self):
        self.assertProblem(row(query_fingerprint="0000000000000000"), "query_fingerprint should be")
        self.assertProblem(row(sql_template=None), "query_fingerprint without sql_template")

    def test_no_raw_statement_or_personal_data(self):
        self.assertProblem(row(details={"statement": "SELECT 1"}), "never stored")
        self.assertProblem(row(message="lookup for asha.patil@gmail.com"), "unmasked email")
        self.assertProblem(row(db_user="9876543210"), "unmasked phone")
        self.assertProblem(row(details={"to": "asha.patil@gmail.com"}), "details has an unmasked email")

    def test_pii_pattern_masked_tag(self):
        masked = dict(pii_masked=True, masked_pii_types=["email"], message="lookup for [EMAIL]")
        self.assertProblem(row(**masked), "needs pii_pattern_masked")
        self.assertEqual(check_row(row(risk_indicators=["pii_pattern_masked"], **masked)), [])
        self.assertProblem(row(risk_indicators=["pii_pattern_masked"]), "only for lines where")
        self.assertProblem(row(pii_masked=True, risk_indicators=["pii_pattern_masked"]), "masked_pii_types is empty")
        self.assertProblem(row(source="test", risk_indicators=["pii_pattern_masked"], **masked), "never get")
        self.assertEqual(check_row(row(source="test", **masked)), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
