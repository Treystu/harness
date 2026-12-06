"""Status-mirror cure tests (census c.7463671612 item 4; gate c.7463824245 item 2).

Measured 2026-12-06 (battery #7's post-stop state): control.json read
``enabled: false`` from the ctl stop while status.json asserted
``state: running_tick`` / ``enabled: true`` on pid 18204, a process that no
longer existed, 24 minutes later. The status surface was asserted from a
snapshot instead of derived from control. These tests pin the cure at the
one write path (``_write_status`` in the watch runner): a running claim is
refused when control disagrees or its pid is absent, and every record
written carries the control record's current enabled/paused values.

Hermetic: each test execs the runner into a namespace pointed at a temp
watch dir; pid probes use this test process and child processes the test
itself spawns and reaps. Nothing outside the temp dir is touched.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness import laptop_driver_ctl


class StatusMirrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-status-mirror-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True)
        self.status_path = self.watch_dir / "status.json"
        self.control_path = self.watch_dir / "control.json"
        env_patch = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)
        namespace = {"__name__": "run_watch_status_mirror_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        self.watch = namespace

    def _write_control(self, *, enabled, paused=False):
        self.control_path.write_text(json.dumps({
            "enabled": enabled, "paused": paused,
            "driver_root": self.tmp,
        }), encoding="utf-8")

    def _spawn_dead_pid(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait(timeout=30)
        return child.pid

    def _spawn_live_pid(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self._reap, child)
        return child.pid

    @staticmethod
    def _reap(child):
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=30)

    def _read_status(self):
        return json.loads(self.status_path.read_text(encoding="utf-8"))

    # (a) A running-claim write naming a dead pid is refused, not written.
    def test_running_claim_with_dead_pid_is_refused(self):
        self._write_control(enabled=True)
        dead_pid = self._spawn_dead_pid()
        self.assertFalse(self.watch["_pid_alive"](dead_pid))
        prior = {"state": "stopped", "enabled": False}
        self.status_path.write_text(json.dumps(prior), encoding="utf-8")
        with self.assertRaises(self.watch["StatusMirrorRefused"]) as caught:
            self.watch["_write_status"]({
                "state": "running_tick", "enabled": True, "paused": False,
                "pid": dead_pid, "exit_code": None,
            })
        self.assertEqual(caught.exception.reason, "pid-absent")
        self.assertEqual(self._read_status(), prior)

    # (b) The battery #7 regression: after a ctl stop (control enabled=false)
    # no status claiming running/enabled may be written, and a late non-running
    # write is derived down to the control record's state.
    def test_running_claim_after_ctl_stop_is_refused(self):
        self._write_control(enabled=False)
        with self.assertRaises(self.watch["StatusMirrorRefused"]) as caught:
            self.watch["_write_status"]({
                "state": "running_tick", "enabled": True, "paused": False,
                "pid": os.getpid(), "exit_code": None,
            })
        self.assertEqual(caught.exception.reason, "control-mismatch")
        self.assertFalse(self.status_path.exists())

    def test_status_mirrors_control_after_ctl_stop(self):
        self._write_control(enabled=False)
        self.watch["_write_status"]({
            "state": "idle_watching", "enabled": True, "paused": False,
            "pid": os.getpid(), "exit_code": 0, "last_error": "",
        })
        written = self._read_status()
        self.assertFalse(written["enabled"])
        self.assertFalse(written["paused"])
        self.assertEqual(written["state"], "stopped")

    def test_error_record_is_derived_from_control(self):
        self._write_control(enabled=False)
        self.watch["_write_status"]({
            "state": "error", "enabled": True, "paused": False,
            "pid": os.getpid(), "exit_code": 1, "last_error": "boom",
        })
        written = self._read_status()
        self.assertEqual(written["state"], "error")
        self.assertFalse(written["enabled"])

    def test_running_claim_while_paused_is_refused(self):
        self._write_control(enabled=True, paused=True)
        with self.assertRaises(self.watch["StatusMirrorRefused"]) as caught:
            self.watch["_write_status"]({
                "state": "running_tick", "enabled": True, "paused": True,
                "pid": os.getpid(), "exit_code": None,
            })
        self.assertEqual(caught.exception.reason, "control-mismatch")
        self.assertFalse(self.status_path.exists())

    # (c) A legitimate running write with a live pid still succeeds: the cure
    # refuses disagreement, not running itself.
    def test_legitimate_running_write_with_live_pid_succeeds(self):
        self._write_control(enabled=True)
        live_pid = self._spawn_live_pid()
        self.watch["_write_status"]({
            "state": "running_tick", "enabled": True, "paused": False,
            "pid": live_pid, "exit_code": None, "last_error": "",
        })
        written = self._read_status()
        self.assertEqual(written["state"], "running_tick")
        self.assertTrue(written["enabled"])
        self.assertEqual(written["pid"], live_pid)

    # Fail closed when control cannot be read: an enabled claim is refused,
    # a non-claim (the readiness-refused record) still writes.
    def test_enabled_claim_refused_when_control_unreadable(self):
        with self.assertRaises(self.watch["StatusMirrorRefused"]) as caught:
            self.watch["_write_status"]({
                "state": "idle_watching", "enabled": True,
                "pid": os.getpid(), "exit_code": 0,
            })
        self.assertEqual(caught.exception.reason, "control-unreadable")
        self.assertFalse(self.status_path.exists())

    def test_non_claim_writes_when_control_absent(self):
        self.watch["_write_status"]({
            "state": "readiness-refused", "last_error": "CONTROL_FILE_ABSENT",
            "exit_code": 5,
        })
        written = self._read_status()
        self.assertEqual(written["state"], "readiness-refused")
        self.assertEqual(written["exit_code"], 5)


if __name__ == "__main__":
    unittest.main()
