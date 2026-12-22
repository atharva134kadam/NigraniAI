"""The nightly re-scan and its change report (plan item M2-4).

Every night the scan (db_scan.py) runs again and is compared with two things:

  the entity map     every table and column the client's setup reads (people, consent, erasure, link paths,
                     sessions, activity, personal data). One that is gone breaks a page: a dropped table, or
                     a renamed column (the report guesses the new name when it can).
  the last baseline  the scan the root user last confirmed. A new personal column or a dropped table that
                     held personal data is news even when the setup doesn't read it.

Each change names the pages it affects. Until it is dealt with, those pages are Limited (contract C7,
part "schema_change"). A change to something the setup reads is dealt with in Edit setup (the setup stops
reading the old name); the other changes are confirmed by the root user, which makes the current scan the
new baseline. Only names are stored: tables, columns and categories, never a value.
"""
from __future__ import annotations

import difflib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = 1
PAGES_OF = {"person": ["consent", "retention"], "erasure": ["retention"], "consent": ["consent"],
            "links": ["retention"], "session_tables": ["retention"], "activity": ["retention"], "personal_data": ["datamap"]}
WHAT = {"person": "the people table", "erasure": "erasure tracking", "consent": "consent records", "links": "a link path",
        "session_tables": "sign-in sessions", "activity": "activity times", "personal_data": "the personal data list"}
HISTORY = 60                                    # reports kept in history.jsonl


# ---------------------------------------------------------------- what the setup reads
def setup_refs(view: dict, consent: dict) -> list[dict]:
    """Every (table, column) a checked entity map (setup_api.entity_view) reads, with what it is for and the pages
    that need it: [{"table", "column", "use", "pages"}]. column None means only the table is needed."""
    out = []

    def add(t, c, use):
        if t:
            out.append({"table": t, "column": c or None, "use": use})
    for p in view.get("people") or []:
        add(p["table"], p.get("key"), "person")
        for c in (p.get("columns") or {}).values():
            add(p["table"], c, "person")
        al = p.get("auth_link")
        if al:
            add(p["table"], al.get("column"), "person")
            add(al["table"], al.get("id"), "person")
            add(al["table"], al.get("created_at"), "person")
        for k in ("requested_at", "erased_at", "marketing_column"):
            add(p["table"], (p.get("erasure") or {}).get(k), "erasure")
    if view.get("people"):
        first = view["people"][0]["table"]
        for k in ("notice_version", "consented_at"):
            add(first, (consent or {}).get(k), "consent")
    for key, extra in (("links", ()), ("session_tables", ("revoked", "expires_at", "created_at")), ("activity", ("time",))):
        for x in view.get(key) or []:
            for h in x.get("path") or []:
                add(h["table"], h["column"], key)
                add(h["to_table"], h["to_column"], key)
            for k in extra:
                if x.get(k) and x.get("path"):
                    add(x["path"][0]["table"], x[k], key)
    for c in view.get("personal_data") or []:
        add(c["table"], c["column"], "personal_data")
    seen, refs = {}, []
    for r in out:                                       # one entry per (table, column), with every use
        k = (r["table"], r["column"])
        if k in seen:
            if r["use"] not in seen[k]["uses"]:
                seen[k]["uses"].append(r["use"])
            continue
        seen[k] = {"table": r["table"], "column": r["column"], "uses": [r["use"]]}
        refs.append(seen[k])
    for r in refs:
        r["pages"] = sorted({pg for u in r["uses"] for pg in PAGES_OF[u]})
    return refs


# ---------------------------------------------------------------- what is kept of a scan
def snapshot(scan: dict, at: str) -> dict:
    """Names only: {"at", "tables": {table: [columns]}, "personal": {"table.column": category}}."""
    return {"at": at,
            "tables": {t["name"]: [c["name"] for c in t.get("columns") or []] for t in scan.get("tables") or []},
            "personal": {f"{p['table']}.{p['column']}": p.get("category") or p.get("kind")
                         for p in scan.get("personal_columns") or [] if p.get("kind") not in ("consent", "erasure")}}


# ---------------------------------------------------------------- the comparison
def _words(items) -> str:
    w = list(dict.fromkeys(items))
    return w[0] if len(w) == 1 else ", ".join(w[:-1]) + " and " + w[-1]


def _rename(old: str, candidates: list[str], cutoff: float = 0.6) -> str | None:
    m = difflib.get_close_matches(old.lower(), [c.lower() for c in candidates], n=1, cutoff=cutoff)
    return next((c for c in candidates if c.lower() == m[0]), None) if m else None


def _table_rename(old_cols: list[str], new_tables: dict) -> str | None:
    """A new table with mostly the same columns as the one that went away."""
    best, score = None, 0.0
    for t, cols in new_tables.items():
        a, b = set(old_cols), set(cols)
        j = len(a & b) / len(a | b) if a | b else 0
        if j > score:
            best, score = t, j
    return best if score >= 0.6 else None


def compare(current: dict, baseline: dict | None, refs: list[dict]) -> list[dict]:
    """The changes between the current snapshot, the confirmed baseline and what the setup reads."""
    now_t, base_t = current["tables"], (baseline or {}).get("tables") or current["tables"]
    base_p = (baseline or {}).get("personal") or current["personal"]
    new_tables = {t: c for t, c in now_t.items() if t not in base_t}
    changes = []

    def add(kind, severity, pages, text, **kw):
        cid = ":".join([kind] + [str(kw.get(k) or "") for k in ("table", "column", "to")])
        changes.append({"id": cid, "type": kind, "severity": severity, "pages": sorted(set(pages)), "text": text[:200], **kw})

    gone_tables, renamed_to = {}, set()
    for r in refs:
        t, c = r["table"], r["column"]
        what = _words(WHAT[u] for u in r["uses"])
        if t not in now_t:
            gone_tables.setdefault(t, []).append(r)
        elif c and c not in now_t[t]:
            added = [x for x in now_t[t] if x not in (base_t.get(t) or [])] if baseline else list(now_t[t])
            to = _rename(c, added) or (added[0] if baseline and len(added) == 1 else None)
            if to:
                add("renamed_column", "high", r["pages"], f"{t}.{c} isn't in the database, maybe renamed to {to}: used for {what}",
                    table=t, column=c, to=to)
            else:
                add("missing_column", "high", r["pages"], f"{t}.{c} isn't in the database: used for {what}", table=t, column=c)
    for t, rs in gone_tables.items():
        to = _table_rename(base_t.get(t) or [x["column"] for x in rs if x["column"]], new_tables)
        what = _words(WHAT[u] for r in rs for u in r["uses"])
        pages = [pg for r in rs for pg in r["pages"]]
        if to:
            renamed_to.add(to)
            add("renamed_table", "high", pages, f"Table {t} isn't in the database, maybe renamed to {to}: used for {what}", table=t, to=to)
        else:
            add("missing_table", "high", pages, f"Table {t} isn't in the database: used for {what}", table=t)
    used = {(r["table"], r["column"]) for r in refs} | {(r["table"], None) for r in refs}
    for t in sorted(base_t):
        if t not in now_t and t not in gone_tables:
            held = [k for k in base_p if k.split(".", 1)[0] == t]
            add("dropped_table", "medium" if held else "low", ["datamap"] if held else [],
                f"Table {t} is gone" + (f"; it held {len(held)} personal column{'s' if len(held) != 1 else ''}" if held else ""), table=t)
    for t in sorted(set(new_tables) - renamed_to):
        n = sum(1 for k in current["personal"] if k.split(".", 1)[0] == t)
        add("new_table", "medium" if n else "low", ["datamap"] if n else [],
            f"New table {t}" + (f" with {n} personal column{'s' if n != 1 else ''}" if n else ""), table=t)
    for k, cat in sorted(current["personal"].items()):
        t, c = k.split(".", 1)
        if k not in base_p and (t, c) not in used and t not in new_tables:
            add("new_personal", "medium", ["datamap"], f"New personal data: {k} ({str(cat).replace('_', ' ')})", table=t, column=c)
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(changes, key=lambda x: (order[x["severity"]], x["id"]))


def report(current: dict | None, baseline: dict | None, refs: list[dict], confirmed: list[str], trigger: str = "nightly") -> dict:
    """The change report: every change, and the open ones (not confirmed, or about something the setup reads)."""
    if not current:
        return {"version": VERSION, "scanned_at": None, "changes": [], "open": 0, "limited_pages": {}}
    changes = compare(current, baseline, refs)
    ok = set(confirmed or [])
    for ch in changes:
        reads = ch["type"] in ("missing_column", "renamed_column", "missing_table", "renamed_table")
        ch["fix"] = "edit" if reads else "confirm"           # the setup has to stop reading the old name
        ch["open"] = reads or ch["id"] not in ok
    limited = {}
    for ch in changes:
        if ch["open"]:
            for pg in ch["pages"]:
                limited.setdefault(pg, []).append(ch["text"])
    return {"version": VERSION, "scanned_at": current["at"], "trigger": trigger, "changes": changes,
            "open": sum(1 for ch in changes if ch["open"]), "limited_pages": limited}


def plan_facts(rep: dict) -> list[dict]:
    """For page_plan.build_plan: [{"pages": [...], "text": "..."}], one per page that the open changes limit."""
    out = []
    for pg, texts in sorted((rep or {}).get("limited_pages", {}).items()):
        more = f" (+{len(texts) - 1} more)" if len(texts) > 1 else ""
        out.append({"pages": [pg], "text": f"The database changed: {texts[0]}"[:180 - len(more)] + more})
    return out


# ---------------------------------------------------------------- storage (data/setup/rescan/)
class Store:
    """latest.json (the last scan, names only), baseline.json (the confirmed one), confirmed.json (change ids the
    root user confirmed), history.jsonl (a line per run)."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)

    def _read(self, name, default=None):
        try:
            return json.loads((self.dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _write(self, name, value):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
        tmp.replace(self.dir / name)

    latest = property(lambda self: self._read("latest.json"))
    baseline = property(lambda self: self._read("baseline.json"))
    confirmed = property(lambda self: self._read("confirmed.json", {"ids": []}).get("ids") or [])

    def save_scan(self, snap: dict, rep_of) -> dict:
        """Keep a new scan; the first one becomes the baseline. rep_of(latest, baseline, confirmed) -> report."""
        self._write("latest.json", snap)
        if not self.baseline:
            self._write("baseline.json", snap)
        rep = rep_of(snap, self.baseline, self.confirmed)
        self.dir.mkdir(parents=True, exist_ok=True)
        lines = (self.dir / "history.jsonl").read_text(encoding="utf-8").splitlines() if (self.dir / "history.jsonl").is_file() else []
        lines.append(json.dumps({"at": snap["at"], "tables": len(snap["tables"]), "personal": len(snap["personal"]),
                                 "changes": len(rep["changes"]), "open": rep["open"]}))
        (self.dir / "history.jsonl").write_text("\n".join(lines[-HISTORY:]) + "\n", encoding="utf-8")
        return rep

    def confirm(self, ids: list[str], rep: dict) -> list[str]:
        """Confirm changes the root user has looked at. When nothing that can be confirmed is left open, the latest
        scan becomes the baseline (and the confirmed ids are no longer needed)."""
        can = {ch["id"] for ch in rep["changes"] if ch["fix"] == "confirm"}
        ids = [i for i in ids if i in can]
        left = can - set(self.confirmed) - set(ids)
        if not left and self.latest:
            self._write("baseline.json", self.latest)
            self._write("confirmed.json", {"ids": []})
        else:
            self._write("confirmed.json", {"ids": sorted(set(self.confirmed) | set(ids))})
        return ids

    def history(self) -> list[dict]:
        p = self.dir / "history.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.is_file() else []


# ---------------------------------------------------------------- when to run
IST = timezone(timedelta(hours=5, minutes=30))


def due(last_at: str | None, now: datetime, hour: int = 2) -> bool:
    """Once a day, after `hour` o'clock India time. A server that was off at that hour runs when it starts."""
    local = now.astimezone(IST)
    if local.hour < hour:
        local -= timedelta(days=1)                    # before the hour, today's run is yesterday's
    if not last_at:
        return True
    try:
        last = datetime.fromisoformat(last_at).astimezone(IST)
    except ValueError:
        return True
    start = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    return last < start
