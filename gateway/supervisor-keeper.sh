#!/data/data/com.termux/files/usr/bin/bash
set -u
GW=/data/data/com.termux/files/home/.opencode-proxy
LOG=$GW/supervisor-keeper.log
exec 8>"$GW/supervisor-keeper.lock"
flock -n 8 || exit 0
say() { printf '[keeper %s] %s\n' "$(date '+%F %T %Z')" "$*" >> "$LOG"; }
start_supervisor() {
    cd "$GW" || return 1
    setsid nohup python3 "$GW/gateway-supervisor.py" 8>&- >> "$GW/supervisor.out" 2>&1 </dev/null &
}
rotate() {
    if [ -f "$LOG" ]; then
        local size
        size=$(wc -c < "$LOG" 2>/dev/null || echo 0)
        [ "$size" -le 1048576 ] || mv -f "$LOG" "$LOG.1"
    fi
}
say "start (pid $$)"
while true; do
    rotate
    date +%s > "$GW/supervisor-keeper.heartbeat"
    NOW=$(date +%s)
    HB=$(cat "$GW/supervisor.heartbeat" 2>/dev/null || echo 0)
    case "$HB" in ''|*[!0-9]*) HB=0 ;; esac
    AGE=$((NOW - HB))
    PIDS=$(ps -eo pid,args | grep 'gateway-supervisor[.]py' | grep -v grep | awk '{print $1}')
    if [ -z "$PIDS" ]; then
        say "supervisor missing -> start"
        start_supervisor
    elif [ "$HB" -lt 1000000000 ] || [ "$AGE" -gt 420 ]; then
        say "supervisor stale age=${AGE}s -> restart"
        for p in $PIDS; do kill -TERM "$p" 2>/dev/null; done
        sleep 3 8>&-
        for p in $PIDS; do kill -KILL "$p" 2>/dev/null; done
        start_supervisor
    fi
    sleep 60 8>&-
done
