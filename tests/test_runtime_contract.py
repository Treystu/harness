"""The runtime and dispatch contract, pinned hermetically.

Every measured defect here is from 2026-12-02: a branch head admitted as its own
upstream, a dead tick pid reported as running, a CLI start that could override an
owner stop, CHECKOUT/installed/executing SHAs collapsed into one field, and focus
requests with no recorded caller. Every test works in a temp directory and never
reads or writes the live laptop state.
"""
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from driver_core import activation, admission, control_authority, osal, process, watch_readiness
from driver_core.errors import OsalError
from harness import laptop_driver_ctl as ctl
from harness.errors import HarnessError
from scripts import windows_focus


def _reap(child):
    """Kill if needed and wait, so a test never leaves a Popen to GC."""
    if child.poll() is None:
        child.kill()
    child.wait(timeout=10)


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


class _HomeRecordReader:
    """The one reader the launcher needs from the home producer: the record."""

    @staticmethod
    def read_pin(home):
        path = Path(home) / ".runtime-pin.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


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
        readiness = patch.object(watch_readiness, "require_watch_readiness", return_value={})
        readiness.start()
        self.addCleanup(readiness.stop)

    def _write(self, name, payload):
        (self.watch / name).write_text(json.dumps(payload), encoding="utf-8")

    def _pinned_home(self):
        """A runtime home that carries the install record the launcher declares.

        The launcher declares the home's own install record as the identity it
        binds to the tick, so a fixture home without one refuses (exit 8) --
        which is the point of the boundary, not something this test is about.
        """
        import hashlib

        home = Path(self.tmp) / "runtime-home"
        for name, text in (("harness/__init__.py", "__version__ = '0.5.1'\n"),
                           ("driver_core/__init__.py", ""),
                           ("scripts/__init__.py", "")):
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        entries = {}
        for name in ("harness", "driver_core", "scripts"):
            for path in sorted((home / name).rglob("*.py")):
                entries[path.relative_to(home).as_posix()] = hashlib.sha256(
                    path.read_bytes()).hexdigest()
        (home / ".runtime-pin.json").write_text(
            json.dumps({"sha": "a" * 40, "manifest": entries}), encoding="utf-8")
        return home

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

    def test_cli_owner_resume_only_releases_the_named_stop_generation(self):
        self._write("control.json", {"enabled": False, "stop_authority": "owner",
                                     "updated_by": "owner-github-12", "stop_generation": "first",
                                     "owner_stop_comment": 12})
        with patch("sys.stdout"):
            self.assertEqual(ctl.run_cli(["start", "--owner"]), 0)
        control = json.loads((self.watch / "control.json").read_text())
        self.assertTrue(control["enabled"])
        self.assertEqual(control_authority.stop_authority(control), "operator")
        self.assertEqual(control["owner_resumed_stop_generation"], "first")
        self.assertFalse(ctl.record_owner_stop_request(12, "already acknowledged")["owner_stop_active"])
        self.assertTrue(ctl.record_owner_stop_request(13, "new STOP")["owner_stop_active"])

    def test_a_new_stop_after_owner_observed_the_previous_generation_wins(self):
        self._write("control.json", {"enabled": False, "stop_authority": "owner",
                                     "updated_by": "owner-github-12", "stop_generation": "first"})
        original_read = ctl._read_control_record

        def read_then_stop(default):
            observed = original_read(default)
            self._write("control.json", dict(observed, stop_generation="newer"))
            return observed

        with patch.object(ctl, "_read_control_record", side_effect=[
                Mock(), Mock()]) as read:
            calls = iter((read_then_stop, original_read))
            read.side_effect = lambda default: next(calls)(default)
            with patch.object(ctl, "_set_task_state") as scheduler:
                with self.assertRaisesRegex(HarnessError, "STOP_GENERATION_CHANGED"):
                    ctl.driver_watch_control("start", by="owner-cli", owner_authorized=True)
        scheduler.assert_not_called()
        self.assertFalse(original_read({})["enabled"])
        self.assertEqual(original_read({})["stop_generation"], "newer")

    def test_typed_start_refusals_do_not_write_control_or_call_scheduler(self):
        self._write("control.json", {"enabled": False, "paused": False})
        before = (self.watch / "control.json").read_bytes()
        for code in ("PORT_CLOSED", "CONTROL_FILE_ABSENT", "CONTROL_FILE_UNREADABLE", "IDENTITY_MISMATCH",
                     "AUTH_FAILURE", "TIMEOUT", "COMPETING_TASKS", "INVENTORY_INCOMPLETE"):
            with self.subTest(code=code), patch.object(ctl, "_set_task_state") as scheduler, \
                    patch.object(watch_readiness, "require_watch_readiness",
                                 side_effect=watch_readiness.ReadinessRefused(code)):
                with self.assertRaises(HarnessError) as caught:
                    ctl.driver_watch_control("start", by="cli")
                self.assertEqual(caught.exception.kind, code)
                scheduler.assert_not_called()
                self.assertEqual((self.watch / "control.json").read_bytes(), before)

    def test_lower_authority_writes_do_not_clear_a_legacy_owner_stop(self):
        for action in ("pause", "stop", "install"):
            with self.subTest(action=action):
                self._write("control.json", {
                    "enabled": False, "paused": False, "updated_by": "owner-stop-via-codex"})
                if action == "install":
                    ctl.install_laptop_watch(driver_root=self.tmp)
                else:
                    ctl.driver_watch_control(action, by="cli")
                with self.assertRaisesRegex(HarnessError, "owner STOP"):
                    ctl.driver_watch_control("start", by="gui")

    def test_authenticated_f7_directive_persists_a_hold_without_claiming_stopped(self):
        from scripts import windows_freebuff_watch as watch
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": os.getpid(), "exit_code": None})
        comment = {"id": 7290788477, "user": {"id": watch.OWNER_ID},
                   "body": "OWNER STOP — Driver Manager (vision driver): STOP UNTIL UNIFIED AND VERIFIED WORKING FULLY\nReason: recovery remains unverified."}
        older_pause = {"id": comment["id"] - 1, "user": comment["user"], "body": "PAUSE"}
        with patch.object(watch, "_sync_issue_comments", return_value=[older_pause, comment]), \
                patch.object(watch, "issue_comment") as post, \
                patch.object(ctl.driver_process, "terminate") as terminate:
            self.assertEqual(watch.pause_requested(), comment["id"])
        control = json.loads((self.watch / "control.json").read_text())
        self.assertFalse(control["enabled"])
        self.assertEqual(control["stop_authority"], "owner")
        self.assertEqual(control["owner_stop_comment"], comment["id"])
        self.assertEqual(ctl.driver_watch_status()["state"], "stop-pending")
        terminate.assert_not_called()
        post.assert_not_called()
        with self.assertRaisesRegex(HarnessError, "owner STOP"):
            ctl.driver_watch_control("resume", by="gui")

    def test_action_guard_rechecks_local_control_after_oversight_read(self):
        from scripts import windows_freebuff_watch as watch
        self._write("control.json", {"enabled": True, "paused": False})

        def oversight_read():
            self._write("control.json", {"enabled": False, "paused": False})

        with patch.object(watch, "pause_requested", side_effect=oversight_read):
            with self.assertRaisesRegex(RuntimeError, "local driver control revoked"):
                watch.guard_approval()

    def test_paused_control_blocks_action_before_oversight_read(self):
        from scripts import windows_freebuff_watch as watch
        self._write("control.json", {"enabled": True, "paused": True})
        with patch.object(watch, "pause_requested") as oversight_read:
            with self.assertRaisesRegex(RuntimeError, "local driver control revoked"):
                watch.guard_approval()
        oversight_read.assert_not_called()

    def test_stop_and_native_emission_serialize_on_the_control_file(self):
        from scripts.windows_freebuff_dispatch import Dispatch

        self._write("control.json", {"enabled": True, "paused": False})
        input_entered = threading.Event()
        release_input = threading.Event()
        stop_started = threading.Event()
        stop_finished = threading.Event()
        errors = []

        def emit():
            input_entered.set()
            if not release_input.wait(timeout=2):
                raise RuntimeError("test did not release native emission")

        def stop():
            stop_started.set()
            ctl.record_owner_stop_request(7290788477, "fixture STOP")
            stop_finished.set()

        def run(action):
            try:
                action()
            except Exception as error:  # surfaced on the test thread
                errors.append(error)

        sender = threading.Thread(target=run, args=(lambda: Dispatch.emit_local_input(emit),))
        stopper = threading.Thread(target=run, args=(stop,))
        sender.start()
        try:
            self.assertTrue(input_entered.wait(timeout=2))
            stopper.start()
            self.assertTrue(stop_started.wait(timeout=2))
            self.assertFalse(stop_finished.wait(timeout=0.1))
        finally:
            release_input.set()
            sender.join(timeout=3)
            if stopper.ident is not None:
                stopper.join(timeout=3)
        self.assertEqual(errors, [])
        self.assertTrue(stop_finished.is_set())
        another_input = Mock()
        with self.assertRaisesRegex(RuntimeError, "local driver control revoked"):
            Dispatch.emit_local_input(another_input)
        another_input.assert_not_called()

    def test_stop_between_composer_characters_prevents_later_emission(self):
        from scripts.windows_freebuff_dispatch import Dispatch

        self._write("control.json", {"enabled": True, "paused": False})
        dispatch = object.__new__(Dispatch)
        dispatch.composer_renderer = 101
        dispatch.renderer_alive = Mock(return_value=True)
        dispatch.user = Mock()
        dispatch.text = "xyz"
        actual_post = dispatch.post_renderer_input

        def stop_after_first_post(*args):
            result = actual_post(*args)
            ctl.record_owner_stop_request(7290788477, "fixture STOP")
            return result

        dispatch.post_renderer_input = stop_after_first_post
        with self.assertRaisesRegex(RuntimeError, "local driver control revoked"):
            dispatch._type_text_impl(None, {"text": dispatch.text})
        dispatch.user.PostMessageW.assert_called_once_with(101, 0x0102, ord("x"), 1)
        self.assertEqual(dispatch._composer_posted, 1)

    def test_f7_directive_rejects_untrusted_quoted_and_wrong_target_lookalikes(self):
        from scripts import windows_freebuff_watch as watch
        marker = "OWNER STOP — Driver Manager (vision driver): STOP UNTIL UNIFIED AND VERIFIED WORKING FULLY"
        bodies = ["> " + marker, "Reference:\n" + marker,
                  marker.replace("vision driver", "another driver"), "`" + marker + "`"]
        for body in bodies:
            with self.subTest(body=body):
                self.assertFalse(watch.owner_stop_directive({"user": {"id": watch.OWNER_ID}, "body": body}))
        self.assertFalse(watch.owner_stop_directive({"user": {"id": 123}, "body": marker}))

    def test_start_and_stop_serialize_the_control_write_and_scheduler_action(self):
        start_entered = threading.Event()
        release_start = threading.Event()
        actions = []

        def scheduler(action):
            if action == "start":
                start_entered.set()
                if not release_start.wait(5):
                    raise AssertionError("start fixture was not released")
            actions.append(action)

        with patch.object(ctl, "_set_task_state", side_effect=scheduler):
            with ThreadPoolExecutor(max_workers=2) as pool:
                start = pool.submit(ctl.driver_watch_control, "start", by="cli")
                self.assertTrue(start_entered.wait(5))
                stop = pool.submit(ctl.driver_watch_control, "stop", by="owner-test")
                try:
                    # Stop must wait for the complete earlier transaction,
                    # including its in-flight scheduler command.
                    with self.assertRaises(FuturesTimeoutError):
                        stop.result(timeout=0.1)
                finally:
                    release_start.set()
                start.result(timeout=5)
                self.assertEqual(stop.result(timeout=5)["state"], "stopped")
        self.assertEqual(actions, ["start", "stop"])
        with self.assertRaisesRegex(HarnessError, "owner STOP"):
            ctl.driver_watch_control("resume", by="cli")

    def test_a_separate_cli_process_uses_the_same_control_transaction_lock(self):
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        code = ("from harness import laptop_driver_ctl as c; "
                "print('attempting', flush=True); "
                "print(c.driver_watch_control('stop', by='owner-test')['state'], flush=True)")
        with osal.audit_path_lock(str(ctl.control_path())):
            child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True,
                                     **({"creationflags": subprocess.CREATE_NO_WINDOW}
                                        if os.name == "nt" else {}))
            self.addCleanup(_reap, child)
            self.assertEqual(child.stdout.readline().strip(), "attempting")
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=0.2)
            self.assertTrue(json.loads((self.watch / "control.json").read_text())["enabled"])
        stdout, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "stopped")

    def test_stop_during_pinning_revokes_late_launcher_admission(self):
        self._write("control.json", {"enabled": True, "driver_root": self.tmp})
        home = self._pinned_home()
        namespace = {"__name__": "run_watch_startup_race"}
        exec(compile(ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        reached_pin = threading.Event()
        release_pin = threading.Event()

        def hold_pin(root):
            reached_pin.set()
            if not release_pin.wait(5):
                raise AssertionError("pin fixture was not released")
            return str(home), "pinned", "", "a" * 40

        with patch.dict(namespace, {"pinned_runtime_root": hold_pin,
                                   "_ensure_shim": lambda *args: {"state": "match"},
                                   "_runtime_home_module": lambda root: _HomeRecordReader,
                                   "_install_hidden_subprocess_default": lambda: None}), \
                patch.object(process, "begin_watch_lifetime") as begin, \
                patch.dict(os.environ), patch.object(sys, "path", sys.path.copy()), \
                ThreadPoolExecutor(max_workers=1) as pool:
            tick = pool.submit(namespace["run_tick"])
            try:
                self.assertTrue(reached_pin.wait(5))
                stopped = ctl.driver_watch_control("stop", by="owner-test")
                self.assertFalse(stopped["enabled"])
                self.assertFalse(stopped["child_gone"])
            finally:
                release_pin.set()
            self.assertEqual(tick.result(timeout=5), 0)
            begin.assert_not_called()
            self.assertFalse((self.watch / "watch-lifetime.json").exists())
            self.assertEqual(namespace["run_tick"](force=True), 0)
            begin.assert_not_called()
            self.assertEqual(ctl.driver_watch_status()["stop_authority"], "owner")

    def test_stop_terminates_the_recorded_child_before_reporting_stopped(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(_reap, child)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._write("control.json", {"enabled": True, "paused": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": child.pid,
                                    "exit_code": None})
        self._write("watch-tick.json", {"pid": child.pid, "state": "running",
                                        "started_at": now,
                                        "identity": process.process_identity(child.pid)})
        result = ctl.driver_watch_control("stop", by="cli")
        self.assertTrue(result["child_terminated"])
        self.assertEqual(result["child_gone"], os.name != "nt")
        self.assertEqual(result["state"], "stop-unverified" if os.name == "nt" else "stopped")
        child.wait(timeout=10)
        self.assertFalse(process.pid_alive(child.pid))

    def test_stop_refuses_to_kill_a_pid_that_is_not_the_recorded_tick(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(_reap, child)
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
        _reap(child)
        self.assertFalse(process.pid_alive(child.pid))

    def test_stop_refuses_a_reused_pid_even_with_a_fresh_matching_heartbeat(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._write("control.json", {"enabled": True, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": os.getpid(), "exit_code": None})
        self._write("watch-tick.json", {"pid": os.getpid(), "state": "running",
                                        "started_at": now, "identity": "previous-process"})
        with patch.object(ctl.driver_process, "terminate_owned") as terminate:
            result = ctl.driver_watch_control("stop", by="cli")
        terminate.assert_not_called()
        self.assertFalse(result["child_gone"])
        self.assertIn("creation identity matched=False", result["child_kill_refusal"])

    def test_refresh_reports_a_surviving_child_after_its_tick_is_gone(self):
        self._write("control.json", {"enabled": False, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": 2147483646, "exit_code": None})
        self._write("watch-tick.json", {"pid": 2147483646, "state": "running", "identity": "old-root"})
        self._write("stop-proof.json", {"tick_pid": 2147483646, "tick_identity": "old-root",
            "members": [{"pid": 2147483646, "identity": "old-root"},
                        {"pid": os.getpid(), "identity": process.process_identity(os.getpid())}]})
        result = ctl.driver_watch_status()
        self.assertEqual(result["state"], "stop-pending")
        self.assertIn(str(os.getpid()), result["status_detail"])

    def test_inaccessible_stop_members_remain_unverified(self):
        with patch.object(process, "process_identity", return_value=""), \
                patch.object(process, "process_absence", return_value=None):
            live, unknown = ctl._remaining_stop_members([{"pid": 123, "identity": "recorded"}])
        self.assertEqual(live, [])
        self.assertEqual(unknown, [123])

    @unittest.skipUnless(os.name == "nt", "Windows legacy snapshot contract")
    def test_a_finished_legacy_tick_is_not_lifetime_proof(self):
        self._write("control.json", {"enabled": False, "updated_by": "owner-test"})
        self._write("watch-tick.json", {"state": "finished", "pid": 2147483646})
        self._write("status.json", {"state": "idle_watching", "pid": 2147483646, "exit_code": 0})
        self.assertEqual(ctl.driver_watch_status()["state"], "stop-unverified")

    @unittest.skipUnless(os.name == "nt", "Windows watch lifetime controller")
    def test_controller_stop_uses_the_published_lifetime_and_persists_zero_member_proof(self):
        code = ("import json,subprocess,sys,time;from driver_core import process;"
                "r=process.begin_watch_lifetime();"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
                "creationflags=subprocess.DETACHED_PROCESS,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
                "print(json.dumps([r,p.pid]),flush=True);time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stderr.close)
        self.addCleanup(_reap, child)
        lifetime, descendant = json.loads(child.stdout.readline())
        sentinel = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(_reap, sentinel)
        self._write("control.json", {"enabled": True, "updated_by": "cli"})
        self._write("watch-lifetime.json", lifetime)
        # The runner can finish writing status before its PID or descendants exit.
        self._write("status.json", {"state": "idle_watching", "pid": child.pid, "exit_code": 0})
        self._write("watch-tick.json", {"state": "finished", "pid": child.pid})
        stop_job = process.stop_watch_lifetime

        def stop_after_latch(record, *, timeout):
            control = json.loads((self.watch / "control.json").read_text())
            self.assertFalse(control["enabled"])
            self.assertEqual(control["stop_authority"], "owner")
            self.assertEqual(ctl.driver_watch_status()["state"], "stop-pending")
            return stop_job(record, timeout=timeout)

        with patch.object(process, "stop_watch_lifetime", side_effect=stop_after_latch):
            result = ctl.driver_watch_control("stop", by="owner-test")
        self.assertTrue(result["child_gone"], result)
        self.assertEqual(result["state"], "stopped")
        child.wait(timeout=10)
        self.assertTrue(process.process_absence(descendant))
        self.assertIsNone(sentinel.poll())
        proof = json.loads((self.watch / "stop-proof.json").read_text())
        self.assertTrue(proof["job_verified"])
        self.assertEqual(ctl.driver_watch_status()["state"], "stopped")
        restart = subprocess.run([sys.executable, "-c", "from harness import laptop_driver_ctl as c;"
                                  "s=c.driver_watch_status();print(s['state'],s['stop_authority'])"],
                                 capture_output=True, text=True, timeout=10,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(restart.returncode, 0, restart.stderr)
        self.assertEqual(restart.stdout.strip(), "stopped owner")

    def test_failed_job_exit_stays_unverified_after_refresh(self):
        self._write("control.json", {"enabled": True, "updated_by": "cli"})
        self._write("watch-lifetime.json", {"pid": 123, "identity": "windows:1", "job_name": "job"})
        self._write("stop-proof.json", {"tick_pid": 123, "tick_identity": "windows:2",
                                       "job_name": "job", "job_verified": True})
        failed = {"verified": False, "detail": "watch lifetime cannot be opened or verified"}
        with patch.object(process, "stop_watch_lifetime", return_value=failed), \
                patch.object(process, "watch_lifetime_status", return_value=failed):
            self.assertEqual(ctl.driver_watch_status()["state"], "running")
            result = ctl.driver_watch_control("stop", by="owner-test")
            self.assertFalse(result["child_gone"])
            self.assertEqual(result["state"], "stop-unverified")
            self.assertEqual(ctl.driver_watch_status()["state"], "stop-unverified")

    @unittest.skipUnless(os.name == "nt", "Windows legacy snapshot contract")
    def test_native_legacy_stop_terminates_captured_processes_without_claiming_the_lifetime(self):
        code = ("import subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW);"
                "print(p.pid,flush=True);time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stderr.close)
        self.addCleanup(_reap, child)
        descendant = int(child.stdout.readline())
        self.addCleanup(process.terminate, descendant)
        self._write("control.json", {"enabled": True, "updated_by": "cli"})
        self._write("status.json", {"state": "running_tick", "pid": child.pid, "exit_code": None})
        self._write("watch-tick.json", {"pid": child.pid, "state": "running",
            "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "identity": process.process_identity(child.pid)})
        result = ctl.driver_watch_control("stop", by="cli")
        self.assertEqual(result["state"], "stop-unverified", result)
        self.assertTrue(result["child_terminated"])
        self.assertFalse(result["child_gone"])
        self.assertFalse(process.pid_alive(descendant))
        self.assertFalse(process.pid_alive(child.pid))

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
        self.assertEqual(stopped["state"], "stop-unverified" if os.name == "nt" else "stopped")
        self.assertEqual(stopped["child_gone"], os.name != "nt")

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

    def test_a_test_process_cannot_activate_even_an_already_foreground_window(self):
        self.assertFalse(windows_focus.activate_exact(77, lambda: 77))
        record = self._lines()[-1]
        self.assertEqual(record["hwnd"], 77)
        self.assertFalse(record["granted"])
        self.assertIn("disabled for this process", record["reason"])
        self.assertIn("test_a_test_process_cannot_activate_even_an_already_foreground_window",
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


class ActivationAuthorityTests(unittest.TestCase):
    """The STOP decision has one owner; every activation surface asks it.

    The first guard lived in ``scripts/windows_focus.py`` and left the native
    window API (``SetForegroundWindow`` in driver_core.osal) and the Notepad
    proof's release path (``ShowWindow``) able to move the foreground while the
    owner's STOP was in force. These tests pin the shared authority those paths
    now consult.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-activation-owner-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.control = Path(self.tmp) / "control.json"
        env = patch.dict(os.environ, {
            "HARNESS_DRIVER_CONTROL_FILE": str(self.control)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(activation.ISOLATION_ENV, None)
        self.addCleanup(os.environ.__setitem__, activation.ISOLATION_ENV, "1")

    def _write(self, payload):
        self.control.write_text(json.dumps(payload), encoding="utf-8")

    def test_a_missing_record_is_the_pre_stop_state(self):
        self.assertEqual(activation.activation_refusal(), "")

    def test_a_stopped_record_refuses_and_names_who_stopped_it(self):
        self._write({"enabled": False, "paused": False,
                     "updated_by": "owner-stop-via-codex",
                     "updated_at": "2026-12-02T19:50:39Z"})
        reason = activation.activation_refusal()
        self.assertIn("stopped or paused", reason)
        self.assertIn("owner-stop-via-codex", reason)

    def test_a_pause_refuses(self):
        self._write({"enabled": True, "paused": True, "updated_by": "cli"})
        self.assertIn("paused", activation.activation_refusal())

    def test_an_unreadable_record_refuses(self):
        self.control.write_text("{", encoding="utf-8")
        self.assertIn("unreadable", activation.activation_refusal())

    def test_a_non_object_record_refuses(self):
        self._write([])
        self.assertIn("not an object", activation.activation_refusal())

    def test_the_suite_flag_refuses_regardless_of_the_record(self):
        self._write({"enabled": True, "paused": False, "updated_by": "cli"})
        with patch.dict(os.environ, {activation.ISOLATION_ENV: "1"}):
            self.assertIn("disabled for this process",
                          activation.activation_refusal())

    def test_launch_app_is_refused_while_stopped(self):
        self._write({"enabled": False, "paused": False,
                     "updated_by": "owner-stop-via-codex"})
        output, detail = osal.launch_app("notepad", "definitely-not-a-real-binary")
        self.assertIsNone(output)
        self.assertIn("stopped or paused", detail)

    def test_a_watch_dir_stop_refuses_activation(self):
        """The ctl reads WATCH_DIR/control.json; activation must read it too.

        With CONTROL_FILE unset and WATCH_DIR pointing at a stopped record,
        the old resolver returned the home default and allowed the change.
        """
        self._write({"enabled": False, "paused": False,
                     "updated_by": "owner-stop-via-codex"})
        with patch.dict(os.environ, {"HARNESS_DRIVER_WATCH_DIR": self.tmp}):
            os.environ.pop("HARNESS_DRIVER_CONTROL_FILE", None)
            self.assertIn("stopped or paused", activation.activation_refusal())
            self.assertEqual(ctl.control_path(), activation.control_path())


class OsalWindowFocusStopTests(unittest.TestCase):
    def test_the_native_window_api_refuses_before_touching_user32(self):
        tmp = tempfile.mkdtemp(prefix="harness-osal-focus-")
        self.addCleanup(shutil.rmtree, tmp, True)
        control = Path(tmp) / "control.json"
        control.write_text(json.dumps({"enabled": False, "paused": False,
                                       "updated_by": "owner-stop-via-codex"}),
                           encoding="utf-8")
        with patch.dict(os.environ, {
                "HARNESS_DRIVER_CONTROL_FILE": str(control)}):
            os.environ.pop(activation.ISOLATION_ENV, None)
            with patch.object(osal, "platform_name", return_value="windows"):
                user32 = Mock()
                api = osal._WindowsWindowApi(
                    bind=lambda: (Mock(), user32, Mock()))
                with self.assertRaises(OsalError) as ctx:
                    api.focus(101, "any title")
            self.assertIn("stopped or paused", str(ctx.exception))
            user32.SetForegroundWindow.assert_not_called()
            user32.IsWindowVisible.assert_not_called()


class NotepadReleaseStopTests(unittest.TestCase):
    def test_release_is_refused_while_stopped(self):
        from scripts.windows_notepad_window import NotepadWindow

        tmp = tempfile.mkdtemp(prefix="harness-notepad-release-")
        self.addCleanup(shutil.rmtree, tmp, True)
        control = Path(tmp) / "control.json"
        control.write_text(json.dumps({"enabled": False, "paused": False,
                                       "updated_by": "owner-stop-via-codex"}),
                           encoding="utf-8")
        with patch.dict(os.environ, {
                "HARNESS_DRIVER_CONTROL_FILE": str(control)}):
            os.environ.pop(activation.ISOLATION_ENV, None)
            window = object.__new__(NotepadWindow)
            window.user = Mock()
            window.owner = 1
            window.owner_pid = 2
            with patch.object(NotepadWindow, "pid", lambda self, hwnd: 2):
                self.assertFalse(window.release_foreground())
            window.user.ShowWindow.assert_not_called()

    def test_the_proof_refuses_before_opening_a_window(self):
        import contextlib
        import io

        from scripts import windows_notepad_proof as proof

        tmp = tempfile.mkdtemp(prefix="harness-notepad-proof-")
        self.addCleanup(shutil.rmtree, tmp, True)
        control = Path(tmp) / "control.json"
        control.write_text(json.dumps({"enabled": False, "paused": False,
                                       "updated_by": "owner-stop-via-codex"}),
                           encoding="utf-8")
        out = Path(tmp) / "evidence"
        out.mkdir()
        with patch.dict(os.environ, {
                "HARNESS_DRIVER_CONTROL_FILE": str(control)}):
            os.environ.pop(activation.ISOLATION_ENV, None)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    proof.prove(proof.GOAL, out, Path(tmp) / "vision-test.txt",
                               "key"), 2)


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
