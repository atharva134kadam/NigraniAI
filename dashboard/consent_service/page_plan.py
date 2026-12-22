"""The page plan (contract C7, docs/contracts/C7-page-plan.md): what each dashboard page and detector can show
for this client, and why not when it can't. Served at GET /api/capabilities.

This module holds the fixed vocabulary of the contract, check_page_plan() (every plan the server builds is checked
with it, and so are the examples in docs/contracts/examples/), and build_plan(), which turns facts about the client
(server.py: capability_facts) into the plan. build_plan() reads nothing itself, so it is tested without a database.
Standard library only.
"""

from __future__ import annotations

import re

VERSION = 1
PAGES = ("dashboard", "telemetry", "consent", "datamap", "retention", "breach", "anomaly", "ai", "iam", "usage",
         "readiness", "evidence", "account")
ALWAYS_FULL = ("iam", "usage", "account")            # they read NigraniAI's own data, never the client's
STATES = ("full", "limited", "unavailable")
SOURCES = ("database", "app_logs", "db_logs", "db_activity")
SOURCE_STATES = ("connected", "waiting", "off", "error")
NEEDS = ("database", "people", "consent_mapping", "erasure_columns", "retention_rules", "app_logs", "db_logs",
         "db_activity", "history", "event_mapping")
FIX_STEPS = ("company", "connect", "scan", "people", "links", "consent", "retention", "logs", "pages")
TRIGGERS = ("start", "activate", "edit", "nightly", "refresh")
DETECTORS = ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "ML")
TEMPLATE_CHECK = re.compile(r"^T[0-9]{1,2}$")     # an industry template's own breach checks


def _text(v, where, out, max_len=200):
    if not isinstance(v, str) or not v.strip():
        out.append(f"{where}: must be non-empty text")
    elif len(v) > max_len:
        out.append(f"{where}: is longer than {max_len} characters")


def _reasons(items, where, out, key):
    """missing[] (key 'need') or off[] (key 'part'): each says what, in plain words, and which setup step fixes it."""
    if not isinstance(items, list):
        out.append(f"{where}: must be a list")
        return []
    for i, m in enumerate(items):
        w = f"{where}[{i}]"
        if not isinstance(m, dict):
            out.append(f"{w}: must be an object")
            continue
        if key == "need" and m.get("need") not in NEEDS:
            out.append(f"{w}.need: must be one of {', '.join(NEEDS)} (found {m.get('need')!r})")
        if key == "part":
            _text(m.get("part"), f"{w}.part", out, 40)
        _text(m.get("text"), f"{w}.text", out)
        if m.get("fix_step") not in FIX_STEPS:
            out.append(f"{w}.fix_step: must be one of {', '.join(FIX_STEPS)} (found {m.get('fix_step')!r})")
        extra = set(m) - {key, "text", "fix_step"}
        if extra:
            out.append(f"{w}: unknown key(s) {', '.join(sorted(extra))}")
    return items


def check_page_plan(doc) -> list[str]:
    """Problems with a page plan; empty means it follows contract C7."""
    out = []
    if not isinstance(doc, dict):
        return ["$: must be an object"]
    if doc.get("version") != VERSION:
        out.append(f"$.version: must be {VERSION}")
    _text(doc.get("computed_at"), "$.computed_at", out, 40)
    if doc.get("trigger") not in TRIGGERS:
        out.append(f"$.trigger: must be one of {', '.join(TRIGGERS)}")
    extra = set(doc) - {"version", "computed_at", "trigger", "sources", "pages", "detectors"}
    if extra:
        out.append(f"$: unknown key(s) {', '.join(sorted(extra))}")

    seen = set()
    for i, s in enumerate(doc.get("sources") if isinstance(doc.get("sources"), list) else []):
        w = f"$.sources[{i}]"
        if not isinstance(s, dict) or s.get("id") not in SOURCES:
            out.append(f"{w}.id: must be one of {', '.join(SOURCES)}")
            continue
        if s.get("state") not in SOURCE_STATES:
            out.append(f"{w}.state: must be one of {', '.join(SOURCE_STATES)}")
        _text(s.get("text"), f"{w}.text", out)
        seen.add(s["id"])
    if seen != set(SOURCES):
        out.append(f"$.sources: must list each of {', '.join(SOURCES)} once")

    pages = doc.get("pages") if isinstance(doc.get("pages"), list) else []
    ids = [p.get("id") for p in pages if isinstance(p, dict)]
    if sorted(ids) != sorted(PAGES):
        out.append(f"$.pages: must list each page once: {', '.join(PAGES)}")
    for i, p in enumerate(pages):
        w = f"$.pages[{i}]"
        if not isinstance(p, dict):
            out.append(f"{w}: must be an object")
            continue
        st = p.get("state")
        if st not in STATES:
            out.append(f"{w}.state: must be one of {', '.join(STATES)}")
        missing = _reasons(p.get("missing"), f"{w}.missing", out, "need")
        off = _reasons(p.get("off"), f"{w}.off", out, "part")
        if st == "full" and (missing or off):
            out.append(f"{w}: a full page has nothing missing and nothing off")
        if st == "limited" and (missing or not off):
            out.append(f"{w}: a limited page lists what is off (off[]) and nothing missing")
        if st == "unavailable" and not missing:
            out.append(f"{w}: an unavailable page says what is missing (missing[])")
        if p.get("id") in ALWAYS_FULL and st != "full":
            out.append(f"{w}: {p.get('id')} is always full")

    dets = doc.get("detectors") if isinstance(doc.get("detectors"), list) else []
    ids = [d.get("id") for d in dets if isinstance(d, dict)]
    if sorted(i for i in ids if i in DETECTORS) != sorted(DETECTORS) or len(ids) != len(set(ids)) \
            or not all(TEMPLATE_CHECK.match(str(i)) for i in ids if i not in DETECTORS):
        out.append(f"$.detectors: must list each detector once: {', '.join(DETECTORS)}, then any template checks (T1, T2 ...)")
    for i, d in enumerate(dets):
        w = f"$.detectors[{i}]"
        if not isinstance(d, dict):
            continue
        if not isinstance(d.get("on"), bool):
            out.append(f"{w}.on: must be true or false")
        missing = _reasons(d.get("missing"), f"{w}.missing", out, "need")
        if d.get("on") is True and missing:
            out.append(f"{w}: a detector that is on has nothing missing")
        if d.get("on") is False and not missing:
            out.append(f"{w}: a detector that is off says what is missing")
    return out


# ---------------------------------------------------------------- building the plan
def _reason(need, text, step):
    return {"need": need, "text": text, "fix_step": step}


def _off(part, text, step):
    return {"part": part, "text": text, "fix_step": step}


def _page(pid, missing=(), off=()):
    missing, off = list(missing), list(off)
    state = "unavailable" if missing else "limited" if off else "full"
    return {"id": pid, "state": state, "missing": missing if missing else [], "off": [] if missing else off}


def ago(seconds) -> str:
    """'just now', '5 minutes ago', '3 hours ago', '2 days ago'."""
    s = max(0, int(seconds))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = s // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def build_plan(f: dict, computed_at: str, trigger: str) -> dict:
    """The page plan (C7) from facts about this client:

        database      {"state": "connected"|"error", "tables": int, "kind": "PostgreSQL"}
        app_logs      {"state": "connected"|"waiting"|"off"|"error", "last_ago": "5 minutes ago" | None}
        db_logs       {"state": ...}                     the database's own logs (Supabase log reader: not built yet)
        db_activity   {"state": ..., "last_ago": ...}    who read or changed which table
        people        the plural word for the main kind of person, or None when no people table is set up
        consent_mapping, erasure_columns, activity_signals, retention_rules     true / false
        detectors     [{"id": "D1", "source": "activity_logs" | "database_logs"}], plus "event": what happened, for a
                      detector whose event the client hasn't named yet (e.g. "A staff member opened the full list")
        children        {"found": the last scan marked children's data, "checked": the policy knows each person's age}
        schema_changes  open changes from the nightly re-scan (schema_watch.plan_facts): [{"pages": [...], "text"}].
                      Each makes those pages Limited (part "schema_change") until the root user deals with it
    """
    who = f.get("people") or "people"
    src_text = {
        "database": {"connected": f"Reading {f['database'].get('tables') or 0} tables, read-only ({f['database'].get('kind', 'database')})",
                     "error": "The database can't be read right now"},
        "app_logs": {"connected": f"App logs, last line {f['app_logs'].get('last_ago') or 'unknown'}",
                     "waiting": "Set up, no app log lines yet", "off": "No app logs connected yet",
                     "error": "The app logs can't be read right now"},
        "db_logs": {"connected": f"The database's own logs, last line {f['db_logs'].get('last_ago') or 'unknown'}",
                    "waiting": "Set up, no lines yet", "off": "The database's own logs are not connected yet",
                    "error": "The database's own logs can't be read right now"},
        "db_activity": {"connected": f"Database activity, last line {f['db_activity'].get('last_ago') or 'unknown'}",
                        "waiting": "Set up, no database activity lines yet", "off": "Database activity logs are not switched on",
                        "error": "Database activity logs can't be read right now"},
    }
    sources = [{"id": k, "state": f[k]["state"], "text": src_text[k][f[k]["state"]]} for k in SOURCES]
    up = {k: f[k]["state"] == "connected" for k in SOURCES}
    db_ok = up["database"]
    any_logs = up["app_logs"] or up["db_logs"] or up["db_activity"]

    no_db = _reason("database", "The database can't be read; check its connection", "connect")
    no_people = _reason("people", f"No table of {who} is set up", "people")
    no_app = _reason("app_logs", "Needs app logs", "logs")
    no_act = _reason("db_activity", "Needs database activity logs", "logs")

    detectors = []
    for d in f.get("detectors") or []:
        need = no_act if d.get("source") == "database_logs" else no_app
        on = up["db_activity"] if d.get("source") == "database_logs" else up["app_logs"]
        missing = [] if on else [need]
        if d.get("event"):
            missing.append(_reason("event_mapping", f"Needs the name your logs use for: {d['event']}", "pages"))
        detectors.append({"id": d["id"], "on": not missing, "missing": missing})
    detectors.append({"id": "ML", "on": up["app_logs"], "missing": [] if up["app_logs"] else [no_app]})
    off_count = sum(1 for d in detectors if not d["on"])

    pages = [_page("dashboard")]
    pages.append(_page("telemetry", [] if up["app_logs"] else [_reason("app_logs", "No app log lines to show yet", "logs")]))
    if not db_ok:
        consent = _page("consent", [no_db])
    elif not f.get("people"):
        consent = _page("consent", [no_people])
    elif not f.get("consent_mapping"):
        consent = _page("consent", [_reason("consent_mapping", f"The database has no column recording when {who.lower()} agreed to the privacy notice", "consent")])
    else:
        kids = f.get("children") or {}
        consent = _page("consent", [], [_off("children", "The scan found children's data, but no age column is set, so the parent's consent check (DPDP s.9) is off", "consent")]
                        if kids.get("found") and not kids.get("checked") else [])
    pages.append(consent)
    pages.append(_page("datamap", [no_db] if not db_ok else [],
                       [] if up["db_activity"] else [_off("who_reads", "Who reads each table needs database activity logs", "logs")]))
    if not db_ok:
        retention = _page("retention", [no_db])
    elif not f.get("people"):
        retention = _page("retention", [no_people])
    elif not f.get("retention_rules"):
        retention = _page("retention", [_reason("retention_rules", "No retention rules are set", "retention")])
    else:
        off = []
        if not f.get("erasure_columns"):
            off.append(_off("erasure_tracking", "Erasure requests aren't recorded in the database", "consent"))
        if not f.get("activity_signals"):
            off.append(_off("inactivity", f"No sign-in or activity times are linked to {who.lower()}", "links"))
        retention = _page("retention", [], off)
    pages.append(retention)
    pages.append(_page("breach", [] if any_logs else [_reason("app_logs", "Needs at least one log source", "logs")],
                       [_off("detectors", f"{off_count} of {len(detectors)} checks are off: see the list",
                              "logs" if any(m["need"] != "event_mapping" for d in detectors for m in d["missing"]) else "pages")]
                       if off_count else []))
    pages.append(_page("anomaly", [] if up["app_logs"] else [no_app]))
    pages += [_page(pid) for pid in ("ai", "iam", "usage", "readiness", "evidence", "account")]
    for ch in f.get("schema_changes") or []:             # the database changed under the setup: Limited until confirmed
        for pg in pages:
            if pg["id"] in ch["pages"] and pg["id"] not in ALWAYS_FULL and pg["state"] != "unavailable":
                pg["off"].append(_off("schema_change", ch["text"], "scan"))
                pg["state"] = "limited"
    return {"version": VERSION, "computed_at": computed_at, "trigger": trigger, "sources": sources, "pages": pages,
            "detectors": detectors}
