"""Tests for consent_service/client_config.py (standard library). Run from the dashboard folder:

    python tests/test_client_config.py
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

CLIENT = {
    "config_version": 1, "client_id": "cityclinic", "name": "CityClinic", "industry": "healthcare",
    "template": "healthcare", "description": "A clinic",
    "principal_label": {"singular": "Patient", "plural": "Patients"},
    "database": {"kind": "postgres", "env_prefix": "SHOP_"}, "logs": {"source": "log_service"},
}
ENTITY = {
    "config_version": 1,
    "principal": {"table": "patients", "id": "id", "name": "full_name", "email": "email", "phone": "mobile",
                  "created_at": "created_at"},
    "erasure": {"requested_at": "deletion_requested_at", "erased_at": "erased_at"},
    "linked": [{"table": "appointments", "via": "patient_id", "label": "Appointments", "on_erasure": "keep", "hold": "L1"}],
    "sessions": {"table": "patient_logins", "via": "patient_id", "revoked": "revoked", "expires_at": "expires_at"},
    "activity_signals": [{"table": "appointments", "via": "patient_id", "time": "created_at", "label": "Appointment"}],
}


def env_client_dir():
    """The configured client folder (environment or dashboard/.env), as the server would find it."""
    if not os.getenv("NIGRANI_CLIENT_DIR"):
        env = DASHBOARD / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8-sig").splitlines():
                if line.strip().startswith("NIGRANI_CLIENT_DIR="):
                    os.environ["NIGRANI_CLIENT_DIR"] = line.split("=", 1)[1].strip()
    return cc.client_dir()


class ClientConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "cityclinic"
        self.dir.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, client=CLIENT, entity=ENTITY, mapping=None):
        (self.dir / "client.json").write_text(json.dumps(client), encoding="utf-8")
        (self.dir / "entity-map.json").write_text(json.dumps(entity), encoding="utf-8")
        if mapping is not None:
            (self.dir / "log-mapping.json").write_text(json.dumps(mapping), encoding="utf-8")

    def refused(self, *expect, **files):
        self.write(**files)
        with self.assertRaises(cc.ConfigError) as e:
            cc.load_client(self.dir)
        for text in expect:
            self.assertIn(text, str(e.exception))
        return str(e.exception)

    def test_valid_folder_with_defaults(self):
        self.write()
        cfg = cc.load_client(self.dir)
        self.assertEqual(cfg["client"]["principal_label"], {"singular": "Patient", "plural": "Patients"})
        self.assertEqual(cfg["entity_map"]["principal"]["auth_link"], None, "optional keys are filled in")
        self.assertEqual(cfg["entity_map"]["erasure"]["marketing_column"], None)
        self.assertEqual(cfg["log_mapping"]["fields"], {}, "log-mapping.json is optional")
        self.assertEqual(cc.public_profile(cfg), {"name": "CityClinic", "industry": "healthcare", "template": "healthcare",
                                                  "principal_label": {"singular": "Patient", "plural": "Patients"}})

    def test_missing_key_names_file_and_key(self):
        c = copy.deepcopy(CLIENT)
        del c["principal_label"]["plural"]
        self.refused("cityclinic/client.json", "principal_label.plural", "is required", client=c)
        e = copy.deepcopy(ENTITY)
        del e["principal"]["table"]
        self.refused("cityclinic/entity-map.json", "principal.table", entity=e)

    def test_wrong_version(self):
        c = dict(CLIENT, config_version=2)
        self.refused("client.json", "config_version must be 1", "found 2", client=c)
        self.refused("log-mapping.json", "config_version", mapping={"config_version": 0, "fields": {}})

    def test_bad_values(self):
        self.refused("database.kind", "supabase, postgres, mysql", client=dict(CLIENT, database={"kind": "oracle", "env_prefix": "SHOP_"}))
        self.refused("client_id", client=dict(CLIENT, client_id="City Clinic"))
        e = copy.deepcopy(ENTITY)
        e["linked"][0]["table"] = "appointments; drop table x"
        self.refused("linked[0].table", "not a valid name", entity=e)
        e = copy.deepcopy(ENTITY)
        del e["linked"][0]["hold"]
        self.refused("linked[0].hold", "on_erasure is 'keep'", entity=e)
        e = copy.deepcopy(ENTITY)
        e["linked"][0]["via_auth"] = "user_id"
        self.refused("exactly one of 'via'", entity=e)
        e = copy.deepcopy(ENTITY)
        e["linked"][0] = {"table": "appointments", "via_auth": "user_id", "label": "A", "on_erasure": "delete"}
        self.refused("needs principal.auth_link", entity=e)

    def test_supabase_log_settings(self):
        logs = {"source": "log_service", "supabase": {"project_ref": "abcdefghijklmnopqrst", "logs": ["postgres", "auth"]}}
        self.write(client={**CLIENT, "logs": logs})
        got = cc.load_client(self.dir)["client"]["logs"]["supabase"]
        self.assertEqual(got, {"project_ref": "abcdefghijklmnopqrst", "logs": ["auth", "postgres"], "every_seconds": 60, "backfill_hours": 1})
        self.refused("logs.supabase", "needs logs.source log_service",
                     client={**CLIENT, "logs": {"source": "guardrail_tables", "supabase": logs["supabase"]}})
        for bad, says in (({"project_ref": "https://x.supabase.co"}, "project_ref"), ({"project_ref": "abcdefghijklmnopqrst", "logs": ["storage"]}, "logs must"),
                          ({"project_ref": "abcdefghijklmnopqrst", "logs": []}, "logs must"),
                          ({"project_ref": "abcdefghijklmnopqrst", "every_seconds": 5}, "every_seconds"),
                          ({"project_ref": "abcdefghijklmnopqrst", "backfill_hours": True}, "backfill_hours")):
            self.refused("logs.supabase", says, client={**CLIENT, "logs": {"source": "log_service", "supabase": bad}})

    def test_missing_folder_and_bad_json(self):
        with self.assertRaises(cc.ConfigError) as e:
            cc.load_client(self.dir / "nope")
        self.assertIn("NIGRANI_CLIENT_DIR", str(e.exception))
        self.write()
        (self.dir / "entity-map.json").write_text("{ not json", encoding="utf-8")
        with self.assertRaises(cc.ConfigError) as e:
            cc.load_client(self.dir)
        self.assertIn("entity-map.json: not valid JSON", str(e.exception))


class ShopSmartFolder(unittest.TestCase):
    """The real clients/shopsmart folder keeps today's behaviour (Shared contracts C3)."""

    def test_shopsmart(self):
        d = env_client_dir()
        if d.name != "shopsmart" or not d.is_dir():
            self.skipTest(f"clients/shopsmart not found at {d}")
        cfg = cc.load_client(d)
        self.assertEqual((cfg["client"]["client_id"], cfg["client"]["name"]), ("shopsmart", "ShopSmart"))
        em = cfg["entity_map"]
        self.assertEqual(em["principal"]["table"], "customers")
        self.assertEqual(em["erasure"]["marketing_column"], "marketing_consent(optional)", "brackets included")
        self.assertEqual([(x["label"], x["on_erasure"]) for x in em["linked"]],
                         [("Addresses", "delete"), ("Wishlist", "delete"), ("Reviews", "report"), ("Orders", "keep")])
        self.assertEqual(em["sessions"]["via_auth"], "user_id")
        self.assertIn("@timestamp", cfg["log_mapping"]["fields"])


REPO = DASHBOARD.parent
HOTEL = json.loads((REPO / "docs/contracts/examples/entity-map.hotel.json").read_text(encoding="utf-8"))


class EntityMapV2(ClientConfig):
    """Contract C6: entity map version 2, and version 1 files converted on load."""

    def test_v1_files_keep_their_old_view(self):
        for name in ("shopsmart", "clinic"):
            root = REPO / "clients" / name
            if not root.is_dir():
                self.skipTest(f"{root} not found")
            em = cc.load_client(root)["entity_map"]
            old = cc._entity_map_v1(cc._File(root / "entity-map.json"))
            for k in ("principal", "erasure", "linked", "sessions", "activity_signals"):
                self.assertEqual(em[k], old[k], f"{name}: {k} changed")
            self.assertEqual((em["config_version"], em["source_version"]), (2, 1))
            self.assertEqual(len(em["links"]), len(old["linked"]))

    def test_v1_conversion(self):
        self.write()
        em = cc.load_client(self.dir)["entity_map"]
        self.assertEqual(em["people"][0]["id"], "patient", "id from the client's word for its people")
        self.assertEqual(em["links"][0]["path"], [{"table": "appointments", "column": "patient_id",
                                                   "to_table": "patients", "to_column": "id"}])
        self.assertEqual({(c["column"], c["category"]) for c in em["personal_data"]},
                         {("full_name", "name"), ("email", "contact"), ("mobile", "contact")})

    def test_hotel_example(self):
        self.write(entity=HOTEL)
        em = cc.load_client(self.dir)["entity_map"]
        self.assertEqual([p["id"] for p in em["people"]], ["customer", "guest"])
        guests = next(x for x in em["links"] if x["label"] == "Guests on their bookings")
        self.assertEqual([h["table"] for h in guests["path"]], ["booking_guests", "bookings"])
        self.assertEqual(em["principal"]["table"], "profiles", "old view: the first person")
        self.assertEqual([x["label"] for x in em["linked"]], ["Bookings", "Payments", "Reviews"],
                         "old view: one-hop links only")
        self.assertIn(("id_number", "government_id"), {(c["column"], c["category"]) for c in em["personal_data"]})

    def bad(self, change, *expect):
        e = copy.deepcopy(HOTEL)
        change(e)
        return self.refused("entity-map.json", *expect, entity=e)

    def test_paths_must_chain_and_end_at_the_person(self):
        self.bad(lambda e: e["links"][3]["path"][1].update(table="payments"), "links[3].path[1].table", "'bookings'")
        self.bad(lambda e: e["links"][0]["path"][0].update(to="rooms.id"), "last hop must end at the person", "profiles.id")
        self.bad(lambda e: e["links"][0]["path"][0].update(to="profiles"), "links[0].path[0].to", "table.column")
        self.bad(lambda e: e["links"][0].update(path=[e["links"][0]["path"][0]] * 5), "at most 4")
        self.bad(lambda e: e["links"][0].update(path=[]), "links[0].path")

    def test_people_and_references(self):
        self.bad(lambda e: e["links"][0].update(person="staff"), "links[0].person", "'staff'")
        self.bad(lambda e: e["people"][1].update(id="customer"), "people[1].id", "used twice")
        self.bad(lambda e: e.update(people=[]), "people")
        self.bad(lambda e: e["people"][0]["columns"].update(age="age"), "columns.age", "not a known column role")
        self.bad(lambda e: e.update(linked=[]), "linked", "not a known key")

    def test_categories_and_holds(self):
        self.bad(lambda e: e["personal_data"][0].update(category="secret"), "personal_data[0].category", "government_id")
        self.bad(lambda e: e["personal_data"].append(dict(e["personal_data"][0])), "listed twice")
        self.bad(lambda e: e["links"][0].pop("hold"), "links[0].hold", "is required")

    def test_version_3_refused(self):
        self.refused("entity-map.json", "config_version must be 1 or 2", entity=dict(HOTEL, config_version=3))


if __name__ == "__main__":
    unittest.main(verbosity=1)
