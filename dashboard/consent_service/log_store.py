"""Where the dashboard reads its logs from: Supabase (default) or ClickHouse.

With LOG_STORE=clickhouse in .env, every read of activity_logs, from the service (breach scan, anomaly model,
PII scan, retention) and from the browser (Log Telemetry, Dashboard charts, Anomaly, Breach evidence, through
GET /api/logs/activity_logs), is answered from ClickHouse's nigrani.activity_logs, which the Java log service
fills (log-service/). For a client whose logs go to the log service, database_logs (database activity, contract
C9) is read from nigrani.database_logs the same way (GET /api/logs/database_logs). The rest of NigraniAI stays
in Supabase.

The wizard's sample lines (source "test") are left out of every read unless asked for (include_test). The log
service doesn't know which tables hold personal data, so database_logs' personal_data and data_category are
filled at read time from the client's own schema (`facts`, see table_facts in server.py) when a row has none.

The dashboard already speaks PostgREST (Supabase's query language), so this module translates the subset it
uses into ClickHouse SQL instead of rewriting every page:
  select=a,b  order=a.desc,b.asc[.nullsfirst|.nullslast]  limit  offset  Prefer: count=exact
  col=eq|neq|gt|gte|lt|lte|like|ilike|in|is|cs.value   col=not.<op>.value   and=(...)  or=(...)  (nested)
Column names are checked against the table; every value goes to ClickHouse as a query parameter, never
into the SQL text. Each copy of NigraniAI only ever sees its own client's rows (client_id = CLIENT_ID).
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

TABLE = "nigrani.activity_logs"            # kept for callers that name it
MAX_ROWS = 1000          # the same page cap as Supabase, so the pages' paging logic is unchanged

# column -> kind: str, nstr (nullable), int, bool, arr (array of text), time, json
COLUMNS = {
    "id": "str", "logged_at": "time", "ingested_at": "time", "service": "str", "level": "str", "kind": "str",
    "event": "nstr", "trace_id": "nstr", "http_method": "nstr", "route": "nstr", "http_status": "int",
    "duration_ms": "int", "actor_type": "nstr", "actor_ref": "nstr", "data_category": "nstr", "purpose": "nstr",
    "consent_status": "nstr", "severity": "str", "risk_indicators": "arr", "is_demo": "bool", "scenario": "nstr",
    "pii_masked": "bool", "masked_pii_types": "arr", "message": "str", "details": "json", "source_file": "str",
    "line_no": "int", "processing_status": "str", "source": "str",
}
DB_COLUMNS = {
    "id": "str", "logged_at": "time", "ingested_at": "time", "source": "str", "service": "str", "level": "str",
    "event": "str", "operation": "str", "db_table": "nstr", "tables": "nstr", "db_user": "nstr", "row_count": "int",
    "duration_ms": "int", "slow": "bool", "status": "str", "sql_state": "nstr", "sql_template": "nstr",
    "query_fingerprint": "nstr", "schema_change": "nstr", "schema_column": "nstr", "column_type": "nstr",
    "data_category": "nstr", "personal_data": "bool", "classification": "nstr", "registered": "bool",
    "trace_id": "nstr", "risk_indicators": "arr", "is_demo": "bool", "scenario": "nstr", "pii_masked": "bool",
    "masked_pii_types": "arr", "message": "str", "details": "json", "source_file": "str", "line_no": "int",
    "processing_status": "str",
}
TABLES = {"activity_logs": ("nigrani.activity_logs", COLUMNS), "database_logs": ("nigrani.database_logs", DB_COLUMNS)}
# The table name without its schema, lower case: public.guests and shop.Guests both read as guests.
_BARE = "lower(arrayElement(splitByChar('.', ifNull(db_table, '')), -1))"
OPS = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class QueryError(ValueError):
    """A query this store can't answer (reported to the caller as 400, like PostgREST does)."""


def settings():
    return {
        "store": (os.getenv("LOG_STORE") or "supabase").strip().lower(),
        "url": (os.getenv("CLICKHOUSE_URL") or "http://localhost:8123").rstrip("/"),
        "user": os.getenv("CLICKHOUSE_USER") or "nigrani",
        "password": os.getenv("CLICKHOUSE_PASSWORD") or "",
    }


def enabled():
    return settings()["store"] == "clickhouse"


# ---------------------------------------------------------------- parsing PostgREST syntax
def _split_top(s):
    """Split on commas that are not inside parentheses or double quotes."""
    out, depth, quoted, cur, i = [], 0, False, [], 0
    while i < len(s):
        c = s[i]
        if quoted:
            cur.append(c)
            if c == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
            cur.append(c)
        elif c == "(":
            depth += 1
            cur.append(c)
        elif c == ")":
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    if quoted or depth:
        raise QueryError(f"unbalanced quotes or parentheses in {s!r}")
    out.append("".join(cur))
    return [x for x in (p.strip() for p in out) if x]


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        return re.sub(r"\\(.)", r"\1", v[1:-1])
    return v


class _Builder:
    def __init__(self, table="activity_logs", facts=None):
        if table not in TABLES:
            raise QueryError(f"no log table {table!r}")
        self.table, (self.ch_table, self.cols) = table, TABLES[table]
        self.params, self.n = {}, 0
        self.exprs = {}
        if table == "database_logs" and facts is not None:
            personal = sorted(t for t, f in facts.items() if f.get("personal_data"))
            cats = sorted((t, f["data_category"]) for t, f in facts.items() if f.get("data_category"))
            self.exprs["personal_data"] = f"ifNull(personal_data, has({self.param(_ch_array(personal), 'Array(String)')}, {_BARE}))"
            self.exprs["data_category"] = (f"ifNull(data_category, nullIf(transform({_BARE}, {self.param(_ch_array([t for t, _ in cats]), 'Array(String)')}, "
                                           f"{self.param(_ch_array([c for _, c in cats]), 'Array(String)')}, ''), ''))")

    def param(self, value, ch_type):
        self.n += 1
        name = f"p{self.n}"
        self.params[name] = value
        return "{" + name + ":" + ch_type + "}"

    def column(self, name):
        """The SQL for a column: its name, or the expression that fills it (personal_data, data_category)."""
        if name not in self.cols:
            raise QueryError(f"column {self.table}.{name} does not exist")
        return self.exprs.get(name, name)

    def kind(self, name):
        return self.cols[name]

    def value(self, col, raw):
        """A typed parameter placeholder for one value compared with `col` (a column name)."""
        kind = self.cols[col]
        v = _unquote(raw)
        if kind == "time":
            return f"parseDateTime64BestEffort({self.param(v, 'String')}, 6, 'UTC')"
        if kind == "int":
            if not re.fullmatch(r"-?\d+", v):
                raise QueryError(f"{col}: {v!r} is not a whole number")
            return self.param(v, "Int64")
        if kind == "bool":
            if v not in ("true", "false"):
                raise QueryError(f"{col}: {v!r} is not true or false")
            return self.param(v, "Bool")
        return self.param(v, "String")

    def condition(self, col, op_value, negate=False):
        """One PostgREST filter, e.g. ('level', 'in.(WARN,ERROR)') -> SQL."""
        if op_value.startswith("not."):
            return self.condition(col, op_value[4:], not negate)
        expr = self.column(col)
        kind = self.cols[col]
        op, _, val = op_value.partition(".")
        if kind == "json" and op not in ("is",):
            raise QueryError(f"{col} can only be filtered with is.null")
        if op in OPS:
            if kind == "arr":
                if val.strip() != "{}":
                    raise QueryError(f"{col}: only {op}.{{}} is supported on a list")
                sql = f"empty({expr})" if op == "eq" else f"notEmpty({expr})" if op == "neq" else None
                if not sql:
                    raise QueryError(f"{col}: {op} is not supported on a list")
            else:
                sql = f"{expr} {OPS[op]} {self.value(col, val)}"
        elif op in ("like", "ilike"):
            if kind not in ("str", "nstr"):
                raise QueryError(f"{col}: {op} works on text only")
            sql = f"{expr} {'ILIKE' if op == 'ilike' else 'LIKE'} {self.param(_unquote(val).replace('*', '%'), 'String')}"
        elif op == "in":
            if not (val.startswith("(") and val.endswith(")")):
                raise QueryError(f"{col}: in needs a list like in.(a,b)")
            items = [_unquote(x) for x in _split_top(val[1:-1])]
            if kind == "int":
                if not all(re.fullmatch(r"-?\d+", x) for x in items):
                    raise QueryError(f"{col}: in needs whole numbers")
                sql = f"{expr} IN {self.param('[' + ','.join(items) + ']', 'Array(Int64)')}"
            elif kind in ("str", "nstr"):
                sql = f"{expr} IN {self.param(_ch_array(items), 'Array(String)')}"
            else:
                raise QueryError(f"{col}: in is not supported on this column")
        elif op == "is":
            v = val.strip().lower()
            if v == "null":
                sql = f"isNull({expr})" if kind in ("nstr", "int", "bool") else "0"
            elif v in ("true", "false") and kind == "bool":
                sql = f"{expr} = {v}"
            else:
                raise QueryError(f"{col}: is.{v} is not supported")
        elif op == "cs":
            if kind != "arr" or not (val.startswith("{") and val.endswith("}")):
                raise QueryError(f"{col}: cs needs a list column and a value like {{a,b}}")
            items = [_unquote(x) for x in _split_top(val[1:-1])]
            sql = f"hasAll({expr}, {self.param(_ch_array(items), 'Array(String)')})"
        else:
            raise QueryError(f"operator {op!r} is not supported")
        return f"NOT ({sql})" if negate else sql

    def tree(self, joiner, body, negate=False):
        """and=(...) / or=(...), possibly nested: or(a.eq.1,and(b.lt.2,c.is.null))."""
        if not (body.startswith("(") and body.endswith(")")):
            raise QueryError(f"{joiner} needs parentheses")
        parts = []
        for item in _split_top(body[1:-1]):
            m = re.fullmatch(r"(not\.)?(and|or)(\(.*\))", item, re.S)
            if m:
                parts.append(self.tree(m.group(2), m.group(3), bool(m.group(1))))
                continue
            col, dot, rest = item.partition(".")
            if not dot:
                raise QueryError(f"cannot read the condition {item!r}")
            parts.append(self.condition(col, rest))
        if not parts:
            raise QueryError(f"empty {joiner}()")
        sql = "(" + f" {joiner.upper()} ".join(parts) + ")"
        return f"NOT {sql}" if negate else sql


def _ch_array(items):
    """A ClickHouse array literal for a query parameter: ['a','b'] with quotes and backslashes escaped."""
    return "[" + ",".join("'" + x.replace("\\", "\\\\").replace("'", "\\'") + "'" for x in items) + "]"


def build(params, client_id, table="activity_logs", facts=None, include_test=False):
    """PostgREST query pairs -> (select SQL, count SQL, ClickHouse params, offset)."""
    b = _Builder(table, facts)
    cols, order, limit, offset, where = None, [], MAX_ROWS, 0, [f"client_id = {b.param(client_id, 'String')}"]
    last_dir = "ASC"
    if not include_test:
        where.append("source != 'test'")
    for k, v in params:
        if k == "select":
            names = list(b.cols) if v.strip() == "*" else [c.strip() for c in v.split(",") if c.strip()]
            for c in names:
                b.column(c)
            cols = names
        elif k == "order":
            for part in v.split(","):
                bits = part.strip().split(".")
                b.column(bits[0])
                col = bits[0]
                d = "DESC" if "desc" in bits[1:] else "ASC"
                nulls = " NULLS FIRST" if "nullsfirst" in bits[1:] else " NULLS LAST" if "nullslast" in bits[1:] else ""
                order.append(f"{b.column(col)} {d}{nulls}")
                last_dir = d
        elif k == "limit":
            if not re.fullmatch(r"\d+", v):
                raise QueryError("limit must be a whole number")
            limit = min(int(v), MAX_ROWS)
        elif k == "offset":
            if not re.fullmatch(r"\d+", v):
                raise QueryError("offset must be a whole number")
            offset = int(v)
        elif k in ("and", "or"):
            where.append(b.tree(k, v))
        elif k in ("not.and", "not.or"):
            where.append(b.tree(k[4:], v, True))
        else:
            where.append(b.condition(k, v))
    cols = cols or list(b.cols)
    w = " AND ".join(where)
    sql = f"SELECT {', '.join(b.column(c) + ('' if b.column(c) == c else f' AS {c}') for c in cols)} FROM {b.ch_table} WHERE {w}"
    if order:
        # Many lines share a millisecond. Without a tie-breaker ClickHouse (which reads in parallel) may return
        # tied rows in a different order on each call, and paging by offset would then skip or repeat rows.
        if not any(o.startswith("id ") for o in order):
            order.append(f"id {last_dir}")
        sql += " ORDER BY " + ", ".join(order)
    sql += f" LIMIT {limit} OFFSET {offset}"
    return sql, f"SELECT count() FROM {b.ch_table} WHERE {w}", b.params, offset


# ---------------------------------------------------------------- talking to ClickHouse
def _run(sql, params):
    s = settings()
    q = {"param_" + k: v for k, v in params.items()}
    q.update(date_time_output_format="iso", output_format_json_quote_64bit_integers="0", max_execution_time="20")
    req = urllib.request.Request(f"{s['url']}/?{urllib.parse.urlencode(q)}", data=sql.encode("utf-8"),
                                 headers={"X-ClickHouse-User": s["user"], "X-ClickHouse-Key": s["password"]})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ClickHouse: HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from None


_ISO = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z")


def _pg_time(v):
    """A time exactly as Supabase (PostgreSQL) writes it: 2026-10-14T15:33:26.62+00:00 (trailing zeros dropped).
    Some code compares these as text (latest-seen marks), so both stores must spell them the same way."""
    m = _ISO.fullmatch(v or "")
    if not m:
        return v
    frac = (m.group(2) or "").rstrip("0")
    return f"{m.group(1)}{'.' + frac if frac else ''}+00:00"


def _row(raw):
    r = json.loads(raw)
    for k in ("logged_at", "ingested_at"):
        if k in r:
            r[k] = _pg_time(r[k])
    if "details" in r:
        try:
            r["details"] = json.loads(r["details"]) if r["details"] else None
        except ValueError:
            pass
    return r


def select(params, client_id, count=False, table="activity_logs", facts=None, include_test=False):
    """(rows, total or None). `params` is a list of (key, value) pairs in PostgREST syntax; `table` is
    activity_logs or database_logs; `facts` ({bare table: {personal_data, data_category}}) fills database_logs'
    personal_data and data_category where a row has none; test lines are left out unless include_test."""
    sql, count_sql, p, _ = build(params, client_id, table, facts, include_test)
    rows = [_row(line) for line in _run(sql + " FORMAT JSONEachRow", p).splitlines() if line.strip()]
    total = int(_run(count_sql, p).strip() or 0) if count else None
    return rows, total


def content_range(rows, total, offset):
    """The Content-Range header PostgREST sends with Prefer: count=exact."""
    tail = "*" if total is None else str(total)
    return f"{offset}-{offset + len(rows) - 1}/{tail}" if rows else f"*/{tail}"


def status():
    """For the System tab: which store, and whether ClickHouse answers."""
    s = settings()
    out = {"store": s["store"]}
    if s["store"] == "clickhouse":
        try:
            out["rows"] = int(_run(f"SELECT count() FROM {TABLE}", {}).strip() or 0)
            out["database_rows"] = int(_run("SELECT count() FROM nigrani.database_logs", {}).strip() or 0)
            out["ok"] = True
        except Exception as e:
            out.update(ok=False, error=str(e)[:200])
    return out
