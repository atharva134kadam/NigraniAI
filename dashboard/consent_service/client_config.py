"""The client this copy of NigraniAI serves: its client folder (Shared contracts C2, C3, C5).

    <client dir>/client.json       who the client is: name, industry, template, what its users are called
    <client dir>/entity-map.json   which table holds the data principals and what links to them
    <client dir>/log-mapping.json  how the client's own log lines map to the NigraniAI Log Format

The folder is NIGRANI_CLIENT_DIR (in dashboard/.env or the environment), relative to the dashboard folder;
default ../clients/shopsmart. load_client() reads and checks all three files: an error names the file and
the key. Defaults are filled in, so callers can rely on every key being present. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parent.parent
DEFAULT_DIR = "../clients/shopsmart"
VERSION = 1

DB_KINDS = ("supabase", "postgres", "mysql")
LOG_SOURCES = ("guardrail_tables", "log_service")
ON_ERASURE = ("delete", "anonymise", "report", "keep")
# Table and column names as they appear in real databases: letters, digits, _ . ( ) - and spaces
# (ShopSmart has "marketing_consent(optional)"). They are always quoted or passed as parameters later.
NAME = re.compile(r"^[A-Za-z0-9_.()\- ]{1,63}$")
CLIENT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class ConfigError(ValueError):
    """A client file is missing, unreadable or has a wrong value. The message names the file and key."""


def client_dir() -> Path:
    raw = (os.getenv("NIGRANI_CLIENT_DIR") or DEFAULT_DIR).strip()
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else DASHBOARD / p).resolve()


class _File:
    """Checks for one JSON file; every error says which file and which key."""

    def __init__(self, path: Path, required: bool = True):
        self.path = path
        self.label = f"{path.parent.name}/{path.name}"
        if not path.exists():
            if required:
                raise ConfigError(f"{self.label}: file not found ({path})")
            self.data = None
            return
        try:
            self.data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise ConfigError(f"{self.label}: not valid JSON ({e})") from e
        if not isinstance(self.data, dict):
            raise ConfigError(f"{self.label}: must be a JSON object")
        v = self.data.get("config_version")
        if v != VERSION:
            raise ConfigError(f"{self.label}: config_version must be {VERSION} (found {v!r}); "
                              "this NigraniAI version reads version 1 files")

    def fail(self, key, msg):
        raise ConfigError(f"{self.label}: {key}: {msg}")

    def obj(self, parent: dict, key: str, where: str, required=True) -> dict | None:
        v = parent.get(key)
        if v is None:
            if required:
                self.fail(f"{where}{key}", "is required")
            return None
        if not isinstance(v, dict):
            self.fail(f"{where}{key}", "must be an object")
        return v

    def text(self, parent: dict, key: str, where: str, required=True, choices=None, pattern=None, max_len=200):
        v = parent.get(key)
        if v is None or v == "":
            if required:
                self.fail(f"{where}{key}", "is required")
            return None
        if not isinstance(v, str):
            self.fail(f"{where}{key}", "must be text")
        v = v.strip()
        if len(v) > max_len:
            self.fail(f"{where}{key}", f"is longer than {max_len} characters")
        if choices and v not in choices:
            self.fail(f"{where}{key}", f"must be one of {', '.join(choices)} (found {v!r})")
        if pattern and not pattern.match(v):
            self.fail(f"{where}{key}", f"{v!r} is not a valid name")
        return v

    def name(self, parent, key, where, required=True):
        return self.text(parent, key, where, required, pattern=NAME, max_len=63)


def _client(f: _File) -> dict:
    d = f.data
    out = {
        "config_version": VERSION,
        "client_id": f.text(d, "client_id", "", pattern=CLIENT_ID, max_len=63),
        "name": f.text(d, "name", "", max_len=120),
        "industry": f.text(d, "industry", "", max_len=60),
        "template": f.text(d, "template", "", pattern=CLIENT_ID, max_len=63),
        "description": f.text(d, "description", "", required=False, max_len=300) or "",
    }
    pl = f.obj(d, "principal_label", "")
    out["principal_label"] = {"singular": f.text(pl, "singular", "principal_label.", max_len=40),
                              "plural": f.text(pl, "plural", "principal_label.", max_len=40)}
    db = f.obj(d, "database", "")
    out["database"] = {"kind": f.text(db, "kind", "database.", choices=DB_KINDS),
                       "env_prefix": f.text(db, "env_prefix", "database.", pattern=re.compile(r"^[A-Z][A-Z0-9_]{0,30}_$"))}
    logs = f.obj(d, "logs", "", required=False) or {}
    out["logs"] = {"source": f.text(logs, "source", "logs.", required=False, choices=LOG_SOURCES) or "guardrail_tables"}
    # Pages & alerts configuration (optional, for page availability feature)
    pages = f.obj(d, "pages", "", required=False) or {}
    out["pages"] = {
        "enabled": [p for p in (pages.get("enabled") or []) if isinstance(p, str)],
        "alerts": [a for a in (pages.get("alerts") or []) if isinstance(a, dict)]
    }
    # Also load entity_types if present
    et = d.get("entity_types")
    if isinstance(et, list):
        out["entity_types"] = [e for e in et if isinstance(e, dict) and e.get("type") and e.get("singular") and e.get("plural")]
    return out


def _link(f: _File, item, where) -> dict:
    """A table linked to the principal by 'via' (principal id) or 'via_auth' (the auth link id)."""
    if not isinstance(item, dict):
        f.fail(where, "must be an object")
    out = {"table": f.name(item, "table", where + ".")}
    via, via_auth = f.name(item, "via", where + ".", False), f.name(item, "via_auth", where + ".", False)
    if bool(via) == bool(via_auth):
        f.fail(where, "needs exactly one of 'via' (column holding the principal's id) or 'via_auth' (holding the auth link id)")
    out["via" if via else "via_auth"] = via or via_auth
    return out


def _entity_map(f: _File) -> dict:
    d = f.data
    p = f.obj(d, "principal", "")
    principal = {"table": f.name(p, "table", "principal."), "id": f.name(p, "id", "principal.")}
    for k in ("name", "email", "phone", "created_at"):
        principal[k] = f.name(p, k, "principal.", required=False)
    al = f.obj(p, "auth_link", "principal.", required=False)
    principal["auth_link"] = None if al is None else {
        "column": f.name(al, "column", "principal.auth_link."), "table": f.name(al, "table", "principal.auth_link."),
        "id": f.name(al, "id", "principal.auth_link."), "created_at": f.name(al, "created_at", "principal.auth_link.", False)}

    e = f.obj(d, "erasure", "", required=False) or {}
    erasure = {k: f.name(e, k, "erasure.", required=False) for k in ("requested_at", "erased_at", "marketing_column")}
    erasure["anonymised_name"] = f.text(e, "anonymised_name", "erasure.", required=False, max_len=80)

    linked, labels = [], set()
    items = d.get("linked") or []
    if not isinstance(items, list):
        f.fail("linked", "must be a list")
    for i, item in enumerate(items):
        w = f"linked[{i}]"
        ln = _link(f, item, w)
        ln["label"] = f.text(item, "label", w + ".", max_len=60)
        if ln["label"].lower() in labels:
            f.fail(w + ".label", f"{ln['label']!r} is used twice")
        labels.add(ln["label"].lower())
        ln["on_erasure"] = f.text(item, "on_erasure", w + ".", choices=ON_ERASURE)
        ln["hold"] = f.text(item, "hold", w + ".", required=False, max_len=40)
        if ln["on_erasure"] == "keep" and not ln["hold"]:
            f.fail(w + ".hold", "is required when on_erasure is 'keep' (the retention rule that requires keeping it)")
        if ln.get("via_auth") and not principal["auth_link"]:
            f.fail(w + ".via_auth", "needs principal.auth_link")
        linked.append(ln)

    s = f.obj(d, "sessions", "", required=False)
    sessions = None
    if s is not None:
        sessions = _link(f, s, "sessions")
        for k in ("revoked", "expires_at", "created_at"):
            sessions[k] = f.name(s, k, "sessions.", required=False)
        if sessions.get("via_auth") and not principal["auth_link"]:
            f.fail("sessions.via_auth", "needs principal.auth_link")

    signals = []
    items = d.get("activity_signals") or []
    if not isinstance(items, list):
        f.fail("activity_signals", "must be a list")
    for i, item in enumerate(items):
        w = f"activity_signals[{i}]"
        sig = _link(f, item, w)
        sig["time"] = f.name(item, "time", w + ".")
        sig["label"] = f.text(item, "label", w + ".", max_len=60)
        if sig.get("via_auth") and not principal["auth_link"]:
            f.fail(w + ".via_auth", "needs principal.auth_link")
        signals.append(sig)

    return {"config_version": VERSION, "principal": principal, "erasure": erasure, "linked": linked,
            "sessions": sessions, "activity_signals": signals}


def _log_mapping(f: _File) -> dict:
    if f.data is None:
        return {"config_version": VERSION, "fields": {}, "defaults": {}, "level_map": {}}
    d = f.data
    out = {"config_version": VERSION}
    for k in ("fields", "defaults", "level_map"):
        v = d.get(k, {})
        if not isinstance(v, dict):
            f.fail(k, "must be an object")
        out[k] = v
    for k, v in out["fields"].items():
        if not isinstance(v, str) or not v:
            f.fail(f"fields.{k}", "must name a NigraniAI Log Format field")
    for k, v in d.items():                      # keep extra keys the log service understands (value_map, timezone)
        out.setdefault(k, v)
    return out


def load_client(directory: Path | str | None = None) -> dict:
    """Read and check the client folder. Returns {"dir", "client", "entity_map", "log_mapping"}."""
    root = Path(directory).resolve() if directory else client_dir()
    if not root.is_dir():
        raise ConfigError(f"client folder not found: {root} (set NIGRANI_CLIENT_DIR in dashboard/.env)")
    client = _client(_File(root / "client.json"))
    entity_map = _entity_map(_File(root / "entity-map.json"))
    log_mapping = _log_mapping(_File(root / "log-mapping.json", required=False))
    return {"dir": str(root), "client": client, "entity_map": entity_map, "log_mapping": log_mapping}


def setup_placeholder() -> dict:
    """The stand-in used while no client folder exists yet (first run: setup mode). Only the Setup wizard
    works then; the e-commerce template's starting files keep the service's start-up code satisfied."""
    return {"dir": str(client_dir()), "setup_required": True,
            "client": {"config_version": VERSION, "client_id": "setup", "name": "", "industry": "", "template": "ecommerce",
                       "description": "", "principal_label": {"singular": "Customer", "plural": "Customers"},
                       "database": {"kind": "supabase", "env_prefix": "SHOP_"}, "logs": {"source": "guardrail_tables"},
                       "pages": {"enabled": [], "alerts": []}, "entity_types": []},
            "entity_map": {"config_version": VERSION, "principal": {"table": "", "id": "id"}, "erasure": {}, "linked": [],
                           "sessions": None, "activity_signals": []},
            "log_mapping": {"config_version": VERSION, "fields": {}, "defaults": {}, "level_map": {}}}


def public_profile(cfg: dict) -> dict:
    """What GET /api/client returns: safe for any signed-in user (no table names, no database settings)."""
    c = cfg["client"]
    out = {"name": c["name"], "industry": c["industry"], "template": c["template"],
           "principal_label": dict(c["principal_label"]),
           "pages": c.get("pages", {"enabled": [], "alerts": []}),
           "entity_types": c.get("entity_types", [])}
    if cfg.get("setup_required"):
        out["setup_required"] = True
    return out


# ---------------------------------------------------------------- industry templates (templates/<id>/)
def templates_dir(cfg: dict | None = None) -> Path:
    """NIGRANI_TEMPLATES_DIR, else the templates/ folder next to clients/ (the team repo's layout)."""
    raw = (os.getenv("NIGRANI_TEMPLATES_DIR") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        return (p if p.is_absolute() else DASHBOARD / p).resolve()
    base = Path(cfg["dir"]) if cfg else client_dir()
    return (base.parent.parent / "templates").resolve()


def starting_file(cfg: dict, name: str) -> Path | None:
    """A starting rule set (default_policy.json, ...): the client's own copy (written when the client was
    activated) wins over its industry template's. None if neither has it."""
    for d in (Path(cfg["dir"]), templates_dir(cfg) / cfg["client"]["template"]):
        if (d / name).is_file():
            return d / name
    return None


def check_schema(value, schema: dict, where: str = "$") -> list[str]:
    """The small part of JSON Schema that templates/schema.json uses (type, const, enum, required,
    properties, additionalProperties: false, items, minItems, minLength, maxLength, minimum, pattern).
    Returns a list of problems; empty means valid."""
    out = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool}
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return [f"{where}: must be a whole number"]
    elif t in types and not isinstance(value, types[t]):
        return [f"{where}: must be a {t}"]
    if "const" in schema and value != schema["const"]:
        out.append(f"{where}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{where}: must be one of {', '.join(map(str, schema['enum']))} (found {value!r})")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            out.append(f"{where}: is empty")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(f"{where}: is longer than {schema['maxLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{where}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, int) and not isinstance(value, bool) and "minimum" in schema and value < schema["minimum"]:
        out.append(f"{where}: must be at least {schema['minimum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                out.append(f"{where}.{k}: is required")
        for k, v in value.items():
            if k in props:
                out += check_schema(v, props[k], f"{where}.{k}")
            elif schema.get("additionalProperties") is False:
                out.append(f"{where}.{k}: is not a known key")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{where}: needs at least {schema['minItems']} item(s)")
        if "items" in schema:
            for i, v in enumerate(value):
                out += check_schema(v, schema["items"], f"{where}[{i}]")
    return out


def check_template(tpl: dict, schema: dict) -> list[str]:
    """Schema problems plus the rules a schema can't say: ids unique, hints point at real purposes and
    holds, patterns compile, legal minimums name a table pattern."""
    problems = check_schema(tpl, schema)
    if problems:
        return problems
    purposes = [p["id"] for p in tpl["purposes"]]
    rules = [r["id"] for r in tpl["retention"]]
    for what, ids in (("purposes", purposes), ("retention", rules)):
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            problems.append(f"$.{what}: duplicate id(s) {', '.join(sorted(dup))}")
    for i, h in enumerate(tpl["table_hints"]):
        w = f"$.table_hints[{i}]"
        if h["purpose"] not in purposes:
            problems.append(f"{w}.purpose: {h['purpose']!r} is not a purpose of this template")
        if h["on_erasure"] == "keep" and h.get("hold") not in rules:
            problems.append(f"{w}.hold: on_erasure 'keep' needs the id of a retention rule (found {h.get('hold')!r})")
    for i, r in enumerate(tpl["retention"]):
        w = f"$.retention[{i}]"
        if r["type"] in ("age", "legal_minimum") and not r.get("table_pattern"):
            problems.append(f"{w}.table_pattern: an {r['type']} rule needs one")
        if r["type"] == "legal_minimum" and not r["legal"]:
            problems.append(f"{w}.legal: a legal minimum must be legal: true")
        if r["legal"] and not r.get("ref"):
            problems.append(f"{w}.ref: a legal rule must cite its law")
    for i, p in [(i, h["pattern"]) for i, h in enumerate(tpl["table_hints"])] + \
                [(i, r.get("table_pattern")) for i, r in enumerate(tpl["retention"]) if r.get("table_pattern")]:
        try:
            re.compile(p)
        except re.error as e:
            problems.append(f"pattern {p!r}: {e}")
    return problems


def load_templates(root: Path | None = None) -> list[dict]:
    """Every valid templates/<id>/template.json (folder name = id). Folders starting with _ are shared parts."""
    root = root or templates_dir()
    schema_file = root / "schema.json"
    if not schema_file.is_file():
        raise ConfigError(f"templates/schema.json not found in {root} (set NIGRANI_TEMPLATES_DIR)")
    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    out = []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
        f = d / "template.json"
        if not f.is_file():
            continue
        try:
            tpl = json.loads(f.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ConfigError(f"templates/{d.name}/template.json: not valid JSON ({e})") from e
        problems = check_template(tpl, schema)
        if not problems and tpl["id"] != d.name:
            problems = [f"$.id: {tpl['id']!r} must match the folder name {d.name!r}"]
        if problems:
            raise ConfigError(f"templates/{d.name}/template.json: " + "; ".join(problems[:5]))
        out.append(tpl)
    return out
