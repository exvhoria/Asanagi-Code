#!/usr/bin/env bash
# Silence "groups: cannot find name for group ID ..." inside proot-distro Ubuntu.
# Android assigns supplementary GIDs (e.g. 1077, 99909997) that do not exist in
# the distro's /etc/group. This adds harmless name entries for the current
# Termux user's GIDs; the original file is backed up once.
set -u
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
GROUP_FILE=""
for candidate in \
    "$PREFIX/var/lib/proot-distro/containers/ubuntu/rootfs/etc/group" \
    "$PREFIX/var/lib/proot-distro/installed-rootfs/ubuntu/etc/group"; do
    [ -f "$candidate" ] && GROUP_FILE="$candidate" && break
done
if [ -z "$GROUP_FILE" ]; then
    printf 'Ubuntu rootfs group file not found (checked containers/ and installed-rootfs/).\n' >&2
    exit 1
fi
[ -f "$GROUP_FILE.bak-asanagi" ] || cp -a "$GROUP_FILE" "$GROUP_FILE.bak-asanagi"
for gid in $(id -G 2>/dev/null); do
    case "$gid" in ''|*[!0-9]*) continue ;; esac
    if grep -qE "^[^:]+:[^:]*:$gid:" "$GROUP_FILE"; then
        continue
    fi
    printf 'asanagi-g%s:x:%s:\n' "$gid" "$gid" >> "$GROUP_FILE"
    printf 'added asanagi-g%s (GID %s)\n' "$gid" "$gid"
done
printf 'Done. Restart the PRoot session so the new group names are visible.\n'
