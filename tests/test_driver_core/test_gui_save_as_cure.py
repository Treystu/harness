"""T3 save-as cure (#995): the save is verified on disk, never on the gesture.

Battery re-run #3 on pin b3f67d8f scored T3 NOT CLEAN: the save_as
gesture returned ok=True but no file persisted on Windows 11 modern
Notepad (build 26200) -- the save dialog did not write the file when the
full path was typed into the filename field + Enter. The same failure
as battery run #1. The cure gives the save path the evidence discipline
its sibling paths carry:

* the Save As dialog is bound as a window before any filename input:
  located by its window evidence (the owning process's identity triple
  joined to the dialog's declared title and class) and focus-checked as
  the input target -- the battery's mechanism was the dialog existing
  but never holding the foreground, so the path keystrokes landed in
  the document window (WA's diagnosis on #995). A dialog that cannot be
  bound discharges under VERDICT_SAVE_DIALOG_NOT_BOUND with zero
  filename input;
* the filename is typed one character at a time (the WinUI
  per-character discipline, applied explicitly);
* the commit is the evidenced activation of the bound dialog's own
  Save control (Track A, after battery run #4 bound the dialog, typed
  the path and pressed Enter -- all ok -- and still nothing
  persisted): the control is located in the dialog's child controls
  by declared title/class joined to the bound dialog and its owner,
  and clicked at its evidenced rectangle. No evidenced control
  discharges under VERDICT_SAVE_COMMIT_UNAVAILABLE with zero commit
  input; Enter survives only as the fallback after a sent Save
  activation that did not persist;
* the runner discharges the save step ok only on file-on-disk
  verification at the dispatch-specified path, contents compared to the
  typed text -- a gesture ok with no persisted file discharges under
  VERDICT_SAVE_NOT_PERSISTED.

These tests are hermetic: the production hand is exercised at the mocked
osal boundary and against real files in a temporary directory; the
runner is exercised against fake hands, one of which reproduces the
battery's false positive exactly (gesture ok, nothing written).
"""

import os
import tempfile
import unittest
from unittest import mock

from driver_core import gui_dispatch as gd


NOTEPAD_EVIDENCE = {
    "pid": 4242, "image": "Notepad.exe",
    "image_path": "C:\\Program Files\\WindowsApps\\Notepad.exe",
    "command_line": "\"Notepad.exe\"",
    "identity": "windows:132223104000000000",
}
CMD_EVIDENCE = {
    "pid": 7777, "image": "cmd.exe",
    "image_path": "C:\\Windows\\System32\\cmd.exe",
    "command_line": "\"cmd.exe\"",
    "identity": "windows:132111111111111111",
}
LOCATED = {"foreground_app": "Notepad", "window_title": "Untitled - Notepad"}
SAVE_PATH = "C:\\Users\\tester\\AppData\\Local\\Temp\\muse-battery-t3.txt"


def plan(**overrides):
    params = {"app": "notepad", "text": "hello world",
              "save_as": SAVE_PATH, "close_app": False}
    params.update(overrides)
    return gd.parse_gui_task(params)


class FalsePositiveHand:
    """A hand whose save gesture reports ok and writes nothing.

    The battery's T3 failure, modelled exactly: every gesture succeeds,
    the dialog 'accepts' the filename, and no file ever persists. The
    verify reads a real (empty) directory, so the not-persisted fact is
    the filesystem's, not a scripted answer.
    """

    def __init__(self, root):
        self.root = root
        self.calls = []
        self._frames = 0

    def launch(self, app):
        self.calls.append(("launch", app))
        return {"app": app}, ""

    def locate(self, app):
        self.calls.append(("locate", app))
        return dict(LOCATED), ""

    def focus_check(self):
        self.calls.append(("focus_check",))
        return True, ""

    def screenshot(self):
        self._frames += 1
        path = os.path.join(self.root, f"frame-{self._frames}.png")
        with open(path, "wb") as handle:
            handle.write(b"\x89PNG-fake")
        return path, ""

    def type_text(self, text):
        self.calls.append(("type_text", text))
        return True, ""

    def open_save_dialog(self):
        self.calls.append(("open_save_dialog",))
        return True, ""

    def save_dialog_check(self):
        self.calls.append(("save_dialog_check",))
        return True, ""

    def type_save_filename(self, path):
        self.calls.append(("save_as", path))
        return True, ""  # the gesture's ok -- and nothing is written

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        return True, ""  # the Save control's ok -- and nothing is written

    def commit_save_enter(self):
        self.calls.append(("save_commit_enter",))
        return True, ""  # the Enter fallback's ok -- still nothing written

    def verify_saved(self, path, expected_text=None):
        # The production check, delegated so the model stays honest:
        # it polls the real filesystem at the exact path.
        return gd.OsalGuiHand(sleep=lambda seconds: None).verify_saved(
            path, expected_text)

    def close_app(self):
        self.calls.append(("close_app",))
        return True, ""


class PersistingHand(FalsePositiveHand):
    """The same hand, except its Save-control commit writes the file."""

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        path = [call[1] for call in self.calls if call[0] == "save_as"][-1]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("hello world")
        return True, ""


class EnterFallbackHand(FalsePositiveHand):
    """The Save click reports ok and writes nothing; the Enter fallback writes."""

    def commit_save_enter(self):
        self.calls.append(("save_commit_enter",))
        path = [call[1] for call in self.calls if call[0] == "save_as"][-1]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("hello world")
        return True, ""


class CommitUnavailableHand(FalsePositiveHand):
    """No Save control can be evidenced: the commit sends nothing at all."""

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        return None, "no control of the save dialog is its Save control"


class RunnerSaveVerificationTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "muse-battery-t3.txt")

    def test_a_gesture_ok_with_no_file_is_not_persisted_never_completed(self):
        hand = FalsePositiveHand(self._tmp.name)
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_SAVE_NOT_PERSISTED)
        steps = {step["step"]: step["ok"] for step in record["steps"]}
        self.assertTrue(steps["save"])         # the gesture did report ok
        self.assertFalse(steps["save_verify"])  # and the step still failed
        self.assertIn("no file exists", record["detail"])

    def test_a_persisted_save_with_exact_contents_completes(self):
        hand = PersistingHand(self._tmp.name)
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        steps = {step["step"]: step["ok"] for step in record["steps"]}
        self.assertTrue(steps["save_verify"])
        # The Save-control commit sufficed: the Enter fallback never ran.
        self.assertNotIn(("save_commit_enter",), hand.calls)

    def test_run4_shape_both_commits_ok_no_file_is_not_persisted(self):
        # Battery run #4, modelled at the commit layer: the dialog was
        # bound, the path was typed, the commit reported ok -- and no
        # file persisted. Here both commits (the evidenced Save
        # activation, then the Enter fallback) report ok and write
        # nothing; the discharge is still not-persisted, never a
        # completion, and both commit acts are on the record.
        hand = FalsePositiveHand(self._tmp.name)
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_SAVE_NOT_PERSISTED)
        steps = {step["step"]: step["ok"] for step in record["steps"]}
        self.assertTrue(steps["save_commit"])
        self.assertTrue(steps["save_commit_enter"])
        self.assertFalse(steps["save_verify"])
        self.assertFalse(steps["save_verify_fallback"])
        self.assertEqual([entry["kind"] for entry in record["input"]],
                         ["type", "save_as", "save_commit",
                          "save_commit_enter"])

    def test_the_enter_fallback_can_still_persist_the_save(self):
        hand = EnterFallbackHand(self._tmp.name)
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        steps = {step["step"]: step["ok"] for step in record["steps"]}
        self.assertFalse(steps["save_verify"])
        self.assertTrue(steps["save_verify_fallback"])

    def test_an_unevidenced_save_control_is_commit_unavailable(self):
        # No evidenced Save control: the named verdict, and the loop
        # stops there -- no Enter fallback, no verification, no
        # completion. The only input on the record is the filename
        # typed into the (evidenced) dialog.
        hand = CommitUnavailableHand(self._tmp.name)
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SAVE_COMMIT_UNAVAILABLE)
        self.assertNotIn(("save_commit_enter",), hand.calls)
        self.assertNotIn("save_verify",
                         [step["step"] for step in record["steps"]])
        self.assertEqual([entry["kind"] for entry in record["input"]],
                         ["type", "save_as"])

    def test_a_gesture_refusal_still_discharges_save_failed(self):
        hand = PersistingHand(self._tmp.name)
        hand.type_save_filename = lambda path: (False, "dialog refused")
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_SAVE_FAILED)
        self.assertNotIn("save_verify",
                         [step["step"] for step in record["steps"]])

    def test_an_unbound_dialog_discharges_not_bound_with_no_filename(self):
        hand = PersistingHand(self._tmp.name)
        hand.save_dialog_check = lambda: (
            False, "no visible window is the target's save dialog")
        record = gd.run_gui_task(plan(save_as=self.path), hand=hand)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SAVE_DIALOG_NOT_BOUND)
        self.assertNotIn(("save_as", self.path), hand.calls)
        self.assertEqual(
            [entry for entry in record["input"]
             if entry["kind"] == "save_as"], [])


class VerifySavedHermeticTests(unittest.TestCase):
    """The commissioned regression pin: save verification against a
    hermetic target asserts the file exists with exact contents before ok."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "muse-battery-t3.txt")
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)

    def test_no_file_at_the_exact_path_is_not_ok(self):
        ok, detail = self.hand.verify_saved(self.path, "hello world")
        self.assertFalse(ok)
        self.assertIn("no file exists", detail)
        self.assertIn(self.path, detail)

    def test_a_file_with_exact_contents_is_ok(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("hello world")
        ok, detail = self.hand.verify_saved(self.path, "hello world")
        self.assertTrue(ok, detail)

    def test_a_file_with_crlf_line_endings_is_the_same_text(self):
        with open(self.path, "wb") as handle:
            handle.write(b"hello\r\nworld")
        ok, detail = self.hand.verify_saved(self.path, "hello\nworld")
        self.assertTrue(ok, detail)

    def test_a_file_with_different_contents_is_not_ok(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("hello worl")  # the batch-garbled save, modelled
        ok, detail = self.hand.verify_saved(self.path, "hello world")
        self.assertFalse(ok)
        self.assertIn("are not the typed text", detail)

    def test_existence_alone_is_ok_when_no_text_was_typed(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("anything at all")
        ok, detail = self.hand.verify_saved(self.path, None)
        self.assertTrue(ok, detail)


DIALOG = {"title": "Save As", "window_class": "#32770",
          "rect": [100, 100, 700, 500], **NOTEPAD_EVIDENCE}
DOCUMENT = {"title": "Untitled - Notepad",
            "window_class": "WinUIDesktopWin32WindowClass",
            "rect": [40, 40, 900, 700], **NOTEPAD_EVIDENCE}
OTHER_DIALOG = {"title": "Save As", "window_class": "#32770",
                "rect": [100, 100, 700, 500], **CMD_EVIDENCE}
SYSTEM_HOST = {"pid": 9999, "image": "explorer.exe",
               "image_path": "C:\\Windows\\explorer.exe",
               "command_line": "explorer.exe",
               "identity": "windows:9999"}
SYSTEM_DIALOG = {"title": "Save As", "window_class": "#32770",
                 "rect": [200, 200, 700, 500], "visible": True,
                 "enabled": True, **SYSTEM_HOST}


class OsalSaveDialogTests(unittest.TestCase):
    """The production hand's dialog binding, at the mocked osal boundary."""

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.sent = []

    def _send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value, target))
        return True, ""

    def _locate_notepad(self):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=dict(NOTEPAD_EVIDENCE)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)

    def _check(self, windows, foreground_reads):
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=windows), \
                mock.patch.object(gd.osal, "foreground_window",
                                  side_effect=foreground_reads), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            return self.hand.save_dialog_check()

    def test_a_foreground_dialog_is_bound_without_a_focus_gesture(self):
        self._locate_notepad()
        ok, detail = self._check([dict(DOCUMENT), dict(DIALOG)],
                                 [dict(DIALOG)])
        self.assertTrue(ok, detail)
        self.assertEqual(self.sent, [])

    def test_a_background_dialog_is_focused_by_title_then_bound(self):
        # WA's T3 mechanism, modelled: the dialog exists, the document
        # window holds the foreground. The check focuses the dialog by
        # its exact title and binds only when the foreground then *is*
        # the dialog.
        self._locate_notepad()
        ok, detail = self._check(
            [dict(DOCUMENT), dict(DIALOG)],
            [dict(DOCUMENT), dict(DIALOG)])
        self.assertTrue(ok, detail)
        self.assertEqual(self.sent, [("focus", None, "Save As")])

    def test_no_dialog_in_the_enumeration_is_not_bound(self):
        self._locate_notepad()
        ok, detail = self._check([dict(DOCUMENT)], [dict(DOCUMENT)])
        self.assertFalse(ok)
        self.assertIn("no visible window is the target", detail)
        self.assertEqual(self.sent, [])

    def test_another_processs_dialog_is_not_the_targets_dialog(self):
        self._locate_notepad()
        ok, detail = self._check([dict(OTHER_DIALOG)], [dict(OTHER_DIALOG)])
        self.assertFalse(ok)
        self.assertEqual(self.sent, [])

    def test_a_dialog_that_will_not_come_to_the_foreground_is_not_bound(self):
        self._locate_notepad()
        ok, detail = self._check(
            [dict(DOCUMENT), dict(DIALOG)],
            [dict(DOCUMENT)] * (gd.SAVE_DIALOG_ATTEMPTS + 1))
        self.assertFalse(ok)
        self.assertIn("could not be evidenced as the dialog", detail)

    def test_no_bound_target_refuses_the_check(self):
        ok, detail = self.hand.save_dialog_check()
        self.assertFalse(ok)
        self.assertIn("never identified", detail)


class OsalSystemHostedSnapshotTests(unittest.TestCase):
    """System-hosted picker snapshot discipline (PR #1046 blocker cure).

    Missing, ambiguous or unreadable evidence must REFUSE the
    system-hosted branch; only a snapshot that was actually taken and
    is readable can exclude a candidate.
    """

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.sent = []

    def _send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value, target))
        return True, ""

    def _locate_notepad(self):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=dict(NOTEPAD_EVIDENCE)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)

    def _check(self, windows, foreground_reads):
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=windows), \
                mock.patch.object(gd.osal, "foreground_window",
                                  side_effect=foreground_reads), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            return self.hand.save_dialog_check()

    def test_enumeration_failure_at_snapshot_refuses_system_hosted(self):
        self._locate_notepad()
        # Enumeration failed when the snapshot was taken: unusable snapshot.
        self.hand._pre_save_system_dialogs = gd.UNUSABLE_SNAPSHOT
        ok, detail = self._check(
            [dict(DOCUMENT), dict(SYSTEM_DIALOG)],
            [dict(SYSTEM_DIALOG)])
        self.assertFalse(ok, detail)
        self.assertIn("unusable", detail)
        self.assertIn("snapshot", detail)

    def test_no_snapshot_taken_refuses_system_hosted(self):
        self._locate_notepad()
        # No snapshot taken at all.
        self.hand._pre_save_system_dialogs = None
        ok, detail = self._check(
            [dict(DOCUMENT), dict(SYSTEM_DIALOG)],
            [dict(SYSTEM_DIALOG)])
        self.assertFalse(ok, detail)
        self.assertIn("unusable", detail)
        self.assertIn("snapshot", detail)

    def test_readable_snapshot_without_candidate_admits(self):
        self._locate_notepad()
        # Readable snapshot that does not contain the candidate.
        self.hand._pre_save_system_dialogs = frozenset()
        ok, detail = self._check(
            [dict(DOCUMENT), dict(SYSTEM_DIALOG)],
            [dict(SYSTEM_DIALOG)])
        self.assertTrue(ok, detail)

    def test_readable_snapshot_containing_candidate_refuses_preexisting(self):
        self._locate_notepad()
        # Readable snapshot that contains the candidate (pre-existing).
        key = self.hand._system_dialog_key(dict(SYSTEM_DIALOG))
        self.hand._pre_save_system_dialogs = frozenset([key])
        ok, detail = self._check(
            [dict(DOCUMENT), dict(SYSTEM_DIALOG)],
            [dict(SYSTEM_DIALOG)])
        self.assertFalse(ok, detail)
        self.assertIn("pre-existing", detail)


class OsalSaveGestureTests(unittest.TestCase):
    """The production hand's filename typing, at the mocked osal boundary."""

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.sent = []

    def _send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value))
        return True, ""

    def test_the_filename_is_typed_one_character_at_a_time(self):
        with mock.patch.object(gd.osal, "send_input",
                               side_effect=self._send_input):
            ok, detail = self.hand.type_save_filename(SAVE_PATH)
        self.assertTrue(ok, detail)
        # Typing only: no Enter, no key of any kind -- the commit is
        # commit_save_dialog's separate act now.
        self.assertEqual([entry for entry in self.sent
                          if entry[0] == "key"], [])
        typed = [value for kind, value in self.sent if kind == "type"]
        self.assertEqual("".join(typed), SAVE_PATH)
        self.assertTrue(all(len(value) == 1 for value in typed))

    def test_open_save_dialog_sends_only_ctrl_s(self):
        with mock.patch.object(gd.osal, "send_input",
                               side_effect=self._send_input):
            ok, detail = self.hand.open_save_dialog()
        self.assertTrue(ok, detail)
        self.assertEqual(self.sent, [("key", "ctrl+s")])

    def test_a_ctrl_s_refusal_stops_the_open_at_once(self):
        with mock.patch.object(
                gd.osal, "send_input",
                return_value=(False, "no input backend")) as send:
            ok, detail = self.hand.open_save_dialog()
        self.assertFalse(ok)
        self.assertIn("refused at 'key'", detail)
        self.assertEqual(send.call_count, 1)


SAVE_BUTTON = {"title": "Save", "window_class": "Button",
               "visible": True, "enabled": True,
               "rect": [300, 400, 80, 24],
               "owner_title": "Save As", "owner_window_class": "#32770",
               **NOTEPAD_EVIDENCE}
CANCEL_BUTTON = {"title": "Cancel", "window_class": "Button",
                 "visible": True, "enabled": True,
                 "rect": [400, 400, 80, 24],
                 "owner_title": "Save As", "owner_window_class": "#32770",
                 **NOTEPAD_EVIDENCE}


class OsalCommitTests(unittest.TestCase):
    """The production hand's evidenced Save commit, at the mocked osal boundary."""

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.sent = []

    def _send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value, target))
        return True, ""

    def _bind_dialog(self):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=dict(NOTEPAD_EVIDENCE)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dict(DIALOG)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG)), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            ok, detail = self.hand.save_dialog_check()
        self.assertTrue(ok, detail)
        self.sent.clear()

    def _commit(self, controls):
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dict(DIALOG)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG)), \
                mock.patch.object(gd.osal, "child_controls",
                                  return_value=controls), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            return self.hand.commit_save_dialog()

    def test_an_evidenced_save_button_is_clicked_at_its_rectangle(self):
        self._bind_dialog()
        outcome, detail = self._commit([dict(CANCEL_BUTTON),
                                        dict(SAVE_BUTTON)])
        self.assertEqual(outcome, True, detail)
        self.assertEqual(self.sent, [(
            "click", None,
            {"schema": gd.osal.BOUNDED_TARGET_SCHEMA, "window": "Save As",
             "rect": [300, 400, 80, 24], "space": "client-physical",
             "owner_pid": NOTEPAD_EVIDENCE["pid"],
             "owner_identity": NOTEPAD_EVIDENCE["identity"]})])

    def test_no_save_control_is_unavailable_with_zero_input(self):
        self._bind_dialog()
        outcome, detail = self._commit([dict(CANCEL_BUTTON)])
        self.assertIsNone(outcome)
        self.assertIn("no control of the save dialog", detail)
        self.assertEqual(self.sent, [])  # zero blind input

    def test_another_processs_save_button_is_not_the_dialogs(self):
        self._bind_dialog()
        foreign = dict(SAVE_BUTTON, **CMD_EVIDENCE)
        outcome, detail = self._commit([foreign])
        self.assertIsNone(outcome)
        self.assertEqual(self.sent, [])

    def test_an_unenumerable_dialog_is_unavailable_with_zero_input(self):
        self._bind_dialog()
        outcome, detail = self._commit(None)
        self.assertIsNone(outcome)
        self.assertIn("could not be enumerated", detail)
        self.assertEqual(self.sent, [])

    def test_a_refused_click_is_a_refusal_not_an_unavailable(self):
        self._bind_dialog()
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dict(DIALOG)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG)), \
                mock.patch.object(gd.osal, "child_controls",
                                  return_value=[dict(SAVE_BUTTON)]), \
                mock.patch.object(gd.osal, "send_input",
                                  return_value=(False, "no input backend")):
            outcome, detail = self.hand.commit_save_dialog()
        self.assertEqual(outcome, False)
        self.assertIn("refused at 'click'", detail)

    def test_the_enter_fallback_rebinds_then_sends_only_enter(self):
        self._bind_dialog()
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dict(DIALOG)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG)), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            ok, detail = self.hand.commit_save_enter()
        self.assertTrue(ok, detail)
        self.assertEqual(self.sent, [("key", "enter", None)])

    def test_an_accelerator_marked_save_button_is_clicked(self):
        # The live dialog's Save button is titled "&Save": the
        # ampersand is the accelerator marker, not part of the name.
        self._bind_dialog()
        outcome, detail = self._commit(
            [dict(SAVE_BUTTON, title="&Save")])
        self.assertEqual(outcome, True, detail)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], "click")

    def test_a_longer_accelerator_title_is_not_the_save_control(self):
        self._bind_dialog()
        outcome, detail = self._commit(
            [dict(SAVE_BUTTON, title="&Save As")])
        self.assertIsNone(outcome)
        self.assertEqual(self.sent, [])

    def test_child_controls_is_asked_for_the_bound_dialog_record(self):
        self._bind_dialog()
        asked = []

        def capture(window):
            asked.append(window)
            return [dict(SAVE_BUTTON)]

        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dict(DIALOG)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG)), \
                mock.patch.object(gd.osal, "child_controls",
                                  side_effect=capture), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            outcome, detail = self.hand.commit_save_dialog()
        self.assertEqual(outcome, True, detail)
        self.assertEqual(len(asked), 1)
        self.assertIsInstance(asked[0], dict)
        self.assertEqual(asked[0]["title"], "Save As")

    def test_a_duplicate_dialog_does_not_void_the_bound_one(self):
        # Two "Save As" dialogs of the one process, told apart only by
        # where they sit; the foreground one is the bound one, and its
        # controls are what the commit enumerates.
        dialog_a = dict(DIALOG, rect=[100, 100, 700, 500])
        dialog_b = dict(DIALOG, rect=[320, 300, 700, 500])
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=dict(NOTEPAD_EVIDENCE)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dialog_a,
                                             dialog_b]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(dialog_b)), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            ok, detail = self.hand.save_dialog_check()
        self.assertTrue(ok, detail)
        self.assertEqual(self.hand._save_dialog["rect"], dialog_b["rect"])
        asked = []

        def capture(window):
            asked.append(window)
            return [dict(SAVE_BUTTON)]

        self.sent.clear()
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dialog_a,
                                             dialog_b]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(dialog_b)), \
                mock.patch.object(gd.osal, "child_controls",
                                  side_effect=capture), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            outcome, detail = self.hand.commit_save_dialog()
        self.assertEqual(outcome, True, detail)
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0]["rect"], dialog_b["rect"])

    def test_indistinguishable_duplicate_dialogs_fail_the_bind_closed(self):
        dialog_a = dict(DIALOG, rect=[100, 100, 700, 500])
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=dict(NOTEPAD_EVIDENCE)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=[dict(DOCUMENT), dialog_a,
                                             dict(dialog_a)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(dialog_a)), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=self._send_input):
            ok, detail = self.hand.save_dialog_check()
        self.assertFalse(ok)
        self.assertIn("does not discriminate", detail)
        self.assertEqual(self.sent, [])  # no focus, no input of any kind


class OsalSelectParentTests(unittest.TestCase):
    """osal._select_parent: the bound window's identity join, pure."""

    BOUND = {"title": "Save As", "window_class": "#32770", "pid": 42,
             "identity": "notepad.exe|42", "rect": [100, 100, 700, 500]}

    def test_the_bound_twin_is_selected_by_its_rectangle(self):
        twin = dict(self.BOUND, rect=[320, 300, 700, 500])
        selected = gd.osal._select_parent(
            [(11, dict(self.BOUND)), (12, twin)], dict(self.BOUND))
        self.assertIsNotNone(selected)
        self.assertEqual(selected[0], 11)

    def test_identical_twins_cannot_be_discriminated(self):
        self.assertIsNone(gd.osal._select_parent(
            [(11, dict(self.BOUND)), (12, dict(self.BOUND))],
            dict(self.BOUND)))

    def test_a_bound_record_without_a_rectangle_matches_nothing(self):
        bound = {key: value for key, value in self.BOUND.items()
                 if key != "rect"}
        self.assertIsNone(gd.osal._select_parent(
            [(11, dict(self.BOUND))], bound))

    def test_another_processs_window_is_not_the_parent(self):
        foreign = dict(self.BOUND, pid=7, identity="cmd.exe|7")
        self.assertIsNone(gd.osal._select_parent(
            [(11, foreign)], dict(self.BOUND)))

    def test_no_candidates_is_no_parent(self):
        self.assertIsNone(gd.osal._select_parent([], dict(self.BOUND)))


if __name__ == "__main__":
    unittest.main()
