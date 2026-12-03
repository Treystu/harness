"""One authority for the driver STOP: an owner stop outranks operator paths.

Measured 2026-12-02: the driver was enabled from the CLI at 19:49:24Z and stopped
74 seconds later by ``control.json`` written with ``updated_by="owner-stop-via-
codex"``. Both writers were "the operator" to the code, so a later ``start`` could
have overridden an owner stop with no evidence that the owner authorized it. The
record now carries its authority, and every start path asks this module first:

* ``owner`` - the stop came from the owner (GUI stop, or any writer whose
  ``updated_by`` begins with ``owner``); only an explicit owner authorization may
  start past it;
* ``operator`` - an ordinary operator stop; a start may proceed;
* ``unknown`` - no control is readable; a start is refused by the caller.
"""
from __future__ import annotations

OWNER_PREFIX = "owner"
STOP_AUTHORITY_FIELD = "stop_authority"


def _by(control):
    return str((control or {}).get("updated_by") or "").strip().lower()


def stop_authority(control):
    """``'owner'``, ``'operator'`` or ``'unknown'`` for the recorded control."""
    if not isinstance(control, dict):
        return "unknown"
    if control.get(STOP_AUTHORITY_FIELD) == OWNER_PREFIX:
        return "owner"
    by = _by(control)
    if by.startswith(OWNER_PREFIX):
        return "owner"
    if control.get("enabled") is False and control.get("stop_kind") == OWNER_PREFIX:
        return "owner"
    return "operator"


def start_refusal(control, *, owner_authorized=False):
    """The reason a start must be refused, or ``''`` when it may proceed."""
    if owner_authorized:
        return ""
    if stop_authority(control) != "owner":
        return ""
    by = str((control or {}).get("updated_by") or "unknown")
    at = str((control or {}).get("updated_at") or "unknown")
    return (f"an owner STOP is recorded (updated_by={by} at {at}); the owner must "
            "authorize the resume (--owner) - no operator path may start the driver "
            "past it")


def record_stop(control, *, by):
    """Stamp ``control`` with the authority of this stop, and return it."""
    control = dict(control or {})
    control["enabled"] = False
    control["paused"] = False
    control[STOP_AUTHORITY_FIELD] = "owner" if str(by or "").lower().startswith(OWNER_PREFIX) else "operator"
    return control


def record_start(control, *, by, owner_authorized=False):
    """Stamp a start: only an owner-authorized start clears an owner stop.

    A start ends the stop, so the recorded authority returns to ``operator``; the
    owner authorization is kept as history (``owner_resumed_by``), not as a
    standing flag that would outlive the stop it described.
    """
    control = dict(control or {})
    control["enabled"] = True
    control["paused"] = False
    control[STOP_AUTHORITY_FIELD] = "operator"
    if owner_authorized:
        control["owner_resumed_by"] = str(by or "owner")
    return control
