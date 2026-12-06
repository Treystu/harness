"""The battery commission fence: M3 as a machine check, not a habit.

R5 Instance B was authority substitution: a standing method rule read
as a commission, and a commission that had already been discharged
read as live -- a battery START was filed citing a commission that
authorized a *different* run, with the failing leg's diagnosis listed
as pending in its own pre-flight. The method cure (M3) is
commission-before-run: a START cites the run-specific commission id,
quotes its Lucas Gate and product Jev receipt pair, and states the
commission's discharge state. This module is that rule as a fence a
battery runner calls before its first task:

* the START filing carries a machine-readable front-matter block
  (``battery-commission``) with the commission id, the run number it
  authorizes, and the receipt pair;
* :func:`verify_battery_start` refuses the start -- a named verdict,
  never a note -- when the front-matter is absent or malformed, when
  either receipt is missing or is not a proceed, when a discharge
  already carries this commission id (a spent commission is not a live
  one), or when a discharge already carries this run number under any
  commission (the run already happened).

Discharge state is read through an injected reader, the same shape
the merge guard uses: the runner's discharge ledger records each
run's discharge under the commission it ran under and the run number,
and the fence checks the start against that record. The verdict
derivation audit (battery #5) is why the check reads discharge
*state* rather than any verdict a record asserts about itself: the
fence asks whether a discharge exists for this commission and run,
never whether one claims to have succeeded.
"""
from __future__ import annotations

import json
import re

FRONT_MATTER_TAG = "battery-commission"

VERDICT_START_CLEARED = "start_cleared"
VERDICT_NO_FRONT_MATTER = "start_refused_no_front_matter"
VERDICT_FRONT_MATTER_MALFORMED = "start_refused_front_matter_malformed"
VERDICT_NO_COMMISSION_ID = "start_refused_no_commission_id"
VERDICT_RECEIPT_PAIR_INCOMPLETE = "start_refused_receipt_pair_incomplete"
VERDICT_COMMISSION_SPENT = "start_refused_commission_spent"
VERDICT_RUN_ALREADY_DISCHARGED = "start_refused_run_already_discharged"

_FRONT_MATTER = re.compile(
    r"```" + FRONT_MATTER_TAG + r"\s*\n(.*?)\n```", re.DOTALL)


class BatteryStartRefused(RuntimeError):
    """A battery start the fence refused; ``verdict`` names the refusal."""

    def __init__(self, verdict, detail):
        super().__init__(f"{verdict}: {detail}")
        self.verdict = verdict
        self.detail = detail


def _refuse(verdict, detail):
    raise BatteryStartRefused(verdict, detail)


def front_matter_block(commission):
    """Render a commission mapping as a START filing's front-matter."""
    return (f"```{FRONT_MATTER_TAG}\n"
            + json.dumps(commission, indent=2, sort_keys=True)
            + "\n```")


def parse_start_front_matter(text):
    """The front-matter mapping in a START filing's text, or ``None``."""
    match = _FRONT_MATTER.search(str(text or ""))
    if match is None:
        return None
    try:
        parsed = json.loads(match.group(1))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _receipt_ok(receipt):
    if not isinstance(receipt, dict):
        return False
    if receipt.get("disposition") != "proceed":
        return False
    for key in ("advances", "destructive"):
        value = receipt.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
    return True


def verify_battery_start(text, *, read_discharges):
    """Clear a battery start, or refuse it with a named verdict.

    ``text`` is the START filing's full text; ``read_discharges`` is a
    zero-argument callable returning the discharge ledger's records,
    each a mapping carrying ``commission_id`` and ``run``. Returns the
    parsed commission mapping on clearance.
    """
    commission = parse_start_front_matter(text)
    if commission is None:
        if _FRONT_MATTER.search(str(text or "")) is not None:
            _refuse(VERDICT_FRONT_MATTER_MALFORMED,
                    "the battery-commission front-matter block is present "
                    "but is not a JSON object")
        _refuse(VERDICT_NO_FRONT_MATTER,
                "the START filing carries no battery-commission "
                "front-matter; a start without a machine-readable "
                "commission does not run")
    commission_id = commission.get("commission_id")
    if not isinstance(commission_id, str) or not commission_id.strip():
        _refuse(VERDICT_NO_COMMISSION_ID,
                "the front-matter names no commission id; a standing "
                "rule is not a commission")
    run = commission.get("run")
    if not isinstance(run, int) or isinstance(run, bool) or run < 1:
        _refuse(VERDICT_FRONT_MATTER_MALFORMED,
                "the front-matter's run is not a positive integer; the "
                "commission must name the one run it authorizes")
    for key in ("lucas_gate", "jev"):
        if not _receipt_ok(commission.get(key)):
            _refuse(VERDICT_RECEIPT_PAIR_INCOMPLETE,
                    f"the {key} receipt is missing, is not a proceed, "
                    "or lacks its advances/destructive scores; the "
                    "receipt pair travels with the commission")
    for record in read_discharges() or ():
        if not isinstance(record, dict):
            continue
        if str(record.get("commission_id") or "") == commission_id:
            _refuse(VERDICT_COMMISSION_SPENT,
                    f"commission {commission_id} already carries a "
                    "discharge; a discharged commission is not a live "
                    "one")
        if record.get("run") == run:
            _refuse(VERDICT_RUN_ALREADY_DISCHARGED,
                    f"run {run} already carries a discharge under "
                    f"commission {record.get('commission_id')!r}; a "
                    "start for a discharged run does not run")
    return commission
