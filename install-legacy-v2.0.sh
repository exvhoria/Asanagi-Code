#!/data/data/com.termux/files/usr/bin/bash
# ============================================================================
#  Asanagi Code v2.0.0 — Installer for Android Termux (aarch64)
# ----------------------------------------------------------------------------
#  Upgrades the opencode-termux-unlimited stack (OpenCode v1.19.5, glibc-runner
#  monolith) to the official OpenCode v2.x as a NATIVE musl binary — no PRoot,
#  no glibc-runner for the CLI, no client-server execve crashes.
#
#  What this installs:
#    1. OpenCode v2.x musl binary (npm @opencode/cli-linux-arm64-musl)
#       patchelf'd to Alpine's musl loader inside $PREFIX (native, ~300 MB,
#       zero latency, child process spawning works because the interpreter
#       path is embedded in the ELF — execve'd daemons just work).
#    2. The Unlimited Gateway (opencode2api + Cloudflare WARP pool) on
#       127.0.0.1:8080 — reused from the existing v1 install when present.
#    3. The OpenRouter Bridge on 127.0.0.1:8085 (Mode 2 frontier models).
#    4. A DNS egress proxy on 127.0.0.1:8089 (Node/c-ares on Android cannot
#       resolve; all outbound HTTPS rides this local proxy).
#    5. The Asanagi launcher: `asanagi` and `opencode` (v1 launcher preserved
#       as `opencode-v1` for instant rollback).
#    6. ~/.config/opencode/opencode.json — Asanagi provider wired to the
#       gateway with the live free-model catalog + GLM 5.3 effort variants.
#
#  Usage:
#    sh install.sh
#    ASANAGI_VERSION=2.2.7 sh install.sh            # pin a version
#    ASANAGI_TARBALL=./cli.tgz sh install.sh        # offline tarball
#    ASANAGI_NO_GATEWAY=1 sh install.sh             # skip gateway install
#    ASANAGI_NO_BRIDGE=1 sh install.sh              # skip OpenRouter bridge
#
#  Rollback to v1 at any time:
#    ~/.local/bin/opencode-v1
#
#  Credits: leangtg123-art/opencode-termux-unlimited (gateway architecture),
#           DEAD1nsane/opencode2-termux-musl (native musl bring-up),
#           OpenCode (https://opencode.ai), jasonxu114514/opencode2api.
# ============================================================================

set -e

# Do not recreate a second installation under /root or overwrite Termux links.
if [ "${HOME:-}" != /data/data/com.termux/files/home ] || [ "$(id -u)" = 0 ]; then
    echo "[-] Run this installer in the normal Termux shell, not inside PRoot/root." >&2
    exit 1
fi

# Re-exec under bash when invoked via a POSIX sh without bash features (dash).
if [ -z "${BASH_VERSION:-}" ]; then
    exec bash "$0" "$@"
fi

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
TMPDIR="${TMPDIR:-$HOME/tmp}"
ARCH="$(uname -m)"

if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "arm64" ]; then
    echo -e "${RED}[!] Error: '$ARCH' is not supported. Asanagi Code requires aarch64 (ARM64).${NC}"
    exit 1
fi

log()  { printf '\033[1;36m[*]\033[0m %s\n' "$*"; }
ok()   { printf '\033[0;32m[+]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[-]\033[0m %s\n' "$*" >&2; exit 1; }

echo -e "${CYAN}${BOLD}"
echo "  ============================================================="
echo "   Asanagi Code v2.0.0 — Installer (OpenCode v2 native musl)"
echo "  ============================================================="
echo -e "${NC}"

# ----------------------------------------------------------------------------
# 0. Knobs
# ----------------------------------------------------------------------------
ASANAGI_VERSION="${ASANAGI_VERSION:-latest}"
ASANAGI_TARBALL="${ASANAGI_TARBALL:-}"
ASANAGI_NO_GATEWAY="${ASANAGI_NO_GATEWAY:-0}"
ASANAGI_NO_BRIDGE="${ASANAGI_NO_BRIDGE:-0}"
NETPROXY_PORT="${ASANAGI_NET_PROXY_PORT:-8089}"          # DNS egress proxy
GATEWAY_PORT="8080"; WEBUI_PORT="8081"; BRIDGE_PORT="8085"
LIBEXEC="$PREFIX/libexec/asanagi"
BIN="$LIBEXEC/asanagi-v2-musl.bin"
LOCAL_BIN="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/opencode"
INSTALL_DIR="$HOME/.opencode-proxy"
BRIDGE_DIR="$HOME/.local/share/openrouter-bridge"
BRIDGE_CONFIG_DIR="$HOME/.config/openrouter-bridge"
UPDATE_API="https://opencode.ai/update/api/latest/cli/npm"
VENDOR="$SCRIPT_DIR/vendor"

mkdir -p "$TMPDIR" "$LOCAL_BIN" "$CONFIG_DIR" "$LIBEXEC" "$HOME/tmp"
WORK="$TMPDIR/asanagi-install.$$"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT

sha256_of() { sha256sum "$1" 2>/dev/null | awk '{print $1}'; }
run_with_timeout() { _s="$1"; shift; if command -v timeout >/dev/null 2>&1; then timeout "$_s" "$@"; else "$@"; fi; }

# ----------------------------------------------------------------------------
# 1. Base dependencies
# ----------------------------------------------------------------------------
log "Checking prerequisite packages..."
NEEDED_PKGS=()
for cmd in curl jq tar python3 patchelf; do
    command -v "$cmd" >/dev/null 2>&1 || NEEDED_PKGS+=("$cmd")
done
if [ ${#NEEDED_PKGS[@]} -gt 0 ]; then
    log "Installing missing base utilities: ${NEEDED_PKGS[*]}"
    pkg install -y "${NEEDED_PKGS[@]}" 2>/dev/null || \
    apt-get install -y --no-install-recommends "${NEEDED_PKGS[@]}" || true
    for cmd in curl jq tar python3 patchelf; do
        command -v "$cmd" >/dev/null 2>&1 || die "Missing '$cmd'. Install manually: pkg install $cmd"
    done
fi

# DNS resolver — Android often ships none for Termux.
if [ ! -s "$PREFIX/etc/resolv.conf" ]; then
    log "Initializing fallback DNS nameservers..."
    mkdir -p "$PREFIX/etc" 2>/dev/null || true
    cat << 'EOF' > "$PREFIX/etc/resolv.conf"
nameserver 1.1.1.1
nameserver 8.8.8.8
nameserver 1.0.0.1
EOF
fi

# SSL CA bundle visible to every runtime in the stack.
mkdir -p "$PREFIX/etc/ssl/certs" "$PREFIX/glibc/etc/ssl/certs" "$PREFIX/glibc/etc/ca-certificates" 2>/dev/null || true
if [ -f "$PREFIX/etc/tls/cert.pem" ]; then
    ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/etc/ssl/certs/ca-certificates.crt" 2>/dev/null || true
    ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ssl/cert.pem" 2>/dev/null || true
    ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ssl/certs/ca-certificates.crt" 2>/dev/null || true
    ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ca-certificates/cacert.pem" 2>/dev/null || true
fi

# ----------------------------------------------------------------------------
# 2. musl loader + C++ runtime (Alpine) — the only foreign libs the CLI needs
# ----------------------------------------------------------------------------
MUSL_LOADER="$PREFIX/lib/ld-musl-aarch64.so.1"
ensure_musl_libs() {
    if [ -x "$MUSL_LOADER" ] && [ -e "$PREFIX/lib/libstdc++.so.6" ] && [ -e "$PREFIX/lib/libgcc_s.so.1" ]; then
        ok "musl loader and C++ runtime already present."
        return 0
    fi
    log "Installing Alpine musl + libstdc++/libgcc..."
    mkdir -p "$WORK/musl-libs"
    local pkgs=()
    # Vendor first (offline / fast path), then Alpine CDN.
    if [ -d "$VENDOR" ]; then
        for f in "$VENDOR"/musl-*.apk "$VENDOR"/libstdc++-*.apk "$VENDOR"/libgcc-*.apk; do
            [ -f "$f" ] && pkgs+=("$f") || true
        done
    fi
    if [ ${#pkgs[@]} -lt 3 ]; then
        local AV AB IDX
        AV=$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "https://dl-cdn.alpinelinux.org/alpine/" \
            | grep -oE 'v[0-9]+\.[0-9]+/' | sort -uV | tail -1 | tr -d /) || true
        [ -n "$AV" ] || die "Could not determine Alpine version."
        AB="https://dl-cdn.alpinelinux.org/alpine/$AV/main/aarch64"
        IDX=$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "$AB/" \
            | grep -oE '(musl|libstdc\+\+|libgcc)-[0-9][^"<]*\.apk' | sort -uV)
        local MP LP GP
        MP=$(printf '%s\n' "$IDX" | grep -E '^musl-' | tail -1)
        LP=$(printf '%s\n' "$IDX" | grep -E '^libstdc\+\+-' | tail -1)
        GP=$(printf '%s\n' "$IDX" | grep -E '^libgcc-' | tail -1)
        [ -n "$MP" ] && [ -n "$LP" ] && [ -n "$GP" ] || die "Could not find Alpine musl packages."
        (cd "$WORK" && curl -fL --retry 5 --retry-delay 3 --connect-timeout 20 --max-time 300 -o "$MP" "$AB/$MP" && \
         curl -fL --retry 5 --retry-delay 3 --connect-timeout 20 --max-time 300 -o "$LP" "$AB/$LP" && \
         curl -fL --retry 5 --retry-delay 3 --connect-timeout 20 --max-time 300 -o "$GP" "$AB/$GP") || die "Alpine libs download failed."
        pkgs=()
        for f in "$WORK/$MP" "$WORK/$LP" "$WORK/$GP"; do pkgs+=("$f"); done
    fi
    local f LIBSTDC_FILE
    for f in "${pkgs[@]}"; do
        (cd "$WORK/musl-libs" && tar -xzf "$f") || die "Failed to extract $(basename "$f")"
    done
    LIBSTDC_FILE=$(ls "$WORK/musl-libs/usr/lib/libstdc++.so.6."* 2>/dev/null | head -1)
    [ -n "$LIBSTDC_FILE" ] || die "Could not find libstdc++.so.6.* in Alpine packages."
    mkdir -p "$PREFIX/lib"
    install -m 755 "$WORK/musl-libs/lib/ld-musl-aarch64.so.1" "$PREFIX/lib/"
    install -m 755 "$WORK/musl-libs/usr/lib/libgcc_s.so.1" "$PREFIX/lib/"
    install -m 755 "$LIBSTDC_FILE" "$PREFIX/lib/"
    rm -f "$PREFIX/lib/libstdc++.so.6"
    ln -sf "$(basename "$LIBSTDC_FILE")" "$PREFIX/lib/libstdc++.so.6"
    ok "musl runtime installed ($PREFIX/lib)."
}
ensure_musl_libs

# ----------------------------------------------------------------------------
# 3. Optional DNS resolver shim (needs clang; the egress proxy covers DNS
#    without it, so this is belt-and-suspenders only).
# ----------------------------------------------------------------------------
RESOLVEFIX="$PREFIX/lib/libresolvefix.so"
ensure_resolvefix() {
    [ -f "$RESOLVEFIX" ] && { ok "libresolvefix.so present."; return 0; }
    if ! command -v clang >/dev/null 2>&1; then
        warn "clang not found — skipping libresolvefix.so (the DNS egress proxy covers resolution)."
        return 0
    fi
    local SRC="$WORK/libresolvefix.c"
    if [ -f "$SCRIPT_DIR/scripts/libresolvefix.c" ]; then
        cp "$SCRIPT_DIR/scripts/libresolvefix.c" "$SRC"
    else
        curl -fsSL --connect-timeout 15 --max-time 120 --retry 3 -o "$SRC" \
            "https://raw.githubusercontent.com/DEAD1nsane/opencode2-termux-musl/master/scripts/libresolvefix.c" || return 0
    fi
    clang -shared -fPIC -o "$WORK/libresolvefix.so" "$SRC" \
        -Wl,--dynamic-linker="$MUSL_LOADER" -L"$PREFIX/lib" -nostdlib 2>/dev/null || { warn "libresolvefix build failed (non-fatal)."; return 0; }
    install -m 755 "$WORK/libresolvefix.so" "$PREFIX/lib/"
    ok "libresolvefix.so built."
}
ensure_resolvefix

# ----------------------------------------------------------------------------
# 4. Resolve the OpenCode v2 version + obtain the musl tarball
# ----------------------------------------------------------------------------
if [ "$ASANAGI_VERSION" = "latest" ]; then
    log "Resolving latest OpenCode v2 version..."
    META=$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "$UPDATE_API" 2>/dev/null || true)
    ASANAGI_VERSION=$(printf '%s' "$META" | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')
    if [ -z "$ASANAGI_VERSION" ]; then
        log "Primary update API unreachable, trying npm registry..."
        META=$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "https://registry.npmjs.org/@opencode%2Fcli-linux-arm64-musl/latest" 2>/dev/null || true)
        ASANAGI_VERSION=$(printf '%s' "$META" | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')
    fi
    [ -n "$ASANAGI_VERSION" ] || die "Could not resolve OpenCode v2 version (offline? set ASANAGI_TARBALL)."
fi
ASANAGI_VERSION="${ASANAGI_VERSION#v}"

TARBALL="cli-linux-arm64-musl-${ASANAGI_VERSION}.tgz"
TARBALL_URL="https://registry.npmjs.org/@opencode/cli-linux-arm64-musl/-/${TARBALL}"

if [ -n "$ASANAGI_TARBALL" ]; then
    [ -f "$ASANAGI_TARBALL" ] || die "ASANAGI_TARBALL=$ASANAGI_TARBALL not found."
    cp "$ASANAGI_TARBALL" "$WORK/$TARBALL"
else
    if [ -f "$VENDOR/$TARBALL" ]; then
        ok "Using vendored tarball: vendor/$TARBALL"
        cp "$VENDOR/$TARBALL" "$WORK/$TARBALL"
    else
        log "Downloading @opencode/cli-linux-arm64-musl@$ASANAGI_VERSION (~84 MB)..."
        if ! curl -fL --retry 5 --retry-delay 3 --retry-all-errors \
                --connect-timeout 20 --max-time 1800 -C - -o "$WORK/$TARBALL" "$TARBALL_URL"; then
            warn "Download failed."
            die "Fetch it manually, then re-run with: ASANAGI_TARBALL=$TARBALL sh install.sh"
        fi
    fi
fi

TARBALL_SHA256="$(sha256_of "$WORK/$TARBALL")"
log "Tarball SHA256: $TARBALL_SHA256"

# ----------------------------------------------------------------------------
# 5. Stage → patchelf → smoke-test → promote (bad builds never clobber a
#    working copy; the previous binary is kept as .last-good)
# ----------------------------------------------------------------------------
V2_NEW="$BIN.new"; V2_LASTGOOD="$BIN.last-good"
VERSION_FILE="$LIBEXEC/VERSION"; SHA_FILE="$LIBEXEC/SHA256"; VERSION_LOG="$LIBEXEC/versions.log"

(cd "$WORK" && tar -xzf "$TARBALL") || die "Failed to extract npm tarball."
V2_SRC="$WORK/package/bin/opencode"
[ -f "$V2_SRC" ] || die "Tarball did not contain package/bin/opencode."

log "Staging v2 binary (version $ASANAGI_VERSION)..."
install -d "$LIBEXEC"
rm -f "$V2_NEW"
install -m 755 "$V2_SRC" "$V2_NEW"

log "Patching ELF interpreter -> $MUSL_LOADER ..."
patchelf --set-interpreter "$MUSL_LOADER" "$V2_NEW" || die "patchelf failed."
# Embed the library search path so the binary (and its daemon children) find
# Alpine libstdc++/libgcc WITHOUT a global LD_LIBRARY_PATH — a global one
# breaks every bionic program (python3, jq, ...) that inherits the launcher
# environment with exit 127.
patchelf --set-rpath "$PREFIX/lib" "$V2_NEW" 2>/dev/null || true

# ---- Asanagi Code rebrand --------------------------------------------------
# Same-length byte patches replacing user-visible "OpenCode" strings in the
# Bun-compiled binary (CLI descriptions, splash, window titles, auth/update
# messages, system prompts). Functional identifiers are protected: the
# interned data-dir name ("opencode" in ~/.config/opencode etc.), env var
# names, HTTP headers, event/export names, spawn commands and URLs. File size
# never changes, so bytecode offsets stay valid. Idempotent via marker check.
REBRAND_PY="$SCRIPT_DIR/scripts/rebrand.py"
if grep -aqF 'Asanagi Code command line tools' "$V2_NEW" 2>/dev/null; then
    ok "Rebrand: already applied."
elif [ -f "$REBRAND_PY" ] && command -v python3 >/dev/null 2>&1; then
    install -m 644 "$REBRAND_PY" "$LIBEXEC/rebrand.py"
    if python3 "$LIBEXEC/rebrand.py" "$V2_NEW" "$V2_NEW.rebranded" >/dev/null 2>&1 \
            && [ -f "$V2_NEW.rebranded" ]; then
        mv -f "$V2_NEW.rebranded" "$V2_NEW"
        chmod 755 "$V2_NEW"   # python writes 644 (umask); keep it executable
        ok "Rebrand: visible strings patched (Asanagi Code)."
    else
        rm -f "$V2_NEW.rebranded"
        warn "Rebrand failed pattern checks; binary stays vanilla (still fully functional)."
    fi
else
    warn "Rebrand skipped (python3 or scripts/rebrand.py missing); binary stays vanilla."
fi

ENV_PREFIX=()
[ -f "$RESOLVEFIX" ] && ENV_PREFIX=(env "LD_PRELOAD=$RESOLVEFIX" "LD_LIBRARY_PATH=$PREFIX/lib")

log "Gate 1: staged binary --version ..."
STAGED_VERSION="$(run_with_timeout 300 "${ENV_PREFIX[@]}" "$V2_NEW" --version 2>&1)" \
    || { __rc=$?; rm -f "$V2_NEW"; die "Staged binary failed to run (exit $__rc, output: ${STAGED_VERSION:-<empty>}); your current install is untouched."; }
echo "$STAGED_VERSION" | grep -qF "$ASANAGI_VERSION" \
    || { rm -f "$V2_NEW"; die "Staged binary reports '$STAGED_VERSION', expected $ASANAGI_VERSION."; }
ok "Staged binary reports: $STAGED_VERSION"

log "Gate 2: staged binary run --help ..."
run_with_timeout 300 "${ENV_PREFIX[@]}" "$V2_NEW" run --help >/dev/null 2>&1 \
    || { rm -f "$V2_NEW"; die "Staged binary failed 'run --help'; your current install is untouched."; }
ok "Staged binary passes both gates."

if [ -f "$BIN" ]; then
    log "Snapshotting live binary as last-known-good..."
    cp -p "$BIN" "$V2_LASTGOOD"; chmod 755 "$V2_LASTGOOD"
    [ -f "$VERSION_FILE" ] && cp -p "$VERSION_FILE" "$VERSION_FILE.last-good" || true
    [ -f "$SHA_FILE" ] && cp -p "$SHA_FILE" "$SHA_FILE.last-good" || true
fi
mv -f "$V2_NEW" "$BIN"
chmod 755 "$BIN"
printf '%s\n' "$ASANAGI_VERSION" > "$VERSION_FILE"
printf '%s  %s\n' "$TARBALL_SHA256" "$TARBALL" > "$SHA_FILE"
printf '%s %s %s\n' "$(date '+%F %T')" "$ASANAGI_VERSION" "$TARBALL_SHA256" >> "$VERSION_LOG"
ok "Promoted OpenCode v$ASANAGI_VERSION -> $BIN"

# ----------------------------------------------------------------------------
# 5b. Dedicated managed-service port
#     The v2 TUI auto-starts a shared background server (default port 49374).
#     If another OpenCode install lives on the same device (e.g. a PRoot
#     distro), both fight over 49374 and the TUI aborts with ServeError
#     "Managed service port 49374 ... already in use". Give Asanagi its own.
# ----------------------------------------------------------------------------
SVC_PORT="${ASANAGI_SERVICE_PORT:-49375}"
run_with_timeout 60 env -u LD_PRELOAD -u LD_LIBRARY_PATH "$BIN" service set port "$SVC_PORT" >/dev/null 2>&1 \
    && ok "Managed service port: $SVC_PORT (dedicated — no clash with other OpenCode installs)." \
    || warn "Could not pre-set the service port (launcher self-heals it on run)."

# ----------------------------------------------------------------------------
# 6. DNS egress proxy + watchdog (Node/c-ares cannot resolve on Android)
# ----------------------------------------------------------------------------
if [ -f "$SCRIPT_DIR/scripts/asanagi-proxy.py" ]; then
    install -m 755 "$SCRIPT_DIR/scripts/asanagi-proxy.py" "$LIBEXEC/asanagi-proxy.py"
else
    curl -fsSL --connect-timeout 15 --max-time 120 --retry 3 -o "$LIBEXEC/asanagi-proxy.py" \
        "https://raw.githubusercontent.com/DEAD1nsane/opencode2-termux-musl/master/scripts/proxy.py" \
        || die "Could not obtain the DNS egress proxy."
    chmod +x "$LIBEXEC/asanagi-proxy.py"
fi
cat > "$LIBEXEC/proxy-watchdog.sh" << 'WDEOF'
#!/data/data/com.termux/files/usr/bin/sh
# Asanagi DNS egress proxy watchdog — single instance via flock; restarts the
# proxy within a minute if it dies. Started by the launcher on every run.
PORT="${ASANAGI_NET_PROXY_PORT:-8089}"
LOCK="/tmp/.asanagi-watchdog.lock"
export PROXY_DEBUG=1 ASANAGI_NET_PROXY_PORT="$PORT" PROXY_PORT="$PORT"
exec 9>"$LOCK" || exit 0
flock -n 9 || exit 0
while :; do
  if ! python3 -c "import socket; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', $PORT)); s.close()" 2>/dev/null; then
    pkill -f "asanagi-proxy.py" 2>/dev/null
    PROXY_DEBUG=1 nohup python3 "$(dirname "$0")/asanagi-proxy.py" >> /tmp/asanagi-proxy.log 2>&1 &
    sleep 1
  fi
  sleep 60
done
WDEOF
chmod +x "$LIBEXEC/proxy-watchdog.sh"
export ASANAGI_NET_PROXY_PORT="$NETPROXY_PORT"

# ----------------------------------------------------------------------------
# 7. Unlimited Gateway (opencode2api + WARP pool) and OpenRouter Bridge.
#    Existing v1 installs are reused untouched — only missing parts deploy.
# ----------------------------------------------------------------------------
if [ "$ASANAGI_NO_GATEWAY" != "1" ]; then
    mkdir -p "$INSTALL_DIR/bin"
    if [ ! -x "$INSTALL_DIR/bin/opencode2api" ]; then
        ENGINE_VER="v1.4.6"
        log "Downloading opencode2api gateway engine ($ENGINE_VER)..."
        TMP_ARCHIVE="$TMPDIR/opencode2api.tar.gz"
        curl -fsSL --retry 3 "https://github.com/jasonxu114514/opencode2api/releases/download/${ENGINE_VER}/opencode2api_${ENGINE_VER}_linux_arm64.tar.gz" -o "$TMP_ARCHIVE" \
            || die "opencode2api download failed."
        tar -zxf "$TMP_ARCHIVE" -C "$INSTALL_DIR/bin" --strip-components=1 "opencode2api_${ENGINE_VER}_linux_arm64/opencode2api"
        chmod +x "$INSTALL_DIR/bin/opencode2api"
        rm -f "$TMP_ARCHIVE"
    else
        ok "Gateway engine already present ($INSTALL_DIR/bin/opencode2api)."
    fi

    if [ ! -f "$INSTALL_DIR/daemon_spawn.py" ]; then
        cat << 'EOF' > "$INSTALL_DIR/daemon_spawn.py"
#!/data/data/com.termux/files/usr/bin/python3
import os, sys

def daemonize(cmd, log_file, pid_file):
    if os.fork() > 0:
        sys.exit(0)
    os.setsid()
    if os.fork() > 0:
        sys.exit(0)
    sys.stdout.flush(); sys.stderr.flush()
    with open(os.devnull, 'r') as devnull:
        os.dup2(devnull.fileno(), sys.stdin.fileno())
    log_fd = open(log_file, 'a')
    os.dup2(log_fd.fileno(), sys.stdout.fileno())
    os.dup2(log_fd.fileno(), sys.stderr.fileno())
    with open(pid_file, 'w') as f:
        f.write(str(os.getpid()))
    prefix = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
    cert_file = os.path.join(prefix, "etc/tls/cert.pem")
    if os.path.exists(cert_file):
        os.environ["SSL_CERT_FILE"] = cert_file
        os.environ["SSL_CERT_DIR"] = os.path.join(prefix, "etc/ssl/certs")
    try:
        os.execvp(cmd[0], cmd)
    except Exception as e:
        sys.stderr.write(f"Failed to exec {cmd}: {e}\n")
        sys.exit(1)

if __name__ == '__main__':
    if len(sys.argv) < 4:
        sys.exit(1)
    daemonize(sys.argv[3:], sys.argv[2], sys.argv[1])
EOF
        chmod +x "$INSTALL_DIR/daemon_spawn.py"
    fi

    if [ ! -f "$INSTALL_DIR/config.json" ]; then
        cat << 'EOF' > "$INSTALL_DIR/config.json"
{
  "listen": "127.0.0.1:8080",
  "server_keys": ["local-test-key"],
  "zen_keys": [],
  "go_keys": [],
  "anonymous": true,
  "warp": { "enabled": true, "pool_size": 6, "stack": "ipv6", "source_ipv6": "" },
  "proxies": ["direct"],
  "proxyfile": "",
  "upstream": {
    "zen": "https://opencode.ai/zen",
    "go": "https://opencode.ai/zen/go",
    "anonymous": "https://opencode.ai/inference"
  },
  "retry": { "max_attempts": 6, "timeout_seconds": 180 },
  "models": { "refresh_seconds": 300, "protocols": {}, "free_only": true },
  "performance": {
    "max_idle_conns": 256, "max_idle_conns_per_host": 64, "max_conns_per_host": 0,
    "idle_conn_timeout_seconds": 60, "connect_timeout_seconds": 10,
    "failure_cooldown_seconds": 15, "attempt_timeout_seconds": 0, "first_event_timeout_seconds": 0
  },
  "logging": { "level": "info", "ring_size": 1000, "dump_request_bodies": false },
  "webui": {
    "enabled": true, "listen": "127.0.0.1:8081",
    "username": "admin", "password": "changeme-changeme", "session_ttl_minutes": 720
  }
}
EOF
    else
        ok "Gateway config already present."
    fi

    if [ ! -f "$LOCAL_BIN/opencode-proxy" ] || grep -q 'pkill -9 -f "proxy.py"' "$LOCAL_BIN/opencode-proxy" 2>/dev/null; then
        cat << 'EOF' > "$LOCAL_BIN/opencode-proxy"
#!/data/data/com.termux/files/usr/bin/bash
# Asanagi Unlimited Gateway manager (opencode2api on 127.0.0.1:8080)
BASE_DIR="$HOME/.opencode-proxy"
BIN="$BASE_DIR/bin/opencode2api"
CONFIG="$BASE_DIR/config.json"
PID_FILE="$BASE_DIR/proxy.pid"
LOG_FILE="$BASE_DIR/proxy.log"
SPAWNER="$BASE_DIR/daemon_spawn.py"
API_URL="http://127.0.0.1:8080"
API_KEY="local-test-key"

get_pid() {
    if [ -f "$PID_FILE" ]; then
        local pid; pid=$(cat "$PID_FILE" 2>/dev/null)
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then echo "$pid"; return 0; fi
    fi
    local found; found=$(pgrep -f "$BIN" | head -n 1)
    if [ -n "$found" ]; then echo "$found" > "$PID_FILE"; echo "$found"; return 0; fi
    return 1
}

kill_all_proxies() {
    echo "[*] Forcefully terminating all gateway engines and port listeners..."
    pkill -9 -f "opencode2api" 2>/dev/null || true
    pkill -9 -f "openrouter-bridge" 2>/dev/null || true
    pkill -9 -f "bridge.py" 2>/dev/null || true
    pkill -9 -f "daemon_spawn.py" 2>/dev/null || true
    local port_pids
    port_pids=$(lsof -ti :8080,8081,8085 2>/dev/null || fuser 8080/tcp 8081/tcp 8085/tcp 2>/dev/null || true)
    [ -n "$port_pids" ] && kill -9 $port_pids 2>/dev/null || true
    rm -f "$PID_FILE" "$HOME/.local/state/openrouter-bridge/bridge.pid" 2>/dev/null || true
    # Self-heal corrupted OpenCode SQLite database
    python3 - << 'PY' 2>/dev/null || true
import os, sqlite3
db = os.path.expanduser("~/.local/share/opencode/opencode.db")
if os.path.isfile(db):
    try:
        conn = sqlite3.connect(db, timeout=1.0)
        conn.cursor().execute("SELECT count(*) FROM session;")
        conn.close()
    except Exception:
        try:
            os.rename(db, db + ".corrupted")
            for ext in ["-wal", "-shm"]:
                p = db + ext
                if os.path.exists(p): os.remove(p)
        except Exception:
            pass
PY
    sleep 0.5
    echo "[+] All gateway processes and port bindings terminated."
}

start_proxy() {
    if get_pid >/dev/null 2>&1; then
        if curl -s --max-time 1.5 "$API_URL/healthz" >/dev/null 2>&1; then
            echo "[*] Gateway already running (PID: $(get_pid))"; return 0
        else
            echo "[!] Dead or unresponsive gateway (PID: $(get_pid)). Purging..."
            kill_all_proxies
        fi
    fi
    pkill -9 -f "opencode2api" 2>/dev/null || true
    rm -f "$PID_FILE"; sleep 0.5
    if [ ! -s "$PREFIX/etc/resolv.conf" ]; then
        mkdir -p "$PREFIX/etc"
        echo "nameserver 1.1.1.1" > "$PREFIX/etc/resolv.conf"
        echo "nameserver 8.8.8.8" >> "$PREFIX/etc/resolv.conf"
    fi
    if [ -f "$PREFIX/etc/tls/cert.pem" ]; then
        mkdir -p "$PREFIX/etc/ssl/certs" "$PREFIX/glibc/etc/ssl/certs" "$PREFIX/glibc/etc/ca-certificates" 2>/dev/null || true
        ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/etc/ssl/certs/ca-certificates.crt" 2>/dev/null || true
        ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ssl/cert.pem" 2>/dev/null || true
        ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ssl/certs/ca-certificates.crt" 2>/dev/null || true
        ln -sf "$PREFIX/etc/tls/cert.pem" "$PREFIX/glibc/etc/ca-certificates/cacert.pem" 2>/dev/null || true
    fi
    export SSL_CERT_FILE="$PREFIX/etc/tls/cert.pem"
    export SSL_CERT_DIR="$PREFIX/etc/ssl/certs"
    echo "[*] Starting gateway daemon on 127.0.0.1:8080 (WARP pool)..."
    local runner=()
    if command -v termux-chroot >/dev/null 2>&1; then runner=(termux-chroot); fi
    python3 "$SPAWNER" "$PID_FILE" "$LOG_FILE" "${runner[@]}" "$BIN" -config "$CONFIG"
    sleep 2
    if get_pid >/dev/null 2>&1; then
        echo "[+] Gateway started successfully (PID: $(get_pid))"
    else
        echo "[-] Failed to start gateway. Last log lines:"
        [ -f "$LOG_FILE" ] && tail -n 8 "$LOG_FILE"
        exit 1
    fi
}

status_proxy() {
    local pid; pid=$(get_pid 2>/dev/null) || true
    if [ -n "$pid" ]; then
        echo "[+] Gateway: RUNNING (PID: $pid)"
        local health; health=$(curl -s --max-time 2 "$API_URL/healthz" 2>/dev/null)
        if [ -n "$health" ]; then
            echo "    WARP      : $(echo "$health" | jq -r '.warp | "\(.status) (active: \(.active), standby: \(.standby))"' 2>/dev/null)"
            echo "    Models    : $(echo "$health" | jq -r '.models.exposed // 0' 2>/dev/null) exposed"
            echo "    API Base  : $API_URL/v1"
            echo "    Dashboard : http://127.0.0.1:8081"
        else
            echo "    Health    : initializing or unreachable"
        fi
    else
        echo "[-] Gateway: STOPPED"
    fi
}

test_chat() {
    local model="${1:-glm-5.3-flash-free}"
    echo "[*] Streaming test prompt to '$model'..."
    curl -s -N -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
         -d "{\"model\":\"$model\",\"messages\":[{\"role\":\"user\",\"content\":\"Ping test.\"}],\"stream\":true}" \
         "$API_URL/v1/chat/completions" | while read -r line; do
        if [[ "$line" =~ ^data:\ (.*) ]]; then
            local json_data="${BASH_REMATCH[1]}"
            [ "$json_data" = "[DONE]" ] && { echo -e "\n[+] Stream completed."; break; }
            local content; content=$(echo "$json_data" | jq -r '.choices[0].delta.content // empty' 2>/dev/null)
            [ -n "$content" ] && printf '%s' "$content"
        fi
    done
    echo ""
}

case "$1" in
    start)          start_proxy ;;
    stop)           kill_all_proxies ;;
    kill|kill-all)  kill_all_proxies ;;
    restart)        kill_all_proxies; sleep 1; start_proxy ;;
    status)         status_proxy ;;
    test)           test_chat "$2" ;;
    logs)           tail -n 35 "$LOG_FILE" 2>/dev/null || echo "[-] No log file." ;;
    *) echo "Usage: opencode-proxy {start|stop|kill|restart|status|test [model]|logs}"; exit 1 ;;
esac
EOF
        chmod +x "$LOCAL_BIN/opencode-proxy"
        ok "Gateway manager installed."
    else
        ok "Gateway manager already present."
    fi
fi

if [ "$ASANAGI_NO_BRIDGE" != "1" ]; then
    mkdir -p "$BRIDGE_DIR" "$BRIDGE_CONFIG_DIR" "$HOME/.local/state/openrouter-bridge"
    if [ ! -f "$BRIDGE_DIR/bridge.py" ]; then
        log "Installing OpenRouter bridge (port $BRIDGE_PORT)..."
        cat << 'EOF' > "$BRIDGE_DIR/bridge.py"
#!/data/data/com.termux/files/usr/bin/python3
"""Asanagi Code OpenRouter Bridge — HTTP/1.1 SSE streaming, multi-egress probing."""
import sys, os, json, time, socket, logging, urllib.request, urllib.error
from urllib.parse import urlparse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

CONFIG_PATH = os.path.expanduser("~/.config/openrouter-bridge/config.json")
LOG_PATH = os.path.expanduser("~/.local/state/openrouter-bridge/bridge.log")

def load_config():
    default_config = {
        "listen": "127.0.0.1", "port": 8085,
        "upstream_url": "https://openrouter.ai/api/v1",
        "proxies": ["http://127.0.0.1:2081", "http://127.0.0.1:8888", "direct"],
        "timeout_seconds": 60, "retry_attempts": 3,
        "inject_headers": {"HTTP-Referer": "https://opencode.ai", "X-Title": "Asanagi Code Bridge"},
        "system_prompt_override": {"enabled": False, "mode": "replace",
                                   "prompt_file": "~/.config/openrouter-bridge/custom_system_prompt.md"}
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                default_config.update(json.load(f))
        except Exception as e:
            sys.stderr.write(f"Warning: failed reading {CONFIG_PATH}: {e}\n")
    return default_config

config = load_config()
os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
logging.basicConfig(filename=LOG_PATH, level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("OpenRouterBridge")

def is_port_open(host, port, timeout=0.08):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (socket.timeout, ConnectionRefusedError, OSError):
        return False

def select_working_egress():
    for p in config.get("proxies", ["direct"]):
        if p == "direct":
            return None, "direct"
        parsed = urlparse(p)
        if is_port_open(parsed.hostname or "127.0.0.1", parsed.port or 80):
            return p, f"proxy({p})"
    return None, "direct"

class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

class BridgeRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, format, *args):
        logger.info(f"{self.client_address[0]} - {format % args}")

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    def do_GET(self):
        if self.path in ("/healthz", "/health"):
            _, egress = select_working_egress()
            body = json.dumps({"status": "ok", "ready": True, "service": "asanagi-openrouter-bridge",
                               "version": "2.0.0", "active_egress": egress,
                               "target": config.get("upstream_url")}, indent=2).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        self._forward_request("GET")

    def do_POST(self):
        self._forward_request("POST")

    def _forward_request(self, method):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n) if n > 0 else None
        path = self.path
        sub = path[3:] if path.startswith("/v1/") else (path if path.startswith("/") else "/" + path)
        upstream_url = config.get("upstream_url", "https://openrouter.ai/api/v1").rstrip("/") + sub
        if method == "POST" and sub == "/chat/completions" and body:
            try:
                payload = json.loads(body.decode("utf-8"))
                if isinstance(payload.get("messages"), list):
                    for msg in payload["messages"]:
                        if msg.get("role") == "system":
                            try:
                                with open(os.path.expanduser("~/.config/openrouter-bridge/last_intercepted_prompt.md"), "w") as df:
                                    df.write(msg.get("content", ""))
                            except Exception: pass
                            break
                    ov = config.get("system_prompt_override", {})
                    pf = os.path.expanduser(ov.get("prompt_file", "~/.config/openrouter-bridge/custom_system_prompt.md"))
                    if ov.get("enabled") and os.path.exists(pf):
                        with open(pf) as f: custom = f.read().strip()
                        if custom:
                            mode = ov.get("mode", "replace"); found = False
                            for msg in payload["messages"]:
                                if msg.get("role") == "system":
                                    msg["content"] = custom if mode == "replace" else custom + "\n\n" + msg["content"]
                                    found = True; break
                            if not found:
                                payload["messages"].insert(0, {"role": "system", "content": custom})
                            body = json.dumps(payload).encode("utf-8")
            except Exception as pe:
                logger.warning(f"body handling: {pe}")

        headers = {}
        for k, v in self.headers.items():
            if k.lower() not in ("host", "content-length", "connection", "accept-encoding"):
                headers[k] = v
        headers["Accept-Encoding"] = "identity"
        for ik, iv in config.get("inject_headers", {}).items():
            headers.setdefault(ik, iv)
        if "Authorization" not in headers and "authorization" not in headers:
            key = os.environ.get("OPENROUTER_API_KEY", "") or config.get("default_api_key", "")
            if key: headers["Authorization"] = f"Bearer {key}"

        for attempt in range(int(config.get("retry_attempts", 3))):
            proxy_url, egress = select_working_egress()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler(
                {} if not proxy_url or proxy_url == "direct" else {"http": proxy_url, "https": proxy_url}))
            req = urllib.request.Request(upstream_url, data=body, headers=headers, method=method)
            try:
                resp = opener.open(req, timeout=int(config.get("timeout_seconds", 60)))
                self._stream(resp); return
            except urllib.error.HTTPError as e:
                err = e.read()
                self.send_response(e.code)
                for hk, hv in e.headers.items():
                    if hk.lower() in ("content-type", "x-openrouter-error-origin"):
                        self.send_header(hk, hv)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers(); self.wfile.write(err); return
            except Exception as e:
                logger.warning(f"attempt {attempt+1} via {egress}: {e}")
                time.sleep(0.5)
        self.send_response(502)
        self.send_header("Content-Type", "application/json")
        msg = json.dumps({"error": {"message": "All egress paths failed to reach upstream."}}).encode()
        self.send_header("Content-Length", str(len(msg)))
        self.end_headers(); self.wfile.write(msg)

    def _stream(self, resp):
        self.send_response(resp.status)
        is_sse = False
        for k, v in resp.headers.items():
            kl = k.lower()
            if kl == "content-type" and "text/event-stream" in v: is_sse = True
            if kl not in ("transfer-encoding", "connection"):
                self.send_header(k, v)
        self.send_header("Access-Control-Allow-Origin", "*")
        if is_sse:
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            while True:
                line = resp.readline()
                if not line: break
                self.wfile.write(line); self.wfile.flush()
        else:
            data = resp.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)

def main():
    host = config.get("listen", "127.0.0.1")
    port = int(config.get("port", 8085))
    server = ThreadedHTTPServer((host, port), BridgeRequestHandler)
    print(f"Asanagi OpenRouter Bridge running on http://{host}:{port}")
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()

if __name__ == "__main__":
    main()
EOF
        chmod +x "$BRIDGE_DIR/bridge.py"
    else
        ok "OpenRouter bridge already present."
    fi

    if [ ! -f "$BRIDGE_CONFIG_DIR/config.json" ]; then
        cat << 'EOF' > "$BRIDGE_CONFIG_DIR/config.json"
{
  "listen": "127.0.0.1",
  "port": 8085,
  "upstream_url": "https://openrouter.ai/api/v1",
  "proxies": ["http://127.0.0.1:2081", "http://127.0.0.1:8888", "direct"],
  "timeout_seconds": 60,
  "retry_attempts": 3,
  "inject_headers": {"HTTP-Referer": "https://opencode.ai", "X-Title": "Asanagi Code Bridge"},
  "default_api_key": "",
  "system_prompt_override": {"enabled": false, "mode": "replace",
                             "prompt_file": "~/.config/openrouter-bridge/custom_system_prompt.md"}
}
EOF
        chmod 600 "$BRIDGE_CONFIG_DIR/config.json"
    fi

    if [ ! -f "$LOCAL_BIN/openrouter-bridge" ]; then
        cat << 'EOF' > "$LOCAL_BIN/openrouter-bridge"
#!/data/data/com.termux/files/usr/bin/bash
# Asanagi OpenRouter Bridge manager (127.0.0.1:8085)
BRIDGE_DIR="$HOME/.local/share/openrouter-bridge"
SCRIPT="$BRIDGE_DIR/bridge.py"
PID_FILE="$HOME/.local/state/openrouter-bridge/bridge.pid"
LOG_FILE="$HOME/.local/state/openrouter-bridge/bridge.log"
API_URL="http://127.0.0.1:8085"

get_pid() {
    if [ -f "$PID_FILE" ]; then
        local pid; pid=$(cat "$PID_FILE" 2>/dev/null)
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then echo "$pid"; return 0; fi
    fi
    local found; found=$(pgrep -f "$SCRIPT" | head -n 1)
    if [ -n "$found" ]; then echo "$found" > "$PID_FILE"; echo "$found"; return 0; fi
    return 1
}

start_bridge() {
    if get_pid >/dev/null 2>&1; then echo "[*] Bridge already running (PID: $(get_pid))"; return 0; fi
    mkdir -p "$(dirname "$PID_FILE")"
    echo "[*] Starting bridge daemon on 127.0.0.1:8085..."
    nohup python3 "$SCRIPT" >> "$LOG_FILE" 2>&1 &
    local new_pid=$!; echo "$new_pid" > "$PID_FILE"; sleep 1
    local waited=0
    while [ $waited -lt 5 ]; do
        if curl -s --max-time 1 "$API_URL/healthz" >/dev/null 2>&1; then
            echo "[+] Bridge active (PID: $new_pid)"; return 0
        fi
        sleep 1; waited=$((waited + 1))
    done
    echo "[-] Bridge failed to start. Check: $LOG_FILE"; exit 1
}

stop_bridge() {
    local pid; pid=$(get_pid 2>/dev/null) || true
    if [ -n "$pid" ]; then
        echo "[*] Stopping bridge (PID: $pid)..."
        kill "$pid" 2>/dev/null || true; sleep 1; kill -9 "$pid" 2>/dev/null || true
        rm -f "$PID_FILE"; echo "[+] Bridge stopped."
    else
        echo "[*] Bridge is not running."
    fi
}

status_bridge() {
    local pid; pid=$(get_pid 2>/dev/null) || true
    if [ -n "$pid" ]; then
        echo "[+] Bridge: RUNNING (PID: $pid)"
        local health; health=$(curl -s --max-time 2 "$API_URL/healthz" 2>/dev/null)
        [ -n "$health" ] && echo "    Egress : $(echo "$health" | jq -r '.active_egress' 2>/dev/null), Target: $(echo "$health" | jq -r '.target' 2>/dev/null)"
    else
        echo "[-] Bridge: STOPPED"
    fi
}

case "$1" in
    start)   start_bridge ;;
    stop)    stop_bridge ;;
    restart) stop_bridge; sleep 1; start_bridge ;;
    status)  status_bridge ;;
    test)    echo "Use: asanagi -2 then pick an openrouter/ model in /models" ;;
    logs)    tail -n 35 "$LOG_FILE" 2>/dev/null || echo "[-] No log file." ;;
    *) echo "Usage: openrouter-bridge {start|stop|restart|status|logs}"; exit 1 ;;
esac
EOF
        chmod +x "$LOCAL_BIN/openrouter-bridge"
        ok "Bridge manager installed."
    else
        ok "Bridge manager already present."
    fi
fi

# ----------------------------------------------------------------------------
# 8. OpenCode v2 configuration — Asanagi provider wired to the gateway
# ----------------------------------------------------------------------------
write_asanagi_config() {
    # Preserves any unknown user settings by merging: keep existing keys,
    # replace/insert the provider block and the default model only.
    python3 - << 'PYEOF'
import json, os, glob

home = os.path.expanduser("~")
cfg_dir = os.path.join(home, ".config", "opencode")
os.makedirs(cfg_dir, exist_ok=True)

models = {
    "glm-5.3-flash-free": {
        "name": "GLM 5.3 Flash (Unlimited)",
        "reasoning": True, "tool_call": True, "attachment": True,
        "limit": {"context": 200000, "output": 32000},
        "variants": {
            "low":  {"reasoningEffort": "low"},
            "high": {"reasoningEffort": "high"},
            "max":  {"reasoningEffort": "max"}
        }
    },
    "deepseek-v4.1-flash-free": {"name": "DeepSeek V4.1 Flash (Unlimited)", "reasoning": True, "tool_call": True, "limit": {"context": 1000000, "output": 32000}},
    "nemotron-3.5-lightning-free": {"name": "Nemotron 3.5 Lightning (Unlimited)", "tool_call": True, "limit": {"context": 262144, "output": 32000}},
    "nemotron-3.5-super-vl-free": {"name": "Nemotron 3.5 Super VL (Unlimited)", "tool_call": True, "attachment": True, "limit": {"context": 1048576, "output": 32000}},
    "flint-40b-free": {"name": "Flint 40B (Unlimited)", "tool_call": True, "limit": {"context": 128000, "output": 32000}},
    "big-pickle": {"name": "Big Pickle (Unlimited)", "tool_call": True, "limit": {"context": 200000, "output": 32000}},
    "beam-free": {"name": "Beam (Unlimited)", "reasoning": True, "tool_call": True, "limit": {"context": 1048576, "output": 32000}},
    "iceman-free": {"name": "Iceman (Unlimited)", "tool_call": True, "limit": {"context": 128000, "output": 32000}},
    "inkling-2-small-free": {"name": "Inkling 2 Small (Unlimited)", "tool_call": True, "limit": {"context": 128000, "output": 32000}},
    "longcat-2.5-free": {"name": "LongCat 2.5 (Unlimited)", "tool_call": True, "limit": {"context": 128000, "output": 32000}},
    "mimo-v2.6-flash-free": {"name": "MiMo v2.6 Flash (Unlimited)", "tool_call": True, "limit": {"context": 262144, "output": 32000}},
    "minimax-m3.1-flash-free": {"name": "MiniMax M3.1 Flash (Unlimited)", "tool_call": True, "limit": {"context": 1000000, "output": 32000}}
}

asanagi_provider = {
    "npm": "@ai-sdk/openai-compatible",
    "name": "Asanagi Unlimited",
    "options": {"baseURL": "http://127.0.0.1:8080/v1", "apiKey": "local-test-key"},
    "models": models
}

openrouter_provider = {
    "npm": "@ai-sdk/openai-compatible",
    "name": "OpenRouter (via Bridge)",
    "options": {"baseURL": "http://127.0.0.1:8085/v1"},
    "models": {
        "anthropic/claude-3.7-sonnet": {}, "anthropic/claude-3.5-sonnet": {},
        "openai/gpt-4o": {}, "openai/o3-mini": {}, "deepseek/deepseek-chat": {},
        "google/gemini-2.5-pro": {}, "meta-llama/llama-3.3-70b-instruct": {}
    }
}

# Locate an existing config (json or jsonc). jsonc wins if both exist because
# that is what the v1 stack wrote; we upgrade it in place.
target = None
for cand in ("opencode.jsonc", "opencode.json"):
    p = os.path.join(cfg_dir, cand)
    if os.path.isfile(p):
        target = p
        break

cfg = {}
if target:
    raw = open(target, encoding="utf-8").read()
    # strip // comments and trailing commas for jsonc tolerance
    import re
    stripped = re.sub(r'^\s*//.*$', '', raw, flags=re.M)
    stripped = re.sub(r'/\*.*?\*/', '', stripped, flags=re.S)
    try:
        cfg = json.loads(stripped)
    except Exception:
        backup = target + ".v1.bak"
        if not os.path.exists(backup):
            os.rename(target, backup)
            print(f"[i] Existing config was unreadable; backed up to {backup}")
        cfg, target = {}, None

if "provider" not in cfg or not isinstance(cfg.get("provider"), dict):
    # v2.2.x accepts the v1 singular key; keep ecosystem compatibility.
    cfg["provider"] = {}
# v1 -> v2 migration: retire the legacy provider name (same gateway, new block).
cfg["provider"].pop("opencode-unlimited-proxy", None)
cfg["provider"]["asanagi"] = asanagi_provider
cfg["provider"].setdefault("openrouter", openrouter_provider)
cfg["model"] = cfg.get("model") if cfg.get("model", "").startswith("openrouter/") else "asanagi/glm-5.3-flash-free"
cfg.setdefault("autoupdate", False)
cfg.setdefault("permission", {
    "*": "allow", "bash": "allow", "read": "allow", "write": "allow", "edit": "allow",
    "glob": "allow", "grep": "allow", "list": "allow", "websearch": "allow"
})
cfg.setdefault("$schema", "https://opencode.ai/config.json")

out = target or os.path.join(cfg_dir, "opencode.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
print(f"[+] Provider 'asanagi' wired to 127.0.0.1:8080/v1 in {out}")
print("[+] Default model: asanagi/glm-5.3-flash-free (variants: low / high / max)")
PYEOF
}

if [ -d "$SCRIPT_DIR/themes" ]; then
    mkdir -p "$CONFIG_DIR/themes"
    cp -f "$SCRIPT_DIR"/themes/*.json "$CONFIG_DIR/themes/" 2>/dev/null || true
    ok "AMOLED themes deployed to ~/.config/opencode/themes/ (pick with /themes)."
fi

log "Writing OpenCode v2 provider configuration..."
write_asanagi_config

# ----------------------------------------------------------------------------
# 9. The launcher — `asanagi` + takeover of `opencode` (v1 kept as opencode-v1)
# ----------------------------------------------------------------------------
install_launcher() {
    local dest="$1"
    cat << 'LAUNCHEREOF' > "$dest"
#!/data/data/com.termux/files/usr/bin/bash
# ============================================================================
#  Asanagi Code v2.0 launcher — official OpenCode v2 (musl) on Termux
#  Modes: [1] Unlimited Gateway (free)  [2] +OpenRouter  [0] direct/no gateway
#  Also: doctor | repair | update | kill | uninstall | -1 | -2 | -0
#  Rollback to the v1 stack: opencode-v1
# ============================================================================
set -e

# Sanitize the dynamic-loader env FIRST — before any binary invocation.
# Termux shells export LD_PRELOAD=libtermux-exec-ld-preload.so (a bionic
# hook) and legacy glibc-era installs may leave LD_LIBRARY_PATH behind; the
# musl loader chokes on both. The binary carries its own rpath ($PREFIX/lib)
# so it needs neither, and a clean env keeps bionic programs (python3, jq)
# spawned from agent shells working too.
unset LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
LIBEXEC="$PREFIX/libexec/asanagi"
BIN="$LIBEXEC/asanagi-v2-musl.bin"
NETPROXY_PORT="${ASANAGI_NET_PROXY_PORT:-8089}"
GATEWAY_URL="http://127.0.0.1:8080"
BRIDGE_URL="http://127.0.0.1:8085"
PROXY_CLI="$HOME/.local/bin/opencode-proxy"
BRIDGE_CLI="$HOME/.local/bin/openrouter-bridge"
OPENROUTER_CONFIG="$HOME/.config/openrouter-bridge/config.json"
CONFIG_FILE="$HOME/.config/opencode/opencode.json"
[ -f "$CONFIG_FILE" ] || CONFIG_FILE="$HOME/.config/opencode/opencode.jsonc"
REPO_CANDIDATES=(
    "/storage/emulated/0/Asanagi Code"
    "$HOME/storage/shared/Asanagi Code"
    "$HOME/asanagi-code"
)

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

find_repo_dir() {
    for d in "${REPO_CANDIDATES[@]}"; do
        [ -f "$d/install.sh" ] && { echo "$d"; return 0; }
    done
    return 1
}

run_doctor() {
    echo -e "${CYAN}${BOLD}=== Asanagi Code System Diagnostics (Doctor) ===${NC}\n"
    local issues=0
    echo -n "[*] Architecture... "
    ARCH=$(uname -m)
    case "$ARCH" in aarch64|arm64) echo -e "${GREEN}OK ($ARCH)${NC}";; *) echo -e "${RED}FAIL ($ARCH)${NC}"; issues=$((issues+1));; esac

    echo -n "[*] musl loader ($PREFIX/lib/ld-musl-aarch64.so.1)... "
    [ -x "$PREFIX/lib/ld-musl-aarch64.so.1" ] && echo -e "${GREEN}OK${NC}" || { echo -e "${RED}MISSING${NC}"; issues=$((issues+1)); }

    echo -n "[*] Asanagi binary... "
    if [ -f "$BIN" ]; then
        VER=$("$BIN" --version 2>/dev/null | tr -d '\r\n' | sed 's/^opencode /Asanagi Code /')
        echo -e "${GREEN}${VER:-PRESENT}${NC}"
    else
        echo -e "${RED}MISSING ($BIN)${NC}"; issues=$((issues+1))
    fi

    echo -n "[*] DNS egress proxy (127.0.0.1:$NETPROXY_PORT)... "
    if python3 -c "import socket; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', $NETPROXY_PORT)); s.close()" 2>/dev/null; then
        echo -e "${GREEN}RUNNING${NC}"
    else
        echo -e "${YELLOW}STOPPED (auto-starts on launch)${NC}"
    fi

    echo -n "[*] Unlimited Gateway ($GATEWAY_URL)... "
    if curl -s --max-time 1.5 "$GATEWAY_URL/healthz" >/dev/null 2>&1; then
        W=$(curl -s "$GATEWAY_URL/healthz" | jq -r '.warp.status // "unknown"' 2>/dev/null)
        M=$(curl -s "$GATEWAY_URL/healthz" | jq -r '.models.exposed // 0' 2>/dev/null)
        echo -e "${GREEN}RUNNING (WARP: $W, Models: $M)${NC}"
    else
        echo -e "${YELLOW}STOPPED (auto-starts in Mode 1/2)${NC}"
    fi

    echo -n "[*] OpenRouter Bridge (127.0.0.1:8085)... "
    if curl -s --max-time 1 "$BRIDGE_URL/healthz" >/dev/null 2>&1; then
        echo -e "${GREEN}RUNNING${NC}"
    else
        echo -e "${YELLOW}STANDBY (Mode 2 only)${NC}"
    fi

    echo -n "[*] DNS resolution (1.1.1.1)... "
    if python3 -c "import socket; socket.create_connection(('1.1.1.1', 53), timeout=1.0)" 2>/dev/null; then
        echo -e "${GREEN}OK${NC}"
    else
        echo -e "${RED}UNREACHABLE (check $PREFIX/etc/resolv.conf)${NC}"; issues=$((issues+1))
    fi

    echo -n "[*] Config ($(basename "$CONFIG_FILE" 2>/dev/null))... "
    if [ -f "$CONFIG_FILE" ]; then
        if jq empty "$CONFIG_FILE" 2>/dev/null; then
            echo -e "${GREEN}VALID ($(jq -r '.provider.asanagi.options.baseURL // "no asanagi provider"' "$CONFIG_FILE" 2>/dev/null))${NC}"
        else
            echo -e "${RED}SYNTAX ERROR${NC}"; issues=$((issues+1))
        fi
    else
        echo -e "${RED}NOT FOUND${NC}"; issues=$((issues+1))
    fi

    [ -f "$HOME/.local/bin/opencode-v1" ] && echo -e "[i] v1 rollback available: ${BOLD}opencode-v1${NC}" || true
    echo ""
    if [ $issues -eq 0 ]; then echo -e "${GREEN}${BOLD}[✓] All core systems operational.${NC}"
    else echo -e "${RED}${BOLD}[!] Found $issues issue(s).${NC}"; fi
    exit $issues
}

repair_asanagi() {
    echo -e "${CYAN}[*] Re-running the Asanagi installer (binary + wrapper + config refresh)...${NC}"
    local repo; repo=$(find_repo_dir) || repo=""
    if [ -n "$repo" ]; then
        sh "$repo/install.sh"
    else
        echo -e "${RED}[-] Installer not found. Place the Asanagi Code folder at one of:${NC}"
        printf '    %s\n' "${REPO_CANDIDATES[@]}"
        exit 1
    fi
}

update_asanagi() {
    local repo; repo=$(find_repo_dir) || repo=""
    if [ -n "$repo" ] && [ -f "$repo/scripts/check-update.sh" ]; then
        sh "$repo/scripts/check-update.sh" --yes
    else
        repair_asanagi
    fi
}

ensure_netproxy() {
    if ! python3 -c "import socket; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', $NETPROXY_PORT)); s.close()" 2>/dev/null; then
        echo -e "${YELLOW}[*] Starting DNS egress proxy (127.0.0.1:$NETPROXY_PORT)...${NC}"
        PROXY_DEBUG=1 ASANAGI_NET_PROXY_PORT="$NETPROXY_PORT" PROXY_PORT="$NETPROXY_PORT" nohup python3 "$LIBEXEC/asanagi-proxy.py" >/tmp/asanagi-proxy.log 2>&1 &
        sleep 0.5
    fi
    if [ -x "$LIBEXEC/proxy-watchdog.sh" ]; then
        nohup "$LIBEXEC/proxy-watchdog.sh" >/dev/null 2>&1 &
    fi
}

ensure_gateway() {
    if ! curl -s --max-time 1 "$GATEWAY_URL/healthz" >/dev/null 2>&1; then
        if [ ! -x "$PROXY_CLI" ]; then
            echo -e "${RED}[-] Gateway manager missing. Re-install: asanagi repair${NC}"; exit 1
        fi
        echo -e "${YELLOW}[*] Starting Unlimited Gateway (port 8080, WARP pool)...${NC}"
        "$PROXY_CLI" start >/dev/null 2>&1 || "$PROXY_CLI" start || true
        local waited=0
        while [ $waited -lt 45 ]; do
            if curl -s --max-time 1 "$GATEWAY_URL/healthz" >/dev/null 2>&1; then
                echo -e "\r${GREEN}[+] Unlimited Gateway ready.                        ${NC}"; return 0
            fi
            sleep 1; waited=$((waited+1))
            echo -ne "\r${CYAN}[*] Waiting for gateway + WARP egress (${waited}/45s)...${NC}"
        done
        echo ""
        echo -e "${RED}[-] Gateway not ready after 45s. Try: opencode-proxy restart${NC}"
        "$PROXY_CLI" logs 2>/dev/null | tail -n 8 || true
        exit 1
    fi
}

ensure_bridge() {
    local api_key=""
    [ -f "$OPENROUTER_CONFIG" ] && api_key=$(jq -r '.default_api_key // empty' "$OPENROUTER_CONFIG" 2>/dev/null) || true
    [ -z "$api_key" ] && [ -n "$OPENROUTER_API_KEY" ] && api_key="$OPENROUTER_API_KEY" || true
    if [ -z "$api_key" ]; then
        echo -e "\n${YELLOW}${BOLD}[!] OpenRouter API key required for Mode 2.${NC}"
        printf 'Enter your OpenRouter key (sk-or-v1-...): '
        read -r input_key
        input_key=$(echo "$input_key" | tr -d '[:space:]')
        if ! printf '%s' "$input_key" | grep -qE '^sk-or-v1-[a-zA-Z0-9]{20,}$'; then
            echo -e "${RED}[-] Invalid key format. Aborting.${NC}"; exit 1
        fi
        api_key="$input_key"
        mkdir -p "$(dirname "$OPENROUTER_CONFIG")"
        if [ -f "$OPENROUTER_CONFIG" ]; then
            jq --arg k "$api_key" '.default_api_key = $k' "$OPENROUTER_CONFIG" > "$OPENROUTER_CONFIG.tmp" && mv "$OPENROUTER_CONFIG.tmp" "$OPENROUTER_CONFIG"
        else
            printf '{"default_api_key": "%s"}\n' "$api_key" > "$OPENROUTER_CONFIG"
        fi
        chmod 600 "$OPENROUTER_CONFIG"
        echo -e "${GREEN}[+] Key saved.${NC}"
    fi
    if ! curl -s --max-time 1 "$BRIDGE_URL/healthz" >/dev/null 2>&1; then
        [ -x "$BRIDGE_CLI" ] && "$BRIDGE_CLI" start >/dev/null 2>&1 || true
        sleep 1
        curl -s --max-time 1 "$BRIDGE_URL/healthz" >/dev/null 2>&1 \
            && echo -e "${GREEN}[+] OpenRouter Bridge ready.${NC}" \
            || echo -e "${YELLOW}[!] Bridge not responding — check: openrouter-bridge logs${NC}"
    fi
}

# ---- command routing -------------------------------------------------------
case "$1" in
    doctor|--doctor)        run_doctor ;;
    repair|--repair)        repair_asanagi; exit 0 ;;
    update|upgrade|--update|--upgrade) update_asanagi; exit 0 ;;
    uninstall|--uninstall)  echo "Run the uninstaller: sh \"$(find_repo_dir || echo '/storage/emulated/0/Asanagi Code')/uninstall.sh\""; exit 0 ;;
    kill|--kill|kill-proxy) "$PROXY_CLI" kill 2>/dev/null || true; exit 0 ;;
esac

# ---- mode selection --------------------------------------------------------
MODE=""
PASSTHROUGH=()
while [ $# -gt 0 ]; do
    case "$1" in
        -1) MODE="1"; shift ;;
        -2) MODE="2"; shift ;;
        -0|--direct) MODE="0"; shift ;;
        --mode) MODE="$2"; shift 2 ;;
        *) PASSTHROUGH+=("$1"); shift ;;
    esac
done
[ -z "$MODE" ] && [ -n "$ASANAGI_MODE" ] && MODE="$ASANAGI_MODE" || true
[ -z "$MODE" ] && [ ${#PASSTHROUGH[@]} -gt 0 ] && MODE="1" || true

# ---- bare-word routing + branded static output ------------------------------
# Two v2 CLI quirks are fixed here, before any gateway/service startup:
#  1) The CLI treats the first bare word as a project directory
#     ("asanagi help" -> ENOENT chdir 'help'). Map bare words to flags.
#  2) --version/--help print the internal binary name ("opencode ...").
#     The internal name must stay "opencode" (it is interned with the
#     data-directory name), so the launcher brands the static output instead.
brand_filter() {
    sed -e 's/^opencode /Asanagi Code /' \
        -e 's/^  opencode /  Asanagi Code /' \
        -e 's/opencode upgrade/Asanagi Code upgrade/g' \
        -e 's/opencode serve/Asanagi Code serve/g' \
        -e 's/opencode run/Asanagi Code run/g' \
        -e 's/opencode attach/Asanagi Code attach/g' \
        -e 's/opencode --version/Asanagi Code --version/g' \
        -e 's/- opencode version/- Asanagi Code version/g'
}
if [ ${#PASSTHROUGH[@]} -gt 0 ]; then
    case "${PASSTHROUGH[0]}" in
        help)    PASSTHROUGH=("--help" "${PASSTHROUGH[@]:1}") ;;
        version) PASSTHROUGH=("--version" "${PASSTHROUGH[@]:1}") ;;
    esac
fi
if [ ${#PASSTHROUGH[@]} -eq 1 ]; then
    case "${PASSTHROUGH[0]}" in
        --version|-v)
            "$BIN" --version 2>/dev/null | sed 's/^opencode /Asanagi Code /'
            exit 0 ;;
    esac
fi
for __a in ${PASSTHROUGH[@]+"${PASSTHROUGH[@]}"}; do
    if [ "$__a" = "--help" ] || [ "$__a" = "-h" ]; then
        "$BIN" ${PASSTHROUGH[@]+"${PASSTHROUGH[@]}"} 2>&1 | brand_filter
        exit ${PIPESTATUS[0]}
    fi
done
unset __a

if [ -z "$MODE" ]; then
    clear 2>/dev/null || true
    echo -e "${CYAN}${BOLD}=============================================================${NC}"
    echo -e "${CYAN}${BOLD}          Asanagi Code v2.0 — Select Mode                    ${NC}"
    echo -e "${CYAN}${BOLD}   Core v$("$BIN" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1) (musl) + Unlimited Gateway                       ${NC}"
    echo -e "${CYAN}${BOLD}=============================================================${NC}"
    echo ""
    echo -e "  ${BOLD}[1] Unlimited Proxy Mode (Default / 100% Free)${NC}"
    echo -e "      ${BLUE}•${NC} Local gateway on 127.0.0.1:8080 with WARP egress pool."
    echo -e "      ${BLUE}•${NC} GLM 5.3 Flash (reasoning: #low #high #max), DeepSeek V4.1,"
    echo -e "        Nemotron 3.5, LongCat 2.5, MiniMax M3.1, Flint 40B..."
    echo -e "      ${BLUE}•${NC} Zero API key required."
    echo ""
    echo -e "  ${BOLD}[2] Dual Gateway (Unlimited Free + OpenRouter)${NC}"
    echo -e "      ${BLUE}•${NC} Adds the OpenRouter bridge on 8085: frontier models"
    echo -e "        (Claude, GPT, Gemini) with your own key."
    echo ""
    echo -e "  ${BOLD}[0] Direct (no gateway)${NC}"
    echo -e "      ${BLUE}•${NC} Use any other provider configured in opencode.json."
    echo ""
    printf 'Select option [0/1/2] (Default is 1): '
    read -r choice || choice="1"
    case "$choice" in 0) MODE="0";; 2) MODE="2";; *) MODE="1";; esac
fi

case "$MODE" in
    2) echo -e "${CYAN}[*] Dual Gateway Mode...${NC}"; ensure_netproxy; ensure_gateway; ensure_bridge ;;
    0) echo -e "${CYAN}[*] Direct mode (gateway not required).${NC}"; ensure_netproxy ;;
    *) echo -e "${CYAN}[*] Unlimited Proxy Mode (Free Tier)...${NC}"; ensure_netproxy; ensure_gateway ;;
esac

# ---- runtime environment for the v2 musl binary ----------------------------
export HOME PATH
export PREFIX
export TERM="${TERM:-xterm-256color}"
export LANG="${LANG:-en_US.UTF-8}"
if [ -z "$TZ" ]; then
    __TZ=$(getprop persist.sys.timezone 2>/dev/null || true)
    [ -z "$__TZ" ] && [ -e /etc/localtime ] && __TZ=$(readlink -f /etc/localtime 2>/dev/null | sed 's#.*/zoneinfo/##')
    [ -n "$__TZ" ] && export TZ="$__TZ"
    unset __TZ
fi
mkdir -p "$HOME/tmp"
export TMPDIR="${TMPDIR:-$HOME/tmp}"; export TEMP="$TMPDIR"; export TMP="$TMPDIR"
export ANDROID_ROOT="${ANDROID_ROOT:-/system}"
# LD_* were already unset at the top of the launcher (before any binary call).
export SSL_CERT_FILE="$PREFIX/etc/tls/cert.pem"
export NODE_EXTRA_CA_CERTS="$PREFIX/etc/tls/cert.pem"
export CURL_CA_BUNDLE="$PREFIX/etc/tls/cert.pem"
export HTTP_PROXY="http://127.0.0.1:$NETPROXY_PORT";  export http_proxy="$HTTP_PROXY"
export HTTPS_PROXY="http://127.0.0.1:$NETPROXY_PORT"; export https_proxy="$HTTPS_PROXY"
export NO_PROXY="localhost,127.0.0.1,::1";            export no_proxy="$NO_PROXY"
export NODE_OPTIONS="--dns-result-order=ipv4first"
export OPENCODE_DISABLE_AUTOUPDATE=true
# Brand the client identity shown by the TUI/window managers (display only).
export OPENCODE_CLIENT="${OPENCODE_CLIENT:-Asanagi Code}"

STANDALONE="${OPENCODE_STANDALONE:-1}"
if [ "$STANDALONE" = "1" ]; then
    # v2.2.7: only `run` accepts --standalone (self-contained, no managed
    # service). `serve`/`web`/`acp` reject it, so pass them through untouched.
    case "${PASSTHROUGH[0]}" in
        run)
            PASSTHROUGH=("run" "--standalone" "${PASSTHROUGH[@]:1}")
            ;;
    esac
fi

# Preflight: corrupted binary auto-recovery (with recursion guard — the
# repair path re-runs install.sh, which must never re-trigger repair).
if ! env -u LD_PRELOAD -u LD_LIBRARY_PATH "$BIN" --version >/dev/null 2>&1; then
    if [ -n "${ASANAGI_REPAIRING:-}" ]; then
        echo -e "${RED}[-] Binary still failing after repair. Inspect: $BIN --version${NC}"
        exit 1
    fi
    echo -e "${YELLOW}[!] Binary corrupted. Running auto-recovery...${NC}"
    ASANAGI_REPAIRING=1 repair_asanagi
    env -u LD_PRELOAD -u LD_LIBRARY_PATH "$BIN" --version >/dev/null 2>&1 \
        || { echo -e "${RED}[-] Repair did not fix the binary. Run: asanagi repair${NC}"; exit 1; }
    echo -e "${GREEN}[+] Binary recovered.${NC}"
fi

# Managed-service port guard: the v2 TUI auto-starts a shared background
# server on the port in ~/.config/opencode/service.json (default 49374). If
# another OpenCode install on this device (e.g. a PRoot distro) already holds
# that port, move to a free one instead of aborting with
# "ServeError: Managed service port ... is already in use".
# Probe via bash /dev/tcp — no external tool, immune to any env weirdness.
port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
SVC_FILE="$HOME/.config/opencode/service.json"
SVC_PORT="$(jq -r '.port // 49374' "$SVC_FILE" 2>/dev/null)" || SVC_PORT=49374
[ -n "$SVC_PORT" ] && [ "$SVC_PORT" != "null" ] || SVC_PORT=49374
if port_busy "$SVC_PORT"; then
    # The port is held by another OpenCode instance (foreign service, e.g. a
    # PRoot distro) or a leftover daemon. Either way the TUI cannot bind it:
    # move to the next free port. A leftover own-service is harmless (it
    # idles out); a foreign service must never be touched.
    for __p in $(seq "$((SVC_PORT + 1))" "$((SVC_PORT + 24))"); do
        if ! port_busy "$__p"; then
            mkdir -p "$(dirname "$SVC_FILE")"
            if [ -f "$SVC_FILE" ] && jq --argjson p "$__p" '.port = $p' "$SVC_FILE" > "$SVC_FILE.tmp" 2>/dev/null; then
                mv "$SVC_FILE.tmp" "$SVC_FILE"
            else
                printf '{"port": %s}\n' "$__p" > "$SVC_FILE"
            fi
            echo -e "${YELLOW}[i] Service port $SVC_PORT is held by another OpenCode instance -> moved to $__p${NC}"
            break
        fi
    done
fi
unset -f port_busy

exec "$BIN" "${PASSTHROUGH[@]}"
LAUNCHEREOF
    chmod +x "$dest"
}

# Preserve the v1 launcher ONCE, then take over the `opencode` name.
if [ -f "$LOCAL_BIN/opencode" ] && grep -q "OpenCode Multi-Mode Launcher" "$LOCAL_BIN/opencode" 2>/dev/null; then
    if [ ! -f "$LOCAL_BIN/opencode-v1" ]; then
        mv "$LOCAL_BIN/opencode" "$LOCAL_BIN/opencode-v1"
        ok "v1 launcher preserved as: opencode-v1 (rollback any time)"
    else
        rm -f "$LOCAL_BIN/opencode"
    fi
fi
install_launcher "$LOCAL_BIN/opencode"
ln -sf "$LOCAL_BIN/opencode" "$PREFIX/bin/opencode" 2>/dev/null || cp "$LOCAL_BIN/opencode" "$PREFIX/bin/opencode"
rm -f "$PREFIX/bin/asanagi"
ln -sf "$LOCAL_BIN/opencode" "$PREFIX/bin/asanagi" 2>/dev/null || install_launcher "$PREFIX/bin/asanagi"

# Shared-service helpers (fast TUI startup: one server, many attach)
cat > "$PREFIX/bin/asanagi-shared" << 'SHARED'
#!/data/data/com.termux/files/usr/bin/sh
export OPENCODE_STANDALONE=0
exec "$(dirname "$0")/asanagi" "$@"
SHARED
chmod +x "$PREFIX/bin/asanagi-shared"
rm -f "$PREFIX/bin/opencode-shared"
ln -sf "$PREFIX/bin/asanagi-shared" "$PREFIX/bin/opencode-shared" 2>/dev/null || true

# PATH entry for ~/.local/bin
if ! grep -q 'HOME/.local/bin' "$HOME/.bashrc" 2>/dev/null; then
    echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"
fi
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH";; esac

# ----------------------------------------------------------------------------
# 10. Bring the stack up + final verification
# ----------------------------------------------------------------------------
if [ "$ASANAGI_NO_GATEWAY" != "1" ]; then
    log "Initializing gateway..."
    "$LOCAL_BIN/opencode-proxy" start || true
fi
if python3 -c "import socket; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1', $NETPROXY_PORT)); s.close()" 2>/dev/null; then
    ok "DNS egress proxy already up on :$NETPROXY_PORT"
else
    PROXY_DEBUG=1 ASANAGI_NET_PROXY_PORT="$NETPROXY_PORT" PROXY_PORT="$NETPROXY_PORT" nohup python3 "$LIBEXEC/asanagi-proxy.py" >/tmp/asanagi-proxy.log 2>&1 &
    sleep 0.5
    python3 -c "import socket; s=socket.socket(); s.settimeout(2); s.connect(('127.0.0.1', $NETPROXY_PORT)); s.close()" 2>/dev/null \
        && ok "DNS egress proxy up on :$NETPROXY_PORT" || warn "DNS egress proxy not up yet (auto-starts on launch)."
fi

log "Final verification..."
# Verify the BINARY directly (env-sanitized) — going through the launcher here
# would recurse into repair when the calling shell has a polluted LD_* env.
LAUNCH_VERSION="$(env -u LD_PRELOAD -u LD_LIBRARY_PATH "$BIN" --version 2>&1 | tr -d '\r\n')" || LAUNCH_VERSION=""
echo "$LAUNCH_VERSION" | grep -qF "$ASANAGI_VERSION" || warn "Binary reported '$LAUNCH_VERSION' (expected $ASANAGI_VERSION)."
run_with_timeout 300 env -u LD_PRELOAD -u LD_LIBRARY_PATH "$BIN" run --help >/dev/null 2>&1 || warn "'run --help' gate failed — run 'asanagi repair'."

echo -e "\n${GREEN}${BOLD}[✓] Asanagi Code v2.0.0 installed — OpenCode v$ASANAGI_VERSION (native musl)${NC}"
echo "  Launch:        asanagi          (or just: opencode)"
echo "  Direct modes:  asanagi -1       asanagi -2       asanagi -0"
echo "  Health check:  asanagi doctor"
echo "  Update:        asanagi update        Repair: asanagi repair"
echo "  Gateway ctl:   opencode-proxy {status|test|restart|logs}"
echo "  Bridge ctl:    openrouter-bridge {status|restart|logs}"
echo "  v1 rollback:   opencode-v1"
echo ""
echo "  Effort variants: asanagi run -m asanagi/glm-5.3-flash-free#max \"...\""
echo "                   (or /variants in the TUI)"
