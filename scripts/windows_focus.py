"""Restore one exact Windows foreground handle, and refuse while the driver is stopped.

Measured 2026-12-02 (focus-requests.jsonl): a watch-suite run at 20:28:55Z and
20:29:00Z took the foreground from the owner's ChatGPT typing and gave it to
FreeBuff (hwnd 223019798, granted=true). The caller was
``windows_freebuff_watch.py:1190 foreground_blocker`` - a probe that runs inside
tests - and nothing on the activation path asked whether the driver was stopped.
``control.json`` had recorded ``enabled=false`` since 19:50:39Z. A stopped driver
could therefore still move the owner's focus.

Two rules follow, both enforced here and in ``driver_core.activation``, the
one STOP authority every activation surface consults (this module, the native
Windows input backend in ``driver_core.osal``, and the Notepad proof's release
path):

* a foreground change is refused while the recorded control is stopped or
  paused, and while the test suite's isolation flag is set; and
* every request is recorded with its caller, pid and result, so the next switch
  is tied to a process rather than to whichever window ended up in front.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import time
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

from driver_core.activation import ISOLATION_ENV, activation_refusal

#: The suite sets this before any test runs (``tests/__init__.py``). It is read
#: in ``driver_core.activation`` rather than in each test so a test that forgets
#: its own seam cannot move the operator's focus.

def _trace_path():
    raw = os.environ.get("HARNESS_DRIVER_FOCUS_TRACE", "").strip()
    if raw:
        return Path(raw)
    if os.environ.get(ISOLATION_ENV, "").strip() == "1" and not os.environ.get(
            "HARNESS_DRIVER_WATCH_DIR", "").strip():
        # Tests must not append to the live focus record either.
        return Path(tempfile.gettempdir()) / "harness-test-focus" / "focus-requests.jsonl"
    watch = Path(os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
                 or (Path.home() / ".harness" / "driver-watch"))
    return watch / "focus-requests.jsonl"


def record_request(hwnd, granted, caller=None, *, reason=""):
    """Append one focus request with the caller and pid that asked for it."""
    try:
        if caller is None:
            import inspect
            caller = "unknown"
            here = Path(__file__).resolve()
            for frame in inspect.stack()[1:]:
                if Path(frame.filename).resolve() != here:
                    caller = f"{Path(frame.filename).name}:{frame.lineno} {frame.function}"
                    break
        record = {"at": datetime.now(timezone.utc).isoformat(),
                  "hwnd": int(hwnd or 0), "granted": bool(granted),
                  "pid": os.getpid(), "caller": str(caller),
                  "command": " ".join(str(part) for part in sys.argv[:3])}
        if reason:
            record["reason"] = str(reason)
        path = _trace_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except Exception:  # noqa: BLE001 - tracing never changes the outcome
        return


def activate_exact(hwnd, foreground, *, trace=True):
    """Take exactly ``hwnd``. Returns False - without touching the OS - when stopped."""
    refusal = activation_refusal()
    if refusal:
        if trace:
            record_request(hwnd, False, reason=refusal)
        return False
    if foreground() == hwnd:
        if trace:
            record_request(hwnd, True)
        return True
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.BringWindowToTop.argtypes = (wintypes.HWND,)
    user.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    user.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                 wintypes.UINT, wintypes.UINT, wintypes.UINT)
    user.SetForegroundWindow(hwnd)
    previous = foreground()
    if previous and previous != hwnd:
        user.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        caller = ctypes.windll.kernel32.GetCurrentThreadId()
        current = user.GetWindowThreadProcessId(previous, None)
        attached = caller != current and user.AttachThreadInput(caller, current, True)
        try:
            user.BringWindowToTop(hwnd)
            user.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user.AttachThreadInput(caller, current, False)
    deadline = time.monotonic() + 0.75
    while foreground() != hwnd and time.monotonic() < deadline:
        time.sleep(0.05)
    granted = foreground() == hwnd
    if trace:
        record_request(hwnd, granted)
    return granted
