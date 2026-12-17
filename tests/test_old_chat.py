"""Old-chat limitation regression tests (v0.3.4).

Three limits must stay distinguishable: provider quota (429), model
context window (upstream context error), and the local gateway body limit.
History is never truncated by the gateway.
"""
import contextlib
import http.client
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MOD = runpy.run_path(str(ROOT / "gateway/authorized/__main__.py"))
KEY = "test-local-key-only"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append(body)
        payload = self.server.payload
        self.send_response(self.server.status)
        if self.server.status == 429:
            self.send_header("Retry-After", "90")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextlib.contextmanager
def live(server):
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    worker.start()
    try:
        yield server
    finally:
        server.shutdown(); server.server_close(); worker.join()


class TestOldChat(unittest.TestCase):
    def fixture(self, status=200, payload=b'{"choices":[{"message":{"content":"ok"}}]}'):
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        fixture.calls, fixture.status, fixture.payload = [], status, payload
        return self.enterContext(live(fixture))

    def gateway(self, fixture, **kwargs):
        spec = json.dumps([{"url": f"http://127.0.0.1:{fixture.server_port}/v1",
                            "key_env": "TEST_KEY"}])
        with patch.dict(os.environ, {"TEST_KEY": "fixture-only-secret"}):
            entries = MOD["upstreams"](spec, 0)
        return self.enterContext(live(MOD["Gateway"](
            ("127.0.0.1", 0), KEY, entries, **kwargs)))

    def post(self, gateway, payload):
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=10)
        try:
            conn.request("POST", "/v1/chat/completions", payload,
                         {"Authorization": "Bearer " + KEY,
                          "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_new_short_and_old_long_under_limit_reach_upstream(self):
        fixture = self.fixture()
        gateway = self.gateway(fixture)
        short = json.dumps({"model": "m", "messages": [
            {"role": "user", "content": "halo"}]}).encode()
        status, _, _ = self.post(gateway, short)
        self.assertEqual(status, 200)
        # Old chat: many turns, ~2 MiB of history, under the 32 MiB default.
        messages = [{"role": "user" if i % 2 else "assistant",
                     "content": "x" * 4096} for i in range(600)]
        long_payload = json.dumps({"model": "m", "messages": messages}).encode()
        self.assertGreater(len(long_payload), 2 * 1024 * 1024)
        status, headers, _ = self.post(gateway, long_payload)
        self.assertEqual(status, 200)
        self.assertNotIn("X-Asanagi-Error-Class", headers)
        # History forwarded byte-for-byte: no silent truncation/compaction.
        self.assertEqual(fixture.calls[-1], long_payload)

    def test_over_body_limit_is_clear_local_413_and_never_sent(self):
        fixture = self.fixture()
        gateway = self.gateway(fixture, max_body=1024 * 1024)
        # Declare an over-limit body; the gateway must reject from the
        # header alone, before reading or forwarding any history.
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=10)
        try:
            conn.putrequest("POST", "/v1/chat/completions")
            conn.putheader("Authorization", "Bearer " + KEY)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(2 * 1024 * 1024))
            conn.endheaders()
            response = conn.getresponse()
            status, headers, body = response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()
        self.assertEqual(status, 413)
        self.assertEqual(headers.get("X-Asanagi-Error-Class"), "body-limit")
        error = json.loads(body)["error"]
        self.assertEqual(error["code"], "request_body_too_large")
        self.assertIn("Compact", error["message"])
        self.assertIn("ASANAGI_MAX_BODY_BYTES", error["message"])
        self.assertEqual(fixture.calls, [])

    def test_body_limit_env_is_bounded(self):
        with patch.dict(os.environ, {"ASANAGI_MAX_BODY_BYTES": "16777216"}):
            self.assertEqual(MOD["max_body_bytes"](), 16777216)
        for bad in ("10", "999999999", "abc"):
            with patch.dict(os.environ, {"ASANAGI_MAX_BODY_BYTES": bad}):
                with self.assertRaises(ValueError):
                    MOD["max_body_bytes"]()
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(MOD["max_body_bytes"](), 32 * 1024 * 1024)

    def test_upstream_context_error_relayed_with_class(self):
        payload = json.dumps({"error": {
            "message": "This model's maximum context length is 128000 tokens",
            "code": "context_length_exceeded"}}).encode()
        fixture = self.fixture(status=400, payload=payload)
        gateway = self.gateway(fixture)
        status, headers, body = self.post(gateway, b'{"model":"m","messages":[]}')
        self.assertEqual(status, 400)
        self.assertEqual(body, payload)  # provider body untouched
        self.assertEqual(headers.get("X-Asanagi-Error-Class"), "context-limit")
        self.assertEqual(len(fixture.calls), 1)  # never replayed

    def test_upstream_quota_429_class_and_retry_after(self):
        payload = b'{"error":{"message":"Free usage limit reached"}}'
        fixture = self.fixture(status=429, payload=payload)
        gateway = self.gateway(fixture)
        status, headers, body = self.post(gateway, b'{"model":"m","messages":[]}')
        self.assertEqual(status, 429)
        self.assertEqual(headers.get("Retry-After"), "90")
        self.assertEqual(headers.get("X-Asanagi-Error-Class"), "quota")
        self.assertEqual(body, payload)
        self.assertEqual(len(fixture.calls), 1)

    def test_doctor_explains_old_chat_limits(self):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "XDG_CONFIG_HOME": home + "/.config"}
            result = subprocess.run(
                ["python3", str(ROOT / "gateway/authorized/__main__.py"),
                 "--client", "doctor"],
                env=env, capture_output=True, timeout=20)
        out = result.stdout.decode()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        for marker in ("Old chats", "quota", "context-limit", "body-limit",
                       "ASANAGI_MAX_BODY_BYTES", "compact"):
            self.assertIn(marker, out)


if __name__ == "__main__":
    unittest.main()
