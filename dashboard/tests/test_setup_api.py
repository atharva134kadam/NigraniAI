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
import dpdp_baseline  # noqa: E402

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

    def test_supabase_login_is_preferred_over_the_api(self):
        login = "postgresql://nigrani_reader.abc:pw@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
        for body in ({"kind": "supabase", "db_url": login}, {"kind": "supabase", "url": login},
                     {"kind": "supabase", "db_url": login, "supabase_url": "https://abc.supabase.co", "service_key": "k"}):
            self.assertEqual(sa.connector_settings(body), {"DB_KIND": "supabase", "DB_URL": login}, body)
        with self.assertRaises(sa.SetupError):
            sa.connector_settings({"kind": "supabase", "db_url": "https://abc.supabase.co"})
        d = {"client": {"database": {"env_prefix": "SHOP_", "kind": "supabase"}}}
        self.assertEqual(sa.env_updates(d, Path("/x/clients/hotel"), Path("/x/dashboard"), {"DB_KIND": "supabase", "DB_URL": login}),
                         {"NIGRANI_CLIENT_DIR": "../clients/hotel", "SHOP_DB_KIND": "supabase", "SHOP_DB_URL": login})
        self.assertIn("SHOP_DB_URL=<the read-only connection URL you tested>", sa.env_lines(d, Path("/x/c"), Path("/x/d")))
        self.assertIn("SHOP_SUPABASE_SERVICE_KEY=<the key you tested>", sa.env_lines(d, Path("/x/c"), Path("/x/d"), supabase_api=True))
        self.assertNotIn("pw", sa._scrub(f"could not connect to {login}", {"DB_URL": login}))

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

    def test_supabase_log_settings_in_the_draft(self):
        raw = copy.deepcopy(WIZARD_DRAFT)
        raw["client"]["logs"] = {"source": "log_service", "supabase": {"project_ref": "abcdefghijklmnopqrst", "logs": ["api"], "token": "sbp_x"}}
        d = sa.normalise_draft(raw)
        self.assertEqual(d["client"]["logs"]["supabase"], {"project_ref": "abcdefghijklmnopqrst", "logs": ["api"], "every_seconds": 60, "backfill_hours": 1})
        self.assertNotIn("sbp_x", json.dumps(d), "only the known fields are kept")
        raw["client"]["logs"]["source"] = "guardrail_tables"
        self.assertNotIn("supabase", sa.normalise_draft(raw)["client"]["logs"], "only with the log service")
        raw["client"]["logs"] = {"source": "log_service", "supabase": {"project_ref": "BAD"}}
        problems = sa.check_draft(sa.normalise_draft(raw), [], None)
        self.assertTrue(any("project_ref" in p for p in problems), problems)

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


HOTEL_EM = json.loads((DASHBOARD.parent / "docs" / "contracts" / "examples" / "entity-map.hotel.json").read_text(encoding="utf-8"))
HOTEL_SCHEMA = {
    "profiles": [{"name": n, "type": "text"} for n in ("id", "full_name", "email", "phone", "avatar_url", "created_at")],
    "booking_guests": [{"name": n, "type": "text"} for n in ("id", "booking_id", "full_name", "email", "phone", "id_number", "age", "gender", "created_at")],
    "bookings": [{"name": n, "type": "text"} for n in ("id", "user_id", "room_id", "special_request", "created_at")],
    "payments": [{"name": n, "type": "text"} for n in ("id", "user_id", "booking_id", "gateway_payment_id", "created_at")],
    "reviews": [{"name": n, "type": "text"} for n in ("id", "user_id", "room_id", "comment", "created_at")],
    "rooms": [{"name": n, "type": "text"} for n in ("id", "name", "room_type_id")],
    "room_types": [{"name": n, "type": "text"} for n in ("id", "name")],
}
HOTEL_FKS = [{"table": "bookings", "column": "user_id", "ref_table": "profiles", "ref_column": "id"},
             {"table": "payments", "column": "user_id", "ref_table": "profiles", "ref_column": "id"},
             {"table": "reviews", "column": "user_id", "ref_table": "profiles", "ref_column": "id"},
             {"table": "booking_guests", "column": "booking_id", "ref_table": "bookings", "ref_column": "id"},
             {"table": "bookings", "column": "room_id", "ref_table": "rooms", "ref_column": "id"},
             {"table": "rooms", "column": "room_type_id", "ref_table": "room_types", "ref_column": "id"}]


def hotel_draft():
    return {"step": 9, "client": {"name": "Test Hotel", "template": "healthcare", "singular": "Customer", "plural": "Customers",
                                  "db_kind": "supabase"},
            "entity_map": copy.deepcopy(HOTEL_EM), "consent": {}, "policy": {"purposes": []}, "retention": {"rules": []},
            "log_mapping": {"source": "log_service"}}


class VersionTwoDrafts(unittest.TestCase):
    """Wizard steps 3-5: several kinds of people, links through middle tables, a category on each column."""

    def setUp(self):
        self.discovered = sa.describe_schema(HOTEL_SCHEMA, HOTEL_FKS)
        self.draft = sa.normalise_draft(hotel_draft())

    def test_kept_as_version_2(self):
        self.assertEqual(self.draft["entity_map"]["config_version"], 2)
        self.assertEqual(self.draft["entity_map"]["people"][1]["id"], "guest")
        self.assertEqual(sa._files(self.draft)["entity-map.json"]["config_version"], 2)
        self.assertEqual(sa.check_draft(self.draft, [{"id": "healthcare"}], self.discovered), [])

    def test_the_contract_example_draft_is_valid(self):
        ex = json.loads((DASHBOARD.parent / "docs" / "contracts" / "examples" / "setup-draft.hotel.json").read_text(encoding="utf-8"))
        d = sa.normalise_draft(ex)
        self.assertEqual(sa.check_draft(d, [{"id": "ecommerce"}], self.discovered), [])
        self.assertEqual(sa.event_problems(d["events"], CORE["breach"]["events"]), [])

    def test_every_hop_is_checked_against_the_database(self):
        d = copy.deepcopy(self.draft)
        d["entity_map"]["links"][3]["path"][0]["column"] = "booking_ref"
        self.assertEqual(sa.check_draft(d, [{"id": "healthcare"}], self.discovered),
                         ["column booking_guests.booking_ref was not found in the database"])
        d = copy.deepcopy(self.draft)
        d["entity_map"]["personal_data"].append({"table": "guests", "column": "x", "category": "name"})
        self.assertIn("table 'guests' was not found in the database", sa.check_draft(d, [{"id": "healthcare"}], self.discovered))

    def test_paths_must_end_at_the_person(self):
        d = copy.deepcopy(self.draft)
        d["entity_map"]["links"][3]["path"] = d["entity_map"]["links"][3]["path"][:1]
        problems = sa.check_draft(d, [{"id": "healthcare"}], self.discovered)
        self.assertEqual(len(problems), 1)
        self.assertIn("the last hop must end at the person", problems[0])
        d["entity_map"]["personal_data"][0]["category"] = "secret"
        self.assertTrue(sa.check_draft(d, [{"id": "healthcare"}], self.discovered))

    def test_rules_from_a_version_2_map(self):
        sets = sa.build_rule_sets(self.draft, HEALTHCARE, self.discovered, CORE)
        self.assertEqual(set(sets["datamap"]["tables"]), {"profiles", "booking_guests", "bookings", "payments", "reviews"})
        er = next(r for r in sets["retention"]["rules"] if r["type"] == "erasure")
        self.assertIn("delete_guests_on_their_bookings", er["steps"], "a link through a middle table is erased too")
        self.assertEqual([a["table"] for a in sets["policy"]["activities"]], ["bookings", "payments", "reviews"],
                         "consent activities: one-hop links only (two hops can't be expressed there yet)")
        self.assertEqual(sets["policy"]["principal"], {"table": "profiles", "id_column": "id"})

    def test_activation_writes_a_version_2_folder(self):
        sets = sa.build_rule_sets(self.draft, HEALTHCARE, self.discovered, CORE)
        with tempfile.TemporaryDirectory() as tmp:
            target = sa.write_client(Path(tmp), self.draft, sets)
            cfg = cc.load_client(target)
        self.assertEqual(cfg["entity_map"]["source_version"], 2)
        self.assertEqual([p["id"] for p in cfg["entity_map"]["people"]], ["customer", "guest"])

    def test_the_reference_matches_in_either_version(self):
        ref = sa.load_reference(TEMPLATES / "ecommerce")
        v1 = cc._entity_map_v1(cc._Data("entity-map.json", ref["entity_map"]))
        v2 = cc.v1_to_v2(v1, "Customer")
        self.assertTrue(sa._same_entity_map(v2, ref["entity_map"], "Customer"))
        v2["links"][0]["on_erasure"] = "anonymise"
        self.assertFalse(sa._same_entity_map(v2, ref["entity_map"], "Customer"))


class EditSetup(unittest.TestCase):
    """Edit setup: the client folder changes as numbered versions; the rules floor carries renamed events."""

    def setUp(self):
        import shutil
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.folder = root / "clients" / "shopsmart"
        shutil.copytree(DASHBOARD.parent / "clients" / "shopsmart", self.folder)
        self.versions = root / "versions"
        self.current = sa.folder_files(self.folder)
        self.floor = CORE["breach"]

    def tearDown(self):
        self.tmp.cleanup()

    def as_draft(self):
        strip = lambda d: {k: v for k, v in d.items() if k != "config_version"}
        return {"client": strip(self.current["client.json"]), "entity_map": strip(self.current["entity-map.json"]),
                "log_mapping": strip(self.current["log-mapping.json"]), "events": sa.current_events(self.floor)}

    def test_unchanged_draft_gives_the_same_folder(self):
        self.assertEqual(sa.current_events(self.floor), {"list_viewed": "CUSTOMER_LIST_VIEWED", "retention_job_failed": "retention_sweep_failed"})
        d = sa.normalise_draft(self.as_draft())
        self.assertEqual(sa.edited_files(self.current, d, self.floor), self.current)

    def test_identity_is_kept_and_events_go_into_the_floor(self):
        raw = self.as_draft()
        raw["client"].update(name="ShopSmart India", client_id="other", template="healthcare")
        raw["events"] = {"list_viewed": "ADMIN_CUSTOMERS_EXPORTED"}
        new = sa.edited_files(self.current, sa.normalise_draft(raw), self.floor)
        self.assertEqual((new["client.json"]["name"], new["client.json"]["client_id"], new["client.json"]["template"]),
                         ("ShopSmart India", "shopsmart", "ecommerce"))
        self.assertEqual(sa.current_events(new["default_breach.json"])["list_viewed"], "ADMIN_CUSTOMERS_EXPORTED")
        self.assertEqual(sa.current_events(new["default_breach.json"])["retention_job_failed"], "retention_sweep_failed")

    def test_versions_and_rollback(self):
        sa.save_version(self.versions, self.current, {"by": "root", "note": "before"})
        raw = self.as_draft()
        raw["entity_map"]["linked"] = raw["entity_map"]["linked"][:3]
        new = sa.edited_files(self.current, sa.normalise_draft(raw), self.floor)
        sa.write_folder(self.folder, new, TEMPLATES)
        e2 = sa.save_version(self.versions, new, {"by": "root", "note": "drop orders"})
        self.assertEqual(e2["version"], 2)
        self.assertEqual(e2["changes"], ["entity-map.json linked[Orders]: removed"])
        self.assertEqual(cc.load_client(self.folder)["entity_map"]["links"][-1]["label"], "Reviews")
        old = sa.folder_files(self.versions / "1")
        sa.write_folder(self.folder, old, TEMPLATES)
        e3 = sa.save_version(self.versions, old, {"by": "root", "note": "Rolled back to version 1", "restored": 1})
        self.assertEqual(e3["changes"], ["entity-map.json linked[Orders]: added"])
        self.assertEqual(sa.folder_files(self.folder), self.current)
        self.assertEqual([v["version"] for v in sa.versions_index(self.versions)], [1, 2, 3])

    def test_a_version_1_map_saved_as_version_2_lists_only_real_changes(self):
        sa.save_version(self.versions, self.current, {"by": "root", "note": "before"})
        new = copy.deepcopy(self.current)
        v2 = cc.v1_to_v2(self.current["entity-map.json"], "Customer")
        new["entity-map.json"] = {**v2, "config_version": 2}
        new["client.json"] = {**new["client.json"], "name": "ShopSmart Two"}
        e2 = sa.save_version(self.versions, new, {"by": "root", "note": "rename"})
        self.assertEqual(e2["changes"], ['client.json name: "ShopSmart" -> "ShopSmart Two"', "entity-map.json: saved as version 2"])

    def test_changes_name_list_items(self):
        a = {"links": [{"label": "A", "on": 1}, {"label": "B", "on": 1}], "tags": ["x", "y"]}
        b = {"links": [{"label": "B", "on": 2}, {"label": "C", "on": 1}], "tags": ["x", "z"]}
        self.assertEqual(sa.json_changes(a, b, "f.json"),
                         ["f.json links[A]: removed", "f.json links[B].on: 1 -> 2", "f.json links[C]: added", 'f.json tags[1]: "y" -> "z"'])
        pd = lambda *cs: {"personal_data": [{"table": "p", "column": c, "category": k} for c, k in cs]}
        self.assertEqual(sa.json_changes(pd(("a", "name")), pd(("a", "contact"), ("b", "name")), "e.json"),
                         ['e.json personal_data[p.a].category: "name" -> "contact"', "e.json personal_data[p.b]: added"])

    def test_a_folder_that_would_not_load_is_refused(self):
        bad = dict(self.current)
        bad["entity-map.json"] = {**bad["entity-map.json"], "principal": {"table": "customers"}}
        with self.assertRaises(cc.ConfigError):
            sa.write_folder(self.folder, bad, TEMPLATES)
        self.assertEqual(sa.folder_files(self.folder), self.current, "nothing was written")
        with self.assertRaises(sa.SetupError):
            sa.write_folder(self.folder, self.current, Path(self.tmp.name) / "no-templates")

    def test_removed_files_go_and_others_stay(self):
        (self.folder / "notes.txt").write_text("kept")
        extra = {**self.current, "default_breach.json": self.floor}
        sa.write_folder(self.folder, extra, TEMPLATES)
        self.assertTrue((self.folder / "default_breach.json").exists())
        sa.write_folder(self.folder, self.current, TEMPLATES)
        self.assertFalse((self.folder / "default_breach.json").exists())
        self.assertTrue((self.folder / "notes.txt").exists())

    def test_rules_to_review(self):
        view = sa.entity_view(sa.normalise_draft(hotel_draft()))
        policy = json.loads((TEMPLATES / "ecommerce" / "default_policy.json").read_text(encoding="utf-8"))
        out = sa.rules_to_review(view, policy, {"tables": {"profiles": {}}})
        self.assertIn("the policy still reads customers.id", out[0])
        self.assertTrue(any("activity" in x and "customer_orders" in x for x in out))
        self.assertIn("Data map: no purpose recorded yet for booking_guests", out)


class LinkPaths(unittest.TestCase):
    def setUp(self):
        self.discovered = sa.describe_schema(HOTEL_SCHEMA, HOTEL_FKS)

    def test_paths_through_middle_tables(self):
        paths = {p["table"]: p for p in sa.link_paths(self.discovered, "profiles", "id")}
        self.assertEqual(list(paths), ["bookings", "payments", "reviews", "booking_guests"], "shortest first")
        self.assertEqual(paths["booking_guests"]["path"], HOTEL_EM["links"][3]["path"], "the path the hotel's entity map uses")
        self.assertNotIn("rooms", paths, "rooms point away from people, not at them")
        self.assertEqual(paths["booking_guests"]["label"], "Booking guests")

    def test_hop_limit_and_sign_in_table(self):
        self.assertEqual([p["table"] for p in sa.link_paths(self.discovered, "profiles", "id", max_hops=1)],
                         ["bookings", "payments", "reviews"])
        disc = sa.describe_schema({"users": [{"name": "id"}], "auth_users": [{"name": "id"}], "sessions": [{"name": "id"}, {"name": "user_id"}]},
                                  [{"table": "sessions", "column": "user_id", "ref_table": "auth_users", "ref_column": "id"}])
        self.assertEqual(sa.link_paths(disc, "users", "id"), [])
        got = sa.link_paths(disc, "users", "id", {"table": "auth_users", "id": "id", "column": "auth_id"})
        self.assertEqual(got[0]["path"], [{"table": "sessions", "column": "user_id", "to": "auth_users.id"}])


class DryRun(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(DASHBOARD))
        from test_shop_db import FakeDB

        class DB(FakeDB):
            def schema(self):
                return {t: [{"name": c} for c in self.columns(t)] for t in self.t}

            def count(self, table, where=None):
                return len(self.t[table])
        self.DB = DB
        self.view = sa.entity_view(sa.normalise_draft(hotel_draft()))
        self.data = {
            "profiles": [{"id": 1, "full_name": "A", "email": "a@x.in", "phone": None, "created_at": "2026-01-01"},
                         {"id": 2, "full_name": "B", "email": "b@x.in", "phone": None, "created_at": "2026-01-01"}],
            "booking_guests": [{"id": 7, "booking_id": 10, "full_name": "G", "email": None, "phone": None, "created_at": "2026-01-02"}],
            "bookings": [{"id": 10, "user_id": 1, "created_at": "2026-01-02"}, {"id": 11, "user_id": 1, "created_at": "2026-02-02"}],
            "payments": [], "reviews": [{"id": 30, "user_id": 2}],
        }

    def run_checks(self, data):
        rules = {"rules": [{"type": "inactivity", "keep": {"n": 3, "unit": "years"}, "notice_hours": 48}]}
        return {c["id"]: c for c in sa.dry_run_checks(self.DB(data), self.view, {}, {}, rules)}

    def test_every_read_runs(self):
        c = self.run_checks(self.data)
        self.assertTrue(all(x["ok"] for x in c.values()), c)
        self.assertEqual(c["people:customer"]["text"], "2 customers in profiles")
        self.assertEqual(c["links:customer:guests_on_their_bookings"]["text"],
                         "Guests on their bookings: 1 rows for 1 of the 2 sampled customers (2 hops)")
        self.assertIn("2 people checked for inactivity", c["inactivity"]["text"])

    def test_a_failing_read_is_the_finding(self):
        data = dict(self.data)
        del data["reviews"]
        c = self.run_checks(data)
        self.assertFalse(c["links:customer:reviews"]["ok"])
        self.assertTrue(c["links:customer:bookings"]["ok"], "the other checks still run")

    def test_consent_recorded_in_several_columns(self):
        data = {k: [dict(r) for r in v] for k, v in self.data.items()}
        data["profiles"][0]["notice_v1"], data["profiles"][1]["notice_v2"] = "v1", "v2"
        c = {x["id"]: x for x in sa.dry_run_checks(self.DB(data), self.view, {"notice_version": ["notice_v1", "notice_v2"]}, {}, {})}
        self.assertEqual(c["consent"]["text"], "2 of the 2 sampled have their consent recorded (notice_v1, notice_v2)")

    def test_rows_hidden_by_row_level_security(self):
        class Hidden(self.DB):
            def select(self, table, *a, **k):
                return []
        c = {x["id"]: x for x in sa.dry_run_checks(Hidden(self.data), self.view, {}, {}, {})}
        self.assertFalse(c["people:customer"]["ok"])
        self.assertIn("row-level security", c["people:customer"]["text"])


class EventNames(unittest.TestCase):
    """Detectors D5 and D7 watch the client's own events; the draft names them in the client's logs."""

    def setUp(self):
        self.discovered = sa.describe_schema(SCHEMA, FKS)

    def d5(self, sets):
        d = next(x for x in sets["breach"]["detectors"] if x["id"] == "D5")
        return next(m for m in d["match"] if m["field"] == "event")["value"]

    def test_template_events(self):
        self.assertEqual(set(CORE["breach"]["events"]), {"list_viewed", "retention_job_failed"})
        self.assertEqual({d["id"]: d["event"] for d in CORE["breach"]["detectors"] if d.get("event")},
                         {"D5": "list_viewed", "D7": "retention_job_failed"})

    def test_named_event_goes_into_the_detector(self):
        draft = sa.normalise_draft({**copy.deepcopy(WIZARD_DRAFT), "events": {"list_viewed": " PATIENT_LIST_OPENED "}})
        self.assertEqual(draft["events"], {"list_viewed": "PATIENT_LIST_OPENED"})
        sets = sa.build_rule_sets(draft, HEALTHCARE, self.discovered, CORE)
        self.assertEqual(self.d5(sets), "PATIENT_LIST_OPENED")
        d7 = next(x for x in sets["breach"]["detectors"] if x["id"] == "D7")
        self.assertEqual(d7["match"][0]["value"], "", "not named: waits for a name instead of matching the shop's event")
        self.assertEqual(CORE["breach"]["detectors"][4]["match"][0]["value"], "CUSTOMER_LIST_VIEWED", "the template is not changed")

    def test_reference_keeps_its_own_names_unless_renamed(self):
        ref = sa.load_reference(TEMPLATES / "ecommerce")
        b = copy.deepcopy(ref["docs"]["breach"])
        sa.name_events(b, {}, keep_unnamed=True)
        self.assertEqual(b, ref["docs"]["breach"])
        sa.name_events(b, {"retention_job_failed": "sweep_failed"}, keep_unnamed=True)
        self.assertEqual(next(x for x in b["detectors"] if x["id"] == "D7")["match"][0]["value"], "sweep_failed")

    def test_event_problems(self):
        known = CORE["breach"]["events"]
        self.assertEqual(sa.event_problems({"list_viewed": "LIST_VIEWED", "retention_job_failed": ""}, known), [])
        self.assertIn("not an event", sa.event_problems({"login": "x"}, known)[0])
        self.assertIn("may only hold", sa.event_problems({"list_viewed": "a;drop"}, known)[0])


class ReferenceSetup(unittest.TestCase):
    """The e-commerce template's reference setup (the ShopSmart demo shop)."""

    def setUp(self):
        self.tdir = TEMPLATES / "ecommerce"
        self.tpl = json.loads((self.tdir / "template.json").read_text(encoding="utf-8"))
        self.ref = sa.load_reference(self.tdir)
        tables = {}
        for t, c in sa.reference_needs(self.ref):     # a database with exactly what the reference uses
            tables.setdefault(t, set()).add(c or "id")
        self.discovered = {"tables": [{"name": t, "columns": [{"name": c, "type": "text"} for c in sorted(cs | {"id"})]} for t, cs in tables.items()]}
        self.draft = {"client": {"name": "ShopSmart", "client_id": "shopsmart", "template": "ecommerce",
                                 "principal_label": {"singular": "Customer", "plural": "Customers"},
                                 "database": {"kind": "supabase", "env_prefix": "SHOP_"}, "logs": {"source": "guardrail_tables"}},
                      "entity_map": copy.deepcopy(self.ref["entity_map"]), "consent": dict(self.ref["consent"]),
                      "policy": {"purposes": copy.deepcopy(self.tpl["purposes"])}, "retention": {"rules": copy.deepcopy(self.tpl["retention"])}}

    def test_links_inferred_from_column_names(self):
        schema = {"customers": [{"name": "id"}, {"name": "auth_user_id"}], "auth_users": [{"name": "id"}],
                  "customer_orders": [{"name": "id"}, {"name": "customer_id"}, {"name": "order_id"}], "companies": [{"name": "id"}],
                  "staff": [{"name": "id"}, {"name": "company_id"}]}
        links = {(f["table"], f["column"]): f["ref_table"] for f in sa.infer_links(schema, [])}
        self.assertEqual(links, {("customers", "auth_user_id"): "auth_users", ("customer_orders", "customer_id"): "customers",
                                 ("staff", "company_id"): "companies"})
        declared = [{"table": "customer_orders", "column": "customer_id", "ref_table": "customers", "ref_column": "id"}]
        self.assertNotIn(("customer_orders", "customer_id"), {(f["table"], f["column"]) for f in sa.infer_links(schema, declared)})

    def test_kept_answers_give_exactly_the_reference_rules(self):
        self.assertEqual(sa.reference_missing(self.ref, self.discovered), [])
        sets, src = sa.starting_rules(self.draft, self.tpl, self.tdir, self.discovered, CORE)
        self.assertEqual(src, "reference")
        for k in ("policy", "retention", "breach", "datamap"):
            self.assertEqual(sets[k], json.loads((self.tdir / f"default_{k}.json").read_text(encoding="utf-8")), k)

    def test_any_change_falls_back_to_the_template(self):
        changed = copy.deepcopy(self.draft)
        changed["entity_map"]["linked"][2]["on_erasure"] = "delete"
        self.assertEqual(sa.starting_rules(changed, self.tpl, self.tdir, self.discovered, CORE)[1], "template")
        changed = copy.deepcopy(self.draft)
        changed["retention"]["rules"][1]["keep"] = {"n": 10, "unit": "years"}
        self.assertEqual(sa.starting_rules(changed, self.tpl, self.tdir, self.discovered, CORE)[1], "template")
        other = copy.deepcopy(self.draft)
        other["client"]["name"] = "BookNook"
        sets, src = sa.starting_rules(other, self.tpl, self.tdir, self.discovered, CORE)
        self.assertEqual((src, sets["policy"]["name"]), ("reference", "BookNook consent & purpose policy"))

    def test_a_different_database_is_not_the_reference(self):
        smaller = {"tables": [t for t in self.discovered["tables"] if t["name"] != "customer_wishlist"]}
        self.assertIn("table customer_wishlist", sa.reference_missing(self.ref, smaller))
        self.assertEqual(sa.starting_rules(self.draft, self.tpl, self.tdir, smaller, CORE)[1], "template")

    def test_log_field_names_are_not_mistaken_for_secrets(self):
        d = sa.normalise_draft({"client": {"name": "X", "db_fields": {"DB_URL": "postgresql://u:SECRET@h/db"}},
                                "log_mapping": {"fields": {"url.path": "route"}, "timezone": "UTC"}})
        self.assertNotIn("SECRET", json.dumps(d))
        self.assertEqual((d["log_mapping"]["fields"], d["log_mapping"]["timezone"]), ({"url.path": "route"}, "UTC"))


class FintechTemplate(unittest.TestCase):
    """The fintech template: no reference database, so its hints and rules are checked on a typical schema."""

    def setUp(self):
        self.tpl = json.loads((TEMPLATES / "fintech" / "template.json").read_text(encoding="utf-8"))
        cols = lambda *n: [{"name": c, "type": "text"} for c in ("id",) + n]
        self.schema = {"customers": cols("full_name", "email", "phone", "pan_number", "privacy_notice_version", "consented_at",
                                         "marketing_opt_in", "deletion_requested_at", "erased_at", "created_at"),
                       "kyc_documents": cols("customer_id", "doc_type", "masked_number", "created_at"),
                       "email_verifications": cols("customer_id", "code", "created_at"),
                       "wallet_transactions": cols("customer_id", "amount", "created_at"),
                       "loans": cols("customer_id", "principal", "created_at"),
                       "fraud_alerts": cols("customer_id", "score", "created_at"),
                       "invoices": cols("customer_id", "gstin", "created_at"),
                       "saved_cards": cols("customer_id", "token", "created_at"),
                       "credit_reports": cols("customer_id", "bureau_score", "created_at")}
        fks = [{"table": t, "column": "customer_id", "ref_table": "customers", "ref_column": "id"} for t in self.schema if t != "customers"]
        self.discovered = sa.describe_schema(self.schema, fks)

    def hint(self, table):
        import re
        h = next((h for h in self.tpl["table_hints"] if re.search(h["pattern"], table, re.I)), None)
        return h and (h["on_erasure"], h.get("hold"))

    def test_tables_get_the_right_holds(self):
        expect = {"kyc_documents": ("keep", "K1"), "ckyc_records": ("keep", "K1"), "pan_verifications": ("keep", "K1"),
                  "wallet_transactions": ("keep", "P1"), "upi_transfers": ("keep", "P1"), "loan_repayments": ("keep", "P1"),
                  "emis": ("keep", "P1"), "aml_alerts": ("keep", "P1"), "invoices": ("keep", "L1"),
                  "saved_cards": ("delete", None), "beneficiaries": ("delete", None), "credit_reports": ("report", None),
                  "sessions": ("delete", None), "email_verifications": None}
        self.assertEqual({t: self.hint(t) for t in expect}, expect)

    def test_rule_sets_meet_the_baseline(self):
        em = {"principal": {"table": "customers", "id": "id", "name": "full_name", "email": "email", "phone": "phone", "created_at": "created_at"},
              "linked": [{"table": t, "via": "customer_id", "label": t, "on_erasure": self.hint(t)[0], **({"hold": self.hint(t)[1]} if self.hint(t)[1] else {})}
                         for t in ("kyc_documents", "wallet_transactions", "loans", "fraud_alerts", "invoices")],
              "erasure": {"notice_version": "privacy_notice_version", "consented_at": "consented_at", "marketing_opt_in": "marketing_opt_in",
                          "deletion_requested_at": "deletion_requested_at", "erased_at": "erased_at", "anonymised_name": "Erased customer"}}
        draft = sa.normalise_draft({"step": 8, "client": {"name": "PayCo", "template": "fintech", "singular": "Customer", "plural": "Customers",
                                                         "db_kind": "postgres"}, "entity_map": em, "policy": {"purposes": []},
                                    "retention": {"rules": []}, "log_mapping": {"source": "log_service"}})
        self.assertEqual(sa.check_draft(draft, [self.tpl], self.discovered), [])
        sets = sa.build_rule_sets(draft, self.tpl, self.discovered, CORE)
        self.assertEqual(sa.baseline_problems(sets, sets), [])
        held = {r["table"]: r["id"].rstrip("bcdefgh") for r in sets["retention"]["rules"] if r.get("table") and r["type"] == "legal_minimum"}
        self.assertEqual(held, {"kyc_documents": "K1", "wallet_transactions": "P1", "loans": "P1", "fraud_alerts": "P1", "invoices": "L1", "activity_logs": "L3"})
        weaker = copy.deepcopy(draft)
        weaker["retention"] = {"rules": [dict(r, keep={"n": 2, "unit": "years"}) if r["id"] == "K1" else r for r in self.tpl["retention"]]}
        self.assertTrue(any("K1" in i for i in sa.baseline_problems(sa.build_rule_sets(weaker, self.tpl, self.discovered, CORE), sets)))


class EdtechTemplate(unittest.TestCase):
    """The edtech template: students, often children; only fee records are held on erasure."""

    def setUp(self):
        self.tpl = json.loads((TEMPLATES / "edtech" / "template.json").read_text(encoding="utf-8"))
        cols = lambda *n: [{"name": c, "type": "text"} for c in ("id",) + n]
        self.schema = {"students": cols("full_name", "email", "phone", "date_of_birth", "privacy_notice_version", "consented_at",
                                        "marketing_opt_in", "deletion_requested_at", "erased_at", "created_at"),
                       "guardians": cols("student_id", "full_name", "phone", "created_at"),
                       "enrollments": cols("student_id", "course_id", "created_at"),
                       "exam_results": cols("student_id", "score", "created_at"),
                       "proctoring_snapshots": cols("student_id", "image_url", "created_at"),
                       "course_orders": cols("student_id", "amount", "created_at")}
        fks = [{"table": t, "column": "student_id", "ref_table": "students", "ref_column": "id"} for t in self.schema if t != "students"]
        self.discovered = sa.describe_schema(self.schema, fks)

    def hint(self, table):
        import re
        h = next((h for h in self.tpl["table_hints"] if re.search(h["pattern"], table, re.I)), None)
        return h and (h["on_erasure"], h.get("hold"))

    def test_tables_get_the_right_erasure(self):
        expect = {"guardians": ("report", None), "parent_consents": ("report", None), "proctoring_snapshots": ("delete", None),
                  "exam_recordings": ("delete", None), "exam_results": ("report", None), "certificates": ("report", None),
                  "quiz_attempts": ("delete", None), "enrollments": ("delete", None), "course_progress": ("delete", None),
                  "doubts": ("anonymise", None), "course_orders": ("keep", "L1"), "fee_payments": ("keep", "L1"),
                  "sessions": ("delete", None), "courses": None}
        self.assertEqual({t: self.hint(t) for t in expect}, expect)

    def test_only_a_law_holds_data_and_offers_are_opt_in(self):
        legal = {r["id"] for r in self.tpl["retention"] if r["legal"]}
        self.assertTrue(all(h.get("hold") in legal for h in self.tpl["table_hints"] if h["on_erasure"] == "keep"))
        offers = next(p for p in self.tpl["purposes"] if p["id"] == "offers")
        self.assertEqual(offers["consent_type"], "opt_in")
        self.assertIn("under 18", offers["description"])

    def test_rule_sets_meet_the_baseline(self):
        em = {"principal": {"table": "students", "id": "id", "name": "full_name", "email": "email", "phone": "phone", "created_at": "created_at"},
              "linked": [{"table": t, "via": "student_id", "label": t, "on_erasure": self.hint(t)[0], **({"hold": self.hint(t)[1]} if self.hint(t)[1] else {})}
                         for t in ("guardians", "enrollments", "exam_results", "proctoring_snapshots", "course_orders")],
              "erasure": {"notice_version": "privacy_notice_version", "consented_at": "consented_at", "marketing_opt_in": "marketing_opt_in",
                          "deletion_requested_at": "deletion_requested_at", "erased_at": "erased_at", "anonymised_name": "Erased student"}}
        draft = sa.normalise_draft({"step": 8, "client": {"name": "LearnCo", "template": "edtech", "singular": "Student", "plural": "Students",
                                                         "db_kind": "postgres"}, "entity_map": em, "policy": {"purposes": []},
                                    "retention": {"rules": []}, "log_mapping": {"source": "log_service"}})
        self.assertEqual(sa.check_draft(draft, [self.tpl], self.discovered), [])
        sets = sa.build_rule_sets(draft, self.tpl, self.discovered, CORE)
        self.assertEqual(sa.baseline_problems(sets, sets), [])
        ret = {r["id"]: r for r in sets["retention"]["rules"]}
        self.assertEqual((ret["P1"]["table"], ret["L1"]["table"]), ("proctoring_snapshots", "course_orders"))
        self.assertIn("children", json.dumps(sets["policy"]["purposes"]))


class ChildrenCheck(unittest.TestCase):
    """DPDP s.9: the Children section of the setup, consent rules R9-R10 and their baseline lock."""

    def setUp(self):
        self.tpl = json.loads((TEMPLATES / "edtech" / "template.json").read_text(encoding="utf-8"))
        cols = lambda *n: [{"name": c, "type": "text"} for c in ("id",) + n]
        schema = {"students": cols("full_name", "email", "date_of_birth", "privacy_notice_version", "consented_at", "created_at"),
                  "guardians": cols("student_id", "full_name", "consented_at"), "enrollments": cols("student_id", "created_at")}
        fks = [{"table": t, "column": "student_id", "ref_table": "students", "ref_column": "id"} for t in ("guardians", "enrollments")]
        self.discovered = sa.describe_schema(schema, fks)
        self.raw = {"step": 6, "client": {"name": "LearnCo", "template": "edtech", "singular": "Student", "plural": "Students", "db_kind": "postgres"},
                    "entity_map": {"principal": {"table": "students", "id": "id", "name": "full_name", "email": "email", "created_at": "created_at"},
                                   "linked": [{"table": "enrollments", "via": "student_id", "label": "Enrolments", "on_erasure": "delete"}],
                                   "erasure": {"notice_version": "privacy_notice_version", "consented_at": "consented_at"}},
                    "children": {"age": {"column": "date_of_birth", "kind": "dob"},
                                 "guardian": {"table": "guardians", "principal_column": "student_id", "time": "consented_at"}},
                    "policy": {"purposes": []}, "retention": {"rules": []}, "log_mapping": {"source": "log_service"}}

    def test_the_section_is_kept_tidy(self):
        self.assertEqual(sa.normalise_draft(self.raw)["children"], self.raw["children"])
        self.assertEqual(sa.children_settings({"age": {"column": "is_minor", "kind": "weird"}, "guardian": {"column": "parent_ok", "x": 1}}),
                         {"age": {"column": "is_minor", "kind": "dob"}, "guardian": {"column": "parent_ok"}})
        for none in (None, {}, {"age": {}}, {"guardian": {"column": "x"}}, "x"):
            self.assertEqual(sa.children_settings(none), {})
        bad = copy.deepcopy(self.raw)
        bad["children"]["guardian"]["time"] = "verified_on"
        self.assertIn("column guardians.verified_on was not found in the database", sa.check_draft(sa.normalise_draft(bad), [self.tpl], self.discovered))

    def test_rules_r9_r10_only_when_ages_are_known(self):
        draft = sa.normalise_draft(self.raw)
        self.assertEqual(sa.check_draft(draft, [self.tpl], self.discovered), [])
        pol = sa.build_rule_sets(draft, self.tpl, self.discovered, CORE)["policy"]
        self.assertEqual([r["id"] for r in pol["rules"]][-2:], ["R9", "R10"])
        self.assertEqual(pol["children"]["adult_age"], 18)
        self.assertEqual({p["id"]: p["tracking"] for p in pol["purposes"]}["offers"], True)
        self.assertEqual({p["id"]: p["tracking"] for p in pol["purposes"]}["learning"], False)
        no_kids = sa.normalise_draft({**self.raw, "children": {}})
        pol = sa.build_rule_sets(no_kids, self.tpl, self.discovered, CORE)["policy"]
        self.assertNotIn("R9", [r["id"] for r in pol["rules"]])
        self.assertNotIn("children", pol)
        self.assertNotIn("tracking", pol["purposes"][0])

    def test_locked_once_there(self):
        floor = sa.build_rule_sets(sa.normalise_draft(self.raw), self.tpl, self.discovered, CORE)["policy"]
        weaker = copy.deepcopy(floor)
        weaker["rules"] = [dict(r, enabled=False, severity="low") if r["id"] == "R9" else r for r in weaker["rules"] if r["id"] != "R10"]
        del weaker["children"]
        fixed, issues = dpdp_baseline.check("policy", weaker, floor)
        text = " ".join(issues)
        for want in ("R9", "R10", "cannot be removed", "age column"):
            self.assertIn(want, text)
        self.assertEqual(dpdp_baseline.check("policy", fixed, floor)[1], [])
        moved = copy.deepcopy(floor)
        moved["children"]["age"]["column"] = "dob_old"
        fixed, issues = dpdp_baseline.check("policy", moved, floor)
        self.assertEqual(fixed["children"], floor["children"])
        self.assertEqual(dpdp_baseline.check("policy", CORE["policy"], CORE["policy"])[1], [], "copies without ages are unchanged")

    def test_activation_writes_a_folder_that_loads(self):
        draft = sa.normalise_draft(self.raw)
        sets = sa.build_rule_sets(draft, self.tpl, self.discovered, CORE)
        with tempfile.TemporaryDirectory() as tmp:
            target = sa.write_client(Path(tmp), draft, sets)
            cfg = cc.load_client(target)
            pol = json.loads(cc.starting_file(cfg, "default_policy.json").read_text(encoding="utf-8"))
            self.assertEqual(pol["children"]["guardian"]["table"], "guardians")

    def test_edit_setup_adds_and_removes_the_check(self):
        current = {"client.json": {"client_id": "learnco", "template": "edtech", "database": {"kind": "postgres"}},
                   "entity-map.json": {}, "log-mapping.json": {}, "default_policy.json": copy.deepcopy(CORE["policy"])}
        draft = sa.normalise_draft(self.raw)
        new = sa.edited_files(current, draft, {})
        pol = new["default_policy.json"]
        self.assertEqual((pol["children"]["age"]["column"], [r["id"] for r in pol["rules"]][-2:]), ("date_of_birth", ["R9", "R10"]))
        self.assertEqual(sa.edited_files({**current, "default_policy.json": pol}, draft, {})["default_policy.json"], pol, "applied twice: no new rules")
        off = sa.edited_files({**current, "default_policy.json": pol}, sa.normalise_draft({**self.raw, "children": {}}), {})
        self.assertNotIn("children", off["default_policy.json"])
        self.assertNotIn("default_policy.json", sa.edited_files({k: v for k, v in current.items() if k != "default_policy.json"},
                                                               sa.normalise_draft({**self.raw, "children": {}}), {}, CORE["policy"]))

    def test_a_reference_without_children_is_not_used(self):
        tdir = TEMPLATES / "hospitality"
        ref = sa.load_reference(tdir)
        tables = {}
        for t, c in sa.reference_needs(ref):
            tables.setdefault(t, set()).add(c or "id")
        disc = {"tables": [{"name": t, "columns": [{"name": c, "type": "text"} for c in sorted(cs | {"id", "age"})]} for t, cs in tables.items()]}
        tpl = json.loads((tdir / "template.json").read_text(encoding="utf-8"))
        draft = {"client": {"name": "Hotel", "principal_label": {"singular": "Guest", "plural": "Guests"}, "template": "hospitality"},
                 "entity_map": copy.deepcopy(ref["entity_map"]), "consent": dict(ref["consent"]),
                 "policy": {"purposes": copy.deepcopy(tpl["purposes"])}, "retention": {"rules": copy.deepcopy(tpl["retention"])}}
        self.assertEqual(sa.starting_rules(draft, tpl, tdir, disc, CORE)[1], "reference")
        draft["children"] = {"age": {"column": "age", "kind": "age"}}
        self.assertEqual(sa.starting_rules(draft, tpl, tdir, disc, CORE)[1], "template")


class TemplateBreachChecks(unittest.TestCase):
    """An industry template's own breach checks (T1, T2 ...): tables from the scan, events, the baseline lock."""

    def tpl(self, tid):
        return json.loads((TEMPLATES / tid / "template.json").read_text(encoding="utf-8"))

    @staticmethod
    def disc(*tables, schema="public"):
        return {"tables": [{"name": t, "columns": [{"name": "id", "type": "text"}]} for t in tables], "schema_name": schema}

    def test_table_patterns_become_the_clients_tables(self):
        checks = {d["id"]: d for d in sa.template_checks(self.tpl("fintech"), self.disc("kyc_documents", "pan_verifications", "email_verifications", "orders", schema="paydb"))}
        self.assertEqual(checks["T1"]["match"][0], {"field": "db_table", "op": "in",
                                                   "value": "paydb.kyc_documents,kyc_documents,paydb.pan_verifications,pan_verifications"})
        self.assertEqual(checks["T2"]["match"][1], {"field": "operation", "op": "eq", "value": "COPY"})
        self.assertNotIn("table_pattern", checks["T1"])
        self.assertTrue(all(d["enabled"] for d in checks.values()))
        self.assertEqual(checks["T3"]["match"], [{"field": "event", "op": "eq", "value": ""}], "named later, in Pages and alerts")

    def test_a_check_without_tables_is_left_out_and_long_lists_are_capped(self):
        self.assertEqual([d["id"] for d in sa.template_checks(self.tpl("hospitality"), self.disc("rooms", "bookings"))], ["T3"])
        many = sa.template_checks(self.tpl("edtech"), self.disc(*[f"students_{i:02d}_archive_parents" for i in range(30)]))
        self.assertLessEqual(len(many[0]["match"][0]["value"]), sa.MAX_IN)

    def test_rule_sets_carry_them_and_the_baseline_locks_them(self):
        tpl = self.tpl("hospitality")
        draft = sa.normalise_draft({"client": {"name": "Inn", "template": "hospitality", "singular": "Guest", "plural": "Guests"},
                                    "entity_map": {"principal": {"table": "booking_guests", "id": "id"}}})
        br = sa.build_rule_sets(draft, tpl, self.disc("booking_guests"), CORE)["breach"]
        self.assertEqual([d["id"] for d in br["detectors"]], ["D1", "D2", "D3", "D4", "D5", "D6", "D7", "T1", "T2", "T3"])
        self.assertIn("register_exported", br["events"])
        self.assertEqual(sa.name_events(copy.deepcopy(br), {"register_exported": "FORM_C_EXPORT"}, keep_unnamed=False)["detectors"][-1]["match"][0]["value"], "FORM_C_EXPORT")
        weaker = copy.deepcopy(br)
        t1 = next(d for d in weaker["detectors"] if d["id"] == "T1")
        t1.update(threshold=5000, severity="low")
        t1["match"][0]["value"] = "nothing"
        weaker["detectors"] = [d for d in weaker["detectors"] if d["id"] != "T2"]
        issues = " ".join(dpdp_baseline.check("breach", weaker, br)[1])
        for want in ("T1", "T2", "cannot be removed"):
            self.assertIn(want, issues)
        self.assertEqual(sa.build_rule_sets(draft, self.tpl("healthcare"), self.disc("booking_guests"), CORE)["breach"]["detectors"][-1]["id"], "D7")

    def test_the_hotel_reference_includes_them(self):
        ref = json.loads((TEMPLATES / "hospitality" / "default_breach.json").read_text(encoding="utf-8"))
        built = sa.template_checks(self.tpl("hospitality"), self.disc("booking_guests"))
        self.assertEqual([d for d in ref["detectors"] if d["id"].startswith("T")], built)


class HospitalityReference(unittest.TestCase):
    """The hospitality template's reference setup (the hotel demo database, entity map version 2)."""

    def setUp(self):
        self.tdir = TEMPLATES / "hospitality"
        self.tpl = json.loads((self.tdir / "template.json").read_text(encoding="utf-8"))
        self.ref = sa.load_reference(self.tdir)
        tables = {}
        for t, c in sa.reference_needs(self.ref):
            tables.setdefault(t, set()).add(c or "id")
        self.discovered = {"tables": [{"name": t, "columns": [{"name": c, "type": "text"} for c in sorted(cs | {"id"})]} for t, cs in tables.items()]}
        self.draft = {"client": {"name": "Hotel", "client_id": "hotel", "template": "hospitality",
                                 "principal_label": {"singular": "Guest", "plural": "Guests"},
                                 "database": {"kind": "supabase", "env_prefix": "HOTEL_"}, "logs": {"source": "log_service"}},
                      "entity_map": copy.deepcopy(self.ref["entity_map"]), "consent": dict(self.ref["consent"]),
                      "policy": {"purposes": copy.deepcopy(self.tpl["purposes"])}, "retention": {"rules": copy.deepcopy(self.tpl["retention"])}}

    def test_the_hotel_tables_are_what_the_reference_uses(self):
        self.assertEqual(sorted(t["name"] for t in self.discovered["tables"]),
                         ["booking_guests", "bookings", "payments", "profiles", "reviews"])

    def test_kept_answers_give_exactly_the_reference_rules(self):
        self.assertEqual(sa.reference_missing(self.ref, self.discovered), [])
        sets, src = sa.starting_rules(self.draft, self.tpl, self.tdir, self.discovered, CORE)
        self.assertEqual(src, "reference")
        for k in ("policy", "retention", "breach", "datamap"):
            self.assertEqual(sets[k], json.loads((self.tdir / f"default_{k}.json").read_text(encoding="utf-8")), k)

    def test_guest_register_is_held_not_erased(self):
        link = next(x for x in self.ref["entity_map"]["links"] if x["path"][0]["table"] == "booking_guests")
        self.assertEqual((link["on_erasure"], link.get("hold")), ("keep", "G1"))
        g1 = next(r for r in self.tpl["retention"] if r["id"] == "G1")
        self.assertTrue(g1["needs_legal_review"])

    def test_a_shop_database_is_not_the_hotel(self):
        shop = {"tables": [{"name": "customers", "columns": [{"name": "id", "type": "text"}]}]}
        self.assertIn("table bookings", sa.reference_missing(self.ref, shop))
        self.assertEqual(sa.starting_rules(self.draft, self.tpl, self.tdir, shop, CORE)[1], "template")


HOST = os.getenv("CLINIC_HOST", "127.0.0.1")       # host.docker.internal when the tests run in a container


@unittest.skipUnless(os.getenv("SETUP_TEST_DB") == "1", "set SETUP_TEST_DB=1 with test-apps/clinic running")
class Live(unittest.TestCase):
    def test_against_the_clinic(self):
        reader = {"kind": "postgres", "url": f"postgresql://nigrani_reader:reader_secret@{HOST}:54320/clinic"}
        self.assertIs(sa.test_db(reader)["read_only"], True)
        admin = sa.test_db({"kind": "postgres", "url": f"postgresql://nigrani_admin:admin_secret@{HOST}:54320/clinic"})
        self.assertIs(admin["read_only"], False)
        self.assertIn("GRANT SELECT", admin["read_only_sql"])
        self.assertIs(sa.test_db({"kind": "mysql", "url": f"mysql://nigrani_reader:reader_secret@{HOST}:33061/clinic"})["read_only"], True)
        with tempfile.TemporaryDirectory() as tmp:
            d = sa.discover(reader, Path(tmp))
            self.assertEqual(d["principal_candidates"][0]["table"], "patients")
            saved = (Path(tmp) / "setup" / "discover.json").read_text(encoding="utf-8")
            self.assertNotIn("reader_secret", saved)
        self.assertNotIn("reader_secret", saved)
        c = sa._connect(reader)
        try:
            row = c.select("patients", ["email", "mobile", "aadhaar_number"], limit=1)[0]
        finally:
            c.close()
        for v in row.values():
            self.assertNotIn(str(v), saved, "a sampled value reached the saved scan")

    def test_scan_version_2_on_the_clinic(self):
        for body in ({"kind": "postgres", "url": f"postgresql://nigrani_reader:reader_secret@{HOST}:54320/clinic"},
                     {"kind": "mysql", "url": f"mysql://nigrani_reader:reader_secret@{HOST}:33061/clinic"}):
            with tempfile.TemporaryDirectory() as tmp:
                d = sa.discover(body, Path(tmp))
            cols = {(p["table"], p["column"]): p for p in d["personal_columns"]}
            self.assertTrue(d["scan"]["values_sampled"])
            self.assertIn("Verhoeff", cols[("patients", "aadhaar_number")]["evidence"][0])
            self.assertEqual(cols[("patients", "date_of_birth")]["category"], "children", "the seed has patients under 18")
            self.assertEqual(cols[("patients", "gender")]["kind"], "gender")
            self.assertEqual(cols[("lab_results", "result_text")]["category"], "health")
            self.assertEqual(cols[("prescriptions", "medicine")]["category"], "health")
            self.assertEqual(cols[("doctors", "name")]["kind"], "name")
            self.assertEqual(next(t for t in d["tables"] if t["name"] == "patients")["rows"], 300)
            self.assertEqual(sa.discover({**body, "sample": False}, Path(tmp))["scan"]["values_sampled"], False)


if __name__ == "__main__":
    unittest.main(verbosity=1)
