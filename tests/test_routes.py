import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from route_metrics import snapshot


def event(**updates):
    row = dict(event="request_routed", time="2026-12-17T01:02:03.456781234+07:00",
               status=200, outcome="success", stream=True, duration_ms=87,
               attempts=1, legs="anon:200:76ms@warp:2001:db8:1234::/64", out=16)
    return json.dumps({**row, **updates}).encode() + b"\n"


class TestRoutes(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.log = Path(scratch.name) / "proxy.log"

    def sample(self, *rows, limit=100, threshold=2):
        self.log.write_bytes(b"".join(rows))
        return snapshot(self.log, limit, threshold)

    def test_429_recovered_and_unrecovered(self):
        data = self.sample(event(attempts=2, duration_ms=4558,
                                 legs="anon:429:1909ms@warp:fake anon:200:2123ms@direct"),
                           event(status=429, outcome="client_error", legs="anon:429:1001ms@warp:fake"))
        self.assertEqual([data[k] for k in ("count", "successes", "limited", "recovered",
                                             "retries", "failures", "streams", "streak")],
                         [2, 1, 2, 1, 1, 1, 2, 1])
        self.assertEqual(data["routes"], [
            dict(route="direct", attempts=1, successes=1, limited=0, network=0, median_ms=2123),
            dict(route="warp", attempts=2, successes=0, limited=2, network=0, median_ms=1455)])
        self.assertEqual(data["events"][1], dict(time="01:02:03", status=200, route="direct",
                         attempts=2, ms=4558, severity="warn", limited=True, cancelled=False))
        self.assertEqual(data["events"][0]["severity"], "error")

    def test_network_retries(self):
        data = self.sample(event(attempts=4, duration_ms=24500, legs=(
            "anon:timeout:10001ms@warp:private anon:transport:10003ms@warp:private "
            "anon:429:999ms@warp:private anon:200:2000ms@warp:private")),
            event(attempts=2, legs="unparsed anon:200:87ms@direct"))
        self.assertEqual((data["network"], data["retry_ms"], data["incomplete"]), (2, 21003, 1))
        self.assertEqual(data["routes"][1]["network"], 2)
        self.assertEqual(data["routes"][1]["attempts"], 4)
        self.assertNotIn("private", json.dumps(data))

    def test_stream_interruption_cancel_and_streak(self):
        interrupted = event(outcome="interrupted")
        cancelled = event(status=499, outcome="client_error")
        data = self.sample(interrupted, event(), interrupted, cancelled, interrupted,
                           event(status=0, outcome="client_cancelled", attempts=0, legs=""))
        self.assertEqual((data["cancelled"], data["failures"], data["streak"]), (2, 3, 2))
        self.assertTrue(data["alert"])
        self.assertEqual(data["events"][0]["severity"], "warn")
        self.assertEqual(data["events"][1]["severity"], "error")
        self.assertFalse(snapshot(self.log, 100, 3)["alert"])
        self.assertEqual(self.sample(interrupted, interrupted, event())["streak"], 0)

    def test_fixed_categories_and_redaction(self):
        rows = [event(legs="anon:200:10ms@" + kind, secret="private", session="private")
                for kind in ("tor:private", "warp:private", "direct", "proxy:private",
                             "socks5h://user:private@hidden.invalid", "unknown-private", "malformed")]
        data = self.sample(*rows)
        self.assertEqual([r["route"] for r in data["routes"]],
                         ["custom", "direct", "other", "tor", "warp"])
        self.assertEqual(data["events"][0]["route"], "other")
        for needle in ("private", "hidden.invalid", "secret", "session", "anon", "db8"):
            self.assertNotIn(needle, json.dumps(data))

    def test_invalid_rows_and_unavailable(self):
        self.assertEqual(snapshot(self.log, 10, 1)["state"], "unavailable")
        out = self.sample(b"{\n[]\n\xff\n", event(status=True), event(status="200"),
                          event(duration_ms=-1), event(attempts=-2), event(legs={}),
                          event(duration_ms=10**400), event(attempts=10**400),
                          event(time="sensitive"), event(event="unrelated"), b'{"status":')
        self.assertEqual(out["state"], "empty")
        self.assertIsNone(out["median_ms"])
        for size, threshold in [(True, 2), (0, 1), (2, 0), (10, "2")]:
            with self.assertRaises(ValueError):
                snapshot(self.log, size, threshold)

    def test_bounded_tail_and_nearest_rank(self):
        data = self.sample(event(), b"x" * (1024 * 1024 + 1) + b"\n",
                           *(event(duration_ms=i, stream=False) for i in range(1, 21)),
                           b"not json\n" + event(event="catalog_refreshed") + b'{"event":')
        self.assertEqual((data["state"], data["count"], data["streams"]), ("ready", 20, 0))
        self.assertEqual((data["median_ms"], data["p95_ms"]), (10.5, 19))
        self.assertEqual([e["ms"] for e in data["events"]], list(range(20, 5, -1)))
        self.assertEqual(snapshot(self.log, 3, 1)["median_ms"], 19)
