"""The client's own database, read-only, through the connectors (Supabase, PostgreSQL or MySQL).

Everything the dashboard reads from the client's database goes through ShopDB: the table list, row counts,
foreign keys, rows and counts with filters. The retention checks (erasure_status, inactivity_status) and the
people lookup follow the entity map (contract C6), so no table or column name of any client is written here.

    db = ShopDB("SHOP_")              settings: <prefix>DB_KIND and its connection settings (connectors/__init__.py)
    db.schema()                       {table: [{name, type}]}, refreshed every 30 s
    db.select / db.count / db.all_rows
    rows_by_person(db, person, path, person_rows, columns)    follows a C6 path from any table to its people

Standard library only; the drivers load inside connectors/.
"""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.parse
from datetime import date as _date, datetime, timedelta, timezone

import connectors
from connectors.base import ConnectorError
from connectors.compat import _legacy_filters_to_c4, page_all

SCHEMA_TTL = 30          # seconds; a renamed or new table shows up within this
IN_CHUNK = 500           # values per IN (...) list
PLAIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TRANSIENT = re.compile(r"request failed|HTTP 5\d\d|timed? ?out|connection was lost|temporarily|reset by peer", re.I)


class ShopDB:
    """One read-only connector for the whole service, made on first use. Calls are retried twice on network
    failures and server errors (as the old Supabase-only code did); a real answer such as a missing table is not."""

    def __init__(self, prefix: str = "SHOP_", conn=None, kind: str | None = None):
        """conn/kind: an already open connector and its kind (the setup wizard's dry run), instead of the .env."""
        self.prefix = prefix
        self._conn, self._kind = conn, kind
        self._lock = threading.Lock()
        self._schema, self._schema_at = None, 0.0

    # ---- settings
    def setting(self, name: str) -> str:
        return (os.getenv(f"{self.prefix}{name}") or "").strip()

    @property
    def kind(self) -> str:
        return (self._kind or self.setting("DB_KIND") or "supabase").lower()

    @property
    def rest(self) -> bool:
        """Supabase through its API (URL + key). Supabase with a database login (DB_URL) works like PostgreSQL."""
        if self.kind != "supabase":
            return False
        if self._conn is not None:                      # an open connector (the wizard's dry run): a login has a db_url
            return not getattr(self._conn, "db_url", None)
        return not self.setting("DB_URL")

    def required_settings(self) -> dict:
        """{env name: value} that must be set for this kind of database."""
        if self.rest:
            names = ("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
        else:
            names = ("DB_URL",)
        return {f"{self.prefix}{n}": self.setting(n) for n in names}

    def configured(self) -> bool:
        return all(self.required_settings().values())

    def host(self) -> str | None:
        """Where the database is hosted (host name only: never a user name or password)."""
        raw = self.setting("SUPABASE_URL") if self.rest else self.setting("DB_URL")
        try:
            return urllib.parse.urlparse(raw).hostname if raw else None
        except ValueError:
            return None

    def public_url(self) -> str | None:
        """For the system page: the Supabase project URL (it is not a secret); for other databases only the host."""
        return self.setting("SUPABASE_URL").rstrip("/") if self.rest else self.host()

    # ---- the connector
    @property
    def conn(self):
        with self._lock:
            if self._conn is None:
                self._conn = connectors.from_env(prefix=self.prefix)
            return self._conn

    def _call(self, fn, *a, **kw):
        for attempt in range(3):
            try:
                return fn(*a, **kw)
            except ConnectorError as e:
                if attempt == 2 or not TRANSIENT.search(str(e)):
                    raise
            time.sleep(0.4 * (attempt + 1))

    # ---- reading
    def schema(self) -> dict:
        """{table: [{name, type}]}, read again after SCHEMA_TTL seconds."""
        with self._lock:
            fresh = self._schema is not None and time.time() - self._schema_at <= SCHEMA_TTL
            if fresh:
                return self._schema
        c = self.conn
        if self.rest:                                    # its connector keeps the schema until told to forget it
            c._schema_cache = c._openapi_cache = None
        raw = self._call(c.schema)
        value = {t: [{"name": col["name"], "type": col.get("type") or ""} for col in cols] for t, cols in raw.items()}
        with self._lock:
            self._schema, self._schema_at = value, time.time()
        return value

    def cached_table_count(self) -> int | None:
        return len(self._schema) if self._schema else None

    def columns(self, table: str) -> list[str]:
        return [c["name"] for c in self.schema().get(table, [])]

    def foreign_keys(self) -> list[dict]:
        return self._call(self.conn.foreign_keys)

    def count(self, table: str, where=None) -> int:
        return self._call(self.conn.count, table, where)

    def _ask(self, columns):
        """(what to ask the database for, the columns to keep afterwards or None). Supabase can't parse column
        names such as "consent_notice_version(2)" or "2.Terms_updated_at(2)" in a select list, so for those it
        asks for every column and keeps the wanted ones here, as the old Supabase-only code did."""
        if columns == "*" or columns is None:
            return "*", None
        cols = [c.strip() for c in columns.split(",")] if isinstance(columns, str) else list(columns)
        if self.rest and not all(PLAIN_NAME.match(c) for c in cols):
            return "*", cols
        return cols, None

    @staticmethod
    def _keep(rows, cols):
        return rows if cols is None else [{c: r.get(c) for c in cols} for r in rows]

    def select(self, table: str, columns="*", where=None, order=None, limit=None, offset=0) -> list[dict]:
        if limit is not None and int(limit) <= 0:          # a count-only request: no rows wanted
            return []
        ask, keep = self._ask(columns)
        rows = self._call(self.conn.select, table=table, columns=ask, where=where, order=order, limit=limit, offset=offset)
        return self._keep(rows, keep)

    def all_rows(self, table: str, columns="*", where=None) -> list[dict]:
        """Every matching row, 1,000 at a time in primary-key order."""
        ask, keep = self._ask(columns)
        return self._keep(self._call(page_all, self.conn, table, ask, where), keep)

    def rows_in(self, table: str, columns, column: str, values) -> list[dict]:
        """Rows whose `column` is one of `values`, in chunks so no IN list gets too long."""
        vals = list(dict.fromkeys(v for v in values if v is not None))
        out = []
        for i in range(0, len(vals), IN_CHUNK):
            out += self.all_rows(table, columns, [[column, "in", vals[i:i + IN_CHUNK]]])
        return out

    def ends_with(self, table: str, columns: str, column: str, suffix: str) -> list[dict]:
        """Rows whose `column` ends with `suffix` (the connectors' ends_with filter, contract C8)."""
        return self.select(table, columns, [[column, "ends_with", suffix]], limit=1000)

    @staticmethod
    def legacy_where(filters):
        """Old Supabase-style filters [("col", "eq.5"), ("or", "(a.not.is.null,b.not.is.null)")] -> connector where."""
        return _legacy_filters_to_c4(filters)


# ---------------------------------------------------------------- people and their data (contract C6)
def first_person(em: dict) -> dict | None:
    return (em.get("people") or [None])[0]


def links_of(em: dict, person: dict, key: str = "links") -> list:
    return [x for x in em.get(key) or [] if x["person"] == person["id"]]


def erasure_tables(em: dict) -> list:
    """Tables an erasure request changes, in order: each person's own table, the tables of links that are
    deleted or anonymised, and the session tables (sessions are revoked). Kept and reported links are left out."""
    out = []
    for p in em.get("people") or []:
        out.append(p["table"])
        out += [ln["path"][0]["table"] for ln in links_of(em, p) if ln["on_erasure"] in ("delete", "anonymise")]
        out += [s["path"][0]["table"] for s in links_of(em, p, "session_tables")]
    return list(dict.fromkeys(t for t in out if t))


def _end_map(person: dict, path: list, person_rows: list) -> dict:
    """{value at the path's end (as text): person id} for the given people."""
    end = (path[-1]["to_table"], path[-1]["to_column"])
    k = person["key"]
    if end == (person["table"], k):
        return {str(r[k]): str(r[k]) for r in person_rows if r.get(k) is not None}
    col = person["auth_link"]["column"]
    return {str(r[col]): str(r[k]) for r in person_rows if r.get(col) is not None and r.get(k) is not None}


def rows_by_person(db: ShopDB, person: dict, path: list, person_rows: list, columns: list, only_these=True) -> dict:
    """{person id (text): [rows of the path's first table]} for the given people, following a C6 path hop by
    hop from the person back to the table that holds the data. `columns` are read from that first table.
    only_these=True reads just the rows linked to these people (IN lists); False reads the whole tables, which
    is faster when the people are everyone."""
    m = _end_map(person, path, person_rows)
    for i in range(len(path) - 1, -1, -1):
        if not m:
            return {}
        hop = path[i]
        nxt = path[i - 1]["to_column"] if i else None
        cols = list(dict.fromkeys([hop["column"]] + ([nxt] if i else list(columns))))
        if only_these:          # values as text: every database compares text with its own column type
            rows = db.rows_in(hop["table"], cols, hop["column"], list(m))
        else:
            rows = db.all_rows(hop["table"], cols)
        if i:
            m = {str(r[nxt]): m[str(r[hop["column"]])] for r in rows
                 if r.get(nxt) is not None and str(r.get(hop["column"])) in m}
        else:
            out = {}
            for r in rows:
                pid = m.get(str(r.get(hop["column"])))
                if pid is not None:
                    out.setdefault(pid, []).append(r)
            return out
    return {}


def _ts(v):
    """A time from the database. One written without a zone (PostgreSQL `timestamp`, MySQL `DATETIME`) is taken
    as UTC, so it compares with the zoned times other columns and databases give."""
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t and t.tzinfo is None else t


def _key(label):
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


ERASED_EMAIL = re.compile(r"erased|deleted|anonym|redacted|\.invalid$", re.I)


def erasure_status(db: ShopDB, em: dict, labels: dict, delay_seconds: int, marketing_column: str) -> dict:
    """Erasure requests of the main kind of person, each with a checklist computed here, so the browser gets
    only true/false answers and counts, never the personal data itself."""
    now = datetime.now(timezone.utc)
    p = first_person(em)
    stamp = now.isoformat(timespec="seconds")
    e = (p or {}).get("erasure") or {}
    asked_col, done_col = e.get("requested_at"), e.get("erased_at")
    if not p or not (asked_col or done_col):
        return {"requests": [], "labels": labels, "checked_at": stamp, "unavailable": "erasure_columns"}
    k, cols = p["key"], db.columns(p["table"])
    if marketing_column and marketing_column not in cols:
        marketing_column = ""
    marks = [[c, "not_null", None] for c in (asked_col, done_col) if c]
    reqs = db.all_rows(p["table"], "*", [{"any": marks}] if len(marks) > 1 else marks)
    if not reqs:
        return {"requests": [], "labels": labels, "checked_at": stamp}

    counts = {}
    for ln in links_of(em, p):
        if ln["on_erasure"] != "keep":
            by = rows_by_person(db, p, ln["path"], reqs, [ln["path"][0]["column"]])
            counts[ln["label"]] = {pid: len(rs) for pid, rs in by.items()}
    sess = (links_of(em, p, "session_tables") or [None])[0]
    active = {}
    if sess:
        want = [c for c in (sess.get("revoked"), sess.get("expires_at")) if c]
        for pid, rs in rows_by_person(db, p, sess["path"], reqs, want or [sess["path"][0]["column"]]).items():
            n = 0
            for t in rs:
                exp = _ts(t.get(sess["expires_at"])) if sess.get("expires_at") else None
                if not (sess.get("revoked") and t.get(sess["revoked"])) and (exp is None and not sess.get("expires_at") or exp and exp > now):
                    n += 1
            active[pid] = n

    c = p["columns"]
    anon = (e.get("anonymised_name") or "").strip().lower()
    out = []
    for r in reqs:
        asked, done = _ts(r.get(asked_col)) if asked_col else None, _ts(r.get(done_col)) if done_col else None
        due = asked + timedelta(seconds=delay_seconds) if asked else None
        pid = str(r[k])
        checks = {}
        if c.get("name") and anon:
            checks["profile_anonymised"] = (r.get(c["name"]) or "").strip().lower() == anon
        if c.get("email"):
            checks["email_replaced"] = bool(ERASED_EMAIL.search(r.get(c["email"]) or "")) or not r.get(c["email"])
        if c.get("phone"):
            checks["phone_removed"] = not r.get(c["phone"])
        checks["marketing_off"] = (r.get(marketing_column) in (False, None)) if marketing_column else None
        for ln in links_of(em, p):
            if ln["on_erasure"] == "delete":
                checks[f"{_key(ln['label'])}_deleted"] = counts[ln["label"]].get(pid, 0) == 0
        if sess:
            checks["sessions_revoked"] = active.get(pid, 0) == 0
        remaining = {_key(ln["label"]): counts[ln["label"]].get(pid, 0) for ln in links_of(em, p) if ln["on_erasure"] != "keep"}
        if sess:
            remaining["active_sessions"] = active.get(pid, 0)
        complete = all(v for v in checks.values() if v is not None)
        if done and complete:
            status = "completed" if not due or done <= due else "completed_late"
        elif done:
            status = "incomplete"            # marked erased, but data remains
        else:
            status = "overdue" if due and now > due else "pending"
        out.append({"id": pid, "requested_at": r.get(asked_col) if asked_col else None,
                    "erased_at": r.get(done_col) if done_col else None,
                    "due_at": due.isoformat() if due else None, "status": status, "checks": checks, "remaining": remaining})
    return {"requests": sorted(out, key=lambda x: str(x["requested_at"]), reverse=True), "labels": labels, "checked_at": stamp}


def inactivity_status(db: ShopDB, em: dict, after_days: int, notice_hours: int, limit: int = 200) -> dict:
    """People of the main kind approaching or past the inactivity erasure deadline. Last activity = the
    latest time among the entity map's activity signals (sign-ins, orders, bookings, ...)."""
    now = datetime.now(timezone.utc)
    p = first_person(em)
    if not p:
        return {"customers": 0, "counts": {s: 0 for s in ("overdue", "notify", "ok", "no_activity")}, "next": None, "attention": []}
    k, al, done_col = p["key"], p.get("auth_link"), (p.get("erasure") or {}).get("erased_at")
    cols = list(dict.fromkeys([k] + ([al["column"]] if al else []) + ([done_col] if done_col else [])))
    people = db.all_rows(p["table"], cols)
    last = {}
    for a in links_of(em, p, "activity"):
        for pid, rs in rows_by_person(db, p, a["path"], people, [a["time"]], only_these=False).items():
            for r in rs:
                v = r.get(a["time"])
                if v and str(v) > last.get(pid, ""):
                    last[pid] = str(v)
    keep, notice = timedelta(days=after_days), timedelta(hours=notice_hours)
    rows = []
    for c in people:
        if done_col and c.get(done_col):
            continue
        pid = str(c[k])
        t = _ts(last.get(pid))
        if not t:
            rows.append({"id": pid, "last_activity": None, "erase_at": None, "notify_at": None, "status": "no_activity"})
            continue
        erase_at = t + keep
        notify_at = erase_at - notice
        status = "overdue" if now >= erase_at else "notify" if now >= notify_at else "ok"
        rows.append({"id": pid, "last_activity": t.isoformat(), "erase_at": erase_at.isoformat(),
                     "notify_at": notify_at.isoformat(), "status": status})
    rows.sort(key=lambda r: r["erase_at"] or "9999")
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("overdue", "notify", "ok", "no_activity")}
    return {"customers": len(rows), "counts": counts, "next": next((r for r in rows if r["status"] == "ok"), None),
            "attention": [r for r in rows if r["status"] in ("overdue", "notify")][:limit]}


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")


def lookup_people(db: ShopDB, em: dict, q: str):
    """Exact email, or phone by its last 10 digits -> the matching people's ids only.

    The browser never receives emails or phones; staff type the full value they already know and get back
    only the id. Partial or wildcard queries are refused so the lookup cannot be used to browse personal data."""
    p = first_person(em)
    q = (q or "").strip()
    if not p:
        raise ValueError("No people table is set up for this client yet.")
    k, c = p["key"], p["columns"]
    if EMAIL_RE.match(q):
        if not c.get("email"):
            raise ValueError("This client's data has no email column to look people up by.")
        kind = "email"
        rows = db.select(p["table"], [k], [[c["email"], "eq", q]], limit=1000)
        if not rows and q != q.lower():
            rows = db.select(p["table"], [k], [[c["email"], "eq", q.lower()]], limit=1000)
    else:
        digits = re.sub(r"\D", "", q)
        if len(digits) < 10 or re.search(r"[^\d\s+()\-]", q):
            raise ValueError("Enter a full email address or a phone number with at least 10 digits.")
        if not c.get("phone"):
            raise ValueError("This client's data has no phone column to look people up by.")
        kind = "phone"
        rows = db.ends_with(p["table"], k, c["phone"], digits[-10:])
    return kind, sorted({r[k] for r in rows if r.get(k) is not None}, key=lambda v: (str(type(v)), v))


# ---------------------------------------------------------------- children (DPDP s.9)
DPDP_ACT_DATE = _date(2023, 8, 11)


def adult_on(value, adult_age=18):
    """The date a date of birth turns adult_age, or None when it can't be read."""
    try:
        b = _date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    try:
        return b.replace(year=b.year + adult_age)
    except ValueError:                                     # born on 29 February
        return _date(b.year + adult_age, 3, 1)


def minimise_birth_dates(rows, column, adult_age=18):
    """The children's check needs to know when each person turns 18, not their date of birth: each value of
    `column` becomes that date, or "adult" for anyone already 18 when the DPDP Act passed (in place)."""
    for r in rows:
        if r.get(column) in (None, ""):
            continue
        d = adult_on(r[column], adult_age)
        r[column] = None if d is None else "adult" if d <= DPDP_ACT_DATE else d.isoformat()
    return rows
