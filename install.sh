#!/usr/bin/env bash
# Installer for the authorized-provider gateway; does not run legacy setup.
set -euo pipefail
umask 077
die() { printf '%s\n' "$*" >&2; exit 1; }
command -v python3 >/dev/null || die 'Python 3.10+ required. Termux: pkg install python. Ubuntu: apt install python3.'
python3 -c 'import sys, ssl, zipapp; sys.exit(sys.version_info < (3, 10))' || die 'Python 3.10+ with SSL and zipapp required.'
src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-.}")" && pwd)"
scratch=''
stage=''
trap '[[ -z "$scratch" ]] || rm -rf -- "$scratch"; [[ -z "$stage" ]] || rm -f -- "$stage"' EXIT
if [[ ! -f "$src/gateway/authorized/__main__.py" ]]; then
    command -v git >/dev/null || die 'Git required to fetch source; or run bash install.sh from a checkout.'
    scratch="$(mktemp -d)"
    git clone --quiet --depth 1 --branch "${ASANAGI_INSTALL_REF:-main}" https://github.com/exvhoria/Asanagi-Code.git "$scratch/src" || die 'Could not fetch requested release branch.'
    src="$scratch/src"
fi
[[ -f "$src/gateway/authorized/__main__.py" ]] || die 'This revision does not contain the authorized gateway; nothing replaced.'
dest="${ASANAGI_INSTALL_DIR:-$HOME/.local/bin}"
mkdir -p -- "$dest"
target="$dest/asanagi-gateway.pyz"
[[ ! -L "$target" ]] || die 'Refusing to replace symlink at installation target.'
[[ ! -e "$target" || -f "$target" ]] || die 'Installation target is not a regular file.'
stage="$(mktemp "$dest/.asanagi-gateway.XXXXXXXX")"
python3 -m zipapp "$src/gateway/authorized" -o "$stage" || die 'Bundle build failed; previous installation untouched.'
version="$(python3 "$stage" --version)" || die 'Could not read bundle version; previous installation untouched.'
patch_summary="$(python3 "$stage" --patch-summary)" || die 'Could not read bundle patch summary; previous installation untouched.'
printf '  ✦ ASANAGI CODE installer v%s\n  ✔ Installing V%s\n  ✔ Patch for: %s\n' "$version" "$version" "$patch_summary"
python3 "$stage" --self-test || die 'Gateway startup test failed; previous installation untouched.'
if [[ -f "$target" ]] && cmp -s -- "$stage" "$target"; then
    printf 'Already installed: %s\n' "$target"
else
    python3 -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$stage" "$target"
    printf 'Installed: %s\n' "$target"
fi
printf 'Existing OpenCode profiles and credentials were not modified.\n'
printf 'Configure authorized upstreams before running the gateway in the foreground.\n'
