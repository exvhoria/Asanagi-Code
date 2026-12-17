#!/data/data/com.termux/files/usr/bin/bash
# tor-manager.sh — Tor fallback egress lifecycle for the Asanagi gateway.
# openhop-style fallback: when the WARP anonymous pool is exhausted, the engine
# tries the explicitly enabled proxies from config.json, including Tor SOCKS.
set -u

GW="${ASANAGI_GW:-/data/data/com.termux/files/home/.opencode-proxy}"
CFG="$GW/config.json"
TOR_PROXY_URL="socks5h://127.0.0.1:9050"
SOCKS_PORT=9050
CTRL_PORT=9051
TOR_PID_FILE="$GW/tor.pid"
CFG_MARK="$GW/tor-config-updated"

if [ "$(id -u 2>/dev/null || echo 1000)" = "0" ] && [ -w /etc ] && [ -d /var/lib ]; then
    TORRC="/etc/tor/torrc"
    TOR_DATA="/var/lib/tor"
    TOR_COOKIE="/var/lib/tor/control_auth_cookie"
    TOR_LOG="/var/log/tor/notices.log"
    TOR_INNER_PID="/var/lib/tor/tor.pid"
    TOR_STDOUT="/var/log/tor/stdout.log"
else
    TOR_DIR="$GW/tor"
    TORRC="$TOR_DIR/torrc"
    TOR_DATA="$TOR_DIR/data"
    TOR_COOKIE="$TOR_DIR/control_auth_cookie"
    TOR_LOG="$TOR_DIR/notices.log"
    TOR_INNER_PID="$TOR_DIR/tor.pid"
    TOR_STDOUT="$TOR_DIR/stdout.log"
fi

say() { printf '[tor-manager %s] %s\n' "$(date '+%F %T %Z')" "$*"; }

find_tor() {
    local c
    for c in /usr/sbin/tor /usr/bin/tor "${PREFIX:-/data/data/com.termux/files/usr}/bin/tor" "${HOME:-/data/data/com.termux/files/home}/.local/bin/tor"; do
        [ -x "$c" ] && { printf '%s\n' "$c"; return 0; }
    done
    c=$(command -v tor 2>/dev/null || true)
    [ -n "$c" ] && { printf '%s\n' "$c"; return 0; }
    return 1
}

# From native Termux, re-enter the Ubuntu PRoot where the Tor package lives.
if ! find_tor >/dev/null 2>&1 && [ ! -e /run/systemd/resolve/stub-resolv.conf ] \
   && command -v proot-distro >/dev/null 2>&1; then
    exec proot-distro login ubuntu -- bash "$0" "$@" 9>&-
fi

TOR_BIN="$(find_tor 2>/dev/null || true)"

tor_pids() {
    local p pid cmd
    for p in /proc/[0-9]*; do
        pid="${p#/proc/}"
        [ "$pid" = "$$" ] && continue
        [ -r "/proc/$pid/cmdline" ] || continue
        cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null) || continue
        case "$cmd" in
            *"/tor "*|"tor "*) ;;
            *) continue ;;
        esac
        case "$cmd" in
            *"-f $TORRC"*|*"-f$TORRC"*) printf '%s\n' "$pid" ;;
        esac
    done
}

tor_running() {
    local p
    p=$(cat "$TOR_PID_FILE" 2>/dev/null || true)
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
        tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q -- "$TORRC" && { printf '%s\n' "$p"; return 0; }
    fi
    p=$(tor_pids | head -1)
    if [ -n "$p" ]; then
        printf '%s\n' "$p" > "$TOR_PID_FILE" 2>/dev/null || true
        printf '%s\n' "$p"
        return 0
    fi
    return 1
}

write_torrc() {
    mkdir -p "$(dirname "$TORRC")" "$TOR_DATA" "$(dirname "$TOR_COOKIE")" \
        "$(dirname "$TOR_LOG")" "$(dirname "$TOR_INNER_PID")" 2>/dev/null || true
    chmod 700 "$TOR_DATA" 2>/dev/null || true
    if [ -f "$TORRC" ] && grep -q 'Asanagi Code.*tor-manager' "$TORRC" 2>/dev/null \
       && grep -q '^SocksPort .*9050' "$TORRC" \
       && grep -q '^ControlPort .*9051' "$TORRC" \
       && grep -q '^CookieAuthentication 1' "$TORRC"; then
        return 0
    fi
    [ -f "$TORRC" ] && [ ! -f "$TORRC.asanagi-bak" ] && cp -a "$TORRC" "$TORRC.asanagi-bak" 2>/dev/null || true
    {
        printf '# Asanagi Code — Tor fallback (managed by tor-manager.sh)\n'
        [ "$(id -u 2>/dev/null || echo 1000)" = "0" ] && printf 'User root\n'
        printf 'DataDirectory %s\n' "$TOR_DATA"
        printf 'SocksPort 127.0.0.1:%s IsolateSOCKSAuth\n' "$SOCKS_PORT"
        printf 'SocksPolicy accept 127.0.0.1\n'
        printf 'ControlPort 127.0.0.1:%s\n' "$CTRL_PORT"
        printf 'CookieAuthentication 1\n'
        printf 'CookieAuthFile %s\n' "$TOR_COOKIE"
        printf 'PidFile %s\n' "$TOR_INNER_PID"
        printf 'Log notice file %s\n' "$TOR_LOG"
    } > "$TORRC.tmp" && mv "$TORRC.tmp" "$TORRC"
    chmod 600 "$TORRC" 2>/dev/null || true
}

tor_ctl() {
    python3 - "$TOR_COOKIE" "$@" <<'PY'
import socket, sys
cookie_path, cmd = sys.argv[1], sys.argv[2]
try:
    cookie = open(cookie_path, 'rb').read().hex()
except OSError as exc:
    print(f'COOKIE_ERR:{exc}')
    sys.exit(2)
try:
    sock = socket.create_connection(('127.0.0.1', 9051), timeout=5)
except OSError as exc:
    print(f'CONNECT_ERR:{exc}')
    sys.exit(3)
f = sock.makefile('rwb')

def send(line):
    f.write((line + '\r\n').encode())
    f.flush()
    lines = []
    while True:
        raw = f.readline()
        if not raw:
            break
        text = raw.decode(errors='replace').strip()
        lines.append(text)
        if len(text) >= 4 and text[3] == ' ':
            break
    return lines

try:
    reply = send(f'AUTHENTICATE {cookie}')
    if not any(item.startswith('250') for item in reply):
        print('AUTH_ERR:' + ' | '.join(reply))
        sys.exit(4)
    reply = send(cmd)
    print('\n'.join(reply))
    if not any(item.startswith('250') for item in reply):
        sys.exit(5)
    try:
        f.write(b'QUIT\r\n')
        f.flush()
    except Exception:
        pass
except Exception as exc:
    print(f'CTL_ERR:{type(exc).__name__}:{exc}')
    sys.exit(6)
finally:
    try:
        f.close()
    except Exception:
        pass
    sock.close()
PY
}

bootstrap_progress() {
    local out
    out=$(tor_ctl 'GETINFO status/bootstrap-phase' 2>/dev/null || true)
    printf '%s\n' "$out" | grep -oE 'PROGRESS=[0-9]+' | head -1 | cut -d= -f2
}

ensure_proxy_config() {
    [ -r "$CFG" ] || return 1
    python3 - "$CFG" "$TOR_PROXY_URL" <<'PY'
import json, os, sys
cfg_path, tor_url = sys.argv[1], sys.argv[2]
try:
    cfg = json.load(open(cfg_path))
except Exception as exc:
    print(f'tor: cannot read config: {exc}', file=sys.stderr)
    sys.exit(1)
changed = False
proxies = cfg.get('proxies')
if not isinstance(proxies, list):
    proxies = ['direct']
    cfg['proxies'] = proxies
    changed = True
if tor_url not in proxies:
    if proxies and proxies[0] == 'direct':
        proxies.insert(1, tor_url)
    else:
        proxies.append(tor_url)
    changed = True
warp = cfg.setdefault('warp', {})
if warp.get('proxy_fallback') is not True:
    warp['proxy_fallback'] = True
    changed = True
if changed:
    tmp = cfg_path + '.tor.tmp'
    with open(tmp, 'w') as fh:
        json.dump(cfg, fh, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_path)
    sys.exit(0)
sys.exit(1)
PY
}

# Returns 0 when ensure_proxy_config changed the live config.
patch_config() {
    if ensure_proxy_config >/dev/null 2>&1; then
        touch "$CFG_MARK" 2>/dev/null || true
        say "config: Tor fallback proxy added to $CFG"
        return 0
    fi
    return 1
}

install_tor() {
    if [ -n "$TOR_BIN" ]; then
        say "tor already installed: $TOR_BIN"
        return 0
    fi
    say "installing tor..."
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq >/dev/null 2>&1 || true
        apt-get install -y -qq --no-install-recommends tor 2>&1 | tail -5
    elif command -v pkg >/dev/null 2>&1; then
        pkg install -y tor 2>&1 | tail -5
    elif command -v apk >/dev/null 2>&1; then
        apk add --no-cache tor 2>&1 | tail -5
    else
        say "no supported package manager found for tor"
        return 1
    fi
    TOR_BIN="$(find_tor 2>/dev/null || true)"
    [ -n "$TOR_BIN" ] || { say "tor installation finished but binary was not found"; return 1; }
    say "tor installed: $TOR_BIN"
}

start_tor() {
    local p progress tries
    if p=$(tor_running); then
        patch_config || true
        progress=$(bootstrap_progress || true)
        say "tor already running pid=$p bootstrap=${progress:-?}%"
        return 0
    fi
    if [ -z "$TOR_BIN" ]; then
        say "tor not installed; run tor-manager.sh install"
        return 1
    fi
    write_torrc
    mkdir -p "$(dirname "$TOR_STDOUT")" 2>/dev/null || true
    setsid nohup "$TOR_BIN" -f "$TORRC" --RunAsDaemon 0 </dev/null >> "$TOR_STDOUT" 2>&1 9>&- &
    p=$!
    printf '%s\n' "$p" > "$TOR_PID_FILE"
    say "starting tor pid=$p config=$TORRC"
    for tries in $(seq 1 70); do
        if ! kill -0 "$p" 2>/dev/null && ! tor_running >/dev/null; then
            say "tor exited during startup; log: $(tail -n 2 "$TOR_LOG" 2>/dev/null | tr '\n' ' ')"
            return 1
        fi
        progress=$(bootstrap_progress || true)
        [ "${progress:-0}" = "100" ] && break
        sleep 1
    done
    if [ "${progress:-0}" != "100" ]; then
        say "tor bootstrap timeout (progress=${progress:-?}%)"
        patch_config || true
        return 1
    fi
    say "tor ready pid=$p bootstrap=100%"
    patch_config || true
    return 0
}

stop_tor() {
    local pids p
    pids=$(tor_pids)
    if [ -z "$pids" ]; then
        rm -f "$TOR_PID_FILE"
        say "tor not running"
        return 0
    fi
    for p in $pids; do
        say "stopping tor pid=$p"
        kill -TERM "$p" 2>/dev/null || true
    done
    for _ in $(seq 1 20); do
        [ -z "$(tor_pids)" ] && break
        sleep 0.3
    done
    for p in $(tor_pids); do
        kill -KILL "$p" 2>/dev/null || true
    done
    rm -f "$TOR_PID_FILE"
    say "tor stopped"
}

tor_health() {
    local ip
    curl --noproxy '*' -fsS --max-time 20 --socks5-hostname "127.0.0.1:$SOCKS_PORT" \
        https://api.ipify.org 2>/dev/null
}

case "${1:-start}" in
    install)
        install_tor
        exit $? ;;
    start)
        start_tor
        exit $? ;;
    stop)
        stop_tor
        exit $? ;;
    newnym)
        if ! tor_running >/dev/null; then
            say "tor not running"
            exit 1
        fi
        out=$(tor_ctl 'SIGNAL NEWNYM' 2>&1) || { say "NEWNYM failed: $out"; exit 1; }
        say "NEWNYM sent (new Tor circuit on next connection)"
        exit 0 ;;
    health)
        if ! tor_running >/dev/null; then
            say "tor not running"
            exit 1
        fi
        if ip=$(tor_health) && [ -n "$ip" ]; then
            printf 'tor exit ip: %s\n' "$ip"
            exit 0
        fi
        say "tor SOCKS egress check failed"
        exit 1 ;;
    status)
        if p=$(tor_running); then
            progress=$(bootstrap_progress || true)
            printf 'running pid=%s socks=127.0.0.1:%s control=127.0.0.1:%s bootstrap=%s%%\n' \
                "$p" "$SOCKS_PORT" "$CTRL_PORT" "${progress:-?}"
            exit 0
        fi
        printf 'not-running\n'
        exit 1 ;;
    patch-config)
        patch_config
        exit $? ;;
    *) printf 'usage: %s {install|start|stop|status|health|newnym|patch-config}\n' "$0" >&2; exit 2 ;;
esac
