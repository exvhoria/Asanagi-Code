#!/data/data/com.termux/files/usr/bin/sh
# ============================================================================
#  Asanagi Code — update checker / updater.
#  Compares the installed OpenCode v2 version with the official npm channel
#  and re-runs install.sh when behind. Never downgrades.
#
#  Usage:
#    sh check-update.sh            # check only (exit 2 when behind)
#    sh check-update.sh --yes      # check + update when behind
#    sh check-update.sh --status   # last-known state + versions
# ============================================================================
set -e
if [ -z "${BASH_VERSION:-}" ]; then
    exec bash "$0" "$@"
fi
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
LIBEXEC="$PREFIX/libexec/asanagi"
UPDATE_API="https://opencode.ai/update/api/latest/cli/npm"
STATE_FILE="$HOME/.asanagi-update-status"
PKG_DIR="$(cd "$(dirname "$0")/.." && pwd)"

cur="$(cat "$LIBEXEC/VERSION" 2>/dev/null || true)"
if [ -z "$cur" ] && [ -x "$LIBEXEC/asanagi-v2-musl.bin" ]; then
    cur="$("$LIBEXEC/asanagi-v2-musl.bin" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)" || true
fi

if [ ! -d "$PKG_DIR/vendor" ] && [ ! -f "$PKG_DIR/install.sh" ]; then
    echo "Asanagi Code package folder not found at $PKG_DIR" >&2
    exit 1
fi

latest="$(curl -fsSL --connect-timeout 15 --max-time 60 --retry 3 "$UPDATE_API" 2>/dev/null \
    | sed -n 's/.*"version":"\([^"]*\)".*/\1/p' || true)"
[ -n "$latest" ] || { echo "Could not reach $UPDATE_API" >&2; exit 1; }

now="$(date '+%F %T')"
if printf '%s' "$latest" | grep -qF "$cur"; then
    echo "Up to date (v$cur)."
    printf '%s %s up-to-date v%s\n' "$now" "$$" "$cur" > "$STATE_FILE"
    exit 0
fi

printf '%s %s behind: v%s -> v%s\n' "$now" "$$" "$cur" "$latest" > "$STATE_FILE"
echo "Update available: v$cur -> v$latest"

case "$1" in
    --status) cat "$STATE_FILE" 2>/dev/null; exit 0 ;;
    --yes) ;;
    *) exit 2 ;;
esac

echo "Updating to v$latest..."
ASANAGI_VERSION="$latest" sh "$PKG_DIR/install.sh"
