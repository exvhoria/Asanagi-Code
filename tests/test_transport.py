"""Local-only HTTP transport regressions. No route, key or provider fixtures."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HOST = "127.0.0.1"
END = b"\r\n\r\n"
GET = b"GET /fixture HTTP/1.1\r\nHost: fixture\r\n\r\n"
POST = b"POST /fixture HTTP/1.1\r\nHost: fixture\r\n"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"
SSE = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
EVENT = b"9\r\ndata: A\n\n\r\n"
FIN = b"0\r\n\r\n"


def load():
    path = Path(__file__).resolve().parents[1] / "gateway" / "egress-strip-proxy.py"
    spec = importlib.util.spec_from_file_location("transport", path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "argv", ["test", "0", "0"]):
        spec.loader.exec_module(module)
    return module


async def wait(task):
    return await asyncio.wait_for(task, 3)


class Transport(unittest.IsolatedAsyncioTestCase):
    async def connect(self):
        self.proxy = load()
        self.connections = asyncio.Queue()
        self.handlers = set()
        self.writers = []

        def backend(reader, writer):
            self.writers.append(writer)
            self.connections.put_nowait((reader, writer))

        def frontend(reader, writer):
            self.writers.append(writer)
            self.handlers.add(asyncio.create_task(self.proxy.handle(reader, writer)))

        server = await asyncio.start_server(backend, HOST, 0)
        front = await asyncio.start_server(frontend, HOST, 0)
        self.proxy.TARGET_PORT = server.sockets[0].getsockname()[1]
        self.assertEqual(self.proxy.TARGET_HOST, HOST)
        self.servers = (server, front)
        self.r, self.w = await asyncio.open_connection(HOST, front.sockets[0].getsockname()[1])
        self.writers.append(self.w)

    async def request(self, request=GET):
        self.w.write(request)
        self.up, self.out = await wait(self.connections.get())
        self.assertEqual(await wait(self.up.readuntil(END)), request)

    async def asyncTearDown(self):
        for server in self.servers:
            server.close()
        for w in self.writers:
            w.close()
        await wait(asyncio.gather(*self.handlers))
        for server in self.servers:
            await wait(server.wait_closed())
        for w in self.writers:
            try:
                await wait(w.wait_closed())
            except ConnectionError:
                pass

    async def test_reuse_fixed_body_on_same_pair(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 4\r\n\r\n")
        self.w.write(b"test")
        self.assertEqual(await wait(self.up.readexactly(4)), b"test")
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)
        self.w.write(GET)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)
        self.assertTrue(self.connections.empty())

    async def test_expect_continue_and_bounded_upload(self):
        await self.connect()
        await self.request(POST + b"Expect: 100-continue\r\nContent-Length: 131073\r\n\r\n")
        interim = b"HTTP/1.1 100 Continue\r\n\r\n"
        self.out.write(interim)
        self.assertEqual(await wait(self.r.readuntil(END)), interim)
        self.w.write(b"a")
        self.assertEqual(await wait(self.up.readexactly(1)), b"a")
        self.w.write(b"b" * 131072)
        self.assertEqual(await wait(self.up.readexactly(131072)), b"b" * 131072)
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)

    async def test_chunked_upload_sse_incremental_and_reuse(self):
        await self.connect()
        await self.request(POST + b"Transfer-Encoding: chunked\r\n\r\n")
        data = b"5;flag\r\nhello\r\n0\r\nX-Example: ok\r\n\r\n"
        self.w.write(data)
        self.assertEqual(await wait(self.up.readexactly(len(data))), data)
        self.out.write(SSE + EVENT)
        self.assertEqual(await wait(self.r.readexactly(len(SSE + EVENT))), SSE + EVENT)
        self.out.write(FIN)
        self.assertEqual(await wait(self.r.readexactly(len(FIN))), FIN)
        self.w.write(GET)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)

    async def test_cancel_waiting_for_first_headers(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 3\r\n\r\n")
        self.w.write(b"req")
        self.assertEqual(await wait(self.up.readexactly(3)), b"req")
        self.w.close()
        self.assertEqual(await wait(self.up.read()), b"")
        self.assertTrue(self.connections.empty())

    async def test_cancel_before_get_reply(self):
        await self.connect()
        await self.request()
        self.w.close()
        self.assertEqual(await wait(self.up.read()), b"")

    async def test_cancel_while_waiting_for_json(self):
        await self.connect()
        await self.request()
        self.out.write(OK[:-2])
        self.assertEqual(await wait(self.r.readuntil(END)), OK[:-2])
        self.w.close()
        self.assertEqual(await wait(self.up.read()), b"")

    async def test_pipeline_preserves_first_byte_and_order(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 2\r\n\r\n")
        self.w.write(b"hi" + GET + GET)
        self.assertEqual(await wait(self.up.readexactly(2)), b"hi")
        self.out.write(SSE + EVENT)
        self.assertEqual(await wait(self.r.readexactly(len(SSE+EVENT))), SSE + EVENT)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.up.read(1), .05)
        self.out.write(FIN)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)
        self.out.write(OK)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(len(FIN+2*OK))), FIN+2*OK)
        self.assertTrue(self.connections.empty())

    async def test_partial_http_chunk_forwards_before_terminator(self):
        await self.connect()
        await self.request()
        start = SSE + b"12;id=1\r\ndata: A\n\n"
        self.out.write(start)
        self.assertEqual(await wait(self.r.readexactly(len(start))), start)
        self.out.write(b"data: B\n\n\r")
        self.assertEqual(await wait(self.r.readexactly(9)), b"data: B\n\n")
        self.out.write(b"\n"+FIN)
        self.assertEqual(await wait(self.r.readexactly(7)), b"\r\n"+FIN)

    async def test_bad_chunk_tail_does_not_add_second_response(self):
        await self.connect()
        await self.request()
        self.out.write(SSE + b"1\r\nx!!")
        self.assertEqual(await wait(self.r.read()), SSE)

    async def test_explicit_close_half_close(self):
        await self.connect()
        await self.request(GET[:-2] + b"Connection: close\r\n\r\n")
        self.w.write_eof()
        self.out.write(OK)
        self.assertEqual(await wait(self.r.read()), OK)

    async def test_gateway_idle_expiry_reopens_once(self):
        await self.connect()
        await self.request()
        self.out.write(OK)
        self.out.close()
        self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)
        await asyncio.sleep(.05)
        await self.request()
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)
        self.assertTrue(self.connections.empty())

    async def test_final_rate_limit_not_retried(self):
        await self.connect()
        await self.request()
        reject = b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 12\r\nContent-Length: 0\r\n\r\n"
        self.out.write(reject)
        self.assertEqual(await wait(self.r.readexactly(len(reject))), reject)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.up.read(1), .05)
        self.assertTrue(self.connections.empty())
        self.w.write(GET)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)

    async def test_upload_eof_cannot_inject_second_response(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 2048\r\n\r\n")
        reject = b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 10\r\n\r\nx"
        self.out.write(reject)
        self.assertEqual(await wait(self.r.readexactly(len(reject))), reject)
        self.w.write_eof()
        self.assertEqual(await wait(self.r.read()), b"")
        self.assertEqual(await wait(self.up.read()), b"")

    async def test_ready_body_never_includes_next_request(self):
        await self.connect()
        header = POST + b"Content-Length: 4\r\n\r\n"
        self.w.write(header + b"body" + GET)
        self.up, self.out = await wait(self.connections.get())
        self.assertEqual(await wait(self.up.readexactly(len(header)+4)), header+b"body")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.up.read(1), .05)
        self.out.write(OK)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)
        self.out.write(OK)
        self.assertEqual(await wait(self.r.readexactly(2*len(OK))), OK*2)

    async def test_reader_without_buffer_hint(self):
        await self.connect()
        with patch.object(self.proxy,"ready_buffer",return_value=b""):
            await self.request(POST + b"Content-Length: 3\r\n\r\n")
            self.w.write(b"abc")
            self.assertEqual(await wait(self.up.readexactly(3)), b"abc")
            self.out.write(OK)
            self.assertEqual(await wait(self.r.readexactly(len(OK))), OK)

    async def test_cancel_idle_sse(self):
        await self.connect()
        await self.request()
        self.out.write(SSE)
        self.assertEqual(await wait(self.r.readuntil(END)), SSE)
        self.w.close()
        self.assertEqual(await wait(self.up.read()), b"")
        await wait(asyncio.gather(*self.handlers))

    async def test_cancel_handler_cleans_up_both_sockets(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 1024\r\n\r\n")
        task = self.handlers.pop()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await wait(task)
        self.assertEqual(await wait(self.up.read()), b"")
        self.assertEqual(await wait(self.r.read()), b"")

    async def test_early_429_while_upload_pending(self):
        await self.connect()
        await self.request(POST + b"Content-Length: 2048\r\n\r\n")
        reject = b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 12\r\nContent-Length: 0\r\n\r\n"
        self.out.write(reject)
        self.assertEqual(await wait(self.r.read()), reject)
        self.assertEqual(await wait(self.up.read()), b"")
        self.assertTrue(self.connections.empty())

    async def test_ambiguous_framing_never_connects(self):
        await self.connect()
        self.w.write(POST + b"Content-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n")
        self.assertIn(b"400 Bad Request", await wait(self.r.read()))
        self.assertTrue(self.connections.empty())

    async def test_invalid_content_length(self):
        await self.connect()
        self.w.write(POST + b"Content-Length: -1\r\n\r\n")
        self.assertIn(b"400 Bad Request", await wait(self.r.read()))
        self.assertTrue(self.connections.empty())

    async def test_duplicate_length_rejected(self):
        await self.connect()
        self.w.write(POST + b"Content-Length: 4\r\nContent-Length: 4\r\n\r\n")
        self.assertIn(b"400 Bad Request", await wait(self.r.read()))
        self.assertTrue(self.connections.empty())

    async def test_upstream_malformed_framing(self):
        await self.connect()
        await self.request()
        self.out.write(b"HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n")
        self.assertIn(b"502 Bad Gateway", await wait(self.r.read()))
        self.assertEqual(await wait(self.up.read()), b"")

    async def test_forbidden_framing_trailer(self):
        await self.connect()
        await self.request(POST + b"Transfer-Encoding: chunked\r\n\r\n")
        self.w.write(b"0\r\nContent-Length: 4\r\n\r\n")
        self.assertIn(b"400 Bad Request", await wait(self.r.read()))
        self.assertEqual(await wait(self.up.read()), b"0\r\n")

    async def test_head_reuses_connection_without_waiting_for_body(self):
        await self.connect()
        await self.request(GET.replace(b"GET ", b"HEAD "))
        reply = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n"
        self.out.write(reply)
        self.assertEqual(await wait(self.r.readuntil(END)), reply)
        self.w.write(GET)
        self.assertEqual(await wait(self.up.readuntil(END)), GET)

    async def test_invalid_chunk(self):
        await self.connect()
        await self.request(POST + b"Transfer-Encoding: chunked\r\n\r\n")
        self.w.write(b"wat\r\n")
        self.assertIn(b"400 Bad Request", await wait(self.r.read()))
        self.assertEqual(await wait(self.up.read()), b"")

    async def test_close_delimited_response(self):
        await self.connect()
        await self.request()
        data = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhello"
        self.out.write(data)
        await self.out.drain()
        self.out.close()
        self.assertEqual(await wait(self.r.read()), data)

    async def test_truncated_stream_does_not_fabricate_success(self):
        await self.connect()
        await self.request()
        self.out.write(SSE + EVENT)
        self.out.close()
        self.assertEqual(await wait(self.r.read()), SSE + EVENT)


if __name__ == "__main__":
    unittest.main()
