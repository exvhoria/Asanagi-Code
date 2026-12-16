#!/usr/bin/env bash
# Installer for the authorized-provider gateway; does not run legacy setup.
set -euo pipefail
umask 077
die() { printf '%s\n' "$*" >&2; exit 1; }
command -v python3 >/dev/null || die 'Python 3.10+ required. Termux: pkg install python. Ubuntu: apt install python3.'
python3 -c 'import sys, ssl, zipapp; sys.exit(sys.version_info < (3, 10))' || die 'Python 3.10+ with SSL and zipapp required.'
src=''
if [[ -f "${BASH_SOURCE[0]:-}" ]]; then
    src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fi
scratch=''
stage=''
launcher_stage=''
trap '[[ -z "$scratch" ]] || rm -rf -- "$scratch"; [[ -z "$stage" ]] || rm -f -- "$stage"; [[ -z "$launcher_stage" ]] || rm -f -- "$launcher_stage"' EXIT
if [[ -z "$src" || ! -f "$src/gateway/authorized/__main__.py" ]]; then
    command -v git >/dev/null || die 'Git required to fetch source; or run bash install.sh from a checkout.'
    ref="${ASANAGI_INSTALL_REF:-main}"
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && "$ref" != *".."* ]] || die 'ASANAGI_INSTALL_REF must be a branch or tag name.'
    scratch="$(mktemp -d)"
    git clone --quiet --depth 1 --branch "$ref" https://github.com/exvhoria/Asanagi-Code.git "$scratch/src" || die 'Could not fetch requested release branch.'
    src="$scratch/src"
fi
[[ -f "$src/gateway/authorized/__main__.py" ]] || die 'This revision does not contain the authorized gateway; nothing replaced.'
dest="${ASANAGI_INSTALL_DIR:-}"
if [[ -z "$dest" ]]; then
    [[ -n "${HOME:-}" ]] || die 'HOME is not set; set ASANAGI_INSTALL_DIR to the install directory.'
    dest="$HOME/.local/bin"
fi
mkdir -p -- "$dest"
target="$dest/asanagi-gateway.pyz"
[[ ! -L "$target" ]] || die 'Refusing to replace symlink at installation target.'
[[ ! -e "$target" || -f "$target" ]] || die 'Installation target is not a regular file.'
if [[ -f "$target" ]]; then
    # Never execute an unrecognized file to identify it; inspect the zip only.
    python3 -c '
import sys, zipfile
try:
    with zipfile.ZipFile(sys.argv[1]) as bundle:
        main = bundle.read("__main__.py")
except Exception:
    sys.exit(1)
sys.exit(0 if b"Loopback gateway for user-configured, authorized" in main else 1)
' "$target" || die 'Existing asanagi-gateway.pyz is not recognized; move it or use ASANAGI_INSTALL_DIR.'
fi
launcher="$dest/asanagi"
[[ ! -L "$launcher" ]] || die 'Refusing to replace a symlink at the Asanagi launcher path.'
if [[ -e "$launcher" ]]; then
    [[ -f "$launcher" ]] || die 'The Asanagi launcher path is not a regular file.'
    grep -Fq '# Managed by Asanagi authorized gateway' "$launcher" ||
        grep -Fq '# Asanagi Code — PRoot launcher' "$launcher" ||
        die 'Existing launcher is not recognized; move it or use ASANAGI_INSTALL_DIR.'
fi
launcher_stage="$(mktemp "$dest/.asanagi-launcher.XXXXXXXX")"
cat > "$launcher_stage" <<'LAUNCHER'
#!/usr/bin/env bash
# Managed by Asanagi authorized gateway
set -euo pipefail
self="${BASH_SOURCE[0]}"
while [[ -L "$self" ]]; do
    dir="$(cd -- "$(dirname -- "$self")" && pwd)"
    self="$(readlink "$self")"
    [[ "$self" == /* ]] || self="$dir/$self"
done
here="$(cd -- "$(dirname -- "$self")" && pwd)"
exec python3 "$here/asanagi-gateway.pyz" --client "$@"
LAUNCHER
chmod 700 "$launcher_stage"
bash -n "$launcher_stage"
stage="$(mktemp "$dest/.asanagi-gateway.XXXXXXXX")"
# Deterministic bundle: identical source always produces identical bytes,
# so repeat installs are true no-ops regardless of checkout timestamps.
python3 -c '
import sys, zipfile
source, stage = sys.argv[1], sys.argv[2]
with open(source, "rb") as handle:
    payload = handle.read()
info = zipfile.ZipInfo("__main__.py", date_time=(1980, 1, 1, 0, 0, 0))
info.compress_type = zipfile.ZIP_DEFLATED
info.external_attr = 0o600 << 16
with zipfile.ZipFile(stage, "w") as bundle:
    bundle.writestr(info, payload)
' "$src/gateway/authorized/__main__.py" "$stage" || die 'Bundle build failed; previous installation untouched.'
version="$(python3 "$stage" --version)" || die 'Could not read bundle version; previous installation untouched.'
patch_summary="$(python3 "$stage" --patch-summary)" || die 'Could not read bundle patch summary; previous installation untouched.'
printf '  ✦ ASANAGI CODE installer v%s\n  ✔ Installing V%s\n  ✔ Patch for: %s\n' "$version" "$version" "$patch_summary"
python3 "$stage" --self-test || die 'Gateway startup test failed; previous installation untouched.'
if [[ -f "$launcher" ]] && ! grep -Fq '# Managed by Asanagi authorized gateway' "$launcher"; then
    backed_up=''
    for existing in "$dest"/asanagi.legacy.*; do
        [[ -f "$existing" ]] || continue
        if cmp -s -- "$launcher" "$existing"; then backed_up="$existing"; break; fi
    done
    if [[ -z "$backed_up" ]]; then
        backup="$(mktemp "$dest/asanagi.legacy.XXXXXXXX")"
        if ! cp -p -- "$launcher" "$backup"; then
            rm -f -- "$backup"
            die 'Could not back up the old launcher; nothing replaced.'
        fi
        printf 'Legacy launcher backed up: %s\n' "$backup"
    fi
fi
if [[ -f "$target" ]] && cmp -s -- "$stage" "$target"; then
    printf 'Already installed: %s\n' "$target"
else
    python3 -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$stage" "$target"
    printf 'Installed: %s\n' "$target"
fi
printf 'Existing OpenCode profiles and credentials were not modified.\n'
# Integration: detect (never rewrite) existing configuration so the launcher
# can reuse it. The installer deliberately does not edit OpenCode config,
# create duplicate providers, or replace user settings with defaults.
config_home="${XDG_CONFIG_HOME:-${HOME:-}/.config}"
for existing in "${OPENCODE_CONFIG:-}" "$config_home/opencode/opencode.jsonc" "$config_home/opencode/opencode.json"; do
    if [[ -n "$existing" && -f "$existing" ]]; then
        printf 'Existing OpenCode configuration detected: %s (preserved; launcher will reuse its provider/model)\n' "$existing"
        break
    fi
done
if [[ -f "$config_home/asanagi/config.json" ]]; then
    printf 'Saved Asanagi settings detected: %s (preserved)\n' "$config_home/asanagi/config.json"
fi
if [[ ! -f "$launcher" ]] || ! cmp -s -- "$launcher_stage" "$launcher"; then
    python3 -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$launcher_stage" "$launcher"
fi
printf 'Done. Run: "%s" serve\n' "$launcher"
printf 'The launcher reuses your existing OpenCode provider/model when configured and prompts once only if no authorized upstream is usable.\n'
