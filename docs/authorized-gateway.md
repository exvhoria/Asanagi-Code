# Asanagi: authorized-provider install and recovery

## Install and update

Use Python 3.10+ with SSL, Bash, and Git. In native Termux the packages are
`pkg install python git`; in Ubuntu use `apt install python3 git ca-certificates`
with the account's normal package-install privileges. No Python packages,
compiled gateway binaries, proxy pools, or paid dependencies are installed.

For new installs and updates, prefer a reviewed checkout (below). The pipe
form also works, but review first whenever possible:

```sh
git clone https://github.com/exvhoria/Asanagi-Code.git
cd Asanagi-Code
less install.sh
bash install.sh
"$HOME/.local/bin/asanagi" serve
```

Authorized mode requires an existing official `opencode` executable on PATH; original mode installs the musl CLI itself (ARM64).


### Installer menu and original musl mode (v0.3.3)

Interactive installs show the original menu: **1) Original Asanagi
installation (ARM64 musl + integrated gateway)**, 2) Authorized-provider
gateway installation, 3) Update existing installation, 4) Repair existing
installation, 5) Exit. Non-interactive installs use
`bash install.sh --mode original|authorized|update|repair` (or
`ASANAGI_INSTALL_MODE`); without a TTY nothing hangs — existing installs
update, fresh ARM64 Termux/PRoot defaults to original, everything else to
authorized. The chosen mode is persisted as `install_mode` in
`~/.config/asanagi/config.json` and respected by update/repair.

Original mode restores the historical installation process (pre-v0.3.0
`install.sh`, e.g. commit `4f9b63f`, and `install-legacy-v2.0.sh`): OpenCode
CLI **v2.2.7 ARM64 musl** from the sst/opencode release tarball
(`opencode-linux-arm64-musl.tar.gz`; override with `ASANAGI_CLI_URL`,
`ASANAGI_CLI_TARBALL`, `ASANAGI_CLI_VERSION`, pin with `ASANAGI_CLI_SHA256`),
the bundled musl loader (pinned SHA-256) plus Alpine libstdc++/libgcc,
patchelf interpreter/rpath, a `--version` smoke test before promotion, and
`.last-good` rollback. The CLI lands in `~/.local/share/asanagi/cli/opencode`
with `VERSION`/`SHA256` records; repeat installs are no-ops. The `asanagi`
OpenCode provider for the integrated gateway (`http://127.0.0.1:8123/v1`) is
merged only when absent and a model is known, with a config backup and
without deleting other providers. The legacy quota-bypass engine, WARP pool,
strip proxy, and OpenRouter bridge are **not** revived.

Pipeline: **OpenCode -> Asanagi local gateway (127.0.0.1:8123) -> authorized
upstream.** Manage the integrated gateway with
`asanagi gateway start|status|stop|restart` (PID/log/state key under
`~/.local/state/asanagi`, health-checked). Gateway listening does not prove
inference works; the upstream behind it must also answer.

### Loopback discovery fix: port 8085 (v0.3.3)

Port **8085 is the legacy OpenRouter bridge** from the v2.0 architecture; old
configs carry an `openrouter` provider pointing at
`http://127.0.0.1:8085/v1`. v0.3.2 only excluded legacy ports 8123/8125, so
that dead bridge profile could be auto-selected (and saved) as the upstream.
Discovery now classifies every known legacy loopback listener — 8080
(opencode2api gateway), 8085 (OpenRouter bridge), 8123 (local gateway), 8125
(legacy engine) — as a preserved local profile, never an upstream. Other
loopback endpoints qualify only when `GET /v1/models` identifies a healthy
local model server, or with `ASANAGI_ALLOW_LOOPBACK_UPSTREAM=1` for a local
server you operate. If a saved config already contains an invalid legacy
upstream, `asanagi repair` (or installer menu Repair, or the next `serve --gateway`
migration) backs it up and removes only the bad upstream, preserving
provider/model/key reference/mode. `asanagi doctor` is the read-only report.

### Existing-configuration discovery (v0.3.2)

Since v0.3.5, `asanagi serve` never asks for upstream details. If a ready
provider is not available, the launcher starts OpenCode directly with its
existing configuration, reports that Asanagi's gateway is not used, and does
not rewrite the user's provider settings. To require the gateway and enable
interactive setup, use `asanagi serve --gateway`.

When routing through the gateway, the launcher resolves its provider in
this order:

1. `ASANAGI_UPSTREAMS` / `ASANAGI_MODEL` environment variables.
2. Saved Asanagi settings at `~/.config/asanagi/config.json` (or
   `$XDG_CONFIG_HOME/asanagi/config.json`, override with `ASANAGI_CONFIG`).
   This file contains only non-secret fields: provider ID, upstream URL,
   model, and the *name* of the environment variable holding the key.
3. Providers and models from your existing OpenCode configuration
   (`$OPENCODE_CONFIG`, then `~/.config/opencode/opencode.jsonc|json`; JSONC
   comments and trailing commas are parsed, nothing is evaluated). The
   configured default model wins; with several providers and no default, a
   terminal prompt for explicit gateway setup or `run` offers a numbered
   choice and non-interactive `run` picks
   deterministically and say so. Provider ID and model definitions are
   preserved in the scoped session profile. Your OpenCode config file is
   never rewritten, and a plaintext API key found there is never copied: the
   launcher asks for the key once (hidden) or uses its `{env:VAR}` reference.
4. With explicit gateway setup or `asanagi run`, the launcher can prompt and
   save the non-secret answers to the file in (2). Set
   `ASANAGI_PROVIDER_API_KEY` in your shell to make the key available without
   entering it again.

A legacy profile such as provider `asanagi` pointing at
`http://127.0.0.1:8123/v1` with `*-free` models is recognised as the old local
gateway, preserved untouched, and explained in the terminal: it is not an
authorized upstream, so interactive setup asks once for the provider behind the new
gateway and saves it. The legacy 8123 strip proxy and 8125 engine are never
used as upstream. If an authorized gateway is already listening on 8123, the
launcher detects it via `/healthz` and uses its own free loopback port
instead of conflicting; a listener on 8125 is reported as the unused legacy
engine. Explicit gateway setup offers replacement or exit when the configured
endpoint is unreachable.

In gateway mode, the launcher starts a private loopback gateway for that OpenCode process
and removes the temporary provider profile on exit. The OpenCode server binds
to loopback unless you explicitly supply a different hostname. In Android shared
storage, `serve` uses your real home directory to avoid the legacy PRoot path issue.
Repeat runs need no URL/model prompts once settings are saved or an existing
OpenCode provider is reusable; upstream keys stay in the gateway process and
are removed from the OpenCode child environment.

To install from a checkout, or check startup separately:

```sh
bash install.sh
python3 "$HOME/.local/bin/asanagi-gateway.pyz" --self-test
```

The banner shows the Asanagi gateway release and patch summary on every run,
including reinstalls. This is not the upstream OpenCode version. To check an
installed bundle, run `python3 "$HOME/.local/bin/asanagi-gateway.pyz" --version`.

For a checkout update, run `git pull --ff-only` then the same commands. Prefer reviewing the checkout to
running a download piped into Bash. The installer builds a single staged,
deterministic zipapp (identical source produces identical bytes regardless of
checkout timestamps), starts an isolated loopback health probe, and replaces
the executable atomically only if the probe passes. An unchanged bundle is
not replaced, so repeat installs are no-ops. Config files, credentials,
installed CLI, and existing services are not touched. An unrecognized
`asanagi-gateway.pyz`, an unrecognized launcher, or a symlink at either target
is preserved and the installer stops instead of overwriting it. The installed
launcher also works when invoked through a symlink. Stop and relaunch this
gateway after upgrading to load the new bundle.

For migration, leave the legacy files unchanged. If its gateway already occupies
8123, test the new gateway on 18123 with `--port 18123`; match the OpenCode
base URL to that port. The new architecture has no internal listener on 8125. The built-in launcher chooses an available loopback port, so the old 8123 listener does not conflict.
Run the gateway natively in Termux where possible; if running the client in
proot, verify it can reach that loopback listener before changing the client.
The installer recognizes and backs up the old PRoot launcher (including the malformed `fi` variant). An unrelated executable or a symlink is never overwritten.

## Manual configuration (optional)

Run in Bash. Replace the example provider URL with a documented compatible base
URL, not a chat-completions URL. Only add a second endpoint if you are authorized
to use it and it supports the same model IDs and compatible API.

```sh
read -rsp 'Authorized provider API key: ' PROVIDER_API_KEY; printf '\n'
export PROVIDER_API_KEY
export ASANAGI_GATEWAY_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ASANAGI_UPSTREAMS='[{"url":"https://provider.example/v1","key_env":"PROVIDER_API_KEY"}]'
python3 "$HOME/.local/bin/asanagi-gateway.pyz" &
gateway_pid=$!
curl --noproxy '*' --fail --silent --show-error http://127.0.0.1:8123/healthz
```

Use the same shell for the client so it inherits the local gateway token. Put
this isolated profile in a file named `opencode-authorized.jsonc`, replacing
`your-model-id` with a model ID that the configured endpoint authorizes.
Do not add the provider's private key to the client profile.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "asanagi-authorized": {
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8123/v1",
        "apiKey": "{env:ASANAGI_GATEWAY_KEY}"
      },
      "models": { "your-model-id": {} }
    }
  }
}
```

```sh
OPENCODE_CONFIG="$PWD/opencode-authorized.jsonc" \
  opencode run --model 'asanagi-authorized/your-model-id' 'Balas hanya dengan kata OK.'
kill "$gateway_pid"
```

Use a model with known terms and cost. The installer does not select or buy any
provider. Health only confirms the listener. Stop a foreground process with
Ctrl+C or a background process with its own PID; no watchdog is installed.

## Routing, error handling and verification

The gateway reads at most three administrator-configured endpoints and checks
connectivity by opening a TCP/TLS connection before sending any HTTP request.
It tries the next endpoint only on a pre-request connection failure (DNS,
refused, connect timeout, or a non-certificate TLS handshake failure), then
returns 503 with a `failures` list after exhausting the endpoints. Failed
certificate verification stops rather than falling back. After handing off an
HTTP request it never replays it, even if the upstream drops the connection
mid-response or returns 429/503; `Retry-After` is passed through unchanged.
It relays the response body incrementally, including SSE, and a client
disconnect mid-stream closes the upstream connection without replay. Query
strings on `/v1/models` and `/v1/chat/completions` are forwarded. Only an
allowlist of client headers is forwarded (`Accept`, `Accept-Language`,
`User-Agent`, `OpenAI-Beta`, `OpenAI-Organization`, `OpenAI-Project`,
`X-Request-Id`, `HTTP-Referer`, `X-Title`); `Authorization` is always replaced
with the configured provider credential, so the local gateway key never leaves
loopback. Safe response headers such as `X-Request-Id` and rate-limit headers
are passed back. Endpoint DNS uses the host resolver; OS DNS lookup timing
depends on the resolver. Connect timeout defaults to 10 seconds
(`ASANAGI_CONNECT_TIMEOUT`, 1-60) and the upstream first-byte/idle timeout to
300 seconds (`ASANAGI_UPSTREAM_TIMEOUT`, 10-1800), so long model thinking
between SSE chunks is not cut off at 60 seconds. No WARP probing, session
rewriting, or quota evasion is performed. Request bodies are bounded (8 MiB);
only model listing and chat completions are proxied. This is a loopback tool,
not a public reverse proxy.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/check-local-gateway.py 8123
```

Linux tests exercise real loopback HTTP connections with test fixtures and
simulated DNS failure, plus the installed launcher against a fake OpenCode
and mock upstream; they are not model inference. Device-specific Termux
and PRoot behavior, public HTTPS provider access, and a live OpenCode response
require separate verification. The earlier hardware root cause is still
unconfirmed: an upstream HTTP 429 and a local TCP refusal are distinct failures.


## Repair verification (v0.3.1, 2026-12-17)

Root causes fixed in this repair, each reproduced before the fix: query-string
routes returned 404; useful request/response headers were dropped; a generic
TLS handshake failure was misreported as certificate verification failure and
never fell back; hard-coded 4s connect / 60s idle timeouts were too tight for
mobile networks and long model thinking; the installer overwrote an
unrecognized `asanagi-gateway.pyz`, produced a different bundle when only the
source mtime changed, and installed a launcher that broke when invoked through
a symlink; the OpenCode example configs still described the legacy free-tier
setup. The historical 429 root cause remains exhausted free-tier quota, which
is a provider limit, not a gateway bug; it is not bypassed here.

Verified on Linux with mock upstreams only (no live inference):
`python3 -m unittest discover -s tests -v` — 28 tests, all passing, covering
connection-failure fallback, DNS/timeout fallback, TLS certificate no-fallback,
429/503 no-replay with `Retry-After`, mid-response drop, incremental SSE,
client disconnect, auth/framing/body guards, header allowlists, installer
idempotency/determinism/preservation, and the authorized OpenCode examples.
A standalone mock end-to-end run (temp HOME install, reinstall no-op, gateway
on a loopback port, `/healthz`, `/v1/models`, streaming chat completion, and
the local probe script) also passed. Android/Termux/PRoot behavior and live
provider inference are still **not** verified; run the device commands in
[opencode-recovery.md](opencode-recovery.md) on the phone.

## Integration repair verification (v0.3.2, 2026-12-17)

Root cause of the reported bug: the v0.3.1 launcher only read
`ASANAGI_UPSTREAMS`/`ASANAGI_MODEL` and never inspected the existing OpenCode
configuration or any saved settings, so `asanagi serve` always prompted for a
base URL even on a fully configured machine. Architecture A (authorized
upstream behind a loopback gateway) is intentional; the fix is discovery,
reuse, and one-time legacy migration, not reviving the legacy engine.

Verified on Linux with mock upstreams and a fake OpenCode only:
`python3 -m unittest discover -s tests -v` — 38 tests, all passing,
including installed-launcher subprocess tests for existing-config reuse
without prompts, saved-config reuse, legacy-only one-time migration with the
user config preserved byte-for-byte, missing/invalid config, unreachable
endpoint replacement-or-exit, plaintext-key non-copying, multi-provider
determinism, running-gateway/legacy-engine detection, and installer
preservation. A manual upgrade check (install v0.3.1 bundle, then v0.3.2,
then repeat) preserved the existing legacy OpenCode config and reported it
as detected. Android/Termux/PRoot and live inference remain **not**
verified on a device.

### Old chats, body limit, and error classes (v0.3.4)

Long sessions send large payloads. The gateway request-body limit is
32 MiB by default, configurable with `ASANAGI_MAX_BODY_BYTES`
(1048576-67108864). Over-limit requests receive a local OpenAI-style 413
(`request_body_too_large`) before anything is sent upstream; history is
never truncated. Upstream error responses are relayed byte-for-byte with
an added `X-Asanagi-Error-Class` header (`quota`, `context-limit`,
`body-limit`, `upstream`) so clients and users can tell a provider quota
429 from a model context-window rejection. Compaction remains the
OpenCode client's job; `asanagi doctor` explains the three limits.
