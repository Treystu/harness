"""The one STOP authority for desktop activation.

Measured 2026-12-02: the watch suite moved the owner's foreground twice
(20:28:55Z, 20:29:00Z) while ``control.json`` said ``enabled=false`` since
19:50:39Z. A guard added in ``scripts/windows_focus.py`` then still left two
live paths open: the native Windows input backend's ``focus`` (``SetForegroundWindow``
in ``driver_core.osal``) and the Notepad proof's ``release_foreground``
(``ShowWindow(SW_MINIMIZE)``). "May this process move the foreground?" must have
one owner, not one per caller.

So the rule lives here, in the package both the scripts and ``driver_core`` can
import, and every activation surface asks it before touching the desktop:

* a record with ``enabled=false`` or ``paused=true`` refuses, naming who wrote
  it and when;
* a record that exists but cannot be read or parsed refuses (a STOP nobody can
  parse is still a STOP);
* the suite's isolation flag refuses regardless of the record, so a test that
  forgets its own seam cannot move the operator's focus;
* a **missing** record is the pre-stop state and permits activation: the ctl
  writes ``enabled=false`` on a stop, it never deletes the file.

``HARNESS_DRIVER_CONTROL_FILE`` may redirect the record explicitly (tests and a
host that keeps its state elsewhere); the canonical path stays the default.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

#: Read by every activation surface; set by ``tests/__init__.py`` before a test
#: module is imported, and by probes that must never take the desktop.
ISOLATION_ENV = "HARNESS_DRIVER_NO_DESKTOP_ACTIVATION"

#: The control record the ctl writes.
DEFAULT_CONTROL_PATH = Path.home() / ".harness" / "driver-watch" / "control.json"


def control_path():
    """The control record this process consults.

    The ctl resolves the record under ``HARNESS_DRIVER_WATCH_DIR``; if this
    function looked only at ``HARNESS_DRIVER_CONTROL_FILE`` and the home
    default, a watch-dir STOP would be read by the ctl and ignored by every
    activation surface (proved on 2026-12-02). One resolver, in the order the
    ctl itself uses: the watch dir's ``control.json``, then an explicit
    ``HARNESS_DRIVER_CONTROL_FILE``, then the home default.
    """
    watch = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    if watch:
        return Path(watch) / "control.json"
    raw = os.environ.get("HARNESS_DRIVER_CONTROL_FILE", "").strip()
    if raw:
        return Path(raw)
    return DEFAULT_CONTROL_PATH


def activation_refusal():
    """Why a foreground change must be refused now, or ``''`` when it may proceed."""
    if os.environ.get(ISOLATION_ENV, "").strip() == "1":
        return ("desktop activation is disabled for this process "
                f"({ISOLATION_ENV}=1); a test or probe may not move the owner's focus")
    path = control_path()
    try:
        control = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as error:
        return (f"the driver control record {path} is unreadable "
                f"({type(error).__name__}); no surface may change the foreground")
    if not isinstance(control, dict):
        return f"the driver control record {path} is not an object; no foreground change"
    if control.get("enabled") is False or control.get("paused") is True:
        by = control.get("updated_by") or "unknown"
        at = control.get("updated_at") or "unknown"
        return (f"the driver is stopped or paused (updated_by={by} at {at}); no surface "
                "may change the foreground while STOP is in force")
    return ""
