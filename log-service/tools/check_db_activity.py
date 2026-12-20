#!/usr/bin/env python3
"""Checks stored database activity rows against contract C9 (docs/contracts/C9-database-activity.md).

    python3 tools/check_db_activity.py rows.ndjson [more.ndjson …]

Prints each problem as "file:line: problem" and exits 1 if there were any. In code, check_row(row) returns the
list of problems for one row (empty = valid). Standard library only.
"""
import hashlib
import json
import re
import sys
from datetime import datetime

SOURCES = {"app", "pgaudit", "mysql_audit", "postgres_log", "mysql_log",
           "supabase_api", "supabase_auth", "supabase_postgres", "import", "test"}
LEVELS = {"INFO", "WARN", "ERROR"}
EVENTS = {"db_query", "db_error", "db_connect", "db_schema_change", "db_schema_snapshot", "db_schema"}
OPERATIONS = {"SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "COPY", "DDL", "ROLE", "CONNECT", "OTHER"}
SCHEMA_CHANGES = {"add_column", "drop_column", "alter_column", "create_table", "drop_table"}
STATUSES = {"ok", "error"}
REQUIRED = ("client_id", "id", "logged_at", "ingested_at", "source", "service", "level", "event", "operation",
            "message", "processing_status")
COLUMNS = ("client_id", "id", "logged_at", "ingested_at", "source", "service", "level", "event", "operation",
           "db_table", "tables", "db_user", "row_count", "duration_ms", "slow", "status", "sql_state",
           "sql_template", "query_fingerprint", "schema_change", "schema_column", "column_type", "data_category",
           "personal_data", "classification", "registered", "trace_id", "risk_indicators", "is_demo", "scenario",
           "pii_masked", "masked_pii_types", "message", "details", "source_file", "line_no", "processing_status")
TAG = "pii_pattern_masked"
MAX_TEMPLATE = 4096

# A value left in a statement: a quoted string, a number standing on its own, or a $1-style parameter.
# Identifiers in double or back quotes are removed first, so "col 1" or `order` don't count.
_QUOTED_IDENT = re.compile(r'"(?:[^"]|"")*"|`[^`]*`')
_LITERAL = re.compile(r"'(?:[^']|'')*'|\$\d+|(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")
# Personal data that must never be stored as is (a short list: the log service's masker is the full one).
_PII = {"email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
        "phone": re.compile(r"(?<!\d)(?:\+?91[ -]?)?[6-9]\d{9}(?!\d)")}


def _time(v):
    if not isinstance(v, str):
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def leftover_values(template):
    """The literal values still in a SQL template (should be none)."""
    return _LITERAL.findall(_QUOTED_IDENT.sub("", template))


def check_row(row):
    if not isinstance(row, dict):
        return ["a row must be a JSON object"]
    p = []
    for f in REQUIRED:
        if row.get(f) in (None, ""):
            p.append(f"missing {f}")
    for f in row:
        if f not in COLUMNS:
            p.append(f"unknown field {f} (put extra information in details)")

    def one_of(f, allowed):
        v = row.get(f)
        if v is not None and v not in allowed:
            p.append(f"{f} {v!r} must be one of {sorted(allowed)}")

    one_of("source", SOURCES)
    one_of("level", LEVELS)
    one_of("event", EVENTS)
    one_of("operation", OPERATIONS)
    one_of("status", STATUSES)
    one_of("schema_change", SCHEMA_CHANGES)
    if row.get("processing_status") not in (None, "pending", "processed", "error"):
        p.append("processing_status must be pending, processed or error")

    if row.get("id") and not str(row["id"]).startswith("ls-"):
        p.append("id must start with ls-")
    for f in ("logged_at", "ingested_at"):
        if row.get(f) is not None and not _time(row[f]):
            p.append(f"{f} is not an ISO-8601 time")
    svc = row.get("service")
    if isinstance(svc, str) and not 1 <= len(svc.strip()) <= 100:
        p.append("service must be 1-100 characters")
    for f in ("row_count", "duration_ms", "line_no"):
        v = row.get(f)
        if v is not None and (not _int(v) or v < 0):
            p.append(f"{f} must be a whole number, 0 or more")
    for f in ("slow", "personal_data", "registered", "is_demo", "pii_masked"):
        if row.get(f) is not None and not isinstance(row[f], bool):
            p.append(f"{f} must be true or false")
    state = row.get("sql_state")
    if state is not None and not (isinstance(state, str) and len(state) == 5):
        p.append("sql_state must be 5 characters")
    if row.get("status") == "error" and row.get("level") == "INFO":
        p.append("a failed statement (status error) must have level WARN or ERROR")
    if row.get("event") == "db_schema_change" and not row.get("schema_change"):
        p.append("a db_schema_change row needs schema_change")
    if row.get("details") is not None and not isinstance(row["details"], dict):
        p.append("details must be a JSON object")
    for f in ("risk_indicators", "masked_pii_types"):
        v = row.get(f)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            p.append(f"{f} must be a list of text")

    # Section 4: no values in statements, the fingerprint matches, no raw statement hidden in details.
    tpl = row.get("sql_template")
    if tpl is not None:
        if not isinstance(tpl, str):
            p.append("sql_template must be text")
        else:
            if len(tpl) > MAX_TEMPLATE:
                p.append(f"sql_template is longer than {MAX_TEMPLATE} characters")
            left = leftover_values(tpl)
            if left:
                p.append(f"sql_template still has values in it: {', '.join(left[:3])}")
            fp = row.get("query_fingerprint")
            want = hashlib.sha256(tpl.encode()).hexdigest()[:16] if tpl else None
            if fp != want:
                p.append(f"query_fingerprint should be {want}")
    elif row.get("query_fingerprint"):
        p.append("query_fingerprint without sql_template")
    if isinstance(row.get("details"), dict):
        for k in ("statement", "sql", "query", "parameter", "parameters"):
            if k in row["details"]:
                p.append(f"details.{k}: raw statements and parameters are never stored")

    # Section 5 and masking: no personal data left, and the tag goes with pii_masked.
    for f in ("message", "db_user", "sql_template", "trace_id", "scenario"):
        v = row.get(f)
        if isinstance(v, str):
            for kind, rx in _PII.items():
                if rx.search(v):
                    p.append(f"{f} has an unmasked {kind}")
    if isinstance(row.get("details"), dict):
        text = json.dumps(row["details"])
        for kind, rx in _PII.items():
            if rx.search(text):
                p.append(f"details has an unmasked {kind}")
    tags = row.get("risk_indicators") or []
    if row.get("pii_masked") is True and row.get("source") != "test" and TAG not in tags:
        p.append(f"pii_masked is true, so risk_indicators needs {TAG}")
    if TAG in tags and row.get("pii_masked") is not True:
        p.append(f"{TAG} is only for lines where personal data was masked")
    if row.get("pii_masked") is True and not row.get("masked_pii_types"):
        p.append("pii_masked is true but masked_pii_types is empty")
    if row.get("source") == "test" and TAG in tags:
        p.append(f"the wizard's sample test lines never get {TAG}")
    return p


def main(paths):
    bad = 0
    for path in paths:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    problems = check_row(json.loads(line))
                except json.JSONDecodeError as e:
                    problems = [f"not JSON: {e.msg}"]
                for msg in problems:
                    print(f"{path}:{n}: {msg}")
                bad += len(problems)
    if not bad:
        print("ok")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
