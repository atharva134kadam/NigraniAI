"""Tests for db_scan.py (scan version 2). Run from the dashboard folder:

    python consent_service/test_db_scan.py

No database: the samples are made up here. The live checks against the clinic databases are in
tests/test_setup_api.py (SETUP_TEST_DB=1).
"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_scan  # noqa: E402
import pii_engine  # noqa: E402


def aadhaar(i):
    """A made-up number that passes the Verhoeff check (not a real person's)."""
    body = f"{2345678 + i * 7919:011d}"[-11:]
    body = "2" + body[1:]
    return next(body + d for d in "0123456789" if pii_engine.verhoeff_ok(body + d))


def col(*names):
    return [{"name": n, "type": "text"} for n in names]


def born(years_ago):
    t = date.today()
    return f"{t.year - years_ago}-{t.month:02d}-01"


SCHEMA = {
    "guests": col("id", "full_name", "contact", "id_no", "date_of_birth", "gender", "auth_user_id"),
    "bookings": col("id", "guest_id", "room_id", "special_request", "created_at"),
    "rooms": col("id", "name", "description"),
    "amenities": col("id", "name"),
    "staff": col("id", "name", "role"),
    "housekeeping_tasks": col("id", "room_id", "created_by", "notes"),
    "medical_notes": col("id", "guest_id", "allergy", "text_body"),
}
FKS = [{"table": "bookings", "column": "guest_id", "ref_table": "guests", "ref_column": "id"},
       {"table": "bookings", "column": "room_id", "ref_table": "rooms", "ref_column": "id"},
       {"table": "medical_notes", "column": "guest_id", "ref_table": "guests", "ref_column": "id"},
       {"table": "housekeeping_tasks", "column": "room_id", "ref_table": "rooms", "ref_column": "id"}] + \
      [{"table": "housekeeping_tasks", "column": "created_by", "ref_table": "staff", "ref_column": "id"}]
NAMES = ["Asha Rao", "Vikram Shah", "Meera Iyer", "Rohan Das", "Kavya Nair", "Arjun Mehta"]
SAMPLES = {
    "guests": [{"id": i, "full_name": NAMES[i % 6], "contact": f"guest{i}@example.com", "id_no": aadhaar(i),
                "date_of_birth": born(9 if i < 2 else 30 + i), "gender": "F" if i % 2 else "male", "auth_user_id": f"u{i}"}
               for i in range(30)],
    "bookings": [{"id": i, "guest_id": i, "room_id": 1, "special_request": "Late check-in please, arriving by the night train",
                  "created_at": "2026-12-01"} for i in range(30)],
    "rooms": [{"id": i, "name": n, "description": "Sea facing room with a balcony and two beds"}
              for i, n in enumerate(["Ocean View", "Garden Suite", "Deluxe King", "Royal Heritage"])],
    "amenities": [{"id": 1, "name": "Swimming Pool"}, {"id": 2, "name": "Spa Room"}],
    "staff": [{"id": i, "name": n, "role": "housekeeping"} for i, n in enumerate(NAMES)],
    "housekeeping_tasks": [{"id": i, "room_id": 1, "created_by": i % 6, "notes": "Replace towels"} for i in range(40)],
    "medical_notes": [{"id": i, "guest_id": i, "allergy": "peanuts", "text_body": "Asthma, carries an inhaler"} for i in range(5)],
}


class Scan(unittest.TestCase):
    def setUp(self):
        self.d = db_scan.scan(SCHEMA, FKS, SAMPLES, {t: {"rows": len(r), "exact": True} for t, r in SAMPLES.items()})
        self.cols = {(p["table"], p["column"]): p for p in self.d["personal_columns"]}
        self.off = {(x["table"], x["column"]): x["why"] for x in self.d["not_personal"]}

    def test_values_find_what_names_miss(self):
        self.assertEqual(self.cols[("guests", "contact")]["kind"], "email", "a column called contact holding emails")
        gov = self.cols[("guests", "id_no")]
        self.assertEqual((gov["kind"], gov["category"]), ("government_id", "government_id"))
        self.assertIn("Verhoeff", gov["evidence"][0])
        self.assertEqual(gov["sampled"], 30)

    def test_names_on_rooms_and_products_are_not_people(self):
        for key in [("rooms", "name"), ("amenities", "name")]:
            self.assertNotIn(key, self.cols)
            self.assertIn(key, self.off)
        self.assertNotIn(("rooms", "description"), self.cols, "a room's description is not about a person")
        self.assertEqual(self.cols[("staff", "name")]["kind"], "name", "staff are people too")
        self.assertEqual(self.cols[("guests", "full_name")]["category"], "name")
        tables = {t["name"]: t for t in self.d["tables"]}
        self.assertFalse(tables["rooms"]["personal"])
        self.assertTrue(tables["bookings"]["personal"])
        self.assertFalse(tables["bookings"]["about_people"])

    def test_age_gender_health_and_children(self):
        self.assertEqual(self.cols[("guests", "gender")]["kind"], "gender")
        dob = self.cols[("guests", "date_of_birth")]
        self.assertEqual(dob["category"], "children")
        self.assertIn("2 of 30 sampled people are under 18", " ".join(dob["evidence"]))
        self.assertEqual(self.cols[("medical_notes", "allergy")]["category"], "health")
        self.assertEqual(self.cols[("medical_notes", "text_body")]["category"], "health", "text in a medical table about a person")
        self.assertEqual(self.cols[("bookings", "special_request")]["category"], "free_text")

    def test_people_ranked_by_email_phone_and_sign_in(self):
        ranked = [c["table"] for c in self.d["principal_candidates"]]
        self.assertEqual(ranked[0], "guests", "the staff table has more links pointing at it, but no email or sign-in")
        self.assertIn("a sign-in link", self.d["principal_candidates"][0]["reason"])

    def test_no_value_leaves_the_scan(self):
        out = json.dumps(self.d)
        for rows in SAMPLES.values():
            for r in rows:
                for k, v in r.items():
                    if isinstance(v, str) and len(v) > 6 and k not in ("created_at", "role"):     # role's value is in a table name
                        self.assertNotIn(v, out, f"{k} value leaked")

    def test_names_only_without_samples(self):
        d = db_scan.scan(SCHEMA, FKS)
        cols = {(p["table"], p["column"]): p for p in d["personal_columns"]}
        self.assertFalse(d["scan"]["values_sampled"])
        self.assertNotIn(("rooms", "name"), cols)
        self.assertNotIn(("guests", "contact"), cols, "without values a column called contact can't be told apart")
        self.assertNotIn("sampled", cols[("guests", "full_name")])
        self.assertEqual(d["principal_candidates"][0]["table"], "guests")

    def test_unreadable_tables_fall_back_to_names(self):
        s = dict(SAMPLES, guests=[])
        d = db_scan.scan(SCHEMA, FKS, s, errors={"guests": "InsufficientPrivilege"})
        self.assertEqual(d["scan"]["tables_unreadable"], ["guests"])
        self.assertEqual(next(t for t in d["tables"] if t["name"] == "guests")["sample_error"], "InsufficientPrivilege")
        self.assertIn(("guests", "gender"), {(p["table"], p["column"]) for p in d["personal_columns"]})


class ReadSamples(unittest.TestCase):
    def test_reads_at_most_200_rows_and_survives_errors(self):
        calls = []

        class Conn:
            def estimate(self, t):
                return {"rows": 5, "exact": True}

            def select(self, t, columns, limit=None):
                calls.append((t, limit))
                if t == "secret":
                    raise PermissionError("no")
                return [{"id": 1}]
        rows, est, errors = db_scan.read_samples(Conn(), {"a": [], "secret": []})
        self.assertEqual(sorted(calls), [("a", 200), ("secret", 200)])
        self.assertEqual((rows["a"], rows["secret"], errors), ([{"id": 1}], [], {"secret": "PermissionError"}))
        self.assertEqual(est["a"]["rows"], 5)


class NewKinds(unittest.TestCase):
    def test_age_and_gender_need_values_that_fit(self):
        self.assertEqual(pii_engine.score_column("p", "age", "int", [23, 41, 35, 67, 19], person_table=True)["kind"], "age")
        self.assertEqual(pii_engine.score_column("p", "age", "int", [23, 41, 35, 67, 19], person_table=True)["verdict"], "confirmed")
        self.assertEqual(pii_engine.score_column("p", "age", "text", ["new", "old", "x", "y", "z"], person_table=True)["verdict"], "not_personal")
        self.assertEqual(pii_engine.score_column("p", "sex", "text", ["M", "F", "f", "Male", "other"], person_table=True)["kind"], "gender")
        self.assertEqual(pii_engine.score_column("p", "gender", "text", [], person_table=False)["verdict"], "possible")

    def test_name_hints(self):
        for c, k in [("guardian_phone", "guardian"), ("parent_name", "guardian"), ("blood_group", "health"), ("diagnosis", "health"),
                     ("staff_name", "person_name"), ("guest_full_name", "person_name"), ("product_name", None), ("reviewer_name", "person_name"), ("age", "age")]:
            self.assertEqual(pii_engine.name_kind(c), k, c)


if __name__ == "__main__":
    unittest.main(verbosity=1)
