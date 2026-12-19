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
                                                  "principal_label": {"singular": "Patient", "plural": "Patients"},
                                                  "entity_types": [], "pages": {"enabled": [], "alerts": []}})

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


if __name__ == "__main__":
    unittest.main(verbosity=1)
