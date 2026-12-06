"""K7: state writers leave no staging litter, and the lock names its owner.

Measured on the live watch state 2026-12-06: thirteen ``*.tmp.<pid>`` siblings
aged 137-150 h, and a lock stamp carrying pid and time but no identity beyond
the PID. The tick that writes that state is the ``_RUN_WATCH_PY`` template
materialised to ``run-watch.py``, so the behaviour tests execute the template
itself; the installer half of the module is covered where it writes.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from driver_core import osal
from harness import laptop_driver_ctl as ctl


def runner_namespace():
    """Compile and execute the embedded runner, returning its globals."""
    namespace = {"__name__": "k7_template_probe", "__file__": "<run-watch.py>"}
    exec(compile(ctl._RUN_WATCH_PY, "<run-watch.py>", "exec"), namespace)
    return namespace


class AtomicStateWrites(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.runner = runner_namespace()

    def staging_files(self):
        return sorted(p.name for p in self.dir.iterdir() if ".tmp" in p.name)

    def test_runner_json_record_is_complete_and_leaves_no_staging_file(self):
        target = self.dir / "status.json"
        self.runner["_atomic_write_json"](target, {"state": "running", "n": 1})
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")),
            {"state": "running", "n": 1},
        )
        self.assertEqual(self.staging_files(), [])

    def test_replacing_a_record_leaves_no_staging_file(self):
        target = self.dir / "status.json"
        self.runner["_atomic_write_json"](target, {"n": 1})
        self.runner["_atomic_write_json"](target, {"n": 2})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["n"], 2)
        self.assertEqual(self.staging_files(), [])

    def test_installer_record_write_leaves_no_staging_file(self):
        target = self.dir / "control.json"
        ctl._atomic_write_json(target, {"enabled": False})
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")), {"enabled": False}
        )
        self.assertEqual(self.staging_files(), [])

    def test_shared_writer_discards_staging_when_replace_fails(self):
        target = self.dir / "record.json"
        with mock.patch("driver_core.osal.os.replace", side_effect=OSError("held")):
            with self.assertRaises(osal.OsalError):
                osal.atomic_write(str(target), "{}\n", backup=False)
        self.assertEqual(self.staging_files(), [])


class SweepStaleTempfiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def aged(self, name):
        path = self.dir / name
        path.write_text("", encoding="utf-8")
        old = time.time() - 7200
        os.utime(path, (old, old))
        return path

    def test_sweeps_only_aged_staging_files(self):
        legacy = self.aged("status.json.tmp.1234")
        staged = self.aged(".status.json.5678.tmp")
        fresh = self.dir / "status.json.tmp.9999"
        fresh.write_text("", encoding="utf-8")
        unrelated = self.dir / "status.json.tmp.backup"
        unrelated.write_text("", encoding="utf-8")

        removed = osal.sweep_stale_tempfiles(str(self.dir), min_age_seconds=3600)

        self.assertEqual(sorted(removed), sorted([legacy.name, staged.name]))
        self.assertFalse(legacy.exists())
        self.assertFalse(staged.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(unrelated.exists())

    def test_missing_directory_is_not_an_error(self):
        self.assertEqual(osal.sweep_stale_tempfiles(str(self.dir / "absent")), [])

    def test_the_tick_sweeps_before_it_reads_prior_state(self):
        source = ctl._RUN_WATCH_PY
        self.assertIn("_sweep_state_litter()\n    os.environ.setdefault", source)


class LockOwnerStamp(unittest.TestCase):
    def test_stamp_carries_pid_time_and_owner_token(self):
        runner = runner_namespace()
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "watch.lock"
            tick = Path(tmp) / "watch-tick.json"
            runner["WATCH_DIR"] = Path(tmp)
            runner["LOCK_PATH"] = lock
            runner["TICK_PATH"] = tick
            handle = runner["_acquire_lock"]()
            try:
                # Windows byte-range locks are mandatory: read the stamp through
                # the holder's own handle, as the reaper does.
                handle.seek(0)
                stamp = handle.read()
                heartbeat = json.loads(tick.read_text(encoding="utf-8"))
            finally:
                runner["_release_lock"](handle)

        parts = stamp.split()
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[0], str(os.getpid()))
        self.assertEqual(parts[2], runner["_LOCK_TOKEN"])
        self.assertTrue(stamp.endswith("\n"))
        self.assertEqual(heartbeat["token"], runner["_LOCK_TOKEN"])

    def test_expiry_reads_the_legacy_two_field_stamp(self):
        runner = runner_namespace()
        now = datetime.now(timezone.utc)
        old = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertTrue(runner["lock_expired"](f"4242 {old}", now, 60))
        self.assertFalse(runner["lock_expired"](f"4242 {old} token", now, 7200))

    def test_age_accepts_both_stamp_shapes_and_rejects_garbage(self):
        runner = runner_namespace()
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=30)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        self.assertGreaterEqual(runner["_stamp_age_seconds"](f"4242 {stamp}"), 30)
        self.assertGreaterEqual(runner["_stamp_age_seconds"](f"4242 {stamp} tok"), 30)
        self.assertEqual(runner["_stamp_age_seconds"]("garbage"), -1)


class SchedulerLoadBootstrap(unittest.TestCase):
    """The emitted loader reaches pinned code with no checkout on sys.path.

    Dot's tick-4 experiment (DISPATCH 023, gate note c.7465309069): the pinned
    ``scripts/driver_scheduler.py`` imports ``driver_core`` at its top level, and
    the emitted loader runs from the watch dir, so the load raised and
    ``_scheduler_module`` answered None - every shim proof then read "the pinned
    checkout carries no scripts/driver_scheduler.py". The 17/17 rail could not
    see it: the test process has the checkout importable. The proof therefore
    runs in an isolated interpreter, as the defect did.
    """

    def test_emitted_loader_loads_the_pinned_scheduler_in_an_isolated_process(self):
        driver_root = str(Path(ctl.__file__).resolve().parents[1])
        with tempfile.TemporaryDirectory() as tmp:
            shim = Path(tmp) / "run-watch.py"
            shim.write_text(ctl._RUN_WATCH_PY, encoding="utf-8")
            probe = Path(tmp) / "probe.py"
            probe.write_text(
                "import importlib.util, json, sys\n"
                "spec = importlib.util.spec_from_file_location('emitted', sys.argv[1])\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "loaded = mod._scheduler_module(sys.argv[2])\n"
                "print(json.dumps({\n"
                "    'loaded': loaded is not None,\n"
                "    'templates': bool(loaded is not None\n"
                "                     and loaded.shim_templates(sys.argv[2],\n"
                "                          mod.WATCH_DIR, mod.CONTROL_PATH)[0]),\n"
                "    'checkout_on_path': sys.argv[2] in sys.path,\n"
                "}))\n",
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            # -I: no cwd, no PYTHONPATH, no user site - the checkout is absent
            # exactly as it is when the scheduler starts the shim.
            run = subprocess.run(
                [sys.executable, "-I", str(probe), str(shim), driver_root],
                cwd=tmp, capture_output=True, text=True, env=env, timeout=120,
            )

        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertTrue(result["loaded"], run.stdout + run.stderr)
        self.assertTrue(result["templates"])
        self.assertFalse(result["checkout_on_path"], "the bootstrap path was left behind")


if __name__ == "__main__":
    unittest.main()
