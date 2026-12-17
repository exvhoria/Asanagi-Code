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
buffered). Uploads are forwarded incrementally with bounded reads.

Self-contained: stdlib only, no third-party deps.
"""

import asyncio
import json
import os
import re
import signal
import socket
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


class FramingError(Exception):
    def __init__(self, status=b"400 Bad Request"):
        self.status = status


def ready_buffer(reader):
    # Optional CPython hint only. Never mutate a reader buffer or retain a view.
    # Readers with different internals use the normal timed/streamed path.
    buf = getattr(reader, "_buffer", None)
    return buf if type(buf) is bytearray else b""


async def line(reader, *, idle=False):
    try:
        if idle and b"\n" not in ready_buffer(reader):
            data = await asyncio.wait_for(reader.readline(), IDLE_TIMEOUT)
        else:
            data = await reader.readline()
    except ValueError:  # asyncio line limit
        raise FramingError(b"431 Request Header Fields Too Large") from None
    if data and not data.endswith(b"\r\n"):
        raise FramingError()
    return data


def field(raw):
    key, sep, value = raw[:-2].partition(b":")
    if (not sep or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key)
            or b"\r" in value or b"\0" in value):
        raise FramingError()
    return key.lower(), value.strip(b" \t").lower()


async def headers(reader, first, *, request):
    lines = [first]
    size = len(first)
    length = None
    chunked = close = False
    while True:
        raw = await line(reader, idle=request)
        size += len(raw)
        if size > MAX_HEADERS:
            raise FramingError(b"431 Request Header Fields Too Large")
        if raw == b"\r\n":
            break
        name, value = field(raw)
        if request and name in STRIP_HEADERS and strip_enabled():
            continue
        if name == b"content-length":
            if length is not None or chunked or not value.isdigit() or len(value) > 19:
                raise FramingError()
            length = int(value)
        elif name == b"transfer-encoding":
            if length is not None or chunked or value != b"chunked":
                raise FramingError()
            chunked = True
        elif name == b"connection":
            close |= b"close" in {v.strip() for v in value.split(b",")}
        lines.append(raw)
    return b"".join(lines) + b"\r\n", length, chunked, close


async def copy_bytes(reader, writer, size):
    """None denotes a close-delimited response. Never wait to fill a full buffer."""
    while size is None or size:
        data = await reader.read(65536 if size is None else min(65536, size))
        if not data:
            if size is not None:
                raise FramingError()
            return
        writer.write(data)
        await writer.drain()
        if size is not None:
            size -= len(data)


async def body(reader, writer, length, chunked):
    if not chunked:
        await copy_bytes(reader, writer, length)
        return
    while True:
        raw = await line(reader)
        digits = raw[:-2].partition(b";")[0]
        if not 1 <= len(digits) <= 16 or any(c not in b"0123456789abcdefABCDEF" for c in digits):
            raise FramingError()
        size = int(digits, 16)
        if not size:
            writer.write(raw)
            total = 0
            while True:
                trailer = await line(reader)
                total += len(trailer)
                if total > MAX_HEADERS or not trailer:
                    raise FramingError()
                if trailer != b"\r\n" and field(trailer)[0] in (b"content-length", b"transfer-encoding"):
                    raise FramingError()
                writer.write(trailer)
                await writer.drain()
                if trailer == b"\r\n":
                    return
        # A complete chunk is usually already available. read(n) returns as
        # soon as *any* bytes arrive. Never wait for an SSE chunk to fill.
        part = await reader.read(min(size + 2, 65536))
        if not part:
            raise FramingError()
        if len(part) == size + 2:
            if not part.endswith(b"\r\n"):
                raise FramingError()
            writer.write(raw + part)
            await writer.drain()
            continue
        writer.write(raw + part[:size])
        await writer.drain()
        if len(part) < size:
            await copy_bytes(reader, writer, size - len(part))
        tail = part[size:]
        if tail + await reader.readexactly(2 - len(tail)) != b"\r\n":
            raise FramingError()
        writer.write(b"\r\n")
        await writer.drain()


async def reply(upstream, downstream, method, state):
    while True:
        first = await line(upstream)
        parts = first.split()
        if (len(parts) < 2 or parts[0] not in (b"HTTP/1.1", b"HTTP/1.0")
                or not parts[1].isdigit() or len(parts[1]) != 3):
            raise FramingError()
        status = int(parts[1])
        raw, length, chunked, close = await headers(upstream, first, request=False)
        if status < 100 or status == 101:
            raise FramingError()
        if status >= 200:
            state.responding = True
        downstream.write(raw)
        await downstream.drain()
        if status >= 200:
            break

    # Never reuse a socket with an incomplete upload or an EOF-delimited reply.
    complete = state.sent
    reusable = parts[0] == b"HTTP/1.1" and not close and complete
    if method != b"HEAD" and status not in (204, 304):
        reusable &= length is not None or chunked
        try:
            await body(upstream, downstream, length, chunked)
        except FramingError:
            return False  # never append an error to a partial stream
    return reusable


class Exchange:
    # Both tasks run on one event loop. No shared state across requests.
    sent = False
    responding = False


async def exchange(client, downstream, upstream, engine, method, length, chunked, monitor):
    """One reader per socket. Keep the input task alive through upstream TTFT."""
    state = Exchange()
    state.sent = not (length or chunked)

    async def incoming():
        if chunked:
            await body(client, engine, length, True)
        elif length:
            if hasattr(asyncio, "timeout"):
                async with asyncio.timeout(IDLE_TIMEOUT):
                    await copy_bytes(client, engine, length)
            else:
                await asyncio.wait_for(copy_bytes(client, engine, length), IDLE_TIMEOUT)
        state.sent = True
        return await client.read(1) if monitor else b""

    peer = asyncio.create_task(incoming())
    response = asyncio.create_task(reply(upstream, downstream, method, state))
    tasks = (peer, response)
    prefix = b""
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if peer.done():
            try:
                prefix = peer.result()
            except FramingError:
                if state.responding:
                    return None  # never append a 400 to an early gateway reply
                raise
            if monitor and not prefix:
                return None
        else:
            peer.cancel()
        try:
            return prefix if await response else None
        except FramingError:
            downstream.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return None
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# On a planned handoff stop accepting new connections, let in-flight
# exchanges finish and release only sockets waiting for their next request.
idle_writers = set()
connections = set()
draining = False


async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    connections.add(asyncio.current_task())
    engine = None
    prefix = b""
    try:
        while True:
            if draining and not (prefix or ready_buffer(client_reader)):
                return
            if not (prefix or ready_buffer(client_reader)):
                idle_writers.add(client_writer)
            first = prefix + await line(client_reader, idle=True)
            idle_writers.discard(client_writer)
            if not first:
                return
            parts = first[:-2].split(b" ")
            if len(parts) != 3 or parts[0] == b"CONNECT" or parts[2] not in (b"HTTP/1.0", b"HTTP/1.1"):
                raise FramingError()
            raw, length, chunked, close = await headers(client_reader, first, request=True)
            if engine is None or engine.is_closing() or upstream.at_eof():
                if engine is not None:
                    engine.close()
                upstream, engine = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
            # Include at most 64 KiB of payload in this write. Never delay Expect: 100-continue
            # or read into a pipelined request. read() consumes through asyncio.
            if length and (ready := len(ready_buffer(client_reader))):
                data = await client_reader.read(min(ready, length, 65536))
                raw += data
                length -= len(data)
            engine.write(raw)
            await engine.drain()
            prefix = await exchange(
                client_reader, client_writer, upstream, engine, parts[0], length, chunked,
                monitor=parts[2] == b"HTTP/1.1" and not close)
            if prefix is None or parts[2] != b"HTTP/1.1" or close:
                return
    except FramingError as exc:
        client_writer.write(b"HTTP/1.1 " + exc.status + b"\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
    except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError):
        pass
    except Exception as exc:
        log(f"strip-proxy: connection error: {type(exc).__name__}")
    finally:
        if engine is not None:
            engine.close()
        client_writer.close()
        idle_writers.discard(client_writer)
        connections.discard(asyncio.current_task())


async def main() -> None:
    inherited = os.environ.pop("ASANAGI_LISTEN_FD", "")
    if inherited:
        listener = socket.socket(fileno=int(inherited))
        if (listener.getsockname() != (LISTEN_HOST, LISTEN_PORT)
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            raise ValueError("wrong proxy listener")
        server = await asyncio.start_server(handle, sock=listener)
    else:
        server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    log(f"strip-proxy: listening {LISTEN_HOST}:{LISTEN_PORT} -> {TARGET_HOST}:{TARGET_PORT}")
    done = asyncio.Event()

    def stop():
        global draining
        draining = True
        server.close()
        for writer in idle_writers:
            writer.close()
        done.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop)
    async with server:
        await done.wait()
        if connections:
            log("strip-proxy: draining")
            await asyncio.gather(*connections, return_exceptions=True)
    log("strip-proxy: stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("strip-proxy: stopped")