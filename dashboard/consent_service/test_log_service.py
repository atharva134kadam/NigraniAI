"""Tests for log_service.py (the dashboard's side of the log service's admin API), against a fake admin API.

    python3 -m unittest test_log_service      (in consent_service/)
"""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import log_service as ls  # noqa: E402

TOKEN = "t" * 40


class FakeAdmin(BaseHTTPRequestHandler):
    """Just enough of AdminApi: clients in memory, the same replies and statuses."""
    clients = {}
    calls = []

    def log_message(self, *a):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null") if n else None
        FakeAdmin.calls.append((method, self.path, body))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.reply(401, {"error": "the admin API needs the admin token"})
        parts = self.path.split("/")                       # ['', 'admin', 'clients', id, tail?]
        cid, tail = parts[3], (parts[4] if len(parts) > 4 else "")
        c = FakeAdmin.clients.get(cid)
        if method == "PUT" and not tail:
            if (body or {}).get("mapping", {}).get("config_version") != 1:
                return self.reply(400, {"error": "mapping: config_version must be 1"})
            if c:
                c["mapping"] = body["mapping"]
                return self.reply(200, {"client_id": cid, "created": False, "key_hint": c["hint"]})
            FakeAdmin.clients[cid] = {"mapping": body["mapping"], "hint": "ab12", "enabled": True}
            return self.reply(201, {"client_id": cid, "created": True, "key": "nlk_secretkey_ab12", "key_hint": "ab12"})
        if not c:
            return self.reply(404, {"error": f"no client '{cid}'"})
        if tail == "key":
            c["hint"] = "cd34"
            return self.reply(200, {"client_id": cid, "created": False, "key": "nlk_newkey_cd34", "key_hint": "cd34"})
        if tail in ("enable", "disable"):
            c["enabled"] = tail == "enable"
            return self.reply(200, {"client_id": cid, "enabled": c["enabled"]})
        if tail == "status":
            return self.reply(200, {"client_id": cid, "enabled": c["enabled"], "key_hint": c["hint"], "accepted": 3,
                                    "accepted_test": 1, "rejected": 0, "last_accepted_at": "2026-12-23T06:00:00Z"})
        return self.reply(404, {"error": "no route"})

    def do_PUT(self):
        self.handle_any("PUT")

    def do_POST(self):
        self.handle_any("POST")

    def do_GET(self):
        self.handle_any("GET")


class LogServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAdmin)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        FakeAdmin.clients.clear()
        FakeAdmin.calls.clear()

    def env(self, **kw):
        base = {"NIGRANI_LOG_SERVICE_ADMIN_URL": self.url, "NIGRANI_LOG_SERVICE_ADMIN_TOKEN": TOKEN,
                "NIGRANI_LOG_SERVICE_INGEST_URL": "https://logs.example.com/ingest"}
        base.update(kw)
        return mock.patch.dict(os.environ, {k: v for k, v in base.items() if v is not None}, clear=False)

    def test_off_when_not_set(self):
        with mock.patch.dict(os.environ, {"NIGRANI_LOG_SERVICE_ADMIN_URL": "", "NIGRANI_LOG_SERVICE_ADMIN_TOKEN": ""}):
            self.assertFalse(ls.enabled())
            self.assertEqual(ls.problems(), [], "not set at all is not a problem: the manual way is used")
            with self.assertRaises(ls.LogServiceError):
                ls.register("hotel", {"fields": {}})

    def test_bad_settings_are_named(self):
        with self.env(NIGRANI_LOG_SERVICE_ADMIN_TOKEN="short", NIGRANI_LOG_SERVICE_ADMIN_URL="ftp://x/y"):
            p = " ".join(ls.problems())
            self.assertIn("ADMIN_URL", p)
            self.assertIn("shorter than 32", p)
            with self.assertRaises(ls.LogServiceError):
                ls.status("hotel")
            self.assertEqual(FakeAdmin.calls, [], "nothing is sent with bad settings")

    def test_register_new_then_existing(self):
        with self.env():
            r = ls.register("hotel", {"fields": {"msg": "message"}, "config_version": 7})
            self.assertTrue(r["created"])
            self.assertEqual(r["key"], "nlk_secretkey_ab12")
            sent = FakeAdmin.calls[-1][2]
            self.assertEqual(sent["mapping"]["config_version"], 1, "always sent as config version 1")
            self.assertEqual(sent["mapping"]["fields"], {"msg": "message"})
            self.assertNotIn("supabase", sent, "left out: the log service keeps what it has")
            again = ls.register("hotel", {"fields": {}})
            self.assertFalse(again["created"])
            ls.register("hotel", {"fields": {}}, supabase={"project_ref": "abcdefghijklmnopqrst", "logs": ["auth"]})
            self.assertEqual(FakeAdmin.calls[-1][2]["supabase"], {"project_ref": "abcdefghijklmnopqrst", "logs": ["auth"]})
            ls.register("hotel", {"fields": {}}, supabase=None)
            self.assertIsNone(FakeAdmin.calls[-1][2]["supabase"], "None is sent: stop fetching")
            self.assertEqual(ls.token_env("city-hotel"), "NIGRANI_SUPABASE_TOKEN_CITY_HOTEL")
            self.assertNotIn("key", again)
            self.assertEqual(ls.key_reply(r), {"key": "nlk_secretkey_ab12", "key_hint": "ab12",
                                               "ingest_url": "https://logs.example.com/ingest"})

    def test_new_key_status_and_on_off(self):
        with self.env():
            self.assertIsNone(ls.status("hotel"), "unknown client: None, not an error")
            ls.register("hotel", {})
            self.assertEqual(ls.new_key("hotel")["key_hint"], "cd34")
            ls.set_enabled("hotel", False)
            st = ls.status("hotel")
            self.assertFalse(st["enabled"])
            self.assertEqual(st["accepted"], 3)
            self.assertTrue(ls.set_enabled("hotel", True)["enabled"])

    def test_refusals_carry_the_reason(self):
        with self.env():
            with self.assertRaises(ls.LogServiceError) as e:
                ls.new_key("nobody")
            self.assertEqual(e.exception.status, 404)
            self.assertIn("no client", str(e.exception))
        with self.env(NIGRANI_LOG_SERVICE_ADMIN_TOKEN="x" * 40):
            with self.assertRaises(ls.LogServiceError) as e:
                ls.register("hotel", {})
            self.assertEqual(e.exception.status, 401)
            self.assertIn("admin token", str(e.exception))
            self.assertNotIn("x" * 40, str(e.exception), "the token is never in a message")

    def test_unreachable_and_bad_ids(self):
        with self.env(NIGRANI_LOG_SERVICE_ADMIN_URL="http://127.0.0.1:9"):
            with self.assertRaises(ls.LogServiceError) as e:
                ls.register("hotel", {})
            self.assertIn("can't be reached", str(e.exception))
        with self.env():
            for bad in ("Hotel", "../x", "", "a/b"):
                with self.assertRaises(ls.LogServiceError):
                    ls.register(bad, {})
            self.assertEqual(FakeAdmin.calls, [])


if __name__ == "__main__":
    unittest.main()
