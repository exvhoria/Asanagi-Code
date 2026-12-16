import contextlib
import http.client
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MOD = runpy.run_path(str(ROOT / "gateway/authorized/__main__.py"))
KEY = "test-local-key-only"
SSE = b'data: {"fixture":true}\n\ndata: [DONE]\n\n'


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.calls.append((self.headers.get("Authorization"), self.path,
                                  self.rfile.read(int(self.headers["Content-Length"]))))
        if self.server.status is None:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(self.server.status)
        if self.server.status == 429:
            self.send_header("Retry-After", "90")
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(SSE)


@contextlib.contextmanager
def live(server):
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


class TestGateway(unittest.TestCase):
    def fixture(self, status=200):
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        fixture.calls, fixture.status = [], status
        return self.enterContext(live(fixture))

    def route(self, *ports):
        spec = json.dumps([{"url": f"http://127.0.0.1:{p}/v1", "key_env": "TEST_KEY"} for p in ports])
        with patch.dict(os.environ, {"TEST_KEY": "fixture-only-secret"}):
            entries = MOD["upstreams"](spec, 0)
        return self.enterContext(live(MOD["Gateway"](("127.0.0.1", 0), KEY, entries)))

    def request(self, gateway, auth=KEY):
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            conn.request("POST", "/v1/chat/completions", b'{"stream":true}',
                         {"Authorization": "Bearer " + auth, "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, response.getheader("Retry-After"), response.read()
        finally:
            conn.close()

    def test_refused_connection_falls_back_and_streams(self):
        fixture = self.fixture()
        # Reserve a port that cannot accept connections.
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            gateway = self.route(closed.getsockname()[1], fixture.server_port)
            self.assertEqual(self.request(gateway), (200, None, SSE))
        self.assertEqual(fixture.calls,
                         [("Bearer fixture-only-secret", "/v1/chat/completions", b'{"stream":true}')])

    def test_429_and_503_are_not_replayed(self):
        for status in (429, 503):
            with self.subTest(status=status):
                primary, secondary = self.fixture(status), self.fixture()
                result = self.request(self.route(primary.server_port, secondary.server_port))
                self.assertEqual(result[:2], (status, "90" if status == 429 else None))
                self.assertEqual(len(primary.calls), 1)
                self.assertEqual(secondary.calls, [])

    def test_after_upload_is_not_replayed(self):
        primary, secondary = self.fixture(None), self.fixture()
        self.assertEqual(self.request(self.route(primary.server_port, secondary.server_port))[0], 502)
        self.assertEqual(len(primary.calls), 1)
        self.assertEqual(secondary.calls, [])

    def test_client_auth_failure_stays_local(self):
        upstream = self.fixture()
        self.assertEqual(self.request(self.route(upstream.server_port), "wrong")[0], 401)
        self.assertEqual(upstream.calls, [])

    def test_dns_classified_without_live_external_lookups(self):
        gateway = self.route(18080)
        with patch.object(http.client.HTTPConnection, "connect", autospec=True) as connect:
            original = socket.create_connection
            def controlled(conn):
                if conn.port == 18080:
                    raise socket.gaierror(socket.EAI_NONAME, "fixture")
                conn.sock = original((conn.host, conn.port), conn.timeout)
            connect.side_effect = controlled
            status, _, body = self.request(gateway)
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["failures"], ["dns"])

    def test_ipv6_literal_and_loopback_protection(self):
        self.assertEqual(MOD["upstreams"]('[{"url":"http://[::1]:18080/v1"}]', 8123)[0][0].hostname, "::1")
        for url in ("http://[::1]:8125/v1", "http://example.invalid/v1", "https://user:pass@example.invalid/v1"):
            with self.assertRaises(ValueError):
                MOD["upstreams"](json.dumps([{"url": url}]), 8123)


class TestInstaller(unittest.TestCase):
    def test_install_repeat_upgrade_and_failed_upgrade_preserve_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / ".config/opencode/opencode.jsonc"
            config.parent.mkdir(parents=True)
            config.write_text('{"existing":"preserve"}')
            dest = work / "bin"
            env = {**os.environ, "HOME": str(work), "ASANAGI_INSTALL_DIR": str(dest)}
            run = lambda path: subprocess.run(["bash", str(path)], env=env, capture_output=True, timeout=15)
            installed = run(ROOT / "install.sh")
            self.assertEqual(installed.returncode, 0)
            self.assertIn("ASANAGI CODE installer v0.2.0", installed.stdout.decode())
            self.assertIn("Installing V0.2.0", installed.stdout.decode())
            self.assertIn("Patch for:", installed.stdout.decode())
            binary = dest / "asanagi-gateway.pyz"
            first = binary.read_bytes()
            inode = binary.stat().st_ino
            repeat = run(ROOT / "install.sh")
            self.assertEqual(repeat.returncode, 0)
            self.assertIn(b"Already installed", repeat.stdout)
            self.assertIn(b"Installing V0.2.0", repeat.stdout)
            self.assertEqual(subprocess.check_output(["python3", str(binary), "--version"]), b"0.2.0\n")
            self.assertEqual(binary.stat().st_ino, inode)
            shutil.copy(ROOT / "install.sh", work / "install.sh")
            changed = work / "gateway/authorized/__main__.py"
            changed.parent.mkdir(parents=True)
            changed.write_bytes((ROOT / "gateway/authorized/__main__.py").read_bytes() + b"\n# v2 fixture\n")
            self.assertEqual(run(work / "install.sh").returncode, 0)
            updated = binary.read_bytes()
            self.assertNotEqual(updated, first)
            changed.write_text("this is not valid Python")
            self.assertNotEqual(run(work / "install.sh").returncode, 0)
            self.assertEqual(binary.read_bytes(), updated)
            self.assertEqual(config.read_text(), '{"existing":"preserve"}')
            self.assertEqual(sorted(p.name for p in dest.iterdir()), ["asanagi-gateway.pyz"])


if __name__ == "__main__":
    unittest.main()
