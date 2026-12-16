"""Loopback gateway for user-configured, authorized OpenAI-compatible APIs."""
import argparse
import getpass
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import warnings
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROUTES = {"/v1/models": "GET", "/v1/chat/completions": "POST"}
MAX_BODY = 8 * 1024 * 1024
MAX_UPSTREAMS = 3
VERSION = "0.3.1"
PATCH_SUMMARY = "Authorized gateway repair: query routing, safe header forwarding, TLS-aware pre-request fallback, configurable timeouts, deterministic idempotent installer."
# Only these client headers are forwarded upstream. Authorization is replaced
# with the configured provider credential; the gateway key never leaves loopback.
REQUEST_HEADERS = ("Accept", "Accept-Language", "User-Agent", "OpenAI-Beta",
                   "OpenAI-Organization", "OpenAI-Project", "X-Request-Id",
                   "HTTP-Referer", "X-Title")
RESPONSE_HEADERS = ("Content-Type", "Content-Encoding", "Retry-After",
                    "X-Request-Id", "OpenAI-Processing-Ms",
                    "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset",
                    "RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset")


def _timeout_env(name, default, low, high):
    raw = os.environ.get(name, "")
    if not raw:
        return float(default)
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high} seconds")
    return value


def _safe_header(value):
    return bool(value) and len(value) <= 1024 and not any(c in value for c in "\r\n\0")


def upstreams(spec, gateway_port):
    values = json.loads(spec)
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_UPSTREAMS:
        raise ValueError("configure one to three authorized upstreams")
    entries = []
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("url"), str):
            raise ValueError("each upstream requires a URL")
        u = urlsplit(value["url"])
        if (not u.hostname or u.username or u.password or u.query or u.fragment
                or not re.fullmatch(r"/(?:[A-Za-z0-9_.-]+/)*v1/?", u.path)
                or any(part in (".", "..") for part in u.path.split("/"))):
            raise ValueError("upstream must be a base URL ending in /v1")
        try:
            port = u.port
        except ValueError:
            raise ValueError("upstream URL has an invalid port") from None
        loopback = u.hostname in ("127.0.0.1", "::1")
        if u.scheme != "https" and not (u.scheme == "http" and loopback):
            raise ValueError("upstreams require HTTPS except literal loopback")
        if loopback and (port or (443 if u.scheme == "https" else 80)) in (8123, 8125, gateway_port):
            raise ValueError("upstream cannot point back at an Asanagi gateway port")
        key_var = value.get("key_env")
        if key_var is not None and (not isinstance(key_var, str)
                                    or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_var)):
            raise ValueError("key_env must be an environment variable name")
        key = os.environ.get(key_var) if key_var else None
        if (key_var or not loopback) and (
                not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
            raise ValueError("missing or invalid upstream credential environment variable")
        entries.append((u, key))
    return entries


class Gateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, key, entries, connect_timeout=None, upstream_timeout=None):
        self.key = key.encode("ascii")
        self.entries = entries
        # Mobile networks and slow DNS need more than a few seconds to connect;
        # long model thinking needs a generous idle window between SSE chunks.
        self.connect_timeout = (_timeout_env("ASANAGI_CONNECT_TIMEOUT", 10, 1, 60)
                                if connect_timeout is None else connect_timeout)
        self.upstream_timeout = (_timeout_env("ASANAGI_UPSTREAM_TIMEOUT", 300, 10, 1800)
                                 if upstream_timeout is None else upstream_timeout)
        self.capacity = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.capacity.acquire(blocking=False):
            try:
                request.settimeout(0.5)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.capacity.release()
            raise

    def handle_error(self, request, address):
        pass  # Client disconnects are routine; never log tracebacks or secrets.

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.capacity.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AsanagiAuthorized"

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *args):
        pass  # Never log URLs, prompts, headers, credentials or response bodies.

    def local(self, status, payload):
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def do_GET(self):
        if urlsplit(self.path).path == "/healthz":
            return self.local(200, {"status": "listening", "inference_verified": False})
        return self.forward("GET")

    def do_POST(self):
        return self.forward("POST")

    def forward(self, method):
        split = urlsplit(self.path)
        route = split.path
        if ROUTES.get(route) != method:
            return self.local(404, {"error": "unsupported route or method"})
        provided = self.headers.get("Authorization", "").encode("utf-8")
        if not hmac.compare_digest(provided, b"Bearer " + self.server.key):
            return self.local(401, {"error": "invalid gateway credential"})
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) > 1:
            return self.local(400, {"error": "unsupported request framing"})
        body = None
        raw_length = self.headers.get("Content-Length", "")
        if method == "GET" and raw_length not in ("", "0"):
            return self.local(400, {"error": "GET body is not supported"})
        if method == "POST":
            if not re.fullmatch(r"[0-9]{1,9}", raw_length):
                return self.local(411, {"error": "valid content length required"})
            length = int(raw_length)
            if not 0 < length <= MAX_BODY:
                return self.local(413, {"error": "request body out of range"})
            if self.headers.get_content_type() != "application/json":
                return self.local(415, {"error": "application/json required"})
            try:
                body = self.rfile.read(length)
            except TimeoutError:
                return self.local(408, {"error": "client body timed out"})
            if len(body) != length:
                return self.local(400, {"error": "incomplete request body"})
        failures = []
        for u, key in self.server.entries:
            cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            conn = cls(u.hostname, u.port, timeout=self.server.connect_timeout)
            try:
                # Fallback is safe here only: no HTTP request bytes have been sent.
                conn.connect()
            except ssl.SSLCertVerificationError:
                # A certificate problem must never be bypassed via another route.
                conn.close()
                return self.local(502, {"error": "upstream TLS verification failed"})
            except ssl.SSLError:
                # Other TLS handshake failures happen before any request bytes
                # are sent, so trying the next configured endpoint is safe.
                conn.close()
                failures.append("tls")
                continue
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                failures.append("dns" if isinstance(exc, socket.gaierror) else
                                "refused" if isinstance(exc, ConnectionRefusedError) else
                                "timeout" if isinstance(exc, TimeoutError) else "connect")
                continue
            try:
                conn.sock.settimeout(self.server.upstream_timeout)
                headers = {"Accept-Encoding": "identity", "Accept": "*/*"}
                for name in REQUEST_HEADERS:
                    value = self.headers.get(name)
                    if value and _safe_header(value.strip()):
                        headers[name] = value.strip()
                if key:
                    headers["Authorization"] = "Bearer " + key
                if body is not None:
                    headers["Content-Type"] = "application/json"
                target = u.path.rstrip("/") + route[3:]
                if split.query:
                    target += "?" + split.query
                conn.request(method, target, body, headers)
                response = conn.getresponse()
            except (OSError, http.client.HTTPException):
                conn.close()
                return self.local(502, {"error": "upstream failed after connection; request was not replayed"})
            try:
                self.send_response(response.status)
                for name in RESPONSE_HEADERS:
                    value = response.getheader(name)
                    if value and _safe_header(value.strip()):
                        self.send_header(name, value.strip())
                length = response.getheader("Content-Length")
                if length and not response.chunked and re.fullmatch(r"[0-9]+", length):
                    self.send_header("Content-Length", length)
                self.close_connection = True
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                self.close_connection = True
            finally:
                conn.close()
            return  # Includes 429, 503, and interrupted streams: never replay.
        return self.local(503, {"error": "no authorized upstream connection", "failures": failures})


def run_client(args):
    """Run an existing OpenCode client with a private per-run provider profile."""
    if args in (["--version"], ["-v"]):
        print(f"Asanagi Code v{VERSION}")
        return 0
    if args in (["--help"], ["-h"]):
        print("Usage: asanagi [serve | run PROMPT | OpenCode arguments]")
        print("Configure ASANAGI_UPSTREAMS and ASANAGI_MODEL, or enter them at the terminal prompt.")
        return 0
    cli = shutil.which("opencode")
    if not cli:
        raise ValueError("OpenCode CLI not found on PATH. Install the official OpenCode CLI first.")
    model = os.environ.get("ASANAGI_MODEL", "")
    spec = os.environ.get("ASANAGI_UPSTREAMS", "")
    if not spec:
        if not sys.stdin.isatty():
            raise ValueError("Set ASANAGI_UPSTREAMS and ASANAGI_MODEL for noninteractive startup.")
        url = input("Authorized OpenAI-compatible base URL (ending in /v1): ").strip()
        local = urlsplit(url).hostname in ("127.0.0.1", "::1")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = getpass.getpass("Provider API key" + (" (optional for loopback)" if local else "") + ": ")
            except getpass.GetPassWarning as exc:
                raise ValueError("No private terminal prompt available; use an environment variable instead.") from exc
        if key:
            os.environ["ASANAGI_INTERACTIVE_PROVIDER_KEY"] = key
        spec = json.dumps([{"url": url, **({"key_env": "ASANAGI_INTERACTIVE_PROVIDER_KEY"} if key else {})}])
    if not model and sys.stdin.isatty():
        model = input("Model ID supported by that provider: ").strip()
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,200}", model):
        raise ValueError("Set ASANAGI_MODEL to a model ID from the authorized provider.")
    port = int(os.environ.get("ASANAGI_CLIENT_GATEWAY_PORT", "0"))
    if not 0 <= port <= 65535:
        raise ValueError("ASANAGI_CLIENT_GATEWAY_PORT must be between 0 and 65535.")
    key = secrets.token_urlsafe(32)
    entries = upstreams(spec, port)
    with Gateway(("127.0.0.1", port), key, entries) as gateway:
        if any(u.hostname in ("127.0.0.1", "::1") and u.port == gateway.server_port
               for u, _ in entries):
            raise ValueError("The gateway cannot use itself as an upstream.")
        with tempfile.TemporaryDirectory(prefix="asanagi-client-") as temp:
            profile = os.path.join(temp, "opencode.json")
            with open(profile, "w", encoding="utf-8") as file:
                json.dump({
                    "model": "asanagi-authorized/" + model,
                    "providers": {"asanagi-authorized": {
                        "package": "@opencode/ai/providers/openai-compatible",
                        "settings": {"baseURL": f"http://127.0.0.1:{gateway.server_port}/v1",
                                     "apiKey": "{env:ASANAGI_CLIENT_GATEWAY_KEY}"},
                        "models": {model: {}}}},
                }, file)
            env = dict(os.environ)
            # Only the gateway process needs the upstream secrets.
            removed = {item.get("key_env") for item in json.loads(spec)}
            for name in removed | {"ASANAGI_UPSTREAMS", "ASANAGI_GATEWAY_KEY",
                                   "ASANAGI_INTERACTIVE_PROVIDER_KEY", "OPENCODE_CONFIG_CONTENT"}:
                if name:
                    env.pop(name, None)
            env["ASANAGI_CLIENT_GATEWAY_KEY"] = key
            env["OPENCODE_CONFIG"] = profile
            worker = threading.Thread(target=gateway.serve_forever, kwargs={"poll_interval": 0.1})
            worker.start()
            try:
                command = [cli, *args]
                cwd = os.getcwd()
                if args and args[0] == "serve":
                    if not any(arg == "--hostname" or arg.startswith("--hostname=") for arg in args):
                        command.extend(["--hostname", "127.0.0.1"])
                    if "/storage/" in cwd:
                        cwd = os.path.expanduser("~")
                print(f"Asanagi Code v{VERSION} · authorized gateway on 127.0.0.1:{gateway.server_port}", flush=True)
                return subprocess.run(command, env=env, cwd=cwd).returncode
            finally:
                gateway.shutdown()
                worker.join()


def main():
    if sys.argv[1:2] == ["--client"]:
        try:
            sys.exit(run_client(sys.argv[2:]))
        except (KeyboardInterrupt, EOFError):
            sys.exit(130)
        except (OSError, ValueError) as exc:
            print(f"Asanagi startup failed: {exc}", file=sys.stderr)
            sys.exit(1)
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--patch-summary", action="version", version=PATCH_SUMMARY)
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be in 1–65535")
    if args.self_test:
        with Gateway(("127.0.0.1", 0), "install-test", []) as gateway:
            from threading import Thread
            worker = Thread(target=gateway.handle_request)
            worker.start()
            conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=3)
            try:
                conn.request("GET", "/healthz")
                response = conn.getresponse()
                if response.status != 200 or json.load(response)["inference_verified"] is not False:
                    raise RuntimeError("gateway startup self-test failed")
            finally:
                conn.close()
                worker.join(timeout=3)
        print("Loopback startup self-test passed (no inference)")
        return
    try:
        key = os.environ.get("ASANAGI_GATEWAY_KEY", "")
        if not (len(key) >= 16 and key.isascii() and key.isprintable() and not any(c.isspace() for c in key)):
            raise ValueError("set ASANAGI_GATEWAY_KEY to a random token of at least 16 ASCII characters")
        entries = upstreams(os.environ.get("ASANAGI_UPSTREAMS", "[]"), args.port)
        with Gateway(("127.0.0.1", args.port), key, entries) as gateway:
            print(f"Asanagi authorized gateway listening on 127.0.0.1:{args.port}", flush=True)
            gateway.serve_forever()
    except (ValueError, OSError):
        print("Cannot start: check gateway port, upstream URLs, and credential environment variables.", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
