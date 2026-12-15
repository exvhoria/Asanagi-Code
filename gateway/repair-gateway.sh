#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
# repair-gateway.sh — Recovery untuk gateway Asanagi yang "degraded" / loop
#
# Masalah yang diatasi:
#   WARP gagal init -> manager fallback ke direct, tapi proses lama tetap
#   memegang port 8123 dengan resolver internal [::1]:53 yang sudah rusak.
#   Watchdog lalu me-restart proses yang sama terus-menerus.
#
# Script ini:
#   1. Pause watchdog (sementara, dilanjutkan lagi di akhir)
#   2. Matikan semua proses gateway + child manager start (explicit PID)
#   3. Bersihkan pid/lock stale
#   4. Start satu proses gateway bersih (direct, WARP sesuai config)
#   5. Lanjutkan watchdog
#   6. Verifikasi healthz
#
# Usage:  bash repair-gateway.sh
# =============================================================================
set -u

GW=/data/data/com.termux/files/home/.opencode-proxy
CFG=$GW/config.json
BIN=$GW/bin/opencode2api
PREFIX=/data/data/com.termux/files/usr

log() { printf '[repair %s] %s\n' "$(date '+%F %T %Z')" "$*"; }

log "pause supervisor"
WD_PIDS=$(ps -eo pid,args | grep -E '\.opencode-proxy/(watchdog|watchdog2|opencode-wal-checkpoint)\.sh' | grep -v grep | awk '{print $1}')
for p in $WD_PIDS; do kill -STOP "$p" 2>/dev/null && log "  STOP $p"; done
sleep 1

log "matikan proses gateway (exact PIDs)"
bash "$GW/gateway-launch.sh" stop 9>&- || true
sleep 2
rm -f "$GW/manager.lock"

log "start gateway bersih (authoritative launcher)"
bash "$GW/gateway-launch.sh" start 9>&- || { log "launcher failed"; exit 1; }
NEWPID=$(cat "$GW/proxy.pid" 2>/dev/null || echo "")
log "  pid=$NEWPID"

log "lanjutkan supervisor"
for p in $WD_PIDS; do kill -CONT "$p" 2>/dev/null && log "  CONT $p"; done

log "verifikasi"
HEALTH=""
for _ in $(seq 1 15); do
    HEALTH=$(curl --noproxy '*' -sS -m 4 http://127.0.0.1:8123/healthz 2>&1)
    echo "$HEALTH" | jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1 && break
    sleep 2
done
echo "$HEALTH" | jq -c '{status,ready,warp,proxies,issues}' 2>/dev/null || echo "$HEALTH"
echo "$HEALTH" | jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1 || exit 1
