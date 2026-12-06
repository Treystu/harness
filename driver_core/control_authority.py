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

from uuid import uuid4

OWNER_PREFIX = "owner"
STOP_AUTHORITY_FIELD = "stop_authority"


def _by(control):
    return str((control or {}).get("updated_by") or "").strip().lower()


def stop_authority(control):
    """``'owner'``, ``'operator'`` or ``'unknown'`` for the recorded control."""
    if not isinstance(control, dict):
        return "unknown"
    explicit = control.get(STOP_AUTHORITY_FIELD)
    if explicit in ("owner", "operator"):
        return explicit
    by = _by(control)
    if by.startswith(OWNER_PREFIX):
        return "owner"
    if control.get("enabled") is False and control.get("stop_kind") == OWNER_PREFIX:
        return "owner"
    return "operator"


def stop_generation(control):
    """Identify the current hold, including records written before generations.

    An enabled record normally has no hold to identify. The exception is D1: an
    ordinary write that flips ``enabled`` on an owner hold leaves the authority
    reading ``owner`` while the hold identity disappeared, so an owner-authorized
    resume could not name the generation it ended. When the authority is owner,
    the stored generation is still that hold and is returned even if ``enabled``
    was flipped; for an operator record an enabled flag still means no hold.
    """
    if not isinstance(control, dict):
        return None
    if control.get("enabled") is True and stop_authority(control) != "owner":
        return None
    return control.get("stop_generation") or (
        stop_authority(control), control.get("updated_at"), control.get("updated_by"),
        control.get("owner_stop_comment"))


def start_refusal(control, *, owner_authorized=False):
    """The reason a start must be refused, or ``''`` when it may proceed.

    D2: an unreadable record must fail closed here, not only in the caller. For
    ``None`` or a non-dict the authority reads ``unknown``, and returning no
    refusal told every caller that a start could proceed on a record nobody could
    read. An empty dict is a readable record with no stop, so it still proceeds.
    """
    if owner_authorized:
        return ""
    if not isinstance(control, dict):
        return ("the control record is unreadable; a start is refused until it can "
                "be read (fail closed)")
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
    control["stop_generation"] = uuid4().hex
    control[STOP_AUTHORITY_FIELD] = (
        "owner" if stop_authority(control) == "owner"
        or str(by or "").lower().startswith(OWNER_PREFIX) else "operator")
    return control


def record_start(control, *, by, owner_authorized=False):
    """Stamp a start: only an owner-authorized start clears an owner stop.

    A start ends the stop, so the recorded authority returns to ``operator``; the
    owner authorization is kept as history (``owner_resumed_by``), not as a
    standing flag that would outlive the stop it described.
    """
    control = dict(control or {})
    generation = stop_generation(control)
    control["enabled"] = True
    control["paused"] = False
    control[STOP_AUTHORITY_FIELD] = "operator"
    if owner_authorized:
        control["owner_resumed_by"] = str(by or "owner")
        control["owner_resumed_stop_generation"] = generation
        if control.get("owner_stop_comment") is not None:
            control["owner_resumed_stop_comment"] = control["owner_stop_comment"]
    return control
