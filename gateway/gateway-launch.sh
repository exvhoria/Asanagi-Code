#!/data/data/com.termux/files/usr/bin/bash
# gateway-launch.sh — authoritative Asanagi gateway starter.
# One place for: resolver sanity, single-instance control, safe PID handling,
# detached start, and health verification. Every other startup path calls this.
set -u
GW=/data/data/com.termux/files/home/.opencode-proxy
BIN="$GW/bin/opencode2api"
CFG="$GW/config.json"
PID_FILE="$GW/proxy.pid"
LOG_FILE="$GW/proxy.log"
API="http://127.0.0.1:8123"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${TERMUX_HOME:-/data/data/com.termux/files/home}"
LAUNCH_LOG="$GW/gateway-launch.log"
LOCK_FILE="$GW/gateway-launch.lock"

exec 9>"$LOCK_FILE"
flock -w 60 9 || { printf 'gateway-launch: another launch in progress\n' >&2; exit 1; }
say() { printf '[launch %s] %s\n' "$(date '+%F %T %Z')" "$*" >> "$LAUNCH_LOG"; }

# --- 1. resolver ------------------------------------------------------------
RESOLV_PRIVATE="$GW/resolv.conf"
write_private_resolver() {
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 8.8.4.4\noptions timeout:2 attempts:3 no-aaaa\n' > "$RESOLV_PRIVATE"
    chmod 644 "$RESOLV_PRIVATE"
}
usable() {
    # Only a NON-loopback nameserver is usable. Android/Termux may expose
    # "nameserver ::1" where nothing listens -- the exact [::1]:53 fallback
    # that broke the Go pure resolver.
    [ -r "$1" ] || return 1
    grep -E '^[[:space:]]*nameserver[[:space:]]+' "$1" 2>/dev/null |
        grep -qvE '[[:space:]]+(127\.0\.0\.1|::1|0\.0\.0\.0)([[:space:]]|$)'
}
ensure_resolver() {
    write_private_resolver
    local tres="$PREFIX/etc/resolv.conf" target
    # Always make both possible resolver files readable. Termux owns its copy
    # with mode 600; changing permissions (not contents) lets the app UID read it.
    [ -f "$tres" ] && chmod a+r "$tres" 2>/dev/null || true
    target=$(readlink -f /etc/resolv.conf 2>/dev/null || true)
    [ -n "$target" ] && [ -f "$target" ] && chmod a+r "$target" 2>/dev/null || true
    if usable /etc/resolv.conf; then
        say "resolver: using readable /etc/resolv.conf"
        return 0
    fi
    if [ -f "$tres" ]; then
        if usable "$tres"; then say "resolver: using readable $tres"; return 0; fi
    fi
    # Last resort: install the private resolver at the canonical path only when
    # writable. System DNS content is never edited in place.
    if [ -w /etc/resolv.conf ] || [ -w /etc ]; then
        cp "$RESOLV_PRIVATE" /etc/resolv.conf && chmod 644 /etc/resolv.conf \
            && { say "resolver: installed private readable /etc/resolv.conf"; return 0; }
    fi
    if [ -w "$tres" ] || [ -w "$(dirname "$tres")" ]; then
        cp "$RESOLV_PRIVATE" "$tres" && chmod 644 "$tres" \
            && { say "resolver: installed private readable $tres"; return 0; }
    fi
    say "resolver: ERROR no readable nameserver config; refusing to launch"
    return 1
}

# --- 2. process identity / port --------------------------------------------
is_gw_pid() {
    local pid="$1" cwd arg found=0
    local -a args=()
    [[ "$pid" =~ ^[0-9]+$ && "$pid" != "$$" ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    [ -r "/proc/$pid/cmdline" ] || return 1
    mapfile -d '' -t args < "/proc/$pid/cmdline" 2>/dev/null || return 1
    # Accept absolute, ./bin/..., and bare names: in proot the process cwd
    # can be reported as "/" even though ./bin resolves to our gateway bin.
    case "${args[0]:-}" in
        *opencode2api) ;;
        *) return 1 ;;
    esac
    for arg in "${args[@]:1}"; do
        if [ "$found" -eq 1 ]; then
            case "$arg" in
                "$CFG"|config.json|./config.json) return 0 ;;
                config.direct-*.json|./config.direct-*.json|*/config.direct-*.json) return 0 ;;
                *) return 1 ;;
            esac
        fi
        [ "$arg" = "-config" ] && found=1
    done
    return 1
}
gw_pids() {
    local p
    for p in /proc/[0-9]*; do
        p="${p#/proc/}"; p="${p%/cmdline}"
        is_gw_pid "$p" && printf '%s\n' "$p"
    done
}
port_open() { (exec 3<>/dev/tcp/127.0.0.1/8123) 2>/dev/null && { exec 3>&-; return 0; }; return 1; }
healthy() {
    curl --noproxy '*' -fsS --max-time 4 "$API/healthz" 2>/dev/null |
        jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}

stop_gateway() {
    local pids stopped=0
    pids=$(gw_pids)
    for p in $pids; do
        say "stopping gateway pid=$p"
        kill -TERM "$p" 2>/dev/null || true
        for _ in $(seq 1 10); do is_gw_pid "$p" || break; sleep 0.5; done
        is_gw_pid "$p" && { kill -KILL "$p" 2>/dev/null || true; stopped=1; }
    done
    [ -z "$pids" ] || stopped=1
    rm -f "$PID_FILE"
    [ "$stopped" -eq 1 ]
}

start_once() {
    local cfg="$1" pid i
    cd "$GW" || return 1
    export HOME="$HOME_DIR" PREFIX="$PREFIX"
    export SSL_CERT_FILE="$PREFIX/etc/tls/cert.pem"
    export SSL_CERT_DIR="$PREFIX/etc/ssl/certs"
    export GOMEMLIMIT="${GOMEMLIMIT:-160MiB}"
    unset LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT
    setsid nohup "$BIN" -config "$cfg" </dev/null 9>&- >> "$LOG_FILE" 2>&1 &
    pid=$!
    printf '%s\n' "$pid" > "$PID_FILE"
    say "started pid=$pid config=$cfg"
    for i in $(seq 1 60); do
        healthy && return 0
        is_gw_pid "$pid" || { say "process $pid exited during startup"; return 1; }
        sleep 2
    done
    say "startup timeout for pid=$pid"
    return 1
}

# --- 3. main ----------------------------------------------------------------
case "${1:-start}" in
    stop) stop_gateway && say "stopped" || say "stop requested"; exit 0 ;;
    status)
        healthy && { printf 'ready\n'; exit 0; }
        printf 'not-ready\n'; exit 1 ;;
    start) ;;
    *) printf 'usage: %s {start|stop|status}\n' "$0" >&2; exit 2 ;;
esac
[ -x "$BIN" ] || { say "missing binary $BIN"; exit 1; }
[ -r "$CFG" ] || { say "missing config $CFG"; exit 1; }
ensure_resolver || exit 1

if healthy; then
    n=$(gw_pids | wc -l)
    if [ "$n" -le 1 ]; then say "already healthy (single instance)"; exit 0; fi
    say "healthy but $n instances -> pruning extras"
    cur=$(cat "$PID_FILE" 2>/dev/null || true)
    for p in $(gw_pids); do
        [ "$p" = "$cur" ] && continue
        kill -TERM "$p" 2>/dev/null || true
        sleep 1
        is_gw_pid "$p" && kill -KILL "$p" 2>/dev/null || true
    done
    exit 0
fi

if port_open; then
    say "port 8123 occupied by a non-ready process; refusing to kill unknown owner"
    exit 1
fi
stop_gateway || true

if start_once "$CFG"; then say "READY"; exit 0; fi

# WARP-init failure fallback WITHOUT touching config.json: use a temp copy.
TMP_CFG="$GW/config.direct-runtime.json"
if python3 - "$CFG" "$TMP_CFG" <<'PY'
import json, os, sys
c = json.load(open(sys.argv[1]))
c.setdefault('warp', {})['enabled'] = False
with open(sys.argv[2], 'w') as f:
    json.dump(c, f, indent=2)
os.chmod(sys.argv[2], 0o600)
PY
then
    say "retrying with temporary direct-only config (config.json untouched)"
    if start_once "$TMP_CFG"; then
        rm -f "$GW"/config.direct-[0-9]*.json 2>/dev/null || true
        say "READY (direct fallback)"
        exit 0
    fi
fi
say "FAILED"
exit 1
