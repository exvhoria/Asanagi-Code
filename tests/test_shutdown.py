"""Exercise only the serve --webui launcher block in an isolated terminal."""
import fcntl
import os
from pathlib import Path
import pty
import signal
import subprocess
import tempfile
import termios
import time
import unittest


LAUNCHER = (Path(__file__).resolve().parents[1] / "asanagi-launcher").read_text()
HELPERS = LAUNCHER[LAUNCHER.index("start_webui_bg() {"):LAUNCHER.index("# ---- command routing")]
DISPATCH = LAUNCHER[LAUNCHER.index("# ---- run the TUI"):]
RUN = """
set -e
WEBUI_MODE=1 WEBUI_CHILD_PID= WEBUI_SERVE_PID= WEBUI_STOP_STATUS=
GW="$PWD" BIN="$PWD/fake" HOME="$PWD" WEBUI_PORT=9999 DB_FILE=unused
PASSTHROUGH=(serve "spaced argument")
webui_script() { echo "$PWD/fake"; }
webui_healthz() { [[ $CASE == reuse || -e webui.port ]]; }
""" + HELPERS + DISPATCH

FAKE = '''#!/usr/bin/env python3
import os, signal, sys, time
from pathlib import Path
panel = sys.argv[1] != 'serve'
role = 'panel' if panel else 'server'
def record(event):
    with open('events', 'a') as out:
        print(role, event, file=out)
def finish(sig, frame):
    record(signal.Signals(sig).name)
    time.sleep(0.15)
    record('drained')
    sys.exit(0)
for sig in signal.SIGINT, signal.SIGTERM, signal.SIGHUP:
    signal.signal(sig, finish)
if panel:
    assert sys.argv[-1] == os.environ['ENV_MODE']
    if os.environ['CASE'] != 'startup':
        Path('webui.port').write_text('9999')
else:
    assert sys.argv[2:] == ['spaced argument']
record('ready')
if not panel and os.environ['CASE'] == 'normal':
    sys.exit(7)
time.sleep(6)
record('timeout')
'''


def controlling_terminal():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class ShutdownTests(unittest.TestCase):
    def exercise(self, mode, case, sig, status):
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "fake"
            fake.write_text(FAKE)
            fake.chmod(0o700)
            events = fake.with_name("events")
            events.touch()
            master, slave = pty.openpty()
            try:
                proc = subprocess.Popen(
                    ["bash", "-c", RUN], cwd=directory, preexec_fn=controlling_terminal,
                    stdin=slave, stdout=slave, stderr=slave,
                    env=dict(PATH=os.environ["PATH"], CASE=case, ENV_MODE=mode),
                )
                def expect(marker):
                    deadline = time.monotonic() + 4
                    while marker not in events.read_text():
                        self.assertIsNone(proc.poll(), events.read_text())
                        self.assertLess(time.monotonic(), deadline, events.read_text())
                        time.sleep(0.01)
                if sig:
                    first = "panel" if case == "startup" else "server"
                    expect(first + " ready")
                    if sig == signal.SIGINT:
                        os.write(master, b"\x03")
                    else:
                        proc.send_signal(sig)
                    expect(first + " SIGTERM")
                    os.write(master, b"\x03")
                    proc.send_signal(signal.SIGTERM)
                rc = proc.wait(timeout=5)
                os.set_blocking(master, False)
                output = os.read(master, 8192) if rc != status else b""
                self.assertEqual(rc, status, (events.read_text(), output))
                expected = [] if case == "reuse" else ["panel ready"]
                if case != "startup":
                    expected.append("server ready")
                    if sig:
                        expected += ["server SIGTERM", "server drained"]
                if case != "reuse":
                    expected += ["panel SIGTERM", "panel drained"]
                self.assertEqual(events.read_text().splitlines(), expected)
            finally:
                os.close(master)
                os.close(slave)

    def test_ctrl_c_drain(self):
        self.exercise("proot", "interrupt", signal.SIGINT, 130)

    def test_term_drain(self):
        self.exercise("termux", "interrupt", signal.SIGTERM, 143)

    def test_hup_reused_panel(self):
        self.exercise("proot", "reuse", signal.SIGHUP, 129)

    def test_panel_startup_interrupt(self):
        self.exercise("termux", "startup", signal.SIGINT, 130)

    def test_normal_exit_preserves_status(self):
        self.exercise("termux", "normal", None, 7)

    def test_stale_pid_ignored(self):
        cmd = HELPERS + '\nkill() { echo unsafe; }\nstop_webui_child "$BASHPID"'
        self.assertEqual(subprocess.check_output(["bash", "-c", cmd]), b"")


if __name__ == "__main__":
    unittest.main()
