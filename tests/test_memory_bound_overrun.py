"""Memory-bound cure: soft overrun records, hard limits recycle, identity verified.

All tests use an OS-assigned isolated loopback port and temporary supervisor
directories. They never touch the live install or its ports.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

FAKE_SERVER = r'''
import http.server
import json
import os
import socketserver
import subprocess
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
fail_at = int(os.environ.get("FAKE_API_FAIL_AT", "0") or 0)
fail_marker_path = os.environ.get("FAKE_API_FAIL_MARKER", "")
page_status = int(os.environ.get("FAKE_PAGE_STATUS", "200") or 200)
lock = threading.Lock()
sup = os.environ.get("HARNESS_SUPERVISOR_DIR", "")
marker = os.environ.get("FAKE_DRAIN_MARKER", "")
watch_drain = os.environ.get("FAKE_WATCH_DRAIN", "0") == "1"
drain_bad = os.environ.get("FAKE_DRAIN_BAD_COMMIT", "0") == "1"
auth_log = os.environ.get("FAKE_AUTH_LOG", "")
active_runs_env = os.environ.get("FAKE_ACTIVE_RUNS", '{"count":0,"run_ids":[]}')
active_runs_stale = os.environ.get("FAKE_ACTIVE_RUNS_STALE", "0") == "1"
active_runs_stop = os.environ.get("FAKE_ACTIVE_RUNS_STOP_FILE", "")
import ctypes
from ctypes import wintypes
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
k32.GetProcessTimes.restype = wintypes.BOOL
created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
assert k32.GetProcessTimes(k32.GetCurrentProcess(), ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user))
generation = "{}-{}".format(os.getpid(), (created.dwHighDateTime << 32) | created.dwLowDateTime)
leak_pidfile = os.environ.get("FAKE_LEAK_CHILD_PIDFILE", "")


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


def _write_active_runs():
    if not active_runs_env or not sup:
        return
    while True:
        if active_runs_stop and os.path.exists(active_runs_stop):
            return
        try:
            payload = json.loads(active_runs_env)
            payload["pid"] = os.getpid()
            payload["generation"] = generation
            payload["updated_at"] = time.time() - (90 if active_runs_stale else 0)
            tmp = os.path.join(sup, "active_runs.json.tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            os.replace(tmp, os.path.join(sup, "active_runs.json"))
        except Exception:
            pass
        time.sleep(0.1)


if active_runs_env:
    threading.Thread(target=_write_active_runs, daemon=True).start()

if leak_pidfile:
    grand_pidfile = os.environ.get("FAKE_LEAK_GRANDCHILD_PIDFILE", "")
    if grand_pidfile:
        child_code = (
            "import subprocess,sys,time\n"
            "g=subprocess.Popen([sys.executable,'-c','import time;time.sleep(180)'])\n"
            "open(sys.argv[1],'w').write(str(g.pid))\n"
            "time.sleep(180)\n")
        child_args = [sys.executable, "-c", child_code, grand_pidfile]
    else:
        child_args = [sys.executable, "-c", "import time;time.sleep(180)"]
    child = subprocess.Popen(
        child_args,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        with open(leak_pidfile, "w", encoding="utf-8") as fh:
            fh.write(str(child.pid))
    except OSError:
        pass


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if auth_log:
            has_auth = any(k.lower() == "x-harness-auth" for k in self.headers.keys())
            with lock:
                with open(auth_log, "a", encoding="utf-8") as fh:
                    fh.write("{} AUTH={}\n".format(
                        self.path.split("?", 1)[0], 1 if has_auth else 0))
        if self.path.split("?", 1)[0] == "/api/status":
            if delay_status:
                time.sleep(delay_status)
            with lock:
                state["api_calls"] += 1
                n = state["api_calls"]
                api_ok = state["api_ok"]
                commit = state["commit"]
                version = state["version"]
            ok = api_ok and not (fail_first and n <= fail_first) and not (fail_at and n == fail_at)
            if fail_at and n == fail_at and fail_marker_path:
                try:
                    with open(fail_marker_path, "w", encoding="utf-8") as fh:
                        fh.write(str(n))
                except OSError:
                    pass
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
    target = Path(path)
    for attempt in range(10):
        if not target.exists():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            # An atomic replace by the supervisor can briefly deny a shared
            # read on Windows. Retry instead of treating it as corrupt state.
            if attempt == 9:
                return None
            time.sleep(0.025)


def _pid_alive(pid):
    import ctypes
    if int(pid) <= 0:
        return False
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _process_filetime_ticks(pid):
    import ctypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        created = FILETIME()
        exited = FILETIME()
        kernel = FILETIME()
        user = FILETIME()
        if not k32.GetProcessTimes(handle, ctypes.byref(created),
                                   ctypes.byref(exited), ctypes.byref(kernel),
                                   ctypes.byref(user)):
            return None
        return (created.hi << 32) | created.lo
    finally:
        k32.CloseHandle(handle)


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
        # Also stop only PIDs this test's supervisor launched or verified from
        # its own log/state. Never kill an arbitrary port owner.
        launched = set()
        for line in self._log().splitlines():
            m = re.search(r"LAUNCH gui pid=(\d+)", line)
            if m:
                launched.add(int(m.group(1)))
            m = re.search(r"START gui launch_pid=(\d+) listen_pid=(\d+)", line)
            if m:
                launched.add(int(m.group(1)))
                launched.add(int(m.group(2)))
        state = self._state()
        for key in ("owned_launch_pid", "owned_listen_pid"):
            try:
                pid = int(state.get(key) or 0)
            except (TypeError, ValueError):
                pid = 0
            if pid > 0:
                launched.add(pid)
        for pid in launched:
            if pid != os.getpid():
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10)
                except Exception:
                    pass
        if launched:
            time.sleep(0.2)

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

    def _run_supervisor(self, port, run_for=8, extra=None, env_extra=None,
                        server_template=None):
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
            "-ServerArgumentsTemplate", server_template or '"{}" {{port}}'.format(self.fake),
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
        self.extra_procs.append(proc)
        return proc

    def _kill_port_owner(self, port):
        # Never scan or kill an arbitrary port owner. This helper and teardown
        # stop only processes this test started and tracked.
        for proc in list(self.extra_procs):
            if proc.poll() is None:
                self._kill_tree(proc)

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

    def test_critical_low_memory_recycles_when_rss_is_below_soft_bound(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=10,
            extra=["-MemoryBoundMb", "10000", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        self.assertTrue(_wait_for(lambda: "reason=critical_free" in self._log(), 10),
                        "critical low memory did not force a recycle with low RSS")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 10),
                        "low-RSS critical recycle did not recover")
        recovered = [ln for ln in self._log().splitlines() if "action=recovered" in ln]
        self.assertIn("page=verified", recovered[0])
        self.assertIn("api=ok", recovered[0])
        hard = [ln for ln in self._log().splitlines() if "BOUND hard" in ln]
        self.assertTrue(hard, "hard recycle was not logged")
        self.assertIn("reason=critical_free", hard[0])
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 5)
        self.assertEqual(state.get("served_commit"), "abd04bac")
        self.assertNotEqual(int(state.get("owned_listen_pid") or 0), 0)
        proc.communicate(timeout=25)

    def test_wrong_listener_200_is_not_healthy_and_is_not_killed(self):
        port = _free_port()
        foreign = self._start_foreign(port, FAKE_COMMIT="wrong999")
        proc = self._run_supervisor(port, run_for=12)
        log = _wait_for(lambda: self._log() if "not_owned:" in self._log() else None, 25)
        self.assertTrue(log, "foreign listener was not rejected by identity verification")
        self.assertTrue(_wait_for(lambda: "BOUND foreign" in self._log(), 15))
        self.assertTrue(_wait_for(lambda: "STOP-REFUSED" in self._log(), 15))
        self.assertIn("not_owned_by_supervisor", self._log())
        self.assertNotIn("START gui", self._log())
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")
        state = _wait_for(
            lambda: self._state() if "served_commit" in self._state() else None, 5)
        self.assertTrue(state, "supervisor did not publish readable state")
        self.assertFalse(state.get("gui_verified"))
        self.assertFalse(state.get("mcp_ok"))
        self.assertEqual(state.get("served_commit"), "")
        proc.communicate(timeout=30)
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")

    def test_owned_wrong_commit_is_rejected_after_identity_is_verified(self):
        port = _free_port()
        proc = self._run_supervisor(port, run_for=4,
                                    env_extra={"FAKE_COMMIT": "wrong999"})
        log = _wait_for(lambda: self._log() if "commit_mismatch:wrong999" in self._log() else None, 10)
        self.assertTrue(log, "owned wrong-commit listener was not rejected")
        self.assertNotIn("START gui", self._log())
        self.assertTrue(_wait_for(lambda: "VERIFY healthy=False" in self._log(), 5))
        self.assertFalse(self._state().get("gui_verified"))
        proc.communicate(timeout=20)

    def test_foreign_correct_headers_never_receive_owner_auth(self):
        port = _free_port()
        auth_log = self.base / "foreign_auth_seen.log"
        foreign = self._start_foreign(port, FAKE_AUTH_LOG=str(auth_log))
        proc = self._run_supervisor(port, run_for=4)
        log = _wait_for(lambda: self._log() if "not_owned:" in self._log() else None, 10)
        self.assertTrue(log, "foreign listener with forged correct headers was not rejected")
        time.sleep(0.5)
        seen = auth_log.read_text(encoding="utf-8") if auth_log.exists() else ""
        self.assertNotIn("AUTH=1", seen,
                         "owner auth was sent before listener ownership proof")
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") is False else None, 5)
        self.assertTrue(state)
        self.assertEqual(state.get("served_commit"), "")
        proc.communicate(timeout=15)
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")

    def test_cached_pid_birth_time_mismatch_is_not_owned_and_gets_no_auth(self):
        port = _free_port()
        auth_log = self.base / "birth_auth_seen.log"
        fake_in_repo = self.repo / "fake_http_server.py"
        fake_in_repo.write_text(FAKE_SERVER, encoding="utf-8")
        env = os.environ.copy()
        env["HARNESS_SUPERVISOR_DIR"] = str(self.supervisor)
        env["FAKE_AUTH_LOG"] = str(auth_log)
        foreign = subprocess.Popen(
            [sys.executable, str(fake_in_repo), str(port)], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.extra_procs.append(foreign)
        self.assertTrue(_wait_for(lambda: _port_open(port), timeout=5))
        (self.supervisor / "state.json").write_text(json.dumps({
            "owned_listen_pid": foreign.pid,
            "owned_listen_birth_ticks": 1,
            "owned_listen_image_path": sys.executable,
            "owned_launch_pid": 0,
            "served_commit": "abd04bac",
        }), encoding="utf-8")
        proc = self._run_supervisor(port, run_for=4)
        log = _wait_for(lambda: self._log() if "not_owned:" in self._log() else None, 10)
        self.assertTrue(log, "stale cached PID birth time was trusted as owned")
        time.sleep(0.5)
        seen = auth_log.read_text(encoding="utf-8") if auth_log.exists() else ""
        self.assertNotIn("AUTH=1", seen,
                         "owner auth was sent to a PID whose birth time did not match the cache")
        self.assertIsNone(foreign.poll(), "foreign listener was terminated")
        self.assertFalse(self._state().get("gui_verified"))
        proc.communicate(timeout=15)

    def test_hard_limit_overrides_cannot_drop_below_safety_floor(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=6,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "1",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        self.assertTrue(_wait_for(lambda: "page=200 action=keep_serving" in self._log(), 12),
                        "soft overrun did not keep serving with limit overrides")
        state = _wait_for(lambda: self._state() if self._state().get("overruns_total") else None, 8)
        self.assertTrue(state)
        self.assertGreaterEqual(int(state.get("hard_rss_mb") or 0), 1536)
        self.assertGreaterEqual(int(state.get("critical_free_ram_mb") or 0), 256)
        self.assertNotIn("action=recovered", self._log())
        self.assertNotIn("STOP gui", self._log())
        proc.communicate(timeout=20)

    def test_prebirth_or_stale_marker_before_drain_is_unknown(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=10,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-DrainTimeoutSeconds", "90", "-CycleSeconds", "1"],
            env_extra={"FAKE_ACTIVE_RUNS": json.dumps({
                "count": 1, "run_ids": ["run-stale-before"]}),
                "FAKE_ACTIVE_RUNS_STALE": "1"})
        self.assertTrue(_wait_for(lambda: "active_runs_unknown" in self._log(), 12),
                        "stale/prebirth marker was not reported unknown")
        self.assertNotIn("action=recovered", self._log())
        proc.communicate(timeout=25)

    def test_active_drain_timeout_preserves_last_known_ids(self):
        port = _free_port()
        stop_file = self.base / "active_stop.flag"
        proc = self._run_supervisor(
            port, run_for=16,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-DrainTimeoutSeconds", "3", "-CycleSeconds", "1"],
            env_extra={"FAKE_ACTIVE_RUNS": json.dumps({
                "count": 1, "run_ids": ["run-live-1"]}),
                "FAKE_ACTIVE_RUNS_STOP_FILE": str(stop_file)})
        self.assertTrue(_wait_for(lambda: "SUPERVISOR up" in self._log(), 20),
                        "supervisor did not start under suite load")
        self.assertTrue(_wait_for(lambda: "SUPERVISOR up" in self._log() and
                        "action=wait" in self._log(), 10),
                        "active drain did not start waiting")
        stop_file.write_text("stop", encoding="utf-8")
        time.sleep(0.25)
        # Keep the last actual same-birth positive heartbeat; the drain deadline
        # is shorter than its freshness window. No impossible pre-birth timestamp.
        self.assertTrue(_wait_for(lambda: "action=restart_timeout" in self._log(), 8),
                        "stale active heartbeat ended the drain before its deadline")
        record = _wait_for(lambda: _read_json(self.supervisor / "drain_timeout.json"), 5)
        self.assertTrue(record, "drain timeout record missing after stale active heartbeat")
        self.assertEqual(record.get("run_ids"), ["run-live-1"])
        self.assertEqual(int(record.get("count")), 1)
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 12),
                        "drain timeout recycle did not recover")
        proc.communicate(timeout=25)

    def test_drain_signal_write_failure_blocks_recycle(self):
        port = _free_port()
        (self.supervisor / "drain.json").mkdir()
        proc = self._run_supervisor(
            port, run_for=5,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        log = _wait_for(lambda: self._log() if "drain_write_failed" in self._log() else None, 12)
        self.assertTrue(log, "drain signal write failure was not reported")
        time.sleep(1.5)
        log = self._log()
        self.assertNotIn("BOUND hard", log)
        self.assertNotIn("STOP gui", log)
        self.assertNotIn("action=recovered", log)
        self.assertFalse(self._state().get("draining"))
        proc.communicate(timeout=20)

    def test_drain_timeout_record_write_failure_retries_until_durable(self):
        port = _free_port()
        obstacle = self.supervisor / "drain_timeout.json"
        obstacle.mkdir()
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-DrainTimeoutSeconds", "1", "-CycleSeconds", "1"],
            env_extra={"FAKE_ACTIVE_RUNS": json.dumps({
                "count": 1, "run_ids": ["run-live-1"]})})
        log = _wait_for(lambda: self._log() if "drain_timeout_write_failed" in self._log() else None, 12)
        self.assertTrue(log, "drain timeout record write failure was not reported")
        self.assertNotIn("action=recovered", self._log())
        self.assertIsNone(_read_json(self.supervisor / "drain_timeout.json"))
        obstacle.rmdir()
        self.assertTrue(_wait_for(lambda: _read_json(self.supervisor / "drain_timeout.json"), 8),
                        "drain timeout record was not retried after the write failure")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 12),
                        "recycle did not resume after the record became durable")
        proc.communicate(timeout=25)

    def test_test_cleanup_does_not_kill_an_untracked_listener(self):
        port = _free_port()
        env = os.environ.copy()
        env["HARNESS_SUPERVISOR_DIR"] = str(self.supervisor)
        untracked = subprocess.Popen(
            [sys.executable, str(self.fake), str(port)], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(_wait_for(lambda: _port_open(port), timeout=5))
            self._kill_port_owner(port)
            time.sleep(0.4)
            self.assertIsNone(untracked.poll(),
                              "cleanup killed an arbitrary listener it did not start")
            self.assertTrue(_port_open(port))
        finally:
            if untracked.poll() is None:
                untracked.kill()
            try:
                untracked.wait(timeout=5)
            except Exception:
                pass

    def test_inflight_drain_hits_deadline_records_durably_and_recovers(self):
        port = _free_port()
        marker = self.base / "drain_seen.txt"
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-DrainTimeoutSeconds", "1", "-CycleSeconds", "1"],
            env_extra={"FAKE_WATCH_DRAIN": "1",
                       "FAKE_DRAIN_MARKER": str(marker),
                       "FAKE_ACTIVE_RUNS": json.dumps({
                           "count": 1, "run_ids": ["run-live-1"]})})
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
        self._run_supervisor(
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

    def test_stop_failed_keeps_drain_signal_until_resolved(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "1",
                   "-CycleSeconds", "4", "-SimulateStopFailure"])
        log = _wait_for(lambda: self._log() if "BOUND stop_failed" in self._log() else None, 16)
        self.assertTrue(log, "failed stop was not recorded as stop_failed")
        drain = _read_json(self.supervisor / "drain.json")
        self.assertTrue(drain, "drain signal was removed while the failed stop was unresolved")
        self.assertGreater(int(drain.get("target_pid") or 0), 0)
        self.assertEqual(drain.get("reason"), "sustained_overrun")
        # CycleSeconds=4: the next cycle cannot rewrite the signal before this
        # check, so the failed-stop path itself must keep the file and its state.
        time.sleep(1.5)
        drain_after = _read_json(self.supervisor / "drain.json")
        self.assertTrue(drain_after, "drain signal disappeared after failed stop")
        self.assertEqual(drain_after.get("requested_at"), drain.get("requested_at"))
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "stop_failed" else None, 5)
        self.assertTrue(state)
        self.assertTrue(state.get("draining"), "drain state closed after failed stop")
        self.assertEqual(self._log().count("LAUNCH gui"), 1,
                         "supervisor started a duplicate after failed stop")
        proc.communicate(timeout=25)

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


    def test_low_memory_persistent_write_failure_survives_and_reports_both(self):
        port = _free_port()
        (self.supervisor / "drain.json").mkdir()
        (self.supervisor / "state.json").mkdir()
        proc = self._run_supervisor(
            port, run_for=7,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1"])
        log = _wait_for(
            lambda: self._log() if self._log().count("BOUND drain_write_failed") >= 2 else None,
            15)
        self.assertTrue(log, "persistent disk write refusal was not retried and reported")
        lines = [ln for ln in log.splitlines() if "BOUND drain_write_failed" in ln]
        self.assertGreaterEqual(len(lines), 2)
        self.assertTrue(all("reason=critical_free" in ln for ln in lines), lines)
        self.assertTrue(all("action=keep_server" in ln for ln in lines), lines)
        self.assertIsNone(proc.poll(),
                          "supervisor exited under low memory plus persistent write failure")
        self.assertNotIn("STOP gui", log)
        self.assertNotIn("BOUND hard", log)
        proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)

    def test_health_check_does_not_flap_on_single_transient_failure(self):
        port = _free_port()
        marker = self.base / "api_fail_at.marker"
        proc = self._run_supervisor(
            port, run_for=9, extra=["-ProbeTimeoutMs", "3000"],
            env_extra={"FAKE_API_FAIL_AT": "2",
                       "FAKE_API_FAIL_MARKER": str(marker)})
        self.assertTrue(_wait_for(lambda: "VERIFY healthy=True" in self._log(), 10),
                        "initial health check did not verify the page")
        self.assertTrue(_wait_for(lambda: marker.exists(), 12),
                        "second health probe never ran")
        time.sleep(0.8)
        log = self._log()
        self.assertNotIn("VERIFY healthy=False", log,
                         "one transient probe failure flapped health red")
        state = self._state()
        self.assertTrue(state.get("gui_verified"), state)
        self.assertEqual(state.get("served_commit"), "abd04bac")
        proc.communicate(timeout=20)

    def test_health_probe_latency_does_not_spawn_netstat_under_load(self):
        port = _free_port()
        csc = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
        self.assertTrue(csc.exists(), "csc.exe missing for slow netstat stand-in")
        bin_dir = self.base / "slowbin"
        bin_dir.mkdir()
        src = bin_dir / "slow_netstat.cs"
        src.write_text(
            "using System; using System.Threading;"
            "public class P { public static int Main() {"
            "Thread.Sleep(900);"
            "Console.WriteLine(\"TCP 127.0.0.1:1 0.0.0.0:0 LISTENING 4\"); return 0; } }",
            encoding="utf-8")
        exe = bin_dir / "netstat.exe"
        built = subprocess.run(
            [str(csc), "/nologo", "/out:" + str(exe), str(src)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        path = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        proc = self._run_supervisor(
            port, run_for=8, extra=["-ProbeTimeoutMs", "4000"],
            env_extra={"PATH": path})
        line = _wait_for(
            lambda: next((ln for ln in self._log().splitlines() if "VERIFY healthy=True" in ln), None),
            12)
        self.assertTrue(line, "health probe did not verify with a slow netstat on PATH")
        m = re.search(r"\bms=(\d+)", line)
        self.assertIsNotNone(m, line)
        self.assertLess(int(m.group(1)), 3000,
                        "health probe latency included external process lookup: " + line)
        self.assertNotIn("VERIFY healthy=False", self._log())
        proc.communicate(timeout=20)

    def _launch_split_supervisor(self, port, env_extra=None):
        fake_in_repo = self.repo / "fake_http_server.py"
        fake_in_repo.write_text(FAKE_SERVER, encoding="utf-8")
        launcher = self.repo / "launch_fake.py"
        launcher.write_text(
            "import os, subprocess, sys\n"
            "subprocess.Popen([sys.executable, os.environ['FAKE_SERVER_PATH'], sys.argv[1]]).wait()\n",
            encoding="utf-8")
        merged = {"FAKE_SERVER_PATH": str(fake_in_repo)}
        if env_extra:
            merged.update(env_extra)
        proc = self._run_supervisor(
            port, run_for=60, extra=["-ProbeTimeoutMs", "3000"],
            env_extra=merged,
            server_template='"{0}" {{port}}'.format(launcher))
        state = _wait_for(
            lambda: self._state()
            if self._state().get("owned_launch_pid")
            and self._state().get("owned_listen_pid")
            and self._state().get("gui_verified") else None, 20)
        self.assertTrue(state, "split supervisor did not publish owned launch and listener")
        self.assertNotEqual(int(state["owned_launch_pid"]), int(state["owned_listen_pid"]))
        return proc, state

    def _script_with_identity_override(self, pid, birth_ticks, image_path):
        source = SCRIPT.read_text(encoding="utf-8")
        anchor = ("                        $childBirth = [long]$kBirth\n"
                  "                        $childImage = [string]$kImage\n")
        if anchor not in source:
            return SCRIPT
        safe_image = str(image_path).replace("'", "''")
        injection = anchor + (
            f"                        if ($kidPid -eq {int(pid)}) {{\n"
            f"                            $childBirth = [long]{int(birth_ticks)}\n"
            f"                            $childImage = '{safe_image}'\n"
            "                        }\n")
        copy = self.base / "fixture_script.ps1"
        copy.write_text(source.replace(anchor, injection, 1), encoding="utf-8")
        return copy

    def _emergency_stop(self, port, expect_ok=True, env_extra=None, script_path=None):
        env = os.environ.copy()
        if env_extra:
            env.update({k: str(v) for k, v in env_extra.items()})
        completed = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(script_path or SCRIPT), "-EmergencyStop",
             "-Repo", str(self.repo), "-SupervisorDir", str(self.supervisor),
             "-ConfigDir", str(self.config), "-Port", str(port)],
            capture_output=True, text=True, timeout=45, env=env)
        self.assertTrue(completed.stdout.strip(), completed.stderr)
        result = json.loads(completed.stdout)
        if expect_ok:
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            self.assertTrue(result.get("ok"), result)
        else:
            self.assertNotEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            self.assertFalse(result.get("ok"), result)
        return result

    def _assert_port_evidence(self, result, port):
        self.assertTrue(result.get("ports_free"), result)
        checks = result.get("port_checks") or []
        self.assertTrue(any(int(c.get("port") or 0) == port and c.get("free")
                            for c in checks), checks)
        self.assertTrue(checks and all(c.get("free") for c in checks), checks)

    def test_emergency_stop_ends_supervisor_gui_and_launch_with_stale_marker(self):
        port = _free_port()
        proc, state = self._launch_split_supervisor(port)
        marker = self._state()
        marker["updated_at"] = "2000-01-01T00:00:00.0000000Z"
        (self.supervisor / "state.json").write_text(json.dumps(marker), encoding="utf-8")
        result = self._emergency_stop(port)
        self.assertIn(result["supervisor"], ("terminated", "gone"), result)
        self.assertIn(result["gui"], ("terminated", "gone"), result)
        self.assertIn(result["launch"], ("terminated", "gone"), result)
        self._assert_port_evidence(result, port)
        self.assertTrue(_wait_for(lambda: proc.poll() is not None, 8),
                        "stale marker stop left the supervisor alive")
        self.assertFalse(_pid_alive(int(state["supervisor_pid"])),
                         "stale marker stop left the supervisor alive")
        self.assertFalse(_pid_alive(int(state["owned_launch_pid"])),
                         "stale marker stop left the owned launch alive")
        self.assertFalse(_pid_alive(int(state["owned_listen_pid"])),
                         "stale marker stop left the GUI listener alive")
        self.assertFalse(_port_open(port), "stale marker stop left the GUI port open")

    def test_emergency_stop_ends_remaining_tree_when_recorded_pid_is_dead(self):
        port = _free_port()
        proc, state = self._launch_split_supervisor(port)
        proc.kill()
        proc.wait(timeout=5)
        time.sleep(0.3)
        result = self._emergency_stop(port)
        self.assertEqual(result["supervisor"], "gone", result)
        self.assertIn(result["gui"], ("terminated", "gone"), result)
        self.assertIn(result["launch"], ("terminated", "gone"), result)
        self._assert_port_evidence(result, port)
        self.assertFalse(_pid_alive(int(state["supervisor_pid"])),
                         "dead-PID stop left the supervisor alive")
        self.assertFalse(_pid_alive(int(state["owned_launch_pid"])),
                         "dead-PID stop left the owned launch alive")
        self.assertFalse(_pid_alive(int(state["owned_listen_pid"])),
                         "dead-PID stop left the GUI listener alive")
        self.assertFalse(_port_open(port), "dead-PID stop left the GUI port open")

    def test_emergency_stop_fails_closed_on_missing_or_corrupt_marker(self):
        port = _free_port()
        result = self._emergency_stop(port, expect_ok=False)
        self.assertEqual(result.get("error"), "ownership_marker_missing", result)
        (self.supervisor / "state.json").write_text("{not-json", encoding="utf-8")
        result = self._emergency_stop(port, expect_ok=False)
        self.assertEqual(result.get("error"), "ownership_marker_unreadable", result)

    def test_emergency_stop_refuses_mismatched_foreign_identity_and_signals_nothing(self):
        port = _free_port()
        innocent = subprocess.Popen(
            [sys.executable, "-c", "import time;time.sleep(60)"],
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.extra_procs.append(innocent)
        marker = {
            "updated_at": "2000-01-01T00:00:00.0000000Z",
            "supervisor_pid": innocent.pid, "supervisor_birth_ticks": 1,
            "supervisor_image_path": sys.executable,
            "owned_listen_pid": innocent.pid, "owned_listen_birth_ticks": 1,
            "owned_listen_image_path": sys.executable,
            "owned_launch_pid": innocent.pid, "owned_launch_birth_ticks": 1,
            "owned_launch_image_path": sys.executable,
        }
        (self.supervisor / "state.json").write_text(json.dumps(marker), encoding="utf-8")
        result = self._emergency_stop(port, expect_ok=False)
        self.assertEqual(result.get("error"), "refused_identity", result)
        refused = result.get("refused") or []
        self.assertTrue(refused, result)
        self.assertFalse(any(r.get("signalled") for r in refused), refused)
        self.assertTrue(all(r.get("reason") == "identity_mismatch" for r in refused), refused)
        self.assertIsNone(innocent.poll(),
                          "emergency stop killed a foreign process with a mismatched identity")
        time.sleep(0.3)
        self.assertIsNone(innocent.poll(),
                          "emergency stop killed a foreign process with a mismatched identity")

    def _active_state_probe(self, payload, current_pid=43210, raw=None):
        birth_ticks = int((time.time() - 3600) * 10_000_000) + 116444736000000000
        path = self.supervisor / "active_runs.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
        elif payload is None:
            if path.exists():
                path.unlink()
        else:
            if "pid" not in payload:
                payload["pid"] = current_pid
            if "generation" not in payload and payload["pid"]:
                payload["generation"] = "{}-{}".format(payload["pid"], birth_ticks)
            path.write_text(json.dumps(payload), encoding="utf-8")
        completed = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT), "-ActiveRunStateProbe",
             "-SupervisorDir", str(self.supervisor),
             "-ProbeCurrentPid", str(current_pid), "-ProbeCurrentBirthTicks", str(birth_ticks)],
            capture_output=True, text=True, timeout=45)
        self.assertTrue(completed.stdout.strip(), completed.stderr)
        return json.loads(completed.stdout)

    def test_active_run_marker_invalid_never_reads_as_zero(self):
        now = time.time()
        malformed = self._active_state_probe(None, raw="{not-json")
        self.assertEqual(malformed.get("Status"), "invalid", malformed)
        self.assertTrue(malformed.get("Unknown"), malformed)
        self.assertFalse(malformed.get("Fresh"), malformed)
        self.assertNotEqual(int(malformed.get("Count")), 0, malformed)

        future = self._active_state_probe({
            "count": 1, "run_ids": ["run-future"],
            "updated_at": now + 7200})
        self.assertEqual(future.get("Status"), "invalid", future)
        self.assertTrue(future.get("Unknown"), future)
        self.assertFalse(future.get("Fresh"), future)
        self.assertEqual(future.get("Reason"), "future_timestamp")

        missing = self._active_state_probe({
            "count": 1, "run_ids": ["run-missing-ts"]})
        self.assertEqual(missing.get("Status"), "invalid", missing)
        self.assertTrue(missing.get("Unknown"), missing)
        self.assertFalse(missing.get("Fresh"), missing)
        self.assertEqual(missing.get("Reason"), "missing_timestamp")

        missing_pid = self._active_state_probe({
            "pid": None, "count": 1, "run_ids": ["run-no-pid"],
            "updated_at": now})
        self.assertEqual(missing_pid.get("Status"), "invalid", missing_pid)
        self.assertTrue(missing_pid.get("Unknown"), missing_pid)

        bad_count = self._active_state_probe({
            "count": 2, "run_ids": ["run-one"], "updated_at": now})
        self.assertEqual(bad_count.get("Status"), "invalid", bad_count)
        self.assertTrue(bad_count.get("Unknown"), bad_count)

    def test_active_run_marker_is_bound_to_current_generation_and_timestamp(self):
        now = time.time()
        fresh = self._active_state_probe({
            "count": 1, "run_ids": ["run-live"], "updated_at": now})
        self.assertEqual(fresh.get("Status"), "fresh", fresh)
        self.assertTrue(fresh.get("Fresh"), fresh)
        self.assertEqual(int(fresh.get("Count")), 1, fresh)
        self.assertEqual(fresh.get("RunIds"), ["run-live"])
        self.assertFalse(fresh.get("Unknown"))

        foreign = self._active_state_probe({
            "pid": 999999, "count": 1, "run_ids": ["run-old"],
            "updated_at": now})
        self.assertEqual(foreign.get("Status"), "foreign_generation", foreign)
        self.assertFalse(foreign.get("Fresh"), foreign)
        self.assertLess(int(foreign.get("Count")), 0, foreign)
        self.assertTrue(foreign.get("Unknown"), foreign)

        bad_gen = self._active_state_probe({
            "count": 1, "run_ids": ["run-live"], "updated_at": now,
            "generation": "999999-1.000"})
        self.assertEqual(bad_gen.get("Status"), "invalid", bad_gen)
        self.assertTrue(bad_gen.get("Unknown"), bad_gen)

        stale = self._active_state_probe({
            "count": 1, "run_ids": ["run-old"], "updated_at": now - 90})
        self.assertEqual(stale.get("Status"), "stale", stale)
        self.assertFalse(stale.get("Fresh"), stale)
        self.assertLess(int(stale.get("Count")), 0, stale)
        self.assertTrue(stale.get("Unknown"))

    def test_active_run_marker_unknown_blocks_critical_recycle(self):
        port = _free_port()
        path = self.supervisor / "active_runs.json"
        path.write_text("{not-json", encoding="utf-8")
        proc = self._run_supervisor(
            port, run_for=7,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1", "-DrainTimeoutSeconds", "1"],
            env_extra={"FAKE_ACTIVE_RUNS": ""})
        log = _wait_for(lambda: self._log() if "active_runs_unknown" in self._log() else None, 12)
        self.assertTrue(log, "unknown active marker was not reported as unknown")
        time.sleep(1.5)
        self.assertNotIn("action=recovered", self._log())
        self.assertNotIn("BOUND hard", self._log())
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "active_runs_unknown" else None, 4)
        self.assertTrue(state, "supervisor did not record active_runs_unknown")
        self.assertTrue(_port_open(port))
        proc.communicate(timeout=25)

    def test_owned_listener_birth_ticks_use_filetime_epoch(self):
        port = _free_port()
        proc = self._run_supervisor(port, run_for=7)
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 12)
        self.assertTrue(state, "supervisor did not verify the listener")
        pid = int(state["owned_listen_pid"])
        stored = int(state["owned_listen_birth_ticks"])
        actual = _process_filetime_ticks(pid)
        self.assertIsNotNone(actual)
        self.assertEqual(stored, actual,
                         "birth ticks were not FILETIME for the live listener")
        self.assertLess(stored, 504911232000000000,
                        "birth ticks look like .NET ticks, not FILETIME")
        proc.communicate(timeout=25)

    def test_legacy_dotnet_birth_ticks_marker_still_names_exact_process(self):
        port = _free_port()
        fake = self._start_foreign(port)
        actual = _process_filetime_ticks(fake.pid)
        self.assertIsNotNone(actual)
        legacy = actual + 504911232000000000
        (self.supervisor / "state.json").write_text(json.dumps({
            "owned_listen_pid": fake.pid,
            "owned_listen_birth_ticks": legacy,
            "owned_listen_image_path": sys.executable,
            "owned_launch_pid": 0,
            "served_commit": "abd04bac",
        }), encoding="utf-8")
        proc = self._run_supervisor(port, run_for=8)
        self.assertTrue(_wait_for(lambda: "VERIFY healthy=True" in self._log(), 12),
                        "legacy .NET-tick identity was not matched to FILETIME")
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 8)
        self.assertTrue(state, "legacy identity did not restore ownership")
        self.assertEqual(int(state.get("owned_listen_pid") or 0), fake.pid)
        self.assertNotIn("not_owned", self._log())
        proc.communicate(timeout=25)

    def _emergency_stop_shared_host_case(self, *, birth_delta):
        port = _free_port()
        leaked_file = self.base / "shared_host_child.pid"
        grand_file = self.base / "shared_host_grandchild.pid"
        proc, state = self._launch_split_supervisor(
            port, env_extra={
                "FAKE_LEAK_CHILD_PIDFILE": str(leaked_file),
                "FAKE_LEAK_GRANDCHILD_PIDFILE": str(grand_file)})
        self.assertTrue(_wait_for(lambda: leaked_file.exists() and
                        leaked_file.read_text(encoding="utf-8").strip(), 10),
                        "owned tree did not spawn the fixture child")
        self.assertTrue(_wait_for(lambda: grand_file.exists() and
                        grand_file.read_text(encoding="utf-8").strip(), 10),
                        "fixture child did not spawn its grandchild")
        leaked_pid = int(leaked_file.read_text(encoding="utf-8").strip())
        grand_pid = int(grand_file.read_text(encoding="utf-8").strip())
        try:
            self.assertTrue(_pid_alive(leaked_pid), "fixture child was not alive")
            self.assertTrue(_pid_alive(grand_pid), "fixture grandchild was not alive")
            gui_birth = int(state["owned_listen_birth_ticks"])
            script = self._script_with_identity_override(
                leaked_pid, gui_birth + birth_delta,
                r"C:\Windows\System32\conhost.exe")
            result = self._emergency_stop(port, script_path=script)
            self.assertTrue(result.get("ok"), result)
            self.assertIn(result["supervisor"], ("terminated", "gone"), result)
            self.assertIn(result["gui"], ("terminated", "gone"), result)
            self.assertIn(result["launch"], ("terminated", "gone"), result)
            self._assert_port_evidence(result, port)
            targets = result.get("targets") or []
            target_pids = {int(t["pid"]) for t in targets}
            shared = result.get("shared_hosts") or []
            self.assertIn(leaked_pid, {int(h["pid"]) for h in shared}, result)
            self.assertNotIn(leaked_pid, target_pids,
                             "shared system host was treated as an owned target")
            self.assertNotIn(grand_pid, target_pids,
                             "child of a shared intermediary was admitted as owned")
            self.assertTrue(_pid_alive(leaked_pid),
                            "shared host fixture process was signalled")
            self.assertTrue(_pid_alive(grand_pid),
                            "ambiguous child of a shared host was signalled")
            not_owned = result.get("not_owned") or []
            self.assertIn(grand_pid, {int(n["pid"]) for n in not_owned}, result)
            self.assertTrue(all(not r.get("signalled") for r in not_owned), not_owned)
            self.assertFalse(_pid_alive(int(state["supervisor_pid"])))
            self.assertFalse(_pid_alive(int(state["owned_launch_pid"])))
            self.assertFalse(_pid_alive(int(state["owned_listen_pid"])))
        finally:
            for pid in (grand_pid, leaked_pid):
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10)
                except Exception:
                    pass

    def test_emergency_stop_ignores_recycled_parent_pid_process(self):
        port = _free_port()
        leaked_file = self.base / "recycled_child.pid"
        grand_file = self.base / "recycled_grandchild.pid"
        proc, state = self._launch_split_supervisor(
            port, env_extra={
                "FAKE_LEAK_CHILD_PIDFILE": str(leaked_file),
                "FAKE_LEAK_GRANDCHILD_PIDFILE": str(grand_file)})
        self.assertTrue(_wait_for(lambda: leaked_file.exists() and
                        leaked_file.read_text(encoding="utf-8").strip(), 10),
                        "owned tree did not spawn the fixture child")
        self.assertTrue(_wait_for(lambda: grand_file.exists() and
                        grand_file.read_text(encoding="utf-8").strip(), 10),
                        "fixture child did not spawn its grandchild")
        leaked_pid = int(leaked_file.read_text(encoding="utf-8").strip())
        grand_pid = int(grand_file.read_text(encoding="utf-8").strip())
        try:
            gui_birth = int(state["owned_listen_birth_ticks"])
            script = self._script_with_identity_override(
                leaked_pid, gui_birth - 10_000, sys.executable)
            result = self._emergency_stop(port, script_path=script)
            self.assertTrue(result.get("ok"), result)
            self.assertIn(result["supervisor"], ("terminated", "gone"), result)
            self.assertIn(result["gui"], ("terminated", "gone"), result)
            self.assertIn(result["launch"], ("terminated", "gone"), result)
            self._assert_port_evidence(result, port)
            target_pids = {int(t["pid"]) for t in (result.get("targets") or [])}
            self.assertNotIn(leaked_pid, target_pids,
                             "process older than its recorded parent was targeted")
            self.assertNotIn(grand_pid, target_pids,
                             "tree below an unowned recycled-parent process was targeted")
            not_owned = result.get("not_owned") or []
            self.assertIn(leaked_pid, {int(n["pid"]) for n in not_owned}, result)
            self.assertEqual(result.get("refused"), [], result)
            self.assertTrue(_pid_alive(leaked_pid),
                            "unowned recycled-parent process was signalled")
            self.assertTrue(_pid_alive(grand_pid),
                            "grandchild below the recycled-parent process was signalled")
            self.assertFalse(_pid_alive(int(state["supervisor_pid"])))
            self.assertFalse(_pid_alive(int(state["owned_launch_pid"])))
            self.assertFalse(_pid_alive(int(state["owned_listen_pid"])))
        finally:
            for pid in (grand_pid, leaked_pid):
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10)
                except Exception:
                    pass

    def test_emergency_stop_equal_birth_ticks_shared_host_is_not_owned(self):
        self._emergency_stop_shared_host_case(birth_delta=0)

    def test_emergency_stop_adopted_shared_host_before_parent_is_not_owned(self):
        self._emergency_stop_shared_host_case(birth_delta=-10_000)

    def test_emergency_stop_kills_only_owned_tree_under_churn_with_leaked_child(self):
        port = _free_port()
        leaked_file = self.base / "leaked_child.pid"
        persistent = []
        for _ in range(3):
            p = subprocess.Popen(
                [sys.executable, "-c", "import time;time.sleep(120)"],
                creationflags=subprocess.CREATE_NO_WINDOW)
            persistent.append(p)
            self.extra_procs.append(p)
        stop_file = self.base / "churn.stop"
        churn = self.base / "churn.py"
        churn.write_text(
            "import os, subprocess, sys, time\n"
            "while not os.path.exists(sys.argv[1]):\n"
            "    subprocess.Popen([sys.executable, '-c', "
            "'import time;time.sleep(0.05)'])\n"
            "    time.sleep(0.005)\n",
            encoding="utf-8")
        churn_proc = subprocess.Popen(
            [sys.executable, str(churn), str(stop_file)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.extra_procs.append(churn_proc)
        proc, state = self._launch_split_supervisor(
            port, env_extra={"FAKE_LEAK_CHILD_PIDFILE": str(leaked_file)})
        self.assertTrue(_wait_for(lambda: leaked_file.exists() and
                        leaked_file.read_text(encoding="utf-8").strip(), 10),
                        "owned tree did not spawn the leaked child")
        leaked_pid = int(leaked_file.read_text(encoding="utf-8").strip())
        self.assertTrue(_pid_alive(leaked_pid), "leaked child was not alive")
        result = self._emergency_stop(port)
        self.assertTrue(result.get("ok"), result)
        self.assertIn(result["supervisor"], ("terminated", "gone"), result)
        self.assertIn(result["gui"], ("terminated", "gone"), result)
        self.assertIn(result["launch"], ("terminated", "gone"), result)
        self._assert_port_evidence(result, port)
        targets = result.get("targets") or []
        target_pids = {int(t["pid"]) for t in targets}
        owned = {int(state["supervisor_pid"]), int(state["owned_listen_pid"]),
                 int(state["owned_launch_pid"]), leaked_pid}
        self.assertTrue(owned.issubset(target_pids), (owned, target_pids))
        for p in persistent:
            self.assertNotIn(p.pid, target_pids,
                             "unrelated process was a teardown target")
            self.assertIsNone(p.poll(),
                              "teardown killed an unrelated process")
        self.assertFalse(_pid_alive(leaked_pid),
                         "leaked child of the owned tree was left alive")
        self.assertFalse(_pid_alive(int(state["supervisor_pid"])))
        self.assertFalse(_pid_alive(int(state["owned_launch_pid"])))
        self.assertFalse(_pid_alive(int(state["owned_listen_pid"])))
        stop_file.write_text("stop", encoding="utf-8")

    def test_stop_query_failure_is_not_gone_and_critical_drain_stays_unresolved(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=18,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-CycleSeconds", "1", "-SimulateQueryFailure"])
        log = _wait_for(
            lambda: self._log() if ("BOUND stop_failed" in self._log()
                                    and "LAUNCH gui" in self._log()) else None,
            30)
        self.assertTrue(log, "stop query failure did not fail closed")
        self.assertIn("error=query_failed", log)
        self.assertIn("result=query_failed", log)
        time.sleep(1.0)
        log = self._log()
        self.assertNotIn("result=stopped", log)
        self.assertNotIn("action=recovered", log)
        self.assertEqual(log.count("LAUNCH gui"), 1,
                         "supervisor launched a duplicate after query failure")
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "stop_failed" else None, 15)
        self.assertTrue(state, "stop query failure was reported as resolved")
        self.assertEqual(state.get("last_stop_result"), "query_failed")
        self.assertTrue(_port_open(port), "GUI was reported gone after query failure")
        proc.communicate(timeout=35)

    def test_critical_drain_record_failure_stays_unresolved_until_durable(self):
        port = _free_port()
        obstacle = self.supervisor / "drain_timeout.json"
        obstacle.mkdir()
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "999999", "-SustainedOverrunCycles", "99",
                   "-DrainTimeoutSeconds", "1", "-CycleSeconds", "1"],
            env_extra={"FAKE_ACTIVE_RUNS": json.dumps({
                "count": 1, "run_ids": ["run-critical-1"]})})
        log = _wait_for(lambda: self._log() if "drain_timeout_write_failed" in self._log() else None, 14)
        self.assertTrue(log, "critical drain record failure was not reported")
        time.sleep(1.0)
        self.assertNotIn("action=recovered", self._log())
        state = _wait_for(lambda: self._state() if self._state().get("draining") else None, 4)
        self.assertTrue(state, "critical drain did not stay active after record failure")
        self.assertEqual(state.get("last_bound_action"), "drain_timeout_write_failed")
        self.assertIsNone(_read_json(self.supervisor / "drain_timeout.json"))
        obstacle.rmdir()
        self.assertTrue(_wait_for(lambda: _read_json(self.supervisor / "drain_timeout.json"), 8),
                        "critical drain timeout record was not retried")
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 12),
                        "critical drain did not resolve after durable record")
        proc.communicate(timeout=25)

    def test_health_probe_recovers_buffered_response_after_supervisor_stall(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=8,
            extra=["-ProbeTimeoutMs", "1200", "-SimulateStallMs", "2600"])
        line = _wait_for(
            lambda: next((ln for ln in self._log().splitlines()
                          if "START gui" in ln and "verified=true" in ln), None),
            14)
        self.assertTrue(line, "supervisor did not verify after a delayed tick")
        log = self._log()
        self.assertNotIn("VERIFY healthy=False", log)
        self.assertNotIn("reason=timeout", log)
        state = _wait_for(lambda: self._state() if self._state().get("gui_verified") else None, 4)
        self.assertTrue(state)
        proc.communicate(timeout=25)

    def test_recycle_recovers_owner_verified_with_no_duplicate_process(self):
        port = _free_port()
        proc = self._run_supervisor(
            port, run_for=14,
            extra=["-MemoryBoundMb", "1", "-HardRssMb", "10000",
                   "-CriticalFreeMb", "1", "-SustainedOverrunCycles", "2",
                   "-CycleSeconds", "1"])
        self.assertTrue(_wait_for(lambda: "action=recovered" in self._log(), 14),
                        "recycle did not recover")
        line = next(ln for ln in self._log().splitlines()
                    if "action=recovered" in ln)
        self.assertIn("page=verified", line)
        self.assertIn("api=ok", line)
        state = _wait_for(lambda: self._state() if self._state().get("last_bound_action") == "recycled" else None, 5)
        self.assertTrue(state)
        self.assertTrue(state.get("gui_verified"))
        self.assertEqual(state.get("served_commit"), "abd04bac")
        log = self._log()
        launched = {int(m) for m in re.findall(r"LAUNCH gui pid=(\d+)", log)}
        listened = {int(m) for m in re.findall(r"START gui launch_pid=\d+ listen_pid=(\d+)", log)}
        alive = {pid for pid in launched | listened if _pid_alive(pid)}
        live_pid = int(state["owned_listen_pid"])
        self.assertEqual(alive, {live_pid},
                         "expected exactly one owned live process, got {}".format(alive))
        self.assertLessEqual(len(listened), 2)
        self.assertTrue(_port_open(port))
        proc.communicate(timeout=25)


class DrainAdmissionTests(unittest.TestCase):
    def test_drain_signal_targets_only_the_old_pid_past_deadline(self):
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
            self.assertIsNotNone(service_control.read_drain_request(
                str(directory), now=now + 31, pid=999999))

    def test_drain_hold_binds_exact_identity_and_generation_past_deadline(self):
        from harness import service_control

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            now = time.time()
            (directory / "drain.json").write_text(json.dumps({
                "schema": 2, "hold": True,
                "target_pid": 999999,
                "target_birth_ticks": 111,
                "target_image_path": "synthetic.exe",
                "generation": "999999-111",
                "reason": "sustained_overrun",
                "requested_at": now, "deadline_at": now - 100,
            }), encoding="utf-8")
            self.assertIsNotNone(service_control.read_drain_request(
                str(directory), now=now, pid=999999,
                generation="999999-111", birth_ticks=111))
            self.assertIsNone(service_control.read_drain_request(
                str(directory), now=now, pid=999999,
                generation="999999-222", birth_ticks=222))
            self.assertEqual(service_control.read_drain_hold(
                str(directory), now=now, pid=999999,
                generation="999999-111", birth_ticks=222)["state"], "unknown")
            self.assertIsNone(service_control.read_drain_request(
                str(directory), now=now, pid=123456,
                generation="999999-111", birth_ticks=111))

    def test_conflicting_and_fractional_identity_cannot_admit(self):
        import threading
        import types
        from harness import service_control as sc, server
        from harness.errors import HarnessError

        pid = os.getpid()
        hold = {"schema": 2, "hold": True, "target_pid": pid,
                "target_birth_ticks": 111, "generation": f"{pid}-111"}
        alternatives = (
            {"target_pid": pid + 1.5},
            {"target_pid": True},
            {"target_birth_ticks": 111.8},
            {"target_birth_ticks": False},
            {"generation": []},
            {"generation": f"{pid}-222"},
            {"target_birth_ticks": 222},
            {"target_pid": pid + 1, "target_birth_ticks": "bad",
             "generation": ""},
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "drain.json"
            with mock.patch.object(sc, "supervisor_dir", return_value=temp), \
                 mock.patch.object(sc, "current_process_identity",
                                   return_value=(111, f"{pid}-111")):
                for change in alternatives:
                    with self.subTest(change=change):
                        path.write_text(json.dumps({**hold, **change}),
                                        encoding="utf-8")
                        self.assertEqual(sc.read_drain_hold()["state"], "unknown")
                        state = types.SimpleNamespace(
                            lock=threading.Lock(), runs={},
                            _save_run_record=mock.Mock(),
                            _publish_active_runs=mock.Mock(), _run_thread=mock.Mock())
                        with mock.patch.object(server.threading, "Thread") as worker:
                            with self.assertRaises(HarnessError):
                                server.UiState.create_run(state, "synthetic", {})
                            self.assertEqual(state.runs, {})
                            worker.assert_not_called()

    def test_verified_successor_admits_but_unverified_identity_holds(self):
        import threading
        import types
        from harness import service_control as sc, server
        from harness.errors import HarnessError

        pid = os.getpid()
        hold = {"schema": 2, "hold": True, "target_pid": pid,
                "target_birth_ticks": 111, "generation": f"{pid}-111",
                "deadline_at": 0}
        readings = (((0, ""), False), ((111, f"{pid}-111"), False),
                    ((222, f"{pid}-111"), False), ((222, f"{pid}-222"), True))
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "drain.json").write_text(json.dumps(hold),
                                                  encoding="utf-8")
            with mock.patch.object(sc, "supervisor_dir", return_value=temp):
                for identity, admits in readings:
                    with self.subTest(identity=identity):
                        state = types.SimpleNamespace(
                            lock=threading.Lock(), runs={},
                            _save_run_record=mock.Mock(),
                            _publish_active_runs=mock.Mock(), _run_thread=mock.Mock())
                        with mock.patch.object(sc, "current_process_identity",
                                               return_value=identity), \
                             mock.patch.object(server.threading, "Thread") as worker:
                            if admits:
                                server.UiState.create_run(state, "synthetic", {})
                                self.assertEqual(len(state.runs), 1)
                                worker.return_value.start.assert_called_once()
                            else:
                                with self.assertRaises(HarnessError):
                                    server.UiState.create_run(state, "synthetic", {})
                                self.assertEqual(state.runs, {})
                                worker.assert_not_called()

    def _create_run_with_drain(self, write_drain):
        from harness import server as ui_server

        old = os.environ.get("HARNESS_SUPERVISOR_DIR")
        with tempfile.TemporaryDirectory() as temp:
            os.environ["HARNESS_SUPERVISOR_DIR"] = temp
            try:
                write_drain(Path(temp) / "drain.json")
                state = ui_server.UiState(history_dir=Path(temp))
                with mock.patch.dict(ui_server.RUNNERS,
                                     {"verify": lambda *a: {"status": "ok"}}):
                    record = state.create_run("verify", {"prompt": "probe"})
                record["thread"].join(5)
                return record
            finally:
                if old is None:
                    os.environ.pop("HARNESS_SUPERVISOR_DIR", None)
                else:
                    os.environ["HARNESS_SUPERVISOR_DIR"] = old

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

    def test_unparseable_drain_file_blocks_admission(self):
        from harness import server as ui_server
        from harness.errors import HarnessError

        old = os.environ.get("HARNESS_SUPERVISOR_DIR")
        with tempfile.TemporaryDirectory() as temp:
            os.environ["HARNESS_SUPERVISOR_DIR"] = temp
            try:
                (Path(temp) / "drain.json").write_text("{broken", encoding="utf-8")
                state = ui_server.UiState(history_dir=Path(temp))
                with self.assertRaises(HarnessError):
                    state.create_run("chat", {"prompt": "during broken hold"})
            finally:
                if old is None:
                    os.environ.pop("HARNESS_SUPERVISOR_DIR", None)
                else:
                    os.environ["HARNESS_SUPERVISOR_DIR"] = old

    def test_malformed_birth_ticks_for_this_pid_blocks_admission(self):
        from harness import server as ui_server
        from harness.errors import HarnessError

        old = os.environ.get("HARNESS_SUPERVISOR_DIR")
        with tempfile.TemporaryDirectory() as temp:
            os.environ["HARNESS_SUPERVISOR_DIR"] = temp
            try:
                now = time.time()
                (Path(temp) / "drain.json").write_text(json.dumps({
                    "target_pid": os.getpid(),
                    "target_birth_ticks": "not-a-number",
                    "reason": "sustained_overrun",
                    "requested_at": now, "deadline_at": now + 30,
                }), encoding="utf-8")
                state = ui_server.UiState(history_dir=Path(temp))
                with self.assertRaises(HarnessError):
                    state.create_run("chat", {"prompt": "during bad identity"})
            finally:
                if old is None:
                    os.environ.pop("HARNESS_SUPERVISOR_DIR", None)
                else:
                    os.environ["HARNESS_SUPERVISOR_DIR"] = old

    def test_drain_hold_for_another_pid_still_admits(self):
        now = time.time()

        def write_drain(path):
            path.write_text(json.dumps({
                "target_pid": 999999, "reason": "sustained_overrun",
                "requested_at": now, "deadline_at": now + 30,
            }), encoding="utf-8")

        record = self._create_run_with_drain(write_drain)
        self.assertEqual(record["status"], "ok")

    def test_directory_at_drain_path_still_admits(self):
        def write_drain(path):
            path.mkdir()

        record = self._create_run_with_drain(write_drain)
        self.assertEqual(record["status"], "ok")


if __name__ == "__main__":
    unittest.main()
