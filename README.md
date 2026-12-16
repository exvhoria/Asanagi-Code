# Asanagi Code: authorized-provider gateway

This repair branch uses an OpenAI-compatible endpoint you have permission to
use. It does not install the old bundled client, the old engine, Tor, or WARP.
Use an existing official OpenCode client. See [setup, upgrade, and validation
instructions](docs/authorized-gateway.md).

The listener binds to `127.0.0.1:8123` by default. Only failed upstream
connections **before an HTTP request is sent** can try the next configured
endpoint. Upstream 429 and 503 responses, including `Retry-After`, are
returned to the client. Existing installations and user settings are left intact.
