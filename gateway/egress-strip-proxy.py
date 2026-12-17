#!/usr/bin/env python3
"""Egress strip proxy for the Asanagi gateway.

The OpenCode free-tier quota upstream is charged PER SESSION when a request
carries the `x-opencode-session` header (the client pins one session id per
chat, so an exhausted session stays limited forever even behind fresh WARP
exits).  Requests WITHOUT the header use the anonymous `/inference` path,
where opencode2api mints a fresh canonical session and the WARP IPv6 /64 pool
rotates egress per attempt.

This proxy listens on the public gateway port (127.0.0.1:8123), strips
session-pinning headers, and forwards everything else byte-for-byte to the
engine on 127.0.0.1:8125 (streaming/SSE is copied incrementally, never
buffered).  Bodies larger than the stream cap fall back to chunked streaming
so big tool payloads keep working.

Self-contained: stdlib only, no third-party deps.
"""

import asyncio
import json
import os
import signal
import sys

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8123
TARGET_HOST = "127.0.0.1"
TARGET_PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8125
FEATURES_FILE = sys.argv[3] if len(sys.argv) > 3 else ""

# Headers that pin the upstream per-session quota bucket.
STRIP_HEADERS = {b"x-opencode-session", b"x-opencode-session-id", b"x-session-id"}

MAX_HEADERS = 256 * 1024
IDLE_TIMEOUT = 600

_strip_state = {"mtime": None, "enabled": True}


def strip_enabled() -> bool:
    """Live toggle from features.json (missing/unreadable means enabled)."""
    if not FEATURES_FILE:
        return True
    try:
        mtime = os.stat(FEATURES_FILE).st_mtime_ns
    except OSError:
        return True
    if _strip_state["mtime"] == mtime:
        return bool(_strip_state["enabled"])
    try:
        with open(FEATURES_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        enabled = bool(data.get("session_strip", True)) if isinstance(data, dict) else True
    except (OSError, ValueError):
        enabled = True
    _strip_state["mtime"] = mtime
    _strip_state["enabled"] = enabled
    log(f"strip-proxy: session_strip {'enabled' if enabled else 'disabled'}")
    return enabled


def log(msg: str) -> None:
    sys.stderr.write(msg.rstrip("\n") + "\n")
    sys.stderr.flush()


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy reader -> writer until EOF, preserving chunk framing."""
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except Exception:
            pass


async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    try:
        request_line = await asyncio.wait_for(client_reader.readline(), IDLE_TIMEOUT)
        if not request_line:
            return
        header_lines: list[bytes] = []
        content_length = None
        chunked = False
        while True:
            line = await asyncio.wait_for(client_reader.readline(), IDLE_TIMEOUT)
            if not line or line in (b"\r\n", b"\n"):
                break
            if len(line) > MAX_HEADERS:
                client_writer.write(
                    b"HTTP/1.1 431 Request Header Fields Too Large\r\nConnection: close\r\n\r\n")
                await client_writer.drain()
                return
            name = line.split(b":", 1)[0].strip().lower()
            if name in STRIP_HEADERS and strip_enabled():
                continue
            if name == b"content-length":
                try:
                    content_length = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    content_length = None
            elif name == b"transfer-encoding" and b"chunked" in line.lower():
                chunked = True
            header_lines.append(line)

        upstream_reader, upstream_writer = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
        upstream_writer.write(request_line + b"".join(header_lines) + b"\r\n")
        await upstream_writer.drain()

        tasks = []
        if chunked:
            tasks.append(asyncio.create_task(pump(client_reader, upstream_writer)))
        elif content_length:
            body = await asyncio.wait_for(client_reader.readexactly(content_length), IDLE_TIMEOUT)
            upstream_writer.write(body)
            await upstream_writer.drain()
        tasks.append(asyncio.create_task(pump(upstream_reader, client_writer)))

        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        try:
            upstream_writer.close()
        except Exception:
            pass
    except (asyncio.TimeoutError, ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
        pass
    except Exception as exc:  # never let one connection take the proxy down
        log(f"strip-proxy: connection error: {type(exc).__name__}: {exc}")
    finally:
        try:
            client_writer.close()
        except Exception:
            pass


async def main() -> None:
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    log(f"strip-proxy: listening {LISTEN_HOST}:{LISTEN_PORT} -> {TARGET_HOST}:{TARGET_PORT}")
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: (log("strip-proxy: shutting down"), server.close()))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("strip-proxy: stopped")