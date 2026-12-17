"""Launcher integration tests: existing OpenCode config must be reused.

These run the installed `asanagi` launcher as a subprocess with a temporary
HOME, a fake `opencode` on PATH, and a mock upstream. No live inference.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]

FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys, urllib.request
record = {"argv": sys.argv[1:],
          "env_has_provider_key": any(k in os.environ for k in
              ("TEST_PROVIDER_KEY", "ASANAGI_PROVIDER_API_KEY",
               "ASANAGI_INTERACTIVE_PROVIDER_KEY", "ASANAGI_UPSTREAMS"))}
if os.environ.get("FAKE_EXPECT_DIRECT"):
    assert "ASANAGI_CLIENT_GATEWAY_KEY" not in os.environ
    record["config_path"] = os.environ.get("OPENCODE_CONFIG")
    with open(os.environ["FAKE_RECORD"], "w") as f:
        json.dump(record, f)
    sys.exit(0)
with open(os.environ["OPENCODE_CONFIG"]) as f:
    profile = json.load(f)
record["profile"] = profile
provider = next(iter(profile["providers"].values()))
base = provider["settings"]["baseURL"]
if sys.argv[1:2] == ["run"]:
    request = urllib.request.Request(
        base + "/chat/completions", data=b'{"stream":false}',
        headers={"Authorization": "Bearer " + os.environ["ASANAGI_CLIENT_GATEWAY_KEY"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        record["chat_status"] = response.status
        record["chat_body"] = response.read().decode()
else:
    with urllib.request.urlopen(base.removesuffix("/v1") + "/healthz", timeout=5) as r:
        record["health"] = json.load(r)
with open(os.environ["FAKE_RECORD"], "w") as f:
    json.dump(record, f)
print("fake opencode ok")
"""


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            body = json.dumps({"status": "listening",
                               "service": "asanagi-authorized-gateway",
                               "version": "0.3.2", "inference_verified": False}).encode()
        else:
            body = b'{"data":[{"id":"model-a"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.calls.append((self.headers.get("Authorization"), self.path,
                                  self.rfile.read(int(self.headers["Content-Length"]))))
        body = b'{"choices":[{"message":{"content":"OK"}}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LauncherIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        fake = self.bin / "opencode"
        fake.write_text(FAKE_OPENCODE)
        fake.chmod(0o700)
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.calls = []
        worker = threading.Thread(target=self.upstream.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(lambda: (self.upstream.shutdown(), self.upstream.server_close()))
        self.upstream_url = f"http://127.0.0.1:{self.upstream.server_port}/v1"
        # Closed loopback ports for local-gateway probes unless a test opts in.
        self.closed = []
        ports = []
        for _ in range(2):
            sock = socket.socket(); sock.bind(("127.0.0.1", 0))
            self.closed.append(sock); ports.append(sock.getsockname()[1])
        self.addCleanup(lambda: [s.close() for s in self.closed])
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("ASANAGI_") and k != "OPENCODE_CONFIG"}
        self.env.update({
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "FAKE_RECORD": str(self.home / "record.json"),
            "ASANAGI_INSTALL_DIR": str(self.bin),
            "ASANAGI_LOCAL_GATEWAY_PORT": str(ports[0]),
            "ASANAGI_LEGACY_ENGINE_PORT": str(ports[1]),
        })
        install = subprocess.run(["bash", str(ROOT / "install.sh")], env=self.env,
                                 capture_output=True, timeout=20)
        self.assertEqual(install.returncode, 0, install.stderr)
        self.install_output = install.stdout.decode() + install.stderr.decode()

    def write_opencode_config(self, text):
        path = self.home / ".config/opencode/opencode.jsonc"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_launcher(self, args=("run", "say ok"), stdin="", extra_env=None):
        env = {**self.env, **(extra_env or {})}
        return subprocess.run([str(self.bin / "asanagi"), *args], env=env, input=stdin,
                              capture_output=True, text=True, timeout=20)

    def record(self):
        return json.loads((self.home / "record.json").read_text())

    def saved_config(self):
        return json.loads((self.home / ".config/asanagi/config.json").read_text())

    def test_existing_opencode_config_reused_without_any_prompt(self):
        config = self.write_opencode_config("""{
          // existing user setup, with comments and a trailing comma
          "model": "myprov/model-a",
          "providers": {"myprov": {
            "settings": {"baseURL": "%s", "apiKey": "{env:TEST_PROVIDER_KEY}"},
            "models": {"model-a": {}, "model-b": {}},
          }},
        }""" % self.upstream_url)
        before = config.read_bytes()
        result = self.run_launcher(extra_env={"TEST_PROVIDER_KEY": "provider-secret-1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("base URL", result.stdout + result.stderr)
        self.assertIn("reusing provider 'myprov'", result.stderr)
        record = self.record()
        self.assertEqual(record["profile"]["model"], "myprov/model-a")
        self.assertEqual(sorted(record["profile"]["providers"]["myprov"]["models"]),
                         ["model-a", "model-b"])
        self.assertFalse(record["env_has_provider_key"])
        self.assertEqual(self.upstream.calls[0][0], "Bearer provider-secret-1")
        self.assertEqual(config.read_bytes(), before)
        self.assertNotIn("provider-secret-1", result.stdout + result.stderr)
        self.assertNotIn("provider-secret-1", json.dumps(self.saved_config()))
        self.assertEqual(self.saved_config()["key_env"], "TEST_PROVIDER_KEY")

    def test_serve_with_no_provider_runs_opencode_without_prompt(self):
        result = self.run_launcher(args=("serve", "--port", "4097"),
                                   extra_env={"FAKE_EXPECT_DIRECT": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout + result.stderr
        self.assertIn("Starting OpenCode directly", output)
        self.assertNotIn("base URL", output)
        self.assertNotIn("API key", output)
        self.assertIsNone(self.record()["config_path"])
        self.assertEqual(self.record()["argv"],
                         ["serve", "--port", "4097", "--hostname", "127.0.0.1"])

    def test_serve_with_legacy_only_preserves_opencode_config(self):
        config = self.write_opencode_config(json.dumps({"provider": {"asanagi": {
            "options": {"baseURL": "http://127.0.0.1:8123/v1"}}}}))
        before = config.read_bytes()
        result = self.run_launcher(args=("serve",), extra_env={
            "FAKE_EXPECT_DIRECT": "1", "OPENCODE_CONFIG": str(config)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("base URL", result.stdout + result.stderr)
        self.assertEqual(self.record()["config_path"], str(config))
        self.assertEqual(config.read_bytes(), before)

    def test_serve_with_missing_key_does_not_prompt(self):
        self.write_opencode_config(json.dumps({"providers": {"myprov": {
            "settings": {"baseURL": self.upstream_url,
                         "apiKey": "{env:ASANAGI_TEST_UNSET_KEY}"},
            "models": {"model-a": {}}}}}))
        result = self.run_launcher(args=("serve",), extra_env={"FAKE_EXPECT_DIRECT": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Starting OpenCode directly", result.stderr)
        self.assertNotIn("API key", result.stdout + result.stderr)

    def test_explicit_gateway_setup_can_still_prompt(self):
        result = self.run_launcher(args=("serve", "--gateway"),
                                   stdin=f"{self.upstream_url}\nmodel-a\nentered-secret\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("base URL", result.stdout + result.stderr)
        self.assertEqual(self.record()["argv"], ["serve", "--hostname", "127.0.0.1"])
        self.assertEqual(self.record()["health"]["service"], "asanagi-authorized-gateway")

    def test_saved_asanagi_config_reused_without_prompt(self):
        saved = self.home / ".config/asanagi/config.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps({"version": 1, "provider_id": "savedprov",
                                     "upstream_url": self.upstream_url,
                                     "model": "model-a", "key_env": "TEST_PROVIDER_KEY"}))
        result = self.run_launcher(args=("serve",),
                                   extra_env={"TEST_PROVIDER_KEY": "provider-secret-2"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("base URL", result.stdout + result.stderr)
        self.assertEqual(self.record()["profile"]["model"], "savedprov/model-a")
        self.assertEqual(self.record()["health"]["service"], "asanagi-authorized-gateway")

    def test_legacy_only_profile_prompts_once_then_reuses_saved_settings(self):
        config = self.write_opencode_config(json.dumps({
            "model": "asanagi/deepseek-v4.1-flash-free",
            "providers": {"asanagi": {
                "settings": {"baseURL": "http://127.0.0.1:8123/v1"},
                "models": {"deepseek-v4.1-flash-free": {}}}}}))
        before = config.read_bytes()
        stdin = f"{self.upstream_url}\nmodel-x\nentered-secret\n"
        first = self.run_launcher(stdin=stdin)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("local gateway", first.stderr)
        self.assertIn("preserved untouched", first.stderr)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(self.record()["profile"]["model"], "asanagi/model-x")
        self.assertEqual(self.upstream.calls[-1][0], "Bearer entered-secret")
        saved = self.saved_config()
        self.assertEqual((saved["upstream_url"], saved["model"]),
                         (self.upstream_url, "model-x"))
        self.assertNotIn("entered-secret", json.dumps(saved))
        # Second run: no URL/model prompt; key comes from the named env var.
        second = self.run_launcher(extra_env={"ASANAGI_PROVIDER_API_KEY": "provider-secret-3"})
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("base URL", second.stdout + second.stderr)
        self.assertEqual(self.upstream.calls[-1][0], "Bearer provider-secret-3")
        self.assertEqual(config.read_bytes(), before)

    def test_missing_config_prompts_once_and_saves_non_secret_settings(self):
        stdin = f"{self.upstream_url}\nmodel-a\nentered-secret\n"
        result = self.run_launcher(stdin=stdin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no existing provider configuration", result.stderr)
        self.assertEqual(self.saved_config()["model"], "model-a")
        self.assertNotIn("entered-secret", json.dumps(self.saved_config()))

    def test_invalid_opencode_config_warns_and_continues_without_traceback(self):
        config = self.write_opencode_config("{not json at all")
        before = config.read_bytes()
        stdin = f"{self.upstream_url}\nmodel-a\nentered-secret\n"
        result = self.run_launcher(stdin=stdin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not be parsed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(config.read_bytes(), before)

    def test_unreachable_configured_endpoint_offers_replacement_or_exit(self):
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            dead_url = f"http://127.0.0.1:{closed.getsockname()[1]}/v1"
            self.write_opencode_config(json.dumps({
                "model": "myprov/model-a",
                "providers": {"myprov": {
                    "settings": {"baseURL": dead_url,
                                 "apiKey": "{env:TEST_PROVIDER_KEY}"},
                    "models": {"model-a": {}}}}}))
            env = {"TEST_PROVIDER_KEY": "provider-secret-4"}
            refused = self.run_launcher(stdin="\n", extra_env=env)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("unreachable", refused.stderr)
            self.assertNotIn("Traceback", refused.stderr)
            replaced = self.run_launcher(stdin=self.upstream_url + "\n", extra_env=env)
            self.assertEqual(replaced.returncode, 0, replaced.stderr)
            self.assertEqual(self.saved_config()["upstream_url"], self.upstream_url)

    def test_plaintext_key_in_config_is_never_copied(self):
        self.write_opencode_config(json.dumps({
            "model": "myprov/model-a",
            "providers": {"myprov": {
                "settings": {"baseURL": self.upstream_url,
                             "apiKey": "plaintext-sentinel-secret"},
                "models": {"model-a": {}}}}}))
        result = self.run_launcher(stdin="entered-secret\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("will not be copied", result.stderr)
        self.assertNotIn("plaintext-sentinel-secret", result.stdout + result.stderr)
        self.assertNotIn("plaintext-sentinel-secret", json.dumps(self.saved_config()))
        self.assertNotIn("plaintext-sentinel-secret", json.dumps(self.record()))
        self.assertEqual(self.upstream.calls[-1][0], "Bearer entered-secret")

    def test_multiple_providers_non_tty_is_deterministic(self):
        provider = lambda model: {"settings": {"baseURL": self.upstream_url,
                                               "apiKey": "{env:TEST_PROVIDER_KEY}"},
                                  "models": {model: {}}}
        self.write_opencode_config(json.dumps(
            {"providers": {"zzz": provider("model-z"), "aaa": provider("model-a")}}))
        result = self.run_launcher(extra_env={"TEST_PROVIDER_KEY": "provider-secret-5"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("deterministically", result.stderr)
        self.assertEqual(self.record()["profile"]["model"], "aaa/model-a")

    def test_running_authorized_gateway_and_legacy_engine_are_detected(self):
        self.write_opencode_config(json.dumps({
            "model": "myprov/model-a",
            "providers": {"myprov": {
                "settings": {"baseURL": self.upstream_url,
                             "apiKey": "{env:TEST_PROVIDER_KEY}"},
                "models": {"model-a": {}}}}}))
        legacy = socket.socket(); legacy.bind(("127.0.0.1", 0)); legacy.listen(1)
        self.addCleanup(legacy.close)
        result = self.run_launcher(args=("serve",), extra_env={
            "TEST_PROVIDER_KEY": "provider-secret-6",
            # The mock upstream doubles as the already-running gateway healthz.
            "ASANAGI_LOCAL_GATEWAY_PORT": str(self.upstream.server_port),
            "ASANAGI_CLIENT_GATEWAY_PORT": str(self.upstream.server_port),
            "ASANAGI_LEGACY_ENGINE_PORT": str(legacy.getsockname()[1]),
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already listening", result.stderr)
        self.assertIn("legacy engine on", result.stderr)
        self.assertIn("ignored", result.stderr)

    def test_installer_detects_and_preserves_existing_configuration(self):
        config = self.write_opencode_config('{"existing":"preserve-me"}')
        saved = self.home / ".config/asanagi/config.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text('{"existing":"saved"}')
        for _ in range(2):
            result = subprocess.run(["bash", str(ROOT / "install.sh")], env=self.env,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Existing OpenCode configuration detected", result.stdout)
            self.assertIn("Saved Asanagi settings detected", result.stdout)
            self.assertEqual(config.read_text(), '{"existing":"preserve-me"}')
            preserved = json.loads(saved.read_text())
            self.assertEqual(preserved["existing"], "saved")
            self.assertIn(preserved["install_mode"], ("authorized", "original"))


if __name__ == "__main__":
    unittest.main()
