"""Creation-time pid-reuse guard for the runner descendant census (Leg 0b).

A pid is a number the operating system reuses. The census a termination walk is
built from joins rows by parent pid, so a recycled pid can attach a process to a
runner it never descended from. The guard compares creation time against the
supposed parent's lifetime: a process that already existed before its parent was
created is not a descendant, whatever its PPID row says.

The cases the commission names, one test each:

* a real descendant is accepted (``test_real_descendant_is_captured``);
* a recycled PID is rejected (``test_recycled_pid_never_joins_the_lineage``);
* a descendant created exactly at the parent's boundary is accepted, and one
  unit earlier is rejected (``test_descendant_at_the_parent_boundary_is_admitted``,
  ``test_descendant_one_unit_before_the_boundary_is_rejected``);
* a missing or unreadable creation time is reported as unknown and never raises
  (``test_missing_or_unreadable_creation_time_is_unknown_without_crashing``,
  ``test_unreadable_child_creation_time_is_reported_and_kept``,
  ``test_non_numeric_child_token_does_not_raise``).
"""
import unittest
from unittest.mock import patch

from driver_core import lineage, osal, process


class CreationPointTests(unittest.TestCase):
    def test_windows_and_linux_tokens_split_into_clock_and_counter(self):
        self.assertEqual(lineage.creation_point("windows:134412359766347188"),
                         ("windows", 134412359766347188))
        self.assertEqual(lineage.creation_point("linux:boot-abc:98765"),
                         ("linux:boot-abc", 98765))

    def test_unreadable_tokens_are_none_and_never_raise(self):
        for token in (None, "", "windows", "windows:", "windows:abc",
                      "windows:-1", 12, 3.5, b"windows:1", ["windows:1"]):
            with self.subTest(token=token):
                self.assertIsNone(lineage.creation_point(token))


class LineageVerdictTests(unittest.TestCase):
    def test_real_descendant_accepted(self):
        decision, reason = lineage.judge("windows:100", "windows:200")
        self.assertEqual(decision, lineage.DESCENDANT)
        self.assertEqual(reason, "")

    def test_recycled_pid_rejected(self):
        decision, reason = lineage.judge("windows:200", "windows:100")
        self.assertEqual(decision, lineage.RECYCLED)
        self.assertIn("recycled pid", reason)

    def test_descendant_at_the_parent_boundary_is_admitted(self):
        decision, reason = lineage.judge("windows:500", "windows:500")
        self.assertEqual(decision, lineage.DESCENDANT)
        self.assertEqual(reason, "")

    def test_descendant_one_unit_before_the_boundary_is_rejected(self):
        decision, _ = lineage.judge("windows:500", "windows:499")
        self.assertEqual(decision, lineage.RECYCLED)

    def test_missing_or_unreadable_creation_time_is_unknown_without_crashing(self):
        cases = [
            ("windows:100", ""),
            ("", "windows:100"),
            (None, "windows:100"),
            ("windows:100", None),
            ("windows:100", "windows:not-a-number"),
            ("windows:100", "linux:boot-1:5"),
        ]
        for parent, child in cases:
            with self.subTest(parent=parent, child=child):
                decision, reason = lineage.judge(parent, child)
                self.assertEqual(decision, lineage.UNKNOWN)
                self.assertTrue(reason)


class ProcessTreeGuardTests(unittest.TestCase):
    def test_real_descendant_is_captured(self):
        tokens = {10: "windows:100", 11: "windows:200", 12: "windows:300"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10), (12, 11)]):
            audit = osal.process_tree_audit(10)
        self.assertEqual(audit["members"], [
            {"pid": 10, "identity": "windows:100"},
            {"pid": 11, "identity": "windows:200"},
            {"pid": 12, "identity": "windows:300"}])
        self.assertEqual(audit["excluded"], [])
        self.assertEqual(audit["unknown"], [])

    def test_recycled_pid_never_joins_the_lineage(self):
        tokens = {10: "windows:200", 11: "windows:100"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10)]):
            audit = osal.process_tree_audit(10)
        self.assertEqual(audit["members"], [{"pid": 10, "identity": "windows:200"}])
        self.assertEqual(len(audit["excluded"]), 1)
        refused = audit["excluded"][0]
        self.assertEqual((refused["pid"], refused["parent_pid"]), (11, 10))
        self.assertEqual(refused["identity"], "windows:100")
        self.assertIn("recycled pid", refused["reason"])

    def test_descendant_created_at_the_parent_boundary_is_captured(self):
        tokens = {10: "windows:500", 11: "windows:500"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10)]):
            audit = osal.process_tree_audit(10)
        self.assertEqual(audit["members"][1], {"pid": 11, "identity": "windows:500"})
        self.assertEqual(audit["excluded"], [])

    def test_unreadable_child_creation_time_is_reported_and_kept(self):
        tokens = {10: "windows:100", 11: ""}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10)]):
            audit = osal.process_tree_audit(10)
        self.assertEqual(audit["members"][1], {"pid": 11, "identity": ""})
        self.assertEqual(audit["unknown"][0]["pid"], 11)
        self.assertEqual(audit["unknown"][0]["reason"],
                         "child creation time unreadable")

    def test_non_numeric_child_token_does_not_raise(self):
        # The guard this replaces called int() on the token and raised ValueError.
        tokens = {10: "windows:100", 11: "windows:broken"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10)]):
            audit = osal.process_tree_audit(10)
        self.assertEqual(audit["members"][1], {"pid": 11, "identity": "windows:broken"})
        self.assertEqual(audit["unknown"][0]["reason"],
                         "child creation time unreadable")

    def test_process_tree_returns_the_audit_members(self):
        tokens = {10: "windows:100", 11: "windows:200", 12: "windows:50"}
        with patch.object(osal, "process_identity", side_effect=tokens.get), \
                patch.object(osal, "_process_parent_snapshot",
                             return_value=[(11, 10), (12, 10)]):
            members = process.process_tree(10)
            audit = osal.process_tree_audit(10)
        self.assertEqual(members, audit["members"])
        self.assertEqual([row["pid"] for row in audit["excluded"]], [12])
