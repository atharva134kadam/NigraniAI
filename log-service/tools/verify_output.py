"""Check what the writer produced against the original ShopSmart rows.

Usage (from log-service/):
  python tools/verify_output.py [--original data/shopsmart-original.ndjson] [--out data/out/shopsmart]

Checks: every original line arrived exactly once, no id is duplicated, the fields match the original
(message too, unless personal data was masked in it), and no unmasked email or phone number is left.
"""
import argparse
import collections
import datetime
import json
import pathlib
import re
import sys

COMPARE = ["service", "level", "kind", "event", "trace_id", "http_method", "route", "http_status", "duration_ms",
           "actor_type", "actor_ref", "data_category", "purpose", "consent_status", "severity", "is_demo",
           "scenario", "source_file", "line_no"]
EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
PHONE = re.compile(r"(?<![\w+])(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


def when(s):
    d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)     # ClickHouse prints UTC without a zone


def read_clickhouse(url, client):
    """All rows of one client, without FINAL, so a duplicate stored by mistake would be counted."""
    import os
    import urllib.parse
    import urllib.request
    cols = ", ".join(["id", "logged_at", "message", "details", "pii_masked"] + COMPARE)
    q = (f"SELECT {cols} FROM nigrani.activity_logs WHERE client_id = {{c:String}} "
         "FORMAT JSONEachRow SETTINGS output_format_json_quote_64bit_integers = 0")
    req = urllib.request.Request(f"{url}/?param_c={urllib.parse.quote(client)}", data=q.encode(), headers={
        "X-ClickHouse-User": os.environ.get("NIGRANI_CLICKHOUSE_USER", "nigrani"),
        "X-ClickHouse-Key": os.environ.get("NIGRANI_CLICKHOUSE_PASSWORD", "nigrani-local")})
    with urllib.request.urlopen(req, timeout=120) as r:
        rows = [json.loads(l) for l in r.read().decode("utf-8").splitlines() if l.strip()]
    for r in rows:
        r["details"] = json.loads(r["details"]) if r.get("details") else {}
        r.pop("client_id", None)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--original", default="data/shopsmart-original.ndjson")
    ap.add_argument("--out", default="data/out/shopsmart")
    ap.add_argument("--clickhouse", metavar="CLIENT_ID", help="read the rows from ClickHouse (this client) instead of --out files")
    ap.add_argument("--clickhouse-url", default="http://localhost:8123")
    args = ap.parse_args()

    originals = {}
    with open(args.original, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            originals[r["id"]] = r
    out, broken = [], 0
    if args.clickhouse:
        out = read_clickhouse(args.clickhouse_url, args.clickhouse)
        args.out = f"ClickHouse nigrani.activity_logs, client {args.clickhouse}"
    for p in [] if args.clickhouse else sorted(pathlib.Path(args.out).glob("activity-*.ndjson")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                broken += 1

    ids = collections.Counter(r["id"] for r in out)
    by_source = collections.defaultdict(list)
    for r in out:
        src = (r.get("details") or {}).get("event.id")
        if src:
            by_source[src].append(r)

    missing = [i for i in originals if i not in by_source]
    resent = {i: len(v) for i, v in by_source.items() if i in originals and len(v) > 1}
    mismatches, masked, leaks, truncated = collections.Counter(), 0, 0, 0
    for oid, rows in by_source.items():
        o = originals.get(oid)
        if not o:
            continue
        r = rows[0]
        if when(r["logged_at"]) != when(o["logged_at"]):
            mismatches["logged_at"] += 1
        for k in COMPARE:
            if r.get(k) != o.get(k):
                mismatches[k] += 1
        msg, orig = r.get("message") or "", o.get("message") or ""
        if (r.get("details") or {}).get("message_truncated"):
            truncated += 1
            orig = orig[:len(msg)]                  # long messages are cut at 8,192 characters on purpose
        if r.get("pii_masked"):
            masked += 1
        elif msg != orig:
            mismatches["message"] += 1
    for r in out:
        text = (r.get("message") or "") + " " + json.dumps(r.get("details") or {})
        if any(m for m in EMAIL.findall(text) if "@example." not in m) and "[EMAIL]" not in text:
            leaks += 1
        elif PHONE.search(r.get("message") or ""):
            leaks += 1

    print(f"original lines            {len(originals)}")
    print(f"rows written              {len(out)}  (in {args.out})")
    print(f"missing                   {len(missing)}")
    print(f"duplicate ids             {sum(n - 1 for n in ids.values() if n > 1)}")
    print(f"sent more than once       {len(resent)}  (a client re-send makes new ids; delete data/out to start clean)")
    print(f"lines cut off by a crash  {broken}")
    print(f"field mismatches          {dict(mismatches) or 0}")
    print(f"long messages cut at 8 KB {truncated}")
    print(f"rows with masked PII      {masked}")
    print(f"possible unmasked PII     {leaks}")
    ok = not missing and all(n == 1 for n in ids.values()) and not mismatches and not leaks
    print("RESULT                    " + ("PASS" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
