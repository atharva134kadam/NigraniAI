"""Golden files: what ShopSmart's dashboard answers today, so a refactor can prove it changed nothing.

    python tests/golden_shopsmart.py              record dashboard/tests/golden/<name>.json
    python tests/golden_shopsmart.py --compare    fetch again and print every difference (exit 1 if any)
    python tests/golden_shopsmart.py --compare --only erasure,policy

It calls the running service (NIGRANI_TEST_URL, default http://localhost:8091) as a signed-in user:
NIGRANI_TEST_TOKEN=<access token>, or --login <email> (asks for the password; uses SUPABASE_URL and
GUARDRAIL_ANON_KEY from the dashboard's .env). Use a root or admin account so every route answers.

Values that change by themselves are left out: timestamps of the check itself (checked_at, at, ...),
who last saved something (updated_by, by) and e-mail addresses. Two routes read live logs ("live" below):
their answers move as new log lines arrive, so record them right before a change and compare right after.
Standard library only.
"""

import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"
DASHBOARD = HERE.parent

# name -> (route, reads live logs?)
ROUTES = {
    "erasure": ("/api/retention/erasure", False),
    "inactivity": ("/api/retention/inactivity", False),
    "policy": ("/api/policy", False),
    "retention_policy": ("/api/retention-policy", False),
    "breach_policy": ("/api/breach-policy", False),
    "dpdp_baseline": ("/api/dpdp-baseline", False),
    "schema": ("/api/schema", False),
    "readiness": ("/api/readiness", False),
    "datamap": ("/api/datamap", True),
    "breach_scan": ("/api/breach/scan", True),
}

# Keys whose values change on every call or name the person who saved something.
VOLATILE = {
    "checked_at", "at", "generated_at", "updated_at", "updated_by", "by", "scored_at", "computed_at",
    "since", "start", "end", "base_at", "watermark", "last", "last_access", "took_ms", "elapsed_ms",
}
# Per route: parts that reflect the running process or the live log stream, not the code being refactored.
IGNORE = {
    "breach_scan": [("results", "ML"), ("results", "PII"), ("window_lines",)],   # model training state, line counts
}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def env_file():
    out = {}
    p = DASHBOARD / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def login(email):
    env = {**env_file(), **os.environ}
    url, anon = env.get("SUPABASE_URL", "").rstrip("/"), env.get("GUARDRAIL_ANON_KEY", "")
    if not url or not anon:
        sys.exit("--login needs SUPABASE_URL and GUARDRAIL_ANON_KEY in dashboard/.env")
    body = json.dumps({"email": email, "password": getpass.getpass(f"Password for {email}: ")}).encode()
    req = urllib.request.Request(f"{url}/auth/v1/token?grant_type=password", data=body,
                                 headers={"apikey": anon, "Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=20))["access_token"]
    except urllib.error.HTTPError as e:
        sys.exit(f"sign-in failed: HTTP {e.code}")


def fetch(base, token, route):
    req = urllib.request.Request(base + route, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"{route}: HTTP {e.code} {e.read()[:200]!r}")
    except urllib.error.URLError as e:
        sys.exit(f"{route}: the service is not reachable at {base} ({e.reason})")


def normalise(x):
    if isinstance(x, dict):
        return {k: normalise(v) for k, v in sorted(x.items()) if k not in VOLATILE}
    if isinstance(x, list):
        return [normalise(v) for v in x]
    if isinstance(x, str):
        return EMAIL.sub("<email>", x)
    return x


def drop(doc, paths):
    for path in paths:
        node = doc
        for k in path[:-1]:
            node = node.get(k) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(path[-1], None)
    return doc


def diff(a, b, path="$", out=None, limit=40):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: new {json.dumps(b[k])[:120]}")
            elif k not in b:
                out.append(f"{path}.{k}: missing (was {json.dumps(a[k])[:120]})")
            else:
                diff(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: {len(a)} items before, {len(b)} now")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: {json.dumps(a)[:120]} -> {json.dumps(b)[:120]}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--compare", action="store_true", help="compare with the saved golden files instead of saving")
    ap.add_argument("--only", help="comma-separated names: " + ",".join(ROUTES))
    ap.add_argument("--login", metavar="EMAIL", help="sign in with this account instead of NIGRANI_TEST_TOKEN")
    a = ap.parse_args()

    base = os.getenv("NIGRANI_TEST_URL", "http://localhost:8091").rstrip("/")
    token = login(a.login) if a.login else os.getenv("NIGRANI_TEST_TOKEN", "")
    if not token:
        sys.exit("set NIGRANI_TEST_TOKEN or use --login <email>")
    names = a.only.split(",") if a.only else list(ROUTES)
    unknown = [n for n in names if n not in ROUTES]
    if unknown:
        sys.exit(f"unknown name(s): {', '.join(unknown)}")

    GOLDEN.mkdir(exist_ok=True)
    changed = 0
    for name in names:
        route, live = ROUTES[name]
        now = drop(normalise(fetch(base, token, route)), IGNORE.get(name, []))
        f = GOLDEN / f"{name}.json"
        if not a.compare:
            f.write_text(json.dumps(now, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"saved   {name:17} {route}{'  (live logs)' if live else ''}")
            continue
        if not f.exists():
            print(f"MISSING {name:17} no golden file yet (run without --compare)")
            changed += 1
            continue
        d = diff(drop(json.loads(f.read_text(encoding="utf-8")), IGNORE.get(name, [])), now)
        if d:
            changed += 1
            print(f"DIFFERS {name:17} {route}{'  (live logs: new lines also change it)' if live else ''}")
            for line in d:
                print("        " + line)
        else:
            print(f"same    {name:17} {route}")
    if a.compare:
        print("RESULT", "no differences" if not changed else f"{changed} route(s) differ")
        sys.exit(1 if changed else 0)


if __name__ == "__main__":
    main()
