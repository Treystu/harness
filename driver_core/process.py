"""One pid-liveness probe, owned by driver_core.

Measured 2026-12-02: tick pid 30536 died mid-tick while ``status.json`` still read
``state=running_tick, exit_code=null``, so a dead driver read healthy. Three
surfaces then grew three probes (the ctl, the watcher, Lane 1's #963). This module
owns the probe; the harness boundary (``harness/osal.py``) and the ctl delegate to
it.

A pid can be reused, so this answers "is this pid alive now", not "is the recorded
process still the one that wrote the record". Callers that need the stronger claim
compare process creation time or the recorded start, not this alone.
"""
from __future__ import annotations

import os
import time


def pid_alive(pid) -> bool:
    """True when ``pid`` names a live process."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":  # noqa: PLR1714 - the OS probe belongs here, by design
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        # PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE.
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # alive, owned by another user
    except OSError:
        return False
    return True


def terminate(pid, timeout=3.0) -> bool:
    """Stop ``pid`` and its children; return True once it is gone.

    The ctl's stop path uses this on a recorded tick that is still alive, because
    STOPPED is a claim about the child and a task state alone cannot make it: the
    tick that started at 19:49:29Z was still holding its lock when the owner
    stopped the driver at 19:50:39Z. Callers must confirm the pid is the recorded
    child (a reused pid is not ours); this function never signals this process.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if not pid_alive(pid):
        return True
    if os.name == "nt":  # noqa: PLR1714 - the OS boundary belongs here, by design
        import subprocess
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        except OSError:
            return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)
