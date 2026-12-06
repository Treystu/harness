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
SAVE_PATH = "C:\\Users\\SCM\\AppData\\Local\\Temp\\muse-battery-t3.txt"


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

    def verify_saved(self, path, expected_text=None):
        # The production check, delegated so the model stays honest:
        # it polls the real filesystem at the exact path.
        return gd.OsalGuiHand(sleep=lambda seconds: None).verify_saved(
            path, expected_text)

    def close_app(self):
        self.calls.append(("close_app",))
        return True, ""


class PersistingHand(FalsePositiveHand):
    """The same hand, except its filename gesture actually writes the file."""

    def type_save_filename(self, path):
        self.calls.append(("save_as", path))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("hello world")
        return True, ""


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
          **NOTEPAD_EVIDENCE}
DOCUMENT = {"title": "Untitled - Notepad",
            "window_class": "WinUIDesktopWin32WindowClass",
            **NOTEPAD_EVIDENCE}
OTHER_DIALOG = {"title": "Save As", "window_class": "#32770",
                **CMD_EVIDENCE}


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
        self.assertEqual(self.sent[-1], ("key", "enter"))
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


if __name__ == "__main__":
    unittest.main()
