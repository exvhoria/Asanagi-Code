import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import quota_guard
from session_metrics import snapshot


class Sessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "test.db"
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.executescript("""
            CREATE TABLE session_v2(id, directory, title, time_archived, time_updated);
            CREATE TABLE session_message(session_id, seq, type, time_created, data);
        """)

    def add(self, sid, finish="stop", *, delay=500, output=400, provider="asanagi",
            role="assistant", seq=0, kind="reasoning", quota=False):
        data = dict(model={"providerID": provider}, finish=finish,
                    time=dict(created=100, streamed=delay+2100, completed=delay+2500),
                    tokens=dict(output=output, reasoning=100),
                    content=[dict(type=kind, time=dict(created=100+delay), text="private-body")])
        if finish == "error" or quota:
            data["error"] = {"type": "provider.quota" if quota else "other"}
        self.con.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                         (sid, seq, role, seq, json.dumps(data)))
        self.con.commit()

    def test_current_committed_wal(self):
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA wal_autocheckpoint=0")
        self.add("one")
        wal = Path(str(self.db) + "-wal")
        before = self.db.read_bytes(), wal.read_bytes()
        self.assertEqual(snapshot(self.db, 25)["count"], 1)
        self.assertEqual(before, (self.db.read_bytes(), wal.read_bytes()))

    def test_timing(self):
        self.add("private-id", provider="opencode-unlimited-proxy")
        self.add("private-id", "tool-calls", delay=700, output=150)
        self.add("private-id", "stop", provider="opencode")
        self.add("private-id", role="user")
        before = self.db.read_bytes()
        self.assertEqual(snapshot(self.db, 50), dict(
            state="ready", count=2, first_ms=600, p95_ms=700, stream_ms=2600, tps=250,
            tool_ms=400, pairs=0, gap_ms=None, stalls=0, errors=0, recovered=0, pending=0))
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(snapshot(self.db, 2)["state"], "empty")

    def test_adjacent_tool_turns(self):
        for sid in ["a", "b", "c", "d"]:
            for seq, t in [(1,0), (3,122000)]:
                data = dict(model=dict(providerID="asanagi", id="m", variant="max"),
                            time=dict(created=t,streamed=t+500,completed=t+600),
                            finish="tool-calls", content=[dict(time=dict(created=t+100))])
                if sid == "d" and seq == 3:
                    data["model"]["id"] = "other"
                self.con.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                                 (sid,seq,"assistant",t,json.dumps(data)))
                if sid == "b" and seq == 1:
                    self.add(sid, role="user", seq=2)
                if sid == "c" and seq == 1:
                    self.add(sid, "error", seq=2)
        self.con.commit()
        result = snapshot(self.db, 25)
        self.assertEqual((result["pairs"], result["gap_ms"], result["stalls"]), (1,121400,1))

    def test_capped_recovery(self):
        self.add("done", "error")
        self.add("done", "error")
        self.add("done")
        self.add("open", "error")
        self.add("open", provider="opencode")
        self.add("open", role="user")
        self.add("open", "cancelled")
        self.add("again", "error")
        self.add("again")
        self.add("again", "error")
        result = snapshot(self.db, 50)
        self.assertEqual([result[k] for k in ("errors", "pending", "recovered")], [5, 2, 1])
        self.assertEqual(snapshot(self.db, 1)["pending"], 1)
        self.assertIsNone(snapshot(self.db, 1)["first_ms"])

    def test_missing_and_invalid(self):
        path = self.root / "missing?mode=rw"
        self.assertEqual(snapshot(path, 5)["state"], "unavailable")
        self.assertFalse(path.exists())
        path.write_text("invalid")
        self.assertEqual(snapshot(path, 5)["state"], "unavailable")
        self.assertEqual(snapshot(self.db, True)["state"], "unavailable")
        self.con.execute("INSERT INTO session_message VALUES ('fake',1,'assistant',1,'{')")
        self.add("bad-time", delay=-1)
        self.add("tool", kind="tool")
        result = snapshot(self.db, 5)
        self.assertEqual(result["count"], 1)
        self.assertIsNone(result["tps"])

    def test_guard_only_current_quota_errors(self):
        for sid in ("current", "done", "archived", "ses_probe1", "test", "other", "user"):
            self.con.execute("INSERT INTO session_v2 VALUES (?,?,?,?,1)",
                             (sid, self.root.as_posix(), "IP probe" if sid == "test" else "",
                              1 if sid == "archived" else None))
            self.add(sid, "error", quota=sid != "other")
        self.add("done", "stop", seq=2, quota=True)
        self.add("user", role="user", seq=1)
        guard = quota_guard.Guard(gw=self.root, home=self.root, db=self.db)
        self.assertEqual(guard._stuck_sessions(), [("current", str(self.root))])
