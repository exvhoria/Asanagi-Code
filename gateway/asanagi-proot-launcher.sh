#!/usr/bin/env bash
# Asanagi Code — PRoot launcher (split-runtime).
# The gateway runs in native Termux on 127.0.0.1:8123. If it is not healthy,
# repair it automatically through the authoritative Termux-side launcher
# instead of asking the user to run a script by hand.
set -u
BIN="/usr/local/libexec/asanagi/asanagi-v2-musl.bin"
THOME="${TERMUX_HOME:-/data/data/com.termux/files/home}"
GW="$THOME/.opencode-proxy"
API_URL="http://127.0.0.1:8123"

case "${1:-}" in
    --version|-v|--help|-h) exec "$BIN" "$@" ;;
esac

gw_healthy() {
    curl --noproxy '*' -fsS --connect-timeout 3 --max-time 5 "$API_URL/healthz" 2>/dev/null |
        jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}

if ! gw_healthy; then
    printf '[*] Asanagi gateway tidak sehat — memperbaiki otomatis...\n' >&2
    if [ -x "$GW/gateway-launch.sh" ]; then
        bash "$GW/gateway-launch.sh" start 9>&- >&2 || bash "$GW/repair-gateway.sh" 9>&- >&2 || true
    elif [ -x "$GW/repair-gateway.sh" ]; then
        bash "$GW/repair-gateway.sh" >&2 || true
    fi
    sleep 2
fi

if ! gw_healthy; then
    printf '[!] Gateway masih tidak sehat. Log: %s/gateway-launch.log\n' "$GW" >&2
    exit 1
fi

# Keep the self-healing helpers alive from either side of the split runtime.
for helper in watchdog.sh watchdog2.sh supervisor-keeper.sh dns-healer.sh; do
    [ -x "$GW/$helper" ] || continue
    pat="${helper//./\\.}"
    pgrep -f "$pat" >/dev/null 2>&1 || setsid nohup "$GW/$helper" </dev/null >/dev/null 2>&1 &
done

if [ "${1:-}" = "serve" ]; then
    cd "${HOME:-/root}" 2>/dev/null || true
fi
exec "$BIN" "$@"
