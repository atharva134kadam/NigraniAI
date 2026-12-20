"""Copy a client's existing logs from Supabase (guardrail.activity_logs) into ClickHouse. READ-ONLY on Supabase.

Used when a client moves to the ClickHouse log store: its history comes along with the same ids (so
Supabase-side compliance flags, keyed by log id, still match), and with --follow it keeps copying new rows
until the client's apps send to the log service directly.

Usage (from log-service/):
  python tools/import_supabase.py --env ../../complaince_dashboard/.env --client shopsmart            # once
  python tools/import_supabase.py --env ../../complaince_dashboard/.env --client shopsmart --follow   # keep copying

Rows already in ClickHouse are skipped, so it can be stopped and run again at any time. Progress is kept in
data/import-<client>.json.
"""
import argparse
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent
PAGE = 1000


def load_env(path):
    env = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class ClickHouse:
    def __init__(self, url, user, password):
        self.url, self.h = url.rstrip("/"), {"X-ClickHouse-User": user, "X-ClickHouse-Key": password}

    def run(self, sql, body=None, **params):
        q = {"param_" + k: v for k, v in params.items()}
        if body is not None:
            q["query"] = sql
        req = urllib.request.Request(f"{self.url}/?{urllib.parse.urlencode(q)}", data=(body if body is not None else sql).encode("utf-8"), headers=self.h)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            sys.exit(f"ClickHouse: HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:400]}")
        except urllib.error.URLError as e:
            sys.exit(f"cannot reach ClickHouse at {self.url}: {e.reason} (docker compose up -d?)")


def fetch(sb_url, key, schema, after):
    """The next page of rows ingested after `after` (ingested_at, id), oldest first."""
    q = [("select", "*"), ("order", "ingested_at.asc,id.asc"), ("limit", str(PAGE))]
    if after:
        at, rid = after
        q.append(("or", f'(ingested_at.gt."{at}",and(ingested_at.eq."{at}",id.gt."{rid}"))'))
    req = urllib.request.Request(f"{sb_url}/rest/v1/activity_logs?{urllib.parse.urlencode(q)}", headers={
        "apikey": key, "Authorization": f"Bearer {key}", "Accept-Profile": schema})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def copy(rows, client, ch):
    ids = [r["id"] for r in rows]
    have = set(ch.run("SELECT id FROM nigrani.activity_logs WHERE client_id = {c:String} AND id IN {ids:Array(String)} FORMAT TabSeparated",
                      c=client, ids="[" + ",".join("'" + i.replace("\\", "\\\\").replace("'", "\\'") + "'" for i in ids) + "]").split())
    lines = []
    for r in rows:
        if r["id"] in have:
            continue
        row = {"client_id": client, **r, "details": json.dumps(r.get("details") or {}, ensure_ascii=False)}
        row["source"] = "import"                     # contract C9: copied from NigraniAI's shared Supabase tables
        row["risk_indicators"] = row.get("risk_indicators") or []
        row["masked_pii_types"] = row.get("masked_pii_types") or []
        lines.append(json.dumps(row, ensure_ascii=False))
    if lines:
        ch.run("INSERT INTO nigrani.activity_logs SETTINGS date_time_input_format='best_effort', input_format_skip_unknown_fields=1, "
               "input_format_null_as_default=1 FORMAT JSONEachRow", body="\n".join(lines) + "\n")
    return len(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", required=True, help="dashboard .env with SUPABASE_URL and SUPABASE_SERVICE_KEY")
    ap.add_argument("--client", required=True, help="client_id in ClickHouse, e.g. shopsmart")
    ap.add_argument("--follow", action="store_true", help="keep copying new rows every 5 seconds")
    ap.add_argument("--clickhouse", default=os.environ.get("NIGRANI_CLICKHOUSE_URL", "http://localhost:8123"))
    args = ap.parse_args()
    env = load_env(args.env)
    sb_url, key = env.get("SUPABASE_URL", "").rstrip("/"), env.get("SUPABASE_SERVICE_KEY", "")
    if not sb_url or not key:
        sys.exit("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in " + args.env)
    ch = ClickHouse(args.clickhouse, os.environ.get("NIGRANI_CLICKHOUSE_USER", env.get("CLICKHOUSE_USER", "nigrani")),
                    os.environ.get("NIGRANI_CLICKHOUSE_PASSWORD", env.get("CLICKHOUSE_PASSWORD", "nigrani-local")))
    state_file = HERE / "data" / f"import-{args.client}.json"
    state_file.parent.mkdir(exist_ok=True)
    after = tuple(json.loads(state_file.read_text())["after"]) if state_file.exists() else None
    copied = seen = 0
    started = time.time()
    while True:
        try:
            rows = fetch(sb_url, key, env.get("SUPABASE_DB_SCHEMA", "guardrail"), after)
        except (urllib.error.URLError, TimeoutError) as e:
            print(f"  Supabase not answering ({e}); retrying in 5 s", file=sys.stderr)
            time.sleep(5)
            continue
        if rows:
            copied += copy(rows, args.client, ch)
            seen += len(rows)
            after = (rows[-1]["ingested_at"], rows[-1]["id"])
            state_file.write_text(json.dumps({"after": after}), encoding="utf-8")
            print(f"  {seen} read, {copied} copied (up to {after[0]})", file=sys.stderr)
        if len(rows) < PAGE:
            if not args.follow:
                break
            time.sleep(5)
    print(f"done: {seen} rows read from Supabase, {copied} new in ClickHouse, in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
