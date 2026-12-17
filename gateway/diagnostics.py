"""Local dashboard. No outbound requests or service control."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import route_metrics
import session_metrics

DEFAULTS = dict(enabled=False, sessions=False, resources=False, limit=100,
                threshold=3, interval=0)
CHOICES = {"limit": (25, 100, 250), "threshold": (2, 3, 5), "interval": (0, 15, 60)}


class Conflict(Exception):
    pass


def validate(values):
    if not isinstance(values, dict) or values.keys() != DEFAULTS.keys():
        raise ValueError("Supply exactly the six diagnostics settings.")
    for key, default in DEFAULTS.items():
        value = values[key]
        if type(value) is not type(default) or key in CHOICES and value not in CHOICES[key]:
            raise ValueError(f"{key} must be one of {CHOICES.get(key, (True, False))}.")
    return values


def revision(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _argv(gw, marker, proc):
    try:
        pid = (gw / marker).read_text().strip()
        if not re.fullmatch(r"[1-9][0-9]{0,8}", pid):
            return []
        with (proc / pid / "cmdline").open("rb") as f:
            return os.fsdecode(f.read(4096)).rstrip("\0").split("\0")
    except (OSError, ValueError):
        return []


def _gateway_start(gw, proc):
    """Use Linux boot time including suspend, as in field 22 of /proc/PID/stat."""
    try:
        pid = (gw / "proxy.pid").read_text().strip()
        if not re.fullmatch(r"[1-9][0-9]{0,8}", pid):
            return None, None
        stat = (proc / pid / "stat").read_text().rsplit(")", 1)[1].split()
        age = time.clock_gettime(time.CLOCK_BOOTTIME) - int(stat[19]) / os.sysconf("SC_CLK_TCK")
        if age >= 0:
            return int(pid), time.time() - age
    except (AttributeError, OSError, ValueError, IndexError):
        pass
    return None, None


def network(gw, proc=Path("/proc")):
    """Report only the known process arguments and flags, never IPC credentials."""
    args = _argv(gw, "strip-proxy.pid", proc)
    live = any(Path(p) == gw / "egress-strip-proxy.py"
               and args[i+3:i+4] == [str(gw / "features.json")] for i, p in enumerate(args))
    data = dict(strip_bound=live, launch_method=None, warp_pool=None, tor_fallback=None)
    pid, started = _gateway_start(gw, proc)
    data.update(pid=None, started=None, verified=False, override=None)
    args = _argv(gw, "proxy.pid", proc)
    if not args or Path(args[0]).name != "opencode2api":
        return data
    filenames = {f"config.method-{mode}.json": mode for mode in ("auto", "tor", "custom", "direct")}
    filenames.update({"config.json": "auto", "config.phone-warp.json": "auto",
                      "config.direct-runtime.json": "auto"})
    for arg in args[1:]:
        path = Path(arg)
        if path.parent != gw or path.name not in filenames:
            continue
        data["launch_method"] = filenames[path.name]
        try:
            # A later launcher may rewrite this same path before restarting.
            # Never present its new contents as the running configuration.
            with path.open("rb") as stream:
                config = json.load(stream)
                info = os.fstat(stream.fileno())
            if pid is not None and _gateway_start(gw, proc)[0] == pid:
                data.update(pid=pid, started=int(started),
                            verified=max(info.st_mtime, info.st_ctime) <= started)
            data["override"] = {"config.phone-warp.json": "System WARP",
                                "config.direct-runtime.json": "WARP startup fallback"}.get(path.name)
        except (OSError, ValueError, RecursionError):
            break
        if isinstance(config, dict):
            warp = config.get("warp")
            if isinstance(warp, dict) and type(warp.get("enabled")) is bool:
                data["warp_pool"] = warp["enabled"]
            proxies = config.get("proxies")
            if isinstance(proxies, list):
                data["tor_fallback"] = any(p in ("socks5h://127.0.0.1:9050", "socks5://127.0.0.1:9050")
                                           for p in proxies)
                if data["warp_pool"] and warp.get("proxy_fallback") is False:
                    data["tor_fallback"] = False
                    data["fallback_disabled"] = True
        break
    return data


def activation(net, desired, features, ready):
    """Compare validated saved preferences with the running gateway's launch settings."""
    mode = net["launch_method"] if ready and net.get("pid") else None
    rows = {}

    def row(key, saved, active, special=None):
        state = special or ("unknown" if saved is None or active is None else
                            "applied" if saved == active else "pending")
        rows[key] = dict(saved=saved, active=active, state=state)

    row("route", desired if desired != "unknown" else None, mode)
    for key in ("warp_pool", "tor_fallback"):
        active = net[key] if mode == "auto" and net.get("verified") else None
        saved = features.get(key)
        special = None
        if desired in ("direct", "tor", "custom"):
            special = "inactive"
        elif desired == "auto" and mode and mode != "auto":
            special = "pending"
        elif active is not None and saved is True and active is False:
            if key == "warp_pool" and net.get("override"):
                special = "overridden"
            if key == "tor_fallback" and net.get("fallback_disabled"):
                special = "overridden"
        row(key, saved, active, special)
    return rows


def processes(gw, proc=Path("/proc")):
    rows = []
    for name, filename, expected in (
        ("Gateway", "proxy.pid", "opencode2api"),
        ("HTTP proxy", "strip-proxy.pid", "egress-strip-proxy.py"),
        ("WebUI", "webui.pid", "asanagi-webui.py"),
        ("Tor", "tor.pid", "tor"),
    ):
        row = dict(name=name, state="unknown", rss_kib=None, swap_kib=None)
        rows.append(row)
        try:
            pid = (gw / filename).read_text().strip()
            if not re.fullmatch(r"[1-9][0-9]{0,8}", pid):
                continue
            path = proc / pid
            try:
                with (path / "cmdline").open("rb") as f:
                    args = f.read(4096).split(b"\0")
                names = [os.path.basename(arg) for arg in args[:5]]
                if expected.encode() not in names:
                    row["state"] = "mismatch"
                    continue
                status = (path / "status").read_text()
            except FileNotFoundError:
                row["state"] = "not found"
                continue
            row["state"] = "present"
            for field, key in (("VmRSS", "rss_kib"), ("VmSwap", "swap_kib")):
                found = re.search(rf"^{field}:\s+(\d+) kB", status, re.M)
                if found:
                    row[key] = int(found[1])
        except (OSError, ValueError):
            continue
    return rows


class Dashboard:
    def __init__(self, guard):
        self.guard = guard
        self.path = guard.gw / "diagnostics.json"
        self.lock = threading.Lock()
        self.cache = None

    def load(self):
        try:
            with self.path.open("rb") as f:
                raw = f.read(4097)
        except FileNotFoundError:
            return DEFAULTS.copy()
        try:
            if len(raw) <= 4096:
                return validate(json.loads(raw))
        except (ValueError, RecursionError):
            pass
        raise ValueError("Saved diagnostics settings are invalid. Restore diagnostics.json before saving.")

    def save(self, body):
        if set(body) != {"settings", "revision"}:
            raise ValueError("Send settings and the current revision.")
        values = validate(body["settings"])
        with self.lock:
            if body["revision"] != revision(self.load()):
                raise Conflict("Settings changed elsewhere. Reload before saving.")
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                    temp = Path(f.name)
                    f.write((json.dumps(values, sort_keys=True) + "\n").encode())
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp, self.path)
            finally:
                if temp:
                    temp.unlink(missing_ok=True)
            self.cache = None
            saved = self.load()
            if saved != values:
                raise Conflict("Could not verify saved settings. Reload before continuing.")
            return {"settings": saved, "revision": revision(saved), "ok": True}

    def snapshot(self):
        with self.lock:
            opts = self.load()
            rev = revision(opts)
            now = time.monotonic()
            if self.cache and self.cache[0] == rev and now - self.cache[1] < 2:
                return self.cache[2]
            data = {"settings": opts, "revision": rev, "sampled": int(time.time())}
            if opts["enabled"]:
                limit = opts["limit"]
                data["traffic"] = route_metrics.snapshot(self.guard.proxy_log, limit, opts["threshold"])
                if opts["sessions"]:
                    data["sessions"] = session_metrics.snapshot(self.guard.db, limit)
                if opts["resources"]:
                    data["services"] = processes(self.guard.gw)
            self.cache = rev, now, data
            return data


def public_status(data):
    """Do not relay free-form guard output or unfiltered engine health to the browser."""
    gw = data.get("gateway")
    if isinstance(gw, dict):
        public = {"ready": gw.get("ready") is True, "status": "ok" if gw.get("status") == "ok" else "unknown"}
        for key, fields in (("models", ["exposed"]), ("warp", ["active", "size"]),
                            ("proxies", ["total", "healthy"])):
            info = gw.get(key)
            if isinstance(info, dict):
                public[key] = {f: info[f] if type(info.get(f)) is int else 0 for f in fields}
                if key == "warp":
                    state = info.get("status")
                    public[key]["status"] = state if state in ("ready","ok","connecting","disabled","error","degraded","starting","active","initializing","offline") else "unknown"
        data["gateway"] = public
    else:
        data["gateway"] = None
    data["db"].pop("path", None)
    data["tor"].pop("exit", None)
    if data["desired"] not in ("auto","tor","direct","custom"):
        data["desired"] = "unknown"
    if data["last_error"]:
        data["last_error"] = "Recovery reported an error. Inspect the local guard log."
    lines = []
    for line in data["activity"]:
        match = re.match(r"^\[([0-9 :+-]+)\]\s*(resume|recovery|wall|manual|panel|monitor):\s*(.*)", str(line))
        if match:
            stamp, category, msg = match.groups()
            status = "error" if re.search(r"error|failed|timed out|no healthy|rc=[1-9]", msg, re.I) else "activity"
            lines.append(f"[{stamp}] {category} · {status}")
    data["activity"] = lines
    return data
