"""Focus cure: the type path evidences its target before every input step.

The battery re-run on pin ee3f7455 aborted on T1: the hand typed
"hello world" into a foreground CMD window instead of Notepad, because
the type path never verified the foreground was its target. These tests
pin the cure in both directions:

* **on target** -- the foreground process is the dispatch's
  creation-identified target at every input step, and the task runs
  exactly as it did before the cure;
* **off target** -- a different foreground process (the CMD case), an
  unidentifiable foreground, or focus lost mid-dispatch discharges
  ``gui_focus_not_on_target`` with zero further input.

Everything runs against a fake hand and a mocked osal boundary. No
desktop is touched and no input is sent anywhere.
"""
import os
import tempfile
import unittest
from unittest import mock

from driver_core import gui_dispatch as gd

NOW = 1000.0
FULL_PARAMS = {"app": "Notepad", "text": "hello world",
               "save_as": "hello.txt", "close_app": True}
LOCATED = {"foreground_app": "Notepad", "window_title": "Untitled - Notepad"}

NOTEPAD_EVIDENCE = {
    "pid": 4242,
    "image_path": "C:\\Program Files\\WindowsApps\\Microsoft.WindowsNotepad"
                  "\\Notepad.exe",
    "image": "Notepad.exe",
    "command_line": "\"Notepad.exe\"",
    "identity": "windows:132444444444444444",
}
CMD_EVIDENCE = {
    "pid": 7777,
    "image_path": "C:\\Windows\\System32\\cmd.exe",
    "image": "cmd.exe",
    "command_line": "\"cmd.exe\"",
    "identity": "windows:132555555555555555",
}


def _clock():
    return NOW


class FakeFocusHand:
    """The hand protocol, scripted, with a focus script.

    ``focus_results`` is consumed one entry per focus_check call; when
    it runs out the foreground is on target. ``input_calls`` is the
    subsequence that *sends input* -- the fail-closed tests assert
    against it.
    """

    def __init__(self, root, *, focus_results=None):
        self.root = root
        self.calls = []
        self.focus_results = (list(focus_results)
                              if focus_results is not None else None)
        self._closed = False
        self._frames = 0

    @property
    def input_calls(self):
        return [call for call in self.calls
                if call[0] in ("type_text", "save_as", "save_commit",
                               "save_commit_enter", "close_app")]

    def launch(self, app):
        self.calls.append(("launch", app))
        return {"app": app, "pid": 4242}, ""

    def locate(self, app):
        self.calls.append(("locate", app))
        if self._closed:
            return None, "no foreground window"
        return dict(LOCATED), ""

    def focus_check(self):
        self.calls.append(("focus_check",))
        if self.focus_results:
            return self.focus_results.pop(0)
        return True, ""

    def screenshot(self):
        self.calls.append(("screenshot",))
        self._frames += 1
        path = os.path.join(self.root, f"frame-{self._frames}.png")
        with open(path, "wb") as handle:
            handle.write(f"frame-{self._frames}".encode("utf-8"))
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
        return True, ""

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        return True, ""

    def commit_save_enter(self):
        self.calls.append(("save_commit_enter",))
        return True, ""

    def verify_saved(self, path, expected_text=None):
        self.calls.append(("verify_saved", path))
        return True, ""

    def close_app(self):
        self.calls.append(("close_app",))
        self._closed = True
        return True, ""


class RunnerFocusTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gui-focus-")

    def _run(self, focus_results=None, params=FULL_PARAMS):
        hand = FakeFocusHand(self.root, focus_results=focus_results)
        plan = gd.parse_gui_task(params)
        return gd.run_gui_task(plan, hand=hand, clock=_clock), hand

    def test_on_target_the_task_runs_and_every_input_step_is_checked(self):
        record, hand = self._run()
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        names = [call[0] for call in hand.calls]
        # The check precedes each gesture that sends input: the focus
        # check guards type and close; the save filename is guarded by
        # the save-as cure's dialog binding, the save step's own
        # window-level evidence check.
        for gesture in ("type_text", "close_app"):
            self.assertEqual(names[names.index(gesture) - 1], "focus_check")
        self.assertEqual(names[names.index("save_as") - 1],
                         "save_dialog_check")
        self.assertEqual([entry["kind"] for entry in record["input"]],
                         ["type", "save_as", "save_commit", "close"])
        focus_steps = [s for s in record["steps"] if s["step"] == "focus"]
        self.assertEqual(len(focus_steps), 3)
        self.assertTrue(all(s["ok"] for s in focus_steps))

    def test_a_foreign_foreground_at_the_type_step_gets_zero_input(self):
        record, hand = self._run(focus_results=[
            (False, "the foreground process is 'cmd.exe' (pid 7777), "
                    "not the target 'Notepad.exe' (pid 4242)")])
        self.assertEqual(record["verdict"], gd.VERDICT_FOCUS_NOT_ON_TARGET)
        self.assertEqual(record["verdict"], "gui_focus_not_on_target")
        self.assertEqual(hand.input_calls, [])
        self.assertEqual(record["input"], [])
        self.assertIn("cmd.exe", record["detail"])

    def test_an_unidentifiable_foreground_is_refused_the_same_way(self):
        record, hand = self._run(focus_results=[
            (False, "the foreground window's process could not be "
                    "identified by evidence")])
        self.assertEqual(record["verdict"], gd.VERDICT_FOCUS_NOT_ON_TARGET)
        self.assertEqual(hand.input_calls, [])
        self.assertEqual(record["input"], [])

    def test_focus_lost_mid_dispatch_stops_input_at_that_step(self):
        record, hand = self._run(focus_results=[
            (True, ""),
            (False, "the foreground process is 'cmd.exe' (pid 7777), "
                    "not the target 'Notepad.exe' (pid 4242)")])
        self.assertEqual(record["verdict"], gd.VERDICT_FOCUS_NOT_ON_TARGET)
        # The type landed while the target held the foreground; the
        # save gesture was never sent after the failed check.
        self.assertEqual([call[0] for call in hand.input_calls],
                         ["type_text"])
        self.assertEqual([entry["kind"] for entry in record["input"]],
                         ["type"])

    def test_focus_lost_at_the_close_step_sends_no_close_gesture(self):
        record, hand = self._run(focus_results=[
            (True, ""), (True, ""),
            (False, "the foreground process is 'cmd.exe' (pid 7777), "
                    "not the target 'Notepad.exe' (pid 4242)")])
        self.assertEqual(record["verdict"], gd.VERDICT_FOCUS_NOT_ON_TARGET)
        # The save commit legitimately sent earlier in the run is
        # counted now that the whitelist names it (hardening item 6);
        # the property this test guards is unchanged: no close gesture
        # follows the focus loss.
        self.assertEqual([call[0] for call in hand.input_calls],
                         ["type_text", "save_as", "save_commit"])


class OsalHandFocusTests(unittest.TestCase):
    """The production hand's check, at the mocked osal boundary."""

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)

    def _locate_notepad(self, target):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "foreground_window_process",
                                  return_value=target):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)
        return target

    def test_locate_binds_the_target_and_a_matching_foreground_passes(self):
        self._locate_notepad(dict(NOTEPAD_EVIDENCE))
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=dict(NOTEPAD_EVIDENCE)):
            ok, detail = self.hand.focus_check()
        self.assertTrue(ok, detail)

    def test_a_different_foreground_process_is_refused(self):
        self._locate_notepad(dict(NOTEPAD_EVIDENCE))
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=dict(CMD_EVIDENCE)):
            ok, detail = self.hand.focus_check()
        self.assertFalse(ok)
        self.assertIn("cmd.exe", detail)
        self.assertIn("Notepad.exe", detail)

    def test_the_same_pid_with_a_different_creation_record_is_refused(self):
        self._locate_notepad(dict(NOTEPAD_EVIDENCE))
        impostor = dict(NOTEPAD_EVIDENCE,
                        identity="windows:132999999999999999")
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=impostor):
            ok, detail = self.hand.focus_check()
        self.assertFalse(ok)

    def test_an_unidentifiable_foreground_is_refused(self):
        self._locate_notepad(dict(NOTEPAD_EVIDENCE))
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=None):
            ok, detail = self.hand.focus_check()
        self.assertFalse(ok)
        self.assertIn("could not be identified", detail)

    def test_a_target_never_bound_by_evidence_refuses_every_check(self):
        self._locate_notepad(None)
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=dict(NOTEPAD_EVIDENCE)):
            ok, detail = self.hand.focus_check()
        self.assertFalse(ok)
        self.assertIn("never identified", detail)


if __name__ == "__main__":
    unittest.main()
