"""The Setup wizard's backend (/api/setup/*, Shared contracts C5). Root user only; server.py routes here.

A client's admin connects their database, confirms what NigraniAI found and activates. Nothing here
writes to the client's database (connectors are read-only), and database secrets are never stored:
they arrive with test-db and discover only, and activation prints the .env lines to paste instead.

    GET  /api/setup/state       the saved draft: {step, client, entity_map, policy, retention, log_mapping, done}
    POST /api/setup/test-db     {kind, url | supabase_url + service_key} -> the connector's test() result
                                (Supabase with a postgresql:// login also reports tables whose rows it can't see)
    POST /api/setup/discover    same body -> the scan (db_scan.py): {tables, personal_columns, not_personal,
                                foreign_keys, principal_candidates, scan}; "sample": false judges by names only
    GET  /api/setup/templates   the industry templates
    PUT  /api/setup/draft       {step?, client, entity_map, policy, retention, log_mapping} -> {saved, baseline}
    POST /api/setup/activate    writes clients/<id>/ (client, entity map, log mapping, starting rule sets)
    GET  /api/setup/log-status  {source, last_line_at, lines_24h}

The draft lives in data/setup/draft.json (no secrets), the last discovery in data/setup/discover.json
(table and column names only, never values). Standard library only; drivers load inside connectors/.
"""

from __future__ import annotations

import copy
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import client_config
import db_scan
import dpdp_baseline
import pii_engine

DASHBOARD = Path(__file__).resolve().parent.parent
if str(DASHBOARD) not in sys.path:
    sys.path.insert(0, str(DASHBOARD))          # the connectors package lives in dashboard/connectors

SECRET_KEYS = re.compile(r"(url|key|password|secret|token|db_fields)", re.I)
NAME = client_config.NAME


class SetupError(ValueError):
    """A request the wizard should show to the admin (400)."""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- connecting (secrets only in memory)
def connector_settings(body: dict) -> dict:
    """The request's connection fields -> connectors.from_settings() keys. Accepts the plan's names
    (kind, url / supabase_url, service_key) and the wizard's form names (DB_URL, SUPABASE_URL, ...)."""
    if not isinstance(body, dict):
        raise SetupError("send the connection settings as a JSON object")
    low = {str(k).lower(): v for k, v in body.items()}
    kind = str(low.get("kind") or low.get("db_kind") or "").strip().lower()
    if kind not in client_config.DB_KINDS:
        raise SetupError("kind must be supabase, postgres or mysql")
    if kind == "supabase":
        # Recommended: a read-only database login (nigrani_reader) as a postgresql:// URL. Also accepted: the
        # project's https URL and an API key (which can't be limited to reading).
        db_url = str(low.get("db_url") or "").strip()
        url = str(low.get("supabase_url") or low.get("url") or "").strip()
        if not db_url and url.startswith(("postgresql://", "postgres://")):
            db_url = url
        if db_url:
            if not db_url.startswith(("postgresql://", "postgres://")):
                raise SetupError("a Supabase database login is a URL like postgresql://nigrani_reader.<project-ref>:<password>@<pooler host>:5432/postgres")
            return {"DB_KIND": kind, "DB_URL": db_url}
        key = str(low.get("supabase_service_key") or low.get("service_key") or low.get("key") or "").strip()
        if not url.startswith("https://") or not key:
            raise SetupError("Supabase needs a read-only database login (postgresql://…), or its https URL and a key")
        return {"DB_KIND": kind, "SUPABASE_URL": url, "SUPABASE_SERVICE_KEY": key}
    url = str(low.get("db_url") or low.get("url") or "").strip()
    scheme = "postgres" if kind == "postgres" else "mysql"
    if not url.startswith((scheme, "postgresql://") if kind == "postgres" else ("mysql://", "mysql+pymysql://")):
        raise SetupError(f"{kind} needs a connection URL like {'postgresql' if kind == 'postgres' else 'mysql'}://user:password@host:port/database")
    return {"DB_KIND": kind, "DB_URL": url}


def _connect(body):
    try:
        import connectors
    except ImportError as e:                                # pragma: no cover - the package ships with the dashboard
        raise SetupError(f"the connectors package is missing: {e}")
    settings = connector_settings(body)
    try:
        return connectors.from_settings(settings)
    except connectors.ConnectorError as e:
        raise SetupError(_scrub(str(e), settings))


def _scrub(text, settings):
    """Error messages from drivers can echo the URL; never send a password or key back."""
    for k, v in settings.items():
        if k != "DB_KIND" and v:
            text = text.replace(v, "<hidden>")
    return re.sub(r"://([^:/@\s]+):[^@\s]+@", r"://\1:<hidden>@", text)


READ_ONLY_SQL = {
    "postgres": ("CREATE ROLE nigrani_reader LOGIN PASSWORD '<choose a password>';\n"
                 "GRANT CONNECT ON DATABASE <database> TO nigrani_reader;\n"
                 "GRANT USAGE ON SCHEMA public TO nigrani_reader;\n"
                 "GRANT SELECT ON ALL TABLES IN SCHEMA public TO nigrani_reader;\n"
                 "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO nigrani_reader;"),
    "mysql": ("CREATE USER 'nigrani_reader'@'%' IDENTIFIED BY '<choose a password>';\n"
              "GRANT SELECT ON <database>.* TO 'nigrani_reader'@'%';"),
    "supabase": ("-- In the Supabase SQL editor: a login that can only read. Then, in Connect (top of the project page),\n"
                 "-- copy the Session pooler URL and replace its user with nigrani_reader.<project-ref> and the password.\n"
                 "CREATE ROLE nigrani_reader LOGIN PASSWORD '<choose a password>';\n"
                 "GRANT USAGE ON SCHEMA public TO nigrani_reader;\n"
                 "GRANT SELECT ON ALL TABLES IN SCHEMA public TO nigrani_reader;\n"
                 "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO nigrani_reader;"),
}


def test_db(body):
    settings = connector_settings(body)
    c = _connect(body)
    try:
        r = c.test()
    finally:
        c.close()
    r["problems"] = [_scrub(p, settings) for p in r.get("problems") or []]
    if r.get("read_only") is not True:
        r["read_only_sql"] = READ_ONLY_SQL[settings["DB_KIND"]]
    r.setdefault("rows_visible", True)
    return r


# ---------------------------------------------------------------- discovery (names only, never values)
def discover(body, data_dir: Path, templates_root: Path | None = None):
    """body: the connection settings, plus "template" (the chosen template id) to check its reference setup."""
    c = _connect(body)
    try:
        schema = c.schema()
        fks = c.foreign_keys()
        samples, est, errors = db_scan.read_samples(c, schema) if (body or {}).get("sample", True) is not False else ({}, {}, {})
        out = describe_schema(schema, fks, samples, est, errors)
        del samples                                       # the sampled values go no further than the scan
        sname = getattr(c, "schema_name", None) or getattr(c, "database", None) or "public"
        out["schema_name"] = sname if re.fullmatch(r"[A-Za-z0-9_$-]{1,64}", str(sname)) else "public"   # database logs name tables schema.table
    finally:
        c.close()
    tid = str((body or {}).get("template") or "")
    if templates_root and client_config.CLIENT_ID.match(tid) and (templates_root / tid / "template.json").is_file():
        ref = load_reference(templates_root / tid)
        if ref:
            missing = reference_missing(ref, out)
            out["reference"] = {"name": ref["name"], "match": not missing, "missing": missing[:10],
                                **({"entity_map": ref["entity_map"], "consent": ref["consent"], "log_mapping": ref["log_mapping"],
                                    "events": current_events(ref["docs"].get("breach") or {})} if not missing else {})}
    d = data_dir / "setup"
    d.mkdir(parents=True, exist_ok=True)
    (d / "discover.json").write_text(json.dumps({"at": now_iso(), **out}, indent=1), encoding="utf-8")
    return out


def infer_links(schema: dict, fks: list) -> list:
    """Links a database didn't declare as foreign keys, from column names: customer_id -> customers.id,
    auth_user_id -> auth_users.id. Many real databases (ShopSmart's among them) declare few or none."""
    known = {(f["table"], f["column"]) for f in fks}
    out = []
    for t in sorted(schema):
        for col in (c["name"] for c in schema[t]):
            if not col.endswith("_id") or col == "id" or (t, col) in known:
                continue
            base = col[:-3]
            for cand in (base + "s", base + "es", base[:-1] + "ies" if base.endswith("y") else None, base):
                if cand and cand != t and cand in schema and any(c["name"] == "id" for c in schema[cand]):
                    out.append({"table": t, "column": col, "ref_table": cand, "ref_column": "id", "inferred": True})
                    break
    return out


def describe_schema(schema: dict, fks: list, samples: dict | None = None, estimates: dict | None = None,
                    errors: dict | None = None) -> dict:
    """The scan (db_scan.py) over the declared foreign keys plus the links inferred from column names.
    Without samples it judges by column names only."""
    return db_scan.scan(schema, list(fks) + infer_links(schema, fks), samples, estimates, errors)


# ---------------------------------------------------------------- a template's reference setup
# A template may carry the full setup of its reference database (templates/<id>/template.json "reference":
# its entity map, plus the template's default_*.json rule sets). The e-commerce template's reference is the
# ShopSmart demo shop. When a client's database has every table and column that setup uses, the wizard
# offers it, and if the admin keeps it, activation writes exactly those rule sets.
def load_reference(tdir: Path) -> dict | None:
    tpl = json.loads((tdir / "template.json").read_text(encoding="utf-8"))
    ref = tpl.get("reference")
    files = {k: tdir / f"default_{k}.json" for k in ("policy", "retention", "breach", "datamap")}
    if not ref or not all(f.is_file() for f in files.values()) or not (tdir / ref["entity_map"]).is_file():
        return None
    em = json.loads((tdir / ref["entity_map"]).read_text(encoding="utf-8"))
    docs = {k: json.loads(f.read_text(encoding="utf-8")) for k, f in files.items()}
    fm = docs["policy"].get("field_map") or {}
    lm = json.loads((tdir / ref["log_mapping"]).read_text(encoding="utf-8")) if ref.get("log_mapping") and (tdir / ref["log_mapping"]).is_file() else None
    return {"name": ref.get("name") or tpl["name"], "client_name": ref.get("client_name") or "", "entity_map": em, "log_mapping": lm,
            "consent": {k: fm[k] for k in ("notice_version", "consented_at") if fm.get(k)}, "docs": docs}


def reference_needs(ref: dict) -> set:
    """Every (table, column) the reference setup reads in the client's database."""
    em, pol, ret = ref["entity_map"], ref["docs"]["policy"], ref["docs"]["retention"]
    if is_v2(em):                                        # several kinds of people and link paths (the hotel)
        view = client_config._entity_map(client_config._Data("entity-map.json", copy.deepcopy(em)), "")
        need = set(entity_refs(view, ref["consent"]))
        p = {"table": view["people"][0]["table"]}
        return _policy_needs(need, p, pol, ret)
    p = em["principal"]
    need = {(p["table"], p.get(k)) for k in ("id", "name", "email", "phone", "created_at")}
    if p.get("auth_link"):
        al = p["auth_link"]
        need |= {(p["table"], al["column"]), (al["table"], al["id"])}
    need |= {(p["table"], v) for v in (em.get("erasure") or {}).values() if v and v != (em.get("erasure") or {}).get("anonymised_name")}
    for x in list(em.get("linked") or []) + [em.get("sessions")] + list(em.get("activity_signals") or []):
        if x:
            need |= {(x["table"], x.get(k)) for k in ("via", "via_auth", "time", "revoked", "expires_at", "created_at")}
    return _policy_needs(need, p, pol, ret)


def _policy_needs(need: set, p: dict, pol: dict, ret: dict) -> set:
    """What the reference's policy and retention schedule read, added to the entity map's needs."""
    need |= {(pol["principal"]["table"], pol["principal"]["id_column"])} | {(p["table"], v) for v in (pol.get("field_map") or {}).values()}
    for a in pol.get("activities") or []:
        need |= {(a["table"], a.get(k)) for k in ("principal_column", "time_column", "type_column")}
        pv = a.get("principal_via") or {}
        if pv:
            need |= {(a["table"], pv.get("column")), (pv.get("table"), pv.get("key")), (pv.get("table"), pv.get("principal_column"))}
    for r in ret.get("rules") or []:
        if r.get("source", "shop") == "shop" and r.get("table"):
            need |= {(r["table"], r.get("clock_column")), (r["table"], r.get("filter_column"))}
    need |= {(p["table"], ret.get("marketing_column"))}
    return {(t, c) for t, c in need if t}


def reference_missing(ref: dict, discovered: dict) -> list[str]:
    cols = {t["name"]: {c["name"] for c in t["columns"]} for t in discovered.get("tables", [])}
    out = []
    for t, c in sorted(reference_needs(ref), key=lambda x: (x[0], x[1] or "")):
        if t not in cols:
            out.append(f"table {t}")
        elif c and c not in cols[t]:
            out.append(f"column {t}.{c}")
    return list(dict.fromkeys(out))


def _same_entity_map(a: dict, b: dict, singular: str = "") -> bool:
    if is_v2(a) or is_v2(b):                               # compare the checked version 2 forms
        def v2(em):
            try:
                d = {**em, "config_version": 2 if is_v2(em) else 1}
                v = client_config._entity_map(client_config._Data("entity-map.json", copy.deepcopy(d)), singular)
            except client_config.ConfigError:
                return None
            for p in v["people"]:
                if (p.get("erasure") or {}).get("anonymised_name"):
                    p["erasure"]["anonymised_name"] = p["erasure"]["anonymised_name"].strip().lower()
                p.pop("label", None)
            return {"people": v["people"], **{k: sorted(v[k], key=lambda x: json.dumps(x, sort_keys=True))
                                              for k in ("links", "session_tables", "activity")}}
        va = v2(a)
        return va is not None and va == v2(b)

    def norm(em):
        em = copy.deepcopy(em or {})
        em.pop("config_version", None)
        er = em.get("erasure") or {}
        if er.get("anonymised_name"):
            er["anonymised_name"] = er["anonymised_name"].strip().lower()
        em["erasure"] = {k: v for k, v in er.items() if v}
        p = {k: v for k, v in (em.get("principal") or {}).items() if v}
        if p.get("auth_link"):
            p["auth_link"] = {k: v for k, v in p["auth_link"].items() if v}
        em["principal"] = p
        em["linked"] = sorted(({k: v for k, v in x.items() if v} for x in em.get("linked") or []), key=lambda x: x["table"])
        em["sessions"] = {k: v for k, v in (em.get("sessions") or {}).items() if v} or None
        em["activity_signals"] = sorted(({k: v for k, v in x.items() if v} for x in em.get("activity_signals") or []), key=lambda x: x["table"])
        return em
    return norm(a) == norm(b)


def _same_rules(draft_list, template_list, keys) -> bool:
    if not draft_list:
        return True
    pick = lambda xs: [{k: x.get(k) for k in keys} for x in xs]
    return pick(draft_list) == pick(template_list)


def starting_rules(draft: dict, template: dict, tdir: Path, discovered: dict | None, core: dict):
    """(rule sets, "reference" | "template"). The reference setup's rule sets when the database matches it
    and the admin kept its answers and the template's purposes and retention; otherwise built from the template."""
    ref = load_reference(tdir) if tdir else None
    if ref and discovered and not reference_missing(ref, discovered) \
            and (draft.get("children") or {}) == {k: v for k, v in (ref["docs"]["policy"].get("children") or {}).items() if k != "adult_age"} \
            and _same_entity_map(draft["entity_map"], ref["entity_map"], draft["client"]["principal_label"]["singular"]) \
            and all((draft.get("consent") or {}).get(k) == v for k, v in ref["consent"].items()) \
            and _same_rules((draft.get("policy") or {}).get("purposes"), template["purposes"], ("id", "name", "legal_basis", "consent_type")) \
            and _same_rules((draft.get("retention") or {}).get("rules"), template["retention"], ("id", "type", "keep", "action")):
        docs = copy.deepcopy(ref["docs"])
        old, new = ref["client_name"], draft["client"]["name"]
        if old and new and old != new:            # the reference shop's name -> this client's, in titles only
            for doc in docs.values():
                for k in ("name", "organisation"):
                    if isinstance(doc.get(k), str):
                        doc[k] = doc[k].replace(old, new)
        name_events(docs.get("breach") or {}, draft.get("events"), keep_unnamed=True)
        return docs, "reference"
    return build_rule_sets(draft, template, discovered, core), "template"


# ---------------------------------------------------------------- the draft
def _drop_secrets(x):
    if isinstance(x, dict):
        return {k: _drop_secrets(v) for k, v in x.items() if not (SECRET_KEYS.search(str(k)) and k not in ("env_prefix",))}
    if isinstance(x, list):
        return [_drop_secrets(v) for v in x]
    return x


def normalise_draft(body: dict) -> dict:
    """The wizard's draft -> Shared contracts shapes (C2 client, C3 entity map, C5 log mapping), with the
    wizard's own field names accepted too. Connection secrets are removed."""
    if not isinstance(body, dict):
        raise SetupError("the draft must be a JSON object")
    body = copy.deepcopy(body)
    # Connection settings only ever arrive with the client (db_fields, url, key ...) or at the top level;
    # log field names such as "url.path" are data, not secrets.
    body = {k: v for k, v in body.items() if not SECRET_KEYS.search(str(k))}
    body["client"] = _drop_secrets(body.get("client") or {})
    c = body["client"]
    label = c.get("principal_label") or {"singular": c.get("singular"), "plural": c.get("plural")}
    name = str(c.get("name") or "").strip()
    client = {
        "name": name,
        "client_id": c.get("client_id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:63],
        "industry": c.get("industry") or c.get("template") or "",
        "template": c.get("template") or "",
        "description": c.get("description") or "",
        "principal_label": {"singular": (label or {}).get("singular") or "", "plural": (label or {}).get("plural") or ""},
        "database": {"kind": (c.get("database") or {}).get("kind") or c.get("db_kind") or "",
                     "env_prefix": (c.get("database") or {}).get("env_prefix") or "SHOP_"},
        "logs": {"source": (c.get("logs") or {}).get("source") or (body.get("log_mapping") or {}).get("source") or "guardrail_tables"},
    }
    sb = (c.get("logs") or {}).get("supabase")
    if sb and client["logs"]["source"] == "log_service":
        try:
            client["logs"]["supabase"] = client_config.supabase_logs(sb)
        except ValueError:
            client["logs"]["supabase"] = sb                    # kept as typed, so Check says what is wrong
    em = copy.deepcopy(body.get("entity_map") or {})
    consent = {}
    if is_v2(em):                                          # contract C6: people, links with paths, categories
        em["config_version"] = 2
    else:
        er = em.get("erasure") or {}
        consent = {k: er.pop(k) for k in ("notice_version", "consented_at") if k in er}   # consent facts go to the policy
        em["erasure"] = {
            "requested_at": er.get("requested_at") or er.get("deletion_requested_at"),
            "erased_at": er.get("erased_at"),
            "anonymised_name": er.get("anonymised_name"),
            "marketing_column": er.get("marketing_column") or er.get("marketing_opt_in"),
        }
        em["erasure"] = {k: v for k, v in em["erasure"].items() if v}
    lm = copy.deepcopy(body.get("log_mapping") or {})
    lm.pop("source", None)
    extra = {k: v for k, v in lm.items() if k in ("_about", "value_map", "timezone")}   # understood by the log service
    events = body.get("events") if isinstance(body.get("events"), dict) else {}
    return {"step": body.get("step") if isinstance(body.get("step"), int) else 0,
            "client": client, "entity_map": em,
            "events": {str(k): str(v or "").strip() for k, v in events.items()}, "consent": {**consent, **(body.get("consent") or {})},
            "policy": body.get("policy") or {}, "retention": body.get("retention") or {},
            "children": children_settings(body.get("children")),
            "log_mapping": {**({"_about": extra.pop("_about")} if "_about" in extra else {}),
                            "fields": lm.get("fields") or {}, "defaults": lm.get("defaults") or {},
                            "level_map": lm.get("level_map") or {}, **extra}}


AGE_KINDS = ("dob", "age", "minor")
ADULT_AGE = 18                                             # DPDP Act s.2(f): a child is under 18


def children_settings(raw) -> dict:
    """The wizard's Children section (DPDP s.9): how each person's age is known and where a parent's or
    guardian's consent is recorded. {} when not set up. Column names only; check_draft checks them.
      age:      {"column", "kind": "dob" (date of birth) | "age" (years) | "minor" (true for under 18)}
      guardian: {"column"} on the person's table, or {"table", "principal_column", "time"} in a linked table"""
    if not isinstance(raw, dict) or not isinstance(raw.get("age"), dict) or not raw["age"].get("column"):
        return {}
    age = raw["age"]
    out = {"age": {"column": str(age["column"]), "kind": age.get("kind") if age.get("kind") in AGE_KINDS else "dob"}}
    g = raw.get("guardian") if isinstance(raw.get("guardian"), dict) else {}
    if g.get("table") and g.get("principal_column") and g.get("time"):
        out["guardian"] = {k: str(g[k]) for k in ("table", "principal_column", "time")}
    elif g.get("column"):
        out["guardian"] = {"column": str(g["column"])}
    return out


def children_refs(draft: dict) -> list:
    """The (table, column) pairs the Children section reads."""
    ch = draft.get("children") or {}
    if not ch:
        return []
    first = entity_view(draft)["people"][0]["table"]
    g = ch.get("guardian") or {}
    return [(first, ch["age"]["column"])] + ([(first, g["column"])] if g.get("column") else
                                             [(g["table"], g["principal_column"]), (g["table"], g["time"])] if g else [])


# Consent rules for children (DPDP s.9), added to a client's policy when its setup knows ages.
CHILD_RULES = [
    {"id": "R9", "type": "child_guardian_consent", "name": "Child's data processed without a parent's consent",
     "severity": "critical", "enabled": True, "dpdp_ref": "DPDP Act 2023 · s.9(1); DPDP Rules 2025 · Rule 10",
     "params": {"grace_seconds": 0}},
    {"id": "R10", "type": "child_tracking", "name": "Tracking or targeted ads for a child",
     "severity": "critical", "enabled": True, "dpdp_ref": "DPDP Act 2023 · s.9(3)", "params": {}},
]


def is_v2(em: dict) -> bool:
    return isinstance(em, dict) and (em.get("config_version") == 2 or "people" in em)


def entity_view(draft: dict) -> dict:
    """The draft's entity map, checked, in version 2 form plus the version 1 keys of its first person
    (client_config._entity_map). Raises client_config.ConfigError when it isn't valid."""
    em = draft["entity_map"]
    data = {**em, "config_version": 2 if is_v2(em) else 1}
    return client_config._entity_map(client_config._Data("entity-map.json", data), draft["client"]["principal_label"]["singular"])


def _files(draft: dict) -> dict:
    em = draft["entity_map"]
    return {"client.json": {"config_version": 1, **draft["client"]},
            "entity-map.json": {**em, "config_version": 2 if is_v2(em) else 1},
            "log-mapping.json": {"config_version": 1, **draft["log_mapping"]}}


def check_draft(draft: dict, templates: list[dict], discovered: dict | None) -> list[str]:
    """Problems that would stop activation: the client folder rules, the template, and table and column
    names that don't exist in the discovered database."""
    problems = []
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / (draft["client"]["client_id"] or "client")
        d.mkdir()
        for name, doc in _files(draft).items():
            (d / name).write_text(json.dumps(doc), encoding="utf-8")
        loaded = False
        try:
            client_config.load_client(d)
            loaded = True
        except client_config.ConfigError as e:
            problems.append(str(e).split(": ", 1)[-1])
    if draft["client"]["template"] and draft["client"]["template"] not in {t["id"] for t in templates}:
        problems.append(f"template {draft['client']['template']!r} does not exist")
    if discovered and loaded:
        cols = {t["name"]: {c["name"] for c in t["columns"]} for t in discovered.get("tables", [])}
        refs = entity_refs(entity_view(draft), draft.get("consent") or {}) + children_refs(draft)
        for table, col in refs:
            if not table or not col:
                continue
            if table not in cols:
                problems.append(f"table {table!r} was not found in the database")
            elif col not in cols[table]:
                problems.append(f"column {table}.{col} was not found in the database")
    return list(dict.fromkeys(problems))


def consent_columns(consent: dict) -> list:
    """The columns a consent mapping names; a value may be one column or a list of them."""
    out = []
    for v in (consent or {}).values():
        out += [c for c in (v if isinstance(v, list) else [v]) if isinstance(c, str) and c]
    return list(dict.fromkeys(out))


def entity_refs(view: dict, consent: dict) -> list:
    """Every (table, column) a checked entity map (entity_view) reads, in order."""
    refs = []
    for p in view["people"]:
        refs.append((p["table"], p["key"]))
        refs += [(p["table"], v) for v in p["columns"].values() if v]
        al = p.get("auth_link")
        if al:
            refs += [(p["table"], al["column"]), (al["table"], al["id"]), (al["table"], al.get("created_at"))]
        refs += [(p["table"], (p.get("erasure") or {}).get(k)) for k in ("requested_at", "erased_at", "marketing_column")]
    first = view["people"][0]["table"]
    refs += [(first, c) for c in consent_columns(consent)]
    for key, extra in (("links", ()), ("session_tables", ("revoked", "expires_at", "created_at")), ("activity", ("time",))):
        for x in view.get(key) or []:
            for h in x["path"]:
                refs += [(h["table"], h["column"]), (h["to_table"], h["to_column"])]
            refs += [(x["path"][0]["table"], x.get(k)) for k in extra]
    refs += [(c["table"], c["column"]) for c in view.get("personal_data") or []]
    return list(dict.fromkeys((t, c) for t, c in refs if t and c))


# ---------------------------------------------------------------- suggested link paths (wizard step 5)
def _label(table: str) -> str:
    return re.sub(r"[_\s]+", " ", table).strip().capitalize()


def link_paths(discovered: dict, table: str, key: str = "id", auth_link: dict | None = None,
               max_hops: int = client_config.MAX_HOPS) -> list[dict]:
    """Every table that leads to a person (table.key, or its sign-in table through auth_link) through the
    database's links (declared and inferred foreign keys), each with its shortest path in contract C6 form:
    hops from the table holding the data to the person. Shorter paths first, then by table name."""
    fks = sorted(discovered.get("foreign_keys") or [], key=lambda f: (f["table"], f["column"], f["ref_table"]))
    ends = {(table, key)} | ({(auth_link["table"], auth_link["id"])} if auth_link else set())
    skip = {table} | ({auth_link["table"]} if auth_link else set())
    personal = {t["name"]: bool(t.get("personal")) for t in discovered.get("tables") or []}
    best, level = {}, {}
    for f in fks:                                          # one hop: a column pointing at the person
        if (f["ref_table"], f["ref_column"]) in ends and f["table"] not in skip and f["table"] not in level:
            level[f["table"]] = [{"table": f["table"], "column": f["column"], "to": f"{f['ref_table']}.{f['ref_column']}"}]
    hops = 1
    while level and hops <= max_hops:
        best.update(level)
        nxt = {}
        for f in fks:                                      # one more hop: a column pointing at a table already reached
            if f["ref_table"] in level and f["table"] not in skip and f["table"] not in best and f["table"] not in nxt:
                nxt[f["table"]] = [{"table": f["table"], "column": f["column"], "to": f"{f['ref_table']}.{f['ref_column']}"}] + level[f["ref_table"]]
        level, hops = nxt, hops + 1
    out = [{"table": t, "label": _label(t), "hops": len(p), "personal": personal.get(t, False), "path": p} for t, p in best.items()]
    return sorted(out, key=lambda x: (x["hops"], x["table"]))


# ---------------------------------------------------------------- dry run (wizard step 10)
DRY_SAMPLE = 20


def dry_run_checks(db, view: dict, consent: dict, labels: dict, retention: dict) -> list[dict]:
    """Every page's reads, run once on the real database before activation: [{"id", "page", "ok", "text"}].
    `db` is a shop_db.ShopDB (or anything with its methods). Only counts are kept, never values."""
    import shop_db
    out = []

    def check(cid, page, fn):
        try:
            ok, text = fn()
        except Exception as e:                             # a read that fails is the finding
            ok, text = False, f"{type(e).__name__}: {str(e)[:200]}"
        out.append({"id": cid, "page": page, "ok": ok, "text": text})

    check("database", "all", lambda: (True, f"{len(db.schema())} tables readable"))
    samples = {}
    for p in view["people"]:
        who = ((p.get("label") or {}).get("plural") or p["table"]).lower()

        def people(p=p, who=who):
            n = db.count(p["table"])
            cols = list(dict.fromkeys([p["key"]] + [v for v in p["columns"].values() if v]
                                      + ([p["auth_link"]["column"]] if p.get("auth_link") else [])
                                      + consent_columns(consent)))
            rows = db.select(p["table"], cols, limit=DRY_SAMPLE)
            samples[p["id"]] = rows
            if n and not rows:
                return False, (f"{p['table']} has {n} rows but this login sees none: row-level security is hiding "
                               "them. Use a key or login that can read every row.")
            return True, f"{n} {who} in {p['table']}"
        check(f"people:{p['id']}", "consent", people)
        rows = samples.get(p["id"]) or []
        for key, page in (("links", "datamap"), ("session_tables", "retention"), ("activity", "retention")):
            for x in shop_db.links_of(view, p, key):
                name = x.get("label") or x["path"][0]["table"]

                def linked(x=x, name=name, rows=rows):
                    cols = [x["time"]] if key == "activity" else []
                    found = shop_db.rows_by_person(db, p, x["path"], rows, cols)
                    n = sum(len(v) for v in found.values())
                    hops = len(x["path"])
                    return True, (f"{name}: {n} rows for {len(found)} of the {len(rows)} sampled {who}"
                                  f" ({hops} hop{'s' if hops != 1 else ''})")
                check(f"{key}:{p['id']}:{_key(name)}", page, linked)
    if consent and view["people"]:
        p = view["people"][0]
        rows = samples.get(p["id"]) or []
        cols = consent_columns({k: consent.get(k) for k in ("notice_version", "consented_at")})
        filled = lambda r: any(r.get(c) not in (None, "") for c in cols)
        check("consent", "consent", lambda: (True, f"{sum(1 for r in rows if filled(r))} of the {len(rows)} sampled "
                                                   f"have their consent recorded ({', '.join(cols)})"))
    rules = (retention or {}).get("rules") or []
    er = next((r for r in rules if r.get("type") == "erasure"), None)
    ina = next((r for r in rules if r.get("type") == "inactivity"), None)
    if er:
        def erasure():
            r = shop_db.erasure_status(db, view, labels, 0, (retention or {}).get("marketing_column") or "")
            if r.get("unavailable"):
                return True, "Erasure requests aren't recorded in the database: erasure tracking will be off"
            return True, f"{len(r['requests'])} erasure requests found"
        check("erasure", "retention", erasure)
    if ina:
        def inactivity():
            k = ina.get("keep") or {}
            days = int(k.get("n") or 0) * {"days": 1, "months": 30, "years": 365}.get(k.get("unit"), 1)
            r = shop_db.inactivity_status(db, view, days, int(ina.get("notice_hours") or 48), limit=1)
            return True, f"{r['customers']} people checked for inactivity, {r['counts']['overdue']} past the deadline"
        check("inactivity", "retention", inactivity)
    return out


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")


# ---------------------------------------------------------------- building the starting rule sets
EVENT_NAME = re.compile(r"^[A-Za-z0-9:.+\-_ ]{1,64}$")     # the server's SAFE_VAL: what a detector condition accepts


def event_problems(events: dict, known: dict) -> list[str]:
    """The draft's event names ({event id: the name in the client's logs}) against the events the detectors
    watch ({event id: {"text": ...}}). An empty name is allowed: that detector stays off until it is named."""
    out = []
    for k, v in (events or {}).items():
        if k not in known:
            out.append(f"events: {k!r} is not an event any detector watches ({', '.join(known) or 'none'})")
        elif v and not EVENT_NAME.match(v):
            out.append(f"events: the name for {k!r} may only hold letters, digits, spaces and : . + - _ (at most 64)")
    return out


def name_events(breach: dict, events: dict, keep_unnamed: bool) -> dict:
    """Put the client's event names into the detectors that watch them. An event the draft doesn't name is
    left empty (the detector waits for a name), except with keep_unnamed (the reference setup's own names)."""
    for d in breach.get("detectors") or []:
        if not d.get("event"):
            continue
        name = (events or {}).get(d["event"]) or ""
        for m in d.get("match") or []:
            if m.get("field") == "event" and m.get("op") == "eq" and (name or not keep_unnamed):
                m["value"] = name
    return breach


def _tables_matching(pattern, discovered):
    rx = re.compile(pattern, re.I)
    return [t["name"] for t in (discovered or {}).get("tables", []) if rx.search(t["name"])]


def _has_col(discovered, table, col):
    return any(t["name"] == table and any(c["name"] == col for c in t["columns"]) for t in (discovered or {}).get("tables", []))


MAX_IN = 200                                              # the longest value an 'in' condition may hold (server.validate_detector)


def template_checks(template: dict, discovered: dict | None) -> list:
    """The template's own breach checks (T1, T2 ...) for this client. A table pattern becomes a 'db_table in'
    condition on the matching tables, as database logs name them (schema.table) and bare; a check whose
    pattern matches no table is left out. Event checks keep an empty event name until the admin gives it."""
    out = []
    schema = (discovered or {}).get("schema_name") or "public"
    for td in template.get("extra_detectors") or []:
        d = {"id": td["id"], "enabled": True, **{k: copy.deepcopy(v) for k, v in td.items() if k not in ("id", "table_pattern")}}
        if td.get("table_pattern"):
            names = []
            for t in _tables_matching(td["table_pattern"], discovered):
                pair = [f"{schema}.{t}", t]
                if len(",".join(names + pair)) > MAX_IN:
                    break
                names += pair
            if not names:
                continue
            d["match"] = [{"field": "db_table", "op": "in", "value": ",".join(names)}] + d["match"]
        out.append(d)
    return out


def build_rule_sets(draft: dict, template: dict, discovered: dict | None, core: dict) -> dict:
    """Version 1 of the policy, retention schedule, breach settings and data map for a new client, from its
    template, the draft and the discovered tables. `core` holds the rule parts every client gets (consent
    rules R1-R8, breach detectors D1-D7, clocks, anomaly), taken from the baseline that ships today."""
    c, view = draft["client"], entity_view(draft)
    p, er = view["principal"], view["erasure"]
    first = view["people"][0]
    who = c["principal_label"]["singular"].lower()
    consent = draft.get("consent") or {}

    # purposes: the draft's edits of the template's (ids made from names when the admin added one)
    purposes = []
    for i, pu in enumerate((draft.get("policy") or {}).get("purposes") or template["purposes"]):
        pid = pu.get("id") or re.sub(r"[^a-z0-9]+", "_", str(pu.get("name") or f"purpose {i + 1}").lower()).strip("_")
        purposes.append({"id": pid, "name": pu.get("name") or pid, "description": pu.get("description") or "",
                         "legal_basis": pu.get("legal_basis") or "consent", "consent_type": pu.get("consent_type") or "notice",
                         "consent_field": "marketing" if pu.get("consent_type") == "opt_in" and er.get("marketing_column") else "",
                         "data_categories": list(pu.get("data_categories") or []),
                         **({"tracking": bool(pu.get("tracking", pu.get("consent_type") == "opt_in"))} if draft.get("children") else {})})
    pids = [x["id"] for x in purposes]

    def purpose_for(table):
        for h in template["table_hints"]:
            if re.search(h["pattern"], table, re.I) and h["purpose"] in pids:
                return h["purpose"]
        return pids[0]

    activities = []
    for ln in view["linked"]:                            # one-hop links of the first person (as in version 1)
        if not discovered or _has_col(discovered, ln["table"], "created_at"):
            activities.append({"id": re.sub(r"[^a-z0-9]+", "_", ln["label"].lower()).strip("_"), "name": ln["label"],
                               "table": ln["table"], "principal_column": ln.get("via") or ln.get("via_auth"),
                               "time_column": "created_at", "type_column": "", "purpose": purpose_for(ln["table"]),
                               "type_map": {}, "principal_via": None})
    field_map = {k: v for k, v in {
        "notice_version": consent.get("notice_version"), "consented_at": consent.get("consented_at"),
        "marketing": er.get("marketing_column"), "deletion_requested_at": er.get("requested_at"),
        "erased_at": er.get("erased_at")}.items() if v}
    notices = [{"id": "privacy_notice", "name": "Privacy notice", "field": "notice_version",
                "current_version": consent.get("current_version") or "v1", "required": True}] if consent.get("notice_version") else []
    rules = []
    for r in core["policy"]["rules"]:                     # R1-R8: the same consent checks for every client
        r = copy.deepcopy(r)
        params = r.setdefault("params", {})
        if "notice" in params:
            if notices:
                params["notice"] = "privacy_notice"
            else:
                params.pop("notice")
        if "tables" in params:
            params["tables"] = [p["table"]]
        rules.append(r)
    children = draft.get("children") or {}
    if children:                                          # R9-R10: only when each person's age is known
        rules += copy.deepcopy(CHILD_RULES)
    inventory = {p["table"]: [col["name"] for t in (discovered or {}).get("tables", []) if t["name"] == p["table"] for col in t["columns"]]}
    policy = {"name": f"{c['name']} consent & purpose policy", "source": f"Setup wizard, {template['name']} template, {now_iso()[:10]}",
              "purposes": purposes, "activities": activities, "principal": {"table": p["table"], "id_column": p["id"]},
              "field_map": field_map, "notices": notices, "inventory": inventory, "rules": rules,
              **({"children": {**copy.deepcopy(children), "adult_age": ADULT_AGE}} if children else {})}

    # retention: the template's rules on the tables they match; legal minimums are locked by the baseline
    ret_rules = []
    for tr in (draft.get("retention") or {}).get("rules") or template["retention"]:
        base = {"id": tr["id"], "type": tr["type"], "enabled": True, "name": tr["name"], "keep": dict(tr["keep"]),
                "basis": tr.get("basis", ""), **({"ref": tr["ref"]} if tr.get("ref") else {})}
        if tr.get("needs_legal_review"):
            base["basis"] = (base["basis"] + " Needs legal review before relying on it.").strip()
        if tr["type"] == "erasure":
            steps = ([("anonymise_profile")] if p.get("name") and er.get("anonymised_name") else []) + \
                    (["replace_email"] if p.get("email") else []) + (["remove_phone"] if p.get("phone") else []) + \
                    (["marketing_off"] if er.get("marketing_column") else []) + \
                    [f"delete_{_key(ln['label'])}" for ln in view["links"] if ln["person"] == first["id"] and ln["on_erasure"] == "delete"] + \
                    (["revoke_sessions"] if any(x["person"] == first["id"] for x in view["session_tables"]) else [])
            ret_rules.append({**base, "steps": steps})
        elif tr["type"] == "inactivity":
            ret_rules.append({**base, "notice_hours": max(48, int(tr.get("notice_hours") or 48))})
        else:
            source = "guardrail" if tr.get("table_pattern", "").startswith("^activity_logs") else "shop"
            tables = ["activity_logs"] if source == "guardrail" else _tables_matching(tr.get("table_pattern") or "^$", discovered)
            for i, table in enumerate(tables):
                clock = "logged_at" if source == "guardrail" else next(
                    (col for col in ("created_at", "paid_at", "slot_at", "updated_at") if _has_col(discovered, table, col)), None)
                if not clock:
                    continue
                rid = tr["id"] if i == 0 else f"{tr['id']}{chr(ord('a') + i)}"
                rule = {**base, "id": rid, "source": source, "table": table, "clock_column": clock,
                        "clock_label": "the record was created" if clock != "logged_at" else "they were logged"}
                if tr["type"] == "age":
                    rule["action"] = tr.get("action") or "review"
                ret_rules.append(rule)
    retention = {"name": f"{c['name']} retention schedule", "source": f"Setup wizard, {template['name']} template, {now_iso()[:10]}",
                 "marketing_column": er.get("marketing_column") or "", "due_soon_days": 30, "rules": ret_rules}

    breach = copy.deepcopy(core["breach"])
    breach.update(name=f"{c['name']} breach response", organisation=c["name"],
                  contact={"name": "", "role": "Data Protection Officer", "email": "", "phone": ""})
    breach["detectors"] += template_checks(template, discovered)
    if template.get("events"):
        breach["events"] = {**(breach.get("events") or {}), **copy.deepcopy(template["events"])}
    name_events(breach, draft.get("events"), keep_unnamed=False)
    datamap = {"_about": core["datamap"].get("_about", ""), "services": {}, "processors": [], "ignore_tables": [],
               "tables": {t: {"purposes": [purpose_for(t)]} for t in [ln["path"][0]["table"] for ln in view["links"]] + [x["table"] for x in view["people"]]}}
    return {"policy": policy, "retention": retention, "breach": breach, "datamap": datamap}


def baseline_problems(rule_sets: dict, floor: dict) -> list[str]:
    """Where the draft's rule sets are weaker than the template's legal floor (dpdp_baseline)."""
    out = []
    for kind in ("policy", "retention", "breach"):
        _, issues = dpdp_baseline.check(kind, rule_sets[kind], floor[kind])
        out += issues
    return out


def write_client(root: Path, draft: dict, rule_sets: dict) -> Path:
    """Write clients/<id>/ (refusing to replace an existing client folder)."""
    cid = draft["client"]["client_id"]
    if not client_config.CLIENT_ID.match(cid or ""):
        raise SetupError("the company name must give a client id of letters and digits")
    target = root / cid
    if target.exists():
        raise SetupError(f"clients/{cid} already exists; remove it first or pick another company name")
    tmp = root / f".{cid}.tmp"
    if tmp.exists():
        for f in tmp.iterdir():
            f.unlink()
    tmp.mkdir(parents=True, exist_ok=True)
    for name, doc in _files(draft).items():
        (tmp / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    for kind, doc in rule_sets.items():
        (tmp / f"default_{kind}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    client_config.load_client(tmp)                       # the folder must load before it becomes real
    tmp.rename(target)
    return target


def env_lines(draft: dict, target: Path, dashboard: Path, supabase_api: bool = False) -> list[str]:
    """The .env lines to add by hand. supabase_api: the Supabase client was tested with an API key, not a login."""
    pre, kind = draft["client"]["database"]["env_prefix"], draft["client"]["database"]["kind"]
    try:
        rel = Path(__import__("os").path.relpath(target, dashboard))
    except ValueError:
        rel = target
    lines = [f"NIGRANI_CLIENT_DIR={rel.as_posix()}", f"{pre}DB_KIND={kind}"]
    lines += [f"{pre}SUPABASE_URL=<the project URL>", f"{pre}SUPABASE_SERVICE_KEY=<the key you tested>"] if kind == "supabase" and supabase_api \
        else [f"{pre}DB_URL=<the read-only connection URL you tested>"]
    return lines


# ---------------------------------------------------------------- Edit setup: versions of the client folder
# After activation the root user changes the setup through Edit setup. Every change is kept as a numbered
# version: a full copy of the client folder's JSON files in <data>/setup/versions/<n>/, with an index saying
# when, by whom and what changed. Rolling back copies an old version back and records it as a new version.
FOLDER_FILES = re.compile(r"^(client|entity-map|log-mapping|default_(policy|retention|breach|datamap))\.json$")


def folder_files(d: Path) -> dict:
    """{file name: parsed JSON} for the client folder's files."""
    return {f.name: json.loads(f.read_text(encoding="utf-8")) for f in sorted(Path(d).iterdir())
            if f.is_file() and FOLDER_FILES.match(f.name)}


def json_changes(a, b, path: str = "", out: list | None = None, limit: int = 40) -> list[str]:
    """What changed from a to b, as readable lines ("entity-map.json people[1]: added")."""
    out = [] if out is None else out
    if len(out) >= limit or a == b:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            p = f"{path}.{k}" if path and not path.endswith(".json") else f"{path} {k}" if path else k
            if k not in b:
                out.append(f"{p}: removed")
            elif k not in a:
                out.append(f"{p}: added")
            else:
                json_changes(a[k], b[k], p, out, limit)
    elif isinstance(a, list) and isinstance(b, list) and (a or b) and _item_key(a, b):
        name_of = _item_key(a, b)
        old, new = {name_of(x): x for x in a}, {name_of(x): x for x in b}
        for name in list(old) + [n for n in new if n not in old]:
            p = f"{path}[{name}]"
            if name not in new:
                out.append(f"{p}: removed")
            elif name not in old:
                out.append(f"{p}: added")
            else:
                json_changes(old[name], new[name], p, out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        for i in range(max(len(a), len(b))):
            p = f"{path}[{i}]"
            if i >= len(b):
                out.append(f"{p}: removed")
            elif i >= len(a):
                out.append(f"{p}: added")
            else:
                json_changes(a[i], b[i], p, out, limit)
    else:
        show = lambda v: json.dumps(v)[:60]
        out.append(f"{path}: {show(a)} -> {show(b)}")
    return out[:limit]


def _item_key(a: list, b: list):
    """What names each item of two versions of a list: its id, label, table, or table.column (personal_data),
    whichever is set and different on every item of each. A function from item to name, or None."""
    namers = [lambda x, k=k: x.get(k) for k in ("id", "label", "table")]
    namers.append(lambda x: f"{x['table']}.{x['column']}" if isinstance(x.get("table"), str) and isinstance(x.get("column"), str) else None)
    for name_of in namers:
        sides = [[name_of(x) if isinstance(x, dict) else None for x in side] for side in (a, b)]
        if all(all(isinstance(v, str) and v for v in vs) and len(set(vs)) == len(vs) for vs in sides):
            return name_of
    return None


def versions_index(root: Path) -> list:
    f = Path(root) / "index.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def _file_changes(prev: dict, files: dict, k: str) -> list:
    """What changed in one file. An entity map saved in the other version's form (ShopSmart's version 1 file
    becomes version 2 on its first edit) is compared in version 2 form, so only real changes are listed."""
    a, b = prev[k], files[k]
    if k == "entity-map.json" and {a.get("config_version"), b.get("config_version")} == {1, 2}:
        to2 = lambda em, folder: em if em.get("config_version") == 2 else client_config.v1_to_v2(
            em, ((folder.get("client.json") or {}).get("principal_label") or {}).get("singular", ""))
        try:
            a2, b2 = to2(a, prev), to2(b, files)
        except (KeyError, TypeError, AttributeError):
            return json_changes(a, b, k)
        strip = lambda em: {x: y for x, y in em.items() if x != "config_version"}
        return [f"{k}: saved as version {b.get('config_version')}"] + json_changes(strip(a2), strip(b2), k)
    return json_changes(a, b, k)


def save_version(root: Path, files: dict, meta: dict) -> dict:
    """Keep `files` as the next version under root; returns its index entry."""
    root = Path(root)
    index = versions_index(root)
    n = (index[-1]["version"] + 1) if index else 1
    d = root / str(n)
    d.mkdir(parents=True, exist_ok=False)
    for name, doc in files.items():
        (d / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    prev = folder_files(root / str(index[-1]["version"])) if index else None
    entry = {"version": n, "at": now_iso(), **meta,
             "changes": [] if prev is None else
             [f"{k}: removed" for k in prev if k not in files] + [f"{k}: added" for k in files if k not in prev]
             + [line for k in files if k in prev for line in _file_changes(prev, files, k)]}
    tmp = root / "index.json.tmp"
    tmp.write_text(json.dumps(index + [entry], indent=1), encoding="utf-8")
    tmp.replace(root / "index.json")
    return entry


def write_folder(d: Path, files: dict, templates_root: Path) -> None:
    """Make the client folder hold exactly `files` (its other files are left alone). The new set must load as a
    client, with starting rules (its own or its template's), first; each file is replaced in one step."""
    import tempfile
    d = Path(d)
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp) / d.name
        t.mkdir()
        for name, doc in files.items():
            (t / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        cfg = client_config.load_client(t)                # refuses a folder the service couldn't start with
        tdir = Path(templates_root) / cfg["client"]["template"]
        lacking = [k for k in ("policy", "retention", "breach", "datamap")
                   if not (t / f"default_{k}.json").is_file() and not (tdir / f"default_{k}.json").is_file()]
        if lacking:
            raise SetupError(f"the client would have no starting {', '.join(lacking)} rules")
    for name, doc in files.items():
        tmp = d / f".{name}.tmp"
        tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        tmp.replace(d / name)
    for f in d.iterdir():
        if f.is_file() and FOLDER_FILES.match(f.name) and f.name not in files:
            f.unlink()


def edited_files(current: dict, draft: dict, floor_breach: dict, floor_policy: dict | None = None) -> dict:
    """The client folder after an edit: client.json, entity-map.json and log-mapping.json from the draft (the
    client id, template and database settings can't change), and the client's own locked breach floor with the
    event names the draft gives (the start-up baseline check then puts them into the live breach rules)."""
    cur = current["client.json"]
    client = {**{k: v for k, v in draft["client"].items() if k not in ("client_id", "template", "database")},
              "client_id": cur["client_id"], "template": cur["template"], "database": cur["database"]}
    out = dict(current)
    out["client.json"] = {"config_version": cur.get("config_version", 1), **client}
    out["client.json"]["industry"] = out["client.json"].get("industry") or cur.get("industry", "")
    em = draft["entity_map"]
    out["entity-map.json"] = {**em, "config_version": 2 if is_v2(em) else 1}
    out["log-mapping.json"] = {"config_version": 1, **{k: v for k, v in draft["log_mapping"].items() if k != "config_version"}}
    pol = current.get("default_policy.json") or floor_policy
    if pol:                                                # the children's check (s.9): its columns, and R9-R10 once set up
        ch, new_pol = draft.get("children") or {}, copy.deepcopy(pol)
        if ch:
            new_pol["children"] = {**copy.deepcopy(ch), "adult_age": ADULT_AGE}
            have = {r.get("id") for r in new_pol.get("rules") or []}
            new_pol["rules"] = (new_pol.get("rules") or []) + [copy.deepcopy(r) for r in CHILD_RULES if r["id"] not in have]
        else:
            new_pol.pop("children", None)
        if new_pol != pol:
            out["default_policy.json"] = new_pol
    names = {k: v for k, v in (draft.get("events") or {}).items() if v}
    if names:
        breach = name_events(copy.deepcopy(current.get("default_breach.json") or floor_breach), names, keep_unnamed=True)
        if breach != (current.get("default_breach.json") or floor_breach):
            out["default_breach.json"] = breach
    return out


def current_events(breach: dict) -> dict:
    """{event id: the name its detector matches now} from breach rules."""
    out = {}
    for d in breach.get("detectors") or []:
        if d.get("event"):
            out[d["event"]] = next((m.get("value") or "" for m in d.get("match") or []
                                    if m.get("field") == "event" and m.get("op") == "eq"), "")
    return out


def rules_to_review(view: dict, policy: dict, datamap: dict) -> list[str]:
    """Where the live rule sets still describe the setup before the edit. They are never rewritten by Edit
    setup (admins may have changed them); the root user reviews them on their pages."""
    out = []
    p = view["people"][0]
    pp = policy.get("principal") or {}
    if (pp.get("table"), pp.get("id_column")) != (p["table"], p["key"]):
        out.append(f"Consent & Purpose: the policy still reads {pp.get('table')}.{pp.get('id_column')}; "
                   f"the main kind of person is now {p['table']}.{p['key']}")
    tables = {x["table"] for x in view["people"]} | {ln["path"][0]["table"] for ln in view["links"]}
    for a in policy.get("activities") or []:
        if a.get("table") not in tables:
            out.append(f"Consent & Purpose: activity {a.get('name') or a.get('id')!r} reads {a.get('table')}, "
                       "which the setup no longer links to anyone")
    out += [f"Data map: no purpose recorded yet for {t}" for t in sorted(tables - set(datamap.get("tables") or {}))]
    return out


# ---------------------------------------------------------------- demo copies: activation writes the .env
def env_updates(draft: dict, target: Path, dashboard: Path, settings: dict) -> dict:
    """The .env settings for the activated client, from connector settings (connector_settings())."""
    import os
    pre = draft["client"]["database"]["env_prefix"]
    out = {"NIGRANI_CLIENT_DIR": Path(os.path.relpath(target, dashboard)).as_posix(), f"{pre}DB_KIND": settings["DB_KIND"]}
    if settings.get("SUPABASE_URL"):
        out.update({f"{pre}SUPABASE_URL": settings["SUPABASE_URL"], f"{pre}SUPABASE_SERVICE_KEY": settings["SUPABASE_SERVICE_KEY"]})
    else:
        out[f"{pre}DB_URL"] = settings["DB_URL"]
    return out


def write_env(env_file: Path, updates: dict) -> None:
    """Set keys in a .env file: existing keys are replaced in place, new ones appended; other lines kept.
    Only for demo copies (NIGRANI_SETUP_WRITES_ENV=1): real installs never store secrets this way."""
    lines = env_file.read_text(encoding="utf-8-sig").splitlines() if env_file.exists() else []
    todo = dict(updates)
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in todo:
            out.append(f"{key}={todo.pop(key)}")
        else:
            out.append(line)
    if todo:
        out += ["", f"# ---- Written by the Setup wizard on {now_iso()[:10]}"] + [f"{k}={v}" for k, v in todo.items()]
    tmp = env_file.with_name(env_file.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(env_file)
