#!/usr/bin/env python3
"""Load test for the log service: send lines at a steady rate, then prove every accepted line was stored.

    NIGRANI_KEY=<client key> python3 tools/load_test.py --client <client_id> [--rate 2000] [--minutes 10]

Each run tags its lines with a run id (the `scenario` field), so the check counts only this run's rows in
ClickHouse. One line in ten is database activity (kind "db"), one in twenty carries an email to be masked.
Answers of 429 or 503 are retried, as a log shipper would. At the end it waits for the writer, then prints
what was sent, accepted, stored and lost, the achieved rate and how long POST /ingest took.

Exit code 0 when nothing accepted was lost and the rate held (at least 95 % of --rate); 1 otherwise.
Delete the rows afterwards with --cleanup <run id> (only that run's rows, only for --client).
Standard library only. ClickHouse: --clickhouse-url, CLICKHOUSE_USER / CLICKHOUSE_PASSWORD (defaults are the
local docker-compose ones).
"""
import argparse
import base64
import json
import os
import queue
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def ch(url, sql):
    user = os.getenv("CLICKHOUSE_USER", "nigrani")
    pw = os.getenv("CLICKHOUSE_PASSWORD", "nigrani-local")
    req = urllib.request.Request(url.rstrip("/") + "/", data=sql.encode(), headers={
        "Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode().strip()


def stored(args, run):
    q = "SELECT count() FROM nigrani.{t} FINAL WHERE client_id = '{c}' AND scenario = '{r}'"
    c = args.client.replace("'", "")
    return sum(int(ch(args.clickhouse_url, q.format(t=t, c=c, r=run)) or 0) for t in ("activity_logs", "database_logs"))


def line(run, n, at):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + f".{int(at * 1000) % 1000:03d}Z"
    if n % 10 == 0:
        return {"logged_at": ts, "service": "load-db", "level": "INFO", "kind": "db", "event": "db_query", "operation": "SELECT",
                "db_table": "public.orders", "row_count": n % 50, "duration_ms": n % 300, "scenario": run,
                "sql_template": f"SELECT * FROM public.orders WHERE id = {n}"}
    msg = f"order {n} confirmation sent to load{n}@gmail.com" if n % 20 == 5 else f"GET /api/orders/{n} 200"
    return {"logged_at": ts, "service": "load-api", "level": "INFO", "kind": "request", "event": "http_request",
            "http_method": "GET", "route": "/api/orders/:id", "http_status": 200, "duration_ms": n % 120,
            "message": msg, "scenario": run}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8095", help="the log service (default http://localhost:8095)")
    ap.add_argument("--client", required=True, help="the client id the key belongs to (for the ClickHouse check)")
    ap.add_argument("--rate", type=int, default=2000, help="lines a second (default 2000)")
    ap.add_argument("--minutes", type=float, default=10, help="how long (default 10)")
    ap.add_argument("--batch", type=int, default=200, help="lines per POST (default 200)")
    ap.add_argument("--workers", type=int, default=8, help="parallel senders (default 8)")
    ap.add_argument("--clickhouse-url", default="http://localhost:8123")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for the writer at the end (default 300)")
    ap.add_argument("--cleanup", metavar="RUN_ID", help="delete that run's rows for --client and exit")
    args = ap.parse_args()

    if args.cleanup:
        r, c = args.cleanup.replace("'", ""), args.client.replace("'", "")
        for t in ("activity_logs", "database_logs"):
            ch(args.clickhouse_url, f"ALTER TABLE nigrani.{t} DELETE WHERE client_id = '{c}' AND scenario = '{r}' SETTINGS mutations_sync = 1")
        print(f"deleted run {r} for {c}")
        return 0

    key = os.getenv("NIGRANI_KEY")
    if not key:
        sys.exit("set NIGRANI_KEY to the client's API key")
    run = "load-" + uuid.uuid4().hex[:10]
    total = int(args.rate * args.minutes * 60)
    batches = queue.Queue(maxsize=args.workers * 4)
    lock = threading.Lock()
    stats = {"sent": 0, "accepted": 0, "rejected": 0, "retries": 0, "failed": 0, "ms": []}

    def sender():
        while True:
            b = batches.get()
            if b is None:
                return
            body = "\n".join(json.dumps(x) for x in b).encode()
            for attempt in range(20):
                req = urllib.request.Request(args.url.rstrip("/") + "/ingest", data=body, method="POST",
                                             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/x-ndjson"})
                t0 = time.perf_counter()
                try:
                    with urllib.request.urlopen(req, timeout=30) as r:
                        out = json.load(r)
                    ms = (time.perf_counter() - t0) * 1000
                    with lock:
                        stats["sent"] += len(b)
                        stats["accepted"] += out.get("accepted", 0)
                        stats["rejected"] += len(out.get("rejected", []))
                        stats["ms"].append(ms)
                    break
                except urllib.error.HTTPError as e:
                    if e.code in (429, 503):
                        with lock:
                            stats["retries"] += 1
                        time.sleep(min(0.2 * (attempt + 1), 2))
                        continue
                    with lock:
                        stats["failed"] += len(b)
                    print(f"HTTP {e.code}: {e.read()[:200]!r}", file=sys.stderr)
                    break
                except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                    with lock:
                        stats["retries"] += 1
                    time.sleep(min(0.2 * (attempt + 1), 2))
            else:
                with lock:
                    stats["failed"] += len(b)

    threads = [threading.Thread(target=sender, daemon=True) for _ in range(args.workers)]
    for t in threads:
        t.start()
    print(f"run {run}: {total:,} lines at {args.rate:,}/s for {args.minutes:g} min to {args.url} as {args.client}")
    start = time.time()
    n, last_report = 0, start
    while n < total:
        due = min(total, int((time.time() - start) * args.rate))
        while n < due:
            size = min(args.batch, due - n)
            now = time.time()
            batches.put([line(run, n + i, now) for i in range(size)])
            n += size
        if time.time() - last_report >= 30:
            last_report = time.time()
            with lock:
                print(f"  {time.time() - start:5.0f} s  queued {n:,}  accepted {stats['accepted']:,}  retries {stats['retries']}", flush=True)
        time.sleep(0.01)
    for _ in threads:
        batches.put(None)
    for t in threads:
        t.join()
    elapsed = time.time() - start
    rate = stats["accepted"] / elapsed if elapsed else 0

    print(f"sending done in {elapsed:.0f} s; waiting for the writer to store {stats['accepted']:,} lines…", flush=True)
    deadline, have = time.time() + args.wait, -1
    while time.time() < deadline:
        have = stored(args, run)
        if have >= stats["accepted"]:
            break
        time.sleep(3)
    ms = sorted(stats["ms"]) or [0]
    pct = lambda p: ms[min(len(ms) - 1, int(len(ms) * p))]
    lost = stats["accepted"] - have
    print(json.dumps({
        "run": run, "sent": stats["sent"], "accepted": stats["accepted"], "rejected": stats["rejected"],
        "failed": stats["failed"], "retries": stats["retries"], "stored": have, "lost": lost,
        "rate_per_s": round(rate), "target_per_s": args.rate, "seconds": round(elapsed),
        "ingest_ms": {"p50": round(statistics.median(ms), 1), "p95": round(pct(0.95), 1), "p99": round(pct(0.99), 1), "max": round(ms[-1], 1)},
    }, indent=2))
    ok = lost == 0 and stats["failed"] == 0 and rate >= 0.95 * args.rate
    print("PASS: nothing lost, rate held" if ok else "FAIL")
    print(f"remove this run's rows: python3 tools/load_test.py --client {args.client} --cleanup {run}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
