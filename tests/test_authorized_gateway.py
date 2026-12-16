import contextlib
import http.client
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MOD = runpy.run_path(str(ROOT / "gateway/authorized/__main__.py"))
KEY = "test-local-key-only"
VERSION = MOD["VERSION"]
SSE = b'data: {"fixture":true}\n\ndata: [DONE]\n\n'


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append((self.headers.get("Authorization"), self.path, b""))
        self.server.seen_headers.append(dict(self.headers))
        body = b'{"data":[{"id":"fixture-model"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Request-Id", "req-fixture-1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.calls.append((self.headers.get("Authorization"), self.path,
                                  self.rfile.read(int(self.headers["Content-Length"]))))
        self.server.seen_headers.append(dict(self.headers))
        if self.server.status is None:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(self.server.status)
        if self.server.status == 429:
            self.send_header("Retry-After", "90")
        self.send_header("Content-Type", "text/event-stream")
        if getattr(self.server, "partial", False):
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"data: partial")
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.end_headers()
        try:
            if getattr(self.server, "sse_delay", 0):
                self.wfile.write(b'data: {"n":1}\n\n')
                self.wfile.flush()
                time.sleep(self.server.sse_delay)
                self.wfile.write(b'data: {"n":2}\n\n')
            else:
                self.wfile.write(SSE)
            self.wfile.flush()
        except OSError:
            pass  # Client/gateway went away mid-stream; that is the fixture's job.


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
        fixture.calls, fixture.status, fixture.seen_headers = [], status, []
        return self.enterContext(live(fixture))

    def route(self, *ports):
        spec = json.dumps([{"url": f"http://127.0.0.1:{p}/v1", "key_env": "TEST_KEY"} for p in ports])
        with patch.dict(os.environ, {"TEST_KEY": "fixture-only-secret"}):
            entries = MOD["upstreams"](spec, 0)
        return self.enterContext(live(MOD["Gateway"](("127.0.0.1", 0), KEY, entries)))

    def route_urls(self, urls):
        spec = json.dumps([{"url": url, "key_env": "TEST_KEY"} for url in urls])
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

    def test_models_query_and_safe_header_forwarding(self):
        fixture = self.fixture()
        gateway = self.route(fixture.server_port)
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            conn.request("GET", "/v1/models?limit=5", headers={
                "Authorization": "Bearer " + KEY, "Accept": "application/json",
                "User-Agent": "opencode-fixture", "X-Title": "Fixture App",
                "X-Unlisted-Secret": "must-not-forward"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("X-Request-Id"), "req-fixture-1")
            self.assertIn(b"fixture-model", response.read())
        finally:
            conn.close()
        self.assertEqual(fixture.calls[0][1], "/v1/models?limit=5")
        seen = fixture.seen_headers[0]
        self.assertEqual(seen.get("Authorization"), "Bearer fixture-only-secret")
        self.assertNotIn(KEY, json.dumps(seen))
        self.assertEqual(seen.get("Accept"), "application/json")
        self.assertEqual(seen.get("User-Agent"), "opencode-fixture")
        self.assertEqual(seen.get("X-Title"), "Fixture App")
        self.assertNotIn("X-Unlisted-Secret", seen)

    def test_all_endpoints_down_returns_503_with_failures(self):
        closed = []
        try:
            ports = []
            for _ in range(2):
                sock = socket.socket(); sock.bind(("127.0.0.1", 0))
                closed.append(sock); ports.append(sock.getsockname()[1])
            status, _, body = self.request(self.route(*ports))
        finally:
            for sock in closed:
                sock.close()
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["failures"], ["refused", "refused"])

    def test_dns_and_timeout_fall_back_before_request(self):
        for error, label in ((socket.gaierror(socket.EAI_NONAME, "fixture"), "dns"),
                             (TimeoutError("fixture"), "timeout")):
            with self.subTest(label=label):
                fixture = self.fixture()
                gateway = self.route(18081, fixture.server_port)
                original = socket.create_connection
                def controlled(conn, error=error):
                    if conn.port == 18081:
                        raise error
                    conn.sock = original((conn.host, conn.port), conn.timeout)
                with patch.object(http.client.HTTPConnection, "connect", autospec=True) as connect:
                    connect.side_effect = controlled
                    self.assertEqual(self.request(gateway), (200, None, SSE))
                self.assertEqual(len(fixture.calls), 1)

    def test_tls_certificate_failure_never_falls_back_but_handshake_failure_does(self):
        fixture = self.fixture()
        gateway = self.route_urls(["https://127.0.0.1:9/v1",
                                   f"http://127.0.0.1:{fixture.server_port}/v1"])
        def cert_failure(conn):
            raise ssl.SSLCertVerificationError("fixture certificate failure")
        with patch.object(http.client.HTTPSConnection, "connect", autospec=True) as connect:
            connect.side_effect = cert_failure
            self.assertEqual(self.request(gateway)[0], 502)
        self.assertEqual(fixture.calls, [])
        def handshake_failure(conn):
            raise ssl.SSLError("fixture handshake failure")
        with patch.object(http.client.HTTPSConnection, "connect", autospec=True) as connect:
            connect.side_effect = handshake_failure
            self.assertEqual(self.request(gateway), (200, None, SSE))
        self.assertEqual(len(fixture.calls), 1)

    def test_sse_is_streamed_incrementally(self):
        fixture = self.fixture(); fixture.sse_delay = 0.6
        gateway = self.route(fixture.server_port)
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            started = time.monotonic()
            conn.request("POST", "/v1/chat/completions", b'{"stream":true}',
                         {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
            response = conn.getresponse()
            first = response.readline()
            elapsed = time.monotonic() - started
            rest = response.read()
        finally:
            conn.close()
        self.assertEqual(first, b'data: {"n":1}\n')
        self.assertLess(elapsed, 0.45)
        self.assertIn(b'"n":2', rest)

    def test_mid_response_drop_is_not_replayed(self):
        primary, secondary = self.fixture(), self.fixture()
        primary.partial = True
        gateway = self.route(primary.server_port, secondary.server_port)
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            conn.request("POST", "/v1/chat/completions", b'{"stream":true}',
                         {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
            response = conn.getresponse()
            try:
                received = response.read()
            except http.client.IncompleteRead as exc:
                received = exc.partial
        finally:
            conn.close()
        self.assertIn(b"partial", received)
        self.assertEqual(len(primary.calls), 1)
        self.assertEqual(secondary.calls, [])

    def test_client_disconnect_mid_sse_does_not_replay_or_wedge_gateway(self):
        primary, secondary = self.fixture(), self.fixture()
        primary.sse_delay = 0.5
        gateway = self.route(primary.server_port, secondary.server_port)
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        conn.request("POST", "/v1/chat/completions", b'{"stream":true}',
                     {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.readline(), b'data: {"n":1}\n')
        conn.close()
        time.sleep(0.8)
        self.assertEqual(secondary.calls, [])
        health = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            health.request("GET", "/healthz?probe=1")
            self.assertEqual(health.getresponse().status, 200)
        finally:
            health.close()

    def test_auth_framing_and_body_guards_stay_local(self):
        fixture = self.fixture()
        gateway = self.route(fixture.server_port)
        def raw(headers, body=b"{}"):
            conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
            try:
                conn.request("POST", "/v1/chat/completions", body, headers)
                response = conn.getresponse(); response.read(); return response.status
            finally:
                conn.close()
        self.assertEqual(raw({"Content-Type": "application/json"}), 401)
        self.assertEqual(raw({"Authorization": "Bearer " + KEY,
                              "Content-Type": "text/plain"}), 415)
        conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
        try:
            conn.putrequest("POST", "/v1/chat/completions")
            conn.putheader("Authorization", "Bearer " + KEY)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(MOD["MAX_BODY"] + 1))
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 413)
        finally:
            conn.close()
        self.assertEqual(fixture.calls, [])

    def test_timeout_configuration_is_bounded(self):
        with patch.dict(os.environ, {"ASANAGI_CONNECT_TIMEOUT": "7",
                                     "ASANAGI_UPSTREAM_TIMEOUT": "120"}):
            gateway = MOD["Gateway"](("127.0.0.1", 0), KEY, [])
            try:
                self.assertEqual((gateway.connect_timeout, gateway.upstream_timeout), (7.0, 120.0))
            finally:
                gateway.server_close()
        with patch.dict(os.environ, {"ASANAGI_CONNECT_TIMEOUT": "9999"}):
            with self.assertRaises(ValueError):
                MOD["Gateway"](("127.0.0.1", 0), KEY, [])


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
            self.assertIn(f"ASANAGI CODE installer v{VERSION}", installed.stdout.decode())
            self.assertIn(f"Installing V{VERSION}", installed.stdout.decode())
            self.assertIn("Patch for:", installed.stdout.decode())
            binary = dest / "asanagi-gateway.pyz"
            first = binary.read_bytes()
            inode = binary.stat().st_ino
            repeat = run(ROOT / "install.sh")
            self.assertEqual(repeat.returncode, 0)
            self.assertIn(b"Already installed", repeat.stdout)
            self.assertIn(f"Installing V{VERSION}".encode(), repeat.stdout)
            self.assertEqual(subprocess.check_output(["python3", str(binary), "--version"]), f"{VERSION}\n".encode())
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
            self.assertEqual(sorted(p.name for p in dest.iterdir()), ["asanagi", "asanagi-gateway.pyz"])


    def test_migrates_old_launcher_and_runs_serve_with_scoped_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            dest = work / "bin"
            dest.mkdir()
            launcher = dest / "asanagi"
            old = "#!/bin/bash\n# Asanagi Code — PRoot launcher\nfi\n"
            launcher.write_text(old)
            opencode = dest / "opencode"
            opencode.write_text("""#!/usr/bin/env python3
import json, os, sys, urllib.request
assert sys.argv[1:] == ['serve', '--hostname', '127.0.0.1']
assert 'TEST_UPSTREAM_KEY' not in os.environ
with open(os.environ['OPENCODE_CONFIG']) as f:
    profile = json.load(f)
assert profile['model'] == 'asanagi-authorized/model-fixture'
base = profile['providers']['asanagi-authorized']['settings']['baseURL']
with urllib.request.urlopen(base.removesuffix('/v1') + '/healthz', timeout=2) as r:
    assert json.load(r)['inference_verified'] is False
print('serve fixture reached the live session gateway')
""")
            opencode.chmod(0o700)
            env = {**os.environ, "HOME": str(work), "ASANAGI_INSTALL_DIR": str(dest),
                   "PATH": str(dest) + os.pathsep + os.environ["PATH"],
                   "ASANAGI_MODEL": "model-fixture", "ASANAGI_CLIENT_GATEWAY_PORT": "0",
                   "ASANAGI_UPSTREAMS": '[{"url":"https://authorized.example/v1","key_env":"TEST_UPSTREAM_KEY"}]',
                   "TEST_UPSTREAM_KEY": "synthetic-key"}
            install = lambda: subprocess.run(["bash", str(ROOT / "install.sh")], env=env,
                                              capture_output=True, timeout=15)
            self.assertEqual(install().returncode, 0)
            self.assertEqual([p.read_text() for p in dest.glob("asanagi.legacy.*")], [old])
            self.assertEqual(install().returncode, 0)
            self.assertEqual(len(list(dest.glob("asanagi.legacy.*"))), 1)
            result = subprocess.run([str(launcher), "serve"], env=env, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"serve fixture reached the live session gateway", result.stdout)

    def test_unrecognized_launcher_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            launcher = dest / "asanagi"
            launcher.write_text("unrelated launcher")
            result = subprocess.run(["bash", str(ROOT / "install.sh")], timeout=10, capture_output=True,
                                    env={**os.environ, "ASANAGI_INSTALL_DIR": str(dest)})
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(launcher.read_text(), "unrelated launcher")
            self.assertFalse((dest / "asanagi-gateway.pyz").exists())

    def run_installer(self, dest, home, extra_env=None, script=None):
        env = {**os.environ, "HOME": str(home), "ASANAGI_INSTALL_DIR": str(dest),
               **(extra_env or {})}
        return subprocess.run(["bash", str(script or ROOT / "install.sh")],
                              env=env, capture_output=True, timeout=20)

    def test_foreign_bundle_and_symlinks_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory); dest = work / "bin"; dest.mkdir()
            foreign = dest / "asanagi-gateway.pyz"
            foreign.write_bytes(b"foreign file, do not touch")
            result = self.run_installer(dest, work)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(foreign.read_bytes(), b"foreign file, do not touch")
            foreign.unlink()
            victim = work / "victim"; victim.write_text("victim")
            (dest / "asanagi-gateway.pyz").symlink_to(victim)
            self.assertNotEqual(self.run_installer(dest, work).returncode, 0)
            self.assertEqual(victim.read_text(), "victim")
            (dest / "asanagi-gateway.pyz").unlink()
            (dest / "asanagi").symlink_to(victim)
            self.assertNotEqual(self.run_installer(dest, work).returncode, 0)
            self.assertEqual(victim.read_text(), "victim")

    def test_bundle_is_deterministic_across_source_mtimes_and_launcher_symlink_works(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "src"; (source / "gateway/authorized").mkdir(parents=True)
            shutil.copy(ROOT / "install.sh", source / "install.sh")
            shutil.copy(ROOT / "gateway/authorized/__main__.py",
                        source / "gateway/authorized/__main__.py")
            dest = work / "bin"
            self.assertEqual(self.run_installer(dest, work, script=source / "install.sh").returncode, 0)
            binary = dest / "asanagi-gateway.pyz"
            inode, payload = binary.stat().st_ino, binary.read_bytes()
            future = time.time() + 100000
            os.utime(source / "gateway/authorized/__main__.py", (future, future))
            repeat = self.run_installer(dest, work, script=source / "install.sh")
            self.assertEqual(repeat.returncode, 0)
            self.assertIn(b"Already installed", repeat.stdout)
            self.assertEqual((binary.stat().st_ino, binary.read_bytes()), (inode, payload))
            link_dir = work / "linkbin"; link_dir.mkdir()
            link = link_dir / "asanagi"; link.symlink_to(dest / "asanagi")
            help_run = subprocess.run([str(link), "--help"], capture_output=True, timeout=10)
            self.assertEqual(help_run.returncode, 0, help_run.stderr)
            self.assertIn(b"Usage: asanagi", help_run.stdout)

    def test_home_and_install_ref_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory); dest = work / "bin"
            env = {k: v for k, v in os.environ.items() if k != "HOME"}
            env.pop("ASANAGI_INSTALL_DIR", None)
            missing_home = subprocess.run(["bash", str(ROOT / "install.sh")], env=env,
                                          capture_output=True, timeout=10, cwd=work)
            self.assertNotEqual(missing_home.returncode, 0)
            self.assertIn(b"HOME is not set", missing_home.stderr)
            # Pipe mode (bash -s) must reject a hostile ref before any clone.
            piped = subprocess.run(
                ["bash", "-s"], input=(ROOT / "install.sh").read_bytes(), cwd=work,
                env={**env, "HOME": str(work), "ASANAGI_INSTALL_DIR": str(dest),
                     "ASANAGI_INSTALL_REF": "--upload-pack=evil"},
                capture_output=True, timeout=10)
            self.assertNotEqual(piped.returncode, 0)
            self.assertIn(b"branch or tag", piped.stderr)
            self.assertFalse(dest.exists())

    def test_opencode_examples_are_authorized_only(self):
        for relative in ("opencode.example.jsonc", "gateway/opencode.example.jsonc"):
            with self.subTest(relative=relative):
                profile = json.loads((ROOT / relative).read_text())
                provider = profile["providers"]["asanagi-authorized"]
                self.assertEqual(provider["settings"]["baseURL"], "http://127.0.0.1:8123/v1")
                self.assertEqual(provider["settings"]["apiKey"], "{env:ASANAGI_GATEWAY_KEY}")
                self.assertEqual(list(provider["models"]), ["your-model-id"])
                self.assertNotIn("permission", profile)


if __name__ == "__main__":
    unittest.main()
