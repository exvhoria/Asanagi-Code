#!/data/data/com.termux/files/usr/bin/sh
# ============================================================================
#  Asanagi Code — DNS egress proxy watchdog.
#  Single instance via flock; restarts the DNS proxy on 127.0.0.1:$PORT within
#  a minute if it dies. Started by the launcher on every invocation.
# ============================================================================
PORT="${ASANAGI_NET_PROXY_PORT:-8089}"
LOCK="/tmp/.asanagi-watchdog.lock"
export PROXY_DEBUG=1 ASANAGI_NET_PROXY_PORT="$PORT" PROXY_PORT="$PORT"

exec 9>"$LOCK" 2>/dev/null || exit 0
flock -n 9 2>/dev/null || exit 0

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
PROXY="$SELF_DIR/asanagi-proxy.py"
[ -f "$PROXY" ] || exit 0

while :; do
  if ! python3 -c "import socket; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', $PORT)); s.close()" 2>/dev/null; then
    pkill -f "asanagi-proxy.py" 2>/dev/null
    PROXY_DEBUG=1 nohup python3 "$PROXY" >> /tmp/asanagi-proxy.log 2>&1 &
    sleep 1
  fi
  sleep 60
done
