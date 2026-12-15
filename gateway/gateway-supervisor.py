#!/usr/bin/env python3
import argparse
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

GW = Path("/data/data/com.termux/files/home/.opencode-proxy")
CONFIG = GW / "config.json"
REPAIR = GW / "repair-gateway.sh"
SYSTEM_WARP_MARKER = GW / "system-warp.active"
PROXY_LOG = GW / "proxy.log"
SUP_LOG = GW / "supervisor.log"
STATE_FILE = GW / "supervisor-state.json"
CONTROL = GW / "gateway-supervisor.warp-desired"
LOCK_FILE = GW / "gateway-supervisor.lock"
HEALTH_URL = "http://127.0.0.1:8123/healthz"
INTERVAL = 30
TAIL_BYTES = 262144
LOG_MAX = 2 * 1024 * 1024
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DAEMON = True
STOP = False


def on_stop(signum, frame):
    global STOP
    STOP = True


def log(message):
    line = f"[supervisor {time.strftime('%Y-%m-%d %H:%M:%S %Z')}] {message}"
    try:
        if SUP_LOG.exists() and SUP_LOG.stat().st_size > LOG_MAX:
            os.replace(SUP_LOG, GW / "supervisor.log.1")
        with SUP_LOG.open("a") as handle:
            handle.write(line + "\n")
    except Exception:
        pass
    if not DAEMON:
        print(line, flush=True)


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def write_json_atomic(path, data):
    mode = 0o600
    try:
        mode = path.stat().st_mode & 0o777
    except Exception:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_cfg():
    return read_json(CONFIG, {})


def read_state():
    return read_json(STATE_FILE, {})


def save_state(state):
    write_json_atomic(STATE_FILE, state)


def beat(value=None):
    try:
        (GW / "supervisor.heartbeat").write_text(str(int(value or time.time())) + "\n")
    except Exception:
        pass


def desired_warp():
    if CONTROL.exists():
        try:
            return CONTROL.read_text().strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            pass
    value = bool(read_cfg().get("warp", {}).get("enabled"))
    try:
        CONTROL.write_text("true\n" if value else "false\n")
        os.chmod(CONTROL, 0o600)
    except Exception:
        pass
    return value


def backup_config():
    try:
        stamp = int(time.time())
        target = CONFIG.with_name(f"config.json.bak-supervisor-{stamp}")
        target.write_bytes(CONFIG.read_bytes())
        os.chmod(target, 0o600)
        backups = sorted(GW.glob("config.json.bak-supervisor-*"), key=lambda p: p.stat().st_mtime)
        for old in backups[:-10]:
            old.unlink(missing_ok=True)
    except Exception as exc:
        log(f"config backup failed: {exc}")


def set_warp(enabled, reason, dry_run=False):
    # Operator/config state is authoritative. A transient WARP init failure
    # must not silently rewrite config.json and collapse the gateway to one
    # quota bucket; the launcher handles WARP at process start.
    log(f"WARP config write skipped ({reason}); config.json preserved")
    return
    cfg = read_cfg()
    current = bool(cfg.get("warp", {}).get("enabled"))
    if current == enabled:
        return False
    log(f"config warp.enabled {current} -> {enabled} ({reason})")
    if dry_run:
        return False
    backup_config()
    cfg.setdefault("warp", {})["enabled"] = enabled
    write_json_atomic(CONFIG, cfg)
    return True


def get_health(timeout=5):
    try:
        with OPENER.open(HEALTH_URL, timeout=timeout) as response:
            return json.load(response), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def wait_for_health(timeout=20):
    deadline = time.time() + timeout
    health = None
    error = "timeout"
    while time.time() < deadline:
        health, error = get_health()
        if healthy(health):
            return health, None
        time.sleep(2)
    return health, error


def wait_for_warp_ready(timeout=25):
    deadline = time.time() + timeout
    health = None
    error = "timeout"
    while time.time() < deadline:
        health, error = get_health()
        if healthy(health) and ((health.get("warp") or {}).get("status") == "ready"):
            return health, None
        time.sleep(2)
    return health, error


def tail_events(max_bytes=TAIL_BYTES):
    size = 0
    try:
        size = PROXY_LOG.stat().st_size
        with PROXY_LOG.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            data = handle.read().decode("utf-8", "replace")
    except Exception:
        return []
    lines = data.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]
    events = []
    for line in lines:
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def parse_time(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return 0.0


def last_route(events):
    status = None
    stamp = 0.0
    for event in events:
        if event.get("event") != "request_routed":
            continue
        value = parse_time(event.get("time", ""))
        if value >= stamp:
            stamp = value
            status = event.get("status")
    return status, stamp


def network_signature():
    for host, port in (("1.1.1.1", 80), ("2606:4700:4700::1111", 80)):
        family = socket.AF_INET if ":" not in host else socket.AF_INET6
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            sock.connect((host, port))
            return sock.getsockname()[0]
        except Exception:
            pass
        finally:
            sock.close()
    return "unknown"


def watchdog_running():
    heartbeat = GW / "watchdog.heartbeat"
    try:
        age = time.time() - heartbeat.stat().st_mtime
        if age > 180:
            return False
    except Exception:
        return False
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            cmd = path.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except Exception:
            continue
        if ".opencode-proxy/watchdog.sh" in cmd or ".opencode-proxy/watchdog2.sh" in cmd:
            return True
    return False


def repair(reason, dry_run=False, timeout=240):
    log(f"repair requested: {reason}")
    # Do not stop/restart from here: a transient health failure used to trigger
    # a repair loop that killed a healthy gateway. The authoritative launcher,
    # dns-healer and watchdog own recovery.
    log("repair disabled in supervisor; recovery is handled by gateway-launch.sh")
    return False
    if dry_run:
        log("repair skipped (dry run)")
        return False
    started = time.time()
    try:
        proc = subprocess.run(["bash", str(REPAIR)], capture_output=True, text=True, timeout=timeout)
        for line in (proc.stdout + proc.stderr).splitlines():
            log(f"  repair| {line}")
        health_after, _ = wait_for_health(20)
        state_text = health_after.get("status") if health_after else "unreachable"
        log(f"repair finished rc={proc.returncode} health={state_text} in {time.time() - started:.1f}s")
        return healthy(health_after)
    except subprocess.TimeoutExpired:
        log("repair timed out")
        return False
    except Exception as exc:
        log(f"repair failed: {exc}")
        return False


def healthy(health):
    return bool(health) and health.get("ready") is True and health.get("status") == "ok"


def idle(events, seconds=90):
    _, stamp = last_route(events)
    return stamp == 0.0 or (time.time() - stamp) >= seconds


def current_repair_delay(state):
    streak = int(state.get("repair_streak", 0))
    return min(900, 60 * (2 ** max(0, streak - 1)))


def reset_warp_backoff(state):
    state["warp_backoff"] = 900
    state["last_warp_attempt"] = 0.0
    state["warp_disabled_since"] = 0.0


def handle_health_failure(state, health, error, dry_run, warp_init_failed=False):
    now = time.time()
    state["health_failures"] = int(state.get("health_failures", 0)) + 1
    failures = state["health_failures"]
    if health:
        detail = f"status={health.get('status')} ready={health.get('ready')} issues={health.get('issues')}"
    else:
        detail = error or "no response"
    log(f"health not ok ({failures}): {detail}")
    threshold = 4 if watchdog_running() else 2
    allowed_at = float(state.get("next_repair_allowed", 0))
    if failures < threshold or now < allowed_at:
        return
    tried_warp = bool(read_cfg().get("warp", {}).get("enabled"))
    switched = False
    if tried_warp and (warp_init_failed or int(state.get("warp_repair_failures", 0)) >= 1):
        log("WARP startup failure while enabled; switching to direct for recovery")
        set_warp(False, "health repair fallback", dry_run)
        stamp = time.time()
        state["last_warp_attempt"] = stamp
        state["warp_backoff"] = max(1800, float(state.get("warp_backoff", 900)))
        state["warp_disabled_since"] = stamp
        state["warp_repair_failures"] = 0
        switched = True
    repair(f"health failures={failures}", dry_run)
    stamp = time.time()
    state["last_repair"] = stamp
    state["repair_streak"] = int(state.get("repair_streak", 0)) + 1
    state["next_repair_allowed"] = stamp + current_repair_delay(state)
    health_after, _ = wait_for_health(15)
    if healthy(health_after):
        log("health recovered after repair")
        state["health_failures"] = 0
        state["warp_repair_failures"] = 0
        state["healthy_since"] = time.time()
    elif tried_warp and not switched:
        state["warp_repair_failures"] = int(state.get("warp_repair_failures", 0)) + 1


def handle_direct_mode(state, events, want_warp, dry_run):
    if SYSTEM_WARP_MARKER.exists():
        return
    now = time.time()
    disabled_since = float(state.get("warp_disabled_since", 0))
    if disabled_since == 0:
        state["warp_disabled_since"] = now
        return
    last_attempt = float(state.get("last_warp_attempt", 0))
    backoff = float(state.get("warp_backoff", 900))
    if now - disabled_since < 60:
        return
    if last_attempt > 0 and now - last_attempt < backoff:
        return
    if not idle(events):
        log("WARP re-enable deferred: gateway busy")
        return
    log("trying WARP re-enable")
    set_warp(True, "supervisor re-enable", dry_run)
    repair("WARP re-enable attempt", dry_run)
    health_after, error_after = wait_for_warp_ready(25)
    warp_after = (health_after or {}).get("warp") or {}
    if healthy(health_after) and warp_after.get("status") == "ready":
        log(
            "WARP re-enabled: "
            f"active={warp_after.get('active')} standby={warp_after.get('standby')} "
            f"preload={warp_after.get('preload')} size={warp_after.get('size')}"
        )
        reset_warp_backoff(state)
        return
    reason = error_after if error_after else (health_after.get("issues") if health_after else "no health response")
    log(f"WARP re-enable failed: {reason}")
    set_warp(False, "WARP re-enable failed", dry_run)
    repair("fallback to direct after failed WARP re-enable", dry_run)
    state["last_warp_attempt"] = time.time()
    state["warp_backoff"] = min(3600, max(900, float(state.get("warp_backoff", 900)) * 2))
    state["warp_disabled_since"] = 0.0


def handle_warp_enabled(state, health, route_status, route_ts, last_ok, last_exhaust, want_warp, dry_run):
    if SYSTEM_WARP_MARKER.exists():
        return
    now = time.time()
    warp = health.get("warp") or {}
    if warp.get("status") != "ready":
        since = float(state.get("warp_unready_since", 0))
        if since == 0:
            state["warp_unready_since"] = now
        log(f"WARP enabled but state={warp.get('status')}")
        if now - since >= 120 and now >= float(state.get("next_repair_allowed", 0)):
            repair("WARP not ready", dry_run)
            stamp = time.time()
            state["last_repair"] = stamp
            state["repair_streak"] = int(state.get("repair_streak", 0)) + 1
            state["next_repair_allowed"] = stamp + current_repair_delay(state)
        return
    state["warp_unready_since"] = 0
    active = int(warp.get("active", 0) or 0)
    cooling = int(warp.get("cooling", 0) or 0)
    if last_exhaust > last_ok:
        since = float(state.get("warp_exhausted_since", 0))
        if since == 0:
            state["warp_exhausted_since"] = last_exhaust
            log("WARP exhaustion event observed")
    else:
        state["warp_exhausted_since"] = 0
    if active > 0 or cooling == 0:
        state["warp_zero_since"] = 0
    else:
        zero_since = float(state.get("warp_zero_since", 0))
        if zero_since == 0:
            state["warp_zero_since"] = now
            log(f"WARP has no active exits (cooling={cooling})")
    ex_since = float(state.get("warp_exhausted_since", 0))
    zero_since = float(state.get("warp_zero_since", 0))
    recent_failure = route_status not in (None, 200, "200") and route_ts > 0 and now - route_ts <= 600
    exhausted = ex_since > 0 and now - ex_since >= 300
    starved = zero_since > 0 and now - zero_since >= 120
    if not (exhausted or starved) or not recent_failure:
        return
    if not want_warp:
        return
    if now - float(state.get("last_direct_switch", 0)) < 600:
        return
    elapsed = now - (ex_since if exhausted else zero_since)
    log(f"WARP exhausted for {elapsed:.0f}s with recent failures; falling back to direct")
    set_warp(False, "WARP exhausted", dry_run)
    repair("direct fallback after WARP exhaustion", dry_run)
    stamp = time.time()
    state["last_repair"] = stamp
    state["last_direct_switch"] = stamp
    state["last_warp_attempt"] = stamp
    state["warp_backoff"] = max(1800, float(state.get("warp_backoff", 900)))
    state["warp_disabled_since"] = stamp
    state["warp_zero_since"] = 0
    state["warp_exhausted_since"] = 0


def step(state, dry_run=False):
    now = time.time()
    utc_day = int(now // 86400)
    if state.get("utc_day") != utc_day:
        if state.get("utc_day") is not None and desired_warp() and not bool(read_cfg().get("warp", {}).get("enabled")):
            log("UTC reset reached; shortening WARP retry backoff")
            state["warp_backoff"] = 900
            state["last_warp_attempt"] = 0.0
        state["utc_day"] = utc_day
    events = tail_events()
    warp_init_failed = False
    for event in events:
        if event.get("level") not in ("ERROR", "WARN"):
            continue
        blob = f"{event.get('msg', '')} {event.get('error', '')}"
        if "WARP" in blob and ("initialize" in blob or "create WARP device" in blob or "WARP is not enabled" in blob):
            stamp = parse_time(event.get("time", ""))
            if stamp > 0 and now - stamp <= 900:
                warp_init_failed = True
                break
    health, error = get_health()
    ok = healthy(health)
    signature = network_signature()
    previous = state.get("last_network", "")
    if signature != previous:
        if previous:
            log(f"network changed {previous} -> {signature}")
            state["last_network_change"] = now
            if desired_warp() and not bool(read_cfg().get("warp", {}).get("enabled")):
                state["warp_disabled_since"] = 0.0
                state["last_warp_attempt"] = 0.0
        state["last_network"] = signature
    if not ok:
        handle_health_failure(state, health, error, dry_run, warp_init_failed)
        if not dry_run:
            save_state(state)
        return
    state["health_failures"] = 0
    if not state.get("healthy_since"):
        state["healthy_since"] = now
    if now - float(state.get("healthy_since", now)) >= 300:
        state["repair_streak"] = 0
        state["next_repair_allowed"] = 0
    want_warp = desired_warp()
    warp_enabled = bool(read_cfg().get("warp", {}).get("enabled"))
    route_status, route_ts = last_route(events)
    last_ok = 0.0
    last_exhaust = 0.0
    for event in events:
        name = event.get("event")
        if name == "request_routed" and event.get("status") in (200, "200"):
            last_ok = max(last_ok, parse_time(event.get("time", "")))
        elif name == "warp_429_exhausted":
            last_exhaust = max(last_exhaust, parse_time(event.get("time", "")))
    state["last_route_status"] = route_status
    state["last_route_time"] = route_ts
    state["last_ok_route"] = last_ok
    state["last_exhaust_event"] = last_exhaust
    if warp_enabled:
        handle_warp_enabled(state, health, route_status, route_ts, last_ok, last_exhaust, want_warp, dry_run)
    elif want_warp:
        handle_direct_mode(state, events, want_warp, dry_run)
    if not dry_run:
        save_state(state)


def acquire_lock(dry_run):
    if dry_run:
        return True
    handle = open(LOCK_FILE, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()) + "\n")
    handle.flush()
    return handle


def main():
    global DAEMON
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    DAEMON = not args.once and not args.dry_run
    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    if not CONTROL.exists():
        desired_warp()
    lock = acquire_lock(args.dry_run)
    if lock is None:
        log("another supervisor instance is running; exiting")
        return 0
    state = read_state()
    log(f"start (pid={os.getpid()} dry_run={args.dry_run} once={args.once})")
    if args.once or args.dry_run:
        beat()
        step(state, args.dry_run)
        beat()
        log("single cycle complete")
        return 0
    while not STOP:
        try:
            beat()
            step(state)
            beat()
        except Exception as exc:
            log(f"cycle error: {type(exc).__name__}: {exc}")
        slept = 0
        while slept < INTERVAL and not STOP:
            time.sleep(1)
            slept += 1
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
