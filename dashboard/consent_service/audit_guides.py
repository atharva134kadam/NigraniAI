"""Database activity setup guides (plan item M2-5): ready-to-run SQL and settings that make the client's
database record who read or changed its personal-data tables, and how those records reach NigraniAI.

    guide(kind, tables) -> {"kind", "title", "fits", "steps": [{"title", "text", "code", "lang"}], "check",
                            "undo", "sends", "notes"}

Kinds:
  postgres         self-managed PostgreSQL 12 or later with the pgAudit extension
  supabase         Supabase (pgAudit, set per role; the log service's Supabase puller fetches the lines)
  mariadb          MariaDB, and MySQL with the MariaDB audit plugin (server_audit)
  percona          Percona Server for MySQL 8.0 (its audit_log plugin, JSON)
  mysql            MySQL Community: no audit plugin, so the slow query and error logs only

What every guide does the same way:
  - Only the tables that hold personal data are audited, by pgAudit's object logging (an auditor role that
    holds grants on exactly those tables), not every statement on every table: far fewer lines.
  - Schema changes and grants are recorded too (for the nightly re-scan and breach checks).
  - NigraniAI's own read-only login (nigrani_reader) is left out, so the dashboard's reads don't show as
    activity.
  - Statement values are never needed: the log service replaces them with ? (contract C9, section 4), and
    pgaudit.log_parameter stays off.
  - Each guide ends with the log_line_prefix and the shipper config the log service expects (C9, section 1).
Table names come from the client's own scan and are checked and quoted; nothing else is put into the SQL.
"""
from __future__ import annotations

import re

KINDS = ("postgres", "supabase", "mariadb", "percona", "mysql")
TITLES = {"postgres": "PostgreSQL with pgAudit", "supabase": "Supabase with pgAudit",
          "mariadb": "MariaDB / MySQL with the MariaDB audit plugin", "percona": "Percona Server for MySQL 8.0 audit log",
          "mysql": "MySQL Community (no audit plugin)"}
FOR_DB = {"postgres": ["postgres"], "supabase": ["supabase"], "mysql": ["mariadb", "percona", "mysql"]}
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$ .\-]{0,62}$")
ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
AUDITOR = "nigrani_auditor"
READER = "nigrani_reader"
MAX_TABLES = 200
PREFIX = "%m [%p] %q%u@%d "


class GuideError(ValueError):
    pass


def _tables(tables) -> list[tuple[str, str]]:
    """[(schema, table)], checked; a name without a schema is in public."""
    out = []
    for t in tables or []:
        t = str(t).strip()
        if not NAME.match(t) or '"' in t or "`" in t or ".." in t:
            raise GuideError(f"not a table name: {t[:70]!r}")
        s, _, n = t.rpartition(".")
        out.append((s or "public", n))
    out = list(dict.fromkeys(out))
    if len(out) > MAX_TABLES:
        raise GuideError(f"at most {MAX_TABLES} tables")
    return out


def _pg(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _role(name, what):
    if not ROLE.match(name or ""):
        raise GuideError(f"{what} must be a plain role name (lower-case letters, digits, _)")
    return name


def guide(kind: str, tables: list, reader: str = READER, app_roles: list | None = None) -> dict:
    if kind not in KINDS:
        raise GuideError(f"kind must be one of {', '.join(KINDS)}")
    reader = _role(reader, "the reader login")
    tabs = _tables(tables)
    if kind in ("postgres", "supabase") and not tabs:
        raise GuideError("no personal-data tables to audit yet: mark them on the Scan review step first")
    out = {"postgres": _postgres, "supabase": _supabase, "mariadb": _mariadb, "percona": _percona, "mysql": _mysql}[kind](
        tabs, reader, [_role(r, "an app login") for r in (app_roles or [])])
    return {"kind": kind, "title": TITLES[kind], "tables": [f"{s}.{n}" for s, n in tabs], **out}


def guides_for(db_kind: str) -> list[dict]:
    """The guides that fit a database kind (the wizard's choice list)."""
    return [{"kind": k, "title": TITLES[k]} for k in FOR_DB.get(db_kind, KINDS)]


def _grants(tabs, to) -> str:
    return "\n".join(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_pg(s)}.{_pg(n)} TO {_pg(to)};" for s, n in tabs)


def _revokes(tabs, frm) -> str:
    return "\n".join(f"REVOKE ALL ON {_pg(s)}.{_pg(n)} FROM {_pg(frm)};" for s, n in tabs)


# ---------------------------------------------------------------- PostgreSQL
def _postgres(tabs, reader, _apps):
    first = f"{_pg(tabs[0][0])}.{_pg(tabs[0][1])}"
    return {
        "fits": "PostgreSQL 12 or later that you run yourself, where you can edit postgresql.conf and install packages. "
                "On Amazon RDS / Aurora the same settings go in the DB parameter group, and the auditor role must be named rds_pgaudit.",
        "steps": [
            {"title": "Install pgAudit", "lang": "shell",
             "text": "Install the package for your PostgreSQL version (the example is PostgreSQL 16 on Debian or Ubuntu).",
             "code": "sudo apt-get install postgresql-16-pgaudit"},
            {"title": "Turn on pgAudit and the server log, then restart PostgreSQL", "lang": "ini",
             "text": "In postgresql.conf. Add pgaudit to shared_preload_libraries if it already lists other libraries. "
                     "This needs a restart; everything after it doesn't.",
             "code": "shared_preload_libraries = 'pgaudit'\nlogging_collector = on\n"
                     f"log_line_prefix = '{PREFIX}'     # time, process, user@database: the log service reads these\n"
                     "log_timezone = 'UTC'\nlog_connections = on                  # optional: sign-ins"},
            {"title": "Audit the personal-data tables (run as a superuser)", "lang": "sql",
             "text": f"An auditor role that can't sign in holds grants on exactly the {len(tabs)} tables that hold personal data, "
                     "so pgAudit records every read and change of them and nothing else. Schema changes and grants are recorded too. "
                     f"NigraniAI's own login ({reader}) is left out.",
             "code": "CREATE EXTENSION IF NOT EXISTS pgaudit;\n"
                     f"CREATE ROLE {_pg(AUDITOR)} NOLOGIN;\n"
                     f"{_grants(tabs, AUDITOR)}\n"
                     f"ALTER SYSTEM SET pgaudit.role = '{AUDITOR}';\n"
                     "ALTER SYSTEM SET pgaudit.log = 'ddl, role';\n"
                     "ALTER SYSTEM SET pgaudit.log_relation = on;\n"
                     "ALTER SYSTEM SET pgaudit.log_parameter = off;     -- statement values are never needed\n"
                     f"ALTER ROLE {_pg(reader)} SET pgaudit.role = '';      -- NigraniAI's own reads aren't activity\n"
                     "SELECT pg_reload_conf();"},
            {"title": "Send the log to NigraniAI", "lang": "shell",
             "text": "Run a log shipper on the database server with NigraniAI's ready-made config. It reads the PostgreSQL log "
                     "and posts it to the log service's /ingest?format=postgres_log with your API key.",
             "code": "NIGRANI_HOST=<your NigraniAI log service> NIGRANI_PORT=443 NIGRANI_TLS=On NIGRANI_KEY=<API key> \\\n"
                     "  fluent-bit -c log-service/shippers/fluent-bit/postgres.conf\n"
                     "# or Vector: log-service/shippers/vector/postgres.toml"},
        ],
        "check": {"text": "Sign in as your app's login (not the NigraniAI one), read one row, then look in the newest log file for "
                          "a line with AUDIT: OBJECT. Then press Check logs are arriving below.",
                  "code": f"SELECT 1 FROM {first} LIMIT 1;", "lang": "sql"},
        "undo": {"lang": "sql", "code": "ALTER SYSTEM RESET pgaudit.role;\nALTER SYSTEM RESET pgaudit.log;\n"
                                        "ALTER SYSTEM RESET pgaudit.log_relation;\nALTER SYSTEM RESET pgaudit.log_parameter;\n"
                                        f"ALTER ROLE {_pg(reader)} RESET pgaudit.role;\nSELECT pg_reload_conf();\n"
                                        f"{_revokes(tabs, AUDITOR)}\nDROP ROLE {_pg(AUDITOR)};"},
        "sends": "/ingest?format=postgres_log",
        "notes": ["New tables with personal data need the same GRANT to nigrani_auditor; the nightly re-scan lists them.",
                  "PostgreSQL 15 or later can write jsonlog instead (log_destination = 'jsonlog'); it is read the same way."],
    }


# ---------------------------------------------------------------- Supabase
def _supabase(tabs, reader, apps):
    logins = apps or ["authenticator", "postgres"]
    first = f"{_pg(tabs[0][0])}.{_pg(tabs[0][1])}"
    return {
        "fits": "Any Supabase project. Supabase allows pgAudit settings per role only (ALTER ROLE), so they are set on the "
                "logins your app and your team use: authenticator (the API, supabase-js) and postgres (the SQL editor). "
                f"{reader} gets none, so NigraniAI's own reads are left out.",
        "steps": [
            {"title": "Turn on the pgAudit extension", "lang": "sql",
             "text": "Database → Extensions → pgaudit, or in the SQL editor:",
             "code": "create extension if not exists pgaudit;"},
            {"title": "Audit the personal-data tables (SQL editor)", "lang": "sql",
             "text": f"An auditor role holds grants on exactly the {len(tabs)} tables that hold personal data; pgAudit then records "
                     "every read and change of them by the logins below. Schema changes and grants are recorded too.",
             "code": f"create role {_pg(AUDITOR)} noinherit;\n"
                     f"{_grants(tabs, AUDITOR)}\n"
                     + "\n".join(f"alter role {_pg(r)} set pgaudit.role to '{AUDITOR}';" for r in logins) + "\n"
                     + "\n".join(f"alter role {_pg(r)} set pgaudit.log to 'ddl, role';" for r in logins)},
            {"title": "Let the settings reach the API", "lang": "",
             "text": "Role settings apply to new database connections. The API keeps its connections open, so restart the "
                     "project once (Project Settings → General → Restart project) to apply them now.", "code": ""},
            {"title": "Let NigraniAI fetch the logs", "lang": "",
             "text": "Nothing to install: the log service fetches your project's Postgres logs every minute, pgAudit lines included. "
                     "Make a Supabase access token (Account → Access Tokens) that only has this project and Logs: read only, "
                     "and give it to your NigraniAI admin. It can't read or change your data.", "code": ""},
        ],
        "check": {"text": "Read one row through your app (or run this in the SQL editor), then in Logs → Postgres look for a line "
                          "starting with AUDIT. Then press Check logs are arriving below.",
                  "code": f"select 1 from {first} limit 1;", "lang": "sql"},
        "undo": {"lang": "sql", "code": "\n".join(f"alter role {_pg(r)} set pgaudit.role to '';\nalter role {_pg(r)} set pgaudit.log to 'none';" for r in logins)
                 + f"\n{_revokes(tabs, AUDITOR)}\ndrop role {_pg(AUDITOR)};"},
        "sends": "supabase_puller",
        "notes": ["New tables with personal data need the same grant to nigrani_auditor; the nightly re-scan lists them.",
                  "Supabase keeps logs for 1 day on the Free plan and 7 on Pro; the log service fetches them every minute.",
                  "Supabase doesn't support pgaudit.log_parameter, so statement values are never logged."],
    }


# ---------------------------------------------------------------- MySQL family
_EXCL = "server_audit_excl_users"


def _mariadb(tabs, reader, _apps):
    return {
        "fits": "MariaDB 10.x or 11.x that you run yourself. Amazon RDS for MariaDB and RDS for MySQL use the same plugin through "
                "the MARIADB_AUDIT_PLUGIN option group (set SERVER_AUDIT_EVENTS and SERVER_AUDIT_EXCL_USERS there); RDS keeps "
                "the file in its own logs, which the ready-made shippers don't read yet.",
        "steps": [
            {"title": "Turn on the audit plugin (run as an admin)", "lang": "sql",
             "text": "It records sign-ins, reads and changes (QUERY_DML) and schema changes (QUERY_DDL). The plugin can't pick "
                     f"tables, so it records statements on every table; NigraniAI's own login ({reader}) is left out.",
             "code": "INSTALL SONAME 'server_audit';\n"
                     "SET GLOBAL server_audit_events = 'CONNECT,QUERY_DML,QUERY_DDL';\n"
                     f"SET GLOBAL {_EXCL} = '{reader}';\n"
                     "SET GLOBAL server_audit_output_type = 'file';\n"
                     "SET GLOBAL server_audit_file_path = '/var/log/mysql/server_audit.log';\n"
                     "SET GLOBAL server_audit_file_rotate_size = 104857600;     -- 100 MB a file\n"
                     "SET GLOBAL server_audit_file_rotations = 9;\n"
                     "SET GLOBAL server_audit_logging = ON;"},
            {"title": "Keep it after a restart", "lang": "ini",
             "text": "SET GLOBAL lasts until the server restarts. Put the same settings in the server's config (my.cnf, [mariadb]):",
             "code": "[mariadb]\nplugin_load_add = server_audit\nserver_audit = FORCE_PLUS_PERMANENT\n"
                     "server_audit_events = CONNECT,QUERY_DML,QUERY_DDL\n"
                     f"{_EXCL} = {reader}\nserver_audit_output_type = file\n"
                     "server_audit_file_path = /var/log/mysql/server_audit.log\nserver_audit_file_rotate_size = 104857600\n"
                     "server_audit_file_rotations = 9\nserver_audit_logging = ON"},
            _mysql_ship("mysql_audit"),
        ],
        "check": {"text": "Sign in as your app's login, read one row, then look at the end of /var/log/mysql/server_audit.log "
                          "for a QUERY line. Then press Check logs are arriving below.",
                  "code": "SHOW GLOBAL STATUS LIKE 'server_audit%';", "lang": "sql"},
        "undo": {"lang": "sql", "code": "SET GLOBAL server_audit_logging = OFF;\n-- and remove the server_audit lines from my.cnf"},
        "sends": "/ingest?format=mysql_audit",
        "notes": ["The audit file writes the server's local time. If the server isn't on UTC, add &tz=+05:30 (or its offset) "
                  "to the audit URI in the shipper config.",
                  "Statements in the file may hold values (an email in a WHERE clause). The log service turns every value into ? "
                  "before it stores anything."] + _table_note(tabs),
    }


def _percona(tabs, reader, _apps):
    return {
        "fits": "Percona Server for MySQL 8.0. (Percona Server 8.4 replaced this plugin with the audit_log_filter component, "
                "and MySQL Enterprise has its own audit log: both write JSON that the log service reads, but these steps are for 8.0.)",
        "steps": [
            {"title": "Turn on the audit log, then restart MySQL", "lang": "ini",
             "text": f"In the server's config (my.cnf, [mysqld]). It records sign-ins and statements; NigraniAI's own login "
                     f"({reader}) is left out. The format can only be set at start, so this needs a restart.",
             "code": "[mysqld]\nplugin-load-add = audit_log.so\naudit_log_format = JSON\naudit_log_policy = ALL\n"
                     f"audit_log_exclude_accounts = '{reader}@%'\naudit_log_file = /var/log/mysql/audit.log\n"
                     "audit_log_rotate_on_size = 104857600\naudit_log_rotations = 9"},
            _mysql_ship("mysql_audit"),
        ],
        "check": {"text": "After the restart, sign in as your app's login, read one row, and look at the end of "
                          "/var/log/mysql/audit.log. Then press Check logs are arriving below.",
                  "code": "SHOW PLUGINS;   -- audit_log should be ACTIVE", "lang": "sql"},
        "undo": {"lang": "ini", "code": "# remove the audit_log lines from my.cnf and restart MySQL"},
        "sends": "/ingest?format=mysql_audit",
        "notes": ["The audit file writes the server's local time. If the server isn't on UTC, add &tz=+05:30 (or its offset) "
                  "to the audit URI in the shipper config."] + _table_note(tabs),
    }


def _mysql(tabs, reader, _apps):
    return {
        "fits": "MySQL Community Server 8.x. It has no audit plugin, so NigraniAI can't see which table a login read. The slow "
                "query log and the error log still show slow statements, errors and failed sign-ins. The Data map's 'who reads "
                "each table' and the checks that need database activity stay off, and the pages say why.",
        "steps": [
            {"title": "Turn on the slow query log (run as an admin)", "lang": "sql",
             "text": "Statements slower than 1 second are recorded.",
             "code": "SET GLOBAL slow_query_log_file = '/var/log/mysql/slow.log';\nSET GLOBAL long_query_time = 1;\n"
                     "SET GLOBAL slow_query_log = ON;\nSET GLOBAL log_error_verbosity = 3;   -- failed sign-ins in the error log"},
            {"title": "Keep it after a restart", "lang": "ini", "text": "In my.cnf, [mysqld]:",
             "code": "[mysqld]\nslow_query_log = 1\nslow_query_log_file = /var/log/mysql/slow.log\nlong_query_time = 1\n"
                     "log_error_verbosity = 3"},
            _mysql_ship("mysql_log"),
        ],
        "check": {"text": "Then press Check logs are arriving below.", "code": "SHOW VARIABLES LIKE 'slow_query_log%';", "lang": "sql"},
        "undo": {"lang": "sql", "code": "SET GLOBAL slow_query_log = OFF;"},
        "sends": "/ingest?format=mysql_log",
        "notes": ["For full database activity, MariaDB or Percona Server (drop-in replacements for MySQL) include an audit plugin."],
    }


def _mysql_ship(fmt):
    return {"title": "Send the log to NigraniAI", "lang": "shell",
            "text": f"Run a log shipper on the database server with NigraniAI's ready-made config. It reads the files and posts "
                    f"them to the log service's /ingest?format={fmt} with your API key.",
            "code": "NIGRANI_HOST=<your NigraniAI log service> NIGRANI_PORT=443 NIGRANI_TLS=On NIGRANI_KEY=<API key> \\\n"
                    "  fluent-bit -c log-service/shippers/fluent-bit/mysql.conf\n# or Vector: log-service/shippers/vector/mysql.toml"}


def _table_note(tabs):
    if not tabs:
        return []
    names = ", ".join(n for _, n in tabs[:8]) + ("…" if len(tabs) > 8 else "")
    return [f"NigraniAI's pages pick out the statements on your personal-data tables ({names}); the rest still count "
            "for the breach checks."]
