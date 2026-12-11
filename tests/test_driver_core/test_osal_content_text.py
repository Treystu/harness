"""Content-text read cure (#995): a filename field's text is read by
window message, because the caption read cannot read it.

The T3 re-bind cure's second form evidences the bound dialog's
continuation by the filename field's text, read from the child
enumeration's records. The enumeration populated a control's title
with ``GetWindowTextW`` -- a read documented to come back empty for
another process's edit control, which is every control the driver
enumerates: on the laptop, WA's cell comparison read found the
field's text empty by that read and present by ``WM_GETTEXT`` sent
to the control. So the second form could never accept on this
host: every field read landed in the refusal the cure was built to
land in only for a dialog that does not carry the filename.

The cure is in :func:`driver_core.osal.child_controls`: a content
class's record title is populated by the message read
(``WM_GETTEXT`` via the timeout-bounded send), and every failure
shape of that read -- unanswered, empty, over-long, zero copied --
populates ``""``, no text, which the re-bind reads as evidencing
nothing, exactly as it read the caption read's empty return.

Follow-on (Dot's finding on the first cure head, upheld at
c.7469818337): the message read sized its copy from the reported
length, so a field that grew between the length report and the
copy yielded a saturated prefix the caller could not tell from
exact text. The copy is now sized from the fixed carried bound
and a copy that fills the bound reads as no text; the fake models
the disagreement (``copy_text``) and the completeness pins below
fail against the pre-cure read. The same follow-on spends the
message send only on a visible, enabled content control: a hidden
or disabled field's text can never be the dialog's live evidence,
and the send is the enumeration's only cross-process cost.

These tests are hermetic: a scripted fake user32 at the ctypes
edge, in the form the osal enumeration tests established -- no
desktop is touched. The end-to-end cell (the shipped route on the
laptop-grade flow) is WA's to run at the cured pin; the last test
class here is a boundary integration only -- the hand's re-bind
decision over the real enumeration's records -- and claims nothing
about the native read on the host.
"""

import ctypes
import os
import unittest
from ctypes import wintypes
from unittest import mock

from driver_core import gui_dispatch as gd
from driver_core import osal


WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E

PATH = "C:\\Users\\tester\\AppData\\Local\\Temp\\muse-battery-t3.txt"
OTHER = "C:\\Users\\tester\\Documents\\muse-other.txt"
EVIDENCE = {"pid": 4242,
            "image_path": "C:\\Program Files\\WindowsApps\\Notepad.exe",
            "image": "Notepad.exe",
            "command_line": "\"Notepad.exe\"",
            "identity": "windows:132223104000000000"}
DIALOG = {"title": "Save As", "window_class": "#32770",
          "rect": [50, 224, 768, 480], **EVIDENCE}
PARENT_HWND = 100


class _EntryPoint:
    """A fake user32 entry point: callable, with assignable
    argtypes/restype, as the shipped code sets them."""

    def __init__(self, fn):
        self._fn = fn

    def __call__(self, *args):
        return self._fn(*args)


class _FakeUser32:
    """A scripted desktop: one save dialog and its children.

    Captions model the cross-process shape the defect lives in:
    ``GetWindowTextLengthW`` reports the edit controls' text as
    zero-length, because the caption read does not carry a control's
    content across the process boundary. Content lives behind the
    window messages, per hwnd, in ``content``; the failure shapes
    are scripted per hwnd in the ``fail_*`` / ``zero_copy`` /
    ``length_override`` sets and maps. ``copy_text`` models a field
    whose text changes between the length report and the copy: the
    length message answers from ``content``, the copy serves
    ``copy_text`` -- the disagreement the follow-on cure pins.
    """

    def __init__(self):
        self.classes = {PARENT_HWND: "#32770",
                        201: "Edit", 202: "ComboBox", 203: "Button",
                        204: "Edit", 205: "Edit", 206: "Edit",
                        207: "Edit", 208: "Edit", 209: "Edit",
                        210: "Edit", 211: "Edit"}
        self.captions = {PARENT_HWND: "Save As", 203: "&Save"}
        self.content = {201: PATH, 202: PATH,
                        205: PATH, 206: PATH, 207: "",
                        208: OTHER, 209: "C:\\short.txt",
                        210: PATH, 211: PATH}
        self.copy_text = {208: OTHER + ".bak",
                          209: PATH + "A" * 40000}
        self.hidden = {210}
        self.disabled = {211}
        self.fail_length = {204}
        self.fail_gettext = set()
        self.zero_copy = {205}
        self.length_override = {206: 40000}
        self.message_calls = []
        self.caption_reads = []
        for name in ("EnumWindows", "EnumChildWindows",
                     "IsWindowVisible", "IsWindowEnabled",
                     "GetWindowTextLengthW", "GetWindowTextW",
                     "GetClassNameW", "GetWindowThreadProcessId",
                     "GetWindowRect", "ClientToScreen",
                     "SendMessageTimeoutW"):
            setattr(self, name, _EntryPoint(getattr(self, "_" + name)))

    # -- enumeration ------------------------------------------------
    def _EnumWindows(self, proc, _lparam):
        proc(PARENT_HWND, 0)
        return True

    def _EnumChildWindows(self, _parent, proc, _lparam):
        for hwnd in (201, 202, 203, 204, 205, 206, 207,
                     208, 209, 210, 211):
            proc(hwnd, 0)
        return True

    def _IsWindowVisible(self, hwnd):
        return hwnd not in self.hidden

    def _IsWindowEnabled(self, hwnd):
        return hwnd not in self.disabled

    # -- caption reads ------------------------------------------------
    def _GetWindowTextLengthW(self, hwnd):
        return len(self.captions.get(hwnd, ""))

    def _GetWindowTextW(self, hwnd, buffer, size):
        self.caption_reads.append(hwnd)
        buffer.value = self.captions.get(hwnd, "")[:size - 1]
        return len(buffer.value)

    def _GetClassNameW(self, hwnd, buffer, _size):
        buffer.value = self.classes[hwnd]
        return len(buffer.value)

    # -- identity reads -----------------------------------------------
    def _GetWindowThreadProcessId(self, _hwnd, pid_ref):
        pid = ctypes.cast(pid_ref, ctypes.POINTER(wintypes.DWORD))
        pid.contents.value = EVIDENCE["pid"]
        return 1

    def _GetWindowRect(self, hwnd, rect_ref):
        rect = ctypes.cast(rect_ref, ctypes.POINTER(wintypes.RECT))
        if hwnd == PARENT_HWND:
            rect.contents.left, rect.contents.top = 50, 224
            rect.contents.right, rect.contents.bottom = 818, 704
        else:
            rect.contents.left, rect.contents.top = 100 + hwnd, 300
            rect.contents.right, rect.contents.bottom = 200 + hwnd, 324
        return True

    def _ClientToScreen(self, _hwnd, point_ref):
        point = ctypes.cast(point_ref, ctypes.POINTER(wintypes.POINT))
        point.contents.x, point.contents.y = 50, 224
        return True

    # -- the message read ----------------------------------------------
    def _SendMessageTimeoutW(self, hwnd, msg, wparam, lparam,
                             flags, timeout, result_ref):
        self.message_calls.append(
            (hwnd, msg, flags, timeout))
        result = ctypes.cast(
            result_ref, ctypes.POINTER(ctypes.c_size_t))
        if msg == WM_GETTEXTLENGTH:
            if hwnd in self.fail_length:
                return 0
            result.contents.value = self.length_override.get(
                hwnd, len(self.content.get(hwnd, "")))
            return 1
        if msg == WM_GETTEXT:
            if hwnd in self.fail_gettext:
                return 0
            if hwnd in self.zero_copy:
                result.contents.value = 0
                return 1
            text = self.copy_text.get(
                hwnd, self.content.get(hwnd, ""))[:wparam - 1]
            written = (ctypes.c_wchar * wparam).from_address(lparam)
            written.value = text
            result.contents.value = len(text)
            return 1
        raise AssertionError(f"unscripted message {msg:#x}")


class _ChildControlsCase(unittest.TestCase):
    def _controls(self, user32):
        stack = []
        patches = (
            mock.patch.object(os, "name", "nt"),
            mock.patch.object(ctypes, "WinDLL",
                              lambda *a, **k: user32, create=True),
            mock.patch.object(
                ctypes, "WINFUNCTYPE",
                lambda *types: (lambda fn: fn), create=True),
            mock.patch.object(osal, "process_evidence",
                              return_value=dict(EVIDENCE)),
        )
        for patch in patches:
            stack.append(patch.__enter__())
        try:
            return osal.child_controls(dict(DIALOG))
        finally:
            for patch in reversed(patches):
                patch.__exit__(None, None, None)



class ContentTextPopulationTests(_ChildControlsCase):
    """The accepting shapes: a content control's record title is
    the text the control holds, read by window message."""

    def test_an_edit_fields_text_is_read_by_message(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        self.assertIsNotNone(controls)
        edit = [r for r in controls if r["window_class"] == "Edit"
                and r["title"] == PATH]
        self.assertEqual(len(edit), 1)
        sent = {(hwnd, msg) for hwnd, msg, _f, _t
                in user32.message_calls}
        self.assertIn((201, WM_GETTEXTLENGTH), sent)
        self.assertIn((201, WM_GETTEXT), sent)
        # The caption read never touches the field: its cross-process
        # answer is empty by contract, and the record no longer
        # depends on it.
        self.assertNotIn(201, user32.caption_reads)

    def test_a_combobox_fields_text_is_read_by_message(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        combo = [r for r in controls
                 if r["window_class"] == "ComboBox"]
        self.assertEqual(len(combo), 1)
        self.assertEqual(combo[0]["title"], PATH)

    def test_a_button_title_still_comes_from_the_caption_read(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        button = [r for r in controls
                  if r["window_class"] == "Button"]
        self.assertEqual(len(button), 1)
        self.assertEqual(button[0]["title"], "&Save")
        self.assertIn(203, user32.caption_reads)
        self.assertFalse([c for c in user32.message_calls
                          if c[0] == 203])


class ContentTextFailureTests(_ChildControlsCase):
    """The refusing shapes: every failure of the message read
    populates no text, so the field evidences nothing."""

    def test_an_unanswered_length_message_reads_as_no_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit204 = controls[3]  # children visit in scripted order
        self.assertEqual(edit204["window_class"], "Edit")
        self.assertEqual(edit204["title"], "")

    def test_an_unanswered_gettext_message_reads_as_no_text(self):
        user32 = _FakeUser32()
        user32.fail_gettext.add(201)
        controls = self._controls(user32)
        self.assertEqual(controls[0]["window_class"], "Edit")
        self.assertEqual(controls[0]["title"], "")

    def test_zero_characters_copied_reads_as_no_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit205 = controls[4]  # children visit in scripted order
        self.assertEqual(edit205["window_class"], "Edit")
        self.assertEqual(edit205["title"], "")

    def test_an_empty_field_reads_as_no_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit207 = controls[6]
        self.assertEqual(edit207["title"], "")
        # A zero reported length sends no WM_GETTEXT at all.
        self.assertFalse([c for c in user32.message_calls
                          if c[0] == 207 and c[1] == WM_GETTEXT])

    def test_an_overlong_report_reads_as_no_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit206 = controls[5]
        self.assertEqual(edit206["title"], "")
        self.assertFalse([c for c in user32.message_calls
                          if c[0] == 206 and c[1] == WM_GETTEXT])

    def test_the_message_read_is_timeout_bounded(self):
        user32 = _FakeUser32()
        self._controls(user32)
        self.assertTrue(user32.message_calls)
        for _hwnd, _msg, flags, timeout in user32.message_calls:
            self.assertEqual(flags, osal._CONTENT_TEXT_FLAGS)
            self.assertEqual(timeout, osal._CONTENT_TEXT_TIMEOUT_MS)


class ContentTextCompletenessTests(_ChildControlsCase):
    """The follow-on pins (Dot's finding on PR #1034, upheld at
    c.7469818337): the read must be demonstrably complete. The
    pre-cure read sized its copy buffer from the reported length,
    so a field that grew between the length report and the copy
    yielded a saturated prefix indistinguishable from exact text.
    The cured read copies into the fixed carried bound: a copy
    that ends short of the bound is the whole text, and a copy
    that fills the bound is saturated and reads as no text."""

    def test_a_field_that_grew_between_the_reads_yields_its_whole_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit208 = controls[7]  # children visit in scripted order
        self.assertEqual(edit208["window_class"], "Edit")
        # The length report named OTHER; by the copy the field held
        # more. The record carries the whole copy-time text, never
        # the reported-length prefix the pre-cure read returned.
        self.assertEqual(edit208["title"], OTHER + ".bak")

    def test_a_saturated_copy_reads_as_no_text(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit209 = controls[8]
        self.assertEqual(edit209["window_class"], "Edit")
        # The length report was short; the copy-time text overruns
        # the carried bound and fills the copy buffer exactly --
        # saturated, not demonstrably the whole text.
        self.assertEqual(edit209["title"], "")

    def test_a_hidden_content_field_is_not_read_by_message(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit210 = controls[9]
        self.assertEqual(edit210["window_class"], "Edit")
        self.assertEqual(edit210["visible"], False)
        self.assertEqual(edit210["title"], "")
        self.assertFalse([c for c in user32.message_calls
                          if c[0] == 210])

    def test_a_disabled_content_field_is_not_read_by_message(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        edit211 = controls[10]
        self.assertEqual(edit211["window_class"], "Edit")
        self.assertEqual(edit211["enabled"], False)
        self.assertEqual(edit211["title"], "")
        self.assertFalse([c for c in user32.message_calls
                          if c[0] == 211])


class RebindBoundaryIntegrationTests(_ChildControlsCase):
    """The hand's re-bind decision over the real enumeration's
    records: the shipped route, exercised at the osal boundary.
    This is a hermetic integration of the two shipped functions,
    not the live cell -- the native read on the host is WA's
    evidence to file, at the cured pin."""

    def _hand(self):
        hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        hand._typed_filename = PATH
        return hand

    def test_the_field_read_by_message_evidences_the_continuation(self):
        user32 = _FakeUser32()
        controls = self._controls(user32)
        with mock.patch.object(gd.osal, "child_controls",
                               return_value=controls):
            self.assertTrue(
                self._hand()._dialog_carries_typed_filename(
                    dict(DIALOG)))

    def test_the_field_unreadable_evidences_nothing(self):
        user32 = _FakeUser32()
        user32.fail_length.add(201)
        user32.content[202] = ""
        controls = self._controls(user32)
        with mock.patch.object(gd.osal, "child_controls",
                               return_value=controls):
            self.assertFalse(
                self._hand()._dialog_carries_typed_filename(
                    dict(DIALOG)))

    def test_a_field_that_grew_past_the_typed_path_evidences_nothing(self):
        user32 = _FakeUser32()
        # The only field that could evidence is 201, and between
        # the hand's typing and this read its text grew past the
        # typed path. The pre-cure read returned the typed-path
        # prefix and the hand accepted; the cured read returns the
        # whole grown text, which is not the typed path.
        user32.copy_text[201] = PATH + ".bak"
        user32.content[202] = ""
        controls = self._controls(user32)
        with mock.patch.object(gd.osal, "child_controls",
                               return_value=controls):
            self.assertFalse(
                self._hand()._dialog_carries_typed_filename(
                    dict(DIALOG)))


if __name__ == "__main__":
    unittest.main()
