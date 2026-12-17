"""Browser integration fixture. No live processes, providers, settings or state."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
from types import SimpleNamespace

TESTS = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("panel", TESTS.parent / "gateway/asanagi-webui.py")
ui = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ui)


def stub(gw):
    def status():
        return dict(gateway={"ready": True, "status": "ok", "private": "fixture-secret"},
                    db={"path": "fixture-secret"}, tor={}, method="auto", desired="auto",
                    last_error="", activity=[], features={})

    log = gw / "proxy.log"
    with log.open("w") as f:
        for i in range(32):
            code = 503 if i >= 30 else 200
            line = dict(time="2026-12-17T13:25:33Z", event="request_routed", status=code,
                        duration_ms=1200, attempts=3, stream=True,
                        legs=f"anon:transport:150ms@warp:private anon:429:300ms@warp:fixture-secret anon:{code}:600ms@direct",
                        outcome="success" if code == 200 else "upstream_error")
            print(json.dumps(line), file=f)
    db = gw / "fixture.db"
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE session_message(session_id, seq, type, time_created, data)")
        data = dict(model={"providerID": "asanagi", "id":"model"}, finish="tool-calls",
                    time=dict(created=100, streamed=2600, completed=3000),
                    tokens=dict(output=400, reasoning=100),
                    content=[dict(type="reasoning", time=dict(created=600), text="fixture-secret")])
        con.execute("INSERT INTO session_message VALUES ('fixture-secret',1,'assistant',1,?)",
                    (json.dumps(data),))
        data.update(time=dict(created=124600, streamed=127100, completed=127500), finish="stop")
        data["content"][0]["time"]["created"]=125100
        con.execute("INSERT INTO session_message VALUES ('fixture-secret',2,'assistant',2,?)", (json.dumps(data),))
        con.commit()
    finally:
        con.close()
    guard = ui.quota_guard.Guard(gw=gw, db=db, home=gw)
    (gw / "egress-method.active").write_text("auto")
    (gw / "egress-method").write_text("auto")
    guard.status_snapshot = status
    return guard


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        panel = ui.Panel(stub(Path(tmp)), 0)
        def network(gw):
            restarted = (gw / "restarted").is_file()
            return dict(launch_method="auto", pid=43 if restarted else 42,
                        started=1700000000 + int(restarted), verified=True,
                        warp_pool=not restarted, tor_fallback=not restarted, strip_bound=True)
        ui.diagnostics.network = network
        with ui.build_server(panel, 0) as server:
            panel.port = server.server_port
            assert server.server_address[0] == "127.0.0.1" and panel.port > 1024
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                env = dict(HOME=tmp, TMPDIR=tmp, PATH=os.defpath, LANG="C.UTF-8")
                for key in ("PLAYWRIGHT_CORE", "CHROME_BIN"):
                    if os.getenv(key):
                        env[key] = os.environ[key]
                subprocess.run([os.getenv("NODE_BIN", "node"), TESTS / "browser.cjs",
                                str(panel.port), tmp], env=env, check=True, cwd=tmp)
            finally:
                server.shutdown()
                thread.join()
