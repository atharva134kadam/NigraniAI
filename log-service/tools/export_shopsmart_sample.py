"""Export a sample of ShopSmart's real logs for testing the log service. READ-ONLY: nothing is written to Supabase.

Reads the newest rows of guardrail.activity_logs (where ShopSmart's logs already are) and writes two files:

  data/shopsmart-original.ndjson   the rows as stored today (what the pipeline must reproduce)
  data/shopsmart-sample.ndjson     the same lines in ShopSmart's own Spring Boot JSON log shape (ECS field
                                   names), which is what its services would send to POST /ingest

Usage (from log-service/):
  python tools/export_shopsmart_sample.py --env ../../complaince_dashboard/.env --rows 2000

The .env needs SUPABASE_URL and SUPABASE_SERVICE_KEY (and SUPABASE_DB_SCHEMA, default guardrail).
The files may hold personal data from the test shop, so data/ is git-ignored.
"""
import argparse
import json
import pathlib
import sys
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent


def load_env(path):
    env = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def fetch(url, key, schema, rows):
    out = []
    while len(out) < rows:
        n = min(1000, rows - len(out))
        q = urllib.parse.urlencode({"select": "*", "order": "logged_at.desc,id.desc", "limit": n, "offset": len(out)})
        req = urllib.request.Request(f"{url}/rest/v1/activity_logs?{q}", headers={
            "apikey": key, "Authorization": f"Bearer {key}", "Accept-Profile": schema})
        with urllib.request.urlopen(req, timeout=60) as r:
            page = json.load(r)
        out.extend(page)
        print(f"  read {len(out)} rows", file=sys.stderr)
        if len(page) < n:
            break
    return out


def to_spring(row):
    """One stored row, written the way a Spring Boot service with an ECS JSON encoder would log it."""
    http = {}
    if row.get("http_method"):
        http.setdefault("request", {})["method"] = row["http_method"]
    if row.get("http_status") is not None:
        http.setdefault("response", {})["status_code"] = row["http_status"]
    line = {
        "@timestamp": row["logged_at"],
        "log.level": (row.get("level") or "").lower(),
        "service.name": row.get("service"),
        "event.id": row.get("id"),
        "event.category": row.get("kind"),
        "event.action": row.get("event"),
        "event.severity": row.get("severity"),
        "event.duration_ms": row.get("duration_ms"),
        "trace.id": row.get("trace_id"),
        "http": http or None,
        "url.path": row.get("route"),
        "user.type": row.get("actor_type"),
        "user.ref": row.get("actor_ref"),
        "data.category": row.get("data_category"),
        "data.purpose": row.get("purpose"),
        "consent.status": row.get("consent_status"),
        "risk.indicators": row.get("risk_indicators") or None,
        "demo.flag": row.get("is_demo"),
        "demo.scenario": row.get("scenario"),
        "message": row.get("message"),
        "log.file": row.get("source_file"),
        "log.line": row.get("line_no"),
        "labels": row.get("details") or None,
    }
    return {k: v for k, v in line.items() if v is not None}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", required=True, help="path to the dashboard .env with SUPABASE_URL and SUPABASE_SERVICE_KEY")
    ap.add_argument("--rows", type=int, default=2000, help="how many of the newest rows (max 20000)")
    args = ap.parse_args()
    env = load_env(args.env)
    url, key = env.get("SUPABASE_URL", "").rstrip("/"), env.get("SUPABASE_SERVICE_KEY", "")
    if not url or not key:
        sys.exit("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in " + args.env)
    rows = fetch(url, key, env.get("SUPABASE_DB_SCHEMA", "guardrail"), max(1, min(args.rows, 20000)))
    rows.reverse()                                     # oldest first, as the services wrote them
    data = HERE / "data"
    data.mkdir(exist_ok=True)
    with open(data / "shopsmart-original.ndjson", "w", encoding="utf-8", newline="\n") as orig, \
            open(data / "shopsmart-sample.ndjson", "w", encoding="utf-8", newline="\n") as sample:
        for r in rows:
            orig.write(json.dumps(r, ensure_ascii=False) + "\n")
            sample.write(json.dumps(to_spring(r), ensure_ascii=False) + "\n")
    print(f"wrote {len(rows)} lines to {data / 'shopsmart-sample.ndjson'} (and shopsmart-original.ndjson)")


if __name__ == "__main__":
    main()
