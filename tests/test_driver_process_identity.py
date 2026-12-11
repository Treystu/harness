"""Creation identities and captured descendants make STOP evidence PID-safe."""
import os
import unittest
from unittest.mock import patch

from driver_core import osal, process
from driver_core.errors import OsalError


class ProcessIdentityTests(unittest.TestCase):
    def test_own_creation_identity_is_stable_and_tree_contains_it(self):
        pid = os.getpid()
        token = process.process_identity(pid)
        if osal.platform_name() not in {"windows", "linux"}:
            self.skipTest("creation identities implemented for Windows and Linux")
        self.assertTrue(token)
        self.assertEqual(token, process.process_identity(pid))
        self.assertIs(process.process_absence(pid), False)
        self.assertIn({"pid": pid, "identity": token}, process.process_tree(pid))

    def test_invalid_pid_is_unknown(self):
        for pid in (None, "bad", 0, -1):
            with self.subTest(pid=pid):
                self.assertEqual("", process.process_identity(pid))
                self.assertIsNone(process.process_absence(pid))

    def test_descendants_are_captured_even_when_parent_rows_arrive_last(self):
        tokens = {10: "windows:100", 11: "windows:200", 12: "windows:300", 99: "windows:400"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot", return_value=[(12, 11), (99, 98), (11, 10)]):
            self.assertEqual(process.process_tree(10), [
                {"pid": 10, "identity": "windows:100"},
                {"pid": 11, "identity": "windows:200"},
                {"pid": 12, "identity": "windows:300"}])

    def test_reused_parent_does_not_capture_older_process_with_stale_ppid(self):
        with patch.object(osal, "process_identity", side_effect=lambda p: {10: "windows:200", 11: "windows:100"}[p]), \
                patch.object(osal, "_process_parent_snapshot", return_value=[(11, 10)]):
            self.assertEqual(process.process_tree(10), [{"pid": 10, "identity": "windows:200"}])

    def test_unreadable_child_identity_remains_explicitly_unknown(self):
        with patch.object(osal, "process_identity", side_effect=lambda p: "windows:100" if p == 10 else ""), \
                patch.object(osal, "_process_parent_snapshot", return_value=[(11, 10)]):
            self.assertEqual(process.process_tree(10)[1], {"pid": 11, "identity": ""})

    def test_root_reuse_during_snapshot_refuses(self):
        with patch.object(osal, "process_identity", side_effect=["windows:100", "windows:200"]), \
                patch.object(osal, "_process_parent_snapshot", return_value=[]):
            with self.assertRaisesRegex(OsalError, "root changed"):
                process.process_tree(10)

    def test_unavailable_census_is_not_an_empty_success(self):
        with patch.object(osal, "process_identity", return_value="windows:100"), \
                patch.object(osal, "_process_parent_snapshot", side_effect=OsalError("unavailable")):
            with self.assertRaisesRegex(OsalError, "unavailable"):
                process.process_tree(10)

    def test_missing_root_identity_refuses_before_census(self):
        with patch.object(osal, "process_identity", return_value=""), \
                patch.object(osal, "_process_parent_snapshot") as census:
            with self.assertRaisesRegex(OsalError, "root identity unavailable"):
                process.process_tree(10)
            census.assert_not_called()
