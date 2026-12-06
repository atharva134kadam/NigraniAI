"""The page plan (contract C7, docs/contracts/C7-page-plan.md): what each dashboard page and detector can show
for this client, and why not when it can't. Served at GET /api/capabilities.

This module holds the fixed vocabulary of the contract and check_page_plan(), which every page plan the server
builds is checked with (and the examples in docs/contracts/examples/). Building the plan from the client's setup
comes in a later step. Standard library only.
"""

from __future__ import annotations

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
TRIGGERS = ("start", "activate", "edit", "nightly")
DETECTORS = ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "ML")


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
    if sorted(d.get("id") for d in dets if isinstance(d, dict)) != sorted(DETECTORS):
        out.append(f"$.detectors: must list each detector once: {', '.join(DETECTORS)}")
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
