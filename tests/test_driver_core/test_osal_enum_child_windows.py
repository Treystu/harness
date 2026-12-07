"""EnumChildWindows cure (#995): a failed enumeration is not an empty one.

``driver_core.osal``'s module-level window reads discarded two
enumeration results, so a FAILED enumeration was indistinguishable
from a successful one:

* ``child_controls`` discarded ``EnumChildWindows``' BOOL -- a failed
  child enumeration returned the partial (or empty) controls list,
  wearing the meaning of the evidenced "this window has no child
  controls" an empty list carries;
* ``visible_windows`` discarded ``EnumWindows``' BOOL -- a failed
  top-level enumeration returned a partial census of the desktop,
  and a window the census never reached read as "not there".

The cure checks both BOOLs (and reads the Win32 error at the failure
moment, before any later call can overwrite it): a failure is the
reads' declared unevidenced answer, ``None`` -- never a partial or
empty list. The success path is byte-for-byte what it was, including
a genuinely empty result.

Everything runs against a scripted fake user32 at the ctypes edge
(the #481 pattern). No desktop is touched.
"""
import ctypes
import os
import unittest
from ctypes import wintypes
from unittest import mock

from driver_core import gui_dispatch as gd
from driver_core import osal

PID = 4242
EVIDENCE = {
    "pid": PID,
    "image_path": "C:\\Apps\\Notepad.exe",
    "image": "Notepad.exe",
    "command_line": "\"Notepad.exe\" notes.txt",
    "identity": "windows:132111111111111111",
}
PARENT_HWND = 10
PARENT = {"title": "Save As", "window_class": "#32770", "pid": PID,
          "identity": EVIDENCE["identity"], "rect": [10, 20, 300, 200]}


class _Callable:
    """A fake user32 entry point: callable, and tolerant of the
    argtypes/restype assignments the reads perform while binding."""

    def __init__(self, impl):
        self._impl = impl

    def __call__(self, *args):
        return self._impl(*args)


class FakeUser32:
    """A scripted user32 for the module-level window reads.

    ``enum_windows_result`` / ``enum_children_result`` script the
    BOOL each enumeration returns; the callback still visits every
    scripted window first, so a failure carries a partial census --
    exactly the shape the cure must not surface. Every entry point
    (and the fake last-error accessors) appends to one shared order
    log, so a test can pin where the error read sits relative to
    the enumeration call.
    """

    def __init__(self, order):
        self.order = order
        self.windows = {}   # hwnd -> {title, class, pid, rect, visible}
        self.children = {}  # parent hwnd -> [child hwnd, ...]
        self.controls = {}  # hwnd -> {title, class, rect, visible, enabled}
        self.enum_windows_result = True
        self.enum_children_result = True
        self.origin = (10, 20)  # ClientToScreen of a parent's (0, 0)
        for name in ("EnumWindows", "EnumChildWindows", "IsWindowVisible",
                     "IsWindowEnabled", "GetWindowTextLengthW",
                     "GetWindowTextW", "GetClassNameW",
                     "GetWindowThreadProcessId", "GetWindowRect",
                     "ClientToScreen"):
            setattr(self, name, _Callable(getattr(self, "_do_" + name)))

    def _info(self, hwnd):
        return self.windows.get(hwnd) or self.controls.get(hwnd) or {}

    def _do_EnumWindows(self, proc, _lparam):
        self.order.append("EnumWindows:enter")
        for hwnd in sorted(self.windows):
            if not proc(hwnd, 0):
                self.order.append("EnumWindows:exit")
                return False
        self.order.append("EnumWindows:exit")
        return self.enum_windows_result

    def _do_EnumChildWindows(self, parent, proc, _lparam):
        self.order.append("EnumChildWindows:enter")
        for hwnd in self.children.get(parent, []):
            if not proc(hwnd, 0):
                self.order.append("EnumChildWindows:exit")
                return False
        self.order.append("EnumChildWindows:exit")
        return self.enum_children_result

    def _do_IsWindowVisible(self, hwnd):
        self.order.append("IsWindowVisible")
        return self._info(hwnd).get("visible", True)

    def _do_IsWindowEnabled(self, hwnd):
        self.order.append("IsWindowEnabled")
        return self._info(hwnd).get("enabled", True)

    def _do_GetWindowTextLengthW(self, hwnd):
        self.order.append("GetWindowTextLengthW")
        return len(self._info(hwnd).get("title", ""))

    def _do_GetWindowTextW(self, hwnd, buffer, size):
        self.order.append("GetWindowTextW")
        buffer.value = self._info(hwnd).get("title", "")[: size - 1]
        return len(buffer.value)

    def _do_GetClassNameW(self, hwnd, buffer, size):
        self.order.append("GetClassNameW")
        buffer.value = self._info(hwnd).get("class", "")[: size - 1]
        return len(buffer.value)

    def _do_GetWindowThreadProcessId(self, hwnd, pid_ref):
        self.order.append("GetWindowThreadProcessId")
        cast = ctypes.cast(pid_ref, ctypes.POINTER(wintypes.DWORD))
        cast.contents.value = self._info(hwnd).get("pid", 0)
        return 1

    def _do_GetWindowRect(self, hwnd, rect_ref):
        self.order.append("GetWindowRect")
        info = self._info(hwnd)
        if "rect" not in info:
            return False
        rect = ctypes.cast(rect_ref, ctypes.POINTER(wintypes.RECT)).contents
        x, y, width, height = info["rect"]
        rect.left, rect.top = x, y
        rect.right, rect.bottom = x + width, y + height
        return True

    def _do_ClientToScreen(self, _hwnd, point_ref):
        self.order.append("ClientToScreen")
        point = ctypes.cast(point_ref, ctypes.POINTER(wintypes.POINT)).contents
        point.x, point.y = self.origin
        return True


class _WindowsReadCase(unittest.TestCase):
    """Drive one module-level read against the fake user32."""

    def run_read(self, user32, order, read, *args):
        last_error = {"value": 0}

        def set_last_error(code):
            order.append("set_last_error")
            last_error["value"] = code

        def get_last_error():
            order.append("get_last_error")
            return last_error["value"]

        def fake_windll(_name, **_kwargs):
            return user32

        def fake_winfunctype(*_args):
            return lambda proc: proc

        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(ctypes, "WinDLL", fake_windll,
                                  create=True), \
                mock.patch.object(ctypes, "WINFUNCTYPE",
                                  fake_winfunctype, create=True), \
                mock.patch.object(ctypes, "set_last_error",
                                  set_last_error, create=True), \
                mock.patch.object(ctypes, "get_last_error",
                                  get_last_error, create=True), \
                mock.patch.object(osal, "process_evidence",
                                  return_value=dict(EVIDENCE)):
            return read(*args)

    def two_window_user32(self, order):
        user32 = FakeUser32(order)
        user32.windows = {
            10: {"title": "Save As", "class": "#32770", "pid": PID,
                 "rect": [10, 20, 300, 200], "visible": True},
            11: {"title": "Untitled - Notepad", "class": "Notepad",
                 "pid": PID, "rect": [0, 0, 800, 600], "visible": True},
        }
        return user32

    def dialog_user32(self, order):
        user32 = self.two_window_user32(order)
        user32.children = {PARENT_HWND: [20, 21]}
        user32.controls = {
            20: {"title": "&Save", "class": "Button",
                 "rect": [30, 60, 80, 25], "visible": True,
                 "enabled": True},
            21: {"title": "Cancel", "class": "Button",
                 "rect": [120, 60, 80, 25], "visible": True,
                 "enabled": True},
        }
        return user32


class VisibleWindowsFailureTests(_WindowsReadCase):
    def test_a_failed_enumeration_is_none_not_the_partial_census(self):
        order = []
        user32 = self.two_window_user32(order)
        user32.enum_windows_result = False
        result = self.run_read(user32, order, osal.visible_windows)
        # Both windows were visited and recorded before the failure;
        # the partial census must not surface as the desktop.
        self.assertIsNone(result)

    def test_the_error_is_read_at_the_failure_moment(self):
        order = []
        user32 = self.two_window_user32(order)
        user32.enum_windows_result = False
        self.run_read(user32, order, osal.visible_windows)
        # The error slot is cleared immediately before the call, and
        # the error is read immediately after it fails -- before the
        # read returns and before any other user32 call could
        # overwrite it.
        enter = order.index("EnumWindows:enter")
        self.assertEqual(order[enter - 1], "set_last_error")
        self.assertEqual(order[-2:], ["EnumWindows:exit", "get_last_error"])

    def test_a_successful_enumeration_with_no_windows_is_empty(self):
        order = []
        user32 = FakeUser32(order)
        result = self.run_read(user32, order, osal.visible_windows)
        self.assertEqual(result, [])
        self.assertIsNotNone(result)

    def test_a_successful_enumeration_returns_the_records_unchanged(self):
        order = []
        user32 = self.two_window_user32(order)
        result = self.run_read(user32, order, osal.visible_windows)
        self.assertEqual(result, [
            {"title": "Save As", "window_class": "#32770", "pid": PID,
             "rect": [10, 20, 300, 200], "image": "Notepad.exe",
             "image_path": "C:\\Apps\\Notepad.exe",
             "command_line": "\"Notepad.exe\" notes.txt",
             "identity": EVIDENCE["identity"]},
            {"title": "Untitled - Notepad", "window_class": "Notepad",
             "pid": PID, "rect": [0, 0, 800, 600], "image": "Notepad.exe",
             "image_path": "C:\\Apps\\Notepad.exe",
             "command_line": "\"Notepad.exe\" notes.txt",
             "identity": EVIDENCE["identity"]},
        ])
        self.assertNotIn("get_last_error", order)


class ChildControlsFailureTests(_WindowsReadCase):
    def bound(self):
        return dict(PARENT)

    def test_a_failed_child_enumeration_is_none_not_partial_controls(self):
        order = []
        user32 = self.dialog_user32(order)
        user32.enum_children_result = False
        result = self.run_read(user32, order, osal.child_controls,
                               self.bound())
        # Both children were visited and recorded before the
        # failure; the partial list must not surface.
        self.assertIsNone(result)

    def test_the_error_is_read_at_the_failure_moment(self):
        order = []
        user32 = self.dialog_user32(order)
        user32.enum_children_result = False
        self.run_read(user32, order, osal.child_controls, self.bound())
        enter = order.index("EnumChildWindows:enter")
        self.assertEqual(order[enter - 1], "set_last_error")
        self.assertEqual(order[-2:],
                         ["EnumChildWindows:exit", "get_last_error"])

    def test_a_failed_parent_census_is_none(self):
        order = []
        user32 = self.dialog_user32(order)
        user32.enum_windows_result = False
        result = self.run_read(user32, order, osal.child_controls,
                               self.bound())
        self.assertIsNone(result)

    def test_a_successful_enumeration_with_no_children_is_empty(self):
        order = []
        user32 = self.two_window_user32(order)
        result = self.run_read(user32, order, osal.child_controls,
                               self.bound())
        self.assertEqual(result, [])
        self.assertIsNotNone(result)

    def test_a_successful_enumeration_returns_the_controls_unchanged(self):
        order = []
        user32 = self.dialog_user32(order)
        result = self.run_read(user32, order, osal.child_controls,
                               self.bound())
        self.assertEqual(result, [
            {"title": "&Save", "window_class": "Button", "visible": True,
             "enabled": True, "rect": [20, 40, 80, 25],
             "owner_title": "Save As", "owner_window_class": "#32770",
             "pid": PID, "image": "Notepad.exe",
             "image_path": "C:\\Apps\\Notepad.exe",
             "command_line": "\"Notepad.exe\" notes.txt",
             "identity": EVIDENCE["identity"]},
            {"title": "Cancel", "window_class": "Button", "visible": True,
             "enabled": True, "rect": [110, 40, 80, 25],
             "owner_title": "Save As", "owner_window_class": "#32770",
             "pid": PID, "image": "Notepad.exe",
             "image_path": "C:\\Apps\\Notepad.exe",
             "command_line": "\"Notepad.exe\" notes.txt",
             "identity": EVIDENCE["identity"]},
        ])
        self.assertNotIn("get_last_error", order)


class CallerRefusalTests(unittest.TestCase):
    """The gui_dispatch consumers of the two reads: an unevidenced
    enumeration (``None`` -- the failure outcome the cure surfaces)
    degrades each evidence-reading caller to its refusal path."""

    def test_an_unenumerable_desktop_refuses_the_dialog_locate(self):
        hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        with mock.patch.object(gd.osal, "visible_windows",
                               return_value=None):
            dialog, detail = hand._locate_save_dialog(
                {"pid": PID, "identity": EVIDENCE["identity"]})
        self.assertIsNone(dialog)
        self.assertIn("cannot enumerate windows", detail)


class SourceShapeTests(unittest.TestCase):
    """The construction pins, in the hardening item 7 form: both
    enumeration BOOLs are checked in the shipped source."""

    def test_visible_windows_checks_the_enumwindows_return(self):
        import inspect
        source = inspect.getsource(osal.visible_windows)
        self.assertIn("if not user32.EnumWindows(", source)

    def test_child_controls_checks_the_enumchildwindows_return(self):
        import inspect
        source = inspect.getsource(osal.child_controls)
        self.assertIn("if not user32.EnumChildWindows(", source)


if __name__ == "__main__":
    unittest.main()
