"""The runtime and dispatch contract, pinned hermetically.

Every measured defect here is from 2026-12-02: a branch head admitted as its own
upstream, a dead tick pid reported as running, a CLI start that could override an
owner stop, CHECKOUT/installed/executing SHAs collapsed into one field, and focus
requests with no recorded caller. Every test works in a temp directory and never
reads or writes the live laptop state.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from driver_core import admission, control_authority, process
from harness import laptop_driver_ctl as ctl
from harness.errors import HarnessError
from scripts import windows_focus


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True,
                          capture_output=True, text=True)


class AdmissionRuleTests(unittest.TestCase):
    def _repo(self, tmp):
        root = Path(tmp)
        _git(root, "init", "-q")
        _git(root, "config", "user.email", "admission@example.com")
        _git(root, "config", "user.name", "admission")
        (root / "landed.txt").write_text("landed", encoding="utf-8")
        _git(root, "add", "landed.txt")
        _git(root, "commit", "-q", "-m", "landed")
        landed = _git(root, "rev-parse", "HEAD").stdout.strip()
        _git(root, "checkout", "-q", "-b", "cure")
        (root / "cure.txt").write_text("cure", encoding="utf-8")
        _git(root, "add", "cure.txt")
        _git(root, "commit", "-q", "-m", "cure")
        branch = _git(root, "rev-parse", "HEAD").stdout.strip()
        _git(root, "update-ref", "refs/remotes/origin/main", landed)
        return root, landed, branch

    def test_a_branch_head_is_not_admitted_and_a_landed_commit_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, landed, branch = self._repo(tmp)
            self.assertTrue(admission.lands_on_main(root, landed))
            self.assertFalse(admission.lands_on_main(root, branch))
            self.assertTrue(admission.is_ancestor(root, landed))
            self.assertFalse(admission.is_ancestor(root, branch))

    def test_admit_names_the_published_ref_when_it_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _landed, branch = self._repo(tmp)
            verdict = admission.admit(root)
            self.assertFalse(verdict["admitted"])
            self.assertEqual(verdict["checkout"], branch)
            self.assertIn("origin/main", verdict["reason"])
            _git(root, "checkout", "-q", _git(root, "rev-parse", "origin/main").stdout.strip())
            self.assertTrue(admission.admit(root)["admitted"])

    def test_the_three_shas_are_never_collapsed(self):
        report = admission.sha_report(checkout="a" * 40, installed="b" * 40, executing="b" * 40)
        self.assertEqual(report["checkout"], "a" * 40)
        self.assertEqual(report["installed"], "b" * 40)
        self.assertEqual(report["executing"], "b" * 40)
        self.assertFalse(report["consistent"])
        same = admission.sha_report(checkout="a" * 40, installed="a" * 40, executing="a" * 40)
        self.assertTrue(same["consistent"])


class PidProbeTests(unittest.TestCase):
    def test_the_real_probe_reads_a_live_and_a_dead_pid(self):
        self.assertTrue(process.pid_alive(os.getpid()))
        self.assertFalse(process.pid_alive(2147483646))
        self.assertFalse(process.pid_alive(None))
        self.assertFalse(process.pid_alive("not-a-pid"))


class OwnerStopAuthorityTests(unittest.TestCase):
    OWNER_STOP = {"enabled": False, "paused": False, "updated_by": "owner-stop-via-codex",
                  "updated_at": "2026-12-02T19:50:39Z"}

    def test_an_owner_stop_is_named_and_refuses_an_operator_start(self):
        self.assertEqual(control_authority.stop_authority(self.OWNER_STOP), "owner")
        refusal = control_authority.start_refusal(self.OWNER_STOP)
        self.assertIn("owner STOP", refusal)
        self.assertIn("owner-stop-via-codex", refusal)
        self.assertIn("--owner", refusal)
        self.assertEqual(control_authority.start_refusal(self.OWNER_STOP, owner_authorized=True), "")

    def test_an_operator_stop_does_not_block_a_start(self):
        operator = {"enabled": False, "updated_by": "cli"}
        self.assertEqual(control_authority.stop_authority(operator), "operator")
        self.assertEqual(control_authority.start_refusal(operator), "")

    def test_a_start_ends_the_stop_and_keeps_the_owner_authorization_as_history(self):
        started = control_authority.record_start(self.OWNER_STOP, by="owner-cli", owner_authorized=True)
        self.assertTrue(started["enabled"])
        self.assertEqual(started["stop_authority"], "operator")
        self.assertEqual(started["owner_resumed_by"], "owner-cli")


class WatchControlIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-contract-")
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True, exist_ok=True)
        env = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name, payload):
        (self.watch / name).write_text(json.dumps(payload), encoding="utf-8")

    def test_start_refuses_an_owner_stop_without_authorization(self):
        self._write("control.json", {"enabled": False, "paused": False,
                                     "updated_by": "owner-stop-via-codex",
                                     "updated_at": "2026-12-02T19:50:39Z"})
        with self.assertRaises(HarnessError) as caught:
            ctl.driver_watch_control("start", by="cli")
        self.assertIn("owner STOP", str(caught.exception))
        with patch("sys.stdout") as printed:
            self.assertEqual(ctl.run_cli(["start"]), 2)
        written = "".join(str(call.args[0]) for call in printed.write.call_args_list)
        self.assertIn("refused", written)
        self.assertIn("owner STOP", written)
        started = ctl.driver_watch_control("start", by="confused-operator", owner_authorized=True)
        self.assertTrue(started["enabled"])
        self.assertEqual(started["stop_authority"], "operator")

    def test_stop_terminates_the_recorded_child_before_reporting_stopped(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: child.poll() is None and child.kill())
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": child.pid,
                                    "exit_code": None})
        self._write("watch-tick.json", {"pid": child.pid, "state": "running",
                                        "started_at": now})
        result = ctl.driver_watch_control("stop", by="cli")
        self.assertTrue(result["child_terminated"])
        self.assertTrue(result["child_gone"])
        self.assertEqual(result["state"], "stopped")
        child.wait(timeout=10)
        self.assertFalse(process.pid_alive(child.pid))

    def test_stop_refuses_to_kill_a_pid_that_is_not_the_recorded_tick(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: child.poll() is None and child.kill())
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": child.pid,
                                    "exit_code": None})
        self._write("watch-tick.json", {"pid": child.pid + 1, "state": "running",
                                        "started_at": now})
        result = ctl.driver_watch_control("stop", by="cli")
        self.assertFalse(result["child_gone"])
        self.assertEqual(result["state"], "stop-pending")
        self.assertIn("does not match the recorded tick", result["child_kill_refusal"])
        child.kill()

    def test_stopped_is_not_reported_until_the_child_is_gone(self):
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": os.getpid(),
                                    "exit_code": None, "enabled": True})
        pending = ctl.driver_watch_control("stop", by="cli")
        self.assertEqual(pending["state"], "stop-pending")
        self.assertFalse(pending["child_gone"])
        self.assertIn("still running", pending["status_detail"])
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": 2147483646,
                                    "exit_code": None, "enabled": True})
        stopped = ctl.driver_watch_control("stop", by="cli")
        self.assertEqual(stopped["state"], "stopped")
        self.assertTrue(stopped["child_gone"])

    def test_status_reports_checkout_installed_and_executing_separately(self):
        home = Path(self.tmp) / "runtime" / "da53bc726843"
        home.mkdir(parents=True)
        (home / ".runtime-pin.json").write_text(json.dumps(
            {"sha": "b" * 40, "manifest": {"scripts/x.py": "0" * 64}}), encoding="utf-8")
        self._write("control.json", {"enabled": False, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "stopped", "head_sha": "a" * 40,
                                    "runtime_home": str(home), "runtime_state": "pinned",
                                    "pid": 0, "exit_code": 0})
        status = ctl.driver_watch_status()
        self.assertEqual(status["shas"]["checkout"], "a" * 40)
        self.assertEqual(status["shas"]["installed"], "b" * 40)
        self.assertEqual(status["shas"]["executing"], "b" * 40)
        self.assertFalse(status["shas"]["consistent"])


class FocusCallerTraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-focus-")
        env = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": self.tmp,
            "HARNESS_DRIVER_FOCUS_TRACE": str(Path(self.tmp) / "focus-requests.jsonl"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _lines(self):
        path = Path(self.tmp) / "focus-requests.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_a_focus_request_records_its_caller_and_result(self):
        windows_focus.record_request(1234, True)
        record = self._lines()[-1]
        self.assertEqual(record["hwnd"], 1234)
        self.assertTrue(record["granted"])
        self.assertIn("test_a_focus_request_records_its_caller_and_result", record["caller"])

    def test_an_already_foreground_window_still_records_the_request(self):
        self.assertTrue(windows_focus.activate_exact(77, lambda: 77, guard=False))
        record = self._lines()[-1]
        self.assertEqual(record["hwnd"], 77)
        self.assertTrue(record["granted"])
        self.assertIn("test_an_already_foreground_window_still_records_the_request",
                      record["caller"])


class ActivationGuardTests(unittest.TestCase):
    """Measured 2026-12-02 20:28:55Z: a stopped driver still moved the owner's focus.

    ``foreground_blocker`` called ``SetForegroundWindow`` on the real FreeBuff
    window from a test run; control.json had said enabled=false since 19:50:39Z.
    Every activation now goes through ``activate_exact``'s guard, which refuses
    while the control is stopped or paused, or the suite is isolated.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-activation-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.control = Path(self.tmp) / "control.json"
        self.trace = Path(self.tmp) / "focus-requests.jsonl"
        env = patch.dict(os.environ, {
            "HARNESS_DRIVER_CONTROL_FILE": str(self.control),
            "HARNESS_DRIVER_FOCUS_TRACE": str(self.trace),
        })
        env.start()
        self.addCleanup(env.stop)
        # Exercise the control gate itself, not the suite-wide isolation gate.
        os.environ.pop(windows_focus.ISOLATION_ENV, None)
        self.addCleanup(os.environ.__setitem__, windows_focus.ISOLATION_ENV, "1")

    def _write_control(self, payload):
        self.control.write_text(json.dumps(payload), encoding="utf-8")

    def _trace_lines(self):
        return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]

    def test_an_owner_stop_refuses_the_change_without_touching_the_desktop(self):
        self._write_control({"enabled": False, "paused": False,
                             "updated_by": "owner-stop-via-codex",
                             "updated_at": "2026-12-02T19:50:39Z"})
        foreground = Mock()
        self.assertFalse(windows_focus.activate_exact(223019798, foreground))
        foreground.assert_not_called()
        record = self._trace_lines()[-1]
        self.assertFalse(record["granted"])
        self.assertEqual(record["pid"], os.getpid())
        self.assertIn("owner-stop-via-codex", record["reason"])

    def test_a_pause_also_refuses_and_names_the_record(self):
        self._write_control({"enabled": True, "paused": True, "updated_by": "cli"})
        foreground = Mock()
        self.assertFalse(windows_focus.activate_exact(5, foreground))
        foreground.assert_not_called()
        self.assertIn("paused", self._trace_lines()[-1]["reason"])

    def test_an_enabled_control_still_activates(self):
        self._write_control({"enabled": True, "paused": False, "updated_by": "cli"})
        self.assertTrue(windows_focus.activate_exact(77, lambda: 77))
        record = self._trace_lines()[-1]
        self.assertTrue(record["granted"])
        self.assertNotIn("reason", record)

    def test_the_suite_isolation_flag_refuses_even_with_an_enabled_control(self):
        self._write_control({"enabled": True, "paused": False, "updated_by": "cli"})
        with patch.dict(os.environ, {windows_focus.ISOLATION_ENV: "1"}):
            foreground = Mock()
            self.assertFalse(windows_focus.activate_exact(9, foreground))
            foreground.assert_not_called()
            self.assertIn("disabled for this process", self._trace_lines()[-1]["reason"])

    def test_an_unreadable_control_refuses_instead_of_activating(self):
        self.control.write_text("{", encoding="utf-8")
        foreground = Mock()
        self.assertFalse(windows_focus.activate_exact(11, foreground))
        foreground.assert_not_called()
        self.assertIn("unreadable", self._trace_lines()[-1]["reason"])


class ProcessTerminationTests(unittest.TestCase):
    def test_a_live_child_is_terminated(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.assertTrue(process.pid_alive(child.pid))
            self.assertTrue(process.terminate(child.pid, timeout=5.0))
            child.wait(timeout=10)
            self.assertFalse(process.pid_alive(child.pid))
        finally:
            if child.poll() is None:
                child.kill()

    def test_a_dead_pid_reads_as_stopped_without_a_signal(self):
        self.assertTrue(process.terminate(2147483646))

    def test_the_probe_never_terminates_itself(self):
        self.assertFalse(process.terminate(os.getpid()))


class HoldStopTests(unittest.TestCase):
    def test_a_stop_ends_a_hold_that_has_not_gone_quiet(self):
        from scripts import windows_freebuff_watch as watch

        self.assertFalse(watch.wait_for_quiet_window(
            idle=lambda: False, sleep=lambda seconds: None,
            clock=lambda: 0.0, stopped=lambda: True))

    def test_a_quiet_desktop_still_passes_without_a_stop(self):
        from scripts import windows_freebuff_watch as watch

        self.assertTrue(watch.wait_for_quiet_window(
            idle=lambda: True, sleep=lambda seconds: None,
            clock=lambda: 0.0, stopped=lambda: False))


if __name__ == "__main__":
    unittest.main()
