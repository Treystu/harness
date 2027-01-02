"""Windows status-icon regressions: open target, stopped state, stop wait.

Runs only on Windows where Windows PowerShell and WinForms are the status-icon
runtime. The non-UI modes exercise the same helper functions the tray uses.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _run_script(*args, env=None):
    completed = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(SCRIPT), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, env=env,
    )
    return completed


@unittest.skipUnless(os.name == "nt" and POWERSHELL, "Windows PowerShell required")
class WindowsStatusIconTests(unittest.TestCase):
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

    def _write_state(self, *, port, mcp_ok=True, updated_at=None):
        stamp = updated_at or datetime.now(timezone.utc).isoformat()
        (self.supervisor / "state.json").write_text(json.dumps({
            "supervisor_pid": 1234,
            "updated_at": stamp,
            "cycle": 1,
            "gui_pid": 5678,
            "gui_ws_mb": 10,
            "bound_mb": 512,
            "free_ram_mb": 2048,
            "total_ram_mb": 8192,
            "free_disk_mb": 4096,
            "starts_total": 1,
            "restarts_total": 0,
            "bound_breaches_total": 0,
            "served_commit": "abc123",
            "mcp_ok": mcp_ok,
            "mcp_tools": 33 if mcp_ok else 0,
            "port": port,
            "canonical_path": str(self.repo),
        }), encoding="utf-8")

    def test_open_target_is_the_shortcut_file_not_its_ini_text(self):
        shortcut = self.config / "gui-open.url"
        shortcut.write_text(
            "[InternetShortcut]\r\nURL=http://127.0.0.1:8765/#dummy-token\r\n",
            encoding="utf-8",
        )
        result = _run_script(
            "-OpenTargetPath", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", self.repo,
            "-Port", 8765,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout.strip()
        self.assertEqual(
            os.path.normcase(str(Path(output).resolve())),
            os.path.normcase(str(shortcut.resolve())),
        )
        self.assertNotIn("[InternetShortcut]", output)
        self.assertNotIn("dummy-token", output)

    def test_stopped_port_cannot_report_stale_green_mcp(self):
        port = _free_port()
        self._write_state(port=port, mcp_ok=True)
        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", self.repo,
            "-Port", port,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertFalse(snapshot["running"])
        self.assertFalse(snapshot["gui"])
        self.assertFalse(snapshot["mcp"])
        self.assertEqual(snapshot["tools"], 0)

    def test_running_port_with_fresh_state_reports_green_surfaces(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        self.addCleanup(listener.close)
        self._write_state(port=port, mcp_ok=True)
        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", self.repo,
            "-Port", port,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertTrue(snapshot["running"])
        self.assertTrue(snapshot["gui"])
        self.assertTrue(snapshot["mcp"])
        self.assertEqual(snapshot["tools"], 33)

    def test_old_state_does_not_report_green_mcp(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        self.addCleanup(listener.close)
        self._write_state(
            port=port, mcp_ok=True,
            updated_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
        )
        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", self.repo,
            "-Port", port,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertFalse(snapshot["state_fresh"])
        self.assertFalse(snapshot["mcp"])
        self.assertFalse(snapshot["supervisor"])

    def test_snapshot_cli_row_uses_repo_exe_or_path(self):
        # Parity with web service_control.snapshot() (#1195 defect 3): repo
        # .venv harness.exe OR harness on PATH; Supervisor uses state freshness.
        port = _free_port()
        self._write_state(port=port)
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        system_path = os.pathsep.join([
            str(self.base / "empty-bin"), system_root,
            os.path.join(system_root, "System32"),
        ])
        (self.base / "empty-bin").mkdir(exist_ok=True)
        env = dict(os.environ)
        env["PATH"] = system_path
        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", self.repo,
            "-Port", port, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertTrue(snapshot["cli"], "repo venv harness.exe must count as CLI")
        self.assertTrue(snapshot["supervisor"])
        self.assertEqual(snapshot["supervisor"], snapshot["state_fresh"])

        other_repo = self.base / "repo-path"
        other_repo.mkdir()
        bindir = self.base / "bin"
        bindir.mkdir()
        (bindir / "harness.cmd").write_text("@echo off\r\n", encoding="utf-8")
        env_path = dict(os.environ)
        env_path["PATH"] = os.pathsep.join([
            str(bindir), system_root, os.path.join(system_root, "System32"),
        ])
        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", other_repo,
            "-Port", port, env=env_path,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertTrue(snapshot["cli"], "harness on PATH must count as CLI")

        result = _run_script(
            "-SnapshotJson", "-ConfigDir", self.config,
            "-SupervisorDir", self.supervisor, "-Repo", other_repo,
            "-Port", port, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertFalse(snapshot["cli"], "missing repo exe and PATH harness is off")

    def test_one_entrypoint_owns_supervisor_and_tray(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("NotifyIcon", text)
        self.assertIn("Invoke-SupervisorCycle", text)
        self.assertIn("Start-HarnessServer", text)
        self.assertNotIn("Harness-Status-Tray", text)
        no_json = text[text.index("if (-not $line) {"):text.index("MCP probe no-json")]
        self.assertIn("$script:mcpOk = $false", no_json)
        self.assertIn("$script:mcpTools = 0", no_json)
        # #1183 follow-up: the tray icon is really shown while the service
        # runs, its menu carries every control, and the web control requests
        # share the same handlers as the tray menu items.
        for label in ("Open Harness GUI", "Start Harness", "Stop Harness",
                      "Restart Harness", "Exit Harness"):
            self.assertIn(label, text, label)
        self.assertIn("$tray.Icon = New-Icon", text)
        self.assertIn("$tray.Visible = $true", text)
        self.assertIn("[System.Windows.Forms.Application]::Run()", text)
        self.assertIn("Invoke-OpenGui", text)
        self.assertIn("Invoke-ExitHarness", text)
        self.assertIn("Supervisor: unknown", text)
        # #1192 E25 parity: the tray menu carries the same Commit row as the web
        # GUI popover, so both surfaces show the same seven rows.
        self.assertIn("$itemCommit = $menu.Items.Add('Commit: -')", text)
        self.assertIn("$itemCommit.Text = 'Commit: ' + $commitText", text)

    def test_headless_service_starts_and_stops_the_server_in_one_process(self):
        port = _free_port()
        fake = self.base / "fake_server.py"
        fake.write_text(
            "import socket, sys, time\n"
            "s = socket.socket()\n"
            "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
            "s.bind(('127.0.0.1', int(sys.argv[1])))\n"
            "s.listen(5)\n"
            "while True:\n"
            "    time.sleep(1)\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT),
             "-Repo", str(self.repo), "-SupervisorDir", str(self.supervisor),
             "-ConfigDir", str(self.config), "-Port", str(port),
             "-ServerExe", sys.executable,
             "-ServerArgumentsTemplate", f'"{fake}" {{port}}',
             "-RunForSeconds", "4"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self._cleanup_process, proc, port)
        state = None
        deadline = time.time() + 12
        state_path = self.supervisor / "state.json"
        while time.time() < deadline:
            if state_path.exists():
                try:
                    candidate = json.loads(state_path.read_text(encoding="utf-8-sig"))
                    if candidate.get("gui_pid", 0) > 0:
                        state = candidate
                        break
                except (OSError, ValueError):
                    pass
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        self.assertIsNotNone(state, "unified supervisor did not publish a running state")
        self.assertTrue(state.get("unified"))
        self.assertEqual(state.get("supervisor_pid"), proc.pid)
        self.assertEqual(state.get("port"), port)
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        _out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.5)

    def _write_fake_server(self):
        fake = self.base / "fake_server.py"
        fake.write_text(
            "import socket, sys, time\n"
            "s = socket.socket()\n"
            "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
            "s.bind(('127.0.0.1', int(sys.argv[1])))\n"
            "s.listen(64)\n"
            "s.settimeout(0.5)\n"
            "while True:\n"
            "    try:\n"
            "        c, _ = s.accept()\n"
            "        c.close()\n"
            "    except socket.timeout:\n"
            "        time.sleep(0.05)\n",
            encoding="utf-8",
        )
        return fake

    def _start_headless(self, port, control_port, fake, *extra, control_exe=None):
        (self.config / "desktop_token").write_text("owner-token", encoding="utf-8")
        return subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT),
             "-Repo", str(self.repo), "-SupervisorDir", str(self.supervisor),
             "-ConfigDir", str(self.config), "-Port", str(port),
             "-ServerExe", sys.executable,
             "-ServerArgumentsTemplate", f'"{fake}" {{port}}',
             "-ControlExe", control_exe or sys.executable,
             "-ControlRepo", str(ROOT),
             "-ControlPort", str(control_port),
             *map(str, extra)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def test_unavailable_control_endpoint_is_not_advertised(self):
        # #1195 defect 4: a broken control endpoint retries three times and
        # state.json never advertises control_port until it is really listening.
        port = _free_port()
        control_port = _free_port()
        fake = self._write_fake_server()
        broken = self.base / "broken-control.exe"
        broken.write_text("not an executable", encoding="utf-8")
        proc = self._start_headless(
            port, control_port, fake, "-RunForSeconds", "3",
            control_exe=str(broken))
        self.addCleanup(self._cleanup_process, proc, port)
        self.addCleanup(self._cleanup_process, proc, control_port)
        _out, err = proc.communicate(timeout=25)
        self.assertEqual(proc.returncode, 0, err)
        state = json.loads((self.supervisor / "state.json").read_text(
            encoding="utf-8-sig"))
        self.assertIsNone(state.get("control_port"))
        service_log = (self.supervisor / "supervisor.log").read_text(encoding="utf-8")
        self.assertIn("CONTROL endpoint attempt=1 failed", service_log)
        self.assertIn("CONTROL endpoint attempt=3 failed", service_log)
        self.assertIn("CONTROL endpoint unavailable after 3 attempts", service_log)
        self.assertFalse(self._port_open(control_port))

    def test_web_open_action_opens_the_gui_shortcut(self):
        port = _free_port()
        control_port = _free_port()
        fake = self._write_fake_server()
        shortcut = self.config / "gui-open.url"
        shortcut.write_text(
            "[InternetShortcut]\r\n"
            f"URL=http://127.0.0.1:{port}/#dummy-token\r\n",
            encoding="utf-8",
        )
        marker = self.base / "opened.marker"
        open_script = self.base / "fake-open.ps1"
        open_script.write_text(
            "param([string]$Target)\n"
            f"Add-Content -LiteralPath '{marker}' -Value $Target\n"
            "Start-Sleep -Milliseconds 600\n",
            encoding="utf-8",
        )
        proc = self._start_headless(
            port, control_port, fake, "-OpenScript", str(open_script),
            "-OpenUrl", str(shortcut), "-RunForSeconds", "8")
        self.addCleanup(self._cleanup_process, proc, port)
        self.addCleanup(self._cleanup_process, proc, control_port)
        first = self._wait_control(
            control_port,
            lambda p: p.get("running") is True and p.get("supervisor") is True)
        self.assertTrue(first.get("supervisor"), first)
        code, payload = self._control_request(
            control_port, "POST", "/api/service/open")
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload.get("action"), "open")
        deadline = time.time() + 8
        while time.time() < deadline and not marker.exists():
            time.sleep(0.2)
        self.assertTrue(marker.exists(), "web open did not run the open handler")
        opened = marker.read_text(encoding="utf-8").strip().splitlines()[-1]
        self.assertEqual(os.path.normcase(os.path.abspath(opened)),
                         os.path.normcase(str(shortcut.resolve())))
        # The helper marker is written before the open script returns. Wait for
        # the supervisor's completion line, which is written only after the
        # tray log line is appended, before reading the logs.
        service_log = self._wait_log_contains(
            self.supervisor / "supervisor.log", "CONTROL open handled")
        tray_log = self._wait_log_contains(
            self.supervisor / "tray.log",
            "OPEN gui shortcut=gui-open.url reason=web_open")
        self.assertIn("OPEN gui shortcut=gui-open.url reason=web_open", tray_log)
        self.assertIn("CONTROL open handled", service_log)
        _out, err = proc.communicate(timeout=25)
        self.assertEqual(proc.returncode, 0, err)

    def test_web_exit_action_stops_supervisor_tray_and_server(self):
        port = _free_port()
        control_port = _free_port()
        fake = self._write_fake_server()
        proc = self._start_headless(
            port, control_port, fake, "-RunForSeconds", "45")
        self.addCleanup(self._cleanup_process, proc, port)
        self.addCleanup(self._cleanup_process, proc, control_port)
        first = self._wait_control(
            control_port,
            lambda p: p.get("running") is True and p.get("supervisor") is True)
        self.assertTrue(first.get("supervisor"), first)
        code, payload = self._control_request(
            control_port, "POST", "/api/service/exit")
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload.get("action"), "exit")
        _out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        self.assertTrue(self._wait_port(port, False, timeout=8),
                        "web exit did not stop the managed server")
        self.assertTrue(self._wait_port(control_port, False, timeout=8),
                        "web exit did not stop the control endpoint")
        state = json.loads((self.supervisor / "state.json").read_text(
            encoding="utf-8-sig"))
        self.assertFalse(state.get("desired_running"))
        self.assertEqual(state.get("gui_pid"), 0)
        tray_log = (self.supervisor / "tray.log").read_text(encoding="utf-8")
        self.assertIn("EXIT by web_exit", tray_log)
        service_log = (self.supervisor / "supervisor.log").read_text(encoding="utf-8")
        self.assertIn("reason=web_exit", service_log)

    def _control_request(self, control_port, method, path, token="owner-token"):
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            f"http://127.0.0.1:{control_port}{path}", method=method,
            data=b"{}" if method == "POST" else None,
            headers={"Content-Type": "application/json",
                     "X-Harness-Auth": token,
                     "Origin": "http://127.0.0.1:8767"})
        try:
            with urllib.request.urlopen(request, timeout=3) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def _wait_control(self, control_port, predicate, timeout=12):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                code, payload = self._control_request(
                    control_port, "GET", "/api/service/status")
                last = (code, payload)
                if code == 200 and predicate(payload):
                    return payload
            except OSError:
                pass
            time.sleep(0.2)
        return last

    def test_web_control_endpoint_survives_stop_and_can_start_again(self):
        port = _free_port()
        control_port = _free_port()
        fake = self.base / "fake_server.py"
        # Accept and close each probe connection: a listening backlog that is
        # never drained makes later TCP probes time out and looks like a stop.
        fake.write_text(
            "import socket, sys, time\n"
            "s = socket.socket()\n"
            "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
            "s.bind(('127.0.0.1', int(sys.argv[1])))\n"
            "s.listen(64)\n"
            "s.settimeout(0.5)\n"
            "while True:\n"
            "    try:\n"
            "        c, _ = s.accept()\n"
            "        c.close()\n"
            "    except socket.timeout:\n"
            "        time.sleep(0.05)\n",
            encoding="utf-8",
        )
        (self.config / "desktop_token").write_text("owner-token", encoding="utf-8")
        proc = subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT),
             "-Repo", str(self.repo), "-SupervisorDir", str(self.supervisor),
             "-ConfigDir", str(self.config), "-Port", str(port),
             "-ServerExe", sys.executable,
             "-ServerArgumentsTemplate", f'"{fake}" {{port}}',
             "-ControlExe", sys.executable, "-ControlRepo", str(ROOT),
             "-ControlPort", str(control_port),
             "-RunForSeconds", "24"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self._cleanup_process, proc, port)
        self.addCleanup(self._cleanup_process, proc, control_port)
        first = self._wait_control(
            control_port,
            lambda p: p.get("running") is True and p.get("supervisor") is True)
        self.assertIsInstance(first, dict)
        self.assertTrue(first.get("running"), first)
        self.assertEqual(first.get("control_url"),
                         f"http://127.0.0.1:{control_port}")
        self.assertTrue(first.get("supervisor"), first)
        code, payload = self._control_request(
            control_port, "POST", "/api/service/stop")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self._wait_port(port, False, timeout=12),
                        "web stop through the endpoint was not consumed")
        stopped = self._wait_control(control_port,
                                     lambda p: p.get("running") is False)
        self.assertTrue(stopped.get("running") is False, stopped)
        code, payload = self._control_request(
            control_port, "POST", "/api/service/start")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self._wait_port(port, True, timeout=12),
                        "web start through the endpoint was not consumed")
        restarted = self._wait_control(control_port,
                                       lambda p: p.get("running") is True)
        self.assertTrue(restarted.get("running") is True, restarted)
        code, payload = self._control_request(
            control_port, "POST", "/api/service/restart")
        self.assertEqual(code, 200, payload)
        state = None
        deadline = time.time() + 12
        state_path = self.supervisor / "state.json"
        while time.time() < deadline:
            if state_path.exists():
                try:
                    candidate = json.loads(state_path.read_text(encoding="utf-8-sig"))
                    if candidate.get("control_seq") == 3:
                        state = candidate
                        break
                except (OSError, ValueError):
                    pass
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        self.assertIsNotNone(state, "web restart request was not consumed")
        self.assertEqual(state.get("control_port"), control_port)
        self.assertTrue(state.get("desired_running"))
        self.assertTrue(self._wait_port(port, True, timeout=12),
                        "server did not come back after web restart")
        _out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)

    @staticmethod
    def _port_open(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            return False

    def _wait_port(self, port, expected, timeout=12):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_open(port) == expected:
                return True
            time.sleep(0.2)
        return False

    def _wait_log_contains(self, path, needle, timeout=8.0):
        deadline = time.time() + timeout
        text = ""
        while time.time() < deadline:
            if path.exists():
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    text = ""
                if needle in text:
                    return text
            time.sleep(0.05)
        self.fail("timed out after {:.1f}s waiting for {!r} in {}; tail={!r}".format(
            timeout, needle, path.name, text[-400:]))

    def _cleanup_process(self, proc, port):
        if proc.poll() is None:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        subprocess.run(
            [POWERSHELL, "-NoProfile", "-Command",
             "$c = Get-NetTCPConnection -State Listen -LocalPort "
             f"{port} -ErrorAction SilentlyContinue | Select-Object -First 1; "
             "if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }"],
            capture_output=True, text=True, timeout=15,
        )

    def test_stop_action_waits_for_the_stop_script_to_finish(self):
        marker = self.base / "stopped.marker"
        stop_script = self.base / "fake-stop.ps1"
        stop_script.write_text(
            "Start-Sleep -Milliseconds 350\n"
            f"Set-Content -LiteralPath '{marker}' -Value 'stopped'\n",
            encoding="utf-8",
        )
        result = _run_script(
            "-StopAction", "-StopScript", stop_script,
            "-ConfigDir", self.config, "-SupervisorDir", self.supervisor,
            "-Repo", self.repo, "-Port", _free_port(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["exit_code"], 0)
        self.assertGreaterEqual(payload["elapsed_ms"], 300)
        self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
