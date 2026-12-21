"""Connector factory: build a read-only connector from env or settings.

from_env(prefix="SHOP_") reads <prefix>DB_KIND (supabase | postgres | mysql)
plus the dialect-specific settings. Supabase: <prefix>DB_URL (a read-only database login, recommended) or,
as before, <prefix>SUPABASE_URL / <prefix>SUPABASE_SERVICE_KEY (the API), so today's .env keeps working.

from_settings(dict) builds the same from a dict (Member 1's wizard backend).
"""

import os
from .base import Connector, ConnectorError, NotReadOnly, validate_where, validate_ident

try:
    from .supabase import SupabaseConnector
except Exception:  # pragma: no cover - imported only when needed
    SupabaseConnector = None

try:
    from .postgres import PostgresConnector
except Exception:  # pragma: no cover
    PostgresConnector = None

try:
    from .supabase_db import SupabaseDBConnector
except Exception:  # pragma: no cover
    SupabaseDBConnector = None

try:
    from .mysql import MySQLConnector
except Exception:  # pragma: no cover
    MySQLConnector = None

_DRIVERS = {
    "supabase": SupabaseConnector,
    "postgres": PostgresConnector,
    "mysql": MySQLConnector,
}


def _missing_driver(kind: str) -> ConnectorError:
    return ConnectorError(
        f"Driver for '{kind}' not installed. "
        f"Run: pip install -r dashboard/requirements.txt"
    )


def _load_env_file() -> dict:
    """Parse the dashboard's .env file (the folder above connectors/) into a dict."""
    env = {}
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return env



def _resolve_kind(value):
    """Validate DB_KIND and return its connector class."""
    if not isinstance(value, str) or not value.strip():
        raise ConnectorError(
            "DB_KIND must be supabase, postgres or mysql."
        )

    kind = value.strip().lower()

    if kind not in _DRIVERS:
        raise ConnectorError(
            f"Unknown DB_KIND: {kind!r}. "
            "Use supabase, postgres or mysql."
        )

    cls = _DRIVERS[kind]

    if cls is None:
        raise _missing_driver(kind)

    return kind, cls


def _required_setting(settings, key):
    """Read a required setting with a clear error."""
    value = settings.get(key)

    if not isinstance(value, str) or not value.strip():
        raise ConnectorError(f"Missing required setting: {key}")

    return value.strip()


def from_env(prefix: str = "SHOP_") -> Connector:
    """Build a connector from environment variables (falling back to the .env file).
    The process environment is not changed."""
    env = _load_env_file()
    env.update(os.environ)

    kind, cls = _resolve_kind(
        env.get(f"{prefix}DB_KIND") or "supabase"
    )

    if kind == "supabase" and (env.get(f"{prefix}DB_URL") or "").strip():
        return _supabase_db(env[f"{prefix}DB_URL"].strip())

    if kind == "supabase":
        url = _required_setting(env, f"{prefix}SUPABASE_URL")
        key = _required_setting(env, f"{prefix}SUPABASE_SERVICE_KEY")

        return cls(url=url, service_key=key)

    db_url = _required_setting(env, f"{prefix}DB_URL")

    return cls(db_url=db_url)


def from_settings(settings: dict) -> Connector:
    """Build a connector from a settings dictionary."""
    if not isinstance(settings, dict):
        raise ConnectorError("Settings must be a dictionary.")

    kind, cls = _resolve_kind(
        settings.get("DB_KIND", "supabase")
    )

    if kind == "supabase" and str(settings.get("DB_URL") or "").strip():
        return _supabase_db(str(settings["DB_URL"]).strip())

    if kind == "supabase":
        url = _required_setting(settings, "SUPABASE_URL")
        key = _required_setting(settings, "SUPABASE_SERVICE_KEY")

        return cls(url=url, service_key=key)

    db_url = _required_setting(settings, "DB_URL")

    return cls(db_url=db_url)


def _supabase_db(db_url: str) -> Connector:
    """Supabase through its database with a read-only login (connectors/supabase_db.py)."""
    if SupabaseDBConnector is None:
        raise _missing_driver("postgres")
    return SupabaseDBConnector(db_url=db_url)
