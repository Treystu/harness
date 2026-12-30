"""Memory-bound overrun keeps a live GUI page answering on port 8765.

Reproduced on Adam at 07:04:13Z: GUI PID 4916 crossed the supervisor memory
bound (1168 MB vs 862 MB) while its page still answered, the supervisor
stopped it, and a replacement listener came up as PID 26456.  A soft memory
bound must not take a working page away from the user.

Cure: when the bound is exceeded and GET / still returns 200, the supervisor
records the overrun in supervisor.log and state.json and keeps serving.  It
recycles only when the page stops answering.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")
PORT = 8765


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _http_get(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/", timeout=3) as resp:
        return resp.status, dict(resp.headers.items()), resp.read().decode(
            "utf-8", "replace")


@unittest.skipUnless(os.name == "nt" and POWERSHELL,
                     "Windows PowerShell required")
class MemoryBoundOverrunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.config = self.base / "config"
        self.supervisor = self.base / "supervisor"
        self.repo = self.base / "repo"
        self.config.mkdir()
        self.supervisor.mkdir()
        self.repo.mkdir()
        exe = self.repo / ".venv" / "Scripts" / "harness.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("stub", encoding="utf-8")
        (self.config / "desktop_token").write_text(
            "owner-token", encoding="utf-8")
        self.fake = self.base / "fake_http_server.py"
        self.fake.write_text(
            "import http.server, os, socketserver, sys\n"
            "class Handler(http.server.BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        body = ('<html><title>Harness</title>'\n"
            "                f'<body>pid={os.getpid()}</body></html>').encode()\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type', 'text/html; charset=utf-8')\n"
            "        self.send_header('X-Harness-Commit', 'abd04bac')\n"
            "        self.send_header('Content-Length', str(len(body)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(body)\n"
            "    def log_message(self, *args):\n"
            "        pass\n"
            "class Server(socketserver.ThreadingTCPServer):\n"
            "    allow_reuse_address = True\n"
            "httpd = Server(('127.0.0.1', int(sys.argv[1])), Handler)\n"
            "httpd.serve_forever()\n",
            encoding="utf-8",
        )
        broken = self.base / "broken-control.exe"
        broken.write_text("not an executable", encoding="utf-8")

    def test_overrun_records_and_keeps_page_answering_on_8765(self):
        if _port_open(PORT):
            self.fail("port 8765 is already in use; stop the live service first")
        control_port = _free_port()
        proc = subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT),
             "-Repo", str(self.repo), "-SupervisorDir", str(self.supervisor),
             "-ConfigDir", str(self.config), "-Port", str(PORT),
             "-MemoryBoundMb", "1", "-CycleSeconds", "1",
             "-ServerExe", sys.executable,
             "-ServerArgumentsTemplate", f'"{self.fake}" {{port}}',
             "-ControlExe", str(self.base / "broken-control.exe"),
             "-ControlRepo", str(ROOT), "-ControlPort", str(control_port),
             "-RunForSeconds", "12"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self._stop_process, proc)
        state_path = self.supervisor / "state.json"
        log_path = self.supervisor / "supervisor.log"
        deadline = time.time() + 14
        first_pid = None
        saw_overrun = False
        while time.time() < deadline and proc.poll() is None:
            state = None
            if state_path.exists():
                try:
                    state = json.loads(
                        state_path.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    state = None
            log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            if first_pid is None and state and int(state.get("gui_pid") or 0) > 0:
                first_pid = int(state["gui_pid"])
            if first_pid and "BOUND overrun" in log and "action=keep_serving" in log:
                saw_overrun = True
                break
            time.sleep(0.1)
        self.assertIsNotNone(first_pid, "supervisor did not start the GUI")
        self.assertTrue(
            saw_overrun,
            "supervisor did not record the memory-bound overrun on the live page")
        # The page must still answer on the real port 8765 from the same PID.
        status, headers, body = _http_get(PORT)
        self.assertEqual(status, 200)
        self.assertIn("<title>Harness</title>", body)
        self.assertIn(f"pid={first_pid}", body)
        self.assertEqual(headers.get("X-Harness-Commit"), "abd04bac")
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        log = log_path.read_text(encoding="utf-8")
        self.assertIn("page=200 action=keep_serving", log)
        self.assertNotIn("reason=memory_bound", log)
        state = json.loads(state_path.read_text(encoding="utf-8-sig"))
        self.assertGreaterEqual(int(state.get("overruns_total") or 0), 1)
        self.assertEqual(state.get("last_bound_action"), "keep_serving")
        self.assertGreaterEqual(int(state.get("last_overrun_ws_mb") or 0), 2)
        self.assertEqual(int(state.get("last_overrun_bound_mb") or 0), 1)
        self.assertEqual(state.get("served_commit"), "abd04bac")
        self.assertEqual(state.get("port"), PORT)
        self.assertFalse(_port_open(PORT), "test supervisor left port 8765 open")

    def _stop_process(self, proc):
        if proc.poll() is None:
            proc.kill()
            try:
                proc.communicate(timeout=10)
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
