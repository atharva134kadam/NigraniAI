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
    def _where_sql(self, table: str, columns: dict, where: list, params: list) -> str:
        parts = []
        for clause in where:
            if isinstance(clause, dict):
                alts = [self._where_sql(table, columns, [alt], params) for alt in clause["any"]]
                parts.append("(" + " OR ".join(alts) + ")")
                continue
            column, op, value = clause
            self._check_column(columns, table, column)
            col = self._quote(column)
            if op == "is_null":
                parts.append(f"{col} IS NULL")
            elif op == "not_null":
                parts.append(f"{col} IS NOT NULL")
            elif op == "in":
                parts.append(f"{col} IN (" + ", ".join(["%s"] * len(value)) + ")")
                params.extend(value)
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

    def close(self) -> None:
        self._pool.close_all()
