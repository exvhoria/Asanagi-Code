#!/data/data/com.termux/files/usr/bin/bash
# dns-healer.sh — final safety net for the Asanagi gateway.
# A watchdog/manager restart can leave the engine with a stale DNS resolver
# ([::1]:53) so /healthz reports no_healthy_proxies / model_catalog_stale.
# The proven clean restart in repair-gateway.sh restores it. Require three
# consecutive bad checks so a transient model_catalog_empty after a repair
# never triggers a restart loop.
set -u
GW=/data/data/com.termux/files/home/.opencode-proxy
LOG="$GW/dns-healer.log"
exec 9>"$GW/dns-healer.lock"
flock -n 9 || exit 0
say() { printf '[healer %s] %s\n' "$(date '+%F %T %Z')" "$*" >> "$LOG"; }

say "start (pid $$)"
fail=0
while true; do
    H=$(curl --noproxy '*' -fsS --max-time 4 http://127.0.0.1:8123/healthz 2>/dev/null || true)
    if printf '%s' "$H" | jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1; then
        fail=0
    else
        # An unreachable gateway (empty HTTP response) also counts as bad;
        # otherwise the healer would never repair a fully dead listener.
        fail=$((fail + 1))
        issues=$(printf '%s' "$H" | jq -r '.issues[]?' 2>/dev/null || true)
        # A dead listener needs a faster response than a stale catalog.
        limit=3
        [ -z "$H" ] && limit=2
        say "bad health ${fail}/${limit}: ${issues:-unreachable}"
        if [ "$fail" -ge "$limit" ]; then
            say "applying repair-gateway.sh"
            bash "$GW/repair-gateway.sh" >> "$LOG" 2>&1 \
                && say "repair finished" || say "repair failed; retry next cycle"
            fail=0
            sleep 90
            continue
        fi
    fi
    if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
        mv -f "$LOG" "$LOG.1"
    fi
    sleep 60
done
