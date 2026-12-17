# Changelog

All notable changes to **Asanagi Code** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [0.3.5] - 2026-12-17

- `asanagi serve` no longer asks for a provider URL, model, key, or provider
  selection. It uses a ready authorized upstream or starts OpenCode directly
  with the existing OpenCode configuration. Use `asanagi serve --gateway`
  to require the Asanagi gateway and run interactive provider setup.

## [0.3.4] - 2026-12-17

### Fixed
- **Old-chat limits are now distinguishable and survivable**: the gateway
  request-body limit rises from 8 MiB to 32 MiB by default and is
  configurable via `ASANAGI_MAX_BODY_BYTES` (1-64 MiB). Over-limit requests
  get a clear local OpenAI-style 413 (`request_body_too_large`,
  `X-Asanagi-Error-Class: body-limit`) naming size, limit, and the remedy;
  history is never truncated and nothing is sent upstream.
- Upstream errors are relayed byte-for-byte with an added
  `X-Asanagi-Error-Class` header: `quota` (429, Retry-After preserved),
  `context-limit` (provider context-window errors), `body-limit`, or
  `upstream`. No request is ever replayed.
- `asanagi doctor` explains the three old-chat limits (provider quota vs
  model context window vs gateway body limit) and the compaction remedy.
- Commit `751801f` was investigated and deliberately NOT restored verbatim:
  it is the legacy tree right after the session-stripping egress proxy, i.e.
  the free-tier quota-evasion architecture. Its legitimate stability
  experience (installer menu, musl CLI, supervisor, discovery, repair) is
  already restored in v0.3.3+ on the authorized gateway.

## [0.3.3] - 2026-12-17

### Fixed
- **Broken upstream discovery (8085)**: port 8085 is the legacy OpenRouter
  bridge from the v2.0 architecture (`openrouter` provider in old configs),
  not an authorized upstream. v0.3.2 only excluded legacy ports 8123/8125,
  so a dead `http://127.0.0.1:8085/v1` profile could be auto-selected and
  saved, locking the user into an unreachable upstream. Discovery now
  classifies every known legacy loopback listener (8080 gateway, 8085
  bridge, 8123 local gateway, 8125 engine) as a preserved local profile,
  never an upstream; other loopback endpoints qualify only when a
  `/v1/models` probe identifies a healthy local model server (or
  `ASANAGI_ALLOW_LOOPBACK_UPSTREAM=1`). A saved config already containing an
  invalid legacy upstream is repaired with backup by `asanagi repair`, the
  installer Repair menu, or the next `serve` migration prompt.
- **Legacy noise**: a running legacy engine on 8125 is now a one-line note;
  `asanagi doctor` shows the full port/config diagnosis. Serve output states
  mode, provider, model, and upstream. Gateway availability is explicitly
  distinguished from inference availability.

### Added
- **Original installer experience restored**: interactive menu
  (1 Original ARM64 musl + integrated gateway, 2 Authorized-provider
  gateway, 3 Update, 4 Repair, 5 Exit), explicit persistent install mode,
  and non-interactive `--mode`/`ASANAGI_INSTALL_MODE` with safe defaults
  (existing installs update; fresh ARM64 Termux/PRoot defaults to original;
  otherwise authorized). Original mode installs the historical OpenCode
  v2.2.7 ARM64 musl CLI (sst/opencode release tarball, optional
  `ASANAGI_CLI_SHA256` pin, recorded hash, `.last-good` rollback), the
  bundled musl loader (pinned SHA-256) plus Alpine libstdc++/libgcc,
  patchelf interpreter/rpath, smoke test before promotion, and merges the
  `asanagi` provider for the integrated gateway only when absent, with
  backup and without deleting other providers. The legacy quota-bypass
  engine/bridge/WARP components are not revived.
- **Gateway supervisor**: `asanagi gateway start|status|stop|restart`
  manages the integrated local gateway on 127.0.0.1:8123 (PID/log/state key
  under `~/.local/state/asanagi`, health-checked, no restart loop on 429).
- **Repair/doctor commands**: `asanagi repair` fixes an invalid saved
  upstream while preserving provider/model/key reference/mode;
  `asanagi doctor` is the read-only diagnosis.
- Regression tests: suite total 45 (7 new installer-mode tests: menu,
  original musl fixture install/merge/idempotency, checksum failure, wrong
  arch, PRoot detection, 8085 discovery, saved-8085 repair, supervisor).
  Mock upstreams and fixture CLI only; Android/musl execution and live
  inference remain unverified on device.

## [0.3.2] - 2026-12-17

### Fixed
- **OpenCode integration**: `asanagi serve`/`run` no longer asks for a base
  URL when a usable provider is already configured. Discovery order:
  `ASANAGI_UPSTREAMS`/`ASANAGI_MODEL` environment, saved non-secret Asanagi
  settings (`~/.config/asanagi/config.json`), then providers/models from the
  existing OpenCode config (`$OPENCODE_CONFIG`,
  `~/.config/opencode/opencode.jsonc|json`, JSONC comments/trailing commas
  supported). Provider ID and model definitions are preserved in the scoped
  session profile; the user's OpenCode config is never rewritten.
- **Legacy profile migration**: an existing `asanagi` profile pointing at the
  old local gateway (`127.0.0.1:8123`, `*-free` models) is recognised and
  preserved byte-for-byte, explained in the terminal, and migrated with a
  one-time authorized-upstream prompt. The non-secret answer (URL, model,
  key environment-variable name) is saved, so later runs do not prompt for a
  URL. The legacy 8123/8125 components are still never used as upstream.
- **Local gateway detection**: a running authorized gateway on 8123 is
  detected via `/healthz` and the session uses its own free loopback port
  instead of conflicting; a legacy engine on 8125 is reported as unused.
  Unreachable configured endpoints produce a clear message with a
  replacement-or-exit choice instead of a traceback or a random URL.
- **Credential preservation**: plaintext API keys in an existing config are
  never copied to new files, logs, or the OpenCode child environment; the key
  is requested once hidden or read from its `{env:VAR}` reference.
- **Installer**: detects and reports existing OpenCode/Asanagi configuration
  while preserving it; repeat installs and upgrades remain idempotent and
  create no duplicate providers.

### Added
- Launcher integration regression tests (10) running the installed launcher
  against a fake OpenCode and mock upstream: existing-config reuse without
  prompts, saved-config reuse, legacy one-time migration, missing/invalid
  config, unreachable endpoint replacement, plaintext-key non-copying,
  multi-provider determinism, local gateway/legacy detection, and installer
  preservation. Suite total: 38 tests, mock upstreams only; Android and live
  inference remain unverified.

## [0.3.1] - 2026-12-17

### Fixed
- **Authorized gateway routing**: query strings on `/v1/models` and
  `/v1/chat/completions` are forwarded instead of returning 404; an allowlist
  of client headers is forwarded upstream and safe response headers (request
  ID, rate-limit) are returned, while the local gateway key never leaves
  loopback.
- **TLS-aware pre-request fallback**: generic TLS handshake failures now fall
  back to the next configured endpoint like other connection failures;
  certificate verification failures still stop with 502 and never fall back.
- **Timeouts**: connect timeout defaults to 10s and upstream first-byte/idle
  timeout to 300s (configurable via `ASANAGI_CONNECT_TIMEOUT` /
  `ASANAGI_UPSTREAM_TIMEOUT`), replacing hard-coded 4s/60s values that cut off
  mobile connections and long model thinking between SSE chunks.
- **Installer idempotency**: the bundle is deterministic (identical source,
  identical bytes), repeat installs are no-ops, an unrecognized
  `asanagi-gateway.pyz`/launcher or symlink target is preserved instead of
  overwritten, legacy-launcher backups are not duplicated, and the installed
  launcher works through a symlink. Existing configs and credentials are
  preserved.
- **OpenCode examples**: `opencode.example.jsonc` (root and `gateway/`) now
  describe the authorized provider profile instead of the legacy free-tier
  setup.

### Added
- Regression tests for DNS/timeout fallback, all-endpoints-down 503, TLS
  handling, 429/503 no-replay, incremental SSE, mid-response drop, client
  disconnect, auth/framing/body guards, header allowlists, installer
  determinism/preservation, and the authorized examples (28 tests total,
  mock upstreams only; Android and live inference remain unverified).

## [Unreleased]

### Added
- **PRoot test mode** in `install.sh`: when run inside a PRoot distro it installs
  the CLI only, reuses the Termux gateway on `127.0.0.1:8123`, and never replaces
  the distro's original `opencode` (launchers are `asanagi` / `opencode-asanagi`).
  A prominent notice reminds users that Asanagi Code runs natively in Termux
  without PRoot.
- **`ASANAGI_TARBALL`** environment variable for offline/test installs from a
  local CLI tarball.
- **Compact installer UI**: spinner for each step and a live progress bar
  (percent, downloaded/total, speed) for the 114 MB CLI download; the noisy
  multi-line curl meter is gone.
- **VirusTotal verification**: new `SECURITY.md` with SHA-256 checksums and
  VirusTotal report links for the installer, launcher, gateway engine,
  proxy manager, both watchdogs, and the upstream CLI tarball — all scanned
  with 0 malicious / 0 suspicious detections. README now shows a badge and a
  summary table.

### Fixed
- **Phone WARP VPN coexistence**: when `https://1.1.1.1/cdn-cgi/trace` reports
  `warp=on`, the launcher runs the gateway from a stable direct-only runtime
  config (`config.phone-warp.json`), leaves `config.json` untouched, and marks
  `system-warp.active`; the supervisor skips WARP re-enable while that marker
  exists. This avoids double-WARP quota burn and init/restart loops.
- **`all upstream attempts failed` / `[::1]:53` again**: the resolver check now
  rejects loopback-only nameservers (`::1`, `127.0.0.1`) instead of treating them
  as usable, so the launcher falls through to the readable Termux resolver or
  the private gateway resolver. PID detection also recognises the temporary
  `config.direct-*.json` fallback instances, so a stuck unhealthy process no
  longer blocks restart; stale numbered fallback configs are cleaned up.
- **Live model list and resolver kept fresh**: `dns-healer.sh` now syncs the
  provider model map from the gateway's live catalog every 10 healthy cycles
  (~10 min) and re-asserts resolver readability periodically. The launcher
  also chmods both possible resolver files (contents untouched), so the Go pure
  resolver cannot silently fall back to `[::1]:53`. The installer's static
  starter config now lists the 10 currently routable models instead of the old
  retired set (longcat/beam/inkling/flint-40b).
- **PRoot `asanagi` no longer asks for manual repair**: the PRoot launcher now
  calls `gateway-launch.sh` (then `repair-gateway.sh`) automatically when the
  gateway is unhealthy, starts the helpers, and only then launches the CLI. The
  same check is generated by the PRoot branch of `install.sh`.
- **Permanent DNS/process-management fix**: added the authoritative
  `gateway/gateway-launch.sh` (plus `start-native.sh`, `start-gateway-auto.sh`,
  `stop-native.sh` wrappers). It verifies a readable resolver before launch
  (private `~/.opencode-proxy/resolv.conf` fallback; never relies on `[::1]:53`),
  detects gateway PIDs by exact cmdline (absolute *and* relative launches),
  refuses to kill unknown port owners, starts fully detached with `setsid`,
  closes inherited locks, verifies health, and is idempotent. `repair-gateway.sh`,
  `watchdog.sh`, the manager and the launcher preflight all delegate to it.
  `config.json` is never rewritten by startup/recovery.
- **Helpers killed by Android**: `watchdog.sh` now re-spawns
  `supervisor-keeper.sh` and `dns-healer.sh` on every 30s tick, so self-repair
  no longer depends on a boot hook firing after reboot/app force-stop.
- **Stale model list / "Penyedia menolak permintaan"**: added
  `scripts/sync-models.sh`. The launcher and installer now rebuild the
  `asanagi` provider model map from the gateway's live `/v1/models`, so retired
  free models (e.g. `longcat-2.5-free`) disappear automatically instead of
  being offered and rejected.
- **`asanagi` preflight self-repair**: every invocation now brings up the
  watchdogs, `supervisor-keeper.sh` and `dns-healer.sh` first, then checks
  `/healthz`. If the gateway is down/degraded it runs `repair-gateway.sh`
  automatically (with the manager as fallback) and waits until ready — no
  manual `.sh` running needed. In PRoot mode it also applies the group-ID fix.
- **Installer no longer downgrades the gateway engine**: the `engine-v2` asset is
  now upstream `opencode2api` **v1.5.2** (static arm64). Older v1.4.x builds
  reject the tuned config (`unknown field "proxy_fallback"`) and reintroduce the
  stale `[::1]:53` DNS state. Existing tuned configs are merged instead of
  replaced, so reinstalling keeps `proxy_fallback`, retry/stream-resume and
  local keys.
- **Installer smoke test with Termux `LD_PRELOAD`**: the musl CLI smoke test now
  runs with `LD_PRELOAD`/`LD_AUDIT` cleared (the launcher already does this), so
  `libtermux-exec-ld-preload.so` no longer causes `__errno`/`__strlen_chk`
  relocation failures during install.
- **Gateway DNS churn**: added `gateway/dns-healer.sh`, installed and started in
  native Termux mode. When a watchdog/manager restart leaves the engine with a
  stale `[::1]:53` resolver (`no_healthy_proxies`), the healer applies the proven
  `repair-gateway.sh` clean restart automatically — no manual repair needed.
- **PRoot `asanagi serve` mitigation (not a full fix)**: the PRoot launcher
  changes to a real home directory before `serve`. The abort itself comes from
  PRoot 5.1.107.101's path canonicalizer (`compare_paths2`, `path.c:598`), not
  from Asanagi/OpenCode — native Termux mode is the real fix. PRoot remains an
  optional, best-effort alternative mode.
- **PRoot group warnings**: PRoot installs now register the host's supplementary
  GIDs (e.g. 1077, 99909997) in the Ubuntu rootfs `/etc/group` automatically;
  `scripts/fix-proot-groups.sh` does the same for existing installs. No manual
  step on a fresh install, and `groups: cannot find name for group ID ...` is gone.
- **Fresh-install musl runtime**: the installer now downloads the Alpine
  `musl`/`libstdc++`/`libgcc` packages, installs `libc.musl-aarch64.so.1`, and
  runs `patchelf --set-interpreter/--set-rpath` on the CLI. Previously a fresh
  install moved the unpatched binary in place, which expects
  `/lib/ld-musl-aarch64.so.1` — a path that does not exist in Termux.
- **Config backups**: an existing `opencode.jsonc` *and* `opencode.json` are
  backed up before the generated provider config is written.
- **Full upstream reasoning effort**: the `asanagi` provider was migrated to the
  V2 format (`providers` + `package`) and now uses `canonical: "opencode"`, so
  model metadata — effort variants, limits, and compatibility — follows the
  official upstream catalog. DeepSeek V4.1 Flash now shows `low / high / max`
  like upstream OpenCode; Beam/Flint go up to `xhigh`/`max`; non-reasoning
  models no longer show fake variants.
- **Model limits synced with upstream**: DeepSeek V4.1 Flash free is 200K
  context / 32K output (previously listed as 1M); other models follow the
  gateway/upstream catalog — preventing overflow and premature compaction.
- **Installer config**: `opencode.example.jsonc` now points to gateway port
  `8123` (previously `8080`) and contains the 11 free models actually exposed
  by the gateway.

## [2.0.0] - 2026-11-13

A major upgrade from `opencode-termux-unlimited` (the v1 project, OpenCode core
**v1.19.5**) to **official OpenCode v2.2.7** — no PRoot, no glibc-runner for the CLI.

### Added
- **Native musl OpenCode v2**: the official `@opencode/cli-linux-arm64-musl` binary
  from npm, *patchelf*'d to the Alpine musl loader (`$PREFIX/lib/ld-musl-aarch64.so.1`) —
  running the v2 client-server architecture (including the `serve` daemon spawn) natively in Termux.
- **Musl runtime**: Alpine `musl`, `libstdc++`, `libgcc` automatically installed into `$PREFIX/lib`
  (or from `vendor/` — offline ready).
- **DNS egress proxy** (`asanagi-proxy.py`, port `8089`) + flock single-instance watchdog:
  Node/c-ares on Android cannot resolve; external traffic goes through this proxy,
  while local gateway traffic is excluded via `NO_PROXY`.
- **Staged update + rollback boundary**: the new binary is tested (`--version` + `run --help`)
  before being promoted; the old binary is kept as `.last-good` along with `VERSION`/`SHA256`.
- **`asanagi` launcher** takes over the `opencode` name (the v1 launcher is kept as
  `opencode-v1`), with `doctor`, `update`, `repair`, `kill` subcommands, `-1/-2/-0` mode
  flags, and a shared-service helper (`asanagi-shared`).
- **8 AMOLED v2 themes** (dark + light) copied to `~/.config/opencode/themes/`.
- **Updater** (`scripts/check-update.sh`) against the official npm channel — never downgrades.
- **Offline vendor**: v2.2.7 tarball + Alpine packages bundled in `vendor/`.
- **"Asanagi Code" rebrand of the binary** (`scripts/rebrand.py`): same-length byte patch
  of user-visible strings — CLI/help descriptions, splash (`Loading Asanagi `),
  window/terminal titles, auth/update/crash messages, system prompt (including the
  UTF-16 form), and the session title prefix `AC | `. Functional identifiers are protected:
  data directory names (`~/.config/opencode` etc.), `OPENCODE_*` env vars, `X-OpenCode-*`/
  `OpenCode-User` headers, event/export names (`OpenCodeEvent`, `OpenCode.make`,
  `OpenCodeTools`), the winget ID, and URLs. The installer applies it automatically
  (idempotent, file size unchanged).
- **"ASANAGI" TUI splash banner**: the TUI renderer does not read splash text from
  source, but from the binary string table (a UTF-16 region at offset `115329092`,
  444 bytes, 13 entries). The banner patch replaces that region with the user's 2-line
  ASCII art (v14): a left "ASAN" block of 18 columns (entries 1-3) + a right "AGI"
  block of 12 columns (entries 5-7) = 31 columns side-by-side; each entry's original
  hash is preserved, each entry length does not exceed its original slot (overflow
  corrupts the next entry header → Bun `abort()`), and the total region stays 444 bytes.
  The renderer replaces `^~_,` with colored shadows; breakpoints: `width<44` → stacked
  (ASAN above AGI), `width<22` → null. Verified in the live TUI at 80 and 36 columns.
- **Launcher branding**: `asanagi version`/`--version` prints "Asanagi Code v2.2.7",
  `--help` output is branded via a filter (the binary's internal name stays `opencode`
  for data-directory continuity), `OPENCODE_CLIENT=Asanagi Code` for TUI client identity.

### Changed
- **CLI core**: OpenCode v1.19.5 (Bun/glibc-runner monolith) → OpenCode v2.2.7 (Node/musl).
- **GLM 5.3 reasoning unlock without byte-patching**: effort (`low/high/max`) now goes
  through `variants` in `opencode.json` — verified that `reasoning_effort` is sent in the
  request body (v1 required a 1:1 byte patch of the binary; the v2 catalog supports it natively).
- **Config**: `~/.config/opencode/opencode.json` was migrated — provider `asanagi`
  (baseURL `http://127.0.0.1:8080/v1`) with 12 live free models from the gateway,
  plus provider `openrouter` (bridge 8085). The old config was backed up (`.v1.bak`).
- **Model catalog updated**: `iceman-free`, `inkling-2-small-free`, `longcat-2.5-free`,
  `minimax-m3.1-flash-free` added; `pulse-alpha-free`/`crouton-alpha-free` (no longer
  exposed by the gateway) removed.

### Fixed (post-delivery)
- **`opencode serve` → "Unrecognized flag: --standalone"**: `--standalone` is now
  injected only for the `run` subcommand (v2.2.7 rejects it in `serve`/`web`/`acp`).
- **`asanagi help`/`asanagi version` → `ENOENT chdir`**: CLI v2 treats the first
  single word as a project directory; the launcher now routes to `--help`/`--version`.
- **Empty version banner + "Binary corrupted" loop**: `LD_*` sanitization moved to the
  very top of the launcher (Termux's bionic preload made the musl binary exit 127 from
  the first version call), plus an `ASANAGI_REPAIRING` recursion guard and verification
  through the binary directly.
- **Port 49374 conflict** (with another PRoot installation): dedicated service port
  `49375` + auto-move guard via a `/dev/tcp` probe.
- **Chat stuck on `messages[N]... unsupported value "image_url"`**: certain OpenAI-compatible
  providers (e.g. the GLM/Dahl route) reject image parts. Added
  `scripts/clean-session-images.py` to remove image payloads from session history
  (user attachments or `read` tool results) with automatic backup; affected sessions
  were cleaned and can be resumed.

### Preserved (reused from v1)
- Unlimited Gateway `opencode2api` (127.0.0.1:8080) + Cloudflare WARP ipv6 pool (6 workers),
  web dashboard (8081) — existing installations are reused as-is.
- OpenRouter Bridge (127.0.0.1:8085) + smart multi-egress probing.
- `opencode-proxy` / `openrouter-bridge` manager CLI (the `pkill` pattern was adjusted
  so it does not kill the Asanagi DNS egress proxy).
- Session data, user config, and allow-all permissions.

### Removed
- The CLI's dependency on `glibc-runner`/`grun` (still used only by the gateway engine
  on fresh installations).
- The GLM 5.3 byte-patch on `opencode-bin` (irrelevant on v2).

## [1.x] — opencode-termux-unlimited

For the v1 version history (2.0.1–2.0.7 of the project, OpenCode core v1.19.5), see the
original repository:
[leangtg123-art/opencode-termux-unlimited](https://github.com/leangtg123-art/opencode-termux-unlimited/blob/main/CHANGELOG.md).
End of v1: multi-mode launcher, WARP ipv6 gateway, SQLite auto-repair, doctor/repair,
npm binary-hijack guard.
