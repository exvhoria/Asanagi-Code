#!/data/data/com.termux/files/usr/bin/bash
# ============================================================================
#  Asanagi Code v2.0 — Uninstaller
#  Removes the v2 musl stack. The v1 stack (opencode-v1 / opencode-bin) is
#  restored as the active `opencode` when it is still present.
# ============================================================================

set -e
if [ -z "${BASH_VERSION:-}" ]; then
    exec bash "$0" "$@"
fi
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"

echo -e "${CYAN}=== Asanagi Code Uninstaller ===${NC}"

if [ "${HOME:-}" != /data/data/com.termux/files/home ] || [ "$(id -u)" = "0" ]; then
    echo "[-] Run this uninstaller in the normal Termux shell, not inside PRoot/root." >&2
    exit 1
fi

echo "[*] Stopping the Asanagi gateway only (Lattice and other engines stay up)..."
if [ -x "$HOME/.local/bin/opencode-proxy" ]; then
    "$HOME/.local/bin/opencode-proxy" stop 2>/dev/null || true
fi
for pid in $(pgrep -f '\.opencode-proxy/watchdog2\.sh' 2>/dev/null || true); do kill "$pid" 2>/dev/null || true; done
for pid in $(pgrep -f '\.opencode-proxy/watchdog\.sh' 2>/dev/null || true); do kill "$pid" 2>/dev/null || true; done
pkill -f 'asanagi-proxy\.py' 2>/dev/null || true
pkill -f 'libexec/asanagi/proxy-watchdog\.sh' 2>/dev/null || true

echo "[*] Removing v2 binaries and wrappers..."
rm -rf "$PREFIX/libexec/asanagi"
rm -f "$HOME/.local/bin/opencode" "$HOME/.local/bin/asanagi" "$HOME/.local/bin/opencode-proxy" 2>/dev/null || true
rm -f "$PREFIX/bin/opencode" "$PREFIX/bin/asanagi" 2>/dev/null || true
rm -f "$PREFIX/bin/asanagi-shared" "$PREFIX/bin/opencode-shared" 2>/dev/null || true

# Restore v1 as the active command when its pieces are still there.
if [ -f "$HOME/.local/bin/opencode-v1" ]; then
    mv "$HOME/.local/bin/opencode-v1" "$HOME/.local/bin/opencode"
    ln -sf "$HOME/.local/bin/opencode" "$PREFIX/bin/opencode" 2>/dev/null || true
    echo -e "${GREEN}[+] v1 launcher restored as: opencode${NC}"
fi
if [ ! -f "$HOME/.local/bin/opencode-bin" ]; then
    echo -e "${YELLOW}[i] v1 binary not present — nothing to restore.${NC}"
fi

echo "[*] Removing gateway runtimes..."
rm -rf "$HOME/.opencode-proxy" "$HOME/.local/share/openrouter-bridge"

echo -n "Also remove OpenCode configuration + session history (~/.config/opencode)? [y/N]: "
read -r -t 10 keep_conf || keep_conf="n"
case "$keep_conf" in
    [yY][eE][sS]|[yY])
        rm -rf "$HOME/.config/opencode" "$HOME/.config/openrouter-bridge"
        echo -e "${GREEN}[+] Configurations removed.${NC}" ;;
    *)
        echo "[*] Preserving ~/.config/opencode (config + sessions intact)." ;;
esac

echo -n "Also remove the musl runtime libs in \$PREFIX/lib (loader/libstdc++/libgcc)? [y/N]: "
read -r -t 10 musl_conf || musl_conf="n"
case "$musl_conf" in
    [yY][eE][sS]|[yY])
        rm -f "$PREFIX/lib/ld-musl-aarch64.so.1" "$PREFIX/lib/libstdc++.so.6" \
              "$PREFIX/lib/libstdc++.so.6."* "$PREFIX/lib/libgcc_s.so.1" "$PREFIX/lib/libresolvefix.so" 2>/dev/null || true
        echo -e "${GREEN}[+] musl runtime removed.${NC}" ;;
    *) echo "[*] Keeping musl runtime (used by other musl apps)." ;;
esac

echo -e "\n${GREEN}${BOLD}[✓] Asanagi Code removed cleanly.${NC}"
