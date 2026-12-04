"""Every industry template (templates/<id>/template.json) is valid. Standard library. Run from dashboard/:

    python tests/test_templates.py

Uses NIGRANI_TEMPLATES_DIR, else the templates/ folder next to the configured client folder (dashboard/.env).
"""

import copy
import json
import os
import sys
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DASHBOARD / "consent_service"))
import client_config as cc  # noqa: E402


def templates_root():
    if not os.getenv("NIGRANI_CLIENT_DIR") and not os.getenv("NIGRANI_TEMPLATES_DIR"):
        env = DASHBOARD / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8-sig").splitlines():
                if line.strip().startswith("NIGRANI_CLIENT_DIR="):
                    os.environ["NIGRANI_CLIENT_DIR"] = line.split("=", 1)[1].strip()
    return cc.templates_dir()


ROOT = templates_root()
SCHEMA = json.loads((ROOT / "schema.json").read_text(encoding="utf-8")) if (ROOT / "schema.json").exists() else None


@unittest.skipIf(SCHEMA is None, f"templates/schema.json not found in {ROOT}")
class Templates(unittest.TestCase):
    def test_every_template_is_valid(self):
        tpls = cc.load_templates(ROOT)                     # raises ConfigError naming the file and key
        ids = [t["id"] for t in tpls]
        self.assertIn("ecommerce", ids)
        self.assertIn("healthcare", ids)
        for t in tpls:
            for r in t["retention"]:
                if r["legal"] and r["type"] == "legal_minimum" and "DPDP" not in r.get("ref", ""):
                    self.assertTrue(r["needs_legal_review"], f"{t['id']} {r['id']}: an industry law stays under legal review until a lawyer confirms it")

    def test_every_client_folder_names_a_real_template(self):
        ids = {t["id"] for t in cc.load_templates(ROOT)}
        clients = ROOT.parent / "clients"
        for d in sorted(p for p in clients.iterdir() if p.is_dir()) if clients.is_dir() else []:
            cfg = cc.load_client(d)
            self.assertIn(cfg["client"]["template"], ids, d.name)
            holds = {r["id"] for t in cc.load_templates(ROOT) if t["id"] == cfg["client"]["template"] for r in t["retention"]}
            for ln in cfg["entity_map"]["linked"]:
                if ln["on_erasure"] == "keep":
                    self.assertIn(ln["hold"], holds, f"{d.name}: {ln['table']} is held by {ln['hold']}, which its template doesn't define")

    def test_checker_catches_mistakes(self):
        tpl = json.loads((ROOT / "ecommerce" / "template.json").read_text(encoding="utf-8"))
        cases = {
            "$.purposes[0].legal_basis: must be one of": lambda t: t["purposes"][0].update(legal_basis="contract"),
            "$.retention[1].keep.n: must be at least 1": lambda t: t["retention"][1]["keep"].update(n=0),
            "is not a purpose of this template": lambda t: t["table_hints"][0].update(purpose="nope"),
            "needs the id of a retention rule": lambda t: t["table_hints"][0].update(hold="Z9"),
            "must cite its law": lambda t: t["retention"][1].pop("ref"),
            "duplicate id": lambda t: t["purposes"].append(copy.deepcopy(t["purposes"][0])),
            "$.colour: is not a known key": lambda t: t.update(colour="blue"),
            "$.principal_label.plural: is required": lambda t: t["principal_label"].pop("plural"),
        }
        for expect, change in cases.items():
            t = copy.deepcopy(tpl)
            change(t)
            problems = cc.check_template(t, SCHEMA)
            self.assertTrue(any(expect in p for p in problems), f"{expect!r} not in {problems}")
        self.assertEqual(cc.check_template(tpl, SCHEMA), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
