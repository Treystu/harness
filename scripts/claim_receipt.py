"""Item 13: a claim receipt proves the pin the claim was taken on.

Measured 2026-12-02 (#844 c.7342908223, duty ``dyn-7270029324-f90f01e9``): the
claim receipt was ``{"dispatch", "thread", "sha256", "at"}`` - no pin at all -
so a claim that executed on the right pin could not be shown to have done so.
The CLEAN predicate ("claimed with its receipt stamping the live pin") failed on
its face, and only an operator reading ``status.json`` could tell which bytes ran.

Two causes, both closed here:

* the receipt never carried the pin, and
* in the standing path the receipt was written *before*
  ``refresh_runtime_pin(force=True)`` adopted a newly installed home, so adoption
  could change the executing pin underneath a receipt that never named one.

A receipt now carries the pin read from the executing home (``read_pin`` plus
``verify`` of that home's own bytes), evidence and the runner's independent
verification use the same record, and every consumer refuses by name instead of
accepting an unprovable claim.
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from . import driver_runtime_home

#: The receipt carries no pin, or is not a receipt at all.
UNSTAMPED = "claim-receipt-unstamped"
#: The receipt names a pin, but neither side can prove a readable pinned home.
PIN_UNKNOWN = "claim-receipt-pin-unknown"
#: The receipt's pin is not the pin that is executing now.
PIN_MISMATCH = "claim-receipt-pin-mismatch"

#: A sha is compared on its short form: the ledger records 12 characters and the
#: pin may carry the full 40, and both name the same commit.
PREFIX_LENGTH = 12


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def pin_of(home: Path | str) -> dict[str, Any]:
    """The pin the executing home carries, verified against its own bytes.

    ``verified`` is True only when ``verify`` walked the home and found exactly
    the pinned manifest. An unreadable home or unreadable pin is reported as an
    unverified record with its reason - never as an empty-but-valid stamp.
    """
    home = Path(home)
    try:
        record = driver_runtime_home.read_pin(home)
    except (OSError, RuntimeError, ValueError, TypeError) as error:  # pragma: no cover
        return {"head_sha": "", "runtime_home": str(home), "verified": False,
                "reason": f"{PIN_UNKNOWN}: {type(error).__name__}: {error}"}
    if not isinstance(record, dict) or not record:
        return {"head_sha": "", "runtime_home": str(home), "verified": False,
                "reason": f"{PIN_UNKNOWN}: {home} carries no readable pin"}
    try:
        ok, detail = driver_runtime_home.verify(home, record)
    except (OSError, RuntimeError, ValueError, TypeError) as error:  # pragma: no cover
        return {"head_sha": "", "runtime_home": str(home), "verified": False,
                "reason": f"{PIN_UNKNOWN}: {type(error).__name__}: {error}"}
    return {"head_sha": str(record.get("sha") or ""), "runtime_home": str(home),
            "verified": bool(ok), "reason": "" if ok else f"{PIN_UNKNOWN}: {detail}"}


def receipt(dispatch, thread, digest: str, *, home: Path | str,
            slug: str = "") -> dict[str, Any]:
    """The claim receipt for one dispatch, stamped with the executing pin."""
    record: dict[str, Any] = {"dispatch": dispatch, "thread": thread,
                              "sha256": digest, "pin": pin_of(home), "at": _now()}
    if slug:
        record["lane"] = slug
    return record


def verify(record: Any, live: Any) -> tuple[bool, str, str]:
    """``(ok, reason, detail)`` for a receipt against the live pin.

    Refusal order is deliberate: an absent stamp is named before a stale one, so
    a record that carries no pin is never reported as a mismatch and vice versa.
    """
    if not isinstance(record, dict) or not record:
        return False, UNSTAMPED, "no claim receipt was readable"
    pin = record.get("pin")
    if not isinstance(pin, dict) or not pin:
        return False, UNSTAMPED, "the claim receipt carries no pin (item 13)"
    stamped = str(pin.get("head_sha") or "")
    if pin.get("verified") is not True or not stamped:
        return False, PIN_UNKNOWN, str(pin.get("reason") or "the stamped pin is unverified")
    live = live if isinstance(live, dict) else {}
    live_sha = str(live.get("head_sha") or "")
    if live.get("verified") is not True or not live_sha:
        return False, PIN_UNKNOWN, str(live.get("reason") or "no readable live pin")
    if stamped[:PREFIX_LENGTH].lower() != live_sha[:PREFIX_LENGTH].lower():
        return False, PIN_MISMATCH, (f"the receipt stamped {stamped[:PREFIX_LENGTH]}, "
                                     f"the executing home is {live_sha[:PREFIX_LENGTH]}")
    return True, "", ""


def gate(mission_pin: Any, home: Path | str | None = None) -> tuple[bool, str, str]:
    """Verify the pin a runner was handed against the home it is executing from.

    The runner runs from the materialized home, so its own path is the authority
    on which bytes are executing: a dispatch handed a different stamp cannot
    proceed, and it cannot proceed blind either - an unreadable home is a
    refusal, never an implicit trust.
    """
    if not isinstance(mission_pin, dict) or not mission_pin:
        return False, UNSTAMPED, "the mission carries no claim pin (item 13)"
    home = Path(home) if home is not None else Path(__file__).resolve().parent.parent
    return verify({"pin": mission_pin}, pin_of(home))
