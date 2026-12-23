"""End-to-end test: the setup wizard connects a new client's logging by itself (plan L1-L6).

It starts, in a temporary folder, everything a real install has and walks the whole path:

  1. the log service (receiver + writer + Supabase pullers + admin API), on free ports;
  2. a stand-in for Supabase's log API (so no real Supabase project or token is needed);
  3. a copy of the dashboard in setup mode, connected to the log service's admin API.

Then: save a wizard draft -> Activate (the client is registered, its key shown once) -> lines sent with the key
reach ClickHouse, masked, and the dashboard counts them -> the Supabase token is put on the log service's
server and the project's logs are fetched -> new key / off / on -> the log service restarts and remembers
everything -> Edit setup changes the log settings -> rollback brings them back.

Afterwards it removes what it made: its rows in ClickHouse, the processes, the temporary folder (--keep to
keep the folder for a look). Nothing outside the temporary folder is changed, and the shop database is never
read: the database settings are placeholders.

Needs:
  - Kafka and ClickHouse running:  cd log-service && docker compose up -d
  - the log service built:          cd log-service && mvn -q -DskipTests package
  - the dashboard's Python with requirements.txt installed
  - a dashboard .env with SUPABASE_URL and GUARDRAIL_ANON_KEY (for signing in), and the root user's login:

  NIGRANI_EMAIL=... NIGRANI_PASSWORD=... python dashboard/tests/e2e/wizard_logs_e2e.py --env dashboard/.env

Settings: CLICKHOUSE_URL (default http://localhost:8123), CLICKHOUSE_USER (nigrani), CLICKHOUSE_PASSWORD
(nigrani-local), NIGRANI_KAFKA (localhost:9092).
"""

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
JAR = REPO / "log-service" / "target" / "log-service.jar"
CH_URL = os.getenv("CLICKHOUSE_URL", "http://localhost:8123").rstrip("/")
CH_AUTH = (os.getenv("CLICKHOUSE_USER", "nigrani"), os.getenv("CLICKHOUSE_PASSWORD", "nigrani-local"))
SB_TOKEN = "sbp_e2e_" + secrets.token_hex(16)            # the stand-in Supabase API accepts only this
EMAIL_IN_LOGS = "asha.verma.e2e@rediffmail.com"          # must never be stored as it is (example.com is left alone on purpose)

results = []


def say(text):
    """print that never stops the run: a closed pipe (| head) must not skip the cleanup."""
    try:
        print(text, flush=True)
    except (BrokenPipeError, OSError):
        pass


def check(name, cond, extra=""):
    results.append(bool(cond))
    say(f"{'ok  ' if cond else 'FAIL'} {name}{' - ' + str(extra) if extra and not cond else ''}")
    return bool(cond)


def wait(fn, seconds, every=1.0):
    """Call fn until it returns something truthy or the time is up; returns the last value."""
    end = time.time() + seconds
    while True:
        try:
            v = fn()
        except Exception:                                 # noqa: BLE001 - a service still starting
            v = None
        if v or time.time() > end:
            return v
        time.sleep(every)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(method, url, body=None, headers=None, raw=None, timeout=30):
    """(status, parsed JSON or text). Never raises on HTTP errors."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode()
            status = r.status
    except urllib.error.HTTPError as e:
        text, status = e.read().decode(), e.code
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


def clickhouse(sql):
    req = urllib.request.Request(CH_URL + "/", data=sql.encode(), method="POST")
    req.add_header("Authorization", "Basic " + __import__("base64").b64encode(":".join(CH_AUTH).encode()).decode())
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode().strip()


def read_env(path):
    env = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


# ---------------------------------------------------------------- stand-in for Supabase's log API
class FakeSupabase(BaseHTTPRequestHandler):
    """GET /v1/projects/{ref}/analytics/endpoints/logs?sql=...: one auth line per fetch window, for the right token."""
    calls = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        good = self.headers.get("Authorization") == "Bearer " + SB_TOKEN
        FakeSupabase.calls.append((u.path, good))
        if not good:
            return self._send(401, {"message": "invalid token"})
        sql = q.get("sql", [""])[0]
        rows = []
        if "auth_logs" in sql:
            us = int(time.time() * 1e6) - 3_000_000
            rows = [{"id": f"e2e-auth-{us // 60_000_000}", "timestamp": us, "level": "info", "msg": "Login",
                     "path": "/token", "method": "POST", "status": 200, "event_message": f"login for {EMAIL_IN_LOGS}"}]
        self._send(200, {"result": rows})

    def _send(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


# ---------------------------------------------------------------- the processes
class Proc:
    def __init__(self, name, cmd, cwd, env, logfile):
        self.name, self.cmd, self.cwd, self.env, self.logfile = name, cmd, cwd, env, logfile
        self.p = None

    def start(self):
        self.p = subprocess.Popen(self.cmd, cwd=self.cwd, env=self.env, stdout=open(self.logfile, "ab"),
                                  stderr=subprocess.STDOUT, start_new_session=True)
        return self

    def stop(self):
        if self.p and self.p.poll() is None:
            os.killpg(self.p.pid, signal.SIGTERM)
            try:
                self.p.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.p.pid, signal.SIGKILL)
        self.p = None

    def tail(self, n=25):
        try:
            return "\n".join(Path(self.logfile).read_text(errors="replace").splitlines()[-n:])
        except OSError:
            return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--env", default=str(REPO / "dashboard" / ".env"), help="a dashboard .env (sign-in settings)")
    ap.add_argument("--python", default=sys.executable, help="the Python that runs the dashboard")
    ap.add_argument("--keep", action="store_true", help="keep the temporary folder")
    a = ap.parse_args()

    email, password = os.getenv("NIGRANI_EMAIL"), os.getenv("NIGRANI_PASSWORD")
    if not (email and password):
        sys.exit("set NIGRANI_EMAIL and NIGRANI_PASSWORD (the root user)")
    if not JAR.is_file():
        sys.exit(f"build the log service first: cd log-service && mvn -q -DskipTests package ({JAR} is missing)")
    envfile = read_env(a.env)
    for k in ("SUPABASE_URL", "GUARDRAIL_ANON_KEY"):
        if not envfile.get(k):
            sys.exit(f"{a.env} has no {k}")
    try:
        clickhouse("SELECT 1")
    except Exception as e:                                # noqa: BLE001
        sys.exit(f"ClickHouse isn't reachable at {CH_URL} ({e}): cd log-service && docker compose up -d")

    tmp = Path(tempfile.mkdtemp(prefix="nigrani-e2e-"))
    tag = secrets.token_hex(3)
    cid = f"e2e-shop-{tag}"
    say(f"client {cid}; temporary folder {tmp}")
    def stop_now(signum, _frame):                         # Ctrl-C, kill: still clean up
        raise SystemExit(f"stopped by signal {signum}")
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, stop_now)
    procs = []
    fake = ThreadingHTTPServer(("127.0.0.1", free_port()), FakeSupabase)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    try:
        run(a, tmp, cid, tag, fake, procs, envfile, email, password)
    finally:
        for p in procs:
            p.stop()
        fake.shutdown()
        try:
            clickhouse(f"ALTER TABLE nigrani.activity_logs DELETE WHERE client_id = '{cid}' SETTINGS mutations_sync = 2")
            left = clickhouse(f"SELECT count() FROM nigrani.activity_logs WHERE client_id = '{cid}'")
            say(f"cleanup: {cid}'s rows removed from ClickHouse ({left} left)")
        except Exception as e:                            # noqa: BLE001
            say(f"cleanup: could not remove {cid}'s rows from ClickHouse: {e}")
        if a.keep:
            say(f"kept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    failed = results.count(False)
    say(f"\n{len(results) - failed} of {len(results)} checks passed" + (f", {failed} FAILED" if failed else ""))
    sys.exit(1 if failed else 0)


def run(a, tmp, cid, tag, fake, procs, envfile, email, password):
    # ---- the log service
    cfg, state = tmp / "log-service" / "config", tmp / "log-service" / "state"
    cfg.mkdir(parents=True)
    state.mkdir()
    ingest_port, admin_port = free_port(), free_port()
    admin_token = secrets.token_urlsafe(36)
    ls_env = {**os.environ, "NIGRANI_CLIENTS": str(cfg / "clients.json"), "NIGRANI_STATE_DIR": str(state),
              "NIGRANI_PORT": str(ingest_port), "NIGRANI_ADMIN_PORT": str(admin_port), "NIGRANI_ADMIN_TOKEN": admin_token,
              "NIGRANI_SUPABASE_API": f"http://127.0.0.1:{fake.server_port}", "NIGRANI_CLIENTS_CHECK_SECONDS": "2",
              "NIGRANI_ARCHIVE": "off",                   # never archive the shared ClickHouse from a test
              "NIGRANI_CLICKHOUSE_URL": CH_URL, "NIGRANI_CLICKHOUSE_USER": CH_AUTH[0], "NIGRANI_CLICKHOUSE_PASSWORD": CH_AUTH[1]}
    logsvc = Proc("log service", ["java", "-jar", str(JAR), "all"], REPO / "log-service", ls_env, tmp / "log-service.log")
    procs.append(logsvc.start())
    ingest = f"http://127.0.0.1:{ingest_port}/ingest"
    admin = f"http://127.0.0.1:{admin_port}/admin/clients"
    A = {"Authorization": "Bearer " + admin_token}
    if not check("log service starts with no clients", wait(lambda: http("GET", admin, headers=A)[0] == 200, 90), logsvc.tail()):
        return

    # ---- the dashboard, in setup mode, as a fresh copy
    dash = tmp / "dashboard"
    shutil.copytree(REPO / "dashboard", dash, ignore=shutil.ignore_patterns(
        "data", ".pii-venv", ".venv", "__pycache__", "node_modules", "out", ".env", "target.env"))
    shutil.copytree(REPO / "templates", tmp / "templates")
    (tmp / "clients").mkdir()
    shutil.copy(a.env, dash / ".env")
    dash_port = free_port()
    d_env = {**os.environ, "NIGRANI_CLIENT_DIR": f"../clients/{cid}", "CONSENT_PORT": str(dash_port),
             "CONSENT_ALLOWED_ORIGINS": "http://localhost:1", "NIGRANI_LOG_SERVICE_ADMIN_URL": f"http://127.0.0.1:{admin_port}",
             "NIGRANI_LOG_SERVICE_ADMIN_TOKEN": admin_token, "NIGRANI_LOG_SERVICE_INGEST_URL": ingest,
             "LOG_STORE": "clickhouse", "CLICKHOUSE_URL": CH_URL, "CLICKHOUSE_USER": CH_AUTH[0], "CLICKHOUSE_PASSWORD": CH_AUTH[1],
             "NIGRANI_SETUP_WRITES_ENV": ""}
    dashboard = Proc("dashboard", [a.python, "server.py"], dash / "consent_service", d_env, tmp / "dashboard.log")
    procs.append(dashboard.start())
    api = f"http://127.0.0.1:{dash_port}/api"
    if not check("dashboard starts in setup mode", wait(lambda: http("GET", api + "/health")[0] == 200, 60), dashboard.tail()):
        return
    st, tok = http("POST", envfile["SUPABASE_URL"].rstrip("/") + "/auth/v1/token?grant_type=password",
                   {"email": email, "password": password}, {"apikey": envfile["GUARDRAIL_ANON_KEY"]})
    if not check("root user signs in", st == 200 and tok.get("access_token"), st):
        return
    U = {"Authorization": "Bearer " + tok["access_token"]}

    # ---- the wizard: a draft, then Activate
    draft = {
        "step": 10,
        "client": {"name": f"E2E Shop {tag}", "template": "healthcare", "principal_label": {"singular": "Patient", "plural": "Patients"},
                   "database": {"kind": "postgres", "env_prefix": "E2E_"},
                   "logs": {"source": "log_service", "supabase": {"project_ref": f"e2eproject{tag}0000", "logs": ["auth"], "every_seconds": 15}}},
        "entity_map": {
            "principal": {"table": "patients", "id": "id", "name": "full_name", "email": "email", "phone": "mobile", "created_at": "created_at"},
            "linked": [{"table": "appointments", "via": "patient_id", "label": "Appointments", "on_erasure": "keep", "hold": "M1"}],
            "erasure": {"notice_version": "privacy_notice_version", "consented_at": "consented_at", "marketing_opt_in": "sms_reminders_opt_in",
                        "deletion_requested_at": "deletion_requested_at", "erased_at": "erased_at", "anonymised_name": "Erased patient"},
            "activity_signals": [{"table": "appointments", "via": "patient_id", "time": "created_at", "label": "Appointment"}]},
        "policy": {"purposes": []}, "retention": {"rules": []},
        "log_mapping": {"fields": {"ts": "logged_at", "msg": "message", "svc": "service"}, "level_map": {"notice": "INFO"},
                        "defaults": {"kind": "request"}},
    }
    st, r = http("PUT", api + "/setup/draft", draft, U)
    check("the draft is saved without problems", st == 200 and not r.get("problems"), r)
    st, act = http("POST", api + "/setup/activate", {}, U)
    ls = (act or {}).get("log_service") or {}
    if not check("Activate registers the client with the log service", st == 200 and ls.get("state") == "registered", act):
        say(dashboard.tail())
        return
    key = ls.get("key", "")
    check("its key is shown once, with the address to send to", key.startswith("nlk_") and ls.get("ingest_url") == ingest)
    sb = ls.get("supabase") or {}
    token_env = "NIGRANI_SUPABASE_TOKEN_" + cid.upper().replace("-", "_")
    check("the reply says where the Supabase token goes", sb.get("token_env") == token_env, sb)
    on_disk = [p for p in tmp.rglob("*") if p.is_file() and p.suffix in (".json", ".log", ".env", "") and key in p.read_text(errors="ignore")]
    check("the key is kept in no file (only its hash)", not on_disk, on_disk)
    st, again = http("POST", api + "/setup/log-key", {"action": "connect"}, U)
    check("registering again keeps the key (none in the reply)", st == 200 and not again.get("key") and again.get("key_hint") == ls.get("key_hint"), again)

    # ---- logs sent with the key
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    lines = [{"ts": now, "svc": "web", "level": "notice", "msg": f"order placed by {EMAIL_IN_LOGS}", "event": "ORDER_PLACED"},
             {"ts": now, "svc": "web", "level": "warning", "msg": "slow checkout", "kind": "system"},
             {"ts": now, "svc": "api", "level": "info", "msg": "patient list opened", "event": "PATIENT_LIST_OPENED"}]
    body = "\n".join(json.dumps(x) for x in lines).encode()
    send = lambda k, b=body, q="": http("POST", ingest + q, headers={"Authorization": "Bearer " + k, "Content-Type": "application/x-ndjson"}, raw=b)[0]
    check("the wizard's test line is accepted", send(key, json.dumps(lines[1]).encode(), "?test=1") == 202)
    check("lines sent with the key are accepted", send(key) == 202)
    check("a wrong key is refused", send("nlk_" + "x" * 43) == 401)
    count = lambda: int(clickhouse(f"SELECT count() FROM nigrani.activity_logs WHERE client_id = '{cid}' AND source != 'test' AND service IN ('web','api')") or 0)
    check("the lines reach ClickHouse", wait(lambda: count() >= 3, 60), count())
    raw = clickhouse(f"SELECT count() FROM nigrani.activity_logs WHERE client_id = '{cid}' AND (position(message, '{EMAIL_IN_LOGS}') > 0 OR position(details, '{EMAIL_IN_LOGS}') > 0)")
    if not check("the email in a line is not stored as it is", raw == "0", raw):
        say(clickhouse(f"SELECT source, service, kind, message, details, pii_masked FROM nigrani.activity_logs WHERE client_id = '{cid}' AND (position(message, '{EMAIL_IN_LOGS}') > 0 OR position(details, '{EMAIL_IN_LOGS}') > 0) FORMAT Vertical"))
    levels = clickhouse(f"SELECT groupUniqArray(level) FROM nigrani.activity_logs WHERE client_id = '{cid}' AND service = 'web'")
    check("the client's own level names are mapped", "WARN" in levels and "INFO" in levels, levels)
    st, s = http("GET", api + "/setup/log-status", headers=U)
    svc = (s or {}).get("log_service") or {}
    check("the dashboard counts them (log-status)", st == 200 and svc.get("registered") and (svc.get("accepted") or 0) >= 3
          and (s.get("lines_24h") or 0) >= 3, s)

    # ---- the client's own Supabase logs
    pull = lambda: ((http("GET", f"{admin}/{cid}/status", headers=A)[1] or {}).get("supabase") or {}).get("puller") or {}
    check("before the token: Supabase logs wait for it", pull().get("token_set") is False, pull())
    secrets_dir = cfg / "secrets"
    secrets_dir.mkdir(mode=0o700)
    tf = secrets_dir / token_env
    tf.write_text(SB_TOKEN + "\n")
    tf.chmod(0o600)
    check("a token file is picked up without a restart (up to 30 s)", wait(lambda: pull().get("running"), 50, 2), pull())
    check("the project's logs are fetched with that token", wait(lambda: (pull().get("lines") or 0) >= 1, 40, 2), pull())
    check("Supabase was always asked with the right token", FakeSupabase.calls and all(g for _, g in FakeSupabase.calls), FakeSupabase.calls[-3:])
    check("its lines reach ClickHouse", wait(lambda: clickhouse(f"SELECT count() FROM nigrani.activity_logs WHERE client_id = '{cid}' AND service = 'supabase-auth'") not in ("", "0"), 60))
    st, s = http("GET", api + "/setup/log-status", headers=U)
    check("the dashboard shows the puller (never the token)", ((s or {}).get("log_service") or {}).get("supabase", {}).get("puller", {}).get("running")
          and SB_TOKEN not in json.dumps(s), s)
    leaks = [str(p) for p in tmp.rglob("*") if p.is_file() and p != tf and SB_TOKEN in p.read_text(errors="ignore")]
    check("the Supabase token is in no other file or log", not leaks, leaks)

    # ---- new key, off, on
    st, nk = http("POST", api + "/setup/log-key", {"action": "new_key"}, U)
    key2 = (nk or {}).get("key", "")
    check("a new key is made; the old one is refused", st == 200 and key2 and key2 != key and send(key) == 401 and send(key2) == 202, nk)
    http("POST", api + "/setup/log-key", {"action": "disable"}, U)
    check("switched off: its lines are refused", send(key2) == 401)
    http("POST", api + "/setup/log-key", {"action": "enable"}, U)
    check("switched on again: accepted", send(key2) == 202)

    # ---- the log service restarts and remembers
    logsvc.stop()
    logsvc.start()
    check("after a restart of the log service, the key still works", wait(lambda: send(key2) == 202, 90, 2), logsvc.tail())
    check("and the Supabase fetching resumes", wait(lambda: pull().get("running"), 60, 2), pull())

    # ---- Edit setup on the activated client, then rollback
    dashboard.stop()
    lines_env = {}
    for line in act.get("env_lines") or []:
        k, _, v = line.partition("=")
        if k and k != "NIGRANI_CLIENT_DIR":
            lines_env[k] = "postgresql://placeholder:placeholder@127.0.0.1:1/none" if v.startswith("<") else v
    dashboard.env = {**d_env, **lines_env}
    dashboard.start()
    check("the dashboard starts as the new client", wait(lambda: http("GET", api + "/health")[0] == 200, 60), dashboard.tail())
    st, state_ = http("GET", api + "/setup/state", headers=U)
    check("Edit setup shows the Supabase settings", st == 200 and (state_.get("client", {}).get("logs") or {}).get("supabase", {}).get("project_ref") == f"e2eproject{tag}0000", state_ and state_.get("client"))
    edit = {k: v for k, v in state_.items() if k not in ("mode", "edited", "discover", "version", "done")}
    edit["client"]["logs"] = {"source": "log_service"}                 # Supabase logs off
    edit["log_mapping"]["defaults"] = {"kind": "request", "service": "e2e-default"}
    st, r = http("PUT", api + "/setup/draft", edit, U)
    st, r = http("POST", api + "/setup/apply", {"note": "e2e: Supabase logs off, default service"}, U)
    check("the edit is applied", st == 200 and r.get("applied"), r)
    check("the log service got it: Supabase fetching stops", wait(lambda: (http("GET", f"{admin}/{cid}", headers=A)[1] or {}).get("supabase") is None and not pull(), 30, 1))
    mapping = json.loads((cfg / "mappings" / f"{cid}.json").read_text())
    check("and the new log mapping", mapping.get("defaults", {}).get("service") == "e2e-default", mapping.get("defaults"))
    check("the dashboard restarts after the edit", wait(lambda: http("GET", api + "/setup/versions", headers=U)[0] == 200, 60), dashboard.tail())
    time.sleep(2)
    st, r = http("POST", api + "/setup/rollback", {"version": 1}, U)
    check("rollback to version 1 is applied", st == 200, r)
    check("the log service got it: Supabase fetching is back", wait(lambda: pull().get("running"), 50, 2), pull())
    mapping = json.loads((cfg / "mappings" / f"{cid}.json").read_text())
    check("and the old log mapping", "service" not in mapping.get("defaults", {}), mapping.get("defaults"))
    check("the key never changed through the edits", send(key2) == 202)

    if not all(results):
        say("\n--- log service (last lines)\n" + logsvc.tail(40) + "\n--- dashboard (last lines)\n" + dashboard.tail(40))


if __name__ == "__main__":
    main()
