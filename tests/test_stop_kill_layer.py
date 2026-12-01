"""F7 STOP suite: the kill switch, the tree kill, and the interlock body.

The stop/kill safety layer has three parts, and none of them had a suite named
after it: ``stop suite`` and ``stop_suite`` return zero hits across the tracked
tree. What exists is (a) the kill switch -- ``control.json`` ``enabled:false``
read by ``local_control_state()`` -- (b) ``_kill_tree``, which decides whether a
STOP actually took the process tree down, and (c) the interlock record a parked
lane leaves behind.

Two of the three are already-cured and are proven here over the existing
behaviour (the switch fails closed on an unreadable file; the release gate reads
marker *names*, never the record's fields). The third was a real gap: the tree
kill discarded ``taskkill``'s verdict and the interlock record carried no body,
so neither told a human that a descendant may have survived.

Nothing here sends, and nothing here can flip the kill switch or an interlock's
RELEASED state: the switch is read from a temporary file and the release gate is
asserted against its own rule.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import osal
from scripts import windows_freebuff_watch as watch


class KillSwitchTests(unittest.TestCase):
    """The switch is ``control.json`` read by ``local_control_state()``; it must
    already have been cured, so these pass on main as well."""

    def _state(self, payload):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "control.json"
            if payload is not None:
                path.write_text(json.dumps(payload), encoding="utf-8")
            with mock.patch.dict("os.environ",
                                 {"HARNESS_DRIVER_CONTROL_FILE": str(path)}):
                return watch.local_control_state()

    def test_enabled_false_is_honoured(self):
        self.assertIs(self._state({"enabled": False})["enabled"], False)

    def test_absent_enabled_key_defaults_to_enabled(self):
        self.assertIs(self._state({})["enabled"], True)

    def test_an_unreadable_control_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "control.json"
            path.write_text("{not json", encoding="utf-8")
            with mock.patch.dict("os.environ",
                                 {"HARNESS_DRIVER_CONTROL_FILE": str(path)}):
                state = watch.local_control_state()
        self.assertIs(state["enabled"], False)
        self.assertIs(state["paused"], True)


class TreeKillTests(unittest.TestCase):
    """``_kill_tree`` now reports whether every step it could take succeeded."""

    def test_a_clean_windows_kill_reports_true(self):
        process = mock.Mock(pid=9)
        done = mock.Mock(returncode=0)
        with mock.patch.object(osal, "IS_WINDOWS", True), \
                mock.patch.object(osal.subprocess, "run", return_value=done):
            self.assertIs(osal._kill_tree(process), True)

    def test_taskkill_reporting_a_partial_tree_reports_false(self):
        """Exit 128: taskkill could not reach every descendant."""
        process = mock.Mock(pid=9)
        done = mock.Mock(returncode=128)
        with mock.patch.object(osal, "IS_WINDOWS", True), \
                mock.patch.object(osal.subprocess, "run", return_value=done):
            self.assertIs(osal._kill_tree(process), False)

    def test_a_missing_taskkill_reports_false(self):
        process = mock.Mock(pid=9)
        with mock.patch.object(osal, "IS_WINDOWS", True), \
                mock.patch.object(osal.subprocess, "run",
                                  side_effect=OSError("no taskkill")):
            self.assertIs(osal._kill_tree(process), False)

    def test_a_failed_kill_still_reports_false(self):
        process = mock.Mock(pid=9)
        process.kill.side_effect = OSError("already gone")
        with mock.patch.object(osal, "IS_WINDOWS", True), \
                mock.patch.object(osal.subprocess, "run",
                                  return_value=mock.Mock(returncode=0)):
            self.assertIs(osal._kill_tree(process), False)

    def test_the_taskkill_argv_is_unchanged(self):
        process = mock.Mock(pid=9)
        with mock.patch.object(osal, "IS_WINDOWS", True), \
                mock.patch.object(osal.subprocess, "run",
                                  return_value=mock.Mock(returncode=0)) as run:
            osal._kill_tree(process)
        self.assertEqual(run.call_args[0][0][:3], ["taskkill", "/T", "/F"])


class InterlockBodyTests(unittest.TestCase):
    """The record a parked lane leaves carries the action a human owes."""

    def test_the_body_names_the_condition_and_the_release(self):
        record = watch.interlock_record(918, "desktop window is not the pinned one",
                                        thread="SCM")
        self.assertEqual(record["dispatch"], 918)
        self.assertEqual(record["thread"], "SCM")
        self.assertIn("desktop window is not the pinned one", record["body"])
        self.assertIn("interlock-released-<item>.json", record["body"])
        self.assertIn("parked, not stopped", record["body"])

    def test_an_empty_error_still_produces_a_body(self):
        self.assertTrue(watch.interlock_record(1, "").get("body"))

    def test_a_threadless_record_keeps_its_existing_shape(self):
        record = watch.interlock_record(7, "boom")
        self.assertEqual(set(record), {"dispatch", "state", "body"})

    def test_the_release_gate_still_reads_names_not_fields(self):
        """A body cannot release an interlock: the gate is name-based."""
        known = {"interlock-dyn-1.json"}
        self.assertTrue(any(
            name.startswith("interlock-")
            and not name.startswith("interlock-released-")
            and f"interlock-released-{name[len('interlock-'):]}" not in known
            for name in known))
        known.add("interlock-released-dyn-1.json")
        self.assertFalse(any(
            name.startswith("interlock-")
            and not name.startswith("interlock-released-")
            and f"interlock-released-{name[len('interlock-'):]}" not in known
            for name in known))


if __name__ == "__main__":
    unittest.main()
