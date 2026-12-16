"""Installer menu / original musl mode / 8085 discovery repair tests.

Subprocess tests with a temporary HOME, fake OpenCode, mock upstream, and a
fixture CLI tarball. No ARM64 binary is executed and no live inference runs.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
FAKE_CLI = "#!/bin/sh\necho 'opencode 2.2.7'\n"
FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys, urllib.request
with open(os.environ["OPENCODE_CONFIG"]) as f:
    profile = json.load(f)
provider = next(iter(profile["providers"].values()))
base = provider["settings"]["baseURL"]
if sys.argv[1:2] == ["run"]:
    request = urllib.request.Request(
        base + "/chat/completions", data=b'{"stream":false}',
        headers={"Authorization": "Bearer " + os.environ["ASANAGI_CLIENT_GATEWAY_KEY"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        body = response.read().decode()
    record = {"profile": profile, "chat_body": body}
else:
    record = {"profile": profile}
with open(os.environ["FAKE_RECORD"], "w") as f:
    json.dump(record, f)
print("fake opencode ok")
"""


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b'{"data":[{"id":"model-a"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b'{"choices":[{"message":{"content":"OK"}}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class InstallerModes(unittest.TestCase):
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
        worker = threading.Thread(target=self.upstream.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(lambda: (self.upstream.shutdown(), self.upstream.server_close()))
        self.upstream_url = f"http://127.0.0.1:{self.upstream.server_port}/v1"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("ASANAGI_") and k != "OPENCODE_CONFIG"}
        self.env.update({
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "FAKE_RECORD": str(self.home / "record.json"),
            "ASANAGI_INSTALL_DIR": str(self.bin),
            "ASANAGI_LOCAL_GATEWAY_PORT": str(free_port()),
            "ASANAGI_LEGACY_ENGINE_PORT": str(free_port()),
            "ASANAGI_STATE_DIR": str(self.home / "state"),
        })
        # Fixture musl CLI tarball (a shell script standing in for the binary).
        self.tarball = self.home / "cli.tar.gz"
        with tarfile.open(self.tarball, "w:gz") as tar:
            info = tarfile.TarInfo("opencode")
            data = FAKE_CLI.encode()
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        self.tarball_sha = hashlib.sha256(self.tarball.read_bytes()).hexdigest()
        self.runtime = self.home / "musl"
        self.runtime.mkdir()
        (self.runtime / "libstdc++.so.6").write_bytes(b"fixture")
        (self.runtime / "libgcc_s.so.1").write_bytes(b"fixture")

    def install(self, args=(), stdin="", extra_env=None):
        env = {**self.env, **(extra_env or {})}
        return subprocess.run(["bash", str(ROOT / "install.sh"), *args], env=env,
                              input=stdin, capture_output=True, text=True, timeout=30)

    def original_env(self, **overrides):
        env = {"ASANAGI_ARCH": "aarch64", "ASANAGI_ENV": "termux",
               "ASANAGI_CLI_TARBALL": str(self.tarball),
               "ASANAGI_CLI_SHA256": self.tarball_sha,
               "ASANAGI_MUSL_RUNTIME_DIR": str(self.runtime),
               "PREFIX": str(self.home / "prefix")}
        env.update(overrides)
        return env

    def saved(self):
        return json.loads((self.home / ".config/asanagi/config.json").read_text())

    def write_saved(self, data):
        path = self.home / ".config/asanagi/config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    def write_opencode(self, data):
        path = self.home / ".config/opencode/opencode.jsonc"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    def launcher(self, args, stdin="", extra_env=None):
        env = {**self.env, **(extra_env or {})}
        return subprocess.run([str(self.bin / "asanagi"), *args], env=env,
                              input=stdin, capture_output=True, text=True, timeout=30)

    def test_menu_exit_and_authorized_choice(self):
        exited = self.install(stdin="5\n", extra_env={"ASANAGI_INSTALL_MENU": "1"})
        self.assertEqual(exited.returncode, 0, exited.stderr)
        self.assertIn("Original Asanagi installation", exited.stdout)
        self.assertFalse((self.bin / "asanagi").exists())
        chosen = self.install(stdin="2\n", extra_env={"ASANAGI_INSTALL_MENU": "1"})
        self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.assertEqual(self.saved()["install_mode"], "authorized")

    def test_original_mode_installs_musl_cli_and_merges_provider(self):
        self.write_saved({"version": 1, "provider_id": "asanagi",
                          "upstream_url": self.upstream_url, "model": "model-a",
                          "key_env": "TEST_PROVIDER_KEY"})
        config = self.write_opencode({"providers": {"other": {
            "settings": {"baseURL": "https://example.invalid/v1"},
            "models": {"keep-me": {}}}}})
        result = self.install(stdin="1\n", extra_env={
            **self.original_env(), "ASANAGI_INSTALL_MENU": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        cli = self.home / ".local/share/asanagi/cli/opencode"
        self.assertTrue(os.access(cli, os.X_OK))
        self.assertEqual((cli.parent / "VERSION").read_text().strip(), "2.2.7")
        self.assertIn(self.tarball_sha, (cli.parent / "SHA256").read_text())
        self.assertTrue((self.runtime / "ld-musl-aarch64.so.1").exists())
        saved = self.saved()
        self.assertEqual(saved["install_mode"], "original")
        self.assertEqual(saved["cli_path"], str(cli))
        self.assertEqual(saved["upstream_url"], self.upstream_url)
        merged = json.loads(config.read_text())
        self.assertIn("other", merged["providers"])
        self.assertEqual(merged["providers"]["asanagi"]["settings"]["baseURL"],
                         "http://127.0.0.1:8123/v1")
        self.assertTrue(Path(str(config) + ".bak-asanagi").exists())
        # Repeat + update are idempotent and respect the saved mode.
        for args in (("--mode", "original"), ("--mode", "update")):
            again = self.install(args=args, extra_env=self.original_env())
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn("already installed", again.stdout)
            self.assertEqual(json.loads(config.read_text()), merged)

    def test_original_mode_checksum_mismatch_and_wrong_arch_fail_safely(self):
        bad = self.install(args=("--mode", "original"), extra_env=self.original_env(
            ASANAGI_CLI_SHA256="0" * 64))
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("checksum mismatch", bad.stderr)
        self.assertFalse((self.home / ".local/share/asanagi/cli/opencode").exists())
        wrong = self.install(args=("--mode", "original"),
                             extra_env=self.original_env(ASANAGI_ARCH="x86_64"))
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("requires ARM64", wrong.stderr)

    def test_proot_original_detection_via_env(self):
        result = self.install(extra_env=self.original_env(ASANAGI_ENV="proot"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("original integrated installation", result.stdout)
        self.assertEqual(self.saved()["install_mode"], "original")

    def test_8085_bridge_profile_is_not_chosen_as_upstream(self):
        self.assertEqual(self.install().returncode, 0)
        config = self.write_opencode({
            "model": "openrouter/claude-x",
            "providers": {
                "asanagi": {"settings": {"baseURL": "http://127.0.0.1:8123/v1"},
                            "models": {"deepseek-v4.1-flash-free": {}}},
                "openrouter": {"settings": {"baseURL": "http://127.0.0.1:8085/v1"},
                               "models": {"claude-x": {}}}}})
        before = config.read_bytes()
        result = self.launcher(("run", "say ok"),
                               stdin=f"{self.upstream_url}\nentered-secret\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("legacy OpenRouter bridge", result.stderr)
        self.assertNotIn("8085/v1 is unreachable", result.stderr)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(self.saved()["upstream_url"], self.upstream_url)
        self.assertEqual(self.saved()["model"], "claude-x")
        second = self.launcher(("run", "say ok"),
                                extra_env={"ASANAGI_PROVIDER_API_KEY": "secret-2"})
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("base URL", second.stdout + second.stderr)

    def test_saved_8085_upstream_repaired_by_launcher_and_installer(self):
        self.assertEqual(self.install().returncode, 0)
        saved_path = self.write_saved({
            "version": 1, "provider_id": "openrouter",
            "upstream_url": "http://127.0.0.1:8085/v1", "model": "claude-x",
            "key_env": "TEST_PROVIDER_KEY", "install_mode": "original"})
        doctor = self.launcher(("doctor",))
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertIn("legacy (legacy OpenRouter bridge)", doctor.stdout)
        repair = self.launcher(("repair",))
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self.assertIn("repaired: invalid saved upstream removed", repair.stdout)
        kept = self.saved()
        self.assertNotIn("upstream_url", kept)
        self.assertEqual((kept["provider_id"], kept["model"], kept["install_mode"]),
                         ("openrouter", "claude-x", "original"))
        self.assertTrue(Path(str(saved_path) + ".bak").exists())
        # Installer repair mode also fixes a reintroduced bad saved upstream.
        self.write_saved({"version": 1, "provider_id": "openrouter",
                          "upstream_url": "http://127.0.0.1:8085/v1",
                          "model": "claude-x", "install_mode": "authorized"})
        result = self.install(args=("--mode", "repair"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("repaired: invalid saved upstream removed", result.stdout)
        self.assertNotIn("upstream_url", self.saved())

    def test_gateway_supervisor_start_status_stop(self):
        self.assertEqual(self.install().returncode, 0)
        self.write_saved({"version": 1, "provider_id": "savedprov",
                          "upstream_url": self.upstream_url, "model": "model-a",
                          "key_env": "TEST_PROVIDER_KEY"})
        port = str(free_port())
        env = {"TEST_PROVIDER_KEY": "supervisor-secret",
               "ASANAGI_LOCAL_GATEWAY_PORT": port}
        try:
            started = self.launcher(("gateway", "start"), extra_env=env)
            self.assertEqual(started.returncode, 0, started.stderr)
            self.assertIn(f"listening on 127.0.0.1:{port}", started.stdout)
            status = self.launcher(("gateway", "status"), extra_env=env)
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertIn("listening", status.stdout)
            self.assertNotIn("supervisor-secret", started.stdout + status.stdout)
        finally:
            stopped = self.launcher(("gateway", "stop"), extra_env=env)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)


if __name__ == "__main__":
    unittest.main()
