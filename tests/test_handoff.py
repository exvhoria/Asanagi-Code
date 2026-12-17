import importlib.util, json, os, socket, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
SRC=Path(__file__).resolve().parents[1]/'gateway'
class Handoff(unittest.TestCase):
    def test_listener(self):
        spec=importlib.util.spec_from_file_location('ui', SRC/'asanagi-webui.py')
        ui=importlib.util.module_from_spec(spec);spec.loader.exec_module(ui)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));s.listen()
            fd=os.dup(s.fileno())
            with patch.dict(os.environ,ASANAGI_LISTEN_FD=str(fd)):
                with ui.build_server(SimpleNamespace(),s.getsockname()[1]) as srv:
                    self.assertEqual(srv.socket.fileno(),fd)
                    self.assertEqual(srv.server_port,s.getsockname()[1])
                    self.assertNotIn('ASANAGI_LISTEN_FD',os.environ)
    def test_installer_includes_panel_dependencies(self):
        script = (SRC.parent / "install.sh").read_text()
        for name in ("diagnostics.py", "diagnostics.html", "route_metrics.py", "session_metrics.py",
                     "quota_guard.py", "asanagi-webui.py", "egress-strip-proxy.py"):
            self.assertIn(f'dl "$REPO/gateway/{name}" "$GW/{name}"', script)
            self.assertTrue((SRC/name).is_file())

    def test_launcher_hash(self):
        # Execute just the pure hash function against a dummy file.
        text=(SRC/'gateway-launch.sh').read_text()
        fn=text[text.index('feature_hash() {'):text.index('features_changed() {')]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'features.json'
            for a in (True,False):
                for b in (True,False):
                    path.write_text(json.dumps(dict(warp_pool=a,tor_fallback=b)))
                    out=subprocess.check_output(['bash','-c',fn+'\nfeature_hash'],env={'FEATURES':str(path),'PATH':os.environ['PATH']})
                    self.assertEqual(json.loads(out),dict(tor_fallback=b,warp_pool=a))
