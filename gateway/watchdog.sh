#!/usr/bin/env bash
# Asanagi Gateway Watchdog — produksi
# - Healthz gagal 2x berturut -> hard kill + start ulang (jalur nohup proven)
# - 429 storm (>=6 dari 20 request terakhir) -> bersihkan state + restart
# - Log: watchdog.log di folder gateway
GW=/data/data/com.termux/files/home/.opencode-proxy
HEALTH=http://127.0.0.1:8123/healthz
LOG=$GW/watchdog.log
FAILS=0
MANAGER=/data/data/com.termux/files/home/.local/bin/opencode-proxy

# One supervisor per installation. The gateway manager also serializes starts.
exec 8>"$GW/watchdog.lock"
flock -n 8 || exit 0

say() { echo "[$(date '+%m-%d %H:%M:%S')] $1" >> "$LOG"; }

kill_gw() {
    bash "$GW/gateway-launch.sh" stop 8>&- 9>&- >> "$LOG" 2>&1
}

start_gw() {
    if bash "$GW/gateway-launch.sh" start 8>&- 9>&- >> "$LOG" 2>&1; then
        say "gateway recovered"
        return 0
    fi
    say "WARNING: gateway startup failed; see gateway-launch.log"
    return 1
}
storm() {
    grep 'request_routed' "$GW/proxy.log" 2>/dev/null | tail -20 | grep -c '"status":429'
}

# 429 murni karena kuota upstream: semua exit/block sudah habis. Restart tidak
# menambah kuota dan hanya membuat gateway down berulang-ulang.
storm_is_quota() {
    tail -n 120 "$GW/proxy.log" 2>/dev/null |
        grep -Eq '"event":"(free_tier_daily_quota_exhausted|warp_429_exhausted)"|free tier exhausted'
}

clean_state() {
    cd "$GW" || return
    rm -f config.json.*.json config.json.models.* config.json.rotation.json server_key_metadata* 2>/dev/null
    say "state files dibersihkan"
}

say "=== watchdog start (pid $$) ==="
date +%s > "$GW/watchdog.heartbeat"
while true; do
    date +%s > "$GW/watchdog.heartbeat"
    # Android can kill the supervisor/keeper/healer between checks. Keep them
    # alive here so self-repair never depends on a boot hook that may not fire.
    for helper in supervisor-keeper.sh dns-healer.sh; do
        [ -x "$GW/$helper" ] || continue
        pat="${helper//./\\.}"
        pgrep -f "$pat" >/dev/null 2>&1 || setsid nohup "$GW/$helper" 8>&- </dev/null >/dev/null 2>&1 &
    done
    sleep 30 8>&-
    if curl --noproxy '*' -fsS --connect-timeout 2 --max-time 3 "$HEALTH" 2>/dev/null |
        jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1; then
        FAILS=0
        S=$(storm)
        if [ "${S:-0}" -ge 6 ]; then
            # healthz sudah OK: 429 di sini berarti kuota egress upstream habis.
            # Restart tidak menambah kuota dan hanya membuat gateway down.
            say "429 STORM ($S/20) -> kuota upstream habis; restart tidak membantu (healthz OK)"
        fi
    else
        FAILS=$((FAILS+1))
        say "healthz gagal ($FAILS/2)"
        if [ "$FAILS" -ge 2 ]; then
            say "RESTART gateway (healthz mati/wedge)"
            kill_gw
            start_gw
            FAILS=0
        fi
    fi
done
