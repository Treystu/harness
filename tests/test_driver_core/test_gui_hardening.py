"""The G11 hardening set (issue #1014): the Track A identity joins,
completed.

Six items from the G11 audit of the Track A cure, plus the
enumeration-integrity point dispositioned into the same item:

1. The commit paths re-bind the save dialog without comparing the
   fresh bind to the previously bound identity -- a re-bind that
   lands on a twin dialog commits against a window the filename was
   never typed into.
2. ``_window_is`` treated a missing rectangle as a wildcard -- an
   unrectangled read could "match" any of several twins.
3. The bounded click target carried the dialog's title and the
   control's rectangle but not the bound owner -- the osal primitive
   resolved its window by title alone and could aim at another
   process's same-titled dialog.
4. The Enter fallback ran after ANY failed verification (including a
   content mismatch, where the save did commit and the dialog is
   gone), and a refused fallback left the first verification's stale
   detail as the discharge detail.
5. ``child_controls`` recorded no visible/enabled state, so a hidden
   or disabled control could be evidenced as the Save candidate.
6. The test helpers' input whitelists omitted both commit acts, and
   fixture records lacked the state/identity fields the production
   enumeration carries (cured in the helper files themselves).
7. ``child_controls`` ignored EnumWindows' failure return and could
   select a parent from a partial census.
"""

import os
import tempfile
import unittest
from unittest import mock

from driver_core import gui_dispatch as gd
from driver_core import osal

NOTEPAD = {"pid": 4242, "image": "Notepad.exe",
           "image_path": "C:\\Program Files\\WindowsApps\\Notepad.exe",
           "command_line": "\"Notepad.exe\"",
           "identity": "windows:132223104000000000"}
DIALOG_A = {"title": "Save As", "window_class": "#32770",
            "rect": [100, 100, 700, 500], **NOTEPAD}
DIALOG_B = {"title": "Save As", "window_class": "#32770",
            "rect": [900, 100, 700, 500], **NOTEPAD}
DOCUMENT = {"title": "Untitled - Notepad",
            "window_class": "WinUIDesktopWin32WindowClass",
            "rect": [40, 40, 900, 700], **NOTEPAD}
SAVE_BUTTON = {"title": "Save", "window_class": "Button",
               "visible": True, "enabled": True,
               "rect": [300, 400, 80, 24],
               "owner_title": "Save As", "owner_window_class": "#32770",
               **NOTEPAD}


def _located_hand(testcase):
    hand = gd.OsalGuiHand(sleep=lambda seconds: None)
    located = {"foreground_app": "Notepad",
               "window_title": "Untitled - Notepad"}
    with mock.patch.object(gd.osal, "describe_screen",
                           return_value=(located, "")), \
            mock.patch.object(gd.osal, "platform_name",
                              return_value="windows"), \
            mock.patch.object(
                gd.osal, "foreground_window_process",
                return_value=dict(NOTEPAD)):
        fields, detail = hand.locate("notepad")
    testcase.assertIsNotNone(fields, detail)
    return hand


def _bind(testcase, hand, dialog):
    sent = []

    def send_input(kind, value=None, target=None):
        sent.append((kind, value, target))
        return True, ""

    with mock.patch.object(gd.osal, "visible_windows",
                           return_value=[dict(DOCUMENT), dict(dialog)]), \
            mock.patch.object(gd.osal, "foreground_window",
                              return_value=dict(dialog)), \
            mock.patch.object(gd.osal, "send_input",
                              side_effect=send_input):
        ok, detail = hand.save_dialog_check()
    testcase.assertTrue(ok, detail)
    return sent


class RebindIdentityTests(unittest.TestCase):
    """Item 1: a re-bind must land on the bound window, or refuse."""

    def setUp(self):
        self.hand = _located_hand(self)
        _bind(self, self.hand, DIALOG_A)

    def _commit_against(self, dialog, controls=(SAVE_BUTTON,)):
        sent = []

        def send_input(kind, value=None, target=None):
            sent.append((kind, value, target))
            return True, ""

        with mock.patch.object(
                gd.osal, "visible_windows",
                return_value=[dict(DOCUMENT), dict(dialog)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(dialog)), \
                mock.patch.object(
                    gd.osal, "child_controls",
                    return_value=[dict(c) for c in controls]), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=send_input):
            outcome = self.hand.commit_save_dialog()
        return outcome, sent

    def test_a_rebind_to_a_twin_dialog_refuses_the_commit(self):
        (outcome, detail), sent = self._commit_against(DIALOG_B)
        self.assertIsNone(outcome)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(sent, [])  # zero input against the twin

    def test_a_rebind_to_the_same_dialog_still_commits(self):
        (outcome, detail), sent = self._commit_against(DIALOG_A)
        self.assertEqual(outcome, True, detail)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "click")

    def test_a_rebind_to_a_twin_dialog_refuses_the_enter_fallback(self):
        sent = []

        def send_input(kind, value=None, target=None):
            sent.append((kind, value, target))
            return True, ""

        with mock.patch.object(
                gd.osal, "visible_windows",
                return_value=[dict(DOCUMENT), dict(DIALOG_B)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG_B)), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=send_input):
            ok, detail = self.hand.commit_save_enter()
        self.assertFalse(ok)
        self.assertIn("not the dialog that was bound", detail)
        self.assertEqual(sent, [])


class WindowIsRectangleTests(unittest.TestCase):
    """Item 2: a missing rectangle never satisfies the identity join."""

    def test_identical_records_with_rectangles_match(self):
        self.assertTrue(gd.OsalGuiHand._window_is(
            dict(DIALOG_A), dict(DIALOG_A)))

    def test_a_missing_rectangle_on_either_side_refuses(self):
        bare = {k: v for k, v in DIALOG_A.items() if k != "rect"}
        self.assertFalse(gd.OsalGuiHand._window_is(
            bare, dict(DIALOG_A)))
        self.assertFalse(gd.OsalGuiHand._window_is(
            dict(DIALOG_A), bare))
        self.assertFalse(gd.OsalGuiHand._window_is(bare, dict(bare)))

    def test_a_malformed_rectangle_refuses(self):
        broken = dict(DIALOG_A, rect=[1, 2])
        self.assertFalse(gd.OsalGuiHand._window_is(
            broken, dict(DIALOG_A)))


class _OwnerWindowApi:
    def __init__(self, pid):
        self._pid = pid
        self.focused = []

    def find_exact_visible(self, title):
        return [101] if title == "Save As" else []

    def focus(self, hwnd, title):
        self.focused.append((hwnd, title))
        return True

    def foreground(self):
        return 101

    def title_of(self, hwnd):
        return "Save As"

    def process_id(self, hwnd):
        return self._pid


class _InputApi:
    def __init__(self):
        self.calls = []

    def dpi_scale(self, hwnd):
        return 1.0

    def client_to_screen(self, hwnd, x, y):
        return (x, y)

    def click(self, x, y):
        self.calls.append(("click", x, y))


class BoundedTargetOwnerTests(unittest.TestCase):
    """Item 3: an owner-declaring target aims only at its owner's window."""

    def _backend(self, pid):
        return osal.windows_input_backend(
            window_api=_OwnerWindowApi(pid), input_api=_InputApi(),
            full=True)

    def _target(self, **owner):
        target = {"schema": osal.BOUNDED_TARGET_SCHEMA,
                  "window": "Save As", "rect": [300, 400, 80, 24],
                  "space": "client-physical"}
        target.update(owner)
        return target

    def test_the_declared_owners_window_is_clicked(self):
        backend = self._backend(4242)
        with mock.patch.object(osal, "process_identity",
                               return_value=NOTEPAD["identity"]):
            ok, detail = backend("click", target=self._target(
                owner_pid=4242, owner_identity=NOTEPAD["identity"]))
        self.assertTrue(ok, detail)

    def test_another_processs_window_refuses_the_click(self):
        sender = _InputApi()
        backend = osal.windows_input_backend(
            window_api=_OwnerWindowApi(7777), input_api=sender,
            full=True)
        with mock.patch.object(osal, "process_identity",
                               return_value="windows:999"):
            ok, detail = backend("click", target=self._target(
                owner_pid=4242, owner_identity=NOTEPAD["identity"]))
        self.assertFalse(ok)
        self.assertIn("not the declared owner", detail)
        self.assertEqual(sender.calls, [])  # the click never fired

    def test_a_target_without_an_owner_is_unchanged(self):
        backend = self._backend(7777)
        ok, detail = backend("click", target=self._target())
        self.assertTrue(ok, detail)


class _ScriptedHand:
    """The runner's hand protocol, scripted at the save leg."""

    def __init__(self, root, *, commit_writes=None, enter_result=(True, "")):
        self.root = root
        self.calls = []
        self.commit_writes = commit_writes
        self.enter_result = enter_result
        self._frames = 0

    def focus_check(self):
        self.calls.append(("focus_check",))
        return True, ""

    def launch(self, app):
        self.calls.append(("launch", app))
        return {"app": app, "pid": 4242}, ""

    def locate(self, app):
        self.calls.append(("locate", app))
        return {"foreground_app": "Notepad.exe",
                "window_title": "Untitled - Notepad"}, ""

    def screenshot(self):
        self.calls.append(("screenshot",))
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
        return True, ""

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        if self.commit_writes is not None:
            path = [c[1] for c in self.calls if c[0] == "save_as"][-1]
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self.commit_writes)
        return True, ""

    def commit_save_enter(self):
        self.calls.append(("save_commit_enter",))
        return self.enter_result

    def verify_saved(self, path, expected_text=None):
        self.calls.append(("verify_saved", path))
        return gd.OsalGuiHand(sleep=lambda seconds: None).verify_saved(
            path, expected_text)

    def close_app(self):
        self.calls.append(("close_app",))
        return True, ""


def _plan(save_as):
    return gd.parse_gui_task({"app": "notepad", "text": "hello world",
                              "save_as": save_as, "close_app": False})


class EnterFallbackScopeTests(unittest.TestCase):
    """Item 4: the fallback fires only on non-persistence, and a
    refused fallback's own detail is the discharge detail."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "muse-battery-t3.txt")

    def test_a_content_mismatch_sends_no_enter_fallback(self):
        # The save committed -- to a file whose contents are not the
        # dispatch's text. The dialog is gone; Enter would land in
        # the document. Not-persisted, with no fallback sent.
        hand = _ScriptedHand(self._tmp.name,
                             commit_writes="not the typed text")
        record = gd.run_gui_task(_plan(self.path), hand=hand)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SAVE_NOT_PERSISTED)
        self.assertNotIn(("save_commit_enter",), hand.calls)
        self.assertIn("contents", record["detail"])

    def test_a_refused_fallback_names_its_refusal_in_the_detail(self):
        hand = _ScriptedHand(
            self._tmp.name,
            enter_result=(False, "the dialog could not be re-bound"))
        record = gd.run_gui_task(_plan(self.path), hand=hand)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SAVE_NOT_PERSISTED)
        self.assertIn("the Enter fallback was refused", record["detail"])
        self.assertIn("could not be re-bound", record["detail"])
        self.assertIn("no file exists", record["detail"])

    def test_an_absent_file_still_gets_the_fallback(self):
        hand = _ScriptedHand(self._tmp.name)
        record = gd.run_gui_task(_plan(self.path), hand=hand)
        self.assertIn(("save_commit_enter",), hand.calls)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SAVE_NOT_PERSISTED)


class SaveControlStateTests(unittest.TestCase):
    """Item 5: hidden, disabled, or unstated-state controls are not
    the Save candidate."""

    def setUp(self):
        self.hand = _located_hand(self)
        _bind(self, self.hand, DIALOG_A)

    def _commit(self, controls):
        sent = []

        def send_input(kind, value=None, target=None):
            sent.append((kind, value, target))
            return True, ""

        with mock.patch.object(
                gd.osal, "visible_windows",
                return_value=[dict(DOCUMENT), dict(DIALOG_A)]), \
                mock.patch.object(gd.osal, "foreground_window",
                                  return_value=dict(DIALOG_A)), \
                mock.patch.object(
                    gd.osal, "child_controls",
                    return_value=[dict(c) for c in controls]), \
                mock.patch.object(gd.osal, "send_input",
                                  side_effect=send_input):
            outcome, detail = self.hand.commit_save_dialog()
        return outcome, detail, sent

    def test_a_hidden_save_button_is_unavailable(self):
        outcome, detail, sent = self._commit(
            [dict(SAVE_BUTTON, visible=False)])
        self.assertIsNone(outcome)
        self.assertIn("no control of the save dialog", detail)
        self.assertEqual(sent, [])

    def test_a_disabled_save_button_is_unavailable(self):
        outcome, detail, sent = self._commit(
            [dict(SAVE_BUTTON, enabled=False)])
        self.assertIsNone(outcome)
        self.assertEqual(sent, [])

    def test_a_stateless_record_is_unavailable(self):
        stateless = {k: v for k, v in SAVE_BUTTON.items()
                     if k not in ("visible", "enabled")}
        outcome, detail, sent = self._commit([stateless])
        self.assertIsNone(outcome)
        self.assertEqual(sent, [])


class EnumerationIntegrityTests(unittest.TestCase):
    """Item 7: the shipped child_controls guards the enumeration's
    own success before it selects a parent from the census."""

    def test_child_controls_checks_the_enumwindows_return(self):
        import inspect
        source = inspect.getsource(osal.child_controls)
        self.assertIn("if not user32.EnumWindows(", source)


if __name__ == "__main__":
    unittest.main()
