"""The dashboard's side of the log service's admin API (log-service/src/main/java/ai/nigrani/logs/AdminApi.java).

When a client sends its logs to the NigraniAI log service, the setup wizard registers it there on Activate: the
client's log mapping goes in, the client's API key comes back once and is shown to the admin, and logs are
accepted at once. Edit setup sends mapping changes the same way.

Settings (dashboard .env, server side only; never sent to the browser):
    NIGRANI_LOG_SERVICE_ADMIN_URL    the admin API, e.g. http://127.0.0.1:8096 (same server; never public)
    NIGRANI_LOG_SERVICE_ADMIN_TOKEN  the log service's NIGRANI_ADMIN_TOKEN
    NIGRANI_LOG_SERVICE_INGEST_URL   the address the client's apps send to, shown in the wizard,
                                     e.g. https://logs.example.com/ingest (default http://localhost:8095/ingest)
Without the first two, nothing here is used and the wizard shows the manual steps (keygen) as before.

The key in a reply is passed straight to the admin's browser and kept nowhere: not in the draft, versions, audit
trail or this service's log. Only its last 4 characters ("key_hint") are kept.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 10
CLIENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
DEFAULT_INGEST = "http://localhost:8095/ingest"


class LogServiceError(Exception):
    """The log service refused or couldn't be reached. str() is safe to show; status is its HTTP status or 0."""

    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def settings():
    url = (os.getenv("NIGRANI_LOG_SERVICE_ADMIN_URL") or "").strip().rstrip("/")
    token = (os.getenv("NIGRANI_LOG_SERVICE_ADMIN_TOKEN") or "").strip()
    ingest = (os.getenv("NIGRANI_LOG_SERVICE_INGEST_URL") or "").strip() or DEFAULT_INGEST
    return {"url": url, "token": token, "ingest_url": ingest}


def enabled():
    s = settings()
    return bool(s["url"] and s["token"])


def problems():
    """Why the settings can't be used (empty when they can, or when they aren't set at all)."""
    s, out = settings(), []
    if not (s["url"] or s["token"]):
        return out
    if not s["url"]:
        out.append("NIGRANI_LOG_SERVICE_ADMIN_URL is not set")
    elif not re.match(r"^https?://[^/\s]+$", s["url"]):
        out.append("NIGRANI_LOG_SERVICE_ADMIN_URL must be like http://127.0.0.1:8096 (no path)")
    if not s["token"]:
        out.append("NIGRANI_LOG_SERVICE_ADMIN_TOKEN is not set")
    elif len(s["token"]) < 32:
        out.append("NIGRANI_LOG_SERVICE_ADMIN_TOKEN is shorter than 32 characters")
    if not re.match(r"^https?://\S+$", s["ingest_url"]):
        out.append("NIGRANI_LOG_SERVICE_INGEST_URL must be a web address")
    return out


def _call(method, path, body=None):
    s = settings()
    if not enabled():
        raise LogServiceError("the log service's admin API is not set up for this copy of NigraniAI")
    bad = problems()
    if bad:
        raise LogServiceError("; ".join(bad))
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(s["url"] + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {s['token']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read() or b"{}").get("error") or e.reason
        except (ValueError, AttributeError):
            msg = e.reason
        if e.code == 401:
            msg = "the log service refused the admin token (check NIGRANI_LOG_SERVICE_ADMIN_TOKEN)"
        raise LogServiceError(f"log service: {msg}", e.code) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise LogServiceError(f"the log service can't be reached at {s['url']} ({reason}); is it running with NIGRANI_ADMIN_TOKEN set?") from None


def _path(client_id, tail=""):
    if not CLIENT_ID.match(client_id or ""):
        raise LogServiceError(f"'{client_id}' is not a client id the log service accepts")
    return "/admin/clients/" + urllib.parse.quote(client_id) + tail


_KEEP = object()


def register(client_id, mapping, rate=None, supabase=_KEEP):
    """Add the client with its mapping, or update the mapping of one that exists.
    supabase: where the log service fetches the client's own Supabase logs ({project_ref, logs, every_seconds,
    backfill_hours}), None to stop fetching them, or left out to keep what it has.
    Returns {client_id, created, key_hint, key?}: key only when the client is new."""
    body = {"mapping": {"config_version": 1, **{k: v for k, v in (mapping or {}).items() if k != "config_version"}}}
    if rate is not None:
        body["rate_limit_per_sec"] = int(rate)
    if supabase is not _KEEP:
        body["supabase"] = supabase
    return _call("PUT", _path(client_id), body)[1]


def token_env(client_id):
    """The name the log service looks for a client's Supabase access token under: an environment variable, or a
    file of that name in its secrets folder (config/secrets/ next to clients.json)."""
    return "NIGRANI_SUPABASE_TOKEN_" + str(client_id).upper().replace("-", "_")


def new_key(client_id):
    """A new key (returned once); the old one stops working."""
    return _call("POST", _path(client_id, "/key"))[1]


def set_enabled(client_id, on):
    return _call("POST", _path(client_id, "/enable" if on else "/disable"))[1]


def status(client_id):
    """The client's facts and line counts, or None when the log service doesn't know it."""
    try:
        return _call("GET", _path(client_id, "/status"))[1]
    except LogServiceError as e:
        if e.status == 404:
            return None
        raise


def key_reply(result):
    """What the wizard shows once: the key, how it ends, and where to send."""
    return {"key": result.get("key"), "key_hint": result.get("key_hint"), "ingest_url": settings()["ingest_url"]}
