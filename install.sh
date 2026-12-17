#!/usr/bin/env bash
# Asanagi Code installer v0.3.5.
#
# Restores the original installation experience (menu + ARM64 musl OpenCode
# CLI + integrated local gateway) on top of the authorized-provider gateway.
# The legacy quota-bypass components (opencode2api/WARP/strip proxy/OpenRouter
# bridge) are NOT installed or revived: the integrated gateway is the loopback
# authorized gateway in front of a provider the user is entitled to use.
#
# Modes (explicit and persistent in ~/.config/asanagi/config.json):
#   original    ARM64 musl OpenCode CLI + musl runtime + integrated gateway
#   authorized  gateway + launcher only (bring your own OpenCode CLI)
#   update      reinstall respecting the saved mode, preserving everything
#   repair      reinstall launcher/bundle and repair invalid saved config
# Non-interactive: ASANAGI_INSTALL_MODE=<mode> or --mode <mode>. Without a
# TTY the installer never hangs: existing installs update, fresh ARM64
# Termux/PRoot installs default to original, everything else to authorized.
set -euo pipefail
umask 077
die() { printf '%s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

mode="${ASANAGI_INSTALL_MODE:-}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode) [[ $# -ge 2 ]] || die '--mode requires original|authorized|update|repair'; mode="$2"; shift 2 ;;
        --mode=*) mode="${1#--mode=}"; shift ;;
        --help|-h)
            say 'Usage: bash install.sh [--mode original|authorized|update|repair]'
            say 'Interactive terminals get the Asanagi installation menu.'
            exit 0 ;;
        *) die "Unknown argument: $1 (try --help)" ;;
    esac
done
case "$mode" in ''|original|authorized|update|repair) ;; *) die "Invalid install mode: $mode" ;; esac

config_home="${XDG_CONFIG_HOME:-${HOME:-}/.config}"
asanagi_config="${ASANAGI_CONFIG:-$config_home/asanagi/config.json}"
dest="${ASANAGI_INSTALL_DIR:-}"
if [[ -z "$dest" ]]; then
    [[ -n "${HOME:-}" ]] || die 'HOME is not set; set ASANAGI_INSTALL_DIR to the install directory.'
    dest="$HOME/.local/bin"
fi
saved_mode=''
if [[ -f "$asanagi_config" ]] && command -v python3 >/dev/null; then
    saved_mode="$(python3 -c '
import json,sys
try:
    print(json.load(open(sys.argv[1])).get("install_mode",""))
except Exception:
    print("")
' "$asanagi_config" 2>/dev/null || true)"
fi
arch="${ASANAGI_ARCH:-$(uname -m 2>/dev/null || echo unknown)}"
env_kind="${ASANAGI_ENV:-}"
if [[ -z "$env_kind" ]]; then
    case "${PREFIX:-}" in *com.termux*) env_kind=termux ;; esac
    case "$(uname -r 2>/dev/null || true)" in *[Pp][Rr]oot*) env_kind=proot ;; esac
    if [[ -z "$env_kind" && "${HOME:-}" == /data/data/com.termux/* ]]; then env_kind=termux; fi
    env_kind="${env_kind:-linux}"
fi

if [[ -z "$mode" && ( -t 0 || "${ASANAGI_INSTALL_MENU:-}" == "1" ) ]]; then
    say ''
    say '  ✦  A S A N A G I   C O D E  ✦'
    say '  Installation menu'
    say '  1) Original Asanagi installation (ARM64 musl + integrated gateway)'
    say '  2) Authorized-provider gateway installation'
    say '  3) Update existing installation'
    say '  4) Repair existing installation'
    say '  5) Exit'
    printf '  Select [1-5]: '
    choice=''
    IFS= read -r choice || choice=''
    case "$choice" in
        1) mode=original ;;
        2) mode=authorized ;;
        3) mode=update ;;
        4) mode=repair ;;
        5|'') say 'Nothing installed.'; exit 0 ;;
        *) die "Invalid menu selection: $choice" ;;
    esac
fi
action=install
if [[ -z "$mode" ]]; then
    if [[ -f "$dest/asanagi-gateway.pyz" || -n "$saved_mode" ]]; then
        mode=update
        say 'Existing Asanagi installation detected; updating (preserving configuration).'
    elif [[ ( "$arch" == "aarch64" || "$arch" == "arm64" ) && ( "$env_kind" == "termux" || "$env_kind" == "proot" ) ]]; then
        mode=original
        say "ARM64 $env_kind detected; using the original integrated installation."
    else
        mode=authorized
        say 'Using the authorized-provider gateway installation.'
    fi
fi
effective_mode="$mode"
if [[ "$mode" == "update" || "$mode" == "repair" ]]; then
    action="$mode"
    effective_mode="${saved_mode:-authorized}"
    say "Mode: $action (saved installation mode: $effective_mode)"
else
    say "Mode: $mode"
fi

command -v python3 >/dev/null || die 'Python 3.10+ required. Termux: pkg install python. Ubuntu: apt install python3.'
python3 -c 'import sys, ssl, zipapp; sys.exit(sys.version_info < (3, 10))' || die 'Python 3.10+ with SSL and zipapp required.'
src=''
if [[ -f "${BASH_SOURCE[0]:-}" ]]; then
    src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fi
scratch=''
stage=''
launcher_stage=''
cli_scratch=''
trap '[[ -z "$scratch" ]] || rm -rf -- "$scratch"; [[ -z "$cli_scratch" ]] || rm -rf -- "$cli_scratch"; [[ -z "$stage" ]] || rm -f -- "$stage"; [[ -z "$launcher_stage" ]] || rm -f -- "$launcher_stage"' EXIT
if [[ -z "$src" || ! -f "$src/gateway/authorized/__main__.py" ]]; then
    command -v git >/dev/null || die 'Git required to fetch source; or run bash install.sh from a checkout.'
    ref="${ASANAGI_INSTALL_REF:-main}"
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && "$ref" != *".."* ]] || die 'ASANAGI_INSTALL_REF must be a branch or tag name.'
    scratch="$(mktemp -d)"
    git clone --quiet --depth 1 --branch "$ref" https://github.com/exvhoria/Asanagi-Code.git "$scratch/src" || die 'Could not fetch requested release branch.'
    src="$scratch/src"
fi
[[ -f "$src/gateway/authorized/__main__.py" ]] || die 'This revision does not contain the authorized gateway; nothing replaced.'
mkdir -p -- "$dest"

# --- Original mode: ARM64 musl OpenCode CLI + Alpine musl runtime ---------
# Historical implementation (pre-v0.3.0 install.sh, e.g. commit 4f9b63f and
# install-legacy-v2.0.sh): OpenCode v2.2.7 ARM64 musl tarball, Alpine musl
# loader + libstdc++/libgcc, patchelf interpreter/rpath, smoke test, promote
# with .last-good rollback. The CLI tarball had no pinned checksum historically
# (only the gateway engine did); ASANAGI_CLI_SHA256 pins one when provided,
# and the downloaded hash is always recorded.
cli_path=''
install_musl_cli() {
    if [[ "$arch" != "aarch64" && "$arch" != "arm64" ]]; then
        die "Original installation requires ARM64 (detected: $arch). Use --mode authorized on this device."
    fi
    local cli_version="${ASANAGI_CLI_VERSION:-2.2.7}"
    local cli_url="${ASANAGI_CLI_URL:-https://github.com/sst/opencode/releases/download/v${cli_version}/opencode-linux-arm64-musl.tar.gz}"
    local cli_dir="${ASANAGI_CLI_DIR:-$HOME/.local/share/asanagi/cli}"
    local bin="$cli_dir/opencode"
    cli_path="$bin"
    local runtime="${ASANAGI_MUSL_RUNTIME_DIR:-}"
    if [[ -z "$runtime" ]]; then
        if [[ -n "${PREFIX:-}" ]]; then runtime="$PREFIX/lib"; else runtime="$HOME/.local/share/asanagi/musl"; fi
    fi
    local loader="$runtime/ld-musl-aarch64.so.1"
    mkdir -p -- "$cli_dir" "$runtime"
    # Musl runtime: bundled loader first (pinned hash), Alpine libs if absent.
    if [[ ! -x "$loader" ]]; then
        [[ -f "$src/vendor/ld-musl-aarch64.so.1" ]] || die 'Bundled musl loader missing from source; nothing replaced.'
        local loader_sha
        loader_sha="$(sha256sum "$src/vendor/ld-musl-aarch64.so.1" | awk '{print $1}')"
        [[ "$loader_sha" == "4723e4caefd84b40d4164d62762360d3e7ab0b968eae16ea4aa6781e6d59141e" ]] \
            || die 'Bundled musl loader checksum mismatch; nothing replaced.'
        install -m 755 "$src/vendor/ld-musl-aarch64.so.1" "$loader"
        say "Musl loader installed: $loader"
    else
        say "Musl loader already present: $loader"
    fi
    ln -sfn ld-musl-aarch64.so.1 "$runtime/libc.musl-aarch64.so.1" 2>/dev/null || true
    if [[ ! -e "$runtime/libstdc++.so.6" || ! -e "$runtime/libgcc_s.so.1" ]]; then
        if [[ "${ASANAGI_SKIP_ALPINE_LIBS:-}" == "1" ]]; then
            say 'Alpine libstdc++/libgcc not present; skipped by ASANAGI_SKIP_ALPINE_LIBS=1.'
        else
            say 'Installing Alpine libstdc++/libgcc runtime...'
            local alpine_base="${ASANAGI_ALPINE_BASE_URL:-https://dl-cdn.alpinelinux.org/alpine/latest-stable/main/aarch64}"
            cli_scratch="$(mktemp -d)"
            local index apk
            index="$(curl -fsSL --connect-timeout 15 --max-time 120 "$alpine_base/" 2>/dev/null || true)"
            for pkg in libstdc++ libgcc; do
                apk="$(printf '%s\n' "$index" | grep -oE "${pkg}-[0-9][^\"<]*\\.apk" | sort -uV | tail -1 || true)"
                [[ -n "$apk" ]] || die "Could not find Alpine $pkg package; existing CLI untouched."
                curl -fsSL --connect-timeout 20 --max-time 300 -o "$cli_scratch/$apk" "$alpine_base/$apk" \
                    || die "Alpine $pkg download failed; existing CLI untouched."
                tar -xzf "$cli_scratch/$apk" -C "$cli_scratch" 2>/dev/null || true
            done
            local stdc
            stdc="$(ls "$cli_scratch"/usr/lib/libstdc++.so.6.* 2>/dev/null | head -1 || true)"
            [[ -n "$stdc" && -e "$cli_scratch/usr/lib/libgcc_s.so.1" ]] \
                || die 'Alpine runtime extraction failed; existing CLI untouched.'
            install -m 755 "$stdc" "$runtime/$(basename "$stdc")"
            ln -sfn "$(basename "$stdc")" "$runtime/libstdc++.so.6"
            install -m 755 "$cli_scratch/usr/lib/libgcc_s.so.1" "$runtime/libgcc_s.so.1"
            say "Alpine C++ runtime installed: $runtime"
        fi
    fi
    # CLI: idempotent when the pinned version is already installed and works.
    if [[ -x "$bin" && -f "$cli_dir/VERSION" && "$(cat "$cli_dir/VERSION")" == "$cli_version" ]]; then
        if [[ "${ASANAGI_SKIP_CLI_SMOKE:-}" == "1" ]] || "$bin" --version >/dev/null 2>&1; then
            say "OpenCode CLI v$cli_version (ARM64 musl) already installed: $bin"
            return 0
        fi
        say 'Existing musl CLI failed its smoke test; reinstalling (backup kept).'
    fi
    [[ -n "$cli_scratch" ]] || cli_scratch="$(mktemp -d)"
    local tarball="$cli_scratch/cli.tar.gz"
    if [[ -n "${ASANAGI_CLI_TARBALL:-}" ]]; then
        [[ -f "$ASANAGI_CLI_TARBALL" ]] || die "ASANAGI_CLI_TARBALL not found: $ASANAGI_CLI_TARBALL"
        cp -- "$ASANAGI_CLI_TARBALL" "$tarball"
    else
        say "Downloading OpenCode CLI v$cli_version ARM64 musl..."
        curl -fL --retry 3 --connect-timeout 20 --max-time 1800 -o "$tarball" "$cli_url" \
            || die 'CLI download failed; existing CLI untouched.'
    fi
    local tarball_sha
    tarball_sha="$(sha256sum "$tarball" | awk '{print $1}')"
    if [[ -n "${ASANAGI_CLI_SHA256:-}" && "$tarball_sha" != "$ASANAGI_CLI_SHA256" ]]; then
        die "CLI tarball checksum mismatch (got $tarball_sha); existing CLI untouched."
    fi
    say "CLI tarball SHA256: $tarball_sha"
    mkdir -p -- "$cli_scratch/extract"
    tar -xzf "$tarball" -C "$cli_scratch/extract" || die 'CLI tarball extraction failed; existing CLI untouched.'
    local found=''
    for cand in "$cli_scratch/extract/package/bin/opencode" "$cli_scratch/extract/opencode" \
                "$cli_scratch/extract/bin/opencode"; do
        if [[ -f "$cand" ]]; then found="$cand"; break; fi
    done
    if [[ -z "$found" ]]; then
        found="$(find "$cli_scratch/extract" -type f -name opencode | head -1 || true)"
    fi
    [[ -n "$found" && -f "$found" ]] || die 'CLI tarball did not contain an opencode binary; existing CLI untouched.'
    local stage_bin="$cli_dir/.opencode.stage.$$"
    cp -- "$found" "$stage_bin"
    chmod 755 "$stage_bin"
    if [[ "$(head -c 4 "$stage_bin" 2>/dev/null || true)" == $'\x7fELF' ]]; then
        command -v patchelf >/dev/null \
            || { rm -f -- "$stage_bin"; die 'patchelf required for the musl CLI (Termux: pkg install patchelf; PRoot: apt install patchelf). Existing CLI untouched.'; }
        patchelf --set-interpreter "$loader" "$stage_bin" \
            || { rm -f -- "$stage_bin"; die 'patchelf failed; existing CLI untouched.'; }
        patchelf --set-rpath "$runtime" "$stage_bin" >/dev/null 2>&1 || true
    fi
    if [[ "${ASANAGI_SKIP_CLI_SMOKE:-}" != "1" ]] && ! "$stage_bin" --version >/dev/null 2>&1; then
        rm -f -- "$stage_bin"
        die 'New musl CLI failed its smoke test; existing CLI untouched.'
    fi
    if [[ -e "$bin" ]]; then
        cp -p -- "$bin" "$bin.last-good"
        say "Previous CLI backed up: $bin.last-good"
    fi
    mv -- "$stage_bin" "$bin"
    printf '%s\n' "$cli_version" > "$cli_dir/VERSION"
    printf '%s  %s\n' "$tarball_sha" "$(basename "$cli_url")" > "$cli_dir/SHA256"
    say "OpenCode CLI v$cli_version (ARM64 musl) installed: $bin"
}

if [[ "$effective_mode" == "original" ]]; then
    install_musl_cli
fi

# --- Authorized gateway bundle + launcher (all modes) ----------------------
target="$dest/asanagi-gateway.pyz"
[[ ! -L "$target" ]] || die 'Refusing to replace symlink at installation target.'
[[ ! -e "$target" || -f "$target" ]] || die 'Installation target is not a regular file.'
if [[ -f "$target" ]]; then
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
printf '  ✦ ASANAGI CODE installer v%s\n  ✔ Installing V%s (%s mode)\n  ✔ Patch for: %s\n' "$version" "$version" "$effective_mode" "$patch_summary"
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
if [[ ! -f "$launcher" ]] || ! cmp -s -- "$launcher_stage" "$launcher"; then
    python3 -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$launcher_stage" "$launcher"
fi

if [[ -f "$asanagi_config" ]]; then
    printf 'Saved Asanagi settings detected: %s (preserved)\n' "$asanagi_config"
fi
# Persist the explicit mode (non-secret) and, for original mode, the CLI path.
# Existing provider/model/key-reference fields are preserved.
python3 - "$asanagi_config" "$effective_mode" "$cli_path" <<'PY'
import json, os, sys, tempfile
path, mode, cli_path = sys.argv[1], sys.argv[2], sys.argv[3]
data = {}
if os.path.isfile(path):
    try:
        loaded = json.load(open(path, encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        print(f"Saved Asanagi config {path} is unreadable; leaving it untouched.")
        raise SystemExit(0)
data.setdefault("version", 1)
data["install_mode"] = mode
if cli_path:
    data["cli_path"] = cli_path
directory = os.path.dirname(path)
if directory:
    os.makedirs(directory, mode=0o700, exist_ok=True)
fd, stage = tempfile.mkstemp(dir=directory or ".", prefix=".asanagi-config.")
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
os.chmod(stage, 0o600)
os.replace(stage, path)
print(f"Installation mode saved: {mode} ({path})")
PY

# Original mode: merge the integrated-gateway provider into OpenCode config
# only when absent/compatible, with backup, never deleting other providers.
if [[ "$effective_mode" == "original" ]]; then
    python3 - "$config_home" "$asanagi_config" <<'PY'
import json, os, shutil, sys
config_home, saved_path = sys.argv[1], sys.argv[2]
path = os.environ.get("OPENCODE_CONFIG") or os.path.join(
    config_home, "opencode", "opencode.jsonc")
saved = {}
try:
    saved = json.load(open(saved_path, encoding="utf-8"))
except Exception:
    pass
model = saved.get("model") if isinstance(saved.get("model"), str) else ""
data = {}
if os.path.isfile(path):
    try:
        loaded = json.load(open(path, encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        print(f"Existing OpenCode configuration detected: {path} (preserved; not rewritten)")
        raise SystemExit(0)
providers = data.get("providers") if isinstance(data.get("providers"), dict) else {}
if "asanagi" in providers:
    print(f"Existing OpenCode configuration detected: {path} (asanagi provider preserved)")
    raise SystemExit(0)
if not model:
    print("OpenCode provider config: no model configured yet. `asanagi serve` "
          "starts OpenCode without prompting. Use `asanagi serve --gateway` to set up an upstream.")
    raise SystemExit(0)
providers["asanagi"] = {
    "package": "@opencode/ai/providers/openai-compatible",
    "settings": {"baseURL": "http://127.0.0.1:8123/v1",
                 "apiKey": "{env:ASANAGI_CLIENT_GATEWAY_KEY}"},
    "models": {model: {}},
}
data["providers"] = providers
os.makedirs(os.path.dirname(path), exist_ok=True)
if os.path.isfile(path):
    backup = path + ".bak-asanagi"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
        print(f"OpenCode config backed up: {backup}")
with open(path, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
print(f"OpenCode provider 'asanagi' configured for the integrated gateway: {path}")
PY
fi

printf 'Existing OpenCode profiles and credentials were preserved.\n'
for existing in "${OPENCODE_CONFIG:-}" "$config_home/opencode/opencode.jsonc" "$config_home/opencode/opencode.json"; do
    if [[ -n "$existing" && -f "$existing" ]]; then
        printf 'Existing OpenCode configuration detected: %s (preserved; launcher reuses its provider/model)\n' "$existing"
        break
    fi
done
if [[ "$action" == "repair" ]]; then
    say 'Running repair diagnosis...'
    "$launcher" repair || die 'Repair reported a problem; see the diagnosis above.'
fi
printf 'Done. Run: "%s" serve\n' "$launcher"
if [[ "$effective_mode" == "original" ]]; then
    printf 'Integrated gateway supervisor: "%s" gateway start|status|stop\n' "$launcher"
    printf 'Pipeline: OpenCode -> Asanagi local gateway 127.0.0.1:8123 -> authorized upstream. Legacy 8085/8125 are not used.\n'
fi
printf 'Serve uses a ready upstream or starts OpenCode directly without setup prompts. Use serve --gateway for interactive setup.\n'
