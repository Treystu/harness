"""Windows status-icon regressions: open target, stopped state, stop wait.

Runs only on Windows where Windows PowerShell and WinForms are the status-icon
runtime. The non-UI modes exercise the same helper functions the tray uses.
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_status_icon.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _run_script(*args):
    completed = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(SCRIPT), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60,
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
            "free_mb": 2048,
            "total_mb": 8192,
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
