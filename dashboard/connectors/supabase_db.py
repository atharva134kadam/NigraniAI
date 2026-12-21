"""Supabase through its database, with a read-only login (recommended over the API key).

Supabase's API keys can't be limited to reading, so the wizard asks for a database login instead: the
`nigrani_reader` role (SELECT only), through Supabase's session pooler or the direct database address. This is the
PostgreSQL connector with what is particular to Supabase:

- TLS is required for Supabase's hosts (sslmode=require is added if the URL doesn't say).
- The transaction pooler (port 6543) is refused: it can't keep the session's read-only setting and time limit.
- test() also finds tables whose rows the login can't see. Supabase turns on row-level security (RLS) for tables
  made in its dashboard, and a role without a policy then reads them as empty, which would make every page say
  "nothing found". Each such table is reported with the SQL that lets nigrani_reader read it (and nobody else).
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .base import ConnectorError
from .postgres import PostgresConnector

SUPABASE_HOSTS = (".supabase.co", ".supabase.com")
TRANSACTION_POOLER_PORT = 6543


def supabase_url(db_url: str) -> str:
    """The URL with TLS required for Supabase's hosts; refuses the transaction pooler."""
    if not isinstance(db_url, str) or not db_url.startswith(("postgresql://", "postgres://")):
        raise ConnectorError("A Supabase database login is a URL like "
                             "postgresql://nigrani_reader.<project-ref>:<password>@<pooler host>:5432/postgres")
    u = urlparse(db_url)
    host = (u.hostname or "").lower()
    if u.port == TRANSACTION_POOLER_PORT:
        raise ConnectorError("Port 6543 is Supabase's transaction pooler, which can't hold a read-only session. "
                             "Use the session pooler (same host, port 5432) or the direct connection.")
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    if host.endswith(SUPABASE_HOSTS):
        if q.get("sslmode", "require") in ("disable", "allow", "prefer"):
            raise ConnectorError("Supabase connections must use TLS: remove sslmode from the URL or set sslmode=require.")
        q.setdefault("sslmode", "require")
    return urlunparse(u._replace(query=urlencode(q)))


# Every table in the schema, and whether this login can read its rows.
VISIBILITY_SQL = """
SELECT c.relname,
       c.relrowsecurity,
       c.reltuples::bigint,
       has_table_privilege(c.oid, 'SELECT'),
       EXISTS (
           SELECT 1 FROM pg_policy p
           WHERE p.polrelid = c.oid AND p.polcmd IN ('r', '*') AND p.polpermissive
             AND (0 = ANY (p.polroles)
                  OR EXISTS (SELECT 1 FROM unnest(p.polroles) AS r(oid) WHERE pg_has_role(current_user, r.oid, 'MEMBER')))
       )
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
ORDER BY c.relname
"""


class SupabaseDBConnector(PostgresConnector):
    kind = "supabase"

    def __init__(self, db_url: str, schema: str = "public"):
        super().__init__(supabase_url(db_url), schema)

    def visibility(self) -> dict:
        """Which tables this login can't read, and why:
        {"bypass_rls": bool, "tables": {table: "visible" | "no_select" | "hidden" | "filtered" | "unknown"}}.
          no_select  the login has no SELECT right on it (a table made after the GRANT)
          hidden     row-level security is on and no policy lets this login read: every row is hidden
          filtered   a policy applies but returns nothing although the table has rows (e.g. auth.uid() = owner)
          unknown    a policy applies, nothing came back, and the database has no row estimate yet
        """
        def work(cur):
            cur.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
            row = cur.fetchone()
            bypass = bool(row and row[0])
            cur.execute(VISIBILITY_SQL, (self.schema_name,))
            return bypass, cur.fetchall()

        bypass, rows = self._run(work)
        out = {}
        for table, rls, estimate, can_select, has_policy in rows:
            if not can_select:
                out[table] = "no_select"
            elif not rls or bypass:
                out[table] = "visible"
            elif not has_policy:
                out[table] = "hidden"
            else:
                # A policy applies; see whether it lets anything through.
                _, got = self._query(f"SELECT 1 FROM {self._qualified(table)} LIMIT 1")
                if got:
                    out[table] = "visible"
                elif estimate and estimate > 0:
                    out[table] = "filtered"
                else:
                    out[table] = "unknown" if estimate is None or estimate < 0 else "visible"
        return {"bypass_rls": bypass, "tables": out}

    def fix_sql(self, tables: dict) -> str:
        """SQL for the client's admin (Supabase SQL editor) that lets only this login read the given tables."""
        role = self._role()
        q = self._quote
        lines = ["-- Run in the Supabase SQL editor. It lets only " + role + " read these tables;",
                 "-- other users' access doesn't change."]
        grants = [t for t, s in tables.items() if s == "no_select"]
        reads = [t for t, s in tables.items() if s in ("hidden", "filtered")]
        for t in grants:
            lines.append(f"GRANT SELECT ON {q(self.schema_name)}.{q(t)} TO {q(role)};")
        if grants:
            lines.append(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {q(self.schema_name)} GRANT SELECT ON TABLES TO {q(role)};")
        for t in reads:
            lines.append(f"CREATE POLICY nigrani_read ON {q(self.schema_name)}.{q(t)} FOR SELECT TO {q(role)} USING (true);")
        return "\n".join(lines)

    def _role(self) -> str:
        _, rows = self._query("SELECT current_user")
        return rows[0][0]

    def test(self) -> dict:
        r = super().test()
        if not r.get("ok"):
            return r
        try:
            role = self._role()
            if role in ("postgres", "supabase_admin", "service_role", "authenticator", "supabase_auth_admin"):
                r["read_only"] = False
                r["problems"].append(f"{role} is one of Supabase's own roles. Create the read-only nigrani_reader role "
                                     "and connect with it.")
            v = self.visibility()
        except ConnectorError as exc:
            r["problems"].append(f"Could not check which tables this login can read: {exc}")
            return r
        blocked = {t: s for t, s in v["tables"].items() if s not in ("visible",)}
        r["server"] = "Supabase (" + (r.get("server") or "PostgreSQL").split(" on ")[0] + ")"
        r["rows_visible"] = not any(s in ("no_select", "hidden", "filtered") for s in blocked.values())
        r["tables_blocked"] = [{"table": t, "why": s} for t, s in sorted(blocked.items())]
        fixable = {t: s for t, s in blocked.items() if s in ("no_select", "hidden", "filtered")}
        if fixable:
            words = {"no_select": "no read permission", "hidden": "row-level security hides every row",
                     "filtered": "a row-level security policy hides the rows"}
            listed = ", ".join(f"{t} ({words[s]})" for t, s in sorted(fixable.items())[:8])
            more = f" and {len(fixable) - 8} more" if len(fixable) > 8 else ""
            r["problems"].append(f"This login can't read the rows of {len(fixable)} table"
                                 f"{'s' if len(fixable) != 1 else ''}: {listed}{more}. Pages would show them as empty. "
                                 "Run the SQL shown to let this login read them.")
            r["fix_sql"] = self.fix_sql(fixable)
        return r
