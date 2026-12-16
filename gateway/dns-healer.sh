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
cycle=0
cool=0
while true; do
    H=$(curl --noproxy '*' -fsS --max-time 4 http://127.0.0.1:8123/healthz 2>/dev/null || true)
    if printf '%s' "$H" | jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1; then
        fail=0
        cycle=$((cycle + 1))
        # Keep the CLI-facing model list aligned with the live gateway catalog
        # even when the user never invokes the `asanagi` launcher.
        if [ $((cycle % 10)) -eq 0 ] && [ -x /data/data/com.termux/files/usr/libexec/asanagi/sync-models.sh ]; then
            bash /data/data/com.termux/files/usr/libexec/asanagi/sync-models.sh >> "$LOG" 2>&1 \
                && say "model list synced from live catalog" || say "model sync failed"
        fi
        # A phone-level Cloudflare WARP VPN makes both gateway lanes exit from
        # the same shared WARP pool, so every free-tier bucket burns together.
        if [ $((cycle % 5)) -eq 0 ]; then
            trace=$(curl -fsS --max-time 5 https://1.1.1.1/cdn-cgi/trace 2>/dev/null || true)
            if printf '%s' "$trace" | grep -q '^warp=on'; then
                say "WARNING: system WARP VPN is ON - gateway exits share its quota; turn it off on the phone"
            fi
        fi
        # Re-assert resolver readability periodically without restarting a
        # healthy gateway (the launcher is idempotent).
        if ! grep -qE '^[[:space:]]*nameserver' /etc/resolv.conf 2>/dev/null \
           && ! grep -qE '^[[:space:]]*nameserver' /data/data/com.termux/files/usr/etc/resolv.conf 2>/dev/null; then
            say "resolver unreadable -> re-asserting via launcher"
            bash "$GW/gateway-launch.sh" start >> "$LOG" 2>&1 || true
        fi
    else
        issues=$(printf '%s' "$H" | jq -r '.issues[]?' 2>/dev/null || true)
        # Only repair states that actually break serving: a dead listener or
        # unhealthy egress/DNS. WARP-only unavailability still serves via the
        # direct fallback, and repairing would cause an avoidable outage.
        # A dead listener or broken DNS needs a restart. Quota exhaustion
        # (no_healthy_proxies from 429) does NOT: a restart only causes an
        # outage and burns exits faster, so it waits 30 minutes first.
        limit=3
        if [ -z "$H" ]; then
            limit=2
        elif printf '%s' "$issues" | grep -q 'model_catalog_stale'; then
            limit=3
        elif printf '%s' "$issues" | grep -qE 'no_healthy_proxies|no_healthy_shared_proxies'; then
            limit=30
        else
            fail=0
            sleep 60 9>&-
            continue
        fi
        fail=$((fail + 1))
        say "bad health ${fail}/${limit}: ${issues:-unreachable}"
        if [ "$fail" -ge "$limit" ]; then
            if [ "$cool" -gt 0 ]; then
                say "repair skipped (cooldown ${cool}s after a failed repair)"
                fail=0
                sleep 60 9>&-
                continue
            fi
            say "applying repair-gateway.sh"
            if bash "$GW/repair-gateway.sh" 9>&- >> "$LOG" 2>&1; then
                say "repair finished"
                cool=0
            else
                # Never loop: back off exponentially after a failed repair.
                cool=$(( cool == 0 ? 300 : cool * 2 ))
                [ "$cool" -gt 1800 ] && cool=1800
                say "repair failed; next repair allowed after ${cool}s"
            fi
            fail=0
            sleep 90 9>&-
            continue
        fi
    fi
    if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
        mv -f "$LOG" "$LOG.1"
    fi
    sleep 60 9>&-
done
