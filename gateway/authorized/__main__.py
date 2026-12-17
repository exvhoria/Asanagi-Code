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
MAX_BODY = 32 * 1024 * 1024  # default; ASANAGI_MAX_BODY_BYTES overrides (1-64 MiB)
MAX_UPSTREAMS = 3
VERSION = "0.3.5"
PATCH_SUMMARY = "Start OpenCode serve without asking for upstream details; keep explicit gateway setup available."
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


def max_body_bytes():
    raw = os.environ.get("ASANAGI_MAX_BODY_BYTES", "")
    if not raw:
        return MAX_BODY
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("ASANAGI_MAX_BODY_BYTES must be a number of bytes") from None
    if not 1024 * 1024 <= value <= 64 * 1024 * 1024:
        raise ValueError("ASANAGI_MAX_BODY_BYTES must be between 1048576 and 67108864")
    return value


def estimate_tokens(byte_count):
    """Rough diagnostic only (~4 bytes/token for mixed text/JSON).

    Never used to truncate history; it only sizes warnings and errors.
    """
    return max(1, byte_count // 4)


CONTEXT_MARKERS = ("context_length_exceeded", "context length", "maximum context",
                   "context window", "too many tokens", "input token",
                   "prompt is too long", "request too large for model")


def classify_upstream_error(status, body):
    """Label an upstream error without altering its status or body."""
    if status == 429:
        return "quota"
    text = body[:65536].decode("utf-8", "replace").lower() if body else ""
    if status in (400, 413, 422) and any(marker in text for marker in CONTEXT_MARKERS):
        return "context-limit"
    if status == 413:
        return "body-limit"
    return "upstream"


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

    def __init__(self, address, key, entries, connect_timeout=None, upstream_timeout=None, max_body=None):
        self.key = key.encode("ascii")
        self.entries = entries
        # Mobile networks and slow DNS need more than a few seconds to connect;
        # long model thinking needs a generous idle window between SSE chunks.
        self.connect_timeout = (_timeout_env("ASANAGI_CONNECT_TIMEOUT", 10, 1, 60)
                                if connect_timeout is None else connect_timeout)
        self.upstream_timeout = (_timeout_env("ASANAGI_UPSTREAM_TIMEOUT", 300, 10, 1800)
                                 if upstream_timeout is None else upstream_timeout)
        self.max_body = max_body_bytes() if max_body is None else max_body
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

    def local(self, status, payload, extra_headers=None):
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def do_GET(self):
        if urlsplit(self.path).path == "/healthz":
            return self.local(200, {"status": "listening", "service": "asanagi-authorized-gateway",
                                    "version": VERSION, "inference_verified": False})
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
            limit = self.server.max_body
            if not 0 < length <= limit:
                return self.local(413, {"error": {
                    "message": (f"Request body is {length} bytes (~{estimate_tokens(length)} "
                                f"estimated tokens), over the Asanagi gateway limit of "
                                f"{limit} bytes. History was not truncated and nothing was "
                                "sent upstream. Compact this session in OpenCode, or start "
                                "a new session with a summary, or raise "
                                "ASANAGI_MAX_BODY_BYTES (max 67108864) and restart Asanagi."),
                    "type": "invalid_request_error",
                    "code": "request_body_too_large", "param": None}},
                    {"X-Asanagi-Error-Class": "body-limit"})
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
                # Error bodies are small JSON: read them to classify the
                # failure (context-limit vs quota vs upstream) for the
                # client, then relay status and body byte-for-byte.
                # Successful/SSE responses still stream untouched.
                error_body = None
                if response.status >= 400:
                    error_body = response.read(262144)
                    rest = response.read()
                    if rest:
                        error_body += rest
                self.send_response(response.status)
                for name in RESPONSE_HEADERS:
                    value = response.getheader(name)
                    if value and _safe_header(value.strip()):
                        self.send_header(name, value.strip())
                if error_body is not None:
                    self.send_header("X-Asanagi-Error-Class",
                                     classify_upstream_error(response.status, error_body))
                    self.send_header("Content-Length", str(len(error_body)))
                else:
                    length = response.getheader("Content-Length")
                    if length and not response.chunked and re.fullmatch(r"[0-9]+", length):
                        self.send_header("Content-Length", length)
                self.close_connection = True
                self.send_header("Connection", "close")
                self.end_headers()
                if error_body is not None:
                    self.wfile.write(error_body)
                    self.wfile.flush()
                else:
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


# --- Existing-configuration discovery (integration repair, v0.3.2) ---
# Architecture A is intentional: Asanagi is a loopback gateway in front of an
# authorized upstream. The legacy 8123 strip proxy / 8125 engine are never
# used as that upstream. What was missing was discovery: the launcher only
# read ASANAGI_UPSTREAMS, so every existing setup still got a URL prompt.

# Known loopback listeners from the historical Asanagi architecture. None of
# them is an authorized upstream: 8080 was the opencode2api gateway, 8085 the
# OpenRouter bridge, 8123 the strip proxy (later the authorized gateway), and
# 8125 the legacy engine. Discovery must never auto-select them; v0.3.2 only
# excluded 8123/8125, so an existing `openrouter` provider pointing at the
# dead 8085 bridge was wrongly chosen as the upstream.
LEGACY_PORTS = (8080, 8085, 8123, 8125)
LEGACY_PORT_NAMES = {8080: "legacy opencode2api gateway",
                     8085: "legacy OpenRouter bridge",
                     8123: "local gateway",
                     8125: "legacy engine"}
MODEL_RE = r"[A-Za-z0-9._:/-]{1,200}"
ENV_NAME_RE = r"[A-Za-z_][A-Za-z0-9_]*"


def parse_jsonc(text):
    """Parse JSONC (comments + trailing commas) without eval."""
    out, i, n, in_string = [], 0, len(text), False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1]); i += 2; continue
            if ch == '"':
                in_string = False
            i += 1; continue
        if ch == '"':
            in_string = True; out.append(ch); i += 1; continue
        if text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            i = end + 2; continue
        out.append(ch); i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned)


def _config_home():
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    if xdg:
        return xdg
    return os.path.join(os.path.expanduser("~"), ".config")


def asanagi_config_path():
    override = os.environ.get("ASANAGI_CONFIG", "")
    if override:
        return override
    return os.path.join(_config_home(), "asanagi", "config.json")


def opencode_config_paths():
    paths = []
    explicit = os.environ.get("OPENCODE_CONFIG", "")
    if explicit:
        paths.append(explicit)
    for name in ("opencode.jsonc", "opencode.json"):
        paths.append(os.path.join(_config_home(), "opencode", name))
    seen, unique = set(), []
    for path in paths:
        if path not in seen:
            seen.add(path); unique.append(path)
    return unique


def _read_json_file(path):
    with open(path, encoding="utf-8") as handle:
        return parse_jsonc(handle.read())


def load_saved_raw():
    """Raw saved Asanagi settings dict, or None. Never raises."""
    path = asanagi_config_path()
    if not os.path.isfile(path):
        return None
    try:
        data = _read_json_file(path)
    except (OSError, ValueError) as exc:
        print(f"Asanagi: ignoring unreadable saved config {path} ({exc.__class__.__name__}).",
              file=sys.stderr)
        return None
    return data if isinstance(data, dict) else None


def install_mode():
    """Persisted installation mode: 'original', 'authorized', or None."""
    mode = os.environ.get("ASANAGI_INSTALL_MODE", "").strip().lower()
    if mode in ("original", "authorized"):
        return mode
    saved = load_saved_raw() or {}
    mode = saved.get("install_mode")
    return mode if mode in ("original", "authorized") else None


def load_persistent_config():
    """Non-secret Asanagi settings saved after a successful setup."""
    path = asanagi_config_path()
    data = load_saved_raw()
    if data is None:
        return None
    url, model = data.get("upstream_url"), data.get("model")
    if not isinstance(url, str) or not isinstance(model, str):
        return None
    key_env = data.get("key_env")
    if key_env is not None and not (isinstance(key_env, str) and re.fullmatch(ENV_NAME_RE, key_env)):
        key_env = None
    provider = data.get("provider_id")
    if not (isinstance(provider, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", provider)):
        provider = "asanagi-authorized"
    return {"provider_id": provider, "url": url, "model": model,
            "key_env": key_env, "models": [model],
            "install_mode": data.get("install_mode"),
            "source": f"saved Asanagi config ({path})"}


def _backup_saved_config(path):
    """Back up our own saved config before replacing an invalid upstream."""
    if not os.path.isfile(path):
        return None
    for suffix in (".bak", ".bak.1", ".bak.2", ".bak.3"):
        backup = path + suffix
        if not os.path.exists(backup):
            try:
                shutil.copy2(path, backup)
                return backup
            except OSError:
                return None
    return None


def save_persistent_config(candidate):
    """Persist only non-secret fields; never an API key.

    The persisted install mode is preserved, and a previous saved config
    whose upstream was a legacy/invalid loopback endpoint is backed up
    before it is replaced (the v0.3.2 8085 lock-in repair).
    """
    path = asanagi_config_path()
    previous = load_saved_raw() or {}
    mode = candidate.get("install_mode") or previous.get("install_mode")
    payload = {"version": 1, "provider_id": candidate["provider_id"],
               "upstream_url": candidate["url"], "model": candidate["model"],
               "key_env": candidate.get("key_env")}
    if mode in ("original", "authorized"):
        payload["install_mode"] = mode
    previous_url = previous.get("upstream_url")
    if isinstance(previous_url, str) and previous_url != candidate["url"] and (
            _is_legacy_local(previous_url) or not _normalize_base_url(previous_url)):
        backup = _backup_saved_config(path)
        if backup:
            print(f"Asanagi: previous saved config backed up to {backup}.", file=sys.stderr)
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        fd, stage = tempfile.mkstemp(dir=directory or ".", prefix=".asanagi-config.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
            os.replace(stage, path)
        except BaseException:
            try:
                os.unlink(stage)
            except OSError:
                pass
            raise
    except OSError as exc:
        print(f"Asanagi: could not save non-secret settings to {path}: {exc}", file=sys.stderr)
        return False
    return True


def _normalize_base_url(raw):
    if not isinstance(raw, str):
        return None
    url = raw.strip().rstrip("/")
    u = urlsplit(url)
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        return None
    try:
        _ = u.port
    except ValueError:
        return None
    loopback = u.hostname in ("127.0.0.1", "::1", "localhost")
    if u.scheme != "https" and not (u.scheme == "http" and loopback):
        return None
    if u.path in ("", "/"):
        url += "/v1"
    elif not u.path.endswith("/v1"):
        return None
    return url


def _url_port(url):
    u = urlsplit(url)
    try:
        return u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        return None


def _is_loopback(url):
    return urlsplit(url).hostname in ("127.0.0.1", "::1", "localhost")


def _is_legacy_local(url):
    if not _is_loopback(url):
        return False
    return _url_port(url) in LEGACY_PORTS


def probe_local_models(url):
    """Identify a healthy local model server via GET {base}/models.

    Only used for loopback endpoints on ports that are not known legacy
    Asanagi listeners. A compatible JSON model list is the evidence that
    this is a model server the user operates, not a dead bridge profile.
    """
    u = urlsplit(url)
    conn = http.client.HTTPConnection(u.hostname, _url_port(url), timeout=1.5)
    try:
        conn.request("GET", u.path.rstrip("/") + "/models",
                     headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return False
        payload = json.loads(response.read(65536) or b"{}")
        return isinstance(payload, dict) and isinstance(payload.get("data"), list)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _loopback_candidate_ok(candidate):
    """May this loopback endpoint be auto-selected as the upstream?"""
    if not _is_loopback(candidate["url"]):
        return True
    if _is_legacy_local(candidate["url"]):
        return False
    if os.environ.get("ASANAGI_ALLOW_LOOPBACK_UPSTREAM") == "1":
        return True
    return probe_local_models(candidate["url"])


def discover_opencode():
    """Return (candidates, legacy_profiles) from existing OpenCode config.

    A candidate is a provider whose baseURL can serve as an authorized
    upstream. Legacy loopback gateway profiles are reported separately and
    are never treated as upstreams. Plaintext keys are never copied out.
    """
    candidates, legacy = [], []
    for path in opencode_config_paths():
        if not os.path.isfile(path):
            continue
        try:
            data = _read_json_file(path)
        except (OSError, ValueError):
            print(f"Asanagi: existing OpenCode config {path} could not be parsed; "
                  "leaving it untouched and continuing discovery.", file=sys.stderr)
            continue
        if not isinstance(data, dict):
            continue
        providers = {}
        for key in ("providers", "provider"):
            if isinstance(data.get(key), dict):
                providers.update(data[key])
        default_model = data.get("model") if isinstance(data.get("model"), str) else ""
        default_provider, _, default_model_id = default_model.partition("/")
        for provider_id in sorted(providers):
            entry = providers[provider_id]
            if not isinstance(entry, dict):
                continue
            settings = entry.get("settings") or entry.get("options") or {}
            if not isinstance(settings, dict):
                continue
            raw_url = settings.get("baseURL") or settings.get("baseUrl")
            url = _normalize_base_url(raw_url)
            if not url:
                continue
            models_raw = entry.get("models") or {}
            if isinstance(models_raw, dict):
                models = [m for m in models_raw if isinstance(m, str)]
            elif isinstance(models_raw, list):
                models = [m for m in models_raw if isinstance(m, str)]
            else:
                models = []
            model = default_model_id if (provider_id == default_provider and default_model_id) \
                else (sorted(models)[0] if models else "")
            record = {"provider_id": provider_id, "url": url, "model": model,
                      "models": models or ([model] if model else []),
                      "is_default": provider_id == default_provider,
                      "source": f"existing OpenCode config ({path})"}
            if _is_legacy_local(url):
                legacy.append(record)
                continue
            api_key = settings.get("apiKey") or settings.get("api_key")
            key_env = None
            if isinstance(api_key, str):
                match = re.fullmatch(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}", api_key.strip())
                if match:
                    key_env = match.group(1)
                elif api_key.strip():
                    record["plaintext_key"] = True
            if not key_env:
                guesses = ["ASANAGI_PROVIDER_API_KEY",
                           re.sub(r"[^A-Za-z0-9]", "_", provider_id).upper() + "_API_KEY"]
                key_env = next((name for name in guesses if os.environ.get(name)), None)
            record["key_env"] = key_env
            candidates.append(record)
        if candidates or legacy:
            break  # First existing config file wins; do not merge duplicates.
    candidates.sort(key=lambda c: (not c.get("is_default"), c["provider_id"]))
    return candidates, legacy


def probe_local_gateway(port):
    """Identify an already-running authorized gateway on loopback."""
    if not port:
        return None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.4)
    try:
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        payload = json.loads(response.read(4096) or b"{}")
        if response.status == 200 and isinstance(payload, dict) and \
                payload.get("service") == "asanagi-authorized-gateway":
            return payload
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()
    return None


def probe_tcp(port):
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def probe_upstream(url):
    """Pre-request reachability check; returns an error label or None."""
    u = urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        sock = socket.create_connection((u.hostname, port), timeout=3)
        try:
            if u.scheme == "https":
                context = ssl.create_default_context()
                sock = context.wrap_socket(sock, server_hostname=u.hostname)
                sock.close()
        finally:
            try:
                sock.close()
            except OSError:
                pass
    except ssl.SSLCertVerificationError:
        return "TLS certificate verification failed"
    except socket.gaierror:
        return "DNS resolution failed"
    except ConnectionRefusedError:
        return "connection refused"
    except TimeoutError:
        return "connection timed out"
    except (OSError, ssl.SSLError):
        return "connection failed"
    return None


def _prompt_line(text):
    try:
        return input(text).strip()
    except EOFError:
        raise ValueError("No input available. Set ASANAGI_UPSTREAMS and ASANAGI_MODEL, "
                         "or run asanagi in a terminal.") from None


def _prompt_key(label):
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass(label)
            except getpass.GetPassWarning as exc:
                raise ValueError("No private terminal prompt available; "
                                 "set the provider key in an environment variable instead.") from exc
    return _prompt_line(label)


class UpstreamSetupRequired(Exception):
    """No ready provider can be used without asking the user."""


def _ensure_key(candidate, *, interactive=True):
    """Make sure the gateway process can read the provider key.

    Returns the spec entry. A plaintext key in the user's OpenCode config is
    deliberately not copied; the user is asked once, hidden, instead.
    """
    url = candidate["url"]
    loopback = urlsplit(url).hostname in ("127.0.0.1", "::1", "localhost")
    key_env = candidate.get("key_env")
    if key_env and os.environ.get(key_env):
        return {"url": url, "key_env": key_env}
    if loopback and not key_env and not candidate.get("plaintext_key") and not candidate.get("ask_key"):
        return {"url": url}
    if not interactive:
        raise UpstreamSetupRequired
    if candidate.get("plaintext_key"):
        print("Asanagi: your existing config holds a plaintext API key; it will not be "
              "copied. Enter it once (hidden), or set ASANAGI_PROVIDER_API_KEY.", file=sys.stderr)
    elif key_env:
        print(f"Asanagi: provider {candidate['provider_id']} is configured, but environment "
              f"variable {key_env} is not set in this shell.", file=sys.stderr)
    key = _prompt_key("Provider API key" + (" (optional for loopback)" if loopback else "") + ": ")
    if not key and not loopback:
        raise ValueError("A provider API key is required for a non-loopback upstream. "
                         "Set ASANAGI_PROVIDER_API_KEY or enter it at the prompt.")
    if not key:
        candidate["key_env"] = None
        return {"url": url}
    os.environ["ASANAGI_INTERACTIVE_PROVIDER_KEY"] = key
    candidate["key_env"] = key_env or "ASANAGI_PROVIDER_API_KEY"
    return {"url": url, "key_env": "ASANAGI_INTERACTIVE_PROVIDER_KEY"}


def _choose_candidate(candidates):
    if len(candidates) == 1 or candidates[0].get("is_default"):
        return candidates[0]
    if sys.stdin.isatty():
        print("Asanagi: multiple configured providers found:", file=sys.stderr)
        for index, candidate in enumerate(candidates, 1):
            print(f"  {index}. {candidate['provider_id']} -> {candidate['url']} "
                  f"(model: {candidate['model'] or '?'})", file=sys.stderr)
        choice = _prompt_line(f"Choose provider [1-{len(candidates)}, Enter for 1]: ")
        if choice:
            try:
                return candidates[int(choice) - 1]
            except (ValueError, IndexError):
                raise ValueError("Invalid provider selection.") from None
        return candidates[0]
    print(f"Asanagi: multiple providers configured; using {candidates[0]['provider_id']} "
          "deterministically (set a default model in OpenCode config to change this).",
          file=sys.stderr)
    return candidates[0]


def resolve_client_config(*, interactive=True):
    """Resolve (spec, model, provider_id, models) reusing existing config.

    Order: explicit environment, saved Asanagi config, existing OpenCode
    config, then a one-time prompt whose non-secret answers are saved.
    """
    model_env = os.environ.get("ASANAGI_MODEL", "")
    spec_env = os.environ.get("ASANAGI_UPSTREAMS", "")
    candidates, legacy = discover_opencode()
    saved = load_persistent_config()

    if spec_env:
        model = model_env or (saved or {}).get("model") or \
            (candidates[0]["model"] if candidates else "")
        if not model:
            if not interactive:
                raise UpstreamSetupRequired
            model = _prompt_line("Model ID supported by that provider: ")
        return spec_env, model, "asanagi-authorized", [model]

    # Loopback endpoints are not auto-selected as upstreams unless they are
    # a healthy local model server (see _loopback_candidate_ok). Known legacy
    # listeners (8080/8085/8123/8125) never qualify. This is the 8085 fix:
    # an existing `openrouter` profile pointing at the dead legacy bridge
    # must not beat migration to a real authorized upstream.
    usable, local_unverified = [], []
    for entry in candidates:
        (usable if _loopback_candidate_ok(entry) else local_unverified).append(entry)
    candidate = None
    if saved and _normalize_base_url(saved["url"]) and _loopback_candidate_ok(saved):
        candidate = saved
    elif usable:
        if not interactive and len(usable) > 1 and not usable[0].get("is_default"):
            raise UpstreamSetupRequired
        candidate = _choose_candidate(usable)
    if candidate is None and saved and _normalize_base_url(saved["url"]):
        print(f"Asanagi: saved upstream {saved['url']} is a legacy/unverified local "
              "endpoint, not a usable authorized upstream; it will be repaired "
              "below and the old saved config backed up. Your OpenCode config "
              "is untouched.", file=sys.stderr)
        legacy = legacy or [saved]
    if candidate is None and local_unverified and not legacy:
        legacy = local_unverified

    if candidate is not None:
        candidate = dict(candidate)
        candidate["url"] = _normalize_base_url(candidate["url"])
        model = model_env or candidate.get("model") or ""
        if not model:
            if not interactive:
                raise UpstreamSetupRequired
            model = _prompt_line("Model ID supported by that provider: ")
            candidate["model"] = model
        error = probe_upstream(candidate["url"])
        if error:
            if not interactive:
                raise UpstreamSetupRequired
            print(f"Asanagi: configured upstream {candidate['url']} is unreachable "
                  f"({error}). Your existing configuration was left untouched.",
                  file=sys.stderr)
            replacement = _prompt_line(
                "Enter a different authorized base URL (ending in /v1), or press Enter to exit: ")
            if not replacement:
                raise ValueError(f"Configured upstream is unreachable ({error}). "
                                 "Fix the endpoint or set ASANAGI_UPSTREAMS.")
            candidate = {"provider_id": candidate["provider_id"],
                         "url": _normalize_base_url(replacement) or replacement,
                         "model": model, "models": [model], "key_env": None,
                         "source": "replacement entered at prompt"}
            if _is_legacy_local(candidate["url"]):
                raise ValueError(
                    f"Port {_url_port(candidate['url'])} is the "
                    f"{LEGACY_PORT_NAMES.get(_url_port(candidate['url']), 'legacy listener')}, "
                    "not an authorized upstream. Enter the provider base URL instead.")
            error = probe_upstream(candidate["url"]) if _normalize_base_url(candidate["url"]) else "invalid URL"
            if error:
                raise ValueError(f"Replacement upstream is unreachable ({error}).")
        entry = _ensure_key(candidate, interactive=interactive)
        candidate["model"] = model
        save_persistent_config(candidate)
        print(f"Asanagi: reusing provider '{candidate['provider_id']}' "
              f"({candidate['url']}, model {model}) from {candidate['source']}.",
              file=sys.stderr)
        models = candidate.get("models") or [model]
        if model not in models:
            models = [model, *models]
        return json.dumps([entry]), model, candidate["provider_id"], models

    if not interactive:
        raise UpstreamSetupRequired

    # No reusable upstream. A legacy profile explains why: it points at the
    # old local gateway, which is not an upstream in this architecture.
    provider_id = "asanagi-authorized"
    if saved and saved.get("provider_id"):
        provider_id = saved["provider_id"]
    elif legacy and legacy[0]["provider_id"] == "asanagi":
        provider_id = "asanagi"
    if legacy:
        found = "; ".join(
            f"'{record['provider_id']}' -> {record['url']} "
            f"({LEGACY_PORT_NAMES.get(_url_port(record['url']), 'unreachable/unverified local endpoint')})"
            for record in legacy)
        print(f"Asanagi: found existing local profile(s): {found}. "
              "Those profiles and their models are preserved untouched, but none is a usable "
              "authorized upstream, so the integrated gateway still needs one provider "
              "behind it. Enter a replacement below, or press Enter to exit and run "
              "`asanagi repair` for diagnosis. The non-secret answer is saved.",
              file=sys.stderr)
    else:
        print("Asanagi: no existing provider configuration was found. Enter an authorized "
              "OpenAI-compatible provider once; the URL and model (never the API key) "
              "are saved for next time.", file=sys.stderr)
    url = _prompt_line("Authorized OpenAI-compatible base URL (ending in /v1): ")
    if not url and legacy:
        raise ValueError(f"Configured endpoint {legacy[0]['url']} is unreachable/unverified "
                         "and no replacement was entered. Run `asanagi repair` or set "
                         "ASANAGI_UPSTREAMS.")
    normalized = _normalize_base_url(url)
    if not normalized or _is_legacy_local(normalized):
        raise ValueError("Upstream must be an authorized provider base URL ending in /v1; "
                         "legacy local ports 8080/8085/8123/8125 cannot be used as upstream.")
    error = probe_upstream(normalized)
    if error:
        raise ValueError(f"That upstream is unreachable ({error}). "
                         "Check the URL/network and run asanagi again.")
    # Preserve a previously configured model ID when it is not a legacy
    # free-tier name, so migration does not force re-typing it.
    model_hint = ""
    for hint in ([saved] if saved else []) + legacy:
        name = (hint or {}).get("model") or ""
        if name and not name.endswith("-free"):
            model_hint = name
            break
    model = model_env or model_hint or _prompt_line("Model ID supported by that provider: ")
    if model_hint and not model_env:
        print(f"Asanagi: keeping configured model '{model}'.", file=sys.stderr)
    key_hint = None
    for hint in ([saved] if saved else []) + legacy:
        if (hint or {}).get("key_env"):
            key_hint = hint["key_env"]
            break
    candidate = {"provider_id": provider_id, "url": normalized, "model": model,
                 "models": [model], "key_env": key_hint, "ask_key": True,
                 "source": "one-time prompt"}
    entry = _ensure_key(candidate)
    save_persistent_config(candidate)
    return json.dumps([entry]), model, provider_id, [model]


def _state_dir():
    override = os.environ.get("ASANAGI_STATE_DIR", "")
    if override:
        return override
    xdg = os.environ.get("XDG_STATE_HOME", "")
    base = xdg or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "asanagi")


def find_opencode_cli():
    """Prefer the musl CLI installed by original mode, else PATH opencode."""
    explicit = os.environ.get("ASANAGI_OPENCODE_CLI", "")
    if explicit and os.access(explicit, os.X_OK):
        return explicit
    saved = load_saved_raw() or {}
    candidates = [saved.get("cli_path"),
                  os.path.join(os.path.expanduser("~"), ".local", "share",
                               "asanagi", "cli", "opencode")]
    prefix = os.environ.get("PREFIX", "")
    if prefix:
        candidates.append(os.path.join(prefix, "libexec", "asanagi",
                                       "asanagi-v2-musl.bin"))
    for path in candidates:
        if isinstance(path, str) and path and os.access(path, os.X_OK):
            return path
    return shutil.which("opencode")


def _classify_url(url):
    normalized = _normalize_base_url(url or "")
    if not normalized:
        return "invalid"
    if _is_legacy_local(normalized):
        return f"legacy ({LEGACY_PORT_NAMES.get(_url_port(normalized), 'local listener')})"
    if _is_loopback(normalized):
        return "local model server (verified)" if _loopback_candidate_ok(
            {"url": normalized}) else "local endpoint (unverified/dead)"
    return "authorized upstream candidate"


def run_repair(write=True):
    """Diagnose ports/config and repair an invalid saved upstream (8085)."""
    print(f"Asanagi Code v{VERSION} repair" if write else f"Asanagi Code v{VERSION} doctor")
    print(f"Install mode: {install_mode() or 'not recorded (run the installer menu)'}")
    print("Pipeline: OpenCode -> Asanagi local gateway (127.0.0.1:8123) -> authorized upstream")
    for port in (8123, 8125, 8085, 8080):
        health = probe_local_gateway(port) if port == 8123 else None
        state = (f"authorized gateway v{health.get('version', '?')} listening"
                 if health else "listening (not the authorized gateway)"
                 if probe_tcp(port) else "not listening")
        print(f"  127.0.0.1:{port} {LEGACY_PORT_NAMES[port]}: {state}")
    saved = load_saved_raw()
    path = asanagi_config_path()
    repaired = False
    if saved:
        url = saved.get("upstream_url")
        print(f"Saved Asanagi config: {path}")
        print(f"  provider={saved.get('provider_id')} model={saved.get('model')} "
              f"upstream={url} [{_classify_url(url)}]")
        if url and _classify_url(url) != "authorized upstream candidate" and \
                "verified" not in _classify_url(url):
            if write:
                backup = _backup_saved_config(path)
                kept = {k: saved[k] for k in
                        ("version", "provider_id", "model", "key_env", "install_mode",
                         "cli_path") if k in saved}
                kept.setdefault("version", 1)
                directory = os.path.dirname(path)
                if directory:
                    os.makedirs(directory, mode=0o700, exist_ok=True)
                fd, stage = tempfile.mkstemp(dir=directory or ".", prefix=".asanagi-config.")
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(kept, handle, indent=2)
                    handle.write("\n")
                os.chmod(stage, 0o600)
                os.replace(stage, path)
                repaired = True
                print(f"  repaired: invalid saved upstream removed"
                      f"{f' (backup: {backup})' if backup else ''}; provider/model/"
                      "key reference/mode preserved. Next `asanagi serve` asks once "
                      "for the authorized upstream, then saves it.")
            else:
                print("  problem: saved upstream is not usable; run `asanagi repair`.")
    else:
        print(f"Saved Asanagi config: none ({path})")
    candidates, legacy = discover_opencode()
    for record in candidates + legacy:
        print(f"OpenCode provider '{record['provider_id']}': {record['url']} "
              f"[{_classify_url(record['url'])}] model={record.get('model') or '?'}")
    if not candidates and not legacy:
        print("OpenCode providers: none discovered")
    cli = find_opencode_cli()
    print(f"OpenCode CLI: {cli or 'not found on PATH or in the musl install location'}")
    print("Old chats: three different limits get confused. (1) Provider quota "
          "(HTTP 429, class 'quota') is a provider limit; a new chat working while "
          "an old chat is limited was historically that per-session free-tier quota, "
          "which this gateway does not evade. (2) Model context window (class "
          "'context-limit'): compact the session in OpenCode or start a new session "
          "with a summary; history is never silently deleted here. "
          f"(3) Gateway request-body limit is {max_body_bytes()} bytes "
          "(ASANAGI_MAX_BODY_BYTES, 1048576-67108864); over-limit requests get a "
          "clear local 413 (class 'body-limit') and are not sent upstream.")
    print("Gateway availability is not inference availability: inference needs "
          "the authorized upstream behind the gateway to answer.")
    return 0


def _gateway_key_file():
    return os.path.join(_state_dir(), "gateway-key")


def _read_or_create_gateway_key():
    path = _gateway_key_file()
    try:
        with open(path, encoding="utf-8") as handle:
            key = handle.read().strip()
        if len(key) >= 16:
            return key
    except OSError:
        pass
    key = secrets.token_urlsafe(32)
    os.makedirs(_state_dir(), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")
    return key


def run_gateway_supervisor(action):
    """Start/stop/status for the integrated local gateway on 8123."""
    try:
        port = int(os.environ.get("ASANAGI_LOCAL_GATEWAY_PORT", "8123"))
    except ValueError:
        raise ValueError("ASANAGI_LOCAL_GATEWAY_PORT must be a number.") from None
    pid_path = os.path.join(_state_dir(), "gateway.pid")
    if action == "status":
        health = probe_local_gateway(port)
        if health:
            print(f"Asanagi gateway: listening on 127.0.0.1:{port} "
                  f"(v{health.get('version', '?')}); inference depends on the upstream.")
            return 0
        print(f"Asanagi gateway: not listening on 127.0.0.1:{port}. "
              "Start it with: asanagi gateway start")
        return 1
    if action == "stop":
        try:
            pid = int(open(pid_path, encoding="utf-8").read().strip())
        except (OSError, ValueError):
            print("Asanagi gateway: no recorded PID; nothing stopped.")
            return 0
        try:
            os.kill(pid, 15)
            print(f"Asanagi gateway: stop signal sent to PID {pid}.")
        except ProcessLookupError:
            print("Asanagi gateway: recorded process already gone.")
        except PermissionError:
            raise ValueError(f"Cannot stop PID {pid}: permission denied.") from None
        try:
            os.unlink(pid_path)
        except OSError:
            pass
        return 0
    if action == "restart":
        run_gateway_supervisor("stop")
        action = "start"
    if action != "start":
        raise ValueError("Usage: asanagi gateway start|stop|status|restart")
    if probe_local_gateway(port):
        print(f"Asanagi gateway: already listening on 127.0.0.1:{port}.")
        return 0
    if probe_tcp(port):
        raise ValueError(f"Port {port} is held by another process (possibly the legacy "
                         "gateway). Stop it first, or set ASANAGI_LOCAL_GATEWAY_PORT.")
    spec, model, provider_id, _models = resolve_client_config()
    key = _read_or_create_gateway_key()
    os.makedirs(_state_dir(), mode=0o700, exist_ok=True)
    log_path = os.path.join(_state_dir(), "gateway.log")
    env = dict(os.environ)
    env["ASANAGI_UPSTREAMS"] = spec
    env["ASANAGI_GATEWAY_KEY"] = key
    if install_mode():
        env["ASANAGI_INSTALL_MODE"] = install_mode()
    bundle = sys.argv[0] if sys.argv[0].endswith((".pyz", ".py")) else __file__
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [sys.executable, bundle, "--port", str(port)],
            env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
            start_new_session=True)
    with open(pid_path, "w", encoding="utf-8") as handle:
        handle.write(str(proc.pid) + "\n")
    for _ in range(50):
        if probe_local_gateway(port):
            print(f"Asanagi gateway: listening on 127.0.0.1:{port} "
                  f"(provider '{provider_id}', model {model}; PID {proc.pid}).")
            print("OpenCode profile baseURL: "
                  f"http://127.0.0.1:{port}/v1 with apiKey "
                  "{env:ASANAGI_CLIENT_GATEWAY_KEY} exported from the state key file.")
            return 0
        if proc.poll() is not None:
            break
        threading.Event().wait(0.1)
    raise ValueError(f"Gateway did not become healthy; see {log_path}.")


def run_opencode(cli, args, env=None):
    command = [cli, *args]
    cwd = os.getcwd()
    if args[:1] == ["serve"]:
        if not any(arg == "--hostname" or arg.startswith("--hostname=") for arg in args):
            command.extend(["--hostname", "127.0.0.1"])
        if "/storage/" in cwd:
            cwd = os.path.expanduser("~")
    return subprocess.run(command, env=env, cwd=cwd).returncode


def run_client(args):
    """Run an existing OpenCode client with a private per-run provider profile."""
    if args in (["--version"], ["-v"]):
        print(f"Asanagi Code v{VERSION}")
        return 0
    if args in (["--help"], ["-h"]):
        print("Usage: asanagi [serve [--gateway] | run PROMPT | repair | doctor | gateway start|stop|status|restart | OpenCode arguments]")
        print("serve: no Asanagi setup prompts; starts OpenCode directly if no upstream is ready.")
        print("serve --gateway: require the gateway and allow interactive provider setup.")
        print("repair: fix an invalid saved upstream (e.g. legacy 8085) and report ports/config.")
        return 0
    if args[:1] == ["repair"]:
        return run_repair(write=True)
    if args[:1] == ["doctor"]:
        return run_repair(write=False)
    if args[:1] == ["gateway"]:
        return run_gateway_supervisor(args[1] if len(args) > 1 else "status")
    cli = find_opencode_cli()
    if not cli:
        raise ValueError("OpenCode CLI not found. Run the installer menu option 1 "
                         "(original musl installation) or install the official CLI.")
    # Diagnose local listeners; never forward to the legacy engine, and never
    # fight an already-running authorized gateway for its port.
    try:
        local_port = int(os.environ.get("ASANAGI_LOCAL_GATEWAY_PORT", "8123"))
        legacy_port = int(os.environ.get("ASANAGI_LEGACY_ENGINE_PORT", "8125"))
    except ValueError:
        raise ValueError("Local gateway port overrides must be numbers.") from None
    existing_gateway = probe_local_gateway(local_port)
    if existing_gateway:
        print(f"Asanagi: an authorized gateway (v{existing_gateway.get('version', '?')}) is "
              f"already listening on 127.0.0.1:{local_port}; this session will use its own "
              "free loopback port instead of starting a conflicting duplicate.", file=sys.stderr)
    if probe_tcp(legacy_port):
        print(f"Asanagi: note: legacy engine on 127.0.0.1:{legacy_port} is ignored "
              "(details: asanagi doctor).", file=sys.stderr)
    # Only the exact leading --gateway flag belongs to Asanagi; preserve other CLI arguments.
    gateway_setup = args[:2] == ["serve", "--gateway"]
    if gateway_setup:
        args = ["serve", *args[2:]]
    try:
        spec, model, provider_id, models = resolve_client_config(
            interactive=gateway_setup or args[:1] != ["serve"])
    except UpstreamSetupRequired:
        print("Asanagi: no upstream ready without setup. Starting OpenCode directly "
              "with its existing configuration (Asanagi gateway not used).",
              file=sys.stderr)
        return run_opencode(cli, args)
    upstream_urls = ", ".join(item.get("url", "?") for item in json.loads(spec))
    print(f"Asanagi: mode={install_mode() or 'authorized'} provider='{provider_id}' "
          f"model={model} upstream={upstream_urls}", file=sys.stderr)
    if not re.fullmatch(MODEL_RE, model):
        raise ValueError("Set ASANAGI_MODEL to a model ID from the authorized provider.")
    port = int(os.environ.get("ASANAGI_CLIENT_GATEWAY_PORT", "0"))
    if not 0 <= port <= 65535:
        raise ValueError("ASANAGI_CLIENT_GATEWAY_PORT must be between 0 and 65535.")
    if port and port == local_port and existing_gateway:
        port = 0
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
                    "model": provider_id + "/" + model,
                    "providers": {provider_id: {
                        "package": "@opencode/ai/providers/openai-compatible",
                        "settings": {"baseURL": f"http://127.0.0.1:{gateway.server_port}/v1",
                                     "apiKey": "{env:ASANAGI_CLIENT_GATEWAY_KEY}"},
                        "models": {name: {} for name in models}}},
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
                print(f"Asanagi Code v{VERSION} · authorized gateway on 127.0.0.1:{gateway.server_port}", flush=True)
                return run_opencode(cli, args, env=env)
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
