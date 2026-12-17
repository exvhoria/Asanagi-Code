# ✦ Asanagi Code

**Unlimited free-tier AI coding agent for Termux/Android** — an OpenCode v2.2.7 rebrand with a self-hosted gateway, WARP egress pool, and automatic session re-minting.

> Stress test result: **55.6M tokens / ~52 AI runs (including 3 concurrent sessions) — zero permanent quota failures.** Full report: [`docs/STRESS-TEST-REPORT.md`](docs/STRESS-TEST-REPORT.md)

[![VirusTotal](https://img.shields.io/badge/VirusTotal-0%20detections-brightgreen)](SECURITY.md)

> **Security:** every published artifact — installer, launcher, gateway engine, watchdogs, and the 114 MB upstream CLI tarball — was scanned on VirusTotal (2026-11-19) with **0 malicious / 0 suspicious detections**. SHA-256 checksums and report links: [`SECURITY.md`](SECURITY.md).

---

## One-Shot Install

Run inside **Termux** (normal user, not root):

```bash
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
```

The installer automatically: installs dependencies (python, jq, util-linux, patchelf) and the Alpine musl/C++ runtime → downloads the static gateway engine → installs launcher + watchdog + gateway config → writes the OpenCode provider config (with a backup of any existing one) → downloads OpenCode CLI v2.2.7 musl (253 MB) → patches it for the musl loader → starts the watchdog-supervised gateway.

Then just run: **`asanagi`**

### Launcher methods

`asanagi` is one unified launcher for native Termux and PRoot (installed as
`asanagi` and `opencode-asanagi`). An interactive launch asks which connection
method to use; pressing Enter picks the default Gateway:

| Choice | Method | Egress |
|---|---|---|
| `1` (default) | Gateway | WARP IPv6 pool + Tor/custom proxy fallback (`:8123`) |
| `2` | Gateway · Tor only | Tor SOCKS5 `127.0.0.1:9050` only |
| `3` | Gateway · Direct only | no WARP, no proxy |
| `4` | Gateway · Custom proxy | only custom entries in `proxies[]` (besides `direct`/Tor) |
| `5` | Dual Gateway | Gateway + OpenRouter bridge (`:8085`) |
| `6` | Direct | no gateway (`opencode.json`) |
| `q` | Quit | |

Every interactive terminal launch shows the menu, including `asanagi serve`
and `asanagi run`. Non-interactive/scripted calls (piped stdin or no TTY) and
static/info subcommands (`--version`, `--help`, `doctor`, ...) skip the menu
and use Gateway by default. Scripts can pick a method with
`asanagi --method gateway|tor|direct|custom|dual|off` (or `ASANAGI_MODE`);
legacy `-1` (Gateway), `-2` (Dual) and `-0`/`--direct` (no gateway) still work.
The desired egress method is stored in `~/.opencode-proxy/egress-method`;
`gateway-launch.sh` writes runtime configs (`config.method-tor.json`,
`config.method-direct.json`, `config.method-custom.json`) without touching
`config.json`, restarts the engine when the method changes, and records the
running method in `~/.opencode-proxy/egress-method.active`. Tor is started for
the Tor-only method and for Auto when the Tor fallback feature is enabled.

### Control WebUI + quota recovery

Start `serve` with a local control panel:

```bash
asanagi serve --webui              # panel on 127.0.0.1:8126
asanagi serve --webui=8127         # custom panel port
asanagi webui                      # standalone panel (Ctrl-C to stop)
```

The panel binds to loopback. **Gateway activation** compares the saved route,
WARP pool and Tor fallback with the running gateway's launch configuration.
Check its PID and start time to see whether the gateway changed. The page polls
automatically. A gateway restart can interrupt requests, so saving these settings
leaves the gateway running. Restarting OpenCode or the panel can reuse it.

- **Pending** means the running gateway differs from the saved preference.
  Apply it at the next planned gateway restart.
- **Auto only** means an explicit route takes precedence. **Overridden** identifies
  a runtime override. **Unverified** means available evidence is insufficient,
  for example if a generated config was rewritten after launch.
- Session header removal applies to new requests. The recovery guard checks its
  engine, rotation, resume, tool approval and Tor preferences on its next tick.
  The guard may restart the gateway during quota recovery if rotation is enabled.
- Diagnostics settings apply immediately. Traffic and session statistics are
  computed locally. Manual exit rotation is available in Tor mode.

With `serve --webui`, Ctrl+C requests shutdown once and waits for OpenCode to
finish cleanup. A separately running panel stays online. Pending tool processes
can still take time to exit. The engine admin UI uses `127.0.0.1:8124`.

### Optional: test inside PRoot

Asanagi Code is designed to run **natively in Termux without PRoot**. PRoot mode exists for testing and installs the CLI only — it reuses the gateway running in Termux and **never replaces the distro's original `opencode`**:

```bash
proot-distro login ubuntu
bash "/storage/emulated/0/Asanagi Code/install.sh"
```

The same unified launcher is installed as **`asanagi`** (and `opencode-asanagi`). It treats the gateway on `127.0.0.1:8123` as shared with Termux, can start or repair it automatically via `gateway-launch.sh`, and method choices made from PRoot apply to that Termux gateway. For the full installation, use native Termux.

Native Termux is the supported mode. PRoot remains available as an optional, best-effort alternative: its launcher changes to a real home directory before `asanagi serve`, but the `compare_paths2` abort comes from PRoot 5.1.107.101's own path canonicalizer, not from Asanagi/OpenCode, so it cannot be fully fixed here. If you need stability, run natively. Android group-ID warnings are registered automatically during a PRoot install; for an already-installed distro, run `bash scripts/fix-proot-groups.sh` once in Termux and restart the PRoot session.

In native Termux mode the installer also starts `gateway-supervisor.py` (via `supervisor-keeper.sh`) and `dns-healer.sh`. The healer watches `/healthz` and automatically applies a clean gateway restart if a watchdog restart leaves a stale DNS resolver.

### Authoritative gateway launch

Every start, stop and recovery path now uses `~/.opencode-proxy/gateway-launch.sh`.
It checks that a readable `/etc/resolv.conf` (or the Termux resolver, made
readable without changing its contents) exists before starting Go, so the pure
Go resolver cannot fall back to `[::1]:53`. It starts one detached gateway
(`setsid`), tracks the exact PID, checks port 8123 ownership, is idempotent, and
never edits `config.json` (method profiles are generated as runtime
`config.method-*.json` copies). It also switches egress methods when the desired
method in `egress-method` differs from `egress-method.active`.
`repair-gateway.sh`, `watchdog.sh`, `opencode-proxy`, `start-native.sh`,
`start-gateway-auto.sh` and `stop-native.sh` all delegate to it.

Calling `asanagi` now runs a preflight for you: it starts any missing watchdog/keeper/healer, tests `/healthz`, applies `repair-gateway.sh` automatically when the gateway is down or degraded, and refreshes the provider's model list from the gateway's live catalog (`scripts/sync-models.sh`) so retired models are never offered. You should not need to run any repair script by hand. PRoot mode additionally applies the Android group-ID fix at launch.

### Automatic SQLite DB self-heal
`asanagi` checks `~/.local/share/opencode/opencode.db` before starting the CLI.
If the file is zero-byte or malformed, it is moved aside to
`opencode.db.corrupted.<timestamp>` (stale `-wal`/`-shm` files are removed) and
OpenCode creates a fresh database; a healthy or busy/locked database is left
untouched. `asanagi doctor` reports the DB status, session count, and any
sessions whose latest message ended on a terminal `Free usage limit` error.
Those sessions are **never deleted automatically** — clean them only on
request:

```sh
asanagi repair-db                 # full PRAGMA quick_check(1); resets if corrupt
asanagi repair-db --purge-stuck   # backup first, then remove terminal quota-error sessions
```

`--purge-stuck` writes a full backup next to the DB
(`opencode.db.bak-quota.<timestamp>`) before deleting anything, and only
matches sessions whose newest user/assistant message is an actual JSON quota
error (`provider.quota` / `Free usage limit`), supporting both the V2
(`session_v2` / `session_message` / `session_part`) and legacy v1 schemas.

#### Updates audited from `opencode-termux-unlimited`
We track [`leangtg123-art/opencode-termux-unlimited`](https://github.com/leangtg123-art/opencode-termux-unlimited) for applicable fixes while keeping Asanagi's quota-bypass gateway intact:
- **Already present (verified)**: gateway engine v1.5.2 with SHA-256 verification, WARP IPv6 egress with `proxy_fallback` (our pool of 32 and retry count 12 are stronger than the reference defaults), anchored PID lifecycle (no broad `pkill -f opencode2api`), SSL certificate environment wiring, and the Tor SOCKS5h fallback.
- **Adopted**: the SQLite DB self-heal and opt-in terminal quota-session cleanup (adapted from v2.0.5/v2.0.6, described above).
- **Not applied**: its `opencode-context-guard.js` targets OpenCode v1.19.5's glibc plugin API; Asanagi runs OpenCode v2.2.7 (musl), whose plugin loader requires a `{ id, setup/effect }` definition and has no v1 `chat.params` / `experimental.*` hooks. Its v1 `compaction.prune` key is not part of V2's schema, and its example `compaction.auto: false` was intentionally not copied — V2 keeps upstream auto-compaction defaults and Asanagi's stronger WARP/retry tuning.

### Tor + custom proxy fallback (openhop method)

When the WARP IPv6 pool is exhausted (every exit cooling after 429), the engine
falls back to the proxies explicitly enabled in `~/.opencode-proxy/config.json`.
`gateway-launch.sh` manages Tor automatically through `gateway/tor-manager.sh`:
it starts Tor SOCKS5 on `127.0.0.1:9050` with control-port cookie auth, adds
`socks5h://127.0.0.1:9050` to `proxies` right after `direct`, and enables
`warp.proxy_fallback: true`. Requests then follow:
`WARP pool -> direct -> Tor SOCKS5 -> custom proxies`.

Manage the fallback manually:

```bash
bash ~/.opencode-proxy/tor-manager.sh status
bash ~/.opencode-proxy/tor-manager.sh health
bash ~/.opencode-proxy/tor-manager.sh newnym   # fresh Tor exit circuit
bash ~/.opencode-proxy/tor-manager.sh stop
```

Custom HTTP/HTTPS/SOCKS5/SOCKS5H proxies can be appended to `proxies` (or listed
in `proxyfile`). They are tried when WARP and earlier fallback entries are rate
limited. If you run behind a phone-level WARP VPN, the existing direct-only
runtime config is still used.

### Claude Code via local gateway

Connect the locally installed Claude Code CLI to the running Asanagi gateway:

```bash
bash scripts/connect-claude-code.sh
claude -p 'Reply with only: OK'
```

The script merges the gateway key into `${CLAUDE_CONFIG_DIR:-/root/.claude}/settings.json`, sets onboarding in `~/.claude.json`, preserves existing hooks/statusLine/theme, and backs up both files before writing. It never prints the key and is safe to re-run; `--check` verifies gateway health and current settings without changing anything.

---

## Security & VirusTotal

All published artifacts were scanned on VirusTotal on **2026-11-19** — **0 malicious / 0 suspicious** detections:

| Artifact | Detections | Report |
|---|---|---|
| `install.sh` | 0 / 61 | [VirusTotal](https://www.virustotal.com/gui/file/7c42ec82fa25a7ca26563e77866314c9b0fd4c85c3af4097ea97a27c11815d20) |
| `asanagi-launcher` | 0 / 60 | [VirusTotal](https://www.virustotal.com/gui/file/d67230060b16f5e784ef5e1415f32eea30dd06ce0a3d4c721acf234e5fbd8f94) |
| `gateway/opencode-proxy` | 0 / 61 | [VirusTotal](https://www.virustotal.com/gui/file/7c2a0782652c71e482cc759cef12f51948723b1af73e0a3e90d741ec0d94a87d) |
| `gateway/watchdog.sh` + `watchdog2.sh` | 0 / 61 · 0 / 56 | [Watchdog 1](https://www.virustotal.com/gui/file/530e2da0d6156cdea9976d128aca03ddf0cdf65669789376dafc3ed056516734) · [Watchdog 2](https://www.virustotal.com/gui/file/2df4fd4549bd1460a6fc265b053fcc997bb87ab499f13d4619d72d4aa72626dc) |
| Gateway engine (`engine-v2`, upstream v1.5.2) | 0 / 62 (previous build) | [VirusTotal](https://www.virustotal.com/gui/file/d90794775b20abb6c193e1d1f1ebb1f1178855568714753cef57064568eca1e2) |
| OpenCode CLI v2.2.7 tarball (upstream `sst/opencode`) | 0 / 61 | [VirusTotal](https://www.virustotal.com/gui/file/a03405f94ae02db7acb0870cf32030bab86460dc7faf524780e9cae305526b96) |

SHA-256 checksums, download sources, and verification steps: [`SECURITY.md`](SECURITY.md).

---

## Architecture

```
┌──────────────┐     ┌─────────────────────┐     ┌──────────────────┐
│  TUI/CLI     │────▶│  Gateway (:8123)    │────▶│  opencode.ai zen │
│  (Asanagi)   │     │  opencode2api +     │     │  free tier       │
└──────────────┘     │  WARP IPv6 pool +   │     └──────────────────┘
                     │  Tor/custom proxy   │
                     │  fallback + session │
                     │  re-mint            │
                     └─────────────────────┘
                     ┌─────────────────────┐
                     │  Watchdog           │  healthz down → restart ~80s
                     │  (auto-heal +       │  429 storm → clean state + restart
                     │  429-storm healing) │
                     └─────────────────────┘
```

### Why is it unlimited?
The opencode.ai free tier meters usage **per session id + egress**. This gateway:
1. **Re-mints the session** automatically on 429 (fresh quota bucket) — engine built from [opencode2api PR #175](https://github.com/jasonxu114514/opencode2api/pull/175).
2. **Rotates WARP egress** (Cloudflare WARP IPv6 pool of 32 exits, 16 preloaded; works even when the phone's WARP VPN app is on).
3. **Falls back to Tor/custom proxies** and can rotate/probe fresh exits through the optional recovery engines.
4. **Auto-heals accumulated state** and clears client free-limit lockout rows without deleting chats.

## Repository Layout

| Path | Purpose |
|---|---|
| `install.sh` | One-shot installer (native Termux; PRoot test mode) |
| `asanagi-launcher` | Unified launcher for Termux & PRoot (method menu, gateway auto-start, banner, farewell screen) |
| `gateway/gateway-launch.sh` | Authoritative gateway launcher (resolver, PID lock, egress method profiles) |
| `gateway/opencode-proxy` | Gateway CLI manager (start/stop/status/logs) |
| `gateway/watchdog.sh` | 24/7 supervisor (auto-restart + 429-storm healing) |
| `gateway/config.example.json` | Gateway config template (WARP + Tor/custom proxy fallback) |
| `gateway/tor-manager.sh` | Tor fallback lifecycle (install/start/stop/health/NEWNYM) |
| `gateway/quota_guard.py` | Quota recovery engine (wall detection, rotation, probe, lockout clearing, resume) |
| `gateway/asanagi-webui.py` | Loopback control panel (`serve --webui` / `asanagi webui`) |
| `gateway/opencode.example.jsonc` | OpenCode provider config (10 free models) |
| `lattice/` | **Lattice** — standalone API service (same engine, separate install — for users without Asanagi Code) |
| `discord-bot/` | Multipurpose Discord bot (NodeJS, 21+ commands, 223 passing tests) — built entirely by the AI through the gateway as a stress test |
| `docs/STRESS-TEST-REPORT.md` | Full stress test + production hardening report |
| `SECURITY.md` | VirusTotal reports, SHA-256 checksums, verification steps |

## Validated Free Models

`big-pickle` · `deepseek-v4.1-flash-free` · `flint-v1.1-free` · `hy4-flash-free` · `iceman-free` · `mimo-v2.6-flash-free` · `muse-ember-1.1-free` · `nemotron-3.5-lightning-free` · `nemotron-3.5-super-vl-free` · `subq-savant-1.4-free` (10 free-tier models)

### Reasoning effort (upstream parity)

The `asanagi` provider sets `canonical: "opencode"`, so OpenCode inherits the
exact upstream catalog metadata (variants, limits, compatibility) for matching
model IDs. This is why DeepSeek exposes the full ladder — not just `high`:

| Model | Variants |
|---|---|
| `deepseek-v4.1-flash-free` | `low` · `high` · `max` |
| `nemotron-3.5-super-vl-free` | `none` · `minimal` · `low` · `medium` · `high` · `xhigh` |
| `hy4-flash-free` | `none` · `high` |
| `big-pickle`, `iceman-free`, `mimo-v2.6-flash-free`, `nemotron-3.5-lightning-free` | no variants |
| `flint-v1.1-free`, `muse-ember-1.1-free`, `subq-savant-1.4-free` | inherit upstream metadata via `canonical: "opencode"` |

Select one with `#variant`, for example:

```bash
opencode run --model asanagi/deepseek-v4.1-flash-free#max "Review this migration"
```

## Manual Emergency Recovery

```sh
bash ~/.opencode-proxy/gateway-launch.sh stop   # stops only the gateway's exact PID
bash ~/.opencode-proxy/gateway-launch.sh start  # resolver check + health wait
```

## Engine Build Notes

The engine **must** be a static build (`CGO_ENABLED=0`) to run on both Termux and proot — dynamic glibc builds fail with `not found` inside Termux. The `engine-v2` asset is now the official upstream **v1.5.2** release (arm64): it keeps the free-tier identity fixes and adds WARP proxy fallback, stream resume, and the v1.5 availability/probe logic. Older v1.4.x builds reject the tuned config with `json: unknown field "proxy_fallback"` and are prone to stale `[::1]:53` resolver state — re-running the installer used to downgrade the engine and reintroduce both errors.

The previous build (`engine-v1`) was based on an older upstream and lacked the v1.4.5–v1.4.7 identity fixes — this was the root cause of "unlimited fails when actually used from the TUI" (verified: tool-call requests got 429 on the old build while v1.4.8 passed identical requests).

See *Production Hardening* in the report for troubleshooting details (ghost daemons, state burn, port conflicts).

## Credits

- [OpenCode](https://github.com/sst/opencode) — CLI/TUI
- [opencode2api](https://github.com/jasonxu114514/opencode2api) — gateway engine
- [opencode-termux-unlimited](https://github.com/leangtg123-art/opencode-termux-unlimited) — original setup inspiration
