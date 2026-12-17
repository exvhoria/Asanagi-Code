#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════
#  Asanagi Code — One-Shot Installer (Termux + PRoot)
#  Termux : curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
#  PRoot  : bash install.sh   (inside the distro; CLI-only, shares the Termux gateway)
# ═══════════════════════════════════════════════════════════════
set -u
# PRoot shells do not export PREFIX, but the distro group files and the
# bundled Termux runtime still live under this absolute path. Define it
# before any use so `set -u` cannot abort the installer mid-way.
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
RED='\033[31m'; GREEN='\033[32m'; YELLOW='\033[33m'; CYAN='\033[36m'; NC='\033[0m'
BOLD='\033[1m'; DIM='\033[2m'
REPO="https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main"
ENGINE_URL="https://github.com/jasonxu114514/opencode2api/releases/download/v1.5.2/opencode2api_v1.5.2_linux_arm64.tar.gz"
ENGINE_SHA256="3d6dba181c46c0deea319ef6f03a019a45fa7af544c58fec78397c48218bdbde"
CLI_URL="https://github.com/sst/opencode/releases/download/v2.2.7/opencode-linux-arm64-musl.tar.gz"
say(){ echo -e "$1"; }
die(){ printf "\r  ${RED}✖${NC} %s\n" "$1" >&2; exit 1; }
dl(){ curl -fsSL --retry 3 --retry-delay 2 "$1" -o "$2" || die "Download failed: $(basename "$2")"; }
ok(){ printf "  ${GREEN}✔${NC} %s\n" "$1"; }
skip(){ printf "  ${YELLOW}•${NC} %s\n" "$1"; }
note(){ printf "  ${CYAN}•${NC} %s\n" "$1"; }

human(){
    local b="${1:-0}"
    if   [ "$b" -ge 1073741824 ]; then printf "%d.%d GB" $((b/1073741824)) $((b%1073741824*10/1073741824))
    elif [ "$b" -ge 1048576 ];    then printf "%d.%d MB" $((b/1048576)) $((b%1048576*10/1048576))
    elif [ "$b" -ge 1024 ];       then printf "%d KB" $((b/1024))
    else printf "%d B" "$b"; fi
}

run_spin(){
    local label="$1"; shift
    local log="$TMP/spin.log" pid frames='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏' i=0
    "$@" >"$log" 2>&1 &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
        printf "\r  ${CYAN}%s${NC} %-34s\033[K" "${frames:$((i%10)):1}" "$label"
        i=$((i+1)); sleep 0.1
    done
    if wait "$pid"; then
        printf "\r  ${GREEN}✔${NC} %-40s\033[K\n" "$label"
    else
        printf "\r  ${RED}✖${NC} %-40s\033[K\n" "$label"
        [ -s "$log" ] && tail -4 "$log" | sed 's/^/      /'
        return 1
    fi
}

download_bar(){
    local url="$1" out="$2" label="$3"
    local total cur pct width filled empty speed elapsed now pid bar j
    total="$(curl -fsIL --connect-timeout 15 --max-time 30 "$url" 2>/dev/null \
        | tr -d '\r' | awk 'tolower($1)=="content-length:"{v=$2} END{print v+0}')"
    rm -f "$out"
    curl -fsSL --retry 2 --retry-delay 2 "$url" -o "$out" 2>/dev/null &
    pid=$!
    local start; start=$(date +%s)
    while kill -0 "$pid" 2>/dev/null; do
        cur=0; [ -f "$out" ] && cur=$(stat -c %s "$out" 2>/dev/null || echo 0)
        now=$(date +%s); elapsed=$((now-start)); [ "$elapsed" -lt 1 ] && elapsed=1
        speed=$((cur/elapsed))
        width=$(( ${COLUMNS:-70} - 58 )); [ "$width" -lt 8 ] && width=8; [ "$width" -gt 24 ] && width=24
        if [ "$total" -gt 0 ]; then pct=$((cur*100/total)); [ "$pct" -gt 100 ] && pct=100; else pct=0; fi
        filled=$((pct*width/100)); empty=$((width-filled))
        bar=""
        for ((j=0;j<filled;j++)); do bar+="█"; done
        for ((j=0;j<empty;j++)); do bar+="░"; done
        printf "\r  ${CYAN}↓${NC} %-14s ${CYAN}%s${NC} %3d%% %s" "$label" "$bar" "$pct" "$(human "$cur")"
        [ "$total" -gt 0 ] && printf "/%s" "$(human "$total")"
        printf " %s/s\033[K    " "$(human "$speed")"
        sleep 0.2
    done
    if wait "$pid"; then
        printf "\r  ${GREEN}✔${NC} %-14s %s downloaded\033[K\n" "$label" "$(human "$(stat -c %s "$out" 2>/dev/null || echo 0)")"
    else
        printf "\r  ${RED}✖${NC} %-14s download failed\n" "$label"
        return 1
    fi
}

# ── environment detection ─────────────────────────────────────
MODE="termux"
KREL="$(uname -r 2>/dev/null || true)"
case "$KREL" in *PRoot*|*proot*) MODE="proot" ;; esac
if [ "$MODE" = "termux" ] && { [ "$(id -u)" = "0" ] || [ "${HOME:-}" != /data/data/com.termux/files/home ] || [ ! -d "${PREFIX:-/nonexistent}/bin" ]; }; then
    if [ -d /data/data/com.termux/files/usr ] && [ "$(id -u)" = "0" ]; then
        MODE="proot"
    else
        die "Unsupported environment. Run in Termux as the normal user, or inside PRoot as root."
    fi
fi

ARCH="$(uname -m 2>/dev/null || true)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "arm64" ]; then
    die "Asanagi Code requires aarch64/ARM64 (detected: ${ARCH:-unknown})."
fi

if [ "$MODE" = "termux" ]; then
    PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
    LIBEXEC="$PREFIX/libexec/asanagi"
    RUNTIME="$PREFIX/lib"
    SYS_BIN="$PREFIX/bin"
    GW="$HOME/.opencode-proxy"
    TMP="${TMPDIR:-$PREFIX/tmp}/asanagi-install.$$"
else
    [ "$(id -u)" = "0" ] || die "PRoot mode must run as root inside the distro (for example: proot-distro login ubuntu)."
    LIBEXEC="${ASANAGI_LIBEXEC:-/usr/local/libexec/asanagi}"
    RUNTIME="$LIBEXEC/runtime"
    SYS_BIN=""
    GW=""
    TMP="${TMPDIR:-/tmp}/asanagi-install.$$"
fi
BIN="$LIBEXEC/asanagi-v2-musl.bin"
MUSL_LOADER="$RUNTIME/ld-musl-aarch64.so.1"
BIN_DIR="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/opencode"
CFG="$CONFIG_DIR/opencode.jsonc"
trap 'rm -rf "$TMP"' EXIT

# ── banner ────────────────────────────────────────────────────
printf "\n  ${CYAN}✦${NC} ${BOLD}ASANAGI CODE${NC} ${DIM}installer v2.2.7${NC}\n"
if [ "$MODE" = "termux" ]; then
    printf "  native Termux (no PRoot) — recommended\n\n"
else
    printf "  PRoot test mode · gateway: Termux :8123\n"
    printf "  ${YELLOW}⚠ Asanagi Code works natively in Termux without PRoot.${NC}\n"
    printf "  ${YELLOW}⚠ CLI-only here · original 'opencode' is untouched.${NC}\n\n"
fi

# ── 0. environment sanity ─────────────────────────────────────
if [ "$MODE" = "termux" ]; then
    [ -n "${PREFIX:-}" ] && [ -d "$PREFIX" ] || die "Run this inside Termux (not proot, not a Linux distro)."
    [ "$HOME" = /data/data/com.termux/files/home ] || die "Run in the normal Termux shell; HOME must be the Termux home, not /root."
    mkdir -p "$TMP" "$GW/bin" "$LIBEXEC" "$BIN_DIR" "$SYS_BIN" "$CONFIG_DIR" || \
        die "Cannot create install directories — check storage permissions (termux-setup-storage)."
    chmod -R u+rwX "$GW" 2>/dev/null || true
    chmod -R u+rwX "$LIBEXEC" 2>/dev/null || true
    rm -f "$GW/proxy.pid"
else
    mkdir -p "$TMP" "$LIBEXEC" "$RUNTIME" "$BIN_DIR" "$CONFIG_DIR" || \
        die "Cannot create install directories under $HOME."
fi

# ── 1. dependencies ───────────────────────────────────────────
install_deps(){
    if [ "$MODE" = "termux" ]; then
        pkg update -y >/dev/null 2>&1 || apt update -y >/dev/null 2>&1 || true
        pkg install -y python jq util-linux patchelf >/dev/null 2>&1 \
            || apt install -y python jq util-linux patchelf >/dev/null 2>&1 || true
    else
        local MISSING=0 cmd
        for cmd in curl tar python3 patchelf; do
            command -v "$cmd" >/dev/null 2>&1 || MISSING=1
        done
        if [ "$MISSING" = "1" ]; then
            if command -v apt-get >/dev/null 2>&1; then
                apt-get update -y >/dev/null 2>&1 || true
                DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
                    curl ca-certificates tar python3 patchelf >/dev/null 2>&1 || true
            elif command -v apk >/dev/null 2>&1; then
                apk add --no-cache curl ca-certificates tar python3 patchelf >/dev/null 2>&1 || true
            fi
        fi
    fi
    local cmd
    for cmd in curl tar python3 patchelf; do
        command -v "$cmd" >/dev/null 2>&1 || { echo "Missing '$cmd'"; return 1; }
    done
}
run_spin "dependencies" install_deps || die "Could not install dependencies."

# ── 2. musl runtime (Alpine loader + libstdc++/libgcc) ────────
ensure_runtime(){
    if [ -x "$MUSL_LOADER" ] && [ -e "$RUNTIME/libstdc++.so.6" ] \
        && [ -e "$RUNTIME/libgcc_s.so.1" ] && [ -e "$RUNTIME/libc.musl-aarch64.so.1" ]; then
        return 0
    fi
    local AB="https://dl-cdn.alpinelinux.org/alpine/latest-stable/main/aarch64"
    local IDX MP LP GP LSTD p
    IDX="$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "$AB/" 2>/dev/null)" \
        || { echo "Cannot reach the Alpine mirror"; return 1; }
    MP="$(printf '%s\n' "$IDX" | grep -oE 'musl-[0-9][^"<]*\.apk' | sort -uV | tail -1)"
    LP="$(printf '%s\n' "$IDX" | grep -oE 'libstdc\+\+-[0-9][^"<]*\.apk' | sort -uV | tail -1)"
    GP="$(printf '%s\n' "$IDX" | grep -oE 'libgcc-[0-9][^"<]*\.apk' | sort -uV | tail -1)"
    [ -n "$MP" ] && [ -n "$LP" ] && [ -n "$GP" ] || { echo "Alpine packages not found"; return 1; }
    mkdir -p "$TMP/rt"
    for p in "$MP" "$LP" "$GP"; do
        curl -fsSL --retry 3 "$AB/$p" -o "$TMP/$p" || return 1
        tar -xzf "$TMP/$p" -C "$TMP/rt" 2>/dev/null || return 1
    done
    install -m 755 "$TMP/rt/lib/ld-musl-aarch64.so.1" "$RUNTIME/ld-musl-aarch64.so.1" || return 1
    ln -sfn ld-musl-aarch64.so.1 "$RUNTIME/libc.musl-aarch64.so.1"
    install -m 755 "$TMP/rt/usr/lib/libgcc_s.so.1" "$RUNTIME/libgcc_s.so.1" || return 1
    LSTD="$(ls "$TMP/rt/usr/lib/libstdc++.so.6."* 2>/dev/null | head -1)"
    [ -n "$LSTD" ] || { echo "libstdc++ not found"; return 1; }
    install -m 755 "$LSTD" "$RUNTIME/$(basename "$LSTD")" || return 1
    ln -sfn "$(basename "$LSTD")" "$RUNTIME/libstdc++.so.6"
    rm -rf "$TMP/rt" "$TMP/$MP" "$TMP/$LP" "$TMP/$GP"
}
run_spin "musl runtime" ensure_runtime || die "Could not install the musl runtime."

# ── 3. gateway engine (Termux only) ───────────────────────────
if [ "$MODE" = "termux" ]; then
    # Pin the upstream v1.5.2 tarball directly. The old repository release
    # asset was v1.4.x (rejects proxy_fallback) and CDN caching kept serving
    # it even after replacement, so never depend on that URL again.
    fetch_engine(){
        dl "$ENGINE_URL" "$TMP/engine.tar.gz" || return 1
        local got
        got=$(sha256sum "$TMP/engine.tar.gz" | awk '{print $1}')
        [ "$got" = "$ENGINE_SHA256" ] || { printf 'engine sha256 mismatch: %s\n' "$got" >&2; return 1; }
        tar -xzf "$TMP/engine.tar.gz" -C "$TMP" || return 1
        local bin
        bin=$(find "$TMP" -path '*/opencode2api' -type f -perm -u+x | head -1)
        [ -n "$bin" ] || return 1
        cp "$bin" "$GW/bin/opencode2api" && chmod 771 "$GW/bin/opencode2api"
        rm -rf "$TMP/engine.tar.gz" "$TMP/opencode2api_v1.5.2_linux_arm64"
    }
    run_spin "gateway engine v1.5.2" fetch_engine || die "Gateway engine download failed."
    ok "gateway engine v1.5.2"
else
    skip "gateway engine (using Termux :8123)"
fi

# ── 4. gateway tools + launcher (Termux only) ─────────────────
if [ "$MODE" = "termux" ]; then
    fetch_tools(){
        dl "$REPO/gateway/opencode-proxy"      "$BIN_DIR/opencode-proxy"
        dl "$REPO/gateway/watchdog.sh"         "$GW/watchdog.sh"
        dl "$REPO/gateway/watchdog2.sh"        "$GW/watchdog2.sh"
        dl "$REPO/gateway/config.example.json" "$GW/config.example.json"
        dl "$REPO/gateway/gateway-supervisor.py" "$GW/gateway-supervisor.py"
        dl "$REPO/gateway/supervisor-keeper.sh" "$GW/supervisor-keeper.sh"
        dl "$REPO/gateway/repair-gateway.sh" "$GW/repair-gateway.sh"
        dl "$REPO/gateway/dns-healer.sh" "$GW/dns-healer.sh"
        dl "$REPO/gateway/gateway-launch.sh" "$GW/gateway-launch.sh"
        dl "$REPO/gateway/tor-manager.sh" "$GW/tor-manager.sh"
    dl "$REPO/gateway/egress-strip-proxy.py" "$GW/egress-strip-proxy.py"
        dl "$REPO/gateway/start-native.sh" "$GW/start-native.sh"
        dl "$REPO/gateway/start-gateway-auto.sh" "$GW/start-gateway-auto.sh"
        dl "$REPO/gateway/stop-native.sh" "$GW/stop-native.sh"
        [ -f "$GW/gateway-supervisor.warp-desired" ] || dl "$REPO/gateway/gateway-supervisor.warp-desired" "$GW/gateway-supervisor.warp-desired"
        dl "$REPO/scripts/sync-models.sh" "$LIBEXEC/sync-models.sh"
        dl "$REPO/asanagi-launcher"            "$BIN_DIR/opencode"
        chmod +x "$BIN_DIR/opencode" "$BIN_DIR/opencode-proxy" "$GW/watchdog.sh" "$GW/watchdog2.sh" \
            "$GW/supervisor-keeper.sh" "$GW/repair-gateway.sh" "$GW/dns-healer.sh" \
        "$GW/gateway-launch.sh" "$GW/start-native.sh" "$GW/start-gateway-auto.sh" \
        "$GW/stop-native.sh" "$LIBEXEC/sync-models.sh"
        chmod +x "$GW/tor-manager.sh"
        ln -sfn "$BIN_DIR/opencode" "$SYS_BIN/asanagi"
        # Stabilize the WARP egress pool: on a 429 storm the original watchdog
        # wiped state files and restarted the gateway, which minted a fresh
        # pool of WARP exits and burned their daily quota even faster. Replace
        # the restart branch with a logged, rate-limited warning so the pool
        # stays stable and recovery happens when the Cloudflare IPs reset.
        if ! grep -q 'LAST_STORM_WARN' "$GW/watchdog.sh"; then
            python3 - "$GW/watchdog.sh" <<'PY'
import re
from pathlib import Path

path = Path(__import__("sys").argv[1])
src = path.read_text(encoding="utf-8")

if "LAST_STORM_WARN=0" not in src:
    src = src.replace("FAILS=0\n", "FAILS=0\nLAST_STORM_WARN=0\n", 1)

path.write_text(src, encoding="utf-8")
PY
            python3 - "$GW/watchdog.sh" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
src = path.read_text(encoding="utf-8")

old = """        S=$(storm)
        if [ "${S:-0}" -ge 6 ]; then
            say "429 STORM terdeteksi ($S/20) -> clean state + restart"
            kill_gw
            clean_state
            start_gw
        fi
"""
new = """        S=$(storm)
        NOW=$(date +%s)
        if [ "${S:-0}" -ge 6 ] && [ $((NOW - LAST_STORM_WARN)) -ge 600 ]; then
            # Restart gateway + clean state justru membuat WARP pool baru dan
            # membakar kuota harian exit-nya lebih cepat. Biarkan pool stabil;
            # pemulihan terjadi otomatis saat IP WARP reset (per UTC-day).
            say "429 STORM terdeteksi ($S/20) -> WARP pool cooling; tidak restart agar IP tetap stabil"
            LAST_STORM_WARN=$NOW
        fi
"""
if old not in src:
    raise SystemExit("watchdog storm block not found; aborting patch")
src = src.replace(old, new, 1)

# remove the now-unused clean_state function
clean = """clean_state() {
    cd "$GW" || return
    rm -f config.json.*.json config.json.models.* config.json.rotation.json server_key_metadata* 2>/dev/null
    say "state files dibersihkan"
}

"""
src = src.replace(clean, "", 1)

# update header comment
src = src.replace(
    "# - 429 storm (>=6 dari 20 request terakhir) -> bersihkan state + restart",
    "# - 429 storm (>=6 dari 20 request terakhir) -> warning saja, pool WARP stabil",
    1,
)

path.write_text(src, encoding="utf-8")
print("patched watchdog.sh storm handler")
PY
        fi
    }
    run_spin "gateway tools + launcher" fetch_tools || die "Could not install the gateway tools."
    ok "launcher (asanagi)"
    # openhop-style fallback: install Tor inside the Ubuntu PRoot used by
    # gateway-launch so exhausted WARP exits can fall back to SOCKS5.
    install_tor_fallback(){
        local helper="$GW/tor-manager.sh"
        [ -f "$helper" ] || return 1
        if command -v proot-distro >/dev/null 2>&1; then
            proot-distro login ubuntu -- bash "$helper" install 9>&- || return 1
        else
            bash "$helper" install 9>&- || return 1
        fi
    }
    run_spin "tor fallback (openhop)" install_tor_fallback || skip "Tor fallback unavailable (optional)"
fi

# ── 5. OpenCode provider config (written inline) ──────────────
# Generated locally so a one-shot install never depends on a separately
# published template. canonical: "opencode" inherits the full upstream
# metadata (reasoning variants, limits, compatibility) per model id.
write_config(){
    local f BK TS
    TS="$(date +%Y%m%d%H%M%S)"
    for f in "$CFG" "$CONFIG_DIR/opencode.json"; do
        [ -f "$f" ] || continue
        BK="$f.bak-$TS"
        cp -p "$f" "$BK" 2>/dev/null || cp "$f" "$BK"
    done
    cat > "$CFG" << 'JSON'
{
  "$schema": "https://opencode.ai/config.json",
  "update": "disable",
  "model": "asanagi/deepseek-v4.1-flash-free",
  "permission": {
    "*": "allow",
    "bash": "allow",
    "read": "allow",
    "write": "allow",
    "edit": "allow",
    "glob": "allow",
    "grep": "allow",
    "list": "allow",
    "websearch": "allow"
  },
  "providers": {
    "asanagi": {
      "name": "Asanagi Unlimited",
      // Inherit upstream OpenCode model metadata (reasoning variants, limits,
      // compatibility) for matching model IDs. This is what exposes the full
      // effort ladder, e.g. DeepSeek V4.1 Flash: low / high / max.
      "canonical": "opencode",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8123/v1",
        "apiKey": "local-test-key"
      },
      "models": {
        "big-pickle": {
          "name": "[Asanagi] Big Pickle"
        },
        "deepseek-v4.1-flash-free": {
          "name": "[Asanagi] DeepSeek V4.1 Flash 1214"
        },
        "flint-v1.1-free": {
          "name": "[Asanagi] Flint 1.1"
        },
        "hy4-flash-free": {
          "name": "[Asanagi] Hy4 Flash",
          // Pinned: the CLI 2.2.7 bundled catalog predates hy4, so canonical
          // alone would fall back to low/medium/high and a 200K context limit.
          "limit": { "context": 1048576, "output": 65536 },
          "variants": [
            { "id": "none", "settings": { "reasoningEffort": "none" } },
            { "id": "high", "settings": { "reasoningEffort": "high" } }
          ]
        },
        "iceman-free": {
          "name": "[Asanagi] Iceman"
        },
        "mimo-v2.6-flash-free": {
          "name": "[Asanagi] MiMo V2.6 Flash"
        },
        "muse-ember-1.1-free": {
          "name": "[Asanagi] Muse Ember 1.1"
        },
        "nemotron-3.5-lightning-free": {
          "name": "[Asanagi] Nemotron 3.5 Lightning"
        },
        "nemotron-3.5-super-vl-free": {
          "name": "[Asanagi] Nemotron 3.5 Super VL"
        },
        "subq-savant-1.4-free": {
          "name": "[Asanagi] SubQ Savant 1.4",
                                             "limit": { "context": 4194304, "output": 262144 }
        }
      }
    },
    "openrouter": {
      "name": "openrouter",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8085/v1"
      },
      "models": {
        "anthropic/claude-3.7-sonnet": {},
        "anthropic/claude-3.5-sonnet": {},
        "openai/gpt-4o": {},
        "openai/o3-mini": {},
        "deepseek/deepseek-chat": {},
        "google/gemini-2.5-pro": {},
        "meta-llama/llama-3.3-70b-instruct": {}
      }
    }
  }
}
JSON
    chmod 600 "$CFG"
    python3 - "$CFG" << 'PY'
import json, sys
src = open(sys.argv[1]).read()
out, i, n, in_str, esc = [], 0, len(src), False, False
while i < n:
    c = src[i]
    if in_str:
        out.append(c)
        if esc:
            esc = False
        elif c == '\\':
            esc = True
        elif c == '"':
            in_str = False
        i += 1
    elif c == '"':
        in_str = True
        out.append(c)
        i += 1
    elif c == '/' and i + 1 < n and src[i+1] == '/':
        while i < n and src[i] != '\n':
            i += 1
    else:
        out.append(c)
        i += 1
cfg = json.loads(''.join(out))
assert len(cfg['providers']['asanagi']['models']) == 10
PY
}
run_spin "provider config" write_config || die "Could not write a valid OpenCode config."
ok "provider config (10 live models; refreshed at launch)"

# ── 6. active gateway config (Termux only, port 8123) ─────────
if [ "$MODE" = "termux" ]; then
    write_gateway_config(){
        python3 - "$GW/config.example.json" "$GW/config.json" << 'PY'
import json, os, sys
src, dst = sys.argv[1], sys.argv[2]
# Merge into an existing live config; never clobber operator tuning
# (proxy_fallback, retry/stream-resume, performance, local server_keys).
try:
    c = json.load(open(dst))
except (OSError, ValueError):
    c = json.load(open(src))
c['listen'] = '127.0.0.1:8125'
c.setdefault('server_keys', ['local-test-key'])
c.setdefault('webui', {}).setdefault('listen', '127.0.0.1:8124')
# Bootstrap in direct mode: WARP registration needs a working resolver and
# fails closed on some Termux networks. gateway-supervisor.py re-enables WARP
# automatically once the gateway is healthy and idle.
warp = c.setdefault('warp', {})
warp['enabled'] = False
warp.setdefault('proxy_fallback', True)
proxies = c.get('proxies')
if not isinstance(proxies, list):
    proxies = ['direct']
    c['proxies'] = proxies
tor_url = 'socks5h://127.0.0.1:9050'
if tor_url not in proxies:
    if proxies and proxies[0] == 'direct':
        proxies.insert(1, tor_url)
    else:
        proxies.append(tor_url)
    try:
        open(os.path.join(os.path.dirname(dst), 'tor-config-updated'), 'w').close()
    except OSError:
        pass
json.dump(c, open(dst, 'w'), indent=2)
PY
    }
    run_spin "gateway config" write_gateway_config || die "Could not write the gateway config."
fi

# ── 7. OpenCode CLI v2.2.7 musl (253 MB) ──────────────────────
if [ -x "$BIN" ]; then
    skip "OpenCode CLI already installed"
else
    if [ -n "${ASANAGI_TARBALL:-}" ] && [ -f "$ASANAGI_TARBALL" ]; then
        note "using local CLI tarball"
        cp "$ASANAGI_TARBALL" "$TMP/cli.tar.gz"
        ok "OpenCode CLI tarball"
    else
        download_bar "$CLI_URL" "$TMP/cli.tar.gz" "OpenCode CLI" || die "CLI download failed."
    fi
    extract_cli(){
        tar -xzf "$TMP/cli.tar.gz" -C "$TMP" 2>/dev/null || return 1
        local FIND
        FIND=$(find "$TMP" -name 'opencode*' -type f -perm -u+x | head -1)
        [ -n "$FIND" ] || return 1
        mv "$FIND" "$BIN" && chmod +x "$BIN"
    }
    run_spin "extracting CLI" extract_cli || die "CLI extract failed."
    rm -rf "$TMP/package" "$TMP/cli.tar.gz"
fi

patch_cli(){
    patchelf --set-interpreter "$MUSL_LOADER" "$BIN" || return 1
    patchelf --set-rpath "$RUNTIME" "$BIN" >/dev/null 2>&1 || true
}
run_spin "patching CLI (musl)" patch_cli || die "patchelf failed."
# Termux exports LD_PRELOAD=libtermux-exec-ld-preload.so; the musl loader
# cannot relocate its bionic symbols (__errno, __strlen_chk, ...). Clear it
# for the smoke test just like the launcher does at runtime.
CLI_VER="$(env -u LD_PRELOAD -u LD_AUDIT LD_LIBRARY_PATH="$RUNTIME" "$BIN" --version 2>&1)" \
    || die "CLI smoke test failed: $CLI_VER"
ok "OpenCode CLI $CLI_VER"

# ── 8. PRoot launcher (never replaces the original opencode) ──
if [ "$MODE" = "proot" ]; then
    THOME="${TERMUX_HOME:-/data/data/com.termux/files/home}"
    # Android supplementary GIDs are missing from the distro /etc/group; register
    # them once so `groups` stops printing "cannot find name for group ID".
    pgroup=""
    for c in "$PREFIX/var/lib/proot-distro/containers/ubuntu/rootfs/etc/group" \
             "$PREFIX/var/lib/proot-distro/installed-rootfs/ubuntu/etc/group"; do
        [ -f "$c" ] && pgroup="$c" && break
    done
    if [ -n "$pgroup" ]; then
        [ -f "$pgroup.bak-asanagi" ] || cp -a "$pgroup" "$pgroup.bak-asanagi" 2>/dev/null || true
        for gid in $(id -G 2>/dev/null); do
            case "$gid" in ''|*[!0-9]*) continue ;; esac
            grep -qE "^[^:]+:[^:]*:$gid:" "$pgroup" || printf 'asanagi-g%s:x:%s:\n' "$gid" "$gid" >> "$pgroup"
        done
    fi
    for name in asanagi opencode-asanagi; do
        cat > "$BIN_DIR/$name" << EOF
#!/usr/bin/env bash
# Asanagi Code — PRoot launcher (auto-starts the Termux gateway).
set -u
BIN="$BIN"
THOME="$THOME"
GW="\$THOME/.opencode-proxy"
MGR="\$THOME/.local/bin/opencode-proxy"
start_supervisor() {
    [ -x "\$1" ] || return 0
    pgrep -f "\$2" >/dev/null 2>&1 && return 0
    nohup "\$1" </dev/null >/dev/null 2>&1 &
}
case "\${1:-}" in
--version|-v|--help|-h) exec "\$BIN" "\$@" ;;
esac
gw_healthy() {
curl --noproxy '*' -fsS --connect-timeout 2 --max-time 4 http://127.0.0.1:8123/healthz 2>/dev/null |
    jq -e '.ready == true and .status == "ok"' >/dev/null 2>&1
}
if ! gw_healthy; then
printf '[*] Gateway Asanagi tidak sehat — memperbaiki otomatis...\n' >&2
if [ -x "\$GW/gateway-launch.sh" ]; then
    bash "\$GW/gateway-launch.sh" start >&2 ||
        bash "\$GW/repair-gateway.sh" >&2 || true
elif [ -x "\$MGR" ]; then
    "\$MGR" start >&2 || true
fi
fi
for helper in watchdog.sh watchdog2.sh supervisor-keeper.sh dns-healer.sh; do
[ -x "\$GW/\$helper" ] || continue
pat="\$GW/\$helper"
pgrep -f "\$pat" >/dev/null 2>&1 || setsid nohup "\$GW/\$helper" </dev/null >/dev/null 2>&1 &
done
fi
# PRoot + bind-mounted Documents can yield an empty path component; Bun's
# server path comparison then aborts with compare_paths2("length1 > 0").
# A real, non-symlinked cwd keeps `asanagi serve` usable inside PRoot.
if [ "\${1:-}" = "serve" ]; then
    cd "\${HOME:-/root}" 2>/dev/null || true
fi
exec "\$BIN" "\$@"
EOF
        chmod +x "$BIN_DIR/$name"
    done
    ok "launcher (asanagi, opencode-asanagi, auto-gateway)"
fi

# ── 9. start watchdog + gateway (Termux only) ─────────────────
if [ "$MODE" = "termux" ]; then
    touch "$GW/proxy.log" "$GW/watchdog.log" 2>/dev/null || die "Cannot write in $GW — fix permissions and re-run."
    run_spin "starting gateway" "$BIN_DIR/opencode-proxy" start || die "Gateway startup failed — check $GW/proxy.log"
    nohup "$GW/watchdog.sh" </dev/null >/dev/null 2>&1 &
    nohup "$GW/watchdog2.sh" </dev/null >/dev/null 2>&1 &
    nohup "$GW/supervisor-keeper.sh" </dev/null >/dev/null 2>&1 &
    nohup "$GW/dns-healer.sh" </dev/null >/dev/null 2>&1 &
    [ -x "$LIBEXEC/sync-models.sh" ] && bash "$LIBEXEC/sync-models.sh" >/dev/null 2>&1 || true
    ok "gateway + watchdog + supervisor + dns healer + live model sync"
else
    if curl -fsS --max-time 5 http://127.0.0.1:8123/healthz >/dev/null 2>&1; then
        ok "Termux gateway reachable"
    else
        skip "Termux gateway not reachable (run: opencode-proxy start)"
    fi
fi

printf "\n  ${GREEN}✦ Done${NC}  run: ${CYAN}asanagi${NC}\n"
if [ "$MODE" = "termux" ]; then
    printf "  ${DIM}gateway: http://127.0.0.1:8123 · 10 free models (live-synced)${NC}\n\n"
else
    printf "  ${DIM}gateway: Termux :8123 · native Termux without PRoot is recommended${NC}\n\n"
fi
