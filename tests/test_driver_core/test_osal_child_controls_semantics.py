"""Child-enumeration semantics (#995): the return of
``EnumChildWindows`` is not a failure signal this read consumes.

PR #1030's head read that BOOL as a success flag and returned
``None`` when it came back false, so a documented enumeration
outcome was converted into an unevidenced read and the empty-list
fact was lost. The gate holds that head (#995 c.7475915890) and
names the narrowed claim: the BOOL reliance removed, the documented
empty-list semantics restored, and the docstring corrected to state
what the read can and cannot evidence.

The contract pinned here:

- a parent with no child windows reads ``[]``, never ``None``;
- a false return from ``EnumChildWindows`` does not erase the
  children the callback produced;
- a true return with nothing enumerated is also ``[]`` -- the
  return is not consulted either way;
- ``None`` stays reserved for a window that cannot be evidenced.

A childless window and a refused enumeration are indistinguishable
through this read, which is exactly what the narrowed claim says:
the empty list evidences that nothing was enumerated, not that the
parent has no child controls.

These tests are hermetic: a scripted fake user32 at the ctypes
edge, in the form the osal enumeration tests established -- no
desktop is touched, and nothing here claims what the native call
does on the host.
"""

import contextlib
import ctypes
import os
import unittest
from ctypes import wintypes
from unittest import mock

from driver_core import osal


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
    """A scripted desktop: one save dialog and a chosen child set.

    ``children`` is the tuple of child hwnds the enumeration visits;
    ``enumeration_returns`` is what ``EnumChildWindows`` reports
    after visiting them. The two are deliberately independent: the
    point of the cure is that the records the callback produced are
    the read's answer, whatever the return says.
    """

    def __init__(self, children=(), enumeration_returns=True,
                 enumeration_fails=False):
        self.classes = {PARENT_HWND: "#32770"}
        self.captions = {PARENT_HWND: "Save As"}
        self.children = tuple(children)
        for hwnd in self.children:
            self.classes[hwnd] = "Button"
            self.captions[hwnd] = "&Save"
        self.enumeration_returns = enumeration_returns
        self.enumeration_fails = enumeration_fails
        self.child_enumeration_calls = 0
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
        return not self.enumeration_fails

    def _EnumChildWindows(self, _parent, proc, _lparam):
        self.child_enumeration_calls += 1
        for hwnd in self.children:
            proc(hwnd, 0)
        return self.enumeration_returns

    def _IsWindowVisible(self, _hwnd):
        return True

    def _IsWindowEnabled(self, _hwnd):
        return True

    # -- caption reads ----------------------------------------------
    def _GetWindowTextLengthW(self, hwnd):
        return len(self.captions.get(hwnd, ""))

    def _GetWindowTextW(self, hwnd, buffer, size):
        buffer.value = self.captions.get(hwnd, "")[:size - 1]
        return len(buffer.value)

    def _GetClassNameW(self, hwnd, buffer, _size):
        buffer.value = self.classes[hwnd]
        return len(buffer.value)

    # -- identity reads ---------------------------------------------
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

    def _SendMessageTimeoutW(self, _hwnd, msg, *_args):
        raise AssertionError(f"no content class is scripted ({msg:#x})")


class _ChildControlsCase(unittest.TestCase):
    @contextlib.contextmanager
    def _windows_path(self, user32):
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(ctypes, "WinDLL",
                                  lambda *a, **k: user32, create=True), \
                mock.patch.object(ctypes, "WINFUNCTYPE",
                                  lambda *types: (lambda fn: fn),
                                  create=True), \
                mock.patch.object(osal, "process_evidence",
                                  return_value=dict(EVIDENCE)):
            yield

    def _run(self, user32, value):
        with self._windows_path(user32):
            return osal.child_controls(value)

    def _visible(self, user32):
        with self._windows_path(user32):
            return osal.visible_windows()

    def _controls(self, user32, window=None):
        return self._run(user32, dict(window or DIALOG))


class ChildlessParentTests(_ChildControlsCase):
    """A documented empty enumeration stays an empty list."""

    def test_a_parent_with_no_children_reads_as_an_empty_list(self):
        user32 = _FakeUser32(children=())
        controls = self._controls(user32)
        self.assertEqual(user32.child_enumeration_calls, 1)
        self.assertEqual(controls, [])
        self.assertIsNotNone(controls)

    def test_a_true_return_with_nothing_enumerated_is_still_empty(self):
        user32 = _FakeUser32(children=(), enumeration_returns=True)
        self.assertEqual(self._controls(user32), [])

    def test_a_false_return_with_nothing_enumerated_is_also_empty(self):
        # The return is not consulted, so its value changes nothing
        # about what was enumerated.
        user32 = _FakeUser32(children=(), enumeration_returns=False)
        self.assertEqual(self._controls(user32), [])


class BoolIsNotAFailureSignalTests(_ChildControlsCase):
    """Children the callback produced survive a false return."""

    def test_a_false_return_does_not_erase_enumerated_children(self):
        user32 = _FakeUser32(children=(201, 202), enumeration_returns=False)
        controls = self._controls(user32)
        self.assertIsNotNone(controls)
        self.assertEqual(len(controls), 2)
        self.assertEqual([r["window_class"] for r in controls],
                         ["Button", "Button"])
        self.assertEqual([r["title"] for r in controls], ["&Save", "&Save"])

    def test_a_true_return_yields_the_same_children(self):
        user32 = _FakeUser32(children=(201, 202), enumeration_returns=True)
        controls = self._controls(user32)
        self.assertEqual(len(controls), 2)


class NoneStaysReservedTests(_ChildControlsCase):
    """``None`` still means the window could not be evidenced."""

    def test_an_unprovable_parent_is_none_not_an_empty_list(self):
        stranger = {"title": "Save As", "window_class": "#32770",
                    "rect": [0, 0, 1, 1], **EVIDENCE}
        controls = self._controls(_FakeUser32(children=(201,)),
                                  window=stranger)
        self.assertIsNone(controls)

    def test_a_window_that_is_not_a_record_is_none(self):
        self.assertIsNone(self._run(_FakeUser32(), "not a record"))


class _AbsentLastErrorApi:
    """``ctypes`` as a POSIX runner has it: no Win32 last-error pair.

    CircleCI's POSIX runners reach the Windows path through a
    scripted ``user32``, so the enumeration above runs there against a
    ``ctypes`` that never carried ``set_last_error`` or
    ``get_last_error``. Removing the attributes for the duration of
    one call reproduces that shape on any host; the originals are put
    back afterwards.
    """

    _NAMES = ("set_last_error", "get_last_error")

    def __enter__(self):
        self._saved = {}
        for name in self._NAMES:
            if name in ctypes.__dict__:
                self._saved[name] = ctypes.__dict__[name]
                delattr(ctypes, name)
        return self

    def __exit__(self, *_exc):
        for name, value in self._saved.items():
            setattr(ctypes, name, value)
        return False


class LastErrorWithoutTheWindowsApiTests(_ChildControlsCase):
    """The enumeration paths stay inert where the API does not exist.

    A ``ctypes`` without the Win32 last-error pair must not turn a
    scripted enumeration into an ``AttributeError``: the clear is a
    no-op and the read is the unevidenced ``None``, so each read keeps
    the contract it declares -- records on a completed enumeration, an
    empty list for a parent with no children, ``None`` for a failed
    one.
    """

    def test_child_controls_does_not_raise_where_the_api_is_absent(self):
        user32 = _FakeUser32(children=(201, 202))
        with _AbsentLastErrorApi():
            controls = self._controls(user32)
        self.assertEqual([r["title"] for r in controls], ["&Save", "&Save"])

    def test_a_childless_parent_is_still_an_empty_list_there(self):
        user32 = _FakeUser32(children=())
        with _AbsentLastErrorApi():
            controls = self._controls(user32)
        self.assertEqual(controls, [])

    def test_a_failed_enumeration_is_none_there(self):
        user32 = _FakeUser32(children=(201,), enumeration_fails=True)
        with _AbsentLastErrorApi():
            controls = self._controls(user32)
        self.assertIsNone(controls)

    def test_visible_windows_does_not_raise_where_the_api_is_absent(self):
        user32 = _FakeUser32(children=())
        with _AbsentLastErrorApi():
            windows = self._visible(user32)
        self.assertEqual([w["title"] for w in windows], ["Save As"])

    def test_visible_windows_reads_none_for_a_failed_enumeration_there(self):
        user32 = _FakeUser32(children=(), enumeration_fails=True)
        with _AbsentLastErrorApi():
            windows = self._visible(user32)
        self.assertIsNone(windows)


class LastErrorWithTheWindowsApiTests(_ChildControlsCase):
    """Where the pair exists, the error is still cleared and then read."""

    def test_the_error_is_cleared_before_and_read_on_a_failed_enumeration(self):
        calls = []
        with mock.patch.object(ctypes, "set_last_error",
                               lambda value: calls.append(("set", value)),
                               create=True), \
                mock.patch.object(ctypes, "get_last_error",
                                  lambda: calls.append(("get", None)) or 5,
                                  create=True):
            user32 = _FakeUser32(children=(), enumeration_fails=True)
            self.assertIsNone(self._controls(user32))
        self.assertEqual(calls, [("set", 0), ("get", None)])


if __name__ == "__main__":
    unittest.main()
