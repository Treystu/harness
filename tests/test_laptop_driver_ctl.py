"""Hermetic tests for laptop driver watch operator control (CLI, server API, installer)."""

import contextlib
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from harness import cli, laptop_driver_ctl
from harness.errors import HarnessError
from harness.server import make_server
from driver_core import watch_readiness
from tests.test_server import _request

# Baseline snapshot of the `scripts` package tree, captured ONCE at module
# import time (before any test runs).  The per-test setUp snapshot was taken
# after earlier tests had already mutated sys.modules, so restoring to it
# could drop modules that other test modules (e.g. test_freebuff_navigation)
# still reference -- leaving their monkeypatches aimed at a stale/absent
# module object.  Restoring to this stable baseline keeps every module that
# existed at collection time available to every later test.
_BASELINE_SCRIPTS_MODULES = {k: v for k, v in list(sys.modules.items())
                            if k == "scripts" or k.startswith("scripts.")}
_BASELINE_DRIVER_CORE_MODULES = {k: v for k, v in list(sys.modules.items())
                                 if k == "driver_core" or k.startswith("driver_core.")}
_BASELINE_MODULES = {**_BASELINE_SCRIPTS_MODULES, **_BASELINE_DRIVER_CORE_MODULES}


class WatchLockBoundTests(unittest.TestCase):
    """Measured 2026-11-29: the 22:06:29Z tick hung holding watch.lock and four
    ticks logged "skipped", so a pin installed at 22:21 could not be adopted.
    The bound is what makes the lock unable to outlive its tick.
    """

    def _namespace(self):
        namespace = {"__name__": "run_watch_lock_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        return namespace

    def test_a_holder_past_the_bound_is_expired(self):
        from datetime import datetime, timezone
        expired = self._namespace()["lock_expired"]
        now = datetime(2026, 11, 29, 22, 30, tzinfo=timezone.utc)
        self.assertTrue(expired("8544 2026-11-29T22:06:29Z", now))

    def test_a_holder_inside_the_bound_is_not(self):
        from datetime import datetime, timezone
        expired = self._namespace()["lock_expired"]
        now = datetime(2026, 11, 29, 22, 30, tzinfo=timezone.utc)
        self.assertFalse(expired("8544 2026-11-29T22:18:29Z", now))

    def test_an_unreadable_stamp_never_expires_a_live_holder(self):
        from datetime import datetime, timezone
        expired = self._namespace()["lock_expired"]
        now = datetime(2026, 11, 29, 22, 30, tzinfo=timezone.utc)
        self.assertFalse(expired("", now))
        self.assertFalse(expired("not a stamp", now))
        self.assertFalse(expired("0 2026-11-29T00:00:00Z", now))

    def test_the_bound_covers_the_longest_phase_budget(self):
        namespace = self._namespace()
        self.assertGreater(namespace["LOCK_BOUND_SECONDS"], 780)


class LaptopDriverWatchControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-watch-ctl-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.log_path = Path(self.tmp) / "logs" / "driver-watch.log"
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)
        # run_tick executes in this unittest process. Exercise its admission
        # with an injected lifetime rather than assigning the test host to a
        # kill-on-close Windows Job. Native Job semantics have isolated tests.
        lifetime_patch = patch.object(laptop_driver_ctl.driver_process, "begin_watch_lifetime",
            return_value={"job_name": "test-job", "pid": os.getpid(), "identity": "test-identity"})
        lifetime_patch.start()
        self.addCleanup(lifetime_patch.stop)
        lifetime_probe = patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                                     return_value={"verified": True})
        lifetime_probe.start()
        self.addCleanup(lifetime_probe.stop)
        readiness_probe = patch.object(watch_readiness, "require_watch_readiness", return_value={})
        readiness_probe.start()
        self.addCleanup(readiness_probe.stop)
        # run_tick inserts the driver root and its pinned home into sys.path and
        # imports the watch from there. A temp path or a cached scripts package
        # left behind makes later tests import another tree's modules (measured:
        # two registry tests failed only under full discovery), so the import
        # state is restored with the test.
        self._path_snapshot = list(sys.path)
        # Restoring by identity, not by deletion: deleting the scripts modules left
        # another test module's already-bound `watch` pointing at the old object,
        # so its patches missed the module the code now used (measured 2026-12-02:
        # two ActivityGuardAttributionTests failed only when this module ran first).
        self._module_snapshot = dict(_BASELINE_MODULES)
        self.addCleanup(self._restore_import_state)

    def _restore_import_state(self):
        sys.path[:] = self._path_snapshot
        for key in [k for k in list(sys.modules)
                    if k == "scripts" or k.startswith("scripts.")
                    or k == "driver_core" or k.startswith("driver_core.")]:
            del sys.modules[key]
        sys.modules.update(self._module_snapshot)

    def _load_runner(self, spec, module):
        spec.loader.exec_module(module)
        module._task_entry = lambda: ("found", str(self.watch_dir / "watch-hidden.vbs"))

    def test_status_and_state_transitions_start_pause_resume_stop(self):
        initial = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(initial["state"], "stopped")
        self.assertFalse(initial["enabled"])

        started = laptop_driver_ctl.driver_watch_control("start", driver_root=self.tmp)
        self.assertEqual(started["state"], "running")
        self.assertTrue(started["enabled"])
        self.assertFalse(started["paused"])
        self.assertEqual(started["driver_root"], self.tmp)

        paused = laptop_driver_ctl.driver_watch_control("pause")
        self.assertEqual(paused["state"], "paused")
        self.assertTrue(paused["paused"])

        resumed = laptop_driver_ctl.driver_watch_control("resume")
        self.assertEqual(resumed["state"], "running")
        self.assertFalse(resumed["paused"])

        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("line1\nline2\n", encoding="utf-8")
        checked = laptop_driver_ctl.driver_watch_control("status")
        self.assertEqual(checked["state"], "running")
        run_once = laptop_driver_ctl.driver_watch_control("run-once")
        self.assertEqual(run_once["state"], "running")
        stopped = laptop_driver_ctl.driver_watch_control("stop")
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(stopped["log_tail"], ["line1", "line2"])

    def test_default_paths_and_disabled_scheduler_fallback(self):
        with patch.dict(os.environ, {"HARNESS_DRIVER_WATCH_DIR": "", "HARNESS_DRIVER_LOG_PATH": "", "HARNESS_DRIVER_WATCH_NO_SCHEDULER": ""}):
            self.assertEqual(laptop_driver_ctl.watch_dir(), Path.home() / ".harness" / "driver-watch")
            self.assertEqual(laptop_driver_ctl.log_path(), Path.home() / ".harness" / "logs" / "driver-watch.log")
            self.assertEqual(laptop_driver_ctl._scheduler_enabled(), laptop_driver_ctl.osal.IS_WINDOWS)
        self.assertEqual(laptop_driver_ctl._run_ps("Get-Date"), "")

    def test_legacy_popup_task_is_disabled_only_through_the_scheduler_adapter(self):
        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=True), \
                patch.object(laptop_driver_ctl, "_run_ps") as run_ps:
            laptop_driver_ctl._disable_legacy_popup_task()
        run_ps.assert_called_once()
        self.assertIn(laptop_driver_ctl.LEGACY_POPUP_TASK_NAME, run_ps.call_args.args[0])
        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=False), \
                patch.object(laptop_driver_ctl, "_run_ps") as run_ps:
            laptop_driver_ctl._disable_legacy_popup_task()
        run_ps.assert_not_called()

    def test_refresh_keeps_a_stopped_watch_pending_until_its_child_exits(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps({
            "state": "running_tick", "pid": 12345, "exit_code": None}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True):
            pending = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(pending["state"], "stop-pending")
        self.assertIn("12345", pending["status_detail"])
        self.assertFalse(pending["enabled"])
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            stopped = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(stopped["state"], "stop-unverified" if os.name == "nt" else "stopped")

    def test_tick_identity_mismatch_is_dead_but_unavailable_identity_is_uncertain(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": True, "paused": False}), encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps({
            "state": "running_tick", "pid": 12345, "exit_code": None,
            "process_identity": "recorded-identity"}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="different-identity"):
            dead = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(dead["state"], "tick-died")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity", return_value=None):
            uncertain = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(uncertain["state"], "running_tick")

    def test_matching_stop_proof_confirms_empty_watch_lifetime(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        lifetime = {"job_name": "HarnessWatch-123", "pid": 123, "identity": "tick-id"}
        (self.watch_dir / "watch-lifetime.json").write_text(json.dumps(lifetime), encoding="utf-8")
        (self.watch_dir / "watch-tick.json").write_text(json.dumps({
            "state": "running", "step": "finished", "pid": 123, "identity": "tick-id",
            "lifetime": lifetime}), encoding="utf-8")
        (self.watch_dir / "stop-proof.json").write_text(json.dumps({
            "job_verified": True, "job_name": "HarnessWatch-123", "tick_pid": 123,
            "tick_identity": "tick-id"}), encoding="utf-8")
        status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(status["state"], "stopped")
        self.assertIn("no active processes", status["status_detail"])

    def test_unverified_lifetime_reports_active_or_unknown_children(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        lifetime = {"job_name": "HarnessWatch-123", "pid": 123, "identity": "tick-id"}
        (self.watch_dir / "watch-lifetime.json").write_text(json.dumps(lifetime), encoding="utf-8")
        with patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                          return_value={"verified": False, "active_processes": [124],
                                        "detail": "child still active"}):
            active = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(active["state"], "stop-pending")
        self.assertEqual(active["status_detail"], "child still active")
        with patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                          return_value={"verified": False, "active_processes": [],
                                        "detail": "identity unavailable"}):
            unknown = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(unknown["state"], "stop-unverified")
        self.assertEqual(unknown["status_detail"], "identity unavailable")
        with patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                          return_value={"verified": True, "active_processes": [],
                                        "detail": "job is empty"}):
            stopped = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(stopped["status_detail"], "job is empty")

    def test_unverified_legacy_stop_proofs_are_named(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        heartbeat = {"state": "idle_watching", "pid": 123, "identity": "tick-id"}
        (self.watch_dir / "watch-tick.json").write_text(json.dumps(heartbeat), encoding="utf-8")
        (self.watch_dir / "stop-proof.json").write_text(json.dumps({
            "tick_pid": 123, "tick_identity": "tick-id", "members": [{"pid": 124}]}),
            encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_remaining_stop_members", return_value=([], [])), \
                patch.object(laptop_driver_ctl.osal, "IS_WINDOWS", True):
            legacy = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(legacy["state"], "stop-unverified")
        self.assertIn("Windows watch lifetime is unverified", legacy["status_detail"])

    def test_missing_legacy_stop_proof_never_claims_tree_exit(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        heartbeat = {"state": "running", "step": "finished", "pid": 123}
        (self.watch_dir / "watch-tick.json").write_text(json.dumps(heartbeat), encoding="utf-8")
        unverified = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(unverified["state"], "stop-unverified")
        self.assertIn("no verified process-tree stop proof", unverified["status_detail"])

        (self.watch_dir / "watch-tick.json").write_text("{}", encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps({
            "state": "running_tick", "pid": 123, "exit_code": None}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_absence", return_value=None):
            unproven = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(unproven["state"], "stop-unverified")
        self.assertIn("without proof of complete process-tree exit", unproven["status_detail"])

    def test_windows_idle_legacy_tick_without_lifetime_proof_is_unverified(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps({
            "state": "idle_watching", "pid": 123}), encoding="utf-8")
        with patch.object(laptop_driver_ctl.osal, "IS_WINDOWS", True), \
                patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=False):
            status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(status["state"], "stop-unverified")
        self.assertIn("legacy tick has no proof", status["status_detail"])

    def test_task_probe_error_is_named_and_successful_inventory_is_attested(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_task_state", side_effect=HarnessError("probe unavailable")):
            unavailable = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(unavailable["task_state"], "unavailable")
        self.assertEqual(unavailable["legacy_popup_state"], "unavailable")

        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=True), \
                patch.object(laptop_driver_ctl, "_task_state", return_value="disabled"), \
                patch.object(laptop_driver_ctl.watch_readiness, "read_task_inventory", return_value=[]), \
                patch.object(laptop_driver_ctl.watch_readiness, "watch_tasks", return_value=[]):
            attested = laptop_driver_ctl.driver_watch_status()
        self.assertTrue(attested["task_inventory_checked"])
        self.assertEqual(attested["watch_tasks"], [])

    def test_unreadable_control_file_and_invalid_action_fail_closed(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_bytes(
            b'\xef\xbb\xbf{"enabled": true, "paused": false}\n'
        )
        bom_status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(bom_status["state"], "running")

        (self.watch_dir / "control.json").write_text("{bad json", encoding="utf-8")
        st = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(st["state"], "stop-unverified")
        self.assertFalse(st["enabled"])
        with self.assertRaisesRegex(HarnessError, "control record is unreadable"):
            laptop_driver_ctl.driver_watch_control("start")
        with self.assertRaisesRegex(HarnessError, "unsupported driver-watch action"):
            laptop_driver_ctl.driver_watch_control("bogus")

    def test_non_object_control_record_is_rejected(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(HarnessError, "must be a JSON object"):
            laptop_driver_ctl.driver_watch_control("start")

    def test_a_dead_tick_pid_is_reported_as_died_not_running(self):
        """Measured 2026-12-02: tick pid 30536 died mid-tick and status.json still
        read state=running_tick, exit_code=null, so a dead driver read healthy.
        """
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": True, "paused": False}), encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps({
            "state": "running_tick", "enabled": True, "pid": 999999,
            "exit_code": None, "last_run": "2026-12-02T19:49:29Z"}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            died = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(died["state"], "tick-died")
        self.assertIs(died["tick_alive"], False)
        self.assertIn("pid 999999", died["status_detail"])
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True):
            alive = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(alive["state"], "running_tick")
        self.assertIs(alive["tick_alive"], True)
        self.assertEqual(alive["status_detail"], "")
        # A stop leaves the dead record behind; the detail still names it, so the
        # raw running_tick state cannot be read as health after a stop.
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            stopped = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(stopped["state"], "stop-unverified" if os.name == "nt" else "stopped")
        self.assertIs(stopped["tick_alive"], False)
        self.assertIn("pid 999999", stopped["status_detail"])

    def test_the_real_pid_probe_reads_a_live_and_a_dead_pid(self):
        # The three assertions above patch the predicate; this exercises it.
        from harness import osal
        self.assertTrue(osal.pid_alive(os.getpid()))
        self.assertFalse(osal.pid_alive(2147483646))
        self.assertFalse(osal.pid_alive(None))
        self.assertFalse(osal.pid_alive(0))

    def test_install_materializes_standalone_wrappers_and_cli_runs_without_key(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = cli.main(["driver-watch", "install", "--driver-root", self.tmp, "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(Path(payload["runner"]).is_file())
        self.assertTrue(Path(payload["vbs"]).is_file())
        self.assertTrue(Path(payload["ps1"]).is_file())
        self.assertTrue(Path(payload["cmd"]).is_file())
        vbs_text = Path(payload["vbs"]).read_text(encoding="utf-8")
        self.assertIn("watch-hidden.vbs", vbs_text)
        # The launcher has to compile: four adjacent quotes made the scheduled
        # task exit 1 with "Expected end of statement" (measured 2026-11-28,
        # Last Result 1 while ticks fired). Quotes are built with Chr(34).
        self.assertNotIn('""""', vbs_text)
        self.assertIn("Chr(34)", vbs_text)
        self.assertIn("sh.Run cmd, 0, False", vbs_text)

        out2 = io.StringIO()
        with patch("sys.stdout", out2):
            rc2 = laptop_driver_ctl.run_cli(["status"])
        self.assertEqual(rc2, 0)
        self.assertIn("driver-watch state=", out2.getvalue())

    def test_windows_scheduler_paths_run_hidden_and_handle_errors(self):
        ok_proc = laptop_driver_ctl.osal.CommandResult(0, "Ready\n", "")
        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=True), \
             patch.object(laptop_driver_ctl.osal, "run", return_value=ok_proc) as run_mock:
            self.assertEqual(laptop_driver_ctl._task_state("HarnessLaptopDriverWatch"), "Ready")
            for act in ("start", "stop", "run-once"):
                laptop_driver_ctl._set_task_state(act)
        cmd = run_mock.call_args.args[0]
        self.assertIn("-WindowStyle", cmd)
        self.assertIn("Hidden", cmd)

        bad_proc = laptop_driver_ctl.osal.CommandResult(1, "", "Access is denied")
        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=True), \
             patch.object(laptop_driver_ctl.osal, "run", return_value=bad_proc):
            with self.assertRaisesRegex(HarnessError, "scheduled task command failed"):
                laptop_driver_ctl._run_ps("Get-Date")

    def test_install_registers_logon_and_repeating_task_and_updates_driver_root(self):
        ok_proc = laptop_driver_ctl.osal.CommandResult(0, "Ready\n", "")
        with patch.object(laptop_driver_ctl, "_scheduler_enabled", return_value=True), \
             patch.object(laptop_driver_ctl.osal, "run", return_value=ok_proc) as run_mock:
            res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
            self.assertTrue(res["task_registered"])
            self.assertEqual(res["task_state"], "Ready")
            res2 = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp + "_next")
            self.assertTrue(res2["task_registered"])
        scripts_called = "\n".join(c.args[0][-1] for c in run_mock.call_args_list)
        self.assertIn("-AtLogOn", scripts_called)
        self.assertIn("-RepetitionInterval", scripts_called)
        self.assertIn("Register-ScheduledTask", scripts_called)
        self.assertIn("Disable-ScheduledTask", scripts_called)
        ctl = json.loads((self.watch_dir / "control.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ctl["driver_root"], self.tmp + "_next")
        self.assertEqual(laptop_driver_ctl.driver_watch_status()["consecutive_failures"], 0)

    def test_materialized_run_watch_py_covers_states_rotation_lock_and_alerts(self):
        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
        self._seed_shim_templates()
        runner_path = Path(res["runner"])
        import importlib.util

        spec = importlib.util.spec_from_file_location("test_run_watch_mod", str(runner_path))
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_WATCH_NO_ALERT": "",
        }):
            self._load_runner(spec, mod)
            # 1. Paused control
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": True, "driver_root": self.tmp}),
                encoding="utf-8",
            )
            self.assertEqual(mod.run_tick(), 0)
            self.assertEqual(json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))["state"], "paused")

            # 2. Stopped control
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": False, "paused": False, "driver_root": self.tmp}),
                encoding="utf-8",
            )
            self.assertEqual(mod.run_tick(), 0)
            self.assertEqual(json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))["state"], "stopped")

            # 3. Missing driver_root triggers error + failure counter + rate-limited alert
            missing_root = str(Path(self.tmp) / "does-not-exist")
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": False, "driver_root": missing_root, "repo": "Treystu/harness", "dispatch_issue": 684}),
                encoding="utf-8",
            )
            fake_gh = laptop_driver_ctl.osal.CommandResult(0, "ok", "")
            with patch.object(mod.subprocess, "run", return_value=fake_gh) as sub_mock:
                self.assertEqual(mod.run_tick(), 2)
                st = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
                self.assertEqual(st["state"], "error")
                self.assertEqual(st["consecutive_failures"], 1)
                self.assertTrue(st["alerted_failure"])
                self.assertTrue(sub_mock.called)

            # 4. Log rotation + active tick calling mocked scripts.windows_freebuff_watch.main()
            scripts_dir = Path(self.tmp) / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            (scripts_dir / "__init__.py").write_text("", encoding="utf-8")
            (scripts_dir / "windows_freebuff_watch.py").write_text(
                "def main():\n    print('mock watch tick')\n    return 0\n",
                encoding="utf-8",
            )
            # Step 5 follow-on: an active tick now needs a pin path that
            # proceeds - the pre-cure "unavailable" checkout fallback this
            # step silently rode is closed. The fixture producer is the
            # file's legacy fake (no tree-hash verifier): the tick
            # proceeds recorded "unchecked", outside Step 5 credit, which
            # is not what this test is about.
            (scripts_dir / "driver_runtime_home.py").write_text(
                FAKE_PRODUCER, encoding="utf-8")
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_bytes(b"x" * (mod.MAX_LOG_BYTES + 10))
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": False, "driver_root": self.tmp}),
                encoding="utf-8",
            )
            with patch.dict(sys.modules, {k: v for k, v in sys.modules.items() if not k.startswith("scripts")}):
                for key in list(sys.modules):
                    if key == "scripts" or key.startswith("scripts."):
                        del sys.modules[key]
                with patch.object(mod, "_git_head", return_value="c" * 40), \
                        patch.object(mod, "_head_published", return_value=True):
                    self.assertEqual(mod.run_tick(force=True, echo=True), 0)
            st_ok = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(st_ok["state"], "idle_watching")
            self.assertEqual(st_ok["consecutive_failures"], 0)
            self.assertFalse(st_ok["alerted_failure"])
            self.assertTrue(self.log_path.with_suffix(".log.1").is_file())

    def test_a_readiness_refusal_stops_the_launch_with_exit_5_and_a_named_state(self):
        """#984: the refusal's consequence AT THE LAUNCH BOUNDARY, not the rule.

        The rule is pinned in driver_core.watch_readiness and asserted there,
        but nothing asserted what the launcher does with it: ruled at
        c.7464442902 ruling 4 - exit 5, and a status record that names
        readiness-refused with its code, written before any driver starts.
        """
        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
        self._seed_shim_templates()
        runner_path = Path(res["runner"])
        import importlib.util

        spec = importlib.util.spec_from_file_location("test_run_watch_refusal", str(runner_path))
        mod = importlib.util.module_from_spec(spec)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": True, "paused": False, "driver_root": self.tmp}),
            encoding="utf-8",
        )
        scripts_dir = Path(self.tmp) / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "windows_freebuff_watch.py").write_text(
            "def main():\n    raise SystemExit('the driver must not start after a refusal')\n",
            encoding="utf-8",
        )
        # Step 5 follow-on: the tick must pass the pin path to reach the
        # readiness gate - the pre-cure "unavailable" checkout fallback
        # is closed, so the fixture carries the file's legacy fake
        # producer (recorded "unchecked", outside Step 5 credit; the
        # readiness gate, not the pin, is this test's subject).
        (scripts_dir / "driver_runtime_home.py").write_text(
            FAKE_PRODUCER, encoding="utf-8")
        with patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
        }):
            self._load_runner(spec, mod)
            with patch.object(watch_readiness, "require_watch_readiness",
                              side_effect=watch_readiness.ReadinessRefused("CONTROL_FILE_ABSENT")), \
                    patch.object(mod, "_git_head", return_value="c" * 40), \
                    patch.object(mod, "_head_published", return_value=True):
                exit_code = mod.run_tick(force=True, echo=False)

        self.assertEqual(exit_code, 5)
        status = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "readiness-refused")
        self.assertEqual(status["exit_code"], 5)
        self.assertEqual(status["readiness_code"], "CONTROL_FILE_ABSENT")
        self.assertIn("CONTROL_FILE_ABSENT", status["last_error"])

    def test_server_watch_endpoints_require_auth_when_configured_and_control_state(self):
        httpd = make_server("127.0.0.1", 0, auth_token="secret-tok")
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thread.join(timeout=10)))

        def call(method, path, body=None, token=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            try:
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                return _request(conn, method, path, body=body, headers=headers)
            finally:
                conn.close()

        code, _ = call("GET", "/api/driver/watch/status")
        self.assertEqual(code, 401)

        code, data = call("GET", "/api/driver/watch/status", token="secret-tok")
        self.assertEqual(code, 200)
        self.assertEqual(data["state"], "stopped")

        code, data = call("POST", "/api/driver/watch/control", {"action": "start"}, token="secret-tok")
        self.assertEqual(code, 200)
        self.assertEqual(data["state"], "running")

        code, err = call("POST", "/api/driver/watch/control", {"action": "invalid"}, token="secret-tok")
        self.assertEqual(code, 400)
        self.assertIn("unsupported driver-watch action", err["error"])

        refusal = HarnessError("competing watch owner")
        refusal.kind = "watch_conflict"
        refusal.watch_tasks = [{"name": "other-owner"}]
        with patch.object(laptop_driver_ctl, "driver_watch_control", side_effect=refusal):
            code, body = call("POST", "/api/driver/watch/control", {"action": "start"},
                              token="secret-tok")
        self.assertEqual(code, 400)
        self.assertEqual(body["error_kind"], "watch_conflict")
        self.assertEqual(body["competing_tasks"], [{"name": "other-owner"}])

    def test_a_pinned_runtime_home_is_materialized_and_executed_instead_of_the_dev_tree(self):
        """G4: the tick executes committed code copied out of the dev tree, so an
        edit in progress there is never the watch's input (12 refusals 2026-11-27)."""
        import importlib.util

        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
        self._seed_shim_templates()
        spec = importlib.util.spec_from_file_location("test_run_watch_pin", res["runner"])
        mod = importlib.util.module_from_spec(spec)
        scripts = Path(self.tmp) / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        (scripts / "windows_freebuff_watch.py").write_text(
            "def main():\n    print('DEV TREE RAN')\n    return 0\n", encoding="utf-8")
        (scripts / "driver_runtime_home.py").write_text(FAKE_PRODUCER, encoding="utf-8")
        home_root = Path(self.tmp) / "homes"
        with patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_RUNTIME_HOME": str(home_root),
        }):
            self._load_runner(spec, mod)
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": False, "driver_root": self.tmp}),
                encoding="utf-8")
            for key in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
                del sys.modules[key]
            with patch.object(mod, "_git_head", return_value="b" * 40), \
                    patch.object(mod, "_head_published", return_value=True):
                self.assertEqual(mod.run_tick(force=True), 0)
        status_json = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status_json["runtime_state"], "pinned")
        self.assertEqual(status_json["head_sha"], "b" * 40)
        home = home_root / ("b" * 12)
        self.assertEqual(status_json["runtime_home"], str(home))
        # Default registry location does not exist here, so the home is pinned
        # without one - named as absent rather than guessed at.
        self.assertEqual((home / "registry-arg.txt").read_text(encoding="utf-8"), "")
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("PINNED HOME RAN", log)
        self.assertNotIn("DEV TREE RAN", log)

    def test_the_registry_directory_is_pinned_into_the_home_and_refreshed(self):
        """G13: the claim path reads prompts from the home, so the controller has
        to put them there - and a registration change must not need a new commit."""
        import importlib.util

        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
        self._seed_shim_templates()
        spec = importlib.util.spec_from_file_location("test_run_watch_registry", res["runner"])
        mod = importlib.util.module_from_spec(spec)
        scripts = Path(self.tmp) / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        (scripts / "windows_freebuff_watch.py").write_text(
            "def main():\n    print('PINNED HOME RAN')\n    return 0\n", encoding="utf-8")
        (scripts / "driver_runtime_home.py").write_text(FAKE_PRODUCER, encoding="utf-8")
        registry = Path(self.tmp) / "ledger-prompts"
        registry.mkdir()
        (registry / "lane-1.md").write_bytes(b"steer\n")
        home_root = Path(self.tmp) / "homes"
        env = {"HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
               "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
               "HARNESS_DRIVER_RUNTIME_HOME": str(home_root),
               "HARNESS_DRIVER_REGISTRY_DIR": str(registry)}
        with patch.dict(os.environ, env):
            self._load_runner(spec, mod)
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": False, "driver_root": self.tmp}),
                encoding="utf-8")
            for key in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
                del sys.modules[key]
            with patch.object(mod, "_git_head", return_value="d" * 40), \
                    patch.object(mod, "_head_published", return_value=True):
                self.assertEqual(mod.run_tick(force=True), 0)
                home = home_root / ("d" * 12)
                self.assertEqual((home / "registry-arg.txt").read_text(encoding="utf-8"), str(registry))
                self.assertFalse((home / "registry-refreshed.txt").exists())
                # A second tick reuses the pin but re-copies the registry, so a
                # lane added or removed in the ledger takes effect at once.
                self.assertEqual(mod.run_tick(force=True), 0)
                self.assertEqual((home / "registry-refreshed.txt").read_text(encoding="utf-8"), str(registry))

    def _seed_shim_templates(self):
        """A driver root that the watch may run carries the ctl module.

        R10 verifies the scheduler's shim against the templates in
        ``harness/laptop_driver_ctl.py`` at the pinned checkout, so a fake root
        that stands in for a checkout has to carry that file or the tick is
        right to refuse it.
        """
        target = Path(self.tmp) / "harness"
        target.mkdir(parents=True, exist_ok=True)
        (target / "__init__.py").write_text("", encoding="utf-8")
        shutil.copyfile(laptop_driver_ctl.__file__, target / "laptop_driver_ctl.py")
        scripts = Path(self.tmp) / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        init = scripts / "__init__.py"
        if not init.exists():
            init.write_text("", encoding="utf-8")
        shutil.copyfile(Path(laptop_driver_ctl.__file__).parent.parent / "scripts" /
                        "driver_scheduler.py", scripts / "driver_scheduler.py")
        # K7 sentinel cure: a valid checkout must carry its own driver_core.
        driver_core_src = Path(laptop_driver_ctl.__file__).parent.parent / "driver_core"
        driver_core_dst = Path(self.tmp) / "driver_core"
        if driver_core_dst.exists():
            shutil.rmtree(driver_core_dst)
        shutil.copytree(driver_core_src, driver_core_dst)

    def test_a_checkout_without_the_producer_is_refused_and_runs_nothing(self):
        # Step 5 follow-on cure (gate hold #995 c.7467442883): this test
        # previously pinned the fail-open fallback - a checkout with no
        # producer reported "unavailable" and the tick executed the dev
        # tree anyway. That is the missing-verifier shape Dot's second
        # check named: in enforced mode it routes to the named
        # verifier-unavailable refusal, zero worker start, no checkout
        # fallback. The pin below is the reversed expectation.
        import importlib.util

        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)
        self._seed_shim_templates()
        spec = importlib.util.spec_from_file_location("test_run_watch_pinless", res["runner"])
        mod = importlib.util.module_from_spec(spec)
        scripts = Path(self.tmp) / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        (scripts / "windows_freebuff_watch.py").write_text(
            "def main():\n    print('DEV TREE RAN')\n    return 0\n", encoding="utf-8")
        with patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_RUNTIME_HOME": str(Path(self.tmp) / "homes"),
        }):
            self._load_runner(spec, mod)
            (self.watch_dir / "control.json").write_text(
                json.dumps({"enabled": True, "paused": False, "driver_root": self.tmp}),
                encoding="utf-8")
            for key in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
                del sys.modules[key]
            with patch.object(mod, "_git_head", return_value="c" * 40), \
                    patch.object(mod, "_head_published", return_value=True):
                self.assertEqual(mod.run_tick(force=True), 7)
        status_json = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status_json["runtime_state"], "verifier-unavailable")
        self.assertEqual(status_json["exit_code"], 7)
        self.assertIn("driver_runtime_home.py", status_json["runtime_detail"])
        self.assertIn("verifier-unavailable", status_json["last_error"])
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("verifier-unavailable", log)
        self.assertNotIn("DEV TREE RAN", log)


class UnpublishedHeadTests(unittest.TestCase):
    """R13 on the path that executes: an unmerged checkout is never a pin.

    Measured 2026-12-02 10:10Z: the driver checkout was left on a feature
    branch (`dd8b7b20`) and the tick installed and adopted its home, while the
    watch's own adoption guard was refusing the same head. The status file read
    ``runtime_state=pinned`` for unreviewed code, exactly the shape R13 was
    written to stop on 2026-11-30 (`aa7c3ada`).
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-unpublished-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.driver = Path(self.tmp) / "driver"
        scripts = self.driver / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        (scripts / "driver_runtime_home.py").write_text(FAKE_PRODUCER, encoding="utf-8")
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.home_root = Path(self.tmp) / "homes"
        self.home_root.mkdir(parents=True, exist_ok=True)
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "driver-watch.log"),
            "HARNESS_DRIVER_RUNTIME_HOME": str(self.home_root),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self):
        namespace = {"__name__": "run_watch_unpublished_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        return namespace

    def _status(self, **fields):
        (self.watch_dir / "status.json").write_text(json.dumps(fields), encoding="utf-8")

    def test_an_unpublished_head_is_refused_by_name(self):
        namespace = self._namespace()
        namespace["_git_head"] = lambda root: "d" * 40
        namespace["_head_published"] = lambda root, sha: False
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "unpublished")
        self.assertIn("origin/main", detail)
        self.assertIn("no verified home to hold", detail)
        self.assertEqual(sha, "d" * 40)
        self.assertFalse((self.home_root / ("d" * 12)).exists())

    def test_an_unpublished_head_holds_the_last_verified_home(self):
        namespace = self._namespace()
        home = self.home_root / ("e" * 12)
        home.mkdir()
        (home / ".runtime-pin.json").write_text(
            json.dumps({"sha": "e" * 40, "manifest": {}}), encoding="utf-8")
        self._status(runtime_home=str(home), head_sha="e" * 40)
        namespace["_git_head"] = lambda root: "d" * 40
        namespace["_head_published"] = lambda root, sha: False
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "held")
        self.assertEqual(root, str(home))
        self.assertEqual(sha, "e" * 40)
        self.assertIn("holding the verified home", detail)
        self.assertFalse((self.home_root / ("d" * 12)).exists())

    def test_the_tick_executes_nothing_on_an_unpublished_head(self):
        import importlib.util

        res = laptop_driver_ctl.install_laptop_watch(driver_root=str(self.driver))
        spec = importlib.util.spec_from_file_location("test_run_watch_unpublished", res["runner"])
        mod = importlib.util.module_from_spec(spec)
        self._seed_shim(mod, res)
        spec.loader.exec_module(mod)
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": True, "paused": False, "driver_root": str(self.driver)}),
            encoding="utf-8")
        for key in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
            del sys.modules[key]
        with patch.object(mod, "_git_head", return_value="d" * 40), \
                patch.object(mod, "_head_published", return_value=False):
            self.assertEqual(mod.run_tick(force=True), 4)
        status = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["runtime_state"], "unpublished")
        self.assertEqual(status["exit_code"], 4)
        self.assertIn("not published on origin/main", status["last_error"])
        log = (Path(self.tmp) / "driver-watch.log").read_text(encoding="utf-8")
        self.assertIn("not published on origin/main", log)
        self.assertNotIn("DEV TREE RAN", log)
        self.assertNotIn("PINNED HOME RAN", log)

    @patch.dict(os.environ, {"GIT_CONFIG_COUNT": "0"})
    def test_the_published_test_is_the_ancestor_and_a_branch_head_is_not(self):
        import subprocess

        repo = Path(self.tmp) / "repo"
        repo.mkdir()

        def git(*args):
            result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result

        git("init", "-q")
        git("config", "user.email", "driver@example.invalid")
        git("config", "user.name", "driver")
        git("config", "commit.gpgsign", "false")
        (repo / "file.txt").write_text("one\n", encoding="utf-8")
        git("add", "file.txt")
        git("commit", "-q", "-m", "one")
        head = git("rev-parse", "HEAD").stdout.strip()
        git("update-ref", "refs/remotes/origin/main", head)
        namespace = self._namespace()
        published = namespace["_head_published"]
        self.assertTrue(published(str(repo), head))
        (repo / "file.txt").write_text("two\n", encoding="utf-8")
        git("commit", "-q", "-am", "two")
        branch_head = git("rev-parse", "HEAD").stdout.strip()
        self.assertFalse(published(str(repo), branch_head))

    def _seed_shim(self, mod, res):
        """The shim templates the real installer materializes, kept minimal here."""
        scripts = Path(self.tmp) / "shim"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "watch-hidden.vbs").write_text("", encoding="utf-8")
        (scripts / "watch-supervisor-hidden.vbs").write_text("", encoding="utf-8")


FAKE_PRODUCER = "\n".join([
    "import json",
    "from pathlib import Path",
    "",
    "def read_pin(home):",
    "    path = Path(home) / '.runtime-pin.json'",
    "    if not path.is_file():",
    "        return None",
    "    return json.loads(path.read_text(encoding='utf-8'))",
    "",
    "def verify(home, pin=None):",
    "    return True, 'fake'",
    "",
    "def _manifest(home):",
    "    import hashlib",
    "    entries = {}",
    "    for name in ('harness', 'driver_core', 'scripts'):",
    "        base = Path(home) / name",
    "        if not base.is_dir():",
    "            continue",
    "        for path in sorted(base.rglob('*.py')):",
    "            entries[path.relative_to(home).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()",
    "    return entries",
    "",
    "def install(source, home, sha=None, registry=None):",
    "    scripts = Path(home) / 'scripts'",
    "    scripts.mkdir(parents=True, exist_ok=True)",
    "    (scripts / '__init__.py').write_text('', encoding='utf-8')",
    "    watch = 'def main():\\n    print(\"PINNED HOME RAN\")\\n    return 0\\n'",
    "    (scripts / 'windows_freebuff_watch.py').write_text(watch, encoding='utf-8')",
    "    (Path(home) / 'harness').mkdir(parents=True, exist_ok=True)",
    "    (Path(home) / 'harness' / '__init__.py').write_text(\"__version__ = '0.5.1'\\n\", encoding='utf-8')",
    "    (Path(home) / 'driver_core').mkdir(parents=True, exist_ok=True)",
    "    (Path(home) / 'driver_core' / '__init__.py').write_text('', encoding='utf-8')",
    "    (Path(home) / 'registry-arg.txt').write_bytes(str(registry or '').encode('utf-8'))",
    "    pin = {'sha': sha or 'b' * 40, 'manifest': _manifest(home)}",
    "    (Path(home) / '.runtime-pin.json').write_text(json.dumps(pin), encoding='utf-8')",
    "    return pin",
    "",
    "def refresh_registry(home, source):",
    "    (Path(home) / 'registry-refreshed.txt').write_bytes(str(source).encode('utf-8'))",
    "    return read_pin(home) or {'sha': 'b' * 40}",
]) + "\n"


if __name__ == "__main__":
    unittest.main()


class DeadTickNegativeControlTests(unittest.TestCase):
    """The dead-tick reader must not over-report: only a live watch's running
    record with a dead pid is a dead tick.

    These are the negative controls #963 carried; they are rebased onto the
    merged-cure vocabulary (``tick_alive``/``status_detail``) so the behaviour
    survives the supersede.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-dead-tick-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _write(self, enabled, paused, tick):
        (self.watch_dir / "control.json").write_text(
            json.dumps({"enabled": enabled, "paused": paused}), encoding="utf-8")
        (self.watch_dir / "status.json").write_text(json.dumps(tick), encoding="utf-8")

    def test_a_paused_watch_keeps_its_own_state_and_names_the_dead_pid(self):
        """The owner's pause is the state; the dead pid is detail, not a verdict.

        Measured 2026-12-02: #958's reader promotes a dead running record to
        ``tick-died`` even while paused, overriding the pause. The pause is the
        owner's act and must win; the detail still names the pid.
        """
        self._write(True, True, {"state": "running_tick", "enabled": True,
                                 "pid": 999999, "exit_code": None})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(status["state"], "paused")
        self.assertIs(status["tick_alive"], False)
        self.assertIn("pid 999999", status["status_detail"])

    def test_a_settled_tick_with_a_dead_pid_is_not_a_dead_tick(self):
        self._write(True, False, {"state": "done", "enabled": True,
                                  "pid": 999999, "exit_code": 0})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(status["state"], "done")
        self.assertIsNone(status["tick_alive"])
        self.assertEqual(status["status_detail"], "")

    def test_a_running_tick_with_no_pid_is_unproven_not_dead(self):
        self._write(True, False, {"state": "running_tick", "enabled": True,
                                  "pid": None, "exit_code": None})
        status = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(status["state"], "running_tick")
        self.assertIsNone(status["tick_alive"])
        self.assertEqual(status["status_detail"], "")


class WedgedTickReapTests(unittest.TestCase):
    """R8: a tick that outlives its envelope is reaped and named, never healthy.

    Measured 2026-11-30: the 02:42:28Z tick held watch.lock for 53 minutes with
    2723 s of CPU and no state written; 23 consecutive ticks logged "skipped"
    (02:44:28Z-03:28:28Z), the reap never fired because the holder's byte lock
    made the lock file unreadable (OSError -> "" -> "not expired"), and
    ``consecutive_failures`` stayed 0 the whole time.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-wedge-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True, exist_ok=True)
        # The log follows the watch dir too: a subprocess write into the live
        # ~/.harness/logs/driver-watch.log put a fake "skipped" line against a
        # temp lock into the production log at 08:38:16Z, which then read like
        # a real wedge during RCA.
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "driver-watch.log")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self):
        namespace = {"__name__": "run_watch_wedge_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        return namespace

    def _heartbeat(self, pid, started):
        (self.watch / "watch-tick.json").write_text(
            json.dumps({"pid": pid, "started_at": started, "state": "running"}),
            encoding="utf-8")

    def test_the_heartbeat_is_the_evidence_when_the_lock_file_cannot_be_read(self):
        now = datetime.now(timezone.utc)
        self._heartbeat(4242, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        stamp, source = self._namespace()["_holder_stamp"]()
        self.assertEqual(source, "heartbeat")
        self.assertEqual(stamp.split()[0], "4242")

    def test_an_expired_heartbeat_is_reaped_and_named_with_its_evidence(self):
        old = datetime.now(timezone.utc) - timedelta(hours=1)
        self._heartbeat(999999, old.strftime("%Y-%m-%dT%H:%M:%SZ"))
        message = self._namespace()["_expire_lock"](bound_seconds=60)
        self.assertIn("tick-wedged", message)
        self.assertIn("heartbeat", message)
        reaped = list(self.watch.glob("tick-reaped-*.json"))
        self.assertEqual(len(reaped), 1)
        record = json.loads(reaped[0].read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "tick-wedged")
        self.assertEqual(record["pid"], 999999)
        self.assertEqual(record["source"], "heartbeat")
        self.assertGreater(record["age_seconds"], 3000)
        self.assertEqual(record["bound_seconds"], 60)

    def test_a_fresh_heartbeat_is_not_reaped(self):
        now = datetime.now(timezone.utc)
        self._heartbeat(4242, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(self._namespace()["_expire_lock"](bound_seconds=60), "")
        self.assertEqual(list(self.watch.glob("tick-reaped-*.json")), [])

    def test_the_tick_envelope_fires_before_the_hard_lock_bound(self):
        namespace = self._namespace()
        self.assertLess(namespace["TICK_ENVELOPE_SECONDS"],
                        namespace["LOCK_BOUND_SECONDS"])

    def test_the_stamp_age_is_the_reap_evidence(self):
        namespace = self._namespace()
        now = datetime(2026, 11, 30, 3, 35, tzinfo=timezone.utc)
        age = namespace["_stamp_age_seconds"]("24284 2026-11-30T02:42:28Z", now)
        self.assertEqual(age, 3152)
        self.assertEqual(namespace["_stamp_age_seconds"]("", now), -1)

    @unittest.skipUnless(os.name == "nt", "platform: the lock is an msvcrt byte range")
    def test_a_skipped_tick_is_recorded_where_it_can_be_read(self):
        import msvcrt

        namespace = self._namespace()
        (self.watch / "control.json").write_text(json.dumps(
            {"enabled": True, "paused": False, "driver_root": self.tmp}), encoding="utf-8")
        handle = (self.watch / "watch.lock").open("a+", encoding="utf-8")
        self.addCleanup(handle.close)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        self.assertEqual(namespace["run_tick"](force=False, echo=False), 0)
        skips = json.loads((self.watch / "watch-skips.json").read_text(encoding="utf-8"))
        self.assertEqual(skips["skipped_ticks"], 1)
        self.assertIn("lock_age_seconds", skips)
        self.assertIn("bound_seconds", skips)

class ShimAdoptionTests(unittest.TestCase):
    """R10: adopting a pin must carry the file the scheduler actually runs.

    Measured 2026-11-30: the merged pin was adopted into the runtime home while
    ``~/.harness/driver-watch/run-watch.py`` was still the previous build. The
    cure ran in tests and in the pinned home, the scheduled task kept executing
    old code, the log said ``tick ok``, ``consecutive_failures`` stayed 0 - the
    R8 shape, in the one file that decides what runs. These pin the proof and
    the refusal.
    """

    REPO = str(Path(laptop_driver_ctl.__file__).resolve().parents[1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-shim-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True, exist_ok=True)
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_RUNTIME_HOME": str(self.watch / "runtime"),
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "watch.log"),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self, task=None):
        namespace = {"__name__": "run_watch_shim_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        if task is not None:
            namespace["_task_entry"] = lambda: task
        return namespace

    def _install_shim(self, namespace):
        shim, launcher, _detail = namespace["_pinned_shim_templates"](self.REPO)
        (self.watch / "run-watch.py").write_text(shim, encoding="utf-8")
        (self.watch / "watch-hidden.vbs").write_text(launcher, encoding="utf-8")

    FOUND_TASK = ("found", 'Task To Run: wscript.exe //B //Nologo "C:\\Users\\x\\watch-hidden.vbs"')

    def test_a_matching_shim_is_left_alone(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        self._install_shim(namespace)
        before = (self.watch / "run-watch.py").read_text(encoding="utf-8")
        verdict = namespace["_ensure_shim"]("a" * 40, self.REPO)
        self.assertEqual(verdict["state"], "match")
        self.assertEqual(verdict["found_sha"], verdict["expected_sha"])
        self.assertEqual((self.watch / "run-watch.py").read_text(encoding="utf-8"), before)
        self.assertTrue(verdict["reap_present"])

    def test_a_drifted_shim_is_replaced_from_the_pin(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        (self.watch / "run-watch.py").write_text("# the previous build\n", encoding="utf-8")
        verdict = namespace["_ensure_shim"]("b" * 40, self.REPO)
        self.assertEqual(verdict["state"], "repaired")
        self.assertIn("shim", verdict["repaired"])
        self.assertEqual(verdict["found_sha"], verdict["expected_sha"])
        installed = (self.watch / "run-watch.py").read_text(encoding="utf-8")
        self.assertIn("_holder_stamp", installed)
        self.assertIn("tick-wedged", installed)
        self.assertIn("_ensure_shim", installed)

    def test_a_missing_shim_is_installed(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        verdict = namespace["_ensure_shim"]("c" * 40, self.REPO)
        self.assertEqual(verdict["state"], "repaired")
        self.assertTrue((self.watch / "run-watch.py").is_file())

    def test_a_shim_that_cannot_be_rewritten_is_a_named_failure(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        (self.watch / "run-watch.py").mkdir()
        verdict = namespace["_ensure_shim"]("d" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("could not be rewritten", verdict["detail"])
        self.assertIn("expected_sha", verdict)
        self.assertIn("found_sha", verdict)

    def test_a_missing_task_is_a_named_failure(self):
        namespace = self._namespace(task=("missing", "ERROR: The system cannot find the file specified."))
        self._install_shim(namespace)
        verdict = namespace["_ensure_shim"]("e" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("cannot be verified", verdict["detail"])
        self.assertIn("missing", verdict["detail"])

    def test_a_task_that_runs_something_else_is_a_named_failure(self):
        namespace = self._namespace(task=("found", "Task To Run: powershell.exe -File other.ps1"))
        self._install_shim(namespace)
        verdict = namespace["_ensure_shim"]("f" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("runs something else", verdict["detail"])
        self.assertIn("other.ps1", verdict["task_entry"])

    def test_a_shim_without_the_reap_fails_even_when_the_hash_matches(self):
        namespace = self._namespace(task=self.FOUND_TASK)
        self._install_shim(namespace)
        namespace["SHIM_REQUIRED_MARKERS"] = ("marker-the-deployed-shim-cannot-carry",)
        verdict = namespace["_ensure_shim"]("0" * 40, self.REPO)
        self.assertEqual(verdict["state"], "failed")
        self.assertIn("carries no reap", verdict["detail"])

    def test_the_platform_without_a_task_is_not_a_failure(self):
        namespace = self._namespace(task=("platform", "no scheduled task here"))
        self._install_shim(namespace)
        self.assertEqual(namespace["_ensure_shim"]("1" * 40, self.REPO)["state"], "match")

    def test_the_pinned_templates_carry_the_reap(self):
        namespace = self._namespace()
        shim, launcher, detail = namespace["_pinned_shim_templates"](self.REPO)
        self.assertEqual(detail, "")
        self.assertIn("_holder_stamp", shim)
        self.assertIn("tick-reaped", shim)
        self.assertIn("run-watch.py", launcher)

    def test_the_tick_counts_a_shim_failure_and_writes_its_evidence(self):
        (self.watch / "control.json").write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": self.REPO,
        }), encoding="utf-8")
        (self.watch / "status.json").write_text(json.dumps({
            "consecutive_failures": 2,
        }), encoding="utf-8")
        (self.watch / "run-watch.py").mkdir()
        namespace = self._namespace()
        # This test is about the shim contract, not publication: hold the R13
        # guard open so a fake HEAD reaches the shim path under test.
        namespace["_head_published"] = lambda root, sha: True
        exit_code = namespace["run_tick"](force=True, echo=False)
        self.assertEqual(exit_code, 3)
        status = json.loads((self.watch / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["exit_code"], 3)
        self.assertEqual(status["consecutive_failures"], 3)
        self.assertEqual(status["shim_state"], "failed")
        self.assertTrue(status["shim_detail"])
        records = sorted(self.watch.glob("tick-shim-drift-*.json"))
        self.assertEqual(len(records), 1)
        evidence = json.loads(records[0].read_text(encoding="utf-8"))
        for field in ("pid", "expected_sha", "found_sha", "source", "bound_seconds", "detail"):
            self.assertIn(field, evidence)
        self.assertEqual(evidence["source"], "installed-file")
        self.assertEqual(evidence["bound_seconds"], namespace["SHIM_DRIFT_BOUND_SECONDS"])


class PinnedShimProofTests(unittest.TestCase):
    """R10 bootstrap: the pinned watch proves and repairs the shim it runs from.

    The own measured failure mode (2026-11-30) was a verified runtime home next to
    a ``run-watch.py`` that predated it, so the check cannot live only in the
    shim: a shim that predates the check would never run it.
    """

    REPO = Path(__file__).resolve().parent.parent

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-shim-proof-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True)
        self.runtime = Path(self.tmp) / "home"
        self.runtime.mkdir(parents=True)

    def _env(self):
        return patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_RUNTIME_ROOT": str(self.runtime),
            "HARNESS_DRIVER_DRIVER_ROOT": str(self.REPO),
        })

    def _watch_module(self):
        from scripts import windows_freebuff_watch
        return windows_freebuff_watch

    def test_outside_the_scheduler_there_is_nothing_to_prove(self):
        from scripts import windows_freebuff_watch
        with patch.dict(os.environ, {"HARNESS_DRIVER_WATCH_DIR": str(self.watch)}, clear=False):
            os.environ.pop("HARNESS_DRIVER_RUNTIME_ROOT", None)
            self.assertTrue(windows_freebuff_watch._scheduler_runs_the_pin())

    def test_the_pinned_watch_repairs_a_drifted_shim_and_records_it(self):
        from scripts import driver_scheduler

        (self.watch / "run-watch.py").write_text("print('old build')\n", encoding="utf-8")
        with self._env(), patch.object(driver_scheduler, "task_entry",
                                      return_value=("found", str(self.watch / "watch-hidden.vbs"))):
            self.assertTrue(self._watch_module()._scheduler_runs_the_pin())
        installed = (self.watch / "run-watch.py").read_text(encoding="utf-8")
        for marker in laptop_driver_ctl._RUN_WATCH_PY and (
                "_holder_stamp", "tick-reaped", "tick-wedged", "_ensure_shim"):
            self.assertIn(marker, installed)
        records = sorted(self.watch.glob("tick-shim-repaired-*.json"))
        self.assertEqual(len(records), 1)
        evidence = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(evidence["state"], "repaired")
        self.assertEqual(evidence["expected_sha"], evidence["found_sha"])
        self.assertIn("shim", evidence["repaired"])

    def test_a_shim_that_cannot_be_written_is_refused_and_named(self):
        (self.watch / "run-watch.py").mkdir()
        with self._env():
            self.assertFalse(self._watch_module()._scheduler_runs_the_pin())
        records = sorted(self.watch.glob("tick-shim-drift-*.json"))
        self.assertEqual(len(records), 1)
        evidence = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(evidence["state"], "failed")
        self.assertRegex(evidence["detail"], "!=|could not")
        self.assertTrue(evidence["expected_sha"])
        self.assertEqual(evidence["found_sha"], "")

    def test_main_returns_three_so_the_shim_counts_the_failure(self):
        (self.watch / "run-watch.py").mkdir()
        with self._env(), patch.object(sys, "argv", ["windows_freebuff_watch.py"]):
            self.assertEqual(self._watch_module().main(), 3)

    def test_a_launcher_that_spells_the_shim_with_separators_still_matches(self):
        """The vbs builds the path with backslashes; a POSIX root spells it '/'.

        CircleCI ubuntu reported ``repaired`` for a matching shim on 2026-11-30
        because the proof compared the path literally.
        """
        from scripts import driver_scheduler
        shim = Path("/tmp/x/driver-watch/run-watch.py")
        self.assertTrue(driver_scheduler.launcher_calls_shim(
            r'sh.Run "pythonw.exe" "\tmp\x\driver-watch\run-watch.py"', shim))
        self.assertTrue(driver_scheduler.launcher_calls_shim(
            'sh.Run "pythonw.exe" "/tmp/x/driver-watch/run-watch.py"', shim))
        self.assertFalse(driver_scheduler.launcher_calls_shim(
            r'sh.Run "pythonw.exe" "C:\other\run-watch.py"', shim))


class ControlRecordOneResolverTests(unittest.TestCase):
    """Gate ruling c.7448297577 2: one resolver, a tick that honours it, one stamp.

    Measured 2026-12-05 (Stage 1, c.7448231041): the CLI read ``WATCH_DIR/
    control.json`` (D3) while it wrote and locked through
    ``driver_core.activation.control_path()`` (D2), and the installed launcher
    recomputed its watch dir with no ``CONTROL_FILE`` branch. With an override
    set, one process could read one record and write another, and the scheduled
    tick could read a record the CLI never wrote. The live record's
    ``updated_at`` also led its own mtime by 10m16s, so it could not be read as
    chronology.
    """

    REPO = Path(__file__).resolve().parent.parent

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-control-resolution-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.override = Path(self.tmp) / "override" / "control.json"
        self.log_path = Path(self.tmp) / "logs" / "driver-watch.log"
        # The record is what the resolver names; the rest of the CLI's state
        # stays in a temp dir so this class never reads the live watch's files.
        watch_patch = patch.object(laptop_driver_ctl, "watch_dir", return_value=self.watch_dir)
        watch_patch.start()
        self.addCleanup(watch_patch.stop)
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    @contextlib.contextmanager
    def _resolver_env(self, **values):
        """Set the resolver's two variables from a known-clean pair."""
        keys = ("HARNESS_DRIVER_WATCH_DIR", "HARNESS_DRIVER_CONTROL_FILE")
        saved = {key: os.environ.pop(key, None) for key in keys}
        try:
            os.environ.update(values)
            yield
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value

    def _launcher(self):
        namespace = {"__name__": "run_watch_resolver_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        return namespace

    def test_the_cli_and_the_tick_read_and_write_the_same_record(self):
        """F1: with the override set, one record is both written and read."""
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(json.dumps({
            "enabled": False, "paused": False, "updated_by": "watch-dir-record",
        }), encoding="utf-8")
        with self._resolver_env(HARNESS_DRIVER_CONTROL_FILE=str(self.override)), \
                patch.object(watch_readiness, "require_watch_readiness", return_value={}):
            written = laptop_driver_ctl.driver_watch_control("start", driver_root=self.tmp)
            self.assertTrue(written["enabled"])
            self.assertEqual(Path(written["control_file"]), self.override)
            self.assertTrue(self.override.is_file())
            namespace = self._launcher()
            self.assertEqual(namespace["CONTROL_PATH"], laptop_driver_ctl.control_path())
            self.assertEqual(namespace["WATCH_DIR"], self.override.parent)
            record = namespace["_read_control"]()
        self.assertTrue(record["enabled"])
        self.assertEqual(record["driver_root"], self.tmp)
        self.assertNotEqual(record.get("updated_by"), "watch-dir-record")

    def test_the_regenerated_tick_reads_the_override_record(self):
        """F2: the launcher the pin installs resolves the record the CLI wrote.

        The shim is regenerated from the pin's own template (the adoption path
        R10 installs) and run as its own process with only the override set. The
        home default is a temp directory, so a launcher that falls back to it
        records its refusal there instead of in the operator's watch dir.
        """
        from scripts import driver_scheduler

        generated = Path(self.tmp) / "generated"
        shim, _launcher, detail = driver_scheduler.shim_templates(
            str(self.REPO), generated, generated / "control.json")
        self.assertEqual(detail, "")
        self.assertEqual(shim, laptop_driver_ctl._RUN_WATCH_PY)
        generated.mkdir(parents=True, exist_ok=True)
        runner = generated / "run-watch.py"
        runner.write_text(shim, encoding="utf-8")

        self.override.parent.mkdir(parents=True, exist_ok=True)
        missing_root = Path(self.tmp) / "no-such-driver-root"
        self.override.write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": str(missing_root),
            "updated_by": "override-record",
        }), encoding="utf-8")
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        (self.watch_dir / "control.json").write_text(json.dumps({
            "enabled": False, "paused": False, "updated_by": "watch-dir-record",
        }), encoding="utf-8")

        home = Path(self.tmp) / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {key: value for key, value in os.environ.items()
               if key not in {"HARNESS_DRIVER_WATCH_DIR", "HARNESS_DRIVER_CONTROL_FILE"}}
        env.update({
            "HARNESS_DRIVER_CONTROL_FILE": str(self.override),
            "HARNESS_DRIVER_LOG_PATH": str(self.log_path),
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
            "HOME": str(home),
            "USERPROFILE": str(home),
        })
        result = subprocess.run([sys.executable, str(runner)], env=env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2, result.stderr or result.stdout)
        status = json.loads((self.override.parent / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["exit_code"], 2)
        self.assertIn("driver_root not found", status["last_error"])
        # A launcher with no override branch exits 5 here and leaves its
        # CONTROL_FILE_ABSENT record under this home instead.
        self.assertFalse((home / ".harness").exists())

    def test_every_control_writer_stamps_updated_at_at_the_write(self):
        """THE STAMP: the record's clock reading is the write's, not an earlier one.

        The seed carries a stamp in the future, as the live record carried one
        10m16s ahead of its own mtime; every writer must replace it with a
        reading taken as the write happens.
        """
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        record_path = self.watch_dir / "control.json"
        future = "2030-01-01T00:00:00Z"
        actions = [
            ("start", lambda: laptop_driver_ctl.driver_watch_control("start", driver_root=self.tmp)),
            ("pause", lambda: laptop_driver_ctl.driver_watch_control("pause")),
            ("retire", lambda: laptop_driver_ctl.retire_dispatch("LAUNCH-TEST", ruling="c.1")),
            ("install", lambda: laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)),
            ("stop", lambda: laptop_driver_ctl.driver_watch_control("stop")),
        ]
        with self._resolver_env(HARNESS_DRIVER_CONTROL_FILE=str(record_path),
                                HARNESS_DRIVER_WATCH_DIR=str(self.watch_dir)), \
                patch.object(watch_readiness, "require_watch_readiness", return_value={}):
            for name, act in actions:
                record_path.write_text(json.dumps({
                    "enabled": True, "paused": False, "driver_root": self.tmp,
                    "updated_at": future, "updated_by": "a-stale-writer",
                }), encoding="utf-8")
                before = datetime.now(timezone.utc).replace(microsecond=0)
                act()
                after = datetime.now(timezone.utc)
                record = json.loads(record_path.read_text(encoding="utf-8"))
                stamped = datetime.strptime(
                    record["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                mtime = datetime.fromtimestamp(record_path.stat().st_mtime, timezone.utc)
                with self.subTest(action=name):
                    self.assertNotEqual(record["updated_at"], future)
                    self.assertGreaterEqual(stamped, before - timedelta(seconds=1))
                    self.assertLessEqual(stamped, after + timedelta(seconds=1))
                    self.assertLessEqual(abs((mtime - stamped).total_seconds()), 5)
                    transcript = (record.get("retirement_transcripts") or [{}])[-1]
                    if transcript:
                        self.assertEqual(transcript.get("at"), record["updated_at"])


class RetireDispatchCliTests(unittest.TestCase):
    """The --retire-dispatch CLI seam executes what the function tests prove.

    D12 (changed lines suite-executed) named run_cli's retire block as
    changed-but-unexecuted: retire_dispatch was proven as a function and
    never through the entry point an operator actually runs. Both output
    modes are driven here, against the same env-pinned watch dir the
    control suites use.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-watch-ctl-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(Path(self.tmp) / "driver-watch"),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_retire_dispatch_through_the_cli_plain_and_json(self):
        import io
        from contextlib import redirect_stdout

        plain = io.StringIO()
        with redirect_stdout(plain):
            outcome = laptop_driver_ctl.run_cli(
                ["--retire-dispatch", "7266893401", "--ruling", "c.1",
                 "--reason", "superseded"])
        self.assertEqual(outcome, 0)
        self.assertIn("retired 7266893401", plain.getvalue())

        as_json = io.StringIO()
        with redirect_stdout(as_json):
            outcome = laptop_driver_ctl.run_cli(
                ["--retire-dispatch", "7266893402", "--ruling", "c.2",
                 "--reason", "superseded", "--json"])
        self.assertEqual(outcome, 0)
        record = json.loads(as_json.getvalue())
        self.assertEqual(record["dispatch"], "7266893402")
        control = laptop_driver_ctl._read_control_record({})
        self.assertIn("7266893401", control["retired_dispatches"])
        self.assertIn("7266893402", control["retired_dispatches"])


class WatchStopIntegrityTests(unittest.TestCase):
    """Gate ruling c.7470938460: the stop must supersede the running record it
    replaces in one atomic write, and must name the tick it stopped by creation
    identity - never a pid number a stranger may have inherited (pid 22456 was
    this watch at 01:28Z and Kalshi's collector.py at 17:13Z).
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-watch-stop-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True)
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _write(self, name, payload):
        (self.watch_dir / name).write_text(json.dumps(payload), encoding="utf-8")

    def _record(self, name="status.json"):
        return json.loads((self.watch_dir / name).read_text(encoding="utf-8"))

    def _running_tick(self, pid, identity=None):
        status = {"state": "running_tick", "enabled": True, "pid": pid,
                  "exit_code": None, "last_run": "2026-12-07T01:28:00Z"}
        heartbeat = {"state": "running", "pid": pid,
                     "started_at": "2026-12-07T01:28:00Z"}
        if identity:
            status["process_identity"] = identity
            heartbeat["identity"] = identity
        self._write("status.json", status)
        self._write("watch-tick.json", heartbeat)

    def test_the_stop_supersedes_the_running_record_in_one_atomic_write(self):
        self._running_tick(4242, "tick-a")
        writes = []
        real_write = laptop_driver_ctl.driver_osal.atomic_write

        def spy(path, content, **kwargs):
            writes.append((str(path), content))
            return real_write(path, content, **kwargs)

        target = str(self.watch_dir / "status.json")
        # The stop's own kill probe (osal.pid_alive) sees the tick alive; the
        # refresh that follows a verified termination sees it gone, so the
        # posture under test is the one left after the child exited.
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="tick-a"), \
                patch.object(laptop_driver_ctl.driver_process, "process_tree",
                             return_value=[{"pid": 4242, "identity": "tick-a"}]), \
                patch.object(laptop_driver_ctl.driver_process, "terminate_owned",
                             return_value=True), \
                patch.object(laptop_driver_ctl.driver_osal, "atomic_write", side_effect=spy):
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")

        # One replace of the whole file: the stop's record and the superseded
        # running claim land in the same commit, and no reader can meet a
        # truncated one.
        status_writes = [content for path, content in writes if path == target]
        self.assertEqual(len(status_writes), 1, "status.json must be replaced once")
        written = json.loads(status_writes[0])
        self.assertEqual(written["state"], "stopped")
        self.assertFalse(written["enabled"])
        self.assertNotIn("running_tick", status_writes[0])
        self.assertEqual(written["process_identity"], "tick-a")
        self.assertEqual(written["stop"]["tick_identity"], "tick-a")
        self.assertEqual(written["stop"]["identity_source"], "status")
        self.assertTrue(written["stop"]["identity_verified"])
        self.assertEqual(written["stop"]["outcome"], "terminated")
        self.assertTrue(written["stopped_at"])
        self.assertEqual(written["last_run"], "2026-12-07T01:28:00Z")
        self.assertEqual(self._record(), written)
        self.assertTrue(result["child_terminated"])
        self.assertEqual(result["stop_record"]["tick_identity"], "tick-a")
        # The written record claims the stop it proved; the refresh still holds
        # Windows to the legacy tree-unverified posture it already keeps.
        self.assertEqual(result["state"], "stop-unverified" if os.name == "nt" else "stopped")

    def test_a_reused_pid_is_never_killed_and_the_stop_still_supersedes_the_record(self):
        self._running_tick(22456, "tick-0128Z")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="collector-1713Z"), \
                patch.object(laptop_driver_ctl.driver_process, "terminate_owned") as terminate:
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        terminate.assert_not_called()
        self.assertFalse(result["child_terminated"])
        self.assertIn("does not match the recorded tick", result["child_kill_refusal"])
        record = self._record()
        self.assertEqual(record["stop"]["outcome"], "identity-mismatch")
        self.assertEqual(record["stop"]["tick_identity"], "tick-0128Z")
        self.assertEqual(record["stop"]["probe_identity"], "collector-1713Z")
        self.assertFalse(record["stop"]["identity_verified"])
        self.assertTrue(record["stop"]["identity_mismatch"])
        # The running claim is superseded by the stop, not left standing.
        self.assertEqual(record["state"], "stopped")
        self.assertNotIn("running_tick", json.dumps(record))
        self.assertFalse(record["enabled"])
        # And the read path never reports the stranger as our live child.
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="collector-1713Z"):
            refreshed = laptop_driver_ctl.driver_watch_status()
        self.assertNotIn(refreshed["state"], {"running_tick", "running", "stop-pending"})
        self.assertIs(refreshed["tick_alive"], False)

    def test_a_stop_that_cannot_identify_the_tick_records_that_plainly(self):
        self._running_tick(4242)
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value=""), \
                patch.object(laptop_driver_ctl.driver_process, "terminate_owned") as terminate:
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        terminate.assert_not_called()
        record = self._record()
        self.assertEqual(record["stop"]["tick_identity"], "")
        self.assertFalse(record["stop"]["identity_verified"])
        self.assertEqual(record["stop"]["outcome"], "identity-unavailable")
        self.assertEqual(record["state"], "stop-unverified")
        self.assertIn("could not establish the creation identity", record["last_error"])
        self.assertIn("could not establish the creation identity",
                      result["stop_record"]["detail"])
        self.assertNotIn("running_tick", json.dumps(record))
        self.assertFalse(record["enabled"])
        self.assertFalse(result["child_terminated"])

    def test_an_unverified_stop_record_is_read_back_as_unverified(self):
        """Gate ruling c.7472213244: the stop records `stop-unverified` because it
        could not establish the creation identity of the tick it stopped. A
        fresh read must surface that uncertainty, not collapse it to `stopped`.
        """
        self._write("status.json", {"state": "running_tick", "enabled": True,
                                    "pid": None, "exit_code": None,
                                    "last_run": "2026-12-07T01:28:00Z"})
        result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        self.assertEqual(result["stop_record"]["outcome"], "identity-unavailable")
        self.assertEqual(result["stop_record"]["tick_identity"], "")
        self.assertEqual(self._record()["state"], "stop-unverified")
        # The STOP response derives child_gone from the fresh read: no positive
        # proof for the same tick means the child is not claimed gone.
        self.assertEqual(result["state"], "stop-unverified")
        self.assertFalse(result["child_gone"])
        refreshed = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(refreshed["state"], "stop-unverified")
        self.assertIn("could not establish the creation identity",
                      refreshed["status_detail"])

    def test_metadata_agreement_alone_never_clears_the_uncertainty(self):
        """Gate ruling c.7472718958: two empty identities are string-equal and
        say nothing. A newer same-pid proof that carries neither verified job
        evidence nor captured members must leave the persisted stop-unverified
        record reading as unverified.
        """
        self._write("control.json", {"enabled": False, "paused": False})
        self._write("status.json", {
            "state": "stop-unverified", "pid": 4242, "process_identity": "",
            "exit_code": None, "last_run": "2026-12-07T01:28:00Z",
            "stopped_at": "2026-12-07T02:00:00Z",
            "stop": {"at": "2026-12-07T02:00:00Z", "tick_pid": 4242,
                     "tick_identity": "", "outcome": "identity-unavailable",
                     "detail": "the stop could not establish the creation identity "
                               "of the tick it was stopping"}})
        # Header matches the record and is newer than it, but the payload is
        # empty: no job evidence, no captured members.
        self._write("stop-proof.json", {"tick_pid": 4242, "tick_identity": "",
                                        "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            refreshed = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(refreshed["state"], "stop-unverified")
        self.assertEqual(refreshed["status_detail"],
                         "the stop could not establish the creation identity "
                         "of the tick it was stopping")

    def test_only_newer_positive_proof_for_the_same_tick_clears_the_uncertainty(self):
        """A persisted unverified stop stays unverified unless proof written
        after it names the same tick and shows its processes gone.
        """
        self._write("control.json", {"enabled": False, "paused": False})
        self._write("status.json", {
            "state": "stop-unverified", "pid": 4242, "process_identity": "tick-a",
            "exit_code": None, "last_run": "2026-12-07T01:28:00Z",
            "stopped_at": "2026-12-07T02:00:00Z",
            "stop": {"at": "2026-12-07T02:00:00Z", "tick_pid": 4242,
                     "tick_identity": "tick-a", "outcome": "unverified",
                     "detail": "the recorded tick's termination is unverified"}})
        self._write("watch-tick.json", {"state": "running", "pid": 4242,
                                        "identity": "tick-a"})
        proof = {"tick_pid": 4242, "tick_identity": "tick-a",
                 "members": [{"pid": 4242, "identity": "tick-a"}]}
        # A proof the stop itself wrote precedes the record it produced, and
        # that record already judged it: it cannot clear the uncertainty.
        self._write("stop-proof.json", dict(proof, requested_at="2026-12-07T01:59:00Z"))
        with patch.object(laptop_driver_ctl, "_remaining_stop_members", return_value=([], [])):
            stale = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(stale["state"], "stop-unverified")
        self.assertEqual(stale["status_detail"],
                         "the recorded tick's termination is unverified")
        # Proof written after the record, for the same tick, is newer evidence.
        self._write("stop-proof.json", dict(proof, requested_at="2026-12-07T02:05:00Z"))
        with patch.object(laptop_driver_ctl, "_remaining_stop_members", return_value=([], [])):
            proven = laptop_driver_ctl.driver_watch_status()
        # Windows legacy proofs still cannot claim the full watch lifetime.
        self.assertEqual(proven["state"], "stop-unverified" if os.name == "nt" else "stopped")

    def _unverified_record(self, *, outcome="unverified", identity="tick-a", pid=4242,
                           detail="the recorded tick's termination is unverified"):
        self._write("control.json", {"enabled": False, "paused": False})
        self._write("status.json", {
            "state": "stop-unverified", "pid": pid, "process_identity": identity,
            "exit_code": None, "last_run": "2026-12-07T01:28:00Z",
            "stopped_at": "2026-12-07T02:00:00Z",
            "stop": {"at": "2026-12-07T02:00:00Z", "tick_pid": pid,
                     "tick_identity": identity, "outcome": outcome,
                     "detail": detail}})

    def test_a_named_job_without_a_matching_lifetime_never_clears_the_uncertainty(self):
        """Gate ruling c.7473253161: `job_verified` and some job name is a shape,
        not a verification. With no lifetime record to tie the job to, the
        record's uncertainty stands.
        """
        self._unverified_record(outcome="lifetime-unverified")
        self._write("stop-proof.json", {"tick_pid": 4242, "tick_identity": "tick-a",
                                        "job_verified": True, "job_name": "job-x",
                                        "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-unverified")
        self.assertEqual(state["status_detail"],
                         "the recorded tick's termination is unverified")

    def test_members_that_omit_the_recorded_root_never_clear_the_uncertainty(self):
        """Gate ruling c.7473253161: a clean member list that does not contain
        the recorded root proves nothing about that root.
        """
        self._unverified_record()
        self._write("stop-proof.json", {
            "tick_pid": 4242, "tick_identity": "tick-a",
            "members": [{"pid": 9999, "identity": "someone-else"}],
            "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl, "_remaining_stop_members",
                             return_value=([], [])):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-unverified")

    def test_a_verified_job_tied_to_the_matching_lifetime_clears_the_uncertainty(self):
        """The positive job route: pid, identity and job name all tie the proof
        to the lifetime record that names this tick.
        """
        self._unverified_record(outcome="lifetime-unverified")
        self._write("watch-lifetime.json", {"pid": 4242, "identity": "tick-a",
                                            "job_name": "job-x"})
        self._write("stop-proof.json", {"tick_pid": 4242, "tick_identity": "tick-a",
                                        "job_verified": True, "job_name": "job-x",
                                        "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                             return_value={"verified": False, "active_processes": [],
                                           "detail": "job is not proven empty"}):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stopped")
        self.assertEqual(state["status_detail"],
                         "the watch lifetime has no active processes")

    def test_a_verified_job_under_another_job_name_never_clears_the_uncertainty(self):
        self._unverified_record(outcome="lifetime-unverified")
        self._write("watch-lifetime.json", {"pid": 4242, "identity": "tick-a",
                                            "job_name": "job-x"})
        self._write("stop-proof.json", {"tick_pid": 4242, "tick_identity": "tick-a",
                                        "job_verified": True, "job_name": "job-y",
                                        "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                             return_value={"verified": False, "active_processes": [],
                                           "detail": "job is not proven empty"}):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-unverified")

    def test_a_live_lifetime_read_for_the_recorded_tick_clears_the_uncertainty(self):
        """A live read of the lifetime record naming this same pid and identity
        is itself a positive same-tick verification.
        """
        self._unverified_record(outcome="lifetime-unverified")
        self._write("watch-lifetime.json", {"pid": 4242, "identity": "tick-a",
                                            "job_name": "job-x"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                             return_value={"verified": True, "active_processes": [],
                                           "detail": "the lifetime job is empty"}):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stopped")
        self.assertEqual(state["status_detail"], "the lifetime job is empty")

    def test_a_live_lifetime_read_with_active_processes_reports_stop_pending(self):
        self._unverified_record(outcome="lifetime-unverified")
        self._write("watch-lifetime.json", {"pid": 4242, "identity": "tick-a",
                                            "job_name": "job-x"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.driver_process, "watch_lifetime_status",
                             return_value={"verified": False, "active_processes": [4242],
                                           "detail": "the lifetime still has 1 process"}):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-pending")
        self.assertEqual(state["status_detail"], "the lifetime still has 1 process")

    def test_members_with_a_surviving_root_report_stop_pending(self):
        self._unverified_record()
        self._write("stop-proof.json", {
            "tick_pid": 4242, "tick_identity": "tick-a",
            "members": [{"pid": 4242, "identity": "tick-a"}],
            "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl, "_remaining_stop_members",
                             return_value=([4242], [])):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-pending")
        self.assertIn("4242", state["status_detail"])

    def test_members_with_an_unreadable_root_stay_unverified(self):
        self._unverified_record()
        self._write("stop-proof.json", {
            "tick_pid": 4242, "tick_identity": "tick-a",
            "members": [{"pid": 4242, "identity": "tick-a"}],
            "requested_at": "2026-12-07T02:05:00Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl, "_remaining_stop_members",
                             return_value=([], [4242])):
            state = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(state["state"], "stop-unverified")
        self.assertIn("uncertain processes=[4242]", state["status_detail"])

    def test_a_running_record_that_outlived_its_stop_is_not_read_as_running(self):
        self._write("control.json", {"enabled": False, "paused": False})
        self._write("status.json", {"state": "running_tick", "enabled": True,
                                    "pid": 22456, "exit_code": None,
                                    "last_run": "2026-12-07T01:28:00Z",
                                    "process_identity": "tick-0128Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="collector-1713Z"):
            reused = laptop_driver_ctl.driver_watch_status()
        self.assertNotIn(reused["state"], {"running_tick", "running", "stop-pending"})
        self.assertIs(reused["tick_alive"], False)
        self.assertIn("22456", reused["status_detail"])
        # The measured record carried no identity of its own; the heartbeat that
        # owns the same pid does, and one comparison over it is enough.
        self._write("status.json", {"state": "running_tick", "enabled": True,
                                    "pid": 22456, "exit_code": None,
                                    "last_run": "2026-12-07T01:28:00Z"})
        self._write("watch-tick.json", {"state": "running", "pid": 22456,
                                        "identity": "tick-0128Z"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="collector-1713Z"):
            survived = laptop_driver_ctl.driver_watch_status()
        self.assertNotIn(survived["state"], {"running_tick", "running", "stop-pending"})
        self.assertIs(survived["tick_alive"], False)


class StopWriterEdgeTests(unittest.TestCase):
    """The writer's own branches, driven through the paths that reach them.

    These are the edges a stop actually takes when the lifetime job verifies,
    when the tick's identity cannot be paired with a pid, when a termination
    is refused, and when the control record cannot be read at the write. The
    audit's changed-line coverage is the reason they are pinned here.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-watch-writer-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True)
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _write(self, name, payload):
        (self.watch_dir / name).write_text(json.dumps(payload), encoding="utf-8")

    def _record(self, name="status.json"):
        return json.loads((self.watch_dir / name).read_text(encoding="utf-8"))

    def test_a_verified_lifetime_stop_records_terminated_and_reads_stopped(self):
        self._write("control.json", {"enabled": True, "paused": False})
        self._write("watch-lifetime.json", {"pid": 4242, "identity": "tick-a",
                                           "job_name": "job-x"})
        self._write("watch-tick.json", {"state": "running", "pid": 4242,
                                        "identity": "tick-a"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.driver_process, "stop_watch_lifetime",
                             return_value={"verified": True, "detail": "the job is empty"}):
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        self.assertTrue(result["child_terminated"])
        self.assertEqual(result["stop_record"]["outcome"], "terminated")
        self.assertEqual(self._record()["state"], "stopped")
        self.assertEqual(result["state"], "stopped")
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False):
            self.assertEqual(laptop_driver_ctl.driver_watch_status()["state"], "stopped")

    def test_an_identity_recorded_without_a_pid_is_evidence_of_nothing(self):
        evidence = laptop_driver_ctl._tick_identity_evidence(None, "tick-a")
        self.assertEqual(evidence["detail"], "a creation identity is recorded without a pid")
        self.assertFalse(evidence["verified"])
        self.assertFalse(evidence["mismatch"])

    def test_an_unproven_termination_under_a_verified_identity_names_unverified(self):
        self._write("control.json", {"enabled": True, "paused": False})
        self._write("status.json", {"state": "running_tick", "enabled": True, "pid": 4242,
                                    "exit_code": None, "last_run": "2026-12-07T01:28:00Z",
                                    "process_identity": "tick-a"})
        self._write("watch-tick.json", {"state": "running", "pid": 4242,
                                        "started_at": "2026-12-07T01:28:00Z",
                                        "identity": "tick-a"})
        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=True), \
                patch.object(laptop_driver_ctl.driver_process, "process_identity",
                             return_value="tick-a"), \
                patch.object(laptop_driver_ctl.driver_process, "process_tree",
                             return_value=[{"pid": 4242, "identity": "tick-a"}]), \
                patch.object(laptop_driver_ctl.driver_process, "terminate_owned",
                             return_value=False):
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        self.assertFalse(result["child_terminated"])
        self.assertEqual(result["stop_record"]["outcome"], "unverified")
        self.assertEqual(result["stop_record"]["detail"],
                         "the recorded tick's termination is unverified")
        self.assertEqual(result["state"], "stop-unverified")
        self.assertFalse(result["child_gone"])

    def test_the_windows_legacy_gone_return_is_unverified(self):
        with patch.object(laptop_driver_ctl.osal, "IS_WINDOWS", True), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=False):
            state, outcome, detail = laptop_driver_ctl._stop_outcome(
                evidence={"tick_identity": "tick-a", "verified": False,
                          "mismatch": False, "detail": "identity unreadable"},
                terminated=False, pid=4242, lifetime=None,
                tick={"pid": 4242, "state": "running_tick"},
                status={"state": "running_tick"}, refusal="")
        self.assertEqual((state, outcome), ("stop-unverified", "exited-unverified"))
        self.assertIn("not proved", detail)

    def test_a_stop_whose_control_record_is_unreadable_still_writes_the_state(self):
        with patch.object(laptop_driver_ctl, "_read_control_record",
                          side_effect=laptop_driver_ctl.HarnessError(
                              "driver watch control record is unreadable")):
            payload = laptop_driver_ctl._write_stopped_status(
                {"state": "stop-unverified", "pid": None})
        self.assertEqual(payload["state"], "stop-unverified")
        self.assertFalse(payload["enabled"])
        self.assertFalse(payload["paused"])
        self.assertEqual(self._record()["state"], "stop-unverified")

    def test_a_tick_proven_gone_by_its_identity_reads_a_proven_exit(self):
        with patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=False):
            state, outcome, detail = laptop_driver_ctl._stop_outcome(
                evidence={"tick_identity": "tick-a", "verified": True,
                          "mismatch": False,
                          "detail": "pid 4242 holds the recorded creation identity"},
                terminated=False, pid=4242, lifetime=None,
                tick={"pid": 4242, "state": "running_tick"},
                status={"state": "running_tick"}, refusal="")
        self.assertEqual((state, outcome), ("stopped", "exited"))
        self.assertIn("4242", detail)

    def test_a_stop_whose_status_write_fails_names_the_failure(self):
        self._write("control.json", {"enabled": True, "paused": False})
        self._write("status.json", {"state": "running_tick", "enabled": True, "pid": 4242,
                                    "exit_code": None, "process_identity": "tick-a"})
        self._write("watch-tick.json", {"state": "running", "pid": 4242,
                                        "identity": "tick-a"})
        real_write = laptop_driver_ctl._atomic_write_json
        target = str(laptop_driver_ctl.status_path())

        def fail_status(path, payload, **kwargs):
            if str(path) == target:
                raise OSError("disk full")
            return real_write(path, payload, **kwargs)

        with patch.object(laptop_driver_ctl, "_pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl.osal, "pid_alive", return_value=False), \
                patch.object(laptop_driver_ctl, "_atomic_write_json", side_effect=fail_status):
            result = laptop_driver_ctl.driver_watch_control("stop", by="cli")
        self.assertIn("the stop record could not be written", result["status_write_error"])
        self.assertIn("disk full", result["status_write_error"])
        self.assertEqual(result["stop_record"]["outcome"], "exited-unverified"
                         if os.name == "nt" else "exited")

    def test_members_only_establish_a_root_they_actually_contain(self):
        self.assertFalse(laptop_driver_ctl._members_establish_root(
            [{"pid": 4242, "identity": "tick-a"}], None, ""))
        self.assertFalse(laptop_driver_ctl._members_establish_root(None, 4242, "tick-a"))
        self.assertTrue(laptop_driver_ctl._members_establish_root(
            [{"pid": 4242, "identity": "tick-a"}], 4242, "tick-a"))
        self.assertFalse(laptop_driver_ctl._members_establish_root(
            [{"pid": 4242, "identity": "someone-else"}], 4242, "tick-a"))
