"""Scan version 2: which columns hold personal data, which tables are about people, and which table is
most likely the main people table. Used by the Setup wizard (step 3) and the nightly re-scan.

Each column is judged on three things: its name, its type, and a sample of up to 200 values. The sample
is read into memory, checked with pii_engine's validators (Aadhaar Verhoeff check, PAN holder letter,
Indian mobile, email, card Luhn check, ...) and thrown away. Only counts and evidence text are kept; no
value ever leaves this module.

Tables:
  about people    rows are people: an email, phone, ID number, birth date or gender in it, or a name
                  like patients / guests / staff
  linked          points at a person, directly or through other tables (bookings -> guests)
  neither         rooms, products, amenities: a "name" here is not a person's name

The main people table is ranked by email, phone and a sign-in link, then by how many tables point at it.
"""
import re
from concurrent.futures import ThreadPoolExecutor

import pii_engine

SAMPLE = 200            # values read per column (one SELECT ... LIMIT 200 per table)
WORKERS = 4             # the connectors keep at most 4 connections

# kinds that make a table "about people" when the scan finds them in it
STRONG = {"email", "phone", "aadhaar", "pan", "passport", "voter_id", "birth_date", "gender", "guardian"}
PEOPLE_TABLE = re.compile(
    r"(^|_)(users?|profiles?|customers?|clients?|patients?|guests?|members?|students?|employees?|staff|doctors?|teachers?|"
    r"drivers?|agents?|contacts?|people|persons?|tenants?|owners?|subscribers?|parents?|guardians?|children|kids?|"
    r"nominees?|applicants?|candidates?|visitors?|travell?ers?|passengers?|buyers?|sellers?|vendors?)$", re.I)
HEALTH_TABLE = re.compile(r"(^|_)(labs?|medical|health|prescriptions?|diagnos[ie]s|vitals?|clinical|treatments?|"
                          r"allerg(y|ies)|immuni[sz]ations?|vaccinations?|medications?)(_|$)", re.I)
NOT_CONTENT = re.compile(r"(^id$|_id$|_at$|^created|^updated|date|time|^status$|_status$|_count$|^is_|^has_)", re.I)
TEXT_TYPE = re.compile(r"char|text|string|json|clob", re.I)
BARE_NAME = re.compile(r"^(name|full_name|first_name|middle_name|last_name|surname|display_name)$", re.I)
SIGN_IN_COL = re.compile(r"^(auth_?(user_?)?(id|uid)|(supabase|firebase|clerk)_?(user_?)?(id|uid))$", re.I)
USER_COL = re.compile(r"^(user_?(id|uid)|uid)$", re.I)
ACCOUNTS = re.compile(r"^(auth[._])?(users?|accounts?|logins?)$", re.I)
SESSIONS = re.compile(r"(login|session|refresh_token|sign_?in)s?$", re.I)
CONSENT = re.compile(r"consent|opt_?in|notice_version|terms", re.I)
ERASURE = re.compile(r"deletion_requested|erase|deleted_at|anonymi", re.I)

# pii_engine kind -> the category the client folder stores (client_config.CATEGORIES)
CATEGORY = {"person_name": "name", "email": "contact", "phone": "contact", "address": "contact", "pincode": "contact",
            "city_state": "contact", "aadhaar": "government_id", "pan": "government_id", "passport": "government_id",
            "voter_id": "government_id", "card": "financial", "bank_account": "financial", "upi": "financial",
            "ifsc": "financial", "gstin": "financial", "health": "health", "guardian": "children", "ip": "location",
            "geo": "location", "free_text": "free_text", "birth_date": "other", "age": "other", "gender": "other"}
# pii_engine kind -> the word the wizard has always used for it
WORD = {"person_name": "name", "aadhaar": "government_id", "pan": "government_id", "passport": "government_id",
        "voter_id": "government_id", "city_state": "address"}
SKIP = {"person_link", "token", "password_hash", "jwt", "payment_ref"}     # not shown as personal data columns


# ---------------------------------------------------------------- reading (the only part that touches the database)
def read_samples(conn, schema: dict, limit: int = SAMPLE) -> tuple[dict, dict, dict]:
    """(rows by table, row estimates by table, read errors by table). Rows stay in the caller's memory."""
    def one(t):
        est, rows, err = None, [], None
        try:
            est = conn.estimate(t)
        except Exception:                      # an estimate is nice to have
            pass
        try:
            rows = conn.select(t, "*", limit=limit)
        except Exception as e:                 # a table this login can't read: judged by names only
            err = type(e).__name__
        return t, est, rows, err
    rows, est, errors = {}, {}, {}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for t, e, r, err in ex.map(one, sorted(schema)):
            rows[t] = r
            if e:
                est[t] = e
            if err:
                errors[t] = err
    return rows, est, errors


# ---------------------------------------------------------------- judging (no database, no values kept)
def _short(t: str) -> str:
    return t.rsplit(".", 1)[-1]


def _values(rows, col):
    return [r.get(col) for r in rows or []]


def _age_years(v):
    """A person's age from an age or a birth date value, or None."""
    from datetime import date
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if 0 <= v <= 120 else None
    s = str(v or "").strip()
    if s.isdigit() and len(s) <= 3:
        return float(s)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s) if s else None
    if not m:
        return None
    try:
        d = date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None
    return (date.today() - d).days / 365.25


def scan(schema: dict, fks: list, samples: dict | None = None, estimates: dict | None = None,
         errors: dict | None = None) -> dict:
    """The scan result (contract C8, "The scan result"). samples=None judges by names only."""
    samples, estimates, errors = samples or {}, estimates or {}, errors or {}
    sampled = bool(samples)
    types = {(t, c["name"]): c.get("type") or "" for t in schema for c in schema[t]}
    fk_of = {(f["table"], f["column"]): f for f in fks}

    # pass 1: what each column looks like on its own
    first = {}
    for t in schema:
        for c in schema[t]:
            col = c["name"]
            first[(t, col)] = pii_engine.score_column(t, col, types[(t, col)], _values(samples.get(t), col))
    about = {t for t in schema if PEOPLE_TABLE.search(_short(t))}
    about |= {t for (t, _), r in first.items() if r["kind"] in STRONG and r["verdict"] != "not_personal"}

    # tables that point at a person, directly or through other tables
    linked, grew = set(), True
    while grew:
        grew = False
        for f in fks:
            if f["table"] not in about | linked and f["ref_table"] in about | linked:
                linked.add(f["table"])
                grew = True

    # pass 2: each column again, now knowing whether its table is about a person
    results = {}
    for t in schema:
        for c in schema[t]:
            col = c["name"]
            nk = pii_engine.name_kind(col)
            # a bare "name" is a person's only in a table about people; "reviewer_name" in any table pointing at one
            person = t in about or (t in linked and not (nk == "person_name" and BARE_NAME.match(col)))
            f = fk_of.get((t, col))
            fk = None
            if f and f["ref_table"] in about:
                fk = f"{f['ref_table']}.{f['ref_column']}" + (" (inferred from the column name)" if f.get("inferred") else "")
            vals = _values(samples.get(t), col)
            r = pii_engine.score_column(t, col, types[(t, col)], vals, fk=fk, person_table=person)
            if r["kind"] == "person_name" and not person and r["verdict"] != "not_personal" and not r.get("feedback"):
                r.update(kind=None, label=None, category=None, sensitivity=None, confidence=20, verdict="not_personal")
                r["evidence"] = ["a name in a table that isn't about people (rooms, products): not a person's name"]
            if r["kind"] == "free_text" and not person and not r["sampled"] and not r.get("feedback"):
                r.update(kind=None, label=None, category=None, sensitivity=None, confidence=30, verdict="not_personal")
                r["evidence"] = ["free text in a table that doesn't point at any person; no values yet to check"]
            if (not r["kind"] or r["kind"] == "free_text" or r["verdict"] == "not_personal") and not r.get("feedback") \
                    and person and HEALTH_TABLE.search(_short(t)) \
                    and not NOT_CONTENT.search(col) and (TEXT_TYPE.search(types[(t, col)]) or any(isinstance(v, str) for v in vals)):
                r.update(kind="health", label=pii_engine.KINDS["health"][0], category="health", sensitivity="critical",
                         confidence=80, verdict=pii_engine.verdict_of(80))
                r["evidence"] = ["text in a medical table that points at a person"] + r["evidence"][:1]
            if r["kind"] in ("age", "birth_date") and vals and t in about:
                ages = [a for a in (_age_years(v) for v in vals if v not in (None, "")) if a is not None]
                minors = sum(1 for a in ages if a < 18)
                if minors:
                    r["minors"] = minors
                    r["evidence"].append(f"{minors} of {len(ages)} sampled people are under 18: children's data, "
                                         "which needs a parent's verifiable consent")
            results[(t, col)] = r

    # the output: tables, personal columns (and the name-flagged ones the values ruled out), people ranking
    personal, not_personal = [], []
    for (t, col), r in results.items():
        if r["kind"] and r["kind"] not in SKIP and r["verdict"] != "not_personal":
            item = {"table": t, "column": col, "kind": WORD.get(r["kind"], r["kind"]), "label": r["label"],
                    "category": "children" if r.get("minors") else CATEGORY.get(r["kind"], "other"),
                    "confidence": r["confidence"], "verdict": r["verdict"], "evidence": r["evidence"][:3]}
            if sampled:
                item["sampled"] = r["sampled"]
            personal.append(item)
        elif CONSENT.search(col):
            personal.append({"table": t, "column": col, "kind": "consent", "confidence": 80})
        elif ERASURE.search(col):
            personal.append({"table": t, "column": col, "kind": "erasure", "confidence": 80})
        elif pii_engine.name_kind(col) and pii_engine.name_kind(col) not in SKIP:
            not_personal.append({"table": t, "column": col, "why": (r["evidence"] or ["no personal data found"])[-1]})
    personal.sort(key=lambda p: (p["table"], p["column"]))
    not_personal.sort(key=lambda p: (p["table"], p["column"]))
    has_personal = {p["table"] for p in personal if p["kind"] not in ("consent", "erasure")}

    tables = []
    for t in sorted(schema):
        x = {"name": t, "columns": [{"name": c["name"], "type": c.get("type") or ""} for c in schema[t]],
             "personal": t in has_personal or t in linked, "about_people": t in about}
        if t in estimates:
            x["rows"], x["rows_exact"] = estimates[t].get("rows"), bool(estimates[t].get("exact"))
        if sampled:
            x["sampled"] = len(samples.get(t) or [])
        if t in errors:
            x["sample_error"] = errors[t]
        tables.append(x)

    return {"tables": tables, "personal_columns": personal, "not_personal": not_personal, "foreign_keys": fks,
            "principal_candidates": rank_people(schema, fks, about, results),
            "scan": {"version": 2, "values_sampled": sampled, "sample_size": SAMPLE if sampled else 0,
                     "tables_unreadable": sorted(errors)}}


def rank_people(schema: dict, fks: list, about: set, results: dict) -> list[dict]:
    """The tables of people, best guess for the main one first: email, phone and a sign-in link count most;
    how many tables point at it breaks ties (it used to be the only thing that counted)."""
    def has(t, kinds):
        return any(r["kind"] in kinds and r["verdict"] != "not_personal" for (tt, _), r in results.items() if tt == t)
    out = []
    for t in about:
        pointing = {f["table"] for f in fks if f["ref_table"] == t and f["table"] != t}
        sign_in = (any(SIGN_IN_COL.match(c["name"]) for c in schema[t])
                   or any(f["table"] == t and USER_COL.match(f["column"]) and ACCOUNTS.match(_short(f["ref_table"])) for f in fks)
                   or any(f["ref_table"] == t and (USER_COL.match(f["column"]) or SESSIONS.search(_short(f["table"]))) for f in fks)
                   or any(pii_engine.name_kind(c["name"]) == "password_hash" for c in schema[t]))
        email, phone = has(t, {"email"}), has(t, {"phone"})
        gov, name = has(t, {"aadhaar", "pan", "passport", "voter_id"}), has(t, {"person_name"})
        score = 3 * email + 3 * phone + 4 * sign_in + gov + name + 0.5 * min(len(pointing), 6)
        if not score:
            continue
        signs = [w for w, ok in (("email", email), ("phone", phone), ("a sign-in link", sign_in), ("an ID number", gov), ("names", name)) if ok]
        why = (("Has " + (", ".join(signs[:-1]) + " and " + signs[-1] if len(signs) > 1 else signs[0])) if signs else "Named like a table of people") \
            + f"; {len(pointing)} other table{'s' if len(pointing) != 1 else ''} point{'s' if len(pointing) == 1 else ''} to it"
        out.append((score, t, why))
    out.sort(key=lambda x: (-x[0], x[1]))
    return [{"table": t, "reason": why, "score": s} for s, t, why in out[:5]]
