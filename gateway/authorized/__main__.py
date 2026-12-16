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
VERSION = "0.3.2"
PATCH_SUMMARY = "OpenCode integration repair: existing config discovery and reuse, legacy profile migration with one-time upstream prompt, persistent non-secret settings, local gateway detection."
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


# --- Existing-configuration discovery (integration repair, v0.3.2) ---
# Architecture A is intentional: Asanagi is a loopback gateway in front of an
# authorized upstream. The legacy 8123 strip proxy / 8125 engine are never
# used as that upstream. What was missing was discovery: the launcher only
# read ASANAGI_UPSTREAMS, so every existing setup still got a URL prompt.

LEGACY_PORTS = (8123, 8125)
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


def load_persistent_config():
    """Non-secret Asanagi settings saved after a successful setup."""
    path = asanagi_config_path()
    if not os.path.isfile(path):
        return None
    try:
        data = _read_json_file(path)
    except (OSError, ValueError) as exc:
        print(f"Asanagi: ignoring unreadable saved config {path} ({exc.__class__.__name__}).",
              file=sys.stderr)
        return None
    if not isinstance(data, dict):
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
            "key_env": key_env, "models": [model], "source": f"saved Asanagi config ({path})"}


def save_persistent_config(candidate):
    """Persist only non-secret fields; never an API key."""
    path = asanagi_config_path()
    payload = {"version": 1, "provider_id": candidate["provider_id"],
               "upstream_url": candidate["url"], "model": candidate["model"],
               "key_env": candidate.get("key_env")}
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


def _is_legacy_local(url):
    u = urlsplit(url)
    if u.hostname not in ("127.0.0.1", "::1", "localhost"):
        return False
    return (u.port or (443 if u.scheme == "https" else 80)) in LEGACY_PORTS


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


def _ensure_key(candidate):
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


def resolve_client_config():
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
            model = _prompt_line("Model ID supported by that provider: ")
        return spec_env, model, "asanagi-authorized", [model]

    candidate = None
    if saved and _normalize_base_url(saved["url"]) and not _is_legacy_local(saved["url"]):
        candidate = saved
    elif candidates:
        candidate = _choose_candidate(candidates)

    if candidate is not None:
        candidate = dict(candidate)
        candidate["url"] = _normalize_base_url(candidate["url"])
        model = model_env or candidate.get("model") or ""
        if not model:
            model = _prompt_line("Model ID supported by that provider: ")
            candidate["model"] = model
        error = probe_upstream(candidate["url"])
        if error:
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
            error = probe_upstream(candidate["url"]) if _normalize_base_url(candidate["url"]) else "invalid URL"
            if error:
                raise ValueError(f"Replacement upstream is unreachable ({error}).")
        entry = _ensure_key(candidate)
        candidate["model"] = model
        save_persistent_config(candidate)
        print(f"Asanagi: reusing provider '{candidate['provider_id']}' "
              f"({candidate['url']}, model {model}) from {candidate['source']}.",
              file=sys.stderr)
        models = candidate.get("models") or [model]
        if model not in models:
            models = [model, *models]
        return json.dumps([entry]), model, candidate["provider_id"], models

    # No reusable upstream. A legacy profile explains why: it points at the
    # old local gateway, which is not an upstream in this architecture.
    provider_id = "asanagi-authorized"
    if legacy:
        provider_id = legacy[0]["provider_id"]
        print(f"Asanagi: found your existing '{provider_id}' OpenCode profile pointing at "
              f"{legacy[0]['url']} (the old local gateway). That profile and its models are "
              "preserved untouched, but the old gateway/engine is not an authorized "
              "upstream, so the new gateway still needs one provider behind it. "
              "You will be asked once; the non-secret answer is saved for next time.",
              file=sys.stderr)
    else:
        print("Asanagi: no existing provider configuration was found. Enter an authorized "
              "OpenAI-compatible provider once; the URL and model (never the API key) "
              "are saved for next time.", file=sys.stderr)
    url = _prompt_line("Authorized OpenAI-compatible base URL (ending in /v1): ")
    normalized = _normalize_base_url(url)
    if not normalized or _is_legacy_local(normalized):
        raise ValueError("Upstream must be an authorized provider base URL ending in /v1; "
                         "the legacy local gateway ports 8123/8125 cannot be used as upstream.")
    error = probe_upstream(normalized)
    if error:
        raise ValueError(f"That upstream is unreachable ({error}). "
                         "Check the URL/network and run asanagi again.")
    model = model_env or _prompt_line("Model ID supported by that provider: ")
    candidate = {"provider_id": provider_id, "url": normalized, "model": model,
                 "models": [model], "key_env": None, "ask_key": True, "source": "one-time prompt"}
    entry = _ensure_key(candidate)
    save_persistent_config(candidate)
    return json.dumps([entry]), model, provider_id, [model]


def run_client(args):
    """Run an existing OpenCode client with a private per-run provider profile."""
    if args in (["--version"], ["-v"]):
        print(f"Asanagi Code v{VERSION}")
        return 0
    if args in (["--help"], ["-h"]):
        print("Usage: asanagi [serve | run PROMPT | OpenCode arguments]")
        print("Reuses ASANAGI_UPSTREAMS/ASANAGI_MODEL, saved Asanagi settings, or your existing OpenCode provider config; prompts once only if none is usable.")
        return 0
    cli = shutil.which("opencode")
    if not cli:
        raise ValueError("OpenCode CLI not found on PATH. Install the official OpenCode CLI first.")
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
        print(f"Asanagi: legacy engine detected on 127.0.0.1:{legacy_port}; it is not used "
              "by the authorized architecture and no requests are forwarded to it.",
              file=sys.stderr)
    spec, model, provider_id, models = resolve_client_config()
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
