"""MySQL read-only connector using PyMySQL.

Pooling, reconnecting, the schema cache, filters and value conversion are shared (base.SQLConnector).
Every connection is opened as a read-only session with a 20 s statement limit and the UTC time zone.
MySQL specifics handled here: TIMESTAMP values are marked UTC, TINYINT(1)/BOOLEAN come back as
true/false, JSON columns as objects. MySQL 8's default sign-in (caching_sha2_password) needs the
"cryptography" package, installed by PyMySQL[rsa] in requirements.txt.
"""

from __future__ import annotations

import datetime as _dt
import re
from urllib.parse import unquote, urlparse

from .base import ConnectorError, SQLConnector, json_value, loads_json_text

# Privileges that only read. Anything else in a GRANT (INSERT, ALL PRIVILEGES, FILE, a dynamic admin
# privilege, WITH GRANT OPTION, ...) means the login is not read-only.
READ_ONLY_PRIVILEGES = {"SELECT", "USAGE", "SHOW VIEW", "SHOW DATABASES"}
_GRANT_PRIVS = re.compile(r"^GRANT\s+(.+?)\s+ON\s+.+?\s+TO\s+", re.IGNORECASE | re.DOTALL)
_GRANT_ROLES = re.compile(r"^GRANT\s+(.+?)\s+TO\s+", re.IGNORECASE | re.DOTALL)
_ROLE_NAME = re.compile(r"`((?:[^`]|``)*)`@`((?:[^`]|``)*)`")


def grant_privileges(line: str) -> list[str] | None:
    """The privilege names of one SHOW GRANTS line ('GRANT SELECT, INSERT ON db.* TO ...'),
    or None if the line grants roles instead. Column lists like 'SELECT (a, b)' are ignored."""
    m = _GRANT_PRIVS.match(line.strip())
    if not m:
        return None
    text = re.sub(r"\([^)]*\)", "", m.group(1))          # drop column lists
    return [p.strip().upper() for p in text.split(",") if p.strip()]


def grant_roles(line: str) -> list[tuple[str, str]]:
    """Roles granted by a line like "GRANT `reader`@`%`,`x`@`%` TO `u`@`%`"."""
    if _GRANT_PRIVS.match(line.strip()):
        return []
    m = _GRANT_ROLES.match(line.strip())
    if not m:
        return []
    return [(u.replace("``", "`"), h.replace("``", "`")) for u, h in _ROLE_NAME.findall(m.group(1))]


def writes_in_grants(lines: list[str]) -> list[str]:
    """Privileges in these GRANT lines beyond read-only ones."""
    found = []
    for line in lines:
        if re.search(r"WITH\s+GRANT\s+OPTION\s*$", line.strip(), re.IGNORECASE):
            found.append("GRANT OPTION")
        for p in grant_privileges(line) or []:
            if p not in READ_ONLY_PRIVILEGES:
                found.append(p)
    return found


class MySQLConnector(SQLConnector):
    kind = "mysql"

    def __init__(self, db_url: str):
        try:
            import pymysql  # noqa: F401
        except ImportError as exc:
            raise ConnectorError(
                "PyMySQL not installed. Run: "
                "pip install -r dashboard/requirements.txt"
            ) from exc
        parsed = urlparse(db_url)
        if parsed.scheme not in ("mysql", "mysql+pymysql"):
            raise ConnectorError("Invalid MySQL connection URL.")
        if not parsed.hostname or not parsed.path.strip("/"):
            raise ConnectorError("MySQL URL must include host and database.")
        self.db_url = db_url
        self._params = dict(
            host=parsed.hostname,
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            database=unquote(parsed.path.lstrip("/")),
        )
        self.database = self._params["database"]
        try:
            super().__init__()
        except ConnectorError as exc:
            raise ConnectorError(f"Cannot connect to MySQL: {exc}") from exc

    def _open(self):
        import pymysql

        try:
            conn = pymysql.connect(
                **self._params,
                connect_timeout=20,
                read_timeout=self.TIMEOUT_MS // 1000 + 5,
                write_timeout=self.TIMEOUT_MS // 1000 + 5,
                autocommit=True,
                charset="utf8mb4",
            )
        except Exception as exc:
            raise ConnectorError(str(exc)) from exc
        try:
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SET time_zone = '+00:00'")
                try:
                    cur.execute(f"SET SESSION max_execution_time = {int(self.TIMEOUT_MS)}")      # MySQL
                except Exception:
                    cur.execute(f"SET SESSION max_statement_time = {self.TIMEOUT_MS / 1000}")    # MariaDB
        except Exception:
            conn.close()
            raise
        return conn

    def _is_dead(self, conn, exc) -> bool:
        import pymysql

        if not getattr(conn, "open", False):
            return True
        if isinstance(exc, pymysql.err.InterfaceError):
            return True
        if isinstance(exc, pymysql.err.OperationalError):
            code = exc.args[0] if exc.args else None
            # gone away, lost connection, server shutdown, idle disconnect (8.0.24+), lost during query
            return code in (0, 2006, 2013, 2055, 1053, 4031)
        return isinstance(exc, (ConnectionError, OSError))

    def _quote(self, identifier: str) -> str:
        return "`" + identifier.replace("`", "``") + "`"

    def _schema_rows(self, cur):
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME, ORDINAL_POSITION
            """,
            (self.database,),
        )
        return cur.fetchall()

    def _primary_key_rows(self, cur):
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME
            FROM information_schema.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = %s AND CONSTRAINT_NAME = 'PRIMARY'
            ORDER BY TABLE_NAME, ORDINAL_POSITION
            """,
            (self.database,),
        )
        return cur.fetchall()

    def _convert(self, row: dict, types: dict) -> dict:
        out = {}
        for k, v in row.items():
            t = (types.get(k) or "").lower()
            if v is not None:
                if t.startswith("tinyint(1)"):
                    v = bool(v)
                elif t == "json":
                    v = loads_json_text(v)
                elif t.startswith("timestamp") and isinstance(v, _dt.datetime) and v.tzinfo is None:
                    v = v.replace(tzinfo=_dt.timezone.utc)       # stored in UTC; the session reads it in UTC
            out[k] = json_value(v)
        return out

    def _estimate_rows(self, table):
        # InnoDB's own estimate (refreshed by its statistics; can be 0 for a table that was just filled).
        _, rows = self._query(
            "SELECT TABLE_ROWS FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
            (self.database, table))
        return int(rows[0][0]) if rows and rows[0][0] else None

    def test(self) -> dict:
        """Test connection and detect write privileges, including those that come through roles."""

        def work(cur):
            cur.execute("SELECT VERSION()")
            version = cur.fetchone()[0]
            cur.execute("SHOW GRANTS FOR CURRENT_USER()")
            lines = [str(r[0]) for r in cur.fetchall()]
            problems, writes, seen = [], writes_in_grants(lines), set()
            todo = [r for line in lines for r in grant_roles(line)]
            while todo:
                role = todo.pop()
                if role in seen:
                    continue
                seen.add(role)
                try:
                    cur.execute("SHOW GRANTS FOR %s@%s", role)
                except Exception:
                    problems.append(f"The login has role `{role[0]}` whose rights could not be checked.")
                    continue
                role_lines = [str(r[0]) for r in cur.fetchall()]
                writes += writes_in_grants(role_lines)
                todo += [r for line in role_lines for r in grant_roles(line)]
            return version, writes, problems

        try:
            version, writes, problems = self._run(work)
        except Exception as exc:
            return {"ok": False, "read_only": None, "server": None, "problems": [str(exc)]}

        if writes:
            problems.insert(0,
                "The database user has write or administrative privileges ("
                + ", ".join(sorted(set(writes))) + "). Use a SELECT-only role such as nigrani_reader.")
            read_only = False
        else:
            read_only = None if problems else True
        return {"ok": True, "read_only": read_only, "server": version, "problems": problems}

    def foreign_keys(self) -> list[dict]:
        """Return foreign-key relationships."""

        def work(cur):
            cur.execute(
                """
                SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
                FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
                ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
                """,
                (self.database,),
            )
            return cur.fetchall()

        try:
            rows = self._run(work)
        except ConnectorError as exc:
            raise ConnectorError(f"foreign_keys() failed: {exc}") from exc
        return [{"table": r[0], "column": r[1], "ref_table": r[2], "ref_column": r[3]} for r in rows]
