#!/usr/bin/env python3
"""Quota recovery engine for Asanagi Code.

Portable pieces adapted from two community projects, rebuilt for the Asanagi
gateway (Termux/PRoot, OpenCode v2, stdlib only):

* Switchback (`opencode-unlimited`): detect the free-limit wall from the
  gateway log, rotate the egress route, clear client-side free-limit lockout
  rows, and optionally resume the chat that stopped on the wall.
* OpenCode Infinite (`opencode-infinite`): verify a fresh route with a real
  gateway probe before calling the rotation done, remember burned exits, and
  rotate the session identity on each new exit (the strip proxy already
  re-mints `x-opencode-session` on every request).

This module never kills OpenCode servers or unknown gateway processes. It only
uses the anchored `gateway-launch.sh` / `tor-manager.sh` helpers and writes its
own state under `~/.opencode-proxy`.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import threading
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_GW = Path(
    os.environ.get("ASANAGI_GW")
    or "/data/data/com.termux/files/home/.opencode-proxy"
)

DEFAULT_FEATURES: dict[str, Any] = {
    "session_strip": True,
    "warp_pool": True,
    "tor_fallback": True,
    "auto_rotate": True,
    "auto_resume": False,
    "auto_resume_auto_approve": False,
    "recovery_engine": "switchback",
}

BOOL_KEYS = {
    "session_strip",
    "warp_pool",
    "tor_fallback",
    "auto_rotate",
    "auto_resume",
    "auto_resume_auto_approve",
}
ENGINES = {"switchback", "infinite", "off"}
LOCKOUT_KEYS = (
    "free-limit",
    "go-upsell",
    "free_usage_limit",
    "usage_limit",
    "quota_exceeded",
)
WALL_MARKERS = (
    '"event":"warp_429_exhausted"',
    '"event":"warp_proxy_fallback"',
    "free_tier_daily_quota_exhausted",
    "free usage limit",
    "free-tier usage limit",
    "usage limit reached",
    "exceeded your current quota",
    "rate limit exceeded",
    "rate_limit_exceeded",
    "quota exceeded",
    "quota_exceeded",
)
PROBE_MODEL = "deepseek-v4.1-flash-free"
NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_json(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as fh:
            temp = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def normalize_features(raw: Any) -> dict[str, Any]:
    out = dict(DEFAULT_FEATURES)
    if not isinstance(raw, dict):
        return out
    for key in BOOL_KEYS:
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    engine = str(raw.get("recovery_engine", out["recovery_engine"])).strip().lower()
    if engine in ENGINES:
        out["recovery_engine"] = engine
    return out


def load_features(path: Path) -> dict[str, Any]:
    return normalize_features(read_json(path, {}))


def save_features(path: Path, raw: Any) -> dict[str, Any]:
    data = normalize_features(raw)
    write_json(path, data)
    return data


def quota_error(err: Any) -> bool:
    if not isinstance(err, dict):
        return False
    if str(err.get("type", "")) == "provider.quota":
        return True
    if "free usage limit" in str(err.get("message", "")).lower():
        return True
    try:
        return "free usage limit" in json.dumps(err).lower()
    except Exception:
        return False


def without_recovered_warnings(text: str) -> str:
    """Ignore intermediate warnings only with a matching successful final record.

    Never infer recovery from another request or from a missing completion.
    IDs are transient and do not leave this scan.
    """
    if "warp_proxy_fallback" not in text and "warp_429_exhausted" not in text:
        return text
    warnings = []
    completed = set()
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if "request_id" not in line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        rid = row.get("request_id")
        if not isinstance(rid, str) or not rid:
            continue
        if row.get("event") in ("warp_429_exhausted", "warp_proxy_fallback"):
            warnings.append((index, rid))
        elif (row.get("event") == "request_routed" and row.get("outcome") == "success"
              and type(row.get("status")) is int and 200 <= row["status"] < 300):
            completed.add(rid)
    for index, rid in warnings:
        if rid in completed:
            lines[index] = ""
    return "".join(lines)


class Guard:
    """One recovery loop shared by the control panel and CLI tests."""

    def __init__(
        self,
        gw: Path | str = DEFAULT_GW,
        db: Path | str | None = None,
        binary: Path | str | None = None,
        home: Path | str | None = None,
        env_mode: str = "termux",
        log_path: Path | str | None = None,
    ) -> None:
        self.gw = Path(gw)
        self.db = Path(db) if db else None
        self.binary = Path(binary) if binary else None
        self.home = Path(home) if home else Path(os.environ.get("HOME", "/root"))
        self.env_mode = env_mode
        self.features_path = self.gw / "features.json"
        self.state_path = self.gw / "quota-guard-state.json"
        self.log_path = Path(log_path) if log_path else self.gw / "quota-guard.log"
        self.proxy_log = self.gw / "proxy.log"
        self.lock = threading.RLock()
        self._resume_busy = threading.Lock()
        self.state = read_json(self.state_path, {})
        if not isinstance(self.state, dict):
            self.state = {}
        self.state.setdefault("offset", 0)
        self.state.setdefault("initialized", False)
        self.state.setdefault("last_wall", 0.0)
        self.state.setdefault("cooldown_until", 0.0)
        self.state.setdefault("rotations", [])
        self.state.setdefault("resumed", {})
        self.state.setdefault("burned", [])
        self.state.setdefault("activity", [])
        self.state.setdefault("last_scan", 0.0)
        self.state.setdefault("last_exit", "")
        self.state.setdefault("last_error", "")
        self._last_stuck = 0

    # ------------------------------------------------------------------ utils
    def _save(self) -> None:
        try:
            write_json(self.state_path, self.state)
        except OSError:
            pass

    def log(self, message: str) -> None:
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
        try:
            self.gw.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        activity = self.state.setdefault("activity", [])
        activity.append(line)
        del activity[:-80]
        self._save()

    def _run(self, cmd: list[str], timeout: int = 30, cwd: Path | None = None,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _http_json(self, url: str, timeout: float = 4.0) -> dict[str, Any] | None:
        try:
            with NO_PROXY_OPENER.open(url, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def health(self) -> dict[str, Any] | None:
        data = self._http_json("http://127.0.0.1:8123/healthz")
        if not isinstance(data, dict):
            return None
        if data.get("ready") is True and data.get("status") == "ok":
            return data
        return None

    def current_method(self) -> str:
        for name in ("egress-method.active", "egress-method"):
            try:
                value = (self.gw / name).read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            if value in ("auto", "tor", "direct", "custom"):
                return value
        return "auto"

    def _config(self) -> dict[str, Any]:
        data = read_json(self.gw / "config.json", {})
        return data if isinstance(data, dict) else {}

    def _server_key(self) -> str:
        keys = self._config().get("server_keys")
        if isinstance(keys, list):
            for key in keys:
                if isinstance(key, str) and key:
                    return key
        return ""

    def custom_available(self) -> bool:
        proxies = self._config().get("proxies")
        if not isinstance(proxies, list):
            return False
        for item in proxies:
            if not isinstance(item, str):
                continue
            if item in ("", "direct", "socks5h://127.0.0.1:9050", "socks5://127.0.0.1:9050"):
                continue
            return True
        return False

    def tor_running(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", 9050), timeout=1.0):
                return True
        except OSError:
            return False

    def tor_exit(self) -> str:
        manager = self.gw / "tor-manager.sh"
        if not manager.is_file():
            return ""
        try:
            proc = self._run(["bash", str(manager), "health"], timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        match = re.search(r"tor exit ip:\s*(\S+)", proc.stdout or "")
        return match.group(1) if match else ""

    def _set_method(self, method: str) -> None:
        write_text(self.gw / "egress-method", method + "\n")

    def _gateway_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["ASANAGI_GW"] = str(self.gw)
        env["ASANAGI_FORCE_RESTART"] = "1"
        env["HOME"] = str(self.home)
        env.pop("LD_PRELOAD", None)
        env.pop("LD_LIBRARY_PATH", None)
        env.pop("LD_AUDIT", None)
        return env

    def restart_gateway(self, force: bool = True) -> bool:
        launcher = self.gw / "gateway-launch.sh"
        if not launcher.is_file():
            self.log("recovery: gateway-launch.sh is missing")
            return False
        env = self._gateway_env()
        if not force:
            env.pop("ASANAGI_FORCE_RESTART", None)
        try:
            proc = self._run(["bash", str(launcher), "start"], timeout=300, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"recovery: gateway restart failed: {type(exc).__name__}: {exc}")
            return False
        if proc.returncode != 0:
            tail = (proc.stdout or "").strip().splitlines()[-1:] or ["no output"]
            self.log(f"recovery: gateway restart rc={proc.returncode}: {tail[-1][:200]}")
            return False
        return self.health() is not None

    def switch_method(self, method: str) -> bool:
        if method not in ("auto", "tor", "direct", "custom"):
            raise ValueError("unknown egress method")
        if method == "custom" and not self.custom_available():
            raise ValueError("custom method needs a custom proxy in config.json")
        self._set_method(method)
        return self.restart_gateway(force=True)

    def rotate_tor(self) -> bool:
        manager = self.gw / "tor-manager.sh"
        if not manager.is_file() or not self.tor_running():
            return False
        old = self.state.get("last_exit") or self.tor_exit()
        try:
            proc = self._run(["bash", str(manager), "newnym"], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if proc.returncode != 0:
            self.log("recovery: Tor NEWNYM failed")
            return False
        for _ in range(4):
            time.sleep(2)
            ip = self.tor_exit()
            if ip and ip != old:
                self.state["last_exit"] = ip
                self.state["burned"] = (self.state.get("burned") or [])[-30:]
                if old:
                    self.state["burned"].append(old)
                self.log(f"recovery: new Tor exit {ip}")
                return True
        self.log("recovery: Tor returned the same exit")
        return False

    def _allow_rotation(self) -> bool:
        now = time.time()
        rotations = [float(x) for x in (self.state.get("rotations") or []) if str(x).replace(".", "", 1).isdigit()]
        rotations = [x for x in rotations if now - x < 900]
        self.state["rotations"] = rotations
        if now < float(self.state.get("cooldown_until", 0) or 0):
            return False
        if len(rotations) >= 3:
            self.state["cooldown_until"] = now + 300
            self.log("recovery: 3 rotations in 15 min - pausing for 5 min")
            return False
        return True

    def _record_rotation(self) -> None:
        self.state.setdefault("rotations", []).append(time.time())
        self.state["rotations"] = self.state["rotations"][-20:]
        self._save()

    def probe_gateway(self) -> bool | None:
        key = self._server_key()
        if not key:
            return None
        body = json.dumps({
            "model": PROBE_MODEL,
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 1,
            "temperature": 0,
        }).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:8123/v1/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
        )
        try:
            with NO_PROXY_OPENER.open(req, timeout=75) as resp:
                text = resp.read(4096).decode("utf-8", "replace").lower()
                if resp.status == 429 or any(m in text for m in WALL_MARKERS):
                    return False
                return True
        except urllib.error.HTTPError as exc:
            text = ""
            try:
                text = exc.read(4096).decode("utf-8", "replace").lower()
            except OSError:
                pass
            if exc.code == 429 or any(m in text for m in WALL_MARKERS):
                return False
            return None
        except (OSError, urllib.error.URLError):
            return None

    def _switchback_rotate(self, method: str) -> bool:
        features = load_features(self.features_path)
        if method == "auto":
            if features.get("tor_fallback", True) and self.tor_running():
                self.log("recovery: moving auto route to Tor")
                if self.switch_method("tor"):
                    ip = self.tor_exit()
                    if ip:
                        self.state["last_exit"] = ip
                    return True
            self.log("recovery: restarting WARP auto route")
            return self.restart_gateway(force=True)
        if method == "tor":
            if self.rotate_tor():
                return True
            if self.custom_available():
                self.log("recovery: Tor did not rotate - moving to custom proxies")
                return self.switch_method("custom")
            return False
        if method == "custom":
            self.log("recovery: restarting custom proxy pool")
            return self.restart_gateway(force=True)
        self.log("recovery: direct egress has no route to rotate")
        return False

    def _infinite_rotate(self, method: str) -> bool:
        for attempt in range(1, 4):
            if not self._switchback_rotate(method):
                time.sleep(3)
                method = self.current_method()
                continue
            probe = self.probe_gateway()
            if probe is True:
                self.log(f"recovery: probe clean after attempt {attempt}")
                return True
            if probe is None:
                self.log(f"recovery: probe inconclusive after attempt {attempt}")
                return self.health() is not None
            exit_ip = self.tor_exit() if self.current_method() == "tor" else ""
            if exit_ip:
                self.state["last_exit"] = exit_ip
                burned = self.state.setdefault("burned", [])
                if exit_ip not in burned:
                    burned.append(exit_ip)
                    del burned[:-40]
            self.log(f"recovery: fresh route still limited (attempt {attempt})")
            time.sleep(3)
            method = self.current_method()
        return False

    def recover(self, reason: str = "wall", manual: bool = False) -> bool:
        with self.lock:
            features = load_features(self.features_path)
            engine = features.get("recovery_engine", "switchback")
            method = self.current_method()
            if engine == "off":
                self.log(f"recovery: engine is off ({reason})")
                return False
            if not manual and not self._allow_rotation():
                return False
            self.log(f"recovery: {engine} engine, method={method}, reason={reason}")
            if engine == "infinite":
                ok = self._infinite_rotate(method)
            else:
                ok = self._switchback_rotate(method)
            self._record_rotation()
            if ok:
                self._clear_lockout()
                self.state["last_error"] = ""
                self.log("recovery: route is healthy again")
                if features.get("auto_resume") and not manual:
                    self.resume_sessions(limit=2)
                return True
            self.state["last_error"] = "rotation did not produce a healthy route"
            self.state["cooldown_until"] = time.time() + 120
            self.log("recovery: no healthy route - cooling down 2 min")
            return False

    def rotate_now(self) -> bool:
        with self.lock:
            method = self.current_method()
            self.log(f"manual: new exit requested (method={method})")
            if method == "tor":
                ok = self.rotate_tor()
            elif method == "direct":
                self.log("manual: direct egress cannot rotate")
                ok = False
            else:
                ok = self.restart_gateway(force=True)
            self._record_rotation()
            if ok:
                self.log("manual: route is healthy")
            return ok

    # ------------------------------------------------------------- lockout/DB
    def _drafts_paths(self) -> list[Path]:
        return [
            self.home / ".local/share/opencode/drafts.sqlite",
            self.home / ".config/ai.opencode.desktop/drafts.sqlite",
            self.home / "AppData/Roaming/ai.opencode.desktop/drafts.sqlite",
        ]

    def _clear_lockout(self, strict=False) -> int:
        deleted = 0
        for path in self._drafts_paths():
            if not path.is_file():
                continue
            try:
                con = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=3)
                try:
                    marks = ",".join("?" for _ in LOCKOUT_KEYS)
                    cur = con.execute(f"DELETE FROM state WHERE key IN ({marks})", LOCKOUT_KEYS)
                    deleted += cur.rowcount
                    con.commit()
                finally:
                    con.close()
            except sqlite3.Error:
                if strict:
                    raise ValueError("Could not clear all lockout records. Check database permissions and locks.")
                continue
        if deleted:
            self.log(f"recovery: cleared {deleted} client lockout row(s)")
        return deleted

    def clear_lockout(self) -> int:
        with self.lock:
            return self._clear_lockout(strict=True)

    def _stuck_sessions(self, limit: int = 20) -> list[tuple[str, str]]:
        if not self.db or not self.db.is_file():
            return []
        try:
            con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=2.5)
        except sqlite3.Error:
            return []
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "session_v2" in tables:
                rows = con.execute(
                    "SELECT id, directory, title FROM session_v2 "
                    "WHERE time_archived IS NULL ORDER BY time_updated DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            elif "session" in tables:
                rows = con.execute(
                    "SELECT id, directory, title FROM session "
                    "WHERE time_archived IS NULL ORDER BY time_updated DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                return []
            out: list[tuple[str, str]] = []
            for sid, directory, title in rows:
                sid = str(sid or "")
                if not sid or sid.startswith("ses_probe") or title == "IP probe":
                    continue
                data = None
                from_v2 = False
                if "session_message" in tables:
                    row = con.execute(
                        "SELECT data FROM session_message WHERE session_id=? "
                        "AND type IN ('user','assistant') "
                        "ORDER BY COALESCE(seq, time_created) DESC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    data = row[0] if row else None
                    from_v2 = data is not None
                if data is None and "message" in tables:
                    row = con.execute(
                        "SELECT data FROM message WHERE session_id=? "
                        "ORDER BY time_created DESC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    data = row[0] if row else None
                if not data:
                    continue
                try:
                    parsed = json.loads(data)
                except (TypeError, ValueError):
                    continue
                if from_v2 and parsed.get("finish") != "error":
                    continue
                if quota_error(parsed.get("error")):
                    out.append((sid, str(directory or self.home)))
            self._last_stuck = len(out)
            return out
        except sqlite3.Error:
            return []
        finally:
            try:
                con.close()
            except sqlite3.Error:
                pass

    def stuck_sessions(self, limit: int = 20) -> list[dict[str, str]]:
        with self.lock:
            return [{"id": sid, "directory": directory} for sid, directory in self._stuck_sessions(limit)]

    def resume_sessions(self, limit: int = 3, force: bool = False) -> int:
        # A manual click and a monitor tick must never submit concurrent continuations.
        if not self._resume_busy.acquire(blocking=False):
            return 0
        try:
            return self._resume_once(limit, force)
        finally:
            self._resume_busy.release()

    def _resume_once(self, limit: int, force: bool) -> int:
        features = load_features(self.features_path)
        if not features.get("auto_resume") and not force:
            return 0
        if not self.binary or not Path(self.binary).is_file():
            self.log("resume: OpenCode binary is missing")
            return 0
        sessions = self._stuck_sessions(limit=20)
        if not sessions:
            return 0
        resumed = self.state.setdefault("resumed", {})
        now = time.time()
        count = 0
        for sid, directory in sessions[:limit]:
            last = float(resumed.get(sid, 0) or 0)
            if now - last < 1800:
                continue
            cwd = Path(directory)
            if not cwd.is_dir():
                cwd = self.home
            cmd = [str(self.binary), "run", "--standalone"]
            if features.get("auto_resume_auto_approve"):
                cmd.append("--auto")
            cmd.extend(["--session", sid, "continue"])
            env = os.environ.copy()
            env["HOME"] = str(self.home)
            env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
            env.setdefault("TMPDIR", str(self.home / "tmp"))
            cert = Path("/data/data/com.termux/files/usr/etc/tls/cert.pem")
            if cert.is_file():
                env.setdefault("SSL_CERT_FILE", str(cert))
                env.setdefault("NODE_EXTRA_CA_CERTS", str(cert))
                env.setdefault("CURL_CA_BUNDLE", str(cert))
            env.pop("LD_PRELOAD", None)
            env.pop("LD_LIBRARY_PATH", None)
            env.pop("LD_AUDIT", None)
            if sid not in dict(self._stuck_sessions(limit=20)):
                continue
            self.log("resume: submitting continuation")
            success = False
            try:
                proc = self._run(cmd, timeout=180, cwd=cwd, env=env)
                success = proc.returncode == 0
                self.log(f"resume: rc={proc.returncode}")
            except subprocess.TimeoutExpired:
                self.log("resume: timed out")
            except OSError as exc:
                self.log(f"resume: failed: {type(exc).__name__}")
            resumed[sid] = time.time()
            self._save()
            count += int(success)
        return count

    # ---------------------------------------------------------------- monitor
    def _detect_wall(self) -> bool:
        if not self.proxy_log.is_file():
            return False
        try:
            size = self.proxy_log.stat().st_size
        except OSError:
            return False
        offset = int(self.state.get("offset", 0) or 0)
        if not self.state.get("initialized") or offset > size:
            self.state["offset"] = size
            self.state["initialized"] = True
            self._save()
            return False
        if size <= offset:
            return False
        try:
            with self.proxy_log.open("rb") as fh:
                fh.seek(offset)
                chunk = fh.read(size - offset)
        except OSError:
            return False
        self.state["offset"] = size
        self._save()
        text = without_recovered_warnings(chunk.decode("utf-8", "replace")).lower()
        if any(marker.lower() in text for marker in WALL_MARKERS):
            return True
        return text.count('"status":429') >= 3

    def tick(self) -> None:
        with self.lock:
            features = load_features(self.features_path)
            now = time.time()
            if not features.get("auto_rotate") and not features.get("auto_resume"):
                self._detect_wall()
                return
            wall = self._detect_wall()
            if wall:
                last = float(self.state.get("last_wall", 0) or 0)
                cooldown = float(self.state.get("cooldown_until", 0) or 0)
                if now - last >= 45 and now >= cooldown:
                    self.state["last_wall"] = now
                    self.log("wall: gateway reports free-tier exhaustion")
                    if features.get("auto_rotate"):
                        self.recover("wall")
                    elif features.get("auto_resume"):
                        self.resume_sessions(limit=2)
            if features.get("auto_resume") and now - float(self.state.get("last_scan", 0) or 0) >= 180:
                self.state["last_scan"] = now
                self.resume_sessions(limit=2)

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            features = load_features(self.features_path)
            health = self._http_json("http://127.0.0.1:8123/healthz")
            method = self.current_method()
            try:
                desired = (self.gw / "egress-method").read_text(encoding="utf-8").strip() or method
            except OSError:
                desired = method
            db_info: dict[str, Any] = {"path": str(self.db or ""), "size": 0, "stuck": self._last_stuck}
            now = time.time()
            if self.db and self.db.is_file():
                try:
                    db_info["size"] = self.db.stat().st_size
                except OSError:
                    pass
                if now - float(self.state.get("last_db_scan", 0) or 0) >= 15:
                    self._last_stuck = len(self._stuck_sessions(limit=20))
                    self.state["last_db_scan"] = now
                    db_info["stuck"] = self._last_stuck
                    self._save()
                elif self._last_stuck:
                    db_info["stuck"] = self._last_stuck
            rotations = [float(x) for x in (self.state.get("rotations") or []) if str(x).replace(".", "", 1).isdigit()]
            return {
                "gateway": health,
                "method": method,
                "desired": desired,
                "features": features,
                "tor": {
                    "running": self.tor_running(),
                    "exit": self.state.get("last_exit", ""),
                },
                "engine": features.get("recovery_engine", "switchback"),
                "last_wall": float(self.state.get("last_wall", 0) or 0),
                "cooldown": max(0, int(float(self.state.get("cooldown_until", 0) or 0) - now)),
                "rotations_15m": len([x for x in rotations if now - x < 900]),
                "last_error": self.state.get("last_error", ""),
                "db": db_info,
                "activity": (self.state.get("activity") or [])[-24:],
                "pid": os.getpid(),
            }
