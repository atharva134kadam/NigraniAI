"""The client this copy of NigraniAI serves: its client folder (Shared contracts C2, C3, C5).

    <client dir>/client.json       who the client is: name, industry, template, what its users are called
    <client dir>/entity-map.json   who the data is about and which tables hold their data (C3; version 2 = C6,
                                   docs/contracts/C6-entity-map-v2.md; version 1 files are converted on load)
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
ENTITY_VERSIONS = (1, 2)           # entity-map.json: version 1 (one principal, one-hop links) or 2 (contract C6)

DB_KINDS = ("supabase", "postgres", "mysql")
LOG_SOURCES = ("guardrail_tables", "log_service")
ON_ERASURE = ("delete", "anonymise", "report", "keep")
CATEGORIES = ("name", "contact", "government_id", "financial", "health", "biometric", "children", "location",
              "credentials", "free_text", "other")      # kinds of personal data (C6); the DPDP baseline reads them
MAX_HOPS, MAX_PEOPLE = 4, 5
PERSON_ID = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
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

    def __init__(self, path: Path, required: bool = True, versions=(VERSION,)):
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
        if v not in versions:
            want = " or ".join(map(str, versions))
            raise ConfigError(f"{self.label}: config_version must be {want} (found {v!r}); "
                              f"this NigraniAI version reads version {want} files")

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
    if logs.get("supabase") is not None:
        if out["logs"]["source"] != "log_service":
            f.fail("logs.supabase", "needs logs.source log_service: the log service is what fetches Supabase logs")
        try:
            out["logs"]["supabase"] = supabase_logs(logs["supabase"])
        except ValueError as e:
            f.fail("logs.supabase", str(e))
    return out


SUPABASE_LOG_KINDS = ("api", "auth", "postgres")


def supabase_logs(block) -> dict:
    """Where the log service fetches a client's own Supabase logs: {project_ref, logs, every_seconds,
    backfill_hours}. The access token is never part of it: the log service's admin keeps it on that server.
    Raises ValueError with a message that can be shown."""
    if not isinstance(block, dict):
        raise ValueError("must be an object")
    ref = str(block.get("project_ref") or "").strip()
    if not re.fullmatch(r"[a-z0-9]{10,40}", ref):
        raise ValueError("project_ref must be the project's id: the abcd… in https://abcd….supabase.co")
    kinds = block.get("logs", list(SUPABASE_LOG_KINDS))
    if not isinstance(kinds, list) or not kinds or any(k not in SUPABASE_LOG_KINDS for k in kinds):
        raise ValueError("logs must list one or more of " + ", ".join(SUPABASE_LOG_KINDS))

    def whole(key, default, lo, hi):
        v = block.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"{key} must be a whole number from {lo} to {hi}")
        return v
    return {"project_ref": ref, "logs": [k for k in SUPABASE_LOG_KINDS if k in kinds],
            "every_seconds": whole("every_seconds", 60, 15, 3600), "backfill_hours": whole("backfill_hours", 1, 0, 168)}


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


def _entity_map_v1(f: _File) -> dict:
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

    return {"config_version": 1, "principal": principal, "erasure": erasure, "linked": linked,
            "sessions": sessions, "activity_signals": signals}


# ---------------------------------------------------------------- entity map version 2 (contract C6)
def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s if PERSON_ID.match(s) else "person"


def v1_to_v2(v1: dict, singular: str = "") -> dict:
    """A checked version 1 entity map (_entity_map_v1) as a version 2 file: one person, one-hop paths."""
    p = v1["principal"]
    pid, al = _slug(singular), p.get("auth_link")
    person = {"id": pid, "table": p["table"], "key": p["id"],
              "columns": {k: p[k] for k in ("name", "email", "phone", "created_at") if p.get(k)}}
    if al:
        person["auth_link"] = {k: v for k, v in al.items() if v}
    er = {k: v for k, v in (v1.get("erasure") or {}).items() if v}
    if er:
        person["erasure"] = er

    def path(x):
        if x.get("via"):
            return [{"table": x["table"], "column": x["via"], "to": f"{p['table']}.{p['id']}"}]
        return [{"table": x["table"], "column": x["via_auth"], "to": f"{al['table']}.{al['id']}"}]

    links = [{"person": pid, "label": ln["label"], "path": path(ln), "on_erasure": ln["on_erasure"],
              **({"hold": ln["hold"]} if ln.get("hold") else {})} for ln in v1.get("linked") or []]
    s = v1.get("sessions")
    sessions = [] if not s else [{"person": pid, "path": path(s),
                                  **{k: s[k] for k in ("revoked", "expires_at", "created_at") if s.get(k)}}]
    activity = [{"person": pid, "path": path(a), "time": a["time"], "label": a["label"]} for a in v1.get("activity_signals") or []]
    kinds = {"name": "name", "email": "contact", "phone": "contact"}
    personal = [{"table": p["table"], "column": p[k], "category": c} for k, c in kinds.items() if p.get(k)]
    return {"config_version": 2, "people": [person], "links": links, "session_tables": sessions,
            "activity": activity, "personal_data": personal}


def _ref(f: _File, value, where):
    """'table.column' (split at the last dot, so a schema-qualified table works)."""
    if not isinstance(value, str) or "." not in value:
        f.fail(where, "must be 'table.column'")
    t, c = value.strip().rsplit(".", 1)
    if not NAME.match(t) or not NAME.match(c):
        f.fail(where, f"{value!r} is not a valid 'table.column'")
    return t, c


def _path(f: _File, item: dict, where: str, person: dict) -> list:
    """A list of hops from the table holding the data to the person: each hop says which column of its table
    points at which 'table.column'; the next hop starts at that table; the last one ends at the person's key
    (or at the person's sign-in table, through auth_link)."""
    hops = item.get("path")
    if not isinstance(hops, list) or not hops:
        f.fail(where + ".path", "must be a list of 1 to 4 hops")
    if len(hops) > MAX_HOPS:
        f.fail(where + ".path", f"has {len(hops)} hops; at most {MAX_HOPS}")
    out = []
    for i, h in enumerate(hops):
        w = f"{where}.path[{i}]"
        if not isinstance(h, dict):
            f.fail(w, "must be an object")
        hop = {"table": f.name(h, "table", w + "."), "column": f.name(h, "column", w + ".")}
        hop["to_table"], hop["to_column"] = _ref(f, h.get("to"), w + ".to")
        if out and hop["table"] != out[-1]["to_table"]:
            f.fail(w + ".table", f"must be {out[-1]['to_table']!r}, where the hop before it ends")
        out.append(hop)
    end = (out[-1]["to_table"], out[-1]["to_column"])
    al = person.get("auth_link")
    if end != (person["table"], person["key"]) and not (al and end == (al["table"], al["id"])):
        ok = f"{person['table']}.{person['key']}" + (f" or {al['table']}.{al['id']}" if al else "")
        f.fail(f"{where}.path[{len(out) - 1}].to", f"the last hop must end at the person: {ok}")
    return out


def _entity_map_v2(f: _File) -> dict:
    d = f.data
    known = {"config_version", "people", "links", "session_tables", "activity", "personal_data"}
    for k in d:
        if k not in known:
            f.fail(k, "is not a known key (version 2: people, links, session_tables, activity, personal_data)")
    items = d.get("people")
    if not isinstance(items, list) or not items:
        f.fail("people", f"must list 1 to {MAX_PEOPLE} kinds of people")
    if len(items) > MAX_PEOPLE:
        f.fail("people", f"lists {len(items)}; at most {MAX_PEOPLE}")
    people, ids = [], set()
    for i, p in enumerate(items):
        w = f"people[{i}]"
        if not isinstance(p, dict):
            f.fail(w, "must be an object")
        pid = f.text(p, "id", w + ".", pattern=PERSON_ID, max_len=31)
        if pid in ids:
            f.fail(w + ".id", f"{pid!r} is used twice")
        ids.add(pid)
        person = {"id": pid, "table": f.name(p, "table", w + "."), "key": f.name(p, "key", w + ".")}
        lab = f.obj(p, "label", w + ".", required=False)
        person["label"] = None if lab is None else {"singular": f.text(lab, "singular", w + ".label.", max_len=40),
                                                     "plural": f.text(lab, "plural", w + ".label.", max_len=40)}
        cols = f.obj(p, "columns", w + ".", required=False) or {}
        for k in cols:
            if k not in ("name", "email", "phone", "created_at"):
                f.fail(f"{w}.columns.{k}", "is not a known column role (name, email, phone, created_at)")
        person["columns"] = {k: f.name(cols, k, w + ".columns.", required=False) for k in ("name", "email", "phone", "created_at")}
        al = f.obj(p, "auth_link", w + ".", required=False)
        person["auth_link"] = None if al is None else {
            "column": f.name(al, "column", w + ".auth_link."), "table": f.name(al, "table", w + ".auth_link."),
            "id": f.name(al, "id", w + ".auth_link."), "created_at": f.name(al, "created_at", w + ".auth_link.", False)}
        e = f.obj(p, "erasure", w + ".", required=False) or {}
        er = {k: f.name(e, k, w + ".erasure.", required=False) for k in ("requested_at", "erased_at", "marketing_column")}
        er["anonymised_name"] = f.text(e, "anonymised_name", w + ".erasure.", required=False, max_len=80)
        person["erasure"] = er
        people.append(person)
    by_id = {p["id"]: p for p in people}

    def owner(item, w):
        pid = f.text(item, "person", w + ".", max_len=31)
        if pid not in by_id:
            f.fail(w + ".person", f"{pid!r} is not one of people[].id ({', '.join(by_id)})")
        return by_id[pid]

    def listed(key):
        v = d.get(key) or []
        if not isinstance(v, list):
            f.fail(key, "must be a list")
        for i, x in enumerate(v):
            if not isinstance(x, dict):
                f.fail(f"{key}[{i}]", "must be an object")
        return v

    links, labels = [], set()
    for i, x in enumerate(listed("links")):
        w = f"links[{i}]"
        p = owner(x, w)
        ln = {"person": p["id"], "label": f.text(x, "label", w + ".", max_len=60), "path": _path(f, x, w, p),
              "on_erasure": f.text(x, "on_erasure", w + ".", choices=ON_ERASURE),
              "hold": f.text(x, "hold", w + ".", required=False, max_len=40)}
        if (p["id"], ln["label"].lower()) in labels:
            f.fail(w + ".label", f"{ln['label']!r} is used twice for {p['id']!r}")
        labels.add((p["id"], ln["label"].lower()))
        if ln["on_erasure"] == "keep" and not ln["hold"]:
            f.fail(w + ".hold", "is required when on_erasure is 'keep' (the retention rule that requires keeping it)")
        links.append(ln)

    sessions, seen = [], set()
    for i, x in enumerate(listed("session_tables")):
        w = f"session_tables[{i}]"
        p = owner(x, w)
        if p["id"] in seen:
            f.fail(w + ".person", f"{p['id']!r} already has a session table")
        seen.add(p["id"])
        s = {"person": p["id"], "path": _path(f, x, w, p)}
        for k in ("revoked", "expires_at", "created_at"):
            s[k] = f.name(x, k, w + ".", required=False)
        sessions.append(s)

    activity = []
    for i, x in enumerate(listed("activity")):
        w = f"activity[{i}]"
        p = owner(x, w)
        activity.append({"person": p["id"], "path": _path(f, x, w, p), "time": f.name(x, "time", w + "."),
                         "label": f.text(x, "label", w + ".", max_len=60)})

    personal, cells = [], set()
    for i, x in enumerate(listed("personal_data")):
        w = f"personal_data[{i}]"
        c = {"table": f.name(x, "table", w + "."), "column": f.name(x, "column", w + "."),
             "category": f.text(x, "category", w + ".", choices=CATEGORIES)}
        if (c["table"], c["column"]) in cells:
            f.fail(w, f"{c['table']}.{c['column']} is listed twice")
        cells.add((c["table"], c["column"]))
        personal.append(c)

    return {"config_version": 2, "people": people, "links": links, "session_tables": sessions,
            "activity": activity, "personal_data": personal}


def _legacy_view(v2: dict) -> dict:
    """The version 1 keys (principal, erasure, linked, sessions, activity_signals) for the first person and its
    one-hop links, so code written for version 1 keeps working while it moves to version 2."""
    p = v2["people"][0]
    principal = {"table": p["table"], "id": p["key"], **p["columns"], "auth_link": p["auth_link"]}

    def via(path):
        if len(path) != 1:
            return None
        h = path[0]
        return {"via": h["column"]} if (h["to_table"], h["to_column"]) == (p["table"], p["key"]) else {"via_auth": h["column"]}

    linked = []
    for ln in v2["links"]:
        v = via(ln["path"]) if ln["person"] == p["id"] else None
        if v:
            linked.append({"table": ln["path"][0]["table"], **v, "label": ln["label"], "on_erasure": ln["on_erasure"], "hold": ln["hold"]})
    sessions = None
    for s in v2["session_tables"]:
        v = via(s["path"]) if s["person"] == p["id"] else None
        if v:
            sessions = {"table": s["path"][0]["table"], **v, **{k: s[k] for k in ("revoked", "expires_at", "created_at")}}
    signals = []
    for a in v2["activity"]:
        v = via(a["path"]) if a["person"] == p["id"] else None
        if v:
            signals.append({"table": a["path"][0]["table"], **v, "time": a["time"], "label": a["label"]})
    return {"principal": principal, "erasure": dict(p["erasure"]), "linked": linked, "sessions": sessions,
            "activity_signals": signals}


class _Data(_File):
    """A _File over data already in memory (a converted version 1 map), with the same error messages."""

    def __init__(self, label: str, data: dict):
        self.path, self.label, self.data = None, label, data


def _entity_map(f: _File, singular: str = "") -> dict:
    """Version 2 form (people, links, ...) plus the version 1 keys of the first person (_legacy_view).
    'source_version' says which version the file was."""
    if f.data.get("config_version") == 1:
        v2 = _entity_map_v2(_Data(f.label, v1_to_v2(_entity_map_v1(f), singular)))
    else:
        v2 = _entity_map_v2(f)
    return {**v2, **_legacy_view(v2), "source_version": f.data.get("config_version")}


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
    entity_map = _entity_map(_File(root / "entity-map.json", versions=ENTITY_VERSIONS), client["principal_label"]["singular"])
    log_mapping = _log_mapping(_File(root / "log-mapping.json", required=False))
    return {"dir": str(root), "client": client, "entity_map": entity_map, "log_mapping": log_mapping}


def setup_placeholder() -> dict:
    """The stand-in used while no client folder exists yet (first run: setup mode). Only the Setup wizard
    works then; the e-commerce template's starting files keep the service's start-up code satisfied."""
    return {"dir": str(client_dir()), "setup_required": True,
            "client": {"config_version": VERSION, "client_id": "setup", "name": "", "industry": "", "template": "ecommerce",
                       "description": "", "principal_label": {"singular": "Customer", "plural": "Customers"},
                       "database": {"kind": "supabase", "env_prefix": "SHOP_"}, "logs": {"source": "guardrail_tables"}},
            "entity_map": {"config_version": 2, "source_version": 2, "people": [], "links": [], "session_tables": [],
                           "activity": [], "personal_data": [],
                           "principal": {"table": "", "id": "id"}, "erasure": {}, "linked": [], "sessions": None,
                           "activity_signals": []},
            "log_mapping": {"config_version": VERSION, "fields": {}, "defaults": {}, "level_map": {}}}


def public_profile(cfg: dict) -> dict:
    """What GET /api/client returns: safe for any signed-in user (no table names, no database settings)."""
    c = cfg["client"]
    out = {"name": c["name"], "industry": c["industry"], "template": c["template"],
           "principal_label": dict(c["principal_label"])}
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
    events = tpl.get("events") or {}
    for k, v in events.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", str(k)):
            problems.append(f"$.events.{k}: an event id is lower case letters, digits and _")
        for f in ("text", "example"):
            if not isinstance(v, dict) or not isinstance(v.get(f), str) or not v[f].strip():
                problems.append(f"$.events.{k}.{f}: is required")
    det_ids = [d["id"] for d in tpl.get("extra_detectors") or []]
    if len(det_ids) != len(set(det_ids)):
        problems.append("$.extra_detectors: duplicate id(s)")
    for i, d in enumerate(tpl.get("extra_detectors") or []):
        w, fields = f"$.extra_detectors[{i}]", DETECTOR_FIELDS[d["source"]]
        for m in d["match"]:
            if m["field"] not in fields:
                problems.append(f"{w}.match: {d['source']} has no field {m['field']!r}")
            elif m["op"] == "has" and fields[m["field"]] != "array":
                problems.append(f"{w}.match: 'has' only works on list fields")
        if d.get("group_by") and d["group_by"] not in fields:
            problems.append(f"{w}.group_by: {d['source']} has no field {d['group_by']!r}")
        if d["measure"] == "sum" and fields.get(d.get("sum_field")) != "int":
            problems.append(f"{w}.sum_field: a sum needs a numeric field")
        if d.get("table_pattern") and d["source"] != "database_logs":
            problems.append(f"{w}.table_pattern: only database_logs record tables")
        if d.get("event"):
            if d["event"] not in events:
                problems.append(f"{w}.event: {d['event']!r} is not one of this template's events")
            if d["source"] != "activity_logs" or sum(1 for m in d["match"] if m["field"] == "event" and m["op"] == "eq") != 1:
                problems.append(f"{w}.match: a check on an event reads activity_logs and needs exactly one 'event eq' condition")
        if not d.get("table_pattern") and not d.get("event") and not d["match"]:
            problems.append(f"{w}: a check needs a table pattern, an event or a condition")
    for i, p in [(i, h["pattern"]) for i, h in enumerate(tpl["table_hints"])] + \
                [(i, d["table_pattern"]) for i, d in enumerate(tpl.get("extra_detectors") or []) if d.get("table_pattern")] + \
                [(i, r.get("table_pattern")) for i, r in enumerate(tpl["retention"]) if r.get("table_pattern")]:
        try:
            re.compile(p)
        except re.error as e:
            problems.append(f"pattern {p!r}: {e}")
    return problems


# The fields of each log source a breach detector can read (contract C9 for database_logs).
DETECTOR_FIELDS = {
    "activity_logs": {"service": "text", "level": "text", "kind": "text", "event": "text", "route": "text",
                      "http_method": "text", "http_status": "int", "actor_type": "text", "actor_ref": "text",
                      "data_category": "text", "severity": "text", "purpose": "text", "consent_status": "text",
                      "risk_indicators": "array", "masked_pii_types": "array"},
    "database_logs": {"service": "text", "level": "text", "event": "text", "operation": "text", "db_table": "text",
                      "data_category": "text", "personal_data": "bool", "row_count": "int", "status": "text",
                      "sql_state": "text", "slow": "bool", "duration_ms": "int"},
}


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
