#!/data/data/com.termux/files/usr/bin/bash
# sync-models.sh — publish only the models the gateway can actually route.
# The hard-coded provider list goes stale whenever upstream retires a free
# model (e.g. longcat-2.5-free), which makes the CLI show a model that the
# gateway rejects. Rebuild the asanagi provider model map from /v1/models.
set -u
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${TERMUX_HOME:-/data/data/com.termux/files/home}"
GW="$HOME_DIR/.opencode-proxy"
GW_CFG="$GW/config.json"
KEY=$(jq -r '.server_keys[0] // "local-test-key"' "$GW_CFG" 2>/dev/null || echo local-test-key)
API="${ASANAGI_GATEWAY_URL:-http://127.0.0.1:8123}"

ID_list=$(curl -fsS --max-time 6 -H "Authorization: Bearer $KEY" "$API/v1/models" 2>/dev/null \
    | jq -r '.data[].id' 2>/dev/null | sed '/^$/d' | sort -u)
[ -n "$ID_list" ] || { printf 'sync-models: gateway /v1/models unavailable\n' >&2; exit 1; }

CFG=""
for c in "$HOME_DIR/.config/opencode/opencode.jsonc" "$HOME_DIR/.config/opencode/opencode.json"; do
    [ -f "$c" ] && CFG="$c" && break
done
[ -n "$CFG" ] || { printf 'sync-models: opencode config not found\n' >&2; exit 1; }

TS=$(date +%Y%m%d%H%M%S)
cp -p "$CFG" "$CFG.bak-models-$TS" 2>/dev/null || cp "$CFG" "$CFG.bak-models-$TS"

MODEL_IDS="$ID_list" python3 - "$CFG" <<'PY'
import json, os, sys
path = sys.argv[1]
src = open(path).read()
# Strip // comments outside strings so JSONC configs parse.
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
        out.append(c); i += 1
    elif c == '/' and i + 1 < n and src[i+1] == '/':
        while i < n and src[i] != '\n':
            i += 1
    else:
        out.append(c); i += 1
cfg = json.loads(''.join(out))
ids = [x for x in os.environ.get('MODEL_IDS', '').splitlines() if x]
providers = cfg.setdefault('providers', {})
an = providers.setdefault('asanagi', {})
old = an.get('models', {})
new = {}
for mid in ids:
    entry = old.get(mid, {})
    if not isinstance(entry, dict):
        entry = {}
    friendly = {
        'deepseek-v4.1-flash-free': '[Asanagi] DeepSeek V4.1 Flash',
        'nemotron-3.5-lightning-free': '[Asanagi] Nemotron 3.5 Lightning',
        'nemotron-3.5-super-vl-free': '[Asanagi] Nemotron 3.5 Super VL',
        'flint-v1.1-free': '[Asanagi] Flint v1.1',
        'big-pickle': '[Asanagi] Big Pickle',
        'iceman-free': '[Asanagi] Iceman',
        'mimo-v2.6-flash-free': '[Asanagi] MiMo v2.6 Flash',
        'muse-ember-1.1-free': '[Asanagi] Muse Ember 1.1',
        'hy4-flash-free': '[Asanagi] HY4 Flash',
        'subq-savant-1.4-free': '[Asanagi] SubQ Savant 1.4',
    }
    entry['name'] = friendly.get(mid, '[Asanagi] ' + mid)
    new[mid] = entry
an['models'] = new
tmp = path + '.tmp'
with open(tmp, 'w') as f:
    json.dump(cfg, f, indent=2)
    f.write('\n')
import os
os.replace(tmp, path)
print('synced %d models' % len(ids))
PY
