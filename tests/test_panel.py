import concurrent.futures
import http.client
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("panel", ROOT / "gateway" / "asanagi-webui.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
diag = ui.diagnostics


class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.gw = Path(cls.tmp.name)
        cls.guard = ui.quota_guard.Guard(gw=cls.gw, home=cls.gw)
        cls.guard.restart_gateway = lambda **kw: cls.fail("no gateway actions")
        cls.panel = ui.Panel(cls.guard, 0, "http://user:private@host.invalid")
        cls.server = ui.build_server(cls.panel, 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, args=(.02,))
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        for name in ("diagnostics.json", "features.json", "features.active", "proxy.log"):
            (self.gw / name).unlink(missing_ok=True)
        self.panel.dashboard = diag.Dashboard(self.guard)
        self.file = self.gw / "diagnostics.json"

    def request(self, data=None, path="/api/diagnostics", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.panel.port, timeout=5)
        try:
            conn.request("GET" if data is None else "POST", path,
                         None if data is None else json.dumps(data),
                         {"Content-Type": "application/json", **(headers or {})})
            resp = conn.getresponse()
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def edit(self, **changes):
        status, data = self.request()
        self.assertEqual(status, 200)
        return {"revision": data["revision"], "settings": dict(data["settings"], **changes)}

    def test_off_no_log_reads(self):
        with patch.object(diag.route_metrics, "snapshot", side_effect=AssertionError):
            status, data = self.request()
            self.assertEqual(status, 200)
            self.assertNotIn("traffic", data)
            self.assertFalse(self.file.exists())

    def test_persistence_and_reload(self):
        payload = self.edit(enabled=True, limit=25, threshold=2, resources=True,
                            sessions=True, interval=60)
        self.assertEqual(self.request(payload)[0], 200)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.panel.dashboard = diag.Dashboard(self.guard)
        data = self.request()[1]
        self.assertEqual(data["settings"], payload["settings"])
        self.assertEqual(data["traffic"]["state"], "unavailable")
        self.assertEqual(data["sessions"]["state"], "unavailable")
        self.assertEqual(len(data["services"]), 4)
        self.assertFalse((self.gw / "features.json").exists())
        self.assertFalse((self.gw / "config.json").exists())

    def test_invalid(self):
        for key, value in (("limit", True), ("limit", -1), ("enabled", 1),
                           ("resources", "true"), ("threshold", 3.0), ("interval", 1),
                           ("unknown", "private")):
            code, result = self.request(self.edit(**{key: value}))
            self.assertEqual(code, 400)
            self.assertNotIn("private", str(result))
        self.assertEqual(self.request({})[0], 400)
        self.assertFalse(self.file.exists())

    def test_storage_failure_is_not_success(self):
        self.request(self.edit(limit=25))
        before = self.file.read_bytes()
        with patch.object(diag.os, "replace", side_effect=OSError("private")):
            code, result = self.request(self.edit(enabled=True))
        self.assertEqual(code, 500)
        self.assertNotIn("private", str(result))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.gw.iterdir()), [self.file])

    def test_malformed_disk_file_preserved(self):
        payload = self.edit(enabled=True)
        self.file.write_text("{private")
        for data in (None, payload):
            code, obj = self.request(data)
            self.assertEqual(code, 400)
            self.assertNotIn("private", str(obj))
        self.assertEqual(self.file.read_text(), "{private")

    def test_cas(self):
        edits = [self.edit(enabled=True), self.edit(limit=250)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(code for code,_ in pool.map(self.request, edits)), [200,409])
        self.assertIn(json.loads(self.file.read_text()), [e["settings"] for e in edits])

    def test_access(self):
        for headers in ({"Host":"bad.invalid"}, {"Origin":"https://bad.invalid"}):
            self.assertEqual(self.request(headers=headers)[0], 403)
        self.assertEqual(self.request(self.edit(), headers={"Content-Type":"text/plain"})[0], 415)
        self.assertTrue(self.request(path="/healthz")[1]["ok"])
        self.assertEqual(self.request(path="/api/meta")[1]["engine_admin"], "")

    def test_status_privacy(self):
        fake = {"gateway": {"ready": True, "status": "ok", "headers":"private",
                            "warp":{"status":"ready","active":2,"url":"private"}},
                "db":{"path":"private"}, "tor":{"exit":"private"},
                "last_error":"private","desired":"private",
                "activity":["[2026-12-17 01:23:45] resume: failed private","private"]}
        with patch.object(self.guard,"status_snapshot",return_value=fake):
            code, data = self.request(path="/api/status")
        self.assertEqual(code, 200)
        self.assertNotIn("private",str(data))
        self.assertEqual(data["gateway"]["warp"]["active"],2)
        self.assertEqual(len(data["activity"]),1)

    def test_legacy_pending_network(self):
        path = self.gw / "features.json"
        path.write_text('{"extension":"private"}')
        with patch.object(self.panel, "_background", side_effect=AssertionError):
            code, obj = self.request({"key":"warp_pool","value":False}, "/api/features")
            self.assertEqual(code,200)
            self.assertTrue(obj["network_pending"])
            self.assertNotIn("private",str(obj))
            self.assertEqual(json.loads(path.read_text())["extension"],"private")
            self.assertTrue(self.panel.network_pending())
            marker = self.gw / "features.active"
            marker.touch()
            stamp = json.loads(path.read_text())["_network_saved_ns"] + 100000
            os.utime(marker, ns=(stamp,stamp))
            self.assertFalse(self.panel.network_pending())
            self.assertEqual(self.request({"key":"warp_pool","value":1}, "/api/features")[0],400)

    def test_activation_tracks_gateway_and_saved_values(self):
        route = self.gw / "egress-method"
        route.write_text("auto")
        self.addCleanup(route.unlink, missing_ok=True)
        (self.gw / "features.json").write_text('{"warp_pool":true,"tor_fallback":false}')
        health = dict(gateway=dict(ready=True, status="ok"), db={}, tor={},
                      desired="auto", last_error="", activity=[])
        net = dict(launch_method="auto", pid=42, started=100, verified=True,
                   warp_pool=True, tor_fallback=True, strip_bound=True)
        with patch.object(self.guard, "status_snapshot", return_value=health), \
             patch.object(diag, "network", return_value=net):
            def status():
                code, body = self.request(path="/api/status")
                self.assertEqual(code, 200)
                return body
            current = status()
            self.assertTrue(current["network_pending"])
            self.assertEqual(current["activation"]["tor_fallback"],
                             dict(state="pending", active=True, saved=False))
            self.assertEqual(current["activation"]["warp_pool"]["state"], "applied")
            net.update(pid=43, started=200, tor_fallback=False)
            current = status()
            self.assertFalse(current["network_pending"])
            self.assertEqual(current["activation"]["tor_fallback"]["state"], "applied")
            net.update(verified=False)
            self.assertEqual(status()["activation"]["warp_pool"]["state"], "unknown")
            health["gateway"]["ready"] = False
            self.assertEqual(status()["activation"]["route"]["state"], "unknown")

    def test_activation_distinguishes_overrides_and_explicit_routes(self):
        flags = dict(warp_pool=True, tor_fallback=True)
        net = dict(launch_method="auto", pid=42, verified=True, warp_pool=False,
                   tor_fallback=False, override="System WARP")
        rows = diag.activation(net, "auto", flags, True)
        self.assertEqual(rows["warp_pool"]["state"], "overridden")
        self.assertEqual(rows["tor_fallback"]["state"], "pending")
        net.update(launch_method="tor")
        rows = diag.activation(net, "tor", flags, True)
        self.assertEqual(rows["route"]["state"], "applied")
        self.assertEqual(rows["tor_fallback"]["state"], "inactive")
        self.assertIsNone(rows["tor_fallback"]["active"])

    def test_newer_generated_config_is_not_evidence_of_activation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "proxy.pid").write_text("17")
            (root / "17").mkdir()
            cfg = root / "config.method-auto.json"
            cfg.write_text('{"warp":{"enabled":true},"proxies":[]}')
            (root / "17/cmdline").write_bytes(b"/bin/opencode2api\\0-config\\0" + bytes(cfg) + b"\\0")
            with patch.object(diag, "_gateway_start", return_value=(17, cfg.stat().st_mtime - 5)):
                net = diag.network(root, root)
            self.assertFalse(net["verified"])
            row = diag.activation(net, "auto", {"warp_pool": True}, True)["warp_pool"]
            self.assertEqual(row, dict(state="unknown", active=None, saved=True))

    def test_method_pending_no_restart_and_compare_saved(self):
        desired = self.gw / "egress-method"
        active = self.gw / "egress-method.active"
        self.addCleanup(desired.unlink, missing_ok=True)
        self.addCleanup(active.unlink, missing_ok=True)
        active.write_text("auto")
        desired.write_text("auto")
        with patch.object(self.guard, "switch_method", side_effect=AssertionError), \
             patch.object(self.panel, "_background", side_effect=AssertionError):
            path = "/api/method"
            self.assertEqual(self.request({"method":"custom"},path)[0],400)
            self.assertEqual(self.request({"method":"unknown"},path)[0],400)
            code, body = self.request({"method":"direct","previous":"auto"},path)
            self.assertEqual(code,200)
            self.assertTrue(body["network_pending"])
            self.assertEqual(desired.read_text().strip(),"direct")
            self.assertEqual(active.read_text(),"auto")
            self.assertEqual(self.request({"method":"tor","previous":"auto"},path)[0],409)
            self.assertEqual(self.request({}, "/api/restart")[0],409)
            self.assertEqual(self.request({}, "/api/rotate")[0],409)
            for route in ["/api/resume","/api/clear-lockout","/api/rotate","/api/method","/api/features"]:
                self.assertEqual(self.request([],route)[0],400)
                self.assertEqual(self.request({},route,{"Content-Type":"text/plain"})[0],415)

    def test_feature_cas_and_storage_errors(self):
        path = "/api/features"
        payload = dict(key="auto_rotate",value=False, revision=diag.revision(ui.quota_guard.DEFAULT_FEATURES))
        with patch.object(diag.os, "replace", side_effect=OSError("private")):
            code, body = self.request(payload,path)
            self.assertEqual(code,500)
            self.assertNotIn("private", str(body))
            self.assertEqual(list(self.gw.iterdir()), [])
        self.assertEqual(self.request(payload,path)[0],200)
        self.assertFalse(ui.quota_guard.load_features(self.guard.features_path)["auto_rotate"])
        self.assertEqual(self.request(dict(payload,value=True),path)[0],409)
        self.assertFalse(ui.quota_guard.load_features(self.guard.features_path)["auto_rotate"])
        self.guard.features_path.write_text('{"session_strip":"private"}')
        code, body = self.request({"key":"auto_resume","value":True},path)
        self.assertEqual(code,400)
        self.assertNotIn("private", str(body))
        self.assertEqual(self.guard.features_path.read_text(),'{"session_strip":"private"}')

    def test_launch_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proxy = root/"14"
            gateway = root/"17"
            proxy.mkdir()
            gateway.mkdir()
            (root/"proxy.pid").write_text("17")
            (root/"strip-proxy.pid").write_text("14")
            cfg = root / "config.method-auto.json"
            cfg.write_text(json.dumps({"server_keys":["private"],"warp":{"enabled":False},
                "proxies":["socks5://127.0.0.1:9050","http://private:private@host"]}))
            (gateway / "cmdline").write_bytes(b"/bin/opencode2api\0-config\0"+bytes(cfg)+b"\0")
            cmd = b"python3\0-B\0"+bytes(root/"egress-strip-proxy.py")+b"\0"+"8123".encode()+b"\0"+"8125".encode()+b"\0"
            (proxy / "cmdline").write_bytes(cmd)
            status = diag.network(root,root)
            self.assertFalse(status["strip_bound"])
            self.assertFalse(status["warp_pool"])
            self.assertTrue(status["tor_fallback"])
            self.assertEqual(status["launch_method"],"auto")
            self.assertNotIn("private",str(status))
            (proxy/"cmdline").write_bytes(cmd+bytes(root/"features.json")+b"\0")
            self.assertTrue(diag.network(root,root)["strip_bound"])

    def test_old_feature_file_invalid(self):
        file = self.gw / "features.json"
        file.write_text("bad")
        self.assertEqual(self.request({"key":"auto_resume","value":False},"/api/features")[0],400)
        self.assertEqual(file.read_text(),"bad")


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.guard = ui.quota_guard.Guard(gw=self.root, binary=Path(__file__), home=self.root)

    def test_stale_session_is_not_resubmitted(self):
        with patch.object(self.guard, "_stuck_sessions", side_effect=[[("sid", "")],[]]), \
             patch.object(self.guard, "_run") as run:
            self.assertEqual(self.guard.resume_sessions(force=True),0)
            run.assert_not_called()

    def test_simultaneous_and_repeat_resume(self):
        def run(*args,**kwargs):
            self.assertEqual(self.guard.resume_sessions(force=True),0)
            return SimpleNamespace(stdout="private", returncode=0)
        with patch.object(self.guard,"_stuck_sessions",return_value=[("sid", str(self.root))]), \
             patch.object(self.guard,"_run",side_effect=run) as action:
            self.assertEqual(self.guard.resume_sessions(force=True),1)
            self.assertEqual(self.guard.resume_sessions(force=True),0)
            action.assert_called_once()
            self.assertNotIn("private",self.guard.log_path.read_text())

    def test_resume_failure_never_counts_success(self):
        with patch.object(self.guard,"_stuck_sessions",return_value=[("sid", str(self.root))]), \
             patch.object(self.guard,"_run",return_value=SimpleNamespace(returncode=1,stdout="private")):
            self.assertEqual(self.guard.resume_sessions(force=True),0)
            self.assertNotIn("private",self.guard.log_path.read_text())

    def test_pid_identity(self):
        (self.root/"proxy.pid").write_text("17")
        proc = self.root/"17"
        proc.mkdir()
        (proc/"cmdline").write_bytes(b"/bin/opencode2api\0private")
        (proc/"status").write_text("VmRSS: 2304 kB\nVmSwap: 1024 kB\n")
        row = diag.processes(self.root, self.root)[0]
        self.assertEqual((row["state"],row["rss_kib"],row["swap_kib"]),("present",2304,1024))
        (proc/"cmdline").write_bytes(b"other")
        self.assertEqual(diag.processes(self.root,self.root)[0]["state"],"mismatch")

    def test_recovered_fallback_does_not_trigger_repair(self):
        warning = '{"event":"warp_proxy_fallback","request_id":"tmp"}\n'
        final = '{"event":"request_routed","request_id":"tmp","outcome":"success","status":200}\n'
        log = self.guard.proxy_log
        log.write_text("")
        self.assertFalse(self.guard._detect_wall())
        with log.open("a") as f:
            f.write(warning + final)
        self.assertFalse(self.guard._detect_wall())
        with log.open("a") as f:
            f.write(warning + final.replace("tmp","different"))
        self.assertTrue(self.guard._detect_wall())
        with log.open("a") as f:
            f.write('{"status":429}\n' * 3)
        self.assertTrue(self.guard._detect_wall())
        self.assertFalse(self.guard._detect_wall())

    def test_route_selection_is_passive(self):
        self.assertEqual(self.guard.current_method(), "auto")
        (self.root / "egress-method").write_text("direct")
        self.assertEqual(self.guard.current_method(), "direct")
        (self.root / "egress-method.active").write_text("tor")
        self.assertEqual(self.guard.current_method(), "tor")
        config = self.root / "config.json"
        config.write_text('{"proxies":["direct"]}')
        self.assertFalse(self.guard.custom_available())
        config.write_text('{"proxies":["http://fixture.invalid:9999"]}')
        self.assertTrue(self.guard.custom_available())
        with patch.object(self.guard, "_run") as run:
            with self.assertRaises(ValueError):
                self.guard.switch_method("unsupported")
            run.assert_not_called()
