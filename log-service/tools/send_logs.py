"""Send an NDJSON log file to the log service, the way a client app would.

Usage (from log-service/):
  python tools/send_logs.py data/shopsmart-sample.ndjson --key nlk_... [--batch 500] [--gzip] [--inject-pii 50]

--key            the client's API key (or set NIGRANI_KEY)
--inject-pii N   add made-up personal data (email, phone, PAN, card) to N lines, to watch it being masked
"""
import argparse
import collections
import gzip
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request

FAKE_PII = [
    " customer contact asha.patil@gmail.com",
    " callback 9822012345",
    " PAN ABCPE1234F",
    " card 4111 1111 1111 1111",
    " refund to asha@okicici",
]


def post(url, key, lines, use_gzip):
    body = ("\n".join(lines) + "\n").encode("utf-8")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/x-ndjson"}
    if use_gzip:
        body = gzip.compress(body)
        headers["Content-Encoding"] = "gzip"
    for attempt in range(6):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            reply = json.loads(e.read() or b"{}")
            if e.code in (429, 503):
                wait = int(e.headers.get("Retry-After", "2"))
                print(f"  {e.code} {reply.get('error')}: retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if e.code == 400 and "rejected" in reply:
                return reply
            sys.exit(f"{e.code}: {reply.get('error') or reply}")
        except urllib.error.URLError as e:
            sys.exit(f"cannot reach {url}: {e.reason} (is the log service running?)")
    sys.exit("gave up after 6 attempts")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--url", default="http://localhost:8095/ingest")
    ap.add_argument("--key", default=os.environ.get("NIGRANI_KEY"))
    ap.add_argument("--batch", type=int, default=500)
    ap.add_argument("--gzip", action="store_true")
    ap.add_argument("--inject-pii", type=int, default=0)
    args = ap.parse_args()
    if not args.key:
        sys.exit("give the API key with --key or NIGRANI_KEY")
    with open(args.file, encoding="utf-8") as f:
        lines = [l.rstrip("\n") for l in f if l.strip()]
    rnd = random.Random(7)
    for i in rnd.sample(range(len(lines)), min(args.inject_pii, len(lines))):
        d = json.loads(lines[i])
        d["message"] = (d.get("message") or "") + rnd.choice(FAKE_PII)
        lines[i] = json.dumps(d, ensure_ascii=False)

    accepted, reasons, started = 0, collections.Counter(), time.time()
    for i in range(0, len(lines), args.batch):
        reply = post(args.url, args.key, lines[i:i + args.batch], args.gzip)
        accepted += reply.get("accepted", 0)
        for r in reply.get("rejected", []):
            reasons[r["reason"]] += 1
    secs = time.time() - started
    print(f"sent {len(lines)} lines in {secs:.1f}s: {accepted} accepted, {sum(reasons.values())} rejected"
          f" ({len(lines) / max(secs, 0.001):.0f} lines/s)")
    for reason, n in reasons.most_common(10):
        print(f"  {n:>6}  {reason}")


if __name__ == "__main__":
    main()
