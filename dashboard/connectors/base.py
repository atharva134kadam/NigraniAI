"""Read-only database connector base classes and shared validation.

Every connector implements the C4 interface and is read-only by design.

SQLConnector holds everything PostgreSQL and MySQL share, so each dialect file only says how to connect,
quote a name and read its catalogue:

- a small pool of connections, so the dashboard's parallel requests never share one connection;
- a connection the server dropped (idle timeout, restart, failover) is replaced and the query retried once;
- the table and column list is cached for 30 seconds instead of being read for every column checked;
- filters mean the same on every database (eq None is IS NULL, an empty "in" matches nothing);
- values come back JSON-ready, the way Supabase returns them: times as ISO text, numbers as numbers,
  booleans as true/false, JSON columns as objects.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import json
import queue
import threading
import time
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any, Callable


class ConnectorError(Exception):
    """Raised for invalid configuration, queries, or database errors."""


class NotReadOnly(Exception):
    """Raised when a database connection is not read-only."""


# Operators supported by the common C4 where-clause format.
WHERE_OPS = {
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "is_null",
    "not_null",
    "ends_with",
}

COMPARE_SQL = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def validate_ident(name: str, what: str = "identifier") -> None:
    """Perform basic identifier validation.

    Unusual identifiers are allowed because some real database columns
    contain dots, spaces, brackets, or parentheses.

    IMPORTANT:
    Each connector must ALSO verify that the identifier exists in the
    database schema and quote it using the correct SQL dialect.
    Never interpolate an unchecked identifier into SQL.
    """

    if not isinstance(name, str):
        raise ConnectorError(f"Invalid {what}: expected a string.")

    if not name or len(name) > 255 or "\x00" in name:
        raise ConnectorError(f"Invalid {what}: {name!r}")


def validate_where(where: Any) -> None:
    """Validate a C4 where clause.

    Supported format:

    [
        ["city", "eq", "Pune"],
        ["age", "gte", 18],
        ["status", "in", ["active", "pending"]]
    ]

    OR condition:

    [
        {"any": [
            ["city", "eq", "Pune"],
            ["city", "eq", "Mumbai"]
        ]}
    ]

    None: ["col", "eq", None] means IS NULL and ["col", "neq", None] IS NOT NULL; other
    comparisons refuse None. An empty "in" list matches no rows. Same on every database.
    """

    if where is None:
        return

    if not isinstance(where, list):
        raise ConnectorError("where must be a list of clauses.")

    def validate_clauses(clauses: list, depth: int = 0) -> None:
        if depth > 5:
            raise ConnectorError("Where clause nesting is too deep.")

        for clause in clauses:

            # Handle OR conditions.
            if isinstance(clause, dict):
                if set(clause.keys()) != {"any"}:
                    raise ConnectorError(
                        "OR condition must use {'any': [...]}."
                    )

                conditions = clause["any"]

                if not isinstance(conditions, list) or not conditions:
                    raise ConnectorError(
                        "'any' must contain a non-empty list."
                    )

                validate_clauses(conditions, depth + 1)
                continue

            # Handle normal conditions.
            if not isinstance(clause, (list, tuple)) or len(clause) != 3:
                raise ConnectorError(
                    "Each where clause must be [column, operator, value]."
                )

            column, operator, value = clause

            validate_ident(column, "where column")

            if operator not in WHERE_OPS:
                raise ConnectorError(
                    f"Invalid where operator: {operator!r}. "
                    f"Allowed: {sorted(WHERE_OPS)}"
                )

            if operator == "in":
                if not isinstance(value, (list, tuple)):
                    raise ConnectorError(
                        "'in' operator requires a list or tuple of values."
                    )

            elif operator in {"is_null", "not_null"}:
                # These operators do not need a comparison value.
                continue

            elif operator == "ends_with":
                # Text ending with the value (a phone number's last digits). No wildcard characters, so the
                # value means the same on every database without escaping.
                if not isinstance(value, str) or not value or any(ch in value for ch in "%_*\\"):
                    raise ConnectorError("ends_with needs a non-empty text without % _ * or backslash.")

            elif value is None and operator not in {"eq", "neq"}:
                raise ConnectorError(
                    f"NULL cannot be used with operator {operator!r}."
                )

    validate_clauses(where)


FALSE = object()   # simplify_where's answer for "no row can match"


def simplify_where(where: list | None):
    """Rewrite a validated where list so it means the same on every database.

    - ["c", "eq", None] -> ["c", "is_null", None]; ["c", "neq", None] -> ["c", "not_null", None]
    - ["c", "in", []] matches nothing: in the AND list the whole where becomes FALSE; inside
      {"any": [...]} that alternative is dropped (and if none is left, FALSE).
    Returns the new list, or FALSE (the caller then answers without asking the database).
    """

    def clause(c):
        if isinstance(c, dict):
            alts = [s for s in (clause(alt) for alt in c["any"]) if s is not FALSE]
            return {"any": alts} if alts else FALSE
        column, op, value = c
        if op == "eq" and value is None:
            return [column, "is_null", None]
        if op == "neq" and value is None:
            return [column, "not_null", None]
        if op == "in":
            return [column, "in", list(value)] if value else FALSE
        return [column, op, value]

    out = []
    for c in where or []:
        s = clause(c)
        if s is FALSE:
            return FALSE
        out.append(s)
    return out


def json_value(v: Any) -> Any:
    """A database value as Supabase (PostgREST) returns it in JSON."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        if not v.is_finite():
            return str(v)
        return int(v) if v == v.to_integral_value() and abs(v) < 2**53 else float(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dt.timedelta):
        return str(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(v).hex()
    if isinstance(v, (set, frozenset)):
        return sorted(json_value(x) for x in v)
    if isinstance(v, (list, tuple)):
        return [json_value(x) for x in v]
    if isinstance(v, dict):
        return {str(k): json_value(x) for k, x in v.items()}
    return str(v)


def loads_json_text(v):
    """A JSON column that the driver returned as text (MySQL) -> the object."""
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


class Connector(ABC):
    """Abstract read-only database connector."""

    kind: str

    @abstractmethod
    def test(self) -> dict:
        """Test the connection and report database permissions.

        Expected structure:
        {
            "ok": True,
            "read_only": True,
            "server": "PostgreSQL ...",
            "problems": []
        }

        read_only must be False if the connected user can write.
        """
        ...

    @abstractmethod
    def schema(self) -> dict:
        """Return database tables and their columns.

        Expected structure:

        {
            "patients": [
                {
                    "name": "id",
                    "type": "integer",
                    "nullable": False
                },
                {
                    "name": "full_name",
                    "type": "text",
                    "nullable": False
                }
            ]
        }
        """
        ...

    @abstractmethod
    def foreign_keys(self) -> list[dict]:
        """Return foreign-key relationships.

        Example:
        [
            {
                "table": "appointments",
                "column": "patient_id",
                "ref_table": "patients",
                "ref_column": "id"
            }
        ]
        """
        ...

    def primary_key(self, table: str) -> list[str]:
        """The table's primary-key columns in key order ([] if none or unknown).
        Paged reads sort by it, so no row is skipped or repeated between pages."""
        return []

    @abstractmethod
    def count(self, table: str, where: list | None = None) -> int:
        """Count rows matching the optional where conditions."""
        ...

    @abstractmethod
    def select(
        self,
        table: str,
        columns: str | list = "*",
        where: list | None = None,
        order: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict]:
        """Read rows with a LIMIT cap and statement timeout.

        order is "column [ASC|DESC], ..." (SQL style). Values are JSON-ready (see json_value).
        """
        ...

    def close(self) -> None:
        """Release connections."""

    # ------------------------------------------------------------------ connector calls v2 (contract C8)
    # Written once here on top of count/select/primary_key, so every connector has them; the SQL connectors
    # replace estimate and linked with one statement each.

    EXACT_BELOW = 100_000          # estimate(): tables smaller than this are counted exactly
    MAX_PERSONS = 1000             # linked(): person keys per call

    def estimate(self, table: str) -> dict:
        """About how many rows the table has, quickly: {"rows": n, "exact": bool}. Big tables are estimated
        from the database's statistics instead of counted (a COUNT(*) over millions of rows is slow)."""
        return {"rows": self.count(table), "exact": True}

    def page(self, table: str, columns: str | list = "*", where: list | None = None,
             after: dict | None = None, limit: int | None = None) -> dict:
        """One page of rows in primary-key order, and the cursor for the next one:
        {"rows": [...], "next": cursor or None}. Pass "next" back as `after`. Each page is found through the
        key (key > last key seen), so page 1,000 is as fast as page 1 and no row is skipped or repeated even
        while rows are added. A table without a primary key falls back to offsets ({"offset": n} cursors)."""
        limit = normalise_limit(limit, 1000, 100000)
        validate_where(where)
        pk = self.primary_key(table)
        if after is not None and (not isinstance(after, dict) or not (set(after) <= {"after", "offset"}) or len(after) != 1):
            raise ConnectorError("after must be the cursor a previous page returned.")
        if not pk:
            offset = normalise_offset((after or {}).get("offset", 0))
            rows = self.select(table, columns, where, None, limit, offset)
            return {"rows": rows, "next": {"offset": offset + len(rows)} if len(rows) == limit else None}

        wanted = parse_columns(columns)
        fetch = "*" if wanted is None else wanted + [c for c in pk if c not in wanted]
        order = ", ".join(pk)
        base = list(where or [])
        last = (after or {}).get("after")
        if last is None:
            rows = self.select(table, fetch, base, order, limit)
        else:
            if not isinstance(last, list) or len(last) != len(pk):
                raise ConnectorError("after does not match this table's primary key.")
            # (k1, k2, ..., kn) > (v1, ..., vn) as n plain filters: k1 = v1 AND ... AND k(i) > v(i), for i = n..1.
            # Each part comes back in key order and every row of part i sorts before every row of part i-1.
            rows = []
            for i in range(len(pk) - 1, -1, -1):
                cond = [[pk[j], "eq", last[j]] for j in range(i)] + [[pk[i], "gt", last[i]]]
                rows += self.select(table, fetch, base + cond, ", ".join(pk[i:]) if i else order, limit - len(rows))
                if len(rows) >= limit:
                    break
        nxt = {"after": [rows[-1].get(c) for c in pk]} if len(rows) == limit else None
        if wanted is not None:
            rows = [{c: r.get(c) for c in wanted} for r in rows]
        return {"rows": rows, "next": nxt}

    def linked(self, path: list, persons: list, columns: str | list = "*", where: list | None = None,
               limit: int | None = None) -> list[dict]:
        """Rows of the path's first table that belong to the given people, following the link path hop by hop
        (contract C6: invoice -> appointment -> patient). Each row gets "_person": the person key it reached.
        `where` filters the first table. A row linked to two of the people comes back once for each."""
        hops = normalise_path(path)
        persons = normalise_persons(persons, self.MAX_PERSONS)
        limit = normalise_limit(limit, 1000, 100000)
        validate_where(where)
        if PERSON_KEY in (parse_columns(columns) or []):
            raise ConnectorError(f"{PERSON_KEY} is added by linked(); don't ask for it.")
        if not persons:
            return []
        # Walk back from the people: at each hop, which values of the hop's own "to" column lead to whom.
        # reach: value at this level (as _k) -> (the value as the database gave it, {person _k: person key})
        reach = {_k(p): (p, {_k(p): p}) for p in persons}
        for i in range(len(hops) - 1, 0, -1):
            h, prev = hops[i], hops[i - 1]
            nxt: dict = {}
            values = [v for v, _ in reach.values()]
            for row in self._rows_where_in(h["table"], [h["column"], prev["to_column"]], h["column"], values, None):
                to = row[prev["to_column"]]
                if to is None:
                    continue
                for pk_, p in reach.get(_k(row[h["column"]]), (None, {}))[1].items():
                    nxt.setdefault(_k(to), (to, {}))[1][pk_] = p
            reach = nxt
            if not reach:
                return []
        first = hops[0]
        wanted = parse_columns(columns)
        fetch = "*" if wanted is None else wanted + ([first["column"]] if first["column"] not in wanted else [])
        out = []
        for row in self._rows_where_in(first["table"], fetch, first["column"], [v for v, _ in reach.values()], where):
            for p in reach.get(_k(row[first["column"]]), (None, {}))[1].values():
                r = dict(row) if wanted is None else {c: row.get(c) for c in wanted}
                r[PERSON_KEY] = p
                out.append(r)
                if len(out) >= limit:
                    return out
        return out

    def count_linked(self, path: list, persons: list, where: list | None = None) -> dict:
        """How many rows of the path's first table belong to each person: {str(person key): n}; every person
        asked about is in the answer (0 when nothing links to them)."""
        persons = normalise_persons(persons, self.MAX_PERSONS)
        counts = {str(p): 0 for p in persons}
        first = normalise_path(path)[0]["table"]
        pk = self.primary_key(first)
        cols = pk or [normalise_path(path)[0]["column"]]
        for r in self.linked(path, persons, cols, where, 100000):
            counts[str(r[PERSON_KEY])] += 1
        return counts

    def _rows_where_in(self, table: str, columns, key: str, values: list, where: list | None):
        """Every row whose `key` is one of `values` (asked 500 at a time, each batch paged by primary key)."""
        values = [v for v in values if v is not None]
        for i in range(0, len(values), 500):
            cond = list(where or []) + [[key, "in", values[i:i + 500]]]
            after = None
            while True:
                pg = self.page(table, columns, cond, after, 1000)
                yield from pg["rows"]
                after = pg["next"]
                if after is None:
                    break


PERSON_KEY = "_person"
MAX_HOPS = 4


def _k(v):
    """A value as a dictionary key that matches across drivers (5 and "5" are the same person key)."""
    return None if v is None else str(v)


def normalise_path(path) -> list[dict]:
    """A C6 link path, in either form, as hops {table, column, to_table, to_column}:
    [{"table": "invoices", "column": "appointment_id", "to": "appointments.id"}, ...] (the file form) or
    [{"table", "column", "to_table", "to_column"}, ...] (as client_config reads it). Each hop must start at the
    table where the one before it ended."""
    if not isinstance(path, list) or not 1 <= len(path) <= MAX_HOPS:
        raise ConnectorError(f"path must be a list of 1 to {MAX_HOPS} hops.")
    hops = []
    for i, h in enumerate(path):
        if not isinstance(h, dict):
            raise ConnectorError(f"path[{i}] must be an object.")
        if "to" in h:
            to = h["to"]
            if not isinstance(to, str) or "." not in to:
                raise ConnectorError(f"path[{i}].to must be 'table.column'.")
            to_table, to_column = to.rsplit(".", 1)
            if "." in to_table:                                  # schema-qualified: public.bookings.id
                to_table = to_table.rsplit(".", 1)[1]
        else:
            to_table, to_column = h.get("to_table"), h.get("to_column")
        hop = {"table": h.get("table"), "column": h.get("column"), "to_table": to_table, "to_column": to_column}
        for k, v in hop.items():
            validate_ident(v, f"path[{i}].{k}")
        if hops and hop["table"] != hops[-1]["to_table"]:
            raise ConnectorError(f"path[{i}] must start at {hops[-1]['to_table']!r}, where the hop before it ends.")
        hops.append(hop)
    return hops


def normalise_persons(persons, maximum: int) -> list:
    if not isinstance(persons, (list, tuple)):
        raise ConnectorError("persons must be a list of person keys.")
    if len(persons) > maximum:
        raise ConnectorError(f"At most {maximum} persons per call.")
    out, seen = [], set()
    for p in persons:
        if p is None or isinstance(p, (dict, list, bool)):
            raise ConnectorError("Each person key must be a string or a number.")
        if _k(p) not in seen:
            seen.add(_k(p))
            out.append(p)
    return out


def normalise_limit(limit, default: int, maximum: int) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ConnectorError("limit must be an integer.")
    if limit < 1:
        raise ConnectorError("limit must be at least 1.")
    return min(limit, maximum)


def normalise_offset(offset) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ConnectorError("offset must be an integer.")
    if offset < 0:
        raise ConnectorError("offset cannot be negative.")
    return offset


def parse_columns(columns) -> list[str] | None:
    """None for '*', else the requested column names."""
    if columns == "*":
        return None
    if isinstance(columns, str):
        requested = [c.strip() for c in columns.split(",")]
    elif isinstance(columns, (list, tuple)):
        requested = list(columns)
    else:
        raise ConnectorError("columns must be '*' or a list of column names.")
    if not requested or any(not isinstance(c, str) or not c for c in requested):
        raise ConnectorError("Invalid columns selection.")
    return requested


def parse_order(order) -> list[tuple[str, str]]:
    """'a desc, b' -> [('a', 'DESC'), ('b', 'ASC')]."""
    if order is None:
        return []
    if not isinstance(order, str) or not order.strip():
        raise ConnectorError("Invalid ORDER BY clause.")
    out = []
    for item in order.split(","):
        item = item.strip()
        pieces = item.rsplit(None, 1)
        if len(pieces) == 2 and pieces[1].upper() in ("ASC", "DESC"):
            out.append((pieces[0], pieces[1].upper()))
        elif item:
            out.append((item, "ASC"))
        else:
            raise ConnectorError("Invalid ORDER BY clause.")
    return out


class _Pool:
    """A few reusable connections. Each request borrows one, so no connection is used by two threads."""

    def __init__(self, open_fn: Callable[[], Any], size: int):
        self._open = open_fn
        self._idle: queue.LifoQueue = queue.LifoQueue()
        self._slots = threading.BoundedSemaphore(size)

    @contextmanager
    def borrow(self, keep_on_error: Callable[[Any, BaseException], bool]):
        if not self._slots.acquire(timeout=30):
            raise ConnectorError("All database connections are busy; try again.")
        conn = None
        try:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                conn = self._open()
            yield conn
        except BaseException as exc:
            if conn is not None and not keep_on_error(conn, exc):
                _close_quietly(conn)
                conn = None
            raise
        finally:
            if conn is not None:
                self._idle.put(conn)
            self._slots.release()

    def close_all(self) -> None:
        while True:
            try:
                _close_quietly(self._idle.get_nowait())
            except queue.Empty:
                return


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


class _Dead(Exception):
    """Internal: the borrowed connection was gone; it was thrown away, try once more."""


class SQLConnector(Connector):
    """Shared code for SQL databases (PostgreSQL, MySQL). Subclasses provide the dialect."""

    DEFAULT_LIMIT = 1000
    MAX_LIMIT = 100000
    TIMEOUT_MS = 20000
    POOL_SIZE = 4
    SCHEMA_TTL = 30.0

    def __init__(self):
        self._pool = _Pool(self._open, self.POOL_SIZE)
        self._schema_lock = threading.Lock()
        self._schema_at = 0.0
        self._schema_value: dict | None = None
        self._pk_value: dict | None = None
        # Connect now, so a wrong address or password is reported straight away.
        with self._pool.borrow(self._keep):
            pass

    # ---- what each dialect provides
    @abstractmethod
    def _open(self):
        """A new read-only connection: autocommit, statement timeout, UTC session time zone."""

    @abstractmethod
    def _is_dead(self, conn, exc: BaseException) -> bool:
        """True when exc means the connection itself is gone (not a bad query or a timeout)."""

    @abstractmethod
    def _quote(self, identifier: str) -> str:
        """Quote a name that has already been checked to exist."""

    @abstractmethod
    def _schema_rows(self, cur) -> list[tuple]:
        """(table, column, type, 'YES'/'NO' nullable) for every column, in column order."""

    @abstractmethod
    def _primary_key_rows(self, cur) -> list[tuple]:
        """(table, column) for every primary-key column, in key order."""

    def _qualified(self, table: str) -> str:
        return self._quote(table)

    def _as_text(self, column_sql: str) -> str:
        """A column as text, for LIKE (numbers and other types too)."""
        return f"CAST({column_sql} AS CHAR)"

    def _convert(self, row: dict, types: dict) -> dict:
        return {k: json_value(v) for k, v in row.items()}

    def _keep(self, conn, exc: BaseException) -> bool:
        """After an error: put the connection back in the pool, unless it is gone."""
        if isinstance(exc, _Dead) or not isinstance(exc, Exception):
            return False
        return not self._is_dead(conn, exc)

    # ---- running statements
    def _run(self, work: Callable[[Any], Any]):
        """work(cursor) on a pooled connection; if the server had dropped it, once more on a fresh one."""
        for attempt in (1, 2):
            try:
                with self._pool.borrow(self._keep) as conn:
                    try:
                        with conn.cursor() as cur:
                            return work(cur)
                    except Exception as exc:
                        if attempt == 1 and self._is_dead(conn, exc):
                            raise _Dead() from exc
                        raise
            except _Dead:
                # The server dropped it (restart, failover, idle timeout); the other idle ones are
                # most likely gone too, so start again with fresh connections.
                self._pool.close_all()
                continue
            except ConnectorError:
                raise
            except Exception as exc:
                raise ConnectorError(f"{self.kind} query failed: {exc}") from exc
        raise ConnectorError(f"{self.kind}: the connection was lost twice in a row")

    def _query(self, sql: str, params=()) -> tuple[list[str], list[tuple]]:
        def work(cur):
            cur.execute(sql, params)
            names = [d[0] for d in cur.description] if cur.description else []
            return names, list(cur.fetchall())
        return self._run(work)

    # ---- catalogue (cached)
    def _catalogue(self) -> tuple[dict, dict]:
        with self._schema_lock:
            if self._schema_value is None or time.monotonic() - self._schema_at > self.SCHEMA_TTL:
                try:
                    rows, pks = self._run(lambda cur: (self._schema_rows(cur), self._primary_key_rows(cur)))
                except ConnectorError as exc:
                    raise ConnectorError(f"Could not read the {self.kind} schema: {exc}") from exc
                schema: dict = {}
                for table, column, data_type, nullable in rows:
                    schema.setdefault(table, []).append(
                        {"name": column, "type": data_type, "nullable": nullable == "YES"})
                pk: dict = {}
                for table, column in pks:
                    pk.setdefault(table, []).append(column)
                self._schema_value, self._pk_value, self._schema_at = schema, pk, time.monotonic()
            return self._schema_value, self._pk_value

    def schema(self) -> dict:
        schema, _ = self._catalogue()
        return {t: [dict(c) for c in cols] for t, cols in schema.items()}

    def primary_key(self, table: str) -> list[str]:
        return list(self._catalogue()[1].get(table, []))

    def _columns(self, table: str) -> dict:
        """{column: type} of a table that must exist."""
        validate_ident(table, "table")
        schema, _ = self._catalogue()
        if table not in schema:
            raise ConnectorError(f"Table {table!r} does not exist.")
        return {c["name"]: c["type"] for c in schema[table]}

    @staticmethod
    def _check_column(columns: dict, table: str, column: str) -> None:
        validate_ident(column, "column")
        if column not in columns:
            raise ConnectorError(f"Column {column!r} does not exist in table {table!r}.")

    # ---- SQL
    def _where_sql(self, table: str, columns: dict, where: list, params: list, alias: str = "") -> str:
        parts = []
        for clause in where:
            if isinstance(clause, dict):
                alts = [self._where_sql(table, columns, [alt], params, alias) for alt in clause["any"]]
                parts.append("(" + " OR ".join(alts) + ")")
                continue
            column, op, value = clause
            self._check_column(columns, table, column)
            col = (alias + "." if alias else "") + self._quote(column)
            if op == "is_null":
                parts.append(f"{col} IS NULL")
            elif op == "not_null":
                parts.append(f"{col} IS NOT NULL")
            elif op == "in":
                parts.append(f"{col} IN (" + ", ".join(["%s"] * len(value)) + ")")
                params.extend(value)
            elif op == "ends_with":
                parts.append(f"{self._as_text(col)} LIKE %s")
                params.append("%" + value)
            else:
                parts.append(f"{col} {COMPARE_SQL[op]} %s")
                params.append(value)
        return " AND ".join(parts) if parts else "1 = 1"

    def count(self, table: str, where: list | None = None) -> int:
        validate_where(where)
        columns = self._columns(table)
        where = simplify_where(where)
        if where is FALSE:
            return 0
        params: list = []
        sql = f"SELECT COUNT(*) FROM {self._qualified(table)} WHERE {self._where_sql(table, columns, where, params)}"
        _, rows = self._query(sql, params)
        return int(rows[0][0])

    def select(self, table: str, columns: str | list = "*", where: list | None = None,
               order: str | None = None, limit: int | None = None, offset: int = 0) -> list[dict]:
        validate_where(where)
        table_columns = self._columns(table)
        limit = normalise_limit(limit, self.DEFAULT_LIMIT, self.MAX_LIMIT)
        offset = normalise_offset(offset)
        wanted = parse_columns(columns)
        for c in wanted or []:
            self._check_column(table_columns, table, c)
        order_parts = []
        for c, direction in parse_order(order):
            self._check_column(table_columns, table, c)
            order_parts.append(f"{self._quote(c)} {direction}")
        where = simplify_where(where)
        if where is FALSE:
            return []
        params: list = []
        select_sql = "*" if wanted is None else ", ".join(self._quote(c) for c in wanted)
        sql = (f"SELECT {select_sql} FROM {self._qualified(table)} "
               f"WHERE {self._where_sql(table, table_columns, where, params)}")
        if order_parts:
            sql += " ORDER BY " + ", ".join(order_parts)
        sql += " LIMIT %s OFFSET %s"
        params.extend([limit, offset])
        names, rows = self._query(sql, params)
        return [self._convert(dict(zip(names, r)), table_columns) for r in rows]

    # ---- connector calls v2 in one statement each (contract C8)
    def _estimate_rows(self, table: str) -> int | None:
        """The database's own row estimate for a table (None if it has none yet)."""
        return None

    def estimate(self, table: str) -> dict:
        self._columns(table)
        rows = self._estimate_rows(table)
        if rows is None or rows < self.EXACT_BELOW:
            return {"rows": self.count(table), "exact": True}
        return {"rows": int(rows), "exact": False}

    def _linked_sql(self, path, persons, where, params) -> tuple[str, str, dict]:
        """FROM ... JOIN ... WHERE for linked(): (from_where_sql, person_expression, first table's columns)."""
        hops = normalise_path(path)
        cols = []
        for i, h in enumerate(hops):
            c = self._columns(h["table"])
            self._check_column(c, h["table"], h["column"])
            t = self._columns(h["to_table"])
            self._check_column(t, h["to_table"], h["to_column"])
            cols.append(c)
        sql = f"FROM {self._qualified(hops[0]['table'])} t0"
        for i in range(1, len(hops)):
            sql += (f" JOIN {self._qualified(hops[i]['table'])} t{i}"
                    f" ON t{i - 1}.{self._quote(hops[i - 1]['column'])} = t{i}.{self._quote(hops[i - 1]['to_column'])}")
        last = len(hops) - 1
        person = f"t{last}.{self._quote(hops[last]['column'])}"
        sql += f" WHERE {person} IN (" + ", ".join(["%s"] * len(persons)) + ")"
        params.extend(persons)
        if where:
            sql += " AND " + self._where_sql(hops[0]["table"], cols[0], where, params, "t0")
        return sql, person, cols[0]

    def linked(self, path, persons, columns="*", where=None, limit=None):
        validate_where(where)
        persons = normalise_persons(persons, self.MAX_PERSONS)
        limit = normalise_limit(limit, 1000, 100000)
        wanted = parse_columns(columns)
        if PERSON_KEY in (wanted or []):
            raise ConnectorError(f"{PERSON_KEY} is added by linked(); don't ask for it.")
        hops = normalise_path(path)
        first_cols = self._columns(hops[0]["table"])
        if PERSON_KEY in first_cols:
            raise ConnectorError(f"Table {hops[0]['table']!r} has its own {PERSON_KEY} column; linked() can't add one.")
        for c in wanted or []:
            self._check_column(first_cols, hops[0]["table"], c)
        where = simplify_where(where)
        if where is FALSE or not persons:
            return []
        params: list = []
        body, person, _ = self._linked_sql(hops, persons, where, params)
        names = list(first_cols) if wanted is None else wanted
        select = ", ".join(f"t0.{self._quote(c)}" for c in names) + f", {person} AS {self._quote(PERSON_KEY)}"
        pk = self.primary_key(hops[0]["table"])
        order = " ORDER BY " + ", ".join(f"t0.{self._quote(c)}" for c in pk) if pk else ""
        names_out, rows = self._query(f"SELECT {select} {body}{order} LIMIT %s", params + [limit])
        types = dict(first_cols)
        out = []
        by_key = {_k(p): p for p in persons}
        for r in rows:
            row = self._convert(dict(zip(names_out, r)), types)
            row[PERSON_KEY] = by_key.get(_k(row[PERSON_KEY]), row[PERSON_KEY])
            out.append(row)
        return out

    def count_linked(self, path, persons, where=None):
        validate_where(where)
        persons = normalise_persons(persons, self.MAX_PERSONS)
        counts = {str(p): 0 for p in persons}
        where = simplify_where(where)
        if where is FALSE or not persons:
            return counts
        params: list = []
        body, person, _ = self._linked_sql(path, persons, where, params)
        _, rows = self._query(f"SELECT {person}, COUNT(*) {body} GROUP BY {person}", params)
        by_key = {_k(p): str(p) for p in persons}
        for key, n in rows:
            k = by_key.get(_k(json_value(key)))
            if k is not None:
                counts[k] += int(n)
        return counts

    def close(self) -> None:
        self._pool.close_all()
