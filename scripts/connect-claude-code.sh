#!/usr/bin/env bash
set -euo pipefail

GATEWAY_CONFIG="${ASANAGI_GATEWAY_CONFIG:-/data/data/com.termux/files/home/.opencode-proxy/config.json}"
GATEWAY_URL="http://127.0.0.1:8123"
HEALTH_URL="${GATEWAY_URL}/healthz"
CLAUDE_DIR="${CLAUDE_CONFIG_DIR:-${HOME:-/root}/.claude}"
SETTINGS_FILE="${CLAUDE_DIR}/settings.json"
ONBOARDING_FILE="${HOME:-/root}/.claude.json"
MODEL="deepseek-v4.1-flash-free"

CHECK_ONLY=0

usage() {
  echo "Penggunaan: $0 [--check]"
}

if (( $# > 1 )); then
  usage >&2
  exit 2
fi

case "${1:-}" in
  "") ;;
  --check) CHECK_ONLY=1 ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

gateway_ready() {
  local body
  body="$(curl -fsS --noproxy '*' --max-time 5 "$HEALTH_URL" 2>/dev/null)" || return 1
  printf '%s' "$body" | python3 -c '
import json
import sys

raw = sys.stdin.read()
try:
    data = json.loads(raw)
except Exception:
    raise SystemExit(0 if raw.strip().lower() == "ready" else 1)

if not isinstance(data, dict):
    raise SystemExit(1)
if "ready" in data:
    ready = data.get("ready") is True
else:
    ready = str(data.get("status", "")).lower() == "ready"
raise SystemExit(0 if ready else 1)
' 2>/dev/null
}

read_gateway_key() {
  if [[ ! -r "$GATEWAY_CONFIG" ]]; then
    return 1
  fi
  python3 - "$GATEWAY_CONFIG" <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        config = json.load(fh)
except Exception:
    raise SystemExit(1)

raw = config.get("server_keys") if isinstance(config, dict) else None
candidates = []
if isinstance(raw, list):
    candidates = [value for value in raw if isinstance(value, str)]
elif isinstance(raw, dict):
    candidates = [value for value in raw.values() if isinstance(value, str)]
    candidates += [name for name in raw.keys() if isinstance(name, str)]
elif isinstance(raw, str):
    candidates = [raw]

for candidate in candidates:
    if candidate.startswith("sk-"):
        sys.stdout.write(candidate)
        raise SystemExit(0)

raise SystemExit(1)
PY
}

mask_key() {
  local key="$1"
  printf 'sk-****%s' "${key: -4}"
}

rollback() {
  local target="$1"
  local backup="$2"
  if [[ -n "$backup" && -f "$backup" ]]; then
    cp -p -- "$backup" "$target"
    echo "Dipulihkan dari cadangan: $backup" >&2
  else
    rm -f -- "$target"
  fi
}

write_json_file() {
  local kind="$1"
  local target="$2"
  local dir backup="" tmp rc=0

  dir="$(dirname -- "$target")"
  mkdir -p -- "$dir" || {
    echo "Gagal: tidak dapat membuat direktori $dir" >&2
    exit 1
  }

  if [[ -e "$target" ]]; then
    backup="${target}.bak-$(date +%Y%m%d%H%M%S)"
    if [[ -e "$backup" ]]; then
      backup="${backup}-$$"
    fi
    if ! cp -p -- "$target" "$backup"; then
      echo "Gagal: tidak dapat membuat cadangan $backup" >&2
      exit 1
    fi
    echo "Cadangan: $backup"
  fi

  if ! tmp="$(mktemp "${target}.tmp.XXXXXX")"; then
    echo "Gagal: tidak dapat membuat file sementara di $dir" >&2
    exit 1
  fi

  if ! ASANAGI_GATEWAY_KEY="$KEY" python3 - "$kind" "$target" "$tmp" <<'PY'
import json
import os
import sys

kind, source, destination = sys.argv[1], sys.argv[2], sys.argv[3]

data = {}
if os.path.exists(source):
    try:
        with open(source, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        raise SystemExit(1)

if not isinstance(data, dict):
    raise SystemExit(1)

if kind == "settings":
    key = os.environ.get("ASANAGI_GATEWAY_KEY", "")
    if not key:
        raise SystemExit(1)
    env = data.get("env")
    if env is None:
        env = {}
    if not isinstance(env, dict):
        raise SystemExit(1)
    env.update({
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8123",
        "ANTHROPIC_AUTH_TOKEN": key,
        "ANTHROPIC_MODEL": "deepseek-v4.1-flash-free",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4.1-flash-free",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-v4.1-flash-free",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-v4.1-flash-free",
        "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-v4.1-flash-free",
        "CLAUDE_CODE_EFFORT_LEVEL": "max",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432",
    })
    data["env"] = env
elif kind == "onboarding":
    data["hasCompletedOnboarding"] = True
else:
    raise SystemExit(1)

with open(destination, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY
  then
    rc=1
  fi

  if (( rc != 0 )); then
    rm -f -- "$tmp"
    rollback "$target" "$backup"
    echo "Gagal: penulisan $target gagal; perubahan dibatalkan." >&2
    exit 1
  fi

  if ! python3 -c 'import json, sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$tmp" 2>/dev/null; then
    rm -f -- "$tmp"
    rollback "$target" "$backup"
    echo "Gagal: hasil $target bukan JSON valid; perubahan dibatalkan." >&2
    exit 1
  fi

  if ! chmod 600 -- "$tmp"; then
    rm -f -- "$tmp"
    rollback "$target" "$backup"
    echo "Gagal: tidak dapat mengatur mode 600 pada $target; perubahan dibatalkan." >&2
    exit 1
  fi

  if ! mv -f -- "$tmp" "$target"; then
    rm -f -- "$tmp"
    rollback "$target" "$backup"
    echo "Gagal: tidak dapat mengganti $target; perubahan dibatalkan." >&2
    exit 1
  fi

  echo "Ditulis: $target"
}

check_state() {
  local report settings_ok=0 onboarding_ok=0

  if ! report="$(ASANAGI_GATEWAY_KEY="$KEY" python3 - "$SETTINGS_FILE" "$ONBOARDING_FILE" <<'PY'
import json
import os
import sys

settings_path, onboarding_path = sys.argv[1], sys.argv[2]
key = os.environ["ASANAGI_GATEWAY_KEY"]
expected = {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8123",
    "ANTHROPIC_AUTH_TOKEN": key,
    "ANTHROPIC_MODEL": "deepseek-v4.1-flash-free",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4.1-flash-free",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-v4.1-flash-free",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-v4.1-flash-free",
    "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-v4.1-flash-free",
    "CLAUDE_CODE_EFFORT_LEVEL": "max",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432",
}

def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except FileNotFoundError:
        return None, "missing"
    except Exception:
        return None, "invalid"

data, error = load(settings_path)
if error == "missing":
    print("settings_missing")
elif error == "invalid" or not isinstance(data, dict):
    print("settings_invalid")
else:
    env = data.get("env")
    if not isinstance(env, dict):
        env = {}
    problems = []
    for name, value in expected.items():
        if name not in env:
            problems.append("missing:" + name)
        elif env[name] != value:
            problems.append("wrong:" + name)
    if problems:
        print("settings_mismatch")
        print("\n".join(problems))
    else:
        print("settings_ok")

onboarding, error = load(onboarding_path)
if error == "missing":
    print("onboarding_missing")
elif error == "invalid":
    print("onboarding_invalid")
elif isinstance(onboarding, dict) and onboarding.get("hasCompletedOnboarding") is True:
    print("onboarding_ok")
else:
    print("onboarding_wrong")
PY
  )"; then
    echo "Gagal: tidak dapat membaca pengaturan Claude Code." >&2
    return 1
  fi

  while IFS= read -r line; do
    case "$line" in
      settings_ok)
        echo "Pengaturan: sesuai."
        settings_ok=1
        ;;
      settings_missing)
        echo "Pengaturan: file tidak ditemukan ($SETTINGS_FILE)."
        ;;
      settings_invalid)
        echo "Pengaturan: JSON tidak valid ($SETTINGS_FILE)."
        ;;
      settings_mismatch)
        echo "Pengaturan: belum sesuai:"
        ;;
      missing:*)
        echo "  - ${line#missing:} belum diatur"
        ;;
      wrong:*)
        echo "  - ${line#wrong:} nilainya berbeda"
        ;;
      onboarding_ok)
        echo "Onboarding: sudah selesai."
        onboarding_ok=1
        ;;
      onboarding_missing)
        echo "Onboarding: file tidak ditemukan ($ONBOARDING_FILE)."
        ;;
      onboarding_invalid)
        echo "Onboarding: JSON tidak valid ($ONBOARDING_FILE)."
        ;;
      onboarding_wrong)
        echo "Onboarding: hasCompletedOnboarding belum true."
        ;;
    esac
  done <<< "$report"

  (( settings_ok == 1 && onboarding_ok == 1 ))
}

gateway_ok=0
if gateway_ready; then
  echo "Gateway: siap ($HEALTH_URL)."
  gateway_ok=1
else
  echo "Gagal: gateway belum siap di $HEALTH_URL (healthz tidak melaporkan ready)." >&2
fi

if (( CHECK_ONLY == 0 && gateway_ok != 1 )); then
  echo "Gagal: pengaturan tidak ditulis karena gateway belum siap." >&2
  exit 1
fi

if [[ ! -r "$GATEWAY_CONFIG" ]]; then
  echo "Gagal: konfigurasi gateway tidak ditemukan atau tidak terbaca: $GATEWAY_CONFIG" >&2
  exit 1
fi

if ! KEY="$(read_gateway_key)"; then
  echo "Gagal: tidak ditemukan kunci 'sk-' di .server_keys ($GATEWAY_CONFIG)." >&2
  exit 1
fi

if [[ ! "$KEY" =~ ^sk- ]] || (( ${#KEY} < 8 )); then
  echo "Gagal: kunci gateway tidak valid." >&2
  exit 1
fi

echo "Kunci gateway: $(mask_key "$KEY")"

if (( CHECK_ONLY == 1 )); then
  echo "Mode periksa: tidak ada perubahan."
  state_ok=0
  if check_state; then
    state_ok=1
  fi
  if (( gateway_ok == 1 && state_ok == 1 )); then
    exit 0
  fi
  exit 1
fi

write_json_file settings "$SETTINGS_FILE"
write_json_file onboarding "$ONBOARDING_FILE"

echo "Selesai: Claude Code terhubung ke gateway lokal."
echo "Uji dengan: claude -p 'Reply with only: OK'"
