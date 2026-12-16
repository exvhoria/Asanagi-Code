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

This requires the existing official `opencode` executable on PATH. The launcher
asks for the authorized provider base URL, its API key (hidden, not stored), and
the model ID. It starts a private loopback gateway for that OpenCode process
and removes the temporary provider profile on exit. The OpenCode server binds
to loopback unless you explicitly supply a different hostname. In Android shared
storage, `serve` uses your real home directory to avoid the legacy PRoot path issue.
For repeat runs without prompts, set `ASANAGI_UPSTREAMS` and `ASANAGI_MODEL`
in your shell; the upstream keys stay in the gateway process.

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
simulated DNS failure; they are not model inference. Device-specific Termux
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
