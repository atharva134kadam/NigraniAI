"""PostgreSQL read-only connector using psycopg 3.

Pooling, reconnecting, the schema cache, filters and value conversion are shared (base.SQLConnector).
Every connection is opened read-only (default_transaction_read_only), with a 20 s statement timeout
and the session time zone set to UTC, so times come back as "...+00:00".
"""

from __future__ import annotations

from .base import ConnectorError, SQLConnector, validate_ident


class PostgresConnector(SQLConnector):
    kind = "postgres"

    def __init__(self, db_url: str, schema: str = "public"):
        validate_ident(schema, "schema")
        try:
            import psycopg  # noqa: F401
        except ImportError as exc:
            raise ConnectorError(
                "psycopg not installed. Run: "
                "pip install -r dashboard/requirements.txt"
            ) from exc
        self.db_url = db_url
        self.schema_name = schema
        try:
            super().__init__()
        except ConnectorError as exc:
            raise ConnectorError(f"Cannot connect to PostgreSQL: {exc}") from exc

    def _open(self):
        import psycopg

        try:
            conn = psycopg.connect(self.db_url, connect_timeout=20, autocommit=True)
        except Exception as exc:
            raise ConnectorError(str(exc)) from exc
        try:
            conn.execute("SET default_transaction_read_only = on")
            conn.execute(f"SET statement_timeout = {int(self.TIMEOUT_MS)}")
            conn.execute("SET TimeZone = 'UTC'")
        except Exception:
            conn.close()
            raise
        return conn

    def _is_dead(self, conn, exc) -> bool:
        import psycopg
        from psycopg import errors

        if getattr(conn, "broken", False) or getattr(conn, "closed", False):
            return True
        if isinstance(exc, (errors.AdminShutdown, errors.CrashShutdown, errors.CannotConnectNow)):
            return True
        # A client-side connection failure has no SQLSTATE; a timeout (QueryCanceled) is not a dead connection.
        return (isinstance(exc, psycopg.OperationalError) and not isinstance(exc, errors.QueryCanceled)
                and getattr(exc, "sqlstate", None) is None)

    def _quote(self, identifier: str) -> str:
        return '"' + identifier.replace('"', '""') + '"'

    def _as_text(self, column_sql: str) -> str:
        return f"CAST({column_sql} AS TEXT)"

    def _qualified(self, table: str) -> str:
        return self._quote(self.schema_name) + "." + self._quote(table)

    def _schema_rows(self, cur):
        cur.execute(
            """
            SELECT table_name, column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = %s
            ORDER BY table_name, ordinal_position
            """,
            (self.schema_name,),
        )
        return cur.fetchall()

    def _primary_key_rows(self, cur):
        cur.execute(
            """
            SELECT c.relname, a.attname
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
            WHERE i.indisprimary AND n.nspname = %s
            ORDER BY c.relname, k.ord
            """,
            (self.schema_name,),
        )
        return cur.fetchall()

    def _estimate_rows(self, table):
        # reltuples is -1 until the table was first analysed (PostgreSQL 14+), 0 on older versions.
        _, rows = self._query(
            "SELECT c.reltuples::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p')", (self.schema_name, table))
        return int(rows[0][0]) if rows and rows[0][0] is not None and rows[0][0] > 0 else None

    def test(self) -> dict:
        """Check connection, server version, and write permissions."""

        def work(cur):
            cur.execute("SELECT version()")
            version = cur.fetchone()[0]

            # Can the current user write to any base table in the schema?
            # (has_table_privilege includes rights inherited through roles.)
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.tables t
                    WHERE t.table_schema = %s
                      AND t.table_type = 'BASE TABLE'
                      AND (
                          has_table_privilege(current_user, format('%%I.%%I', t.table_schema, t.table_name), 'INSERT')
                          OR has_table_privilege(current_user, format('%%I.%%I', t.table_schema, t.table_name), 'UPDATE')
                          OR has_table_privilege(current_user, format('%%I.%%I', t.table_schema, t.table_name), 'DELETE')
                          OR has_table_privilege(current_user, format('%%I.%%I', t.table_schema, t.table_name), 'TRUNCATE')
                      )
                )
                """,
                (self.schema_name,),
            )
            can_write = cur.fetchone()[0]

            # A superuser, or a role that can create objects, is never a read-only account.
            cur.execute(
                """
                SELECT r.rolsuper, has_schema_privilege(current_user, %s, 'CREATE')
                FROM pg_roles r WHERE r.rolname = current_user
                """,
                (self.schema_name,),
            )
            row = cur.fetchone()
            is_superuser = bool(row[0]) if row else False
            can_create = bool(row[1]) if row else False
            return version, can_write, is_superuser, can_create

        try:
            version, can_write, is_superuser, can_create = self._run(work)
        except Exception as exc:
            return {"ok": False, "read_only": None, "server": None, "problems": [str(exc)]}

        problems = []
        if can_write or is_superuser:
            problems.append(
                "The database user has write privileges or is a superuser. "
                "Use a SELECT-only role such as nigrani_reader."
            )
        if can_create:
            problems.append(f"The database user can create tables in schema {self.schema_name!r}.")
        return {"ok": True, "read_only": not problems, "server": version, "problems": problems}

    def foreign_keys(self) -> list[dict]:
        """Return foreign-key relationships in the configured schema."""

        def work(cur):
            cur.execute(
                """
                SELECT src.relname, src_col.attname, tgt.relname, tgt_col.attname
                FROM pg_constraint con
                JOIN pg_class src ON con.conrelid = src.oid
                JOIN pg_namespace src_ns ON src.relnamespace = src_ns.oid
                JOIN pg_class tgt ON con.confrelid = tgt.oid
                JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS src_key(attnum, ord) ON TRUE
                JOIN LATERAL unnest(con.confkey) WITH ORDINALITY AS tgt_key(attnum, ord) ON src_key.ord = tgt_key.ord
                JOIN pg_attribute src_col ON src_col.attrelid = src.oid AND src_col.attnum = src_key.attnum
                JOIN pg_attribute tgt_col ON tgt_col.attrelid = tgt.oid AND tgt_col.attnum = tgt_key.attnum
                WHERE con.contype = 'f' AND src_ns.nspname = %s
                ORDER BY src.relname, con.conname, src_key.ord
                """,
                (self.schema_name,),
            )
            return cur.fetchall()

        try:
            rows = self._run(work)
        except ConnectorError as exc:
            raise ConnectorError(f"foreign_keys() failed: {exc}") from exc
        return [{"table": r[0], "column": r[1], "ref_table": r[2], "ref_column": r[3]} for r in rows]
