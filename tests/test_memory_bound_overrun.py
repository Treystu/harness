"""Memory-bound cure: soft overrun records, hard limits recycle, identity verified.

All tests use an OS-assigned isolated loopback port and temporary supervisor
directories. They never touch the live install or its ports.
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
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

FAKE_SERVER = r'''
import http.server
import json
import os
import socketserver
import sys
import threading
import time

port = int(sys.argv[1])
state = {
    "commit": os.environ.get("FAKE_COMMIT", "abd04bac"),
    "version": os.environ.get("FAKE_VERSION", "0.6.0"),
    "api_ok": os.environ.get("FAKE_API_OK", "1") == "1",
    "api_calls": 0,
    "pid": os.getpid(),
}
delay_page = float(os.environ.get("FAKE_DELAY_PAGE", "0") or 0)
delay_status = float(os.environ.get("FAKE_DELAY_STATUS", "0") or 0)
fail_first = int(os.environ.get("FAKE_API_FAIL_FIRST", "0") or 0)
page_status = int(os.environ.get("FAKE_PAGE_STATUS", "200") or 200)
lock = threading.Lock()
sup = os.environ.get("HARNESS_SUPERVISOR_DIR", "")
marker = os.environ.get("FAKE_DRAIN_MARKER", "")
watch_drain = os.environ.get("FAKE_WATCH_DRAIN", "0") == "1"
drain_bad = os.environ.get("FAKE_DRAIN_BAD_COMMIT", "0") == "1"


def watch():
    while watch_drain and sup:
        p = os.path.join(sup, "drain.json")
        if os.path.exists(p):
            try:
                text = open(p, encoding="utf-8-sig").read()
            except OSError:
                text = "seen"
            if marker:
                with open(marker, "w", encoding="utf-8") as fh:
                    fh.write(text)
            if drain_bad:
                with lock:
                    state["commit"] = "wrong999"
            return
        time.sleep(0.02)


if watch_drain:
    threading.Thread(target=watch, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] == "/api/status":
            if delay_status:
                time.sleep(delay_status)
            with lock:
                state["api_calls"] += 1
                n = state["api_calls"]
                api_ok = state["api_ok"]
                commit = state["commit"]
                version = state["version"]
            ok = api_ok and not (fail_first and n <= fail_first)
            payload = json.dumps({
                "status": "ok" if ok else "error",
                "version": version,
                "commit": commit,
                "pid": state["pid"],
            }).encode()
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Harness-Version", version)
            self.send_header("X-Harness-Commit", commit)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.split("?", 1)[0] == "/":
            if delay_page:
                time.sleep(delay_page)
            with lock:
                commit = state["commit"]
                version = state["version"]
            body = ("<html><title>Harness</title><body>pid={}</body></html>"
                    .format(state["pid"])).encode()
            self.send_response(page_status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Harness-Version", version)
            self.send_header("X-Harness-Commit", commit)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


Server(("127.0.0.1", port), Handler).serve_forever()
'''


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


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _wait_for(predicate, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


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
        (self.config / "desktop_token").write_text("owner-token", encoding="utf-8")
        broken = self.base / "broken-control.exe"
        broken.write_text("not an executable", encoding="utf-8")
        self.broken = broken
        self.fake = self.base / "fake_http_server.py"
        self.fake.write_text(FAKE_SERVER, encoding="utf-8")
        self.extra_procs = []
        self.addCleanup(self._cleanup_extra)

    def _kill_tree(self, proc):
        if proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=10)
            except Exception:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

    def _cleanup_extra(self):
        for proc in self.extra_procs:
            self._kill_tree(proc)

    def _start_foreign(self, port, **env_extra):
        env = os.environ.copy()
        env["HARNESS_SUPERVISOR_DIR"] = str(self.supervisor)
        env.update({k: str(v) for k, v in env_extra.items()})
        proc = subprocess.Popen(
            [sys.executable, str(self.fake), str(port)], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.extra_procs.append(proc)
        ok = _wait_for(lambda: _port_open(port), timeout=5)
        self.assertTrue(ok, "foreign fake server did not bind")
        return proc

    def _run_supervisor(self, port, run_for=8, extra=None, env_extra=None):
        control_port = _free_port()
        env = os.environ.copy()
        env["HARNESS_SUPERVISOR_DIR"] = str(self.supervisor)
        if env_extra:
            env.update({k: str(v) for k, v in env_extra.items()})
        args = [
            POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(SCRIPT),
            "-Repo", str(self.repo),
            "-SupervisorDir", str(self.supervisor),
            "-ConfigDir", str(self.config),
            "-Port", str(port),
            "-ControlPort", str(control_port),
            "-ServerExe", sys.executable,
            "-ServerArgumentsTemplate", '"{}" {{port}}'.format(self.fake),
            "-ControlExe", str(self.broken),
            "-ControlRepo", str(ROOT),
            "-ExpectedCommit", "abd04bac",
            "-ExpectedVersion", "0.6.0",
            "-RunForSeconds", str(run_for),
        ]
        if extra:
            args.extend(extra)
        proc = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(self._stop_process, proc)
        self.addCleanup(self._kill_port_owner, port)
        return proc

    def _kill_port_owner(self, port):
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                                 capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return
        pids = set()
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0] == "TCP" and parts[3] == "LISTENING":
                if parts[1].endswith(":" + str(port)):
                    try:
                        pids.add(int(parts[4]))
                    except ValueError:
                        pass
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10)

    def _stop_process(self, proc):
        self._kill_tree(proc)

    def _log(self):
        path = self.supervisor / "supervisor.log"
        if not path.exists():
            return ""
        for _ in range(5):
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                time.sleep(0.05)
        return ""

    def _tray_log(self):
        path = self.supervisor / "tray.log"
        if not path.exists():
            return ""
        for _ in range(5):
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                time.sleep(0.05)
        return ""

    def _state(self):
        return _read_json(self.supervisor / "state.json") or {}

    def test_soft_overrun_records_and_keeps_serving_on_isolated_port(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=6,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        log = _wait_for(lambda: self._log() if "page=200 action=keep_serving" in self._log() else None, 12)
        self.assertTrue(log, "supervisor did not record the soft overrun")
        state = _wait_for(lambda: self._state() if self._state().get("overruns_total") else None, 8)
        self.assertTrue(state, "supervisor did not record the soft overrun in state")
        self.assertTrue(state.get("gui_verified"), "supervisor did not verify the served page")
        old_pid = int(state["owned_listen_pid"])
        self.assertGreater(old_pid, 0)
        self.assertGreaterEqual(int(state["overruns_total"]), 1)
        self.assertIn(state["last_bound_action"], ("keep_serving", "keep_serving"))
        self.assertEqual(state["served_commit"], "abd04bac")
        self.assertEqual(int(state["port"]), port)
        self.assertEqual(int(state["owned_listen_pid"]), old_pid)
        self.assertNotIn("action=recovered", self._log())
        self.assertTrue(_port_open(port))
        proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)

    def test_sustained_overrun_forces_recycle_while_page_answers(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=12,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "2",
                   "-CycleSeconds", "1"])
        self.assertTrue(_wait_for(lambda: "reason=sustained_overrun" in self._log(), 12),
                        "sustained overrun did not force a recycle")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 12),
                        "recycle did not recover to a verified page")
        log = self._log()
        recovered = [ln for ln in log.splitlines() if "action=recovered" in ln]
        self.assertIn("page=verified", recovered[0])
        self.assertIn("api=ok", recovered[0])
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "recycled" else None, 5)
        self.assertTrue(state, "state did not record recycled")
        self.assertGreaterEqual(int(state.get("bound_breaches_total") or 0), 1)
        self.assertTrue(state.get("gui_verified"))
        self.assertEqual(state.get("served_commit"), "abd04bac")
        self.assertNotEqual(int(state.get("owned_listen_pid") or 0), 0)
        proc.communicate(timeout=25)

    def test_critical_low_memory_forces_recycle_with_verified_recovery(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=10,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        self.assertTrue(_wait_for(lambda: "reason=critical_free" in self._log(), 10),
                        "critical low memory did not force a recycle")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 10),
                        "critical recycle did not recover to verified page")
        recovered = [ln for ln in self._log().splitlines() if "action=recovered" in ln]
        self.assertIn("page=verified", recovered[0])
        self.assertIn("api=ok", recovered[0])
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 5)
        self.assertEqual(state.get("served_commit"), "abd04bac")
        self.assertNotEqual(int(state.get("owned_listen_pid") or 0), 0)
        proc.communicate(timeout=25)

    def test_wrong_listener_200_is_not_healthy_and_is_not_killed(self):
        port = _free_port()
        foreign = self._start_foreign(port, FAKE_COMMIT="wrong999")
        proc = self._run_supervisor(port, run_for=4)
        log = _wait_for(lambda: self._log() if "commit_mismatch:wrong999" in self._log() else None, 10)
        self.assertTrue(log, "wrong listener was not rejected by identity verification")
        self.assertTrue(_wait_for(lambda: "BOUND foreign" in self._log(), 5))
        self.assertTrue(_wait_for(lambda: "STOP-REFUSED" in self._log(), 8))
        self.assertIn("not_owned_by_supervisor", self._log())
        self.assertNotIn("START gui", self._log())
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")
        state = self._state()
        self.assertFalse(state.get("gui_verified"))
        self.assertFalse(state.get("mcp_ok"))
        self.assertEqual(state.get("served_commit"), "")
        proc.communicate(timeout=15)
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")

    def test_inflight_drain_hits_deadline_records_durably_and_recovers(self):
        port = _free_port()
        marker = self.base / "drain_seen.txt"
        now = time.time()
        (self.supervisor / "active_runs.json").write_text(json.dumps({
            "count": 1, "run_ids": ["run-live-1"], "updated_at": now,
        }), encoding="utf-8")
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-DrainTimeoutSeconds", "1", "-CycleSeconds", "1"],
            env_extra={"FAKE_WATCH_DRAIN": "1",
                       "FAKE_DRAIN_MARKER": str(marker)})
        self.assertTrue(_wait_for(lambda: "action=freeze_admissions" in self._log(), 10),
                        "drain did not freeze admissions")
        self.assertTrue(_wait_for(lambda: marker.exists(), 5),
                        "supervisor did not write the drain signal")
        drain = _wait_for(lambda: _read_json(marker), 5)
        self.assertTrue(drain, "drain signal was not valid JSON")
        self.assertGreater(int(drain.get("target_pid") or 0), 0)
        self.assertEqual(drain.get("reason"), "sustained_overrun")
        self.assertTrue(_wait_for(lambda: "action=wait" in self._log(), 5),
                        "in-flight run was not waited on")
        self.assertTrue(_wait_for(lambda: "action=restart_timeout" in self._log(), 6),
                        "drain did not hit its deadline")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 12),
                        "drain deadline recycle did not recover")
        record = _wait_for(lambda: _read_json(self.supervisor / "drain_timeout.json"), 5)
        self.assertTrue(record, "durable drain timeout record missing")
        self.assertEqual(record.get("run_ids"), ["run-live-1"])
        self.assertTrue(record.get("durable"))
        self.assertEqual(int(record.get("count")), 1)
        self.assertGreater(int(record.get("target_pid") or 0), 0)
        proc.communicate(timeout=25)

    def test_owner_stop_during_inflight_probe_finishes_about_a_second(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=30,
            extra=["-ProbeTimeoutMs", "5000"],
            env_extra={"FAKE_DELAY_PAGE": "8"})
        self.assertTrue(_wait_for(lambda: "LAUNCH gui" in self._log(), 8),
                        "supervisor did not launch the slow fake GUI")
        self.assertTrue(_wait_for(lambda: _port_open(port), 5))
        time.sleep(1.0)  # page probe is now in flight, handler sleeps 8 seconds
        started = time.time()
        (self.supervisor / "control.json").write_text(json.dumps({
            "action": "stop", "source": "owner", "seq": 1,
            "requested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }), encoding="utf-8")
        stopped = _wait_for(
            lambda: "reason=web_stop" in self._tray_log() and not _port_open(port), 5)
        elapsed = time.time() - started
        self.assertTrue(stopped, "owner STOP did not finish while probe was in flight")
        self.assertLess(elapsed, 2.0, "owner STOP took {:.2f}s".format(elapsed))
        log = self._log()
        tray = self._tray_log()
        self.assertIn("STOP action ok=True", tray)
        self.assertIn("reason=web_stop", tray)
        self.assertIn("port_up=False", log)
        state = _wait_for(lambda: self._state() if self._state().get("desired_running") is False else None, 3)
        self.assertTrue(state)
        self.assertEqual(int(state.get("gui_pid") or 0), 0)

    def test_failed_stop_records_stop_failed_not_healthy_and_no_duplicate(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=8,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-CycleSeconds", "1", "-SimulateStopFailure"],
            env_extra={"FAKE_WATCH_DRAIN": "1", "FAKE_DRAIN_BAD_COMMIT": "1"})
        self.assertTrue(_wait_for(lambda: "action=stop_failed" in self._log(), 12),
                        "failed stop was not recorded as stop_failed")
        self.assertTrue(_wait_for(lambda: "VERIFY healthy=False" in self._log(), 8),
                        "unverified page after failed stop was not rejected")
        log = self._log()
        self.assertIn("BOUND stop_failed", log)
        self.assertIn("healthy=False", log)
        self.assertEqual(log.count("LAUNCH gui"), 1,
                         "supervisor started a duplicate after failed stop")
        self.assertNotIn("action=recovered", log)
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "stop_failed" else None, 5)
        self.assertTrue(state)
        self.assertFalse(state.get("mcp_ok"))
        self.assertFalse(state.get("gui_verified"))
        self.assertEqual(state.get("served_commit"), "")
        proc.communicate(timeout=20)

    def test_recovery_requires_verified_page_headers_and_api_status(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=8,
            env_extra={"FAKE_API_FAIL_FIRST": "1"})
        self.assertTrue(_wait_for(lambda: "reason=api_status_503" in self._log(), 10),
                        "API readiness failure was not rejected")
        self.assertTrue(_wait_for(lambda: "START gui" in self._log(), 10),
                        "verified recovery did not start")
        log = self._log()
        self.assertIn("verified=true commit=abd04bac version=0.6.0", log)
        self.assertIn("VERIFY healthy=True", log)
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 5)
        self.assertTrue(state)
        self.assertEqual(state.get("served_commit"), "abd04bac")
        self.assertEqual(state.get("verified_version"), "0.6.0")
        proc.communicate(timeout=20)


class DrainAdmissionTests(unittest.TestCase):
    def test_drain_signal_targets_only_the_old_pid_until_deadline(self):
        from harness import service_control

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            now = time.time()
            (directory / "drain.json").write_text(json.dumps({
                "target_pid": 999999, "reason": "sustained_overrun",
                "requested_at": now, "deadline_at": now + 30,
            }), encoding="utf-8")
            self.assertIsNotNone(service_control.read_drain_request(
                str(directory), now=now, pid=999999))
            self.assertIsNone(service_control.read_drain_request(
                str(directory), now=now, pid=123456))
            self.assertIsNone(service_control.read_drain_request(
                str(directory), now=now + 31, pid=999999))

    def test_server_refuses_new_admission_while_drain_targets_it(self):
        from harness import server as ui_server
        from harness.errors import HarnessError

        old = os.environ.get("HARNESS_SUPERVISOR_DIR")
        with tempfile.TemporaryDirectory() as temp:
            os.environ["HARNESS_SUPERVISOR_DIR"] = temp
            try:
                now = time.time()
                (Path(temp) / "drain.json").write_text(json.dumps({
                    "target_pid": os.getpid(), "reason": "sustained_overrun",
                    "requested_at": now, "deadline_at": now + 30,
                }), encoding="utf-8")
                state = ui_server.UiState(history_dir=Path(temp))
                with self.assertRaises(HarnessError):
                    state.create_run("chat", {"prompt": "during drain"})
            finally:
                if old is None:
                    os.environ.pop("HARNESS_SUPERVISOR_DIR", None)
                else:
                    os.environ["HARNESS_SUPERVISOR_DIR"] = old


if __name__ == "__main__":
    unittest.main()
