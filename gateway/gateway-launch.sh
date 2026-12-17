#!/data/data/com.termux/files/usr/bin/bash
# gateway-launch.sh — authoritative Asanagi gateway starter.
# One place for: resolver sanity, single-instance control, safe PID handling,
# detached start, and health verification. Every other startup path calls this.
set -u
GW="${ASANAGI_GW:-/data/data/com.termux/files/home/.opencode-proxy}"
BIN="$GW/bin/opencode2api"
CFG="$GW/config.json"
PID_FILE="$GW/proxy.pid"
LOG_FILE="$GW/proxy.log"
API="http://127.0.0.1:8123"
ENGINE_PORT=8125
LISTEN_PORT=8123
ENGINE_API="http://127.0.0.1:${ENGINE_PORT}"
STRIP="$GW/egress-strip-proxy.py"
STRIP_PID="$GW/strip-proxy.pid"
STRIP_LOG="$GW/strip-proxy.log"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${TERMUX_HOME:-/data/data/com.termux/files/home}"
LAUNCH_LOG="$GW/gateway-launch.log"
LOCK_FILE="$GW/gateway-launch.lock"
TOR_MANAGER="$GW/tor-manager.sh"
TOR_CFG_MARK="$GW/tor-config-updated"
METHOD_FILE="$GW/egress-method"
METHOD_ACTIVE="$GW/egress-method.active"
FEATURES="$GW/features.json"
FEATURES_ACTIVE="$GW/features.active"
TOR_PROXY_URL="socks5h://127.0.0.1:9050"

feature_bool() {
    local key="$1" default="$2" value=""
    if [ -r "$FEATURES" ]; then
        value=$(jq -r --arg k "$key" --argjson d "$default" \
            'if type == "object" and has($k) then (.[$k] | tostring) else ($d | tostring) end' \
            "$FEATURES" 2>/dev/null || true)
    fi
    case "${value:-$default}" in true|True|1) printf 'true\n' ;; *) printf 'false\n' ;; esac
}

feature_hash() {
    if [ -r "$FEATURES" ]; then
        jq -cS '{warp_pool:(if has("warp_pool") then .warp_pool else true end),tor_fallback:(if has("tor_fallback") then .tor_fallback else true end)}' \
            "$FEATURES" 2>/dev/null || printf 'default\n'
    else
        printf 'default\n'
    fi
}

features_changed() {
    local current active
    current=$(feature_hash)
    active=$(cat "$FEATURES_ACTIVE" 2>/dev/null || true)
    [ -n "$current" ] && [ "$current" != "$active" ]
}

mark_features_active() {
    feature_hash > "$FEATURES_ACTIVE" 2>/dev/null || true
}

desired_egress_method() {
    local m=""
    [ -r "$METHOD_FILE" ] && m=$(tr -d '[:space:]' < "$METHOD_FILE" 2>/dev/null || true)
    case "$m" in
        auto|tor|direct|custom) printf '%s\n' "$m" ;;
        *) printf 'auto\n' ;;
    esac
}
active_egress_method() {
    local m=""
    [ -r "$METHOD_ACTIVE" ] && m=$(tr -d '[:space:]' < "$METHOD_ACTIVE" 2>/dev/null || true)
    case "$m" in
        auto|tor|direct|custom) printf '%s\n' "$m" ;;
        *) printf 'auto\n' ;;
    esac
}
gw_healthz() {
    curl --noproxy '*' -fsS --max-time 4 http://127.0.0.1:8123/healthz 2>/dev/null \
        | jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}

# Native Termux has no readable /etc/resolv.conf, so Go's pure resolver falls
# back to [::1]:53. Run the gateway inside the Ubuntu proot instead -- but keep
# that proot session alive as the gateway's parent: proot --kill-on-exit would
# otherwise kill a detached gateway as soon as the wrapper exits.
if [ "${ASANAGI_PROOT_CHILD:-0}" != "1" ] && [ ! -e /run/systemd/resolve/stub-resolv.conf ] \
   && command -v proot-distro >/dev/null 2>&1; then
    case "${1:-start}" in
        start)
            # Only short-circuit when the running gateway already matches the
            # requested egress method and features; otherwise re-enter PRoot
            # to switch or force a restart.
            if gw_healthz && [ "$(active_egress_method)" = "$(desired_egress_method)" ] \
               && ! features_changed && [ "${ASANAGI_FORCE_RESTART:-0}" != "1" ]; then
                exit 0
            fi
            setsid nohup env ASANAGI_PROOT_CHILD=1 ASANAGI_GW="$GW" \
                ASANAGI_FORCE_RESTART="${ASANAGI_FORCE_RESTART:-0}" \
                proot-distro login ubuntu -- \
                bash "$0" start 9>&- </dev/null >> "$LAUNCH_LOG" 2>&1 &
            ORIG_PID=$(cat "$PID_FILE" 2>/dev/null || true)
            for _ in $(seq 1 120); do
                CUR_PID=$(cat "$PID_FILE" 2>/dev/null || true)
                if gw_healthz && [ "$(active_egress_method)" = "$(desired_egress_method)" ] \
                   && ! features_changed \
                   && { [ "${ASANAGI_FORCE_RESTART:-0}" != "1" ] \
                        || { [ -n "$CUR_PID" ] && [ "$CUR_PID" != "$ORIG_PID" ]; }; }; then
                    exit 0
                fi
                sleep 2
            done
            exit 1 ;;
        stop)
            proot-distro login ubuntu -- env ASANAGI_GW="$GW" bash "$0" stop 9>&- || true
            exit 0 ;;
        *) exit 0 ;;
    esac
fi

exec 9>"$LOCK_FILE"
flock -w 60 9 || { printf 'gateway-launch: another launch in progress\n' >&2; exit 1; }
say() { printf '[launch %s] %s\n' "$(date '+%F %T %Z')" "$*" >> "$LAUNCH_LOG"; }

# Build a runtime config copy for a non-default egress method. config.json
# itself is never modified here; the engine reads the method copy instead.
write_method_config() {
    local kind="$1" out="$2"
    python3 - "$CFG" "$out" "$kind" "$TOR_PROXY_URL" \
        "$(feature_bool warp_pool true)" "$(feature_bool tor_fallback true)" <<'PY'
import json, os, sys
src, out, kind, tor_url, warp_pool, tor_fallback = sys.argv[1:7]
try:
    c = json.load(open(src))
except Exception as exc:
    print(f"cannot read config: {exc}", file=sys.stderr)
    sys.exit(1)
warp = c.setdefault('warp', {})
if kind == 'tor':
    warp['enabled'] = False
    c['proxies'] = [tor_url]
elif kind == 'direct':
    warp['enabled'] = False
    c['proxies'] = ['direct']
elif kind == 'custom':
    warp['enabled'] = False
    raw = c.get('proxies') if isinstance(c.get('proxies'), list) else []
    custom = [
        p for p in raw
        if isinstance(p, str) and p
        and p != 'direct'
        and p not in (tor_url, 'socks5://127.0.0.1:9050')
    ]
    if not custom:
        print('custom proxy method requires at least one custom proxy', file=sys.stderr)
        sys.exit(3)
    c['proxies'] = custom
elif kind == 'auto':
    warp['enabled'] = warp_pool == 'true'
    if tor_fallback != 'true':
        raw = c.get('proxies') if isinstance(c.get('proxies'), list) else []
        proxies = [
            p for p in raw
            if isinstance(p, str) and p
            and p not in (tor_url, 'socks5://127.0.0.1:9050')
        ]
        if not proxies:
            proxies = ['direct']
        c['proxies'] = proxies
        if proxies == ['direct']:
            warp['proxy_fallback'] = False
else:
    print(f"unsupported egress method: {kind}", file=sys.stderr)
    sys.exit(2)
tmp = out + '.tmp'
with open(tmp, 'w') as fh:
    json.dump(c, fh, indent=2)
os.chmod(tmp, 0o600)
os.replace(tmp, out)
PY
}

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

    usable /etc/resolv.conf && { say "resolver: /etc/resolv.conf OK"; return 0; }

    # Go reads /etc/resolv.conf and NOTHING else. A readable Termux copy is no
    # help if /etc/resolv.conf only says "nameserver ::1". Install a good
    # resolver at the canonical path, backing up the original once.
    local good=""
    usable "$tres" && good="$tres"
    [ -z "$good" ] && good="$RESOLV_PRIVATE"
    # Do not trust -w: in proot/supervisor contexts it can lie. Try, then verify.
    [ -e /etc/resolv.conf ] && [ ! -e /etc/resolv.conf.asanagi-bak ] \
        && cp -a /etc/resolv.conf /etc/resolv.conf.asanagi-bak 2>/dev/null || true
    cp "$good" /etc/resolv.conf 2>/dev/null && chmod 644 /etc/resolv.conf 2>/dev/null && usable /etc/resolv.conf \
        && { say "resolver: installed readable nameservers at /etc/resolv.conf"; return 0; }
    rm -f /etc/resolv.conf 2>/dev/null
    cp "$good" /etc/resolv.conf 2>/dev/null && chmod 644 /etc/resolv.conf 2>/dev/null && usable /etc/resolv.conf \
        && { say "resolver: replaced /etc/resolv.conf with readable nameservers"; return 0; }
    ln -sfn "$good" /etc/resolv.conf 2>/dev/null && usable /etc/resolv.conf \
        && { say "resolver: /etc/resolv.conf -> $good"; return 0; }
    # Termux-only namespace where /etc cannot be changed: at least leave the
    # private resolver readable and warn; the Go resolver may still fail.
    chmod a+r "$RESOLV_PRIVATE"
    say "resolver: WARNING cannot write /etc/resolv.conf; Go may fall back to [::1]:53"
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
                config.direct-*.json|./config.direct-*.json|*/config.direct-*.json|config.method-*.json|./config.method-*.json|*/config.method-*.json|config.phone-warp.json|*/config.phone-warp.json) return 0 ;;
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
port_open() { (exec 3<>/dev/tcp/127.0.0.1/"${ENGINE_PORT}") 2>/dev/null && { exec 3>&-; return 0; }; return 1; }
healthy() {
    curl --noproxy '*' -fsS --max-time 4 "$API/healthz" 2>/dev/null |
        jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}
engine_healthy() {
    curl --noproxy '*' -fsS --max-time 4 "$ENGINE_API/healthz" 2>/dev/null |
        jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}

is_strip_pid() {
    local pid="$1" arg
    local -a args=()
    [[ "$pid" =~ ^[0-9]+$ && "$pid" != "$$" ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    [ -r "/proc/$pid/cmdline" ] || return 1
    mapfile -d '' -t args < "/proc/$pid/cmdline" 2>/dev/null || return 1
    [ "${#args[@]}" -gt 0 ] || return 1
    case "${args[0]##*/}" in
        python|python3|python3.*) ;;
        *) return 1 ;;
    esac
    for arg in "${args[@]:1}"; do
        [ "$arg" = "$STRIP" ] && return 0
        case "$arg" in */egress-strip-proxy.py) return 0 ;; esac
    done
    return 1
}
strip_running() {
    local p q
    p=$(cat "$STRIP_PID" 2>/dev/null || true)
    if is_strip_pid "$p"; then
        return 0
    fi
    for q in /proc/[0-9]*; do
        q="${q#/proc/}"
        is_strip_pid "$q" && {
            printf '%s\n' "$q" > "$STRIP_PID"
            return 0
        }
    done
    return 1
}
stop_proxy() {
    local p q
    p=$(cat "$STRIP_PID" 2>/dev/null || true)
    if is_strip_pid "$p"; then
        say "stopping strip proxy pid=$p"
        kill -TERM "$p" 2>/dev/null || true
        for _ in $(seq 1 10); do kill -0 "$p" 2>/dev/null || break; sleep 0.3; done
        kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null || true
    fi
    rm -f "$STRIP_PID"
    for q in /proc/[0-9]*; do
        q="${q#/proc/}"
        is_strip_pid "$q" &&
            kill -TERM "$q" 2>/dev/null || true
    done
    return 0
}
start_proxy() {
    strip_running && { say "strip proxy already running"; return 0; }
    [ -f "$STRIP" ] || { say "strip proxy missing: $STRIP"; return 1; }
    command -v python3 >/dev/null 2>&1 || { say "strip proxy: python3 not found"; return 1; }
    setsid nohup python3 "$STRIP" "$LISTEN_PORT" "$ENGINE_PORT" "$FEATURES" </dev/null >> "$STRIP_LOG" 2>&1 9>&- &
    printf '%s\n' "$!" > "$STRIP_PID"
    say "started strip proxy pid=$! listen=$LISTEN_PORT engine=$ENGINE_PORT"
    for _ in $(seq 1 20); do
        (exec 3<>/dev/tcp/127.0.0.1/"$LISTEN_PORT") 2>/dev/null && { exec 3>&-; return 0; }
        sleep 0.3
    done
    say "strip proxy failed to bind port $LISTEN_PORT"
    return 1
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
    stop)
        stop_gateway
        stop_proxy
        rm -f "$METHOD_ACTIVE"
        if [ -f "$TOR_MANAGER" ]; then
            bash "$TOR_MANAGER" stop 2>&1 9>&- | while IFS= read -r line; do say "$line"; done
        fi
        say "stopped"
        exit 0 ;;
    status)
        healthy && { printf 'ready\n'; exit 0; }
        printf 'not-ready\n'; exit 1 ;;
    start) ;;
    *) printf 'usage: %s {start|stop|status}\n' "$0" >&2; exit 2 ;;
esac
[ -x "$BIN" ] || { say "missing binary $BIN"; exit 1; }
[ -r "$CFG" ] || { say "missing config $CFG"; exit 1; }
ensure_resolver || exit 1

DESIRED_METHOD="$(desired_egress_method)"
ACTIVE_METHOD="$(active_egress_method)"

# Method-specific egress profiles: build a runtime copy of config.json with
# feature-aware overrides. config.json itself is never edited.
ACTIVE_CFG="$CFG"
AUTO_CFG="$CFG"
case "$DESIRED_METHOD" in
    tor)
        if ! write_method_config tor "$GW/config.method-tor.json"; then
            say "FAILED: cannot write Tor-only egress config"
            exit 1
        fi
        ACTIVE_CFG="$GW/config.method-tor.json"
        say "egress method: tor-only (SOCKS5 $TOR_PROXY_URL)" ;;
    direct)
        if ! write_method_config direct "$GW/config.method-direct.json"; then
            say "FAILED: cannot write direct-only egress config"
            exit 1
        fi
        ACTIVE_CFG="$GW/config.method-direct.json"
        say "egress method: direct-only (no WARP, no proxy)" ;;
    custom)
        if ! write_method_config custom "$GW/config.method-custom.json"; then
            say "FAILED: custom egress method needs at least one custom proxy in config.json proxies[]"
            exit 1
        fi
        ACTIVE_CFG="$GW/config.method-custom.json"
        say "egress method: custom proxies only" ;;
    *)
        if ! write_method_config auto "$GW/config.method-auto.json"; then
            say "FAILED: cannot write Auto egress config"
            exit 1
        fi
        ACTIVE_CFG="$GW/config.method-auto.json"
        AUTO_CFG="$ACTIVE_CFG"
        if [ "$(feature_bool warp_pool true)" = "true" ]; then
            say "egress method: auto (WARP pool + Tor/custom fallback)"
        else
            say "egress method: auto (WARP pool disabled by feature)"
        fi ;;
esac

# openhop-style fallback: keep Tor ready so the engine can fall back from an
# exhausted WARP pool to the explicitly enabled Tor SOCKS proxy. Tor is only
# needed for the tor-only method or auto with the Tor fallback feature enabled.
START_TOR=0
if [ "$DESIRED_METHOD" = "tor" ]; then
    START_TOR=1
elif [ "$DESIRED_METHOD" = "auto" ] && [ "$(feature_bool tor_fallback true)" = "true" ]; then
    START_TOR=1
fi
if [ "$START_TOR" = "1" ] && [ -f "$TOR_MANAGER" ]; then
    bash "$TOR_MANAGER" start 2>&1 9>&- | while IFS= read -r line; do say "$line"; done
fi

# Phone-level Cloudflare WARP VPN: do NOT run our own WARP pool on top of it.
# Both lanes share the same Cloudflare exit quota and burn every free bucket
# together; WARP verification also times out inside the VPN. Keep config.json
# untouched and use a stable runtime copy with WARP disabled. Only applies to
# the auto method; explicit methods already pin their egress.
if [ "$DESIRED_METHOD" = "auto" ]; then
    TRACE=$(curl -fsS --max-time 5 https://1.1.1.1/cdn-cgi/trace 2>/dev/null || true)
    if printf '%s' "$TRACE" | grep -q '^warp=on'; then
        date +%s > "$GW/system-warp.active"
        ACTIVE_CFG="$GW/config.phone-warp.json"
        python3 - "$AUTO_CFG" "$ACTIVE_CFG" <<'PY'
import json, os, sys
c = json.load(open(sys.argv[1]))
c.setdefault('warp', {})['enabled'] = False
with open(sys.argv[2], 'w') as f:
    json.dump(c, f, indent=2)
os.chmod(sys.argv[2], 0o600)
PY
        say "system WARP VPN active -> gateway runs direct-only (config.json untouched)"
    else
        rm -f "$GW/system-warp.active"
    fi
fi

FEATURE_CHANGED=0
features_changed && FEATURE_CHANGED=1
FORCE_RESTART="${ASANAGI_FORCE_RESTART:-0}"

METHOD_RESTARTED=0
if healthy; then
    if [ "$ACTIVE_METHOD" != "$DESIRED_METHOD" ]; then
        say "egress method changed (${ACTIVE_METHOD} -> ${DESIRED_METHOD}); restarting gateway"
        stop_gateway || true
        stop_proxy || true
        METHOD_RESTARTED=1
    elif [ "$FEATURE_CHANGED" = "1" ] || [ "$FORCE_RESTART" = "1" ]; then
        say "gateway restart requested (method=$DESIRED_METHOD, feature_changed=$FEATURE_CHANGED, forced=$FORCE_RESTART); applying"
        stop_gateway || true
        stop_proxy || true
        METHOD_RESTARTED=1
    elif [ "$DESIRED_METHOD" = "auto" ] && [ -f "$TOR_CFG_MARK" ] \
         && [ "$(feature_bool tor_fallback true)" = "true" ]; then
        rm -f "$TOR_CFG_MARK"
        say "Tor fallback proxy newly added to config; restarting gateway to load it"
        stop_gateway || true
        stop_proxy || true
        METHOD_RESTARTED=1
    else
        rm -f "$TOR_CFG_MARK"
        n=$(gw_pids | wc -l)
        if [ "$n" -le 1 ]; then
            printf '%s\n' "$DESIRED_METHOD" > "$METHOD_ACTIVE" 2>/dev/null || true
            mark_features_active
            say "already healthy (single instance, method=$DESIRED_METHOD)"
            exit 0
        fi
        say "healthy but $n instances -> pruning extras"
        cur=$(cat "$PID_FILE" 2>/dev/null || true)
        for p in $(gw_pids); do
            [ "$p" = "$cur" ] && continue
            kill -TERM "$p" 2>/dev/null || true
            sleep 1
            is_gw_pid "$p" && kill -KILL "$p" 2>/dev/null || true
        done
        printf '%s\n' "$DESIRED_METHOD" > "$METHOD_ACTIVE" 2>/dev/null || true
        mark_features_active
        exit 0
    fi
fi

# Method switch requested while the gateway is degraded (e.g. strip proxy down
# with the old engine still alive): stop the old engine before starting new.
if [ "$METHOD_RESTARTED" -eq 0 ] && [ "$(active_egress_method)" != "$DESIRED_METHOD" ]; then
    say "egress method changed ($(active_egress_method) -> $DESIRED_METHOD); restarting gateway"
    stop_gateway || true
    stop_proxy || true
fi

# Engine alive behind a dead/hung strip proxy: just revive the proxy, but only
# when the running engine belongs to the requested egress method.
if [ "$(active_egress_method)" = "$DESIRED_METHOD" ] \
   && engine_healthy && { ! strip_running || ! healthy; }; then
    if [ "$FEATURE_CHANGED" = "1" ] || [ "$FORCE_RESTART" = "1" ]; then
        say "engine healthy but restart requested (feature_changed=$FEATURE_CHANGED, forced=$FORCE_RESTART)"
        stop_gateway || true
        stop_proxy || true
    else
        say "engine healthy but strip proxy down; reviving proxy"
        stop_proxy || true
        if start_proxy && healthy; then
            printf '%s\n' "$DESIRED_METHOD" > "$METHOD_ACTIVE" 2>/dev/null || true
            mark_features_active
            say "READY (strip proxy revived, method=$DESIRED_METHOD)"
            exit 0
        fi
    fi
fi

if port_open; then
    say "port ${ENGINE_PORT} occupied by a non-ready process; refusing to kill unknown owner"
    exit 1
fi
stop_gateway || true

start_proxy || true

keep_alive() {
    # In the proot child session: stay alive as the gateway's parent so
    # proot --kill-on-exit does not kill it. Exits when the gateway dies.
    local pid
    pid=$(cat "$PID_FILE" 2>/dev/null || true)
    [ -n "$pid" ] || exit 0
    say "keeping proot session alive for gateway pid=$pid"
    while kill -0 "$pid" 2>/dev/null; do sleep 60; done
}
if start_once "$ACTIVE_CFG"; then
    printf '%s\n' "$DESIRED_METHOD" > "$METHOD_ACTIVE" 2>/dev/null || true
    mark_features_active
    say "READY (method=$DESIRED_METHOD)"
    rm -f "$TOR_CFG_MARK"
    [ "${ASANAGI_PROOT_CHILD:-0}" = "1" ] && keep_alive
    exit 0
fi

# WARP-init failure fallback WITHOUT touching config.json: use a temp copy.
# Only the auto method runs WARP; explicit methods already run with warp off.
if [ "$DESIRED_METHOD" = "auto" ]; then
    TMP_CFG="$GW/config.direct-runtime.json"
    if python3 - "$AUTO_CFG" "$TMP_CFG" <<'PY'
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
            rm -f "$TOR_CFG_MARK"
            printf '%s\n' "$DESIRED_METHOD" > "$METHOD_ACTIVE" 2>/dev/null || true
            mark_features_active
            say "READY (direct fallback)"
            [ "${ASANAGI_PROOT_CHILD:-0}" = "1" ] && keep_alive
            exit 0
        fi
    fi
fi
say "FAILED"
exit 1
