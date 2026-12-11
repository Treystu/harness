"""T3 save re-bind cure (#995, battery #8): the re-bind keys on the
typed filename, not on geometry.

Battery #8's T3 leg (pin bb725b13) failed gui_save_not_persisted at
the Enter fallback: the save dialog could not be re-bound because the
re-located dialog's full window identity differed from the bound
dialog's. The failure-time census showed two Save-as dialogs in the
one fresh Notepad process, at rectangles [578,355,366,141] (compact)
and [50,224,768,480] (full-size) -- this build's save UI changes its
window geometry, and presents a full-size successor window, across
the save flow's own acts. The window record's only per-window
identity component is that rectangle (its identity field is the
owning *process's* creation token, shared by both dialogs), so the
G11 identity join -- correct against a twin dialog -- also refuses
the genuinely-same save once its geometry moves.

The cure: the hand remembers the filename it typed, and a re-bind
whose full identity differs accepts the fresh dialog only when that
dialog's filename field evidences the typed filename -- the full
typed path. A field holding the file name alone evidences nothing:
two dialogs of the one process can hold the same name for different
folders, so a name-only field cannot tell the bound dialog's
continuation from a twin (the same-basename twin case, #995 --
pinned in the refusal direction below). The discrimination
property is untouched: a dialog carrying any other filename -- or
none that can be read -- is refused with zero commit input,
exactly as a twin was.

These tests are hermetic: the production hand is exercised at the
mocked osal boundary, and the runner test replays battery #8's movie
(bind, type, Save activation, no file, successor dialog, Enter) end
to end against a real temporary file.
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest import mock

from driver_core import gui_dispatch as gd


NOTEPAD = {"pid": 4242, "image": "Notepad.exe",
           "image_path": "C:\\Program Files\\WindowsApps\\Notepad.exe",
           "command_line": "\"Notepad.exe\"",
           "identity": "windows:132223104000000000"}
DOCUMENT = {"title": "Untitled - Notepad",
            "window_class": "WinUIDesktopWin32WindowClass",
            "rect": [40, 40, 900, 700], **NOTEPAD}
# The two dialogs of battery #8's failure census, at its rectangles.
COMPACT_DIALOG = {"title": "Save As",
                  "window_class": "WinUIDesktopWin32WindowClass",
                  "rect": [578, 355, 366, 141], **NOTEPAD}
FULL_DIALOG = {"title": "Save As", "window_class": "#32770",
               "rect": [50, 224, 768, 480], **NOTEPAD}
# A twin: a second dialog of the same process, same title and class
# as the full-size dialog, at its own rectangle -- another save,
# for another folder, that the flow did not type into.
TWIN_DIALOG = {"title": "Save As", "window_class": "#32770",
               "rect": [300, 180, 768, 480], **NOTEPAD}
SAVE_PATH = "C:\\Users\\tester\\AppData\\Local\\Temp\\muse-battery-t3.txt"
SAVE_NAME = "muse-battery-t3.txt"

COMPACT_SAVE_BUTTON = {
    "title": "Save", "window_class": "Button", "visible": True,
    "enabled": True, "rect": [240, 100, 80, 24],
    "owner_title": "Save As",
    "owner_window_class": "WinUIDesktopWin32WindowClass", **NOTEPAD}
FULL_SAVE_BUTTON = {
    "title": "&Save", "window_class": "Button", "visible": True,
    "enabled": True, "rect": [560, 420, 80, 24],
    "owner_title": "Save As", "owner_window_class": "#32770",
    **NOTEPAD}
TWIN_SAVE_BUTTON = dict(FULL_SAVE_BUTTON, rect=[860, 600, 80, 24])


def _field(text, window_class="ComboBox", dialog=FULL_DIALOG, **states):
    field = {"title": text, "window_class": window_class,
             "visible": True, "enabled": True,
             "rect": [100, 380, 500, 24],
             "owner_title": dialog["title"],
             "owner_window_class": dialog["window_class"], **NOTEPAD}
    field.update(states)
    return field


class _World:
    """A scripted desktop: windows, a foreground, per-dialog controls.

    ``controls`` maps a dialog's rectangle (as a tuple) to the child
    records its enumeration returns -- or None for an enumeration
    that cannot be read. ``sent`` records every input gesture, so a
    test can assert exactly what a commit sent, and at what.
    """

    def __init__(self):
        self.windows = []
        self.foreground = None
        self.controls = {}
        self.controls_errors = set()
        self.sent = []

    def send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value, target))
        return True, ""

    def child_controls(self, window):
        if tuple(window["rect"]) in self.controls_errors:
            raise RuntimeError("the enumeration could not be read")
        return self.controls.get(tuple(window["rect"]))

    def patches(self):
        return (
            mock.patch.object(
                gd.osal, "visible_windows",
                side_effect=lambda: [dict(w) for w in self.windows]),
            mock.patch.object(
                gd.osal, "foreground_window",
                side_effect=lambda: (dict(self.foreground)
                                     if self.foreground else None)),
            mock.patch.object(gd.osal, "child_controls",
                              side_effect=self.child_controls),
            mock.patch.object(gd.osal, "send_input",
                              side_effect=self.send_input))

    def show(self, windows, foreground):
        self.windows = [dict(w) for w in windows]
        self.foreground = dict(foreground) if foreground else None


class _HandCase(unittest.TestCase):
    """A located hand, with the battery's two-phase world staged."""

    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.world = _World()
        with mock.patch.object(
                gd.osal, "describe_screen",
                return_value=({"foreground_app": "Notepad",
                               "window_title": "Untitled - Notepad"},
                              "")), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(
                    gd.osal, "foreground_window_process",
                    return_value=dict(NOTEPAD)):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNotNone(fields, detail)

    def _run(self, act):
        with ExitStack() as stack:
            for patch in self.world.patches():
                stack.enter_context(patch)
            return act()

    def _bind_compact_and_type(self):
        self.world.show([DOCUMENT, COMPACT_DIALOG], COMPACT_DIALOG)
        self.world.controls[tuple(COMPACT_DIALOG["rect"])] = [
            dict(COMPACT_SAVE_BUTTON)]
        ok, detail = self._run(self.hand.save_dialog_check)
        self.assertTrue(ok, detail)
        ok, detail = self._run(
            lambda: self.hand.type_save_filename(SAVE_PATH))
        self.assertTrue(ok, detail)
        self.world.sent.clear()

    def _show_successor(self, field):
        """Battery #8 after the Save activation: both dialogs are
        present, the full-size successor holds the foreground."""
        self.world.show(
            [DOCUMENT, COMPACT_DIALOG, FULL_DIALOG], FULL_DIALOG)
        controls = [dict(FULL_SAVE_BUTTON)]
        if field is not None:
            controls.append(field)
        self.world.controls[tuple(FULL_DIALOG["rect"])] = controls

    def _show_twin(self, field):
        """A twin dialog holds the foreground at the re-bind: same
        process, same title and class as the successor, its own
        rectangle, a save this hand never typed into."""
        self.world.show(
            [DOCUMENT, COMPACT_DIALOG, TWIN_DIALOG], TWIN_DIALOG)
        controls = [dict(TWIN_SAVE_BUTTON)]
        if field is not None:
            controls.append(field)
        self.world.controls[tuple(TWIN_DIALOG["rect"])] = controls


class RebindContinuationTests(_HandCase):
    """The cure's accepting direction: the dialog carrying the typed
    filename is the bound dialog's continuation, geometry or not."""

    def test_the_successor_dialog_completes_the_commit(self):
        self._bind_compact_and_type()
        self._show_successor(_field(SAVE_PATH))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertEqual(outcome, True, detail)
        # Exactly one input: the click on the *successor's* Save
        # control, at its evidenced rectangle, owner-bound.
        self.assertEqual(len(self.world.sent), 1)
        kind, _, target = self.world.sent[0]
        self.assertEqual(kind, "click")
        self.assertEqual(target["rect"], FULL_SAVE_BUTTON["rect"])
        self.assertEqual(target["owner_pid"], NOTEPAD["pid"])
        self.assertEqual(target["owner_identity"], NOTEPAD["identity"])
        # And the hand now holds the successor as its bound dialog.
        self.assertEqual(self.hand._save_dialog["rect"],
                         FULL_DIALOG["rect"])

    def test_the_enter_fallback_commits_through_the_successor(self):
        # Battery #8's exact shape: the commit re-bind still sees the
        # bound dialog (identity equal) and its Save activation is
        # sent; the file does not persist; by the Enter fallback the
        # save has moved to the successor window.
        self._bind_compact_and_type()
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertEqual(outcome, True, detail)
        self.assertEqual(self.world.sent[0][2]["rect"],
                         COMPACT_SAVE_BUTTON["rect"])
        self.world.sent.clear()
        self._show_successor(_field(SAVE_PATH))
        ok, detail = self._run(self.hand.commit_save_enter)
        self.assertTrue(ok, detail)
        self.assertEqual(self.world.sent, [("key", "enter", None)])

    def test_a_basename_only_field_evidences_nothing(self):
        # The same-basename narrowing (#995): a field holding the
        # file name alone evidences the name but not the folder, so
        # it cannot tell the bound dialog's continuation from a
        # twin holding the same name for a different folder. The
        # re-bind refuses, on both commit paths, with zero input.
        self._bind_compact_and_type()
        self._show_successor(_field(SAVE_NAME, window_class="Edit"))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])
        ok, detail = self._run(self.hand.commit_save_enter)
        self.assertFalse(ok)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(self.world.sent, [])

    def test_the_same_dialog_at_a_moved_rectangle_still_commits(self):
        # No successor: the one dialog itself moved between the bind
        # and the re-bind. Its identity differs on the rectangle
        # alone; its field holds the typed filename.
        bound = {"title": "Save As", "window_class": "#32770",
                 "rect": [100, 100, 700, 500], **NOTEPAD}
        moved = dict(bound, rect=[104, 102, 700, 500])
        button = dict(FULL_SAVE_BUTTON, rect=[300, 400, 80, 24])
        self.world.show([DOCUMENT, bound], bound)
        self.world.controls[tuple(bound["rect"])] = [dict(button)]
        ok, detail = self._run(self.hand.save_dialog_check)
        self.assertTrue(ok, detail)
        ok, detail = self._run(
            lambda: self.hand.type_save_filename(SAVE_PATH))
        self.assertTrue(ok, detail)
        self.world.sent.clear()
        self.world.show([DOCUMENT, moved], moved)
        self.world.controls[tuple(moved["rect"])] = [
            _field(SAVE_PATH, dialog=moved), dict(button)]
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertEqual(outcome, True, detail)
        self.assertEqual(len(self.world.sent), 1)
        self.assertEqual(self.world.sent[0][0], "click")


class RebindDiscriminationTests(_HandCase):
    """The bar, in the refusing direction: a dialog that does not
    carry the typed filename is refused with zero commit input."""

    def test_a_dialog_holding_another_filename_refuses_the_commit(self):
        self._bind_compact_and_type()
        self._show_successor(_field("Untitled.txt"))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_dialog_holding_another_filename_refuses_the_enter(self):
        self._bind_compact_and_type()
        self._show_successor(_field("C:\\Users\\tester\\someone-else.txt"))
        ok, detail = self._run(self.hand.commit_save_enter)
        self.assertFalse(ok)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(self.world.sent, [])

    def test_an_unreadable_filename_field_refuses_the_commit(self):
        self._bind_compact_and_type()
        self.world.show(
            [DOCUMENT, COMPACT_DIALOG, FULL_DIALOG], FULL_DIALOG)
        self.world.controls[tuple(FULL_DIALOG["rect"])] = None
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_stateless_filename_field_evidences_nothing(self):
        self._bind_compact_and_type()
        field = _field(SAVE_PATH)
        del field["visible"], field["enabled"]
        self._show_successor(field)
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertEqual(self.world.sent, [])

    def test_a_hidden_filename_field_evidences_nothing(self):
        self._bind_compact_and_type()
        self._show_successor(_field(SAVE_PATH, visible=False))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertEqual(self.world.sent, [])

    def test_no_typed_filename_gets_no_continuation(self):
        # The bridge is keyed to *this hand's* typing: a dialog
        # carrying the filename means nothing to a hand that never
        # typed it into the bound dialog.
        self.world.show([DOCUMENT, COMPACT_DIALOG], COMPACT_DIALOG)
        self.world.controls[tuple(COMPACT_DIALOG["rect"])] = [
            dict(COMPACT_SAVE_BUTTON)]
        ok, detail = self._run(self.hand.save_dialog_check)
        self.assertTrue(ok, detail)
        self.world.sent.clear()
        self._show_successor(_field(SAVE_PATH))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertNotIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_refused_rebind_keeps_the_bound_dialog(self):
        # The refusal adopts nothing: the locate inside the re-bind
        # sets the hand's dialog to the fresh window before the
        # comparison runs, so without a restore the hand would be
        # left bound to the refused window -- and a later re-bind
        # would compare it against itself and commit into it.
        self._bind_compact_and_type()
        self._show_successor(_field("Untitled.txt"))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertEqual(self.hand._save_dialog["rect"],
                         COMPACT_DIALOG["rect"])
        self.assertEqual(self.world.sent, [])

    def test_a_twin_holding_the_same_basename_for_another_folder(self):
        # The same-basename twin, full-path form (#995): the twin's
        # field reads as a complete path -- the same file name in a
        # different folder than the typed path. It is not the typed
        # path, so it evidences nothing: zero commit input on both
        # commit paths.
        self._bind_compact_and_type()
        self._show_twin(_field(
            "C:\\Users\\tester\\other-folder\\" + SAVE_NAME,
            dialog=TWIN_DIALOG))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])
        ok, detail = self._run(self.hand.commit_save_enter)
        self.assertFalse(ok)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_basename_only_twin_refuses_both_commit_paths(self):
        # The same-basename twin, name-only form: the twin's field
        # holds the file name alone. Name-only evidence cannot name
        # the folder, so the twin is refused exactly as the
        # full-path twin is -- zero commit input on both paths.
        self._bind_compact_and_type()
        self._show_twin(_field(SAVE_NAME, dialog=TWIN_DIALOG))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(self.world.sent, [])
        ok, detail = self._run(self.hand.commit_save_enter)
        self.assertFalse(ok)
        self.assertEqual(self.world.sent, [])

    def test_an_empty_filename_field_evidences_nothing(self):
        # The native failure shape (#995, condition 2): the field
        # is present, visible, enabled and of a declared class, but
        # its text read comes back empty -- what a native text read
        # of another process's edit control returns. Empty text is
        # no evidence: the re-bind refuses with zero commit input.
        self._bind_compact_and_type()
        self._show_successor(_field(""))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_disabled_filename_field_evidences_nothing(self):
        self._bind_compact_and_type()
        self._show_successor(_field(SAVE_PATH, enabled=False))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertEqual(self.world.sent, [])

    def test_an_enumeration_error_evidences_nothing(self):
        # The field read's hard failure: the child enumeration of
        # the fresh dialog raises. That is an enumeration that
        # cannot be read -- the re-bind lands in the named refusal,
        # not in an exception out of the commit path, and no commit
        # input has been sent.
        self._bind_compact_and_type()
        self._show_successor(_field(SAVE_PATH))
        self.world.controls_errors.add(tuple(FULL_DIALOG["rect"]))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertIn("filename field does not evidence", detail)
        self.assertEqual(self.world.sent, [])

    def test_a_partially_typed_filename_leaves_no_evidence(self):
        self.world.show([DOCUMENT, COMPACT_DIALOG], COMPACT_DIALOG)
        ok, detail = self._run(self.hand.save_dialog_check)
        self.assertTrue(ok, detail)
        typed = []

        def flaky_send(kind, value=None, target=None):
            typed.append(value)
            if len(typed) == 5:
                return False, "no input backend"
            return True, ""

        with mock.patch.object(gd.osal, "send_input",
                               side_effect=flaky_send):
            ok, detail = self.hand.type_save_filename(SAVE_PATH)
        self.assertFalse(ok)
        self.assertIsNone(self.hand._typed_filename)
        self.world.sent.clear()
        self._show_successor(_field(SAVE_PATH))
        (outcome, detail) = self._run(self.hand.commit_save_dialog)
        self.assertIsNone(outcome)
        self.assertEqual(self.world.sent, [])


class _BatteryWorld(_World):
    """Battery #8's movie, as a state machine over the osal boundary.

    Ctrl+S opens the compact dialog; the compact dialog's Save
    activation writes nothing and brings up the full-size successor
    (both dialogs now present, the successor foreground); Enter into
    the successor writes the file with the typed text.
    """

    def __init__(self, save_path):
        super().__init__()
        self.save_path = save_path
        self.phase = 0
        self._frames = 0
        self.show([DOCUMENT], DOCUMENT)
        self.controls[tuple(COMPACT_DIALOG["rect"])] = [
            _field(save_path, dialog=COMPACT_DIALOG),
            dict(COMPACT_SAVE_BUTTON)]
        self.controls[tuple(FULL_DIALOG["rect"])] = [
            _field(save_path), dict(FULL_SAVE_BUTTON)]

    def send_input(self, kind, value=None, target=None):
        self.sent.append((kind, value, target))
        if kind == "key" and value == "ctrl+s":
            self.phase = 1
            self.show([DOCUMENT, COMPACT_DIALOG], COMPACT_DIALOG)
        elif kind == "click" and target is not None and (
                target.get("rect") == COMPACT_SAVE_BUTTON["rect"]):
            self.phase = 2
            self.show([DOCUMENT, COMPACT_DIALOG, FULL_DIALOG],
                      FULL_DIALOG)
        elif kind == "key" and value == "enter" and self.phase == 2:
            with open(self.save_path, "w", encoding="utf-8") as handle:
                handle.write("hello world")
            self.phase = 3
        return True, ""

    def capture_screen(self):
        self._frames += 1
        path = os.path.join(tempfile.gettempdir(),
                            f"t3-rebind-frame-{self._frames}.png")
        with open(path, "wb") as handle:
            handle.write(b"\x89PNG-fake")
        return path, ""


class BatteryEightReplayTests(unittest.TestCase):
    """The full T3 run, replayed hermetically: battery #8's failure
    movie now discharges completed, through the Enter fallback."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "muse-battery-t3.txt")

    def test_battery_eights_movie_now_completes(self):
        hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        world = _BatteryWorld(self.path)
        plan = gd.parse_gui_task({"app": "notepad",
                                  "text": "hello world",
                                  "save_as": self.path,
                                  "close_app": False})
        with ExitStack() as stack:
            for patch in world.patches():
                stack.enter_context(patch)
            stack.enter_context(mock.patch.object(
                gd.osal, "describe_screen",
                return_value=({"foreground_app": "Notepad",
                               "window_title": "Untitled - Notepad"},
                              "")))
            stack.enter_context(mock.patch.object(
                gd.osal, "platform_name", return_value="windows"))
            stack.enter_context(mock.patch.object(
                gd.osal, "foreground_window_process",
                return_value=dict(NOTEPAD)))
            stack.enter_context(mock.patch.object(
                gd.osal, "launch_app",
                return_value=({"app": "notepad"}, "")))
            stack.enter_context(mock.patch.object(
                gd.osal, "capture_screen",
                side_effect=world.capture_screen))
            record = gd.run_gui_task(plan, hand=hand)
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED,
                         record["detail"])
        steps = {step["step"]: step["ok"] for step in record["steps"]}
        self.assertTrue(steps["save_commit"])         # compact's Save
        self.assertFalse(steps["save_verify"])        # nothing written
        self.assertTrue(steps["save_commit_enter"])   # successor Enter
        self.assertTrue(steps["save_verify_fallback"])
        self.assertEqual([entry["kind"] for entry in record["input"]],
                         ["type", "save_as", "save_commit",
                          "save_commit_enter"])
        clicks = [entry for entry in world.sent if entry[0] == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0][2]["rect"],
                         COMPACT_SAVE_BUTTON["rect"])
        enters = [entry for entry in world.sent
                  if entry[0] == "key" and entry[1] == "enter"]
        self.assertEqual(len(enters), 1)


if __name__ == "__main__":
    unittest.main()
