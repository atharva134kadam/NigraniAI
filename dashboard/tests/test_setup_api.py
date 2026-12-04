"""Tests for consent_service/setup_api.py (the Setup wizard's backend). Run from the dashboard folder:

    python tests/test_setup_api.py

The first group needs nothing running. The live group runs when SETUP_TEST_DB=1, against the clinic
databases from test-apps/clinic (it needs the drivers from requirements.txt).
"""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DASHBOARD / "consent_service"))
import client_config as cc  # noqa: E402
import setup_api as sa  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_templates import ROOT as TEMPLATES  # noqa: E402

CORE = {k: json.loads((TEMPLATES / "ecommerce" / f"default_{k}.json").read_text(encoding="utf-8")) for k in ("policy", "breach", "datamap")}
HEALTHCARE = json.loads((TEMPLATES / "healthcare" / "template.json").read_text(encoding="utf-8"))
SCHEMA = {
    "patients": [{"name": n, "type": "text"} for n in ("id", "full_name", "email", "mobile", "date_of_birth", "aadhaar_number",
                                                     "privacy_notice_version", "consented_at", "sms_reminders_opt_in",
                                                     "deletion_requested_at", "erased_at", "created_at")],
    "appointments": [{"name": n, "type": "text"} for n in ("id", "patient_id", "doctor_id", "reason", "created_at")],
    "lab_results": [{"name": n, "type": "text"} for n in ("id", "patient_id", "result_text", "created_at")],
    "invoices": [{"name": n, "type": "text"} for n in ("id", "patient_id", "gstin", "paid_at")],
    "patient_logins": [{"name": n, "type": "text"} for n in ("id", "patient_id", "created_at", "expires_at", "revoked")],
    "doctors": [{"name": n, "type": "text"} for n in ("id", "speciality")],
}
FKS = [{"table": t, "column": "patient_id", "ref_table": "patients", "ref_column": "id"} for t in ("appointments", "lab_results", "invoices", "patient_logins")] + \
      [{"table": "appointments", "column": "doctor_id", "ref_table": "doctors", "ref_column": "id"}]
WIZARD_DRAFT = {  # the field names Member 4's wizard sends today
    "step": 8,
    "client": {"name": "Test Clinic", "template": "healthcare", "singular": "Patient", "plural": "Patients", "db_kind": "postgres",
               "db_fields": {"DB_URL": "postgresql://reader:SECRET@db:5432/clinic"}},
    "entity_map": {
        "principal": {"table": "patients", "id": "id", "name": "full_name", "email": "email", "phone": "mobile", "created_at": "created_at"},
        "linked": [{"table": "appointments", "via": "patient_id", "label": "Appointments", "on_erasure": "keep", "hold": "M1"},
                   {"table": "lab_results", "via": "patient_id", "label": "Lab results", "on_erasure": "keep", "hold": "M1"},
                   {"table": "invoices", "via": "patient_id", "label": "Invoices", "on_erasure": "keep", "hold": "L1"}],
        "erasure": {"notice_version": "privacy_notice_version", "consented_at": "consented_at", "marketing_opt_in": "sms_reminders_opt_in",
                    "deletion_requested_at": "deletion_requested_at", "erased_at": "erased_at", "anonymised_name": "Erased patient"},
        "sessions": {"table": "patient_logins", "via": "patient_id", "revoked": "revoked", "expires_at": "expires_at"},
        "activity_signals": [{"table": "appointments", "via": "patient_id", "time": "created_at", "label": "Appointment"}]},
    "policy": {"purposes": []}, "retention": {"rules": []},
    "log_mapping": {"source": "log_service", "fields": {"ts": "logged_at"}, "level_map": {"warning": "WARN"}},
}


class Connecting(unittest.TestCase):
    def test_settings_accept_both_spellings_and_check_kind(self):
        self.assertEqual(sa.connector_settings({"kind": "postgres", "DB_URL": "postgresql://u:p@h/db"}),
                         {"DB_KIND": "postgres", "DB_URL": "postgresql://u:p@h/db"})
        self.assertEqual(sa.connector_settings({"kind": "supabase", "SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_KEY": "k"})["DB_KIND"], "supabase")
        for bad in [{"kind": "oracle"}, {"kind": "postgres", "url": "mysql://x"}, {"kind": "supabase", "url": "http://x", "key": "k"}, "x"]:
            with self.assertRaises(sa.SetupError):
                sa.connector_settings(bad)

    def test_errors_never_echo_passwords(self):
        s = {"DB_KIND": "postgres", "DB_URL": "postgresql://reader:hunter2@db/clinic"}
        self.assertNotIn("hunter2", sa._scrub("could not connect to postgresql://reader:hunter2@db/clinic", s))
        self.assertNotIn("hunter2", sa._scrub("auth failed for mysql://bob:hunter2@x/db", {}))


class Discovering(unittest.TestCase):
    def test_personal_columns_and_principal(self):
        d = sa.describe_schema(SCHEMA, FKS)
        kinds = {(p["table"], p["column"]): p["kind"] for p in d["personal_columns"]}
        self.assertEqual(kinds[("patients", "email")], "email")
        self.assertEqual(kinds[("patients", "aadhaar_number")], "government_id")
        self.assertEqual(kinds[("patients", "consented_at")], "consent")
        self.assertEqual(kinds[("patients", "erased_at")], "erasure")
        self.assertEqual(d["principal_candidates"][0]["table"], "patients")
        personal = {t["name"]: t["personal"] for t in d["tables"]}
        self.assertTrue(personal["invoices"], "a table pointing at the patients holds their data")
        self.assertFalse(personal["doctors"])


class Drafting(unittest.TestCase):
    def setUp(self):
        self.discovered = sa.describe_schema(SCHEMA, FKS)
        self.draft = sa.normalise_draft(copy.deepcopy(WIZARD_DRAFT))

    def test_wizard_names_become_contract_shapes_without_secrets(self):
        d = self.draft
        self.assertEqual(d["client"]["client_id"], "test-clinic")
        self.assertEqual(d["client"]["principal_label"], {"singular": "Patient", "plural": "Patients"})
        self.assertEqual(d["client"]["database"]["kind"], "postgres")
        self.assertEqual(d["client"]["logs"]["source"], "log_service")
        self.assertEqual(d["entity_map"]["erasure"], {"requested_at": "deletion_requested_at", "erased_at": "erased_at",
                                                      "anonymised_name": "Erased patient", "marketing_column": "sms_reminders_opt_in"})
        self.assertEqual(d["consent"], {"notice_version": "privacy_notice_version", "consented_at": "consented_at"})
        self.assertNotIn("SECRET", json.dumps(d), "connection settings never reach the draft")

    def test_checks_names_against_the_database(self):
        self.assertEqual(sa.check_draft(self.draft, [HEALTHCARE], self.discovered), [])
        bad = copy.deepcopy(self.draft)
        bad["entity_map"]["principal"]["email"] = "email_address"
        bad["entity_map"]["linked"][0]["table"] = "visits"
        problems = sa.check_draft(bad, [HEALTHCARE], self.discovered)
        self.assertIn("column patients.email_address was not found in the database", problems)
        self.assertIn("table 'visits' was not found in the database", problems)
        bad = copy.deepcopy(self.draft)
        del bad["entity_map"]["linked"][0]["hold"]
        self.assertTrue(any("hold" in p for p in sa.check_draft(bad, [HEALTHCARE], self.discovered)))

    def test_rule_sets_and_the_legal_floor(self):
        sets = sa.build_rule_sets(self.draft, HEALTHCARE, self.discovered, CORE)
        floor = sa.build_rule_sets({**self.draft, "policy": {}, "retention": {}}, HEALTHCARE, self.discovered, CORE)
        self.assertEqual(sa.baseline_problems(sets, floor), [])
        ret = {r["id"]: r for r in sets["retention"]["rules"]}
        self.assertEqual((ret["M1"]["table"], ret["M1b"]["table"]), ("appointments", "lab_results"), "one rule per matching table")
        self.assertEqual(ret["L1"]["clock_column"], "paid_at", "invoices have no created_at")
        self.assertEqual(ret["E1"]["steps"], ["anonymise_profile", "replace_email", "remove_phone", "marketing_off", "revoke_sessions"])
        rules = {r["id"]: r for r in sets["policy"]["rules"]}
        self.assertEqual(rules["R5"]["params"]["notice"], "privacy_notice", "no ShopSmart 'terms' notice")
        self.assertEqual(rules["R8"]["params"]["tables"], ["patients"])
        self.assertEqual(sets["breach"]["organisation"], "Test Clinic")
        self.assertEqual([d["id"] for d in sets["breach"]["detectors"]], ["D1", "D2", "D3", "D4", "D5", "D6", "D7"])

        weaker = copy.deepcopy(self.draft)
        weaker["retention"] = {"rules": [dict(r, keep={"n": 1, "unit": "years"}) if r["id"] == "M1" else r for r in HEALTHCARE["retention"]]}
        issues = sa.baseline_problems(sa.build_rule_sets(weaker, HEALTHCARE, self.discovered, CORE), floor)
        self.assertTrue(any("M1" in i and "at least 3 years" in i for i in issues), issues)

    def test_activation_writes_a_folder_that_loads(self):
        sets = sa.build_rule_sets(self.draft, HEALTHCARE, self.discovered, CORE)
        with tempfile.TemporaryDirectory() as tmp:
            target = sa.write_client(Path(tmp), self.draft, sets)
            cfg = cc.load_client(target)
            self.assertEqual(cfg["client"]["name"], "Test Clinic")
            for kind in ("policy", "retention", "breach", "datamap"):
                self.assertEqual(cc.starting_file(cfg, f"default_{kind}.json").resolve(), (target / f"default_{kind}.json").resolve())
            with self.assertRaises(sa.SetupError):
                sa.write_client(Path(tmp), self.draft, sets)          # never replaces an existing client
            lines = sa.env_lines(self.draft, target, Path(tmp))
            self.assertIn("SHOP_DB_URL=<the read-only connection URL you tested>", lines)
            self.assertFalse(any("SECRET" in x for x in lines))


@unittest.skipUnless(os.getenv("SETUP_TEST_DB") == "1", "set SETUP_TEST_DB=1 with test-apps/clinic running")
class Live(unittest.TestCase):
    def test_against_the_clinic(self):
        reader = {"kind": "postgres", "url": "postgresql://nigrani_reader:reader_secret@127.0.0.1:54320/clinic"}
        self.assertIs(sa.test_db(reader)["read_only"], True)
        admin = sa.test_db({"kind": "postgres", "url": "postgresql://nigrani_admin:admin_secret@127.0.0.1:54320/clinic"})
        self.assertIs(admin["read_only"], False)
        self.assertIn("GRANT SELECT", admin["read_only_sql"])
        self.assertIs(sa.test_db({"kind": "mysql", "url": "mysql://nigrani_reader:reader_secret@127.0.0.1:33061/clinic"})["read_only"], True)
        with tempfile.TemporaryDirectory() as tmp:
            d = sa.discover(reader, Path(tmp))
            self.assertEqual(d["principal_candidates"][0]["table"], "patients")
            self.assertNotIn("reader_secret", (Path(tmp) / "setup" / "discover.json").read_text(encoding="utf-8"))
        with self.assertRaises(sa.SetupError) as e:
            sa.test_db({"kind": "postgres", "url": "postgresql://nigrani_reader:WRONGPASS@127.0.0.1:54320/clinic"})
        self.assertNotIn("WRONGPASS", str(e.exception))


if __name__ == "__main__":
    unittest.main(verbosity=1)
