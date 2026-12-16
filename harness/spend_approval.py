"""Spend fence arithmetic and approval records for #1108.

The committed tiers snapshot (``packs/tiers.snapshot.json``) is the single
price table of record (GD-1, #1110). This module owns the three questions
the spend governor asks of that record:

* :func:`multiplier_status` -- a candidate model's multiplier against the
  record's 1x baseline (the larger of its prompt and completion price
  ratios), or why the record cannot price it.
* :func:`record_freshness` -- whether the record is inside its freshness
  window; a stale record fails closed for every priced decision.
* Approval records -- a ``spend_approval`` ledger row, written through
  :func:`record_spend_approval`, is the only approval the fence honors.
  :func:`load_spend_approvals` returns only chain-verified rows: the
  ledger's own chain verification (``ledger.verify()``) must pass over
  the row -- rows at or after a broken link are dropped -- and the
  row's ``receipt_id`` must equal its own chain ``hash``, so a populated
  receipt field on an unverifiable row is worth nothing. A record covers
  a dispatch only when it names the actual model (or ``*``), its
  ``max_multiplier`` covers the model's effective multiplier at decision
  time, and it has not expired -- per Dot's note on #1108, a receipt id
  alone is never sufficient.

Routes with their own committed price records (Meta offers, the
Fireworks endpoints pack, the direct-compat offers) are NOT governed by
the tiers snapshot and report ``not_governed``; their packs remain their
records (GD-1 keeps the Fireworks pack as that route's record).
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .config import (DEFAULT_APPLY_MODEL_PAID, is_direct_compat_id,
                     is_fireworks_model_path, is_meta_model_id)
from .errors import HarnessError
from .routing_table import strip_variant_suffix

# The record's 1x baseline: the configured default paid apply model,
# whose snapshot entry defines multiplier 1.0 on both axes. Resolved
# from the model-selection configuration (config.DEFAULT_APPLY_MODEL_PAID)
# -- never a second literal here, so a changed configured default moves
# the fence's baseline with it (patrol P1, PR #1113).
BASELINE_MODEL = DEFAULT_APPLY_MODEL_PAID
# Above this multiplier an automatic dispatch needs a verified approval.
FENCE_LINE = 1.0
# Above this multiplier only the owner tier admits an automatic dispatch;
# an approval record alone never covers it.
OWNER_LINE = 5.0

SPEND_APPROVAL_EVENT = "spend_approval"


def canonical_model_id(model_id: str) -> str:
    """Strip routing variant tags (:floor/:nitro/...) to the priced id."""
    current = model_id or ""
    while True:
        stripped = strip_variant_suffix(current)
        if stripped == current:
            return current
        current = stripped


def _is_free_form(model_id: str) -> bool:
    if model_id.endswith(":free"):
        return True
    from .spend import FREE_ROUTER_MODEL_IDS
    return model_id in FREE_ROUTER_MODEL_IDS


def multiplier_status(model_id: str,
                      price_table: Dict[str, Any]) -> Tuple[str, Optional[float]]:
    """(status, multiplier) for a candidate against the price record.

    Statuses: ``free`` (multiplier 0.0 -- $0 by the repo's own admission
    convention, no price decision to make), ``not_governed`` (a route with
    its own committed record), ``priced`` (multiplier vs the baseline),
    ``unpriced`` (governed by the record but absent from it -- the caller
    fails closed).
    """
    if not model_id:
        return "unpriced", None
    if _is_free_form(model_id):
        return "free", 0.0
    if (is_meta_model_id(model_id) or is_fireworks_model_path(model_id)
            or is_direct_compat_id(model_id)):
        return "not_governed", None
    canonical = canonical_model_id(model_id)
    if canonical.endswith(":free"):
        return "free", 0.0
    entry = (price_table or {}).get(canonical)
    baseline = (price_table or {}).get(BASELINE_MODEL)
    if not isinstance(entry, dict) or not isinstance(baseline, dict):
        return "unpriced", None
    try:
        base_prompt = float(baseline["prompt_per_token"])
        base_completion = float(baseline["completion_per_token"])
        prompt = float(entry["prompt_per_token"])
        completion = float(entry["completion_per_token"])
    except (KeyError, TypeError, ValueError):
        return "unpriced", None
    if base_prompt <= 0.0 or base_completion <= 0.0:
        return "unpriced", None
    return "priced", max(prompt / base_prompt, completion / base_completion)


def record_freshness(record: Optional[Dict[str, Any]],
                     *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Freshness of a loaded price record, mirroring the snapshot checker's
    math (routing_table.check_tier_snapshot_freshness) on the record dict
    itself, so an injected record is judged by the same rule as the file."""
    record = record or {}
    captured_raw = str(record.get("captured_at") or "")
    try:
        limit_days = float(record.get("max_age_days") or 14)
    except (TypeError, ValueError):
        limit_days = 14.0
    if not captured_raw:
        return {"ok": False, "fresh": False, "captured_at": "",
                "age_days": None, "max_age_days": limit_days,
                "warning": "price record has no captured_at timestamp"}
    try:
        ts_text = (captured_raw[:-1] + "+00:00"
                   if captured_raw.endswith("Z") else captured_raw)
        captured_dt = datetime.fromisoformat(ts_text)
        if captured_dt.tzinfo is None:
            captured_dt = captured_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return {"ok": False, "fresh": False, "captured_at": captured_raw,
                "age_days": None, "max_age_days": limit_days,
                "warning": f"price record captured_at {captured_raw!r} "
                           "is not valid ISO-8601"}
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (ref_now - captured_dt).total_seconds() / 86400.0)
    fresh = age_days <= limit_days
    return {"ok": fresh, "fresh": fresh, "captured_at": captured_raw,
            "age_days": round(age_days, 3), "max_age_days": limit_days,
            "warning": None if fresh else (
                f"price record is {age_days:.1f} days old "
                f"(exceeds max_age_days={limit_days:g})")}


def _parse_expiry(raw) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def record_spend_approval(ledger, *, model: str, max_multiplier: float,
                          approver: str, expires_at: str,
                          task_id: Optional[str] = None,
                          reason: str = "") -> Dict[str, Any]:
    """Append a verified-form approval record to ``ledger`` and return the
    stored row. The row is stamped with its receipt id (its own chain
    hash) by the ledger; :func:`load_spend_approvals` honors only rows
    whose stamp verifies, so an approval that was never recorded in the
    chain does not exist."""
    if not isinstance(model, str) or not model.strip():
        raise HarnessError("a spend approval needs a named model (or '*')")
    try:
        cap = float(max_multiplier)
    except (TypeError, ValueError):
        raise HarnessError(
            "a spend approval needs a numeric max_multiplier") from None
    if not cap > 0.0:
        raise HarnessError("a spend approval's max_multiplier must be > 0")
    if not isinstance(approver, str) or not approver.strip():
        raise HarnessError("a spend approval needs a named approver")
    if _parse_expiry(expires_at) is None:
        raise HarnessError(
            "a spend approval needs an ISO-8601 expires_at timestamp")
    return ledger.append(
        SPEND_APPROVAL_EVENT, task_id=task_id, stamp_receipt=True,
        model=model.strip(), max_multiplier=cap, approver=approver.strip(),
        expires_at=expires_at, reason=str(reason or ""))


# The writer binds the approval's cap to the model's multiplier as the
# record states it NOW. An operator-supplied figure is a confirmation,
# not the value written: it is accepted when it names the same rate the
# record does (within rounding -- a 2dp figure like 3.33 for the record's
# 3.3333...), and the record's exact value is what lands in the row.
_REQUESTED_MATCH_TOLERANCE = 0.005


def write_operator_approval(ledger, *, model: str, approver: str,
                            expires_at: str,
                            price_record: Dict[str, Any],
                            requested_multiplier: Optional[float] = None,
                            task_id: Optional[str] = None,
                            reason: str = "") -> Dict[str, Any]:
    """Write one operator approval record, bound to the record's present
    rate for the exact model named -- the CLI verb's writer (#1108
    fixed-point closure; :func:`record_spend_approval` is the in-code
    writer).

    The refusal set is the fence's own logic read backwards, so a written
    approval is always one the verifier can honor:

    * a stale price record refuses -- its rates are not current, so no
      multiplier read from it can bind (GD-1 fail-closed);
    * a $0 model, a model the record does not price, and a route the
      record does not govern all refuse with the named reason (an
      approval for any of them could never cover a dispatch);
    * a model above the owner line refuses -- approval records never
      cover it; the owner tier is that path;
    * a ``requested_multiplier`` that does not match the model's current
      multiplier refuses, naming both figures, and nothing is written;
    * an already-expired expiry refuses -- the record would be dead on
      arrival.

    On success the stored row is returned after a load-back check: the
    row must come back through :func:`load_spend_approvals`, i.e. its
    receipt stamp verifies against the chain, or the write is reported
    as failed rather than merely written.
    """
    if not isinstance(model, str) or not model.strip() or model.strip() == "*":
        raise HarnessError(
            "the operator writer binds one exact model; '*' wildcard "
            "approvals are not writable from the operator surface")
    raw = model.strip()
    # The status is judged on the id as given, exactly as the fence
    # judges a dispatch: canonicalizing first would strip a ':free'
    # suffix and misread a $0 model as unpriced. The row itself names
    # the canonical id, which is what the fence matches approvals
    # against at decision time.
    canonical = canonical_model_id(raw)
    fresh = record_freshness(price_record)
    if not fresh["ok"]:
        raise HarnessError(
            f"refusing to write a spend approval: the committed price "
            f"record is stale (captured {fresh['captured_at'] or 'unknown'}"
            f"; {fresh['warning']}); an approval must bind to the model's "
            f"CURRENT multiplier, and a stale record states none")
    table = (price_record or {}).get("price_table") or {}
    status, mult = multiplier_status(raw, table)
    if status == "free":
        raise HarnessError(
            f"refusing to write a spend approval for '{raw}': the "
            f"model is $0 in the price record; no approval is needed or "
            f"honored for a free dispatch")
    if status == "not_governed":
        raise HarnessError(
            f"refusing to write a spend approval for '{raw}': the "
            f"route carries its own committed price record and is not "
            f"governed by the tiers snapshot")
    if status != "priced" or mult is None:
        raise HarnessError(
            f"refusing to write a spend approval for '{raw}': the "
            f"model is not priced in the committed price record; failing "
            f"closed")
    if mult > OWNER_LINE:
        raise HarnessError(
            f"refusing to write a spend approval for '{canonical}': its "
            f"current multiplier {mult:.2f}x exceeds the {OWNER_LINE:g}x "
            f"owner line; approval records never cover that band -- an "
            f"owner-tier session is the admission path")
    if requested_multiplier is not None:
        try:
            requested = float(requested_multiplier)
        except (TypeError, ValueError):
            raise HarnessError(
                "the requested multiplier must be a number") from None
        if abs(requested - mult) > _REQUESTED_MATCH_TOLERANCE:
            raise HarnessError(
                f"refusing to write a spend approval for '{canonical}': "
                f"the requested multiplier {requested:g} does not match "
                f"the model's current multiplier {mult:.4f}x in the price "
                f"record; an approval binds to the record's rate, not to "
                f"a supplied figure")
    expiry = _parse_expiry(expires_at)
    if expiry is None:
        raise HarnessError(
            "a spend approval needs an ISO-8601 expires_at timestamp")
    if expiry <= datetime.now(timezone.utc):
        raise HarnessError(
            "refusing to write a spend approval that has already "
            f"expired ({expires_at}); the record would be dead on arrival")
    row = record_spend_approval(
        ledger, model=canonical, max_multiplier=mult, approver=approver,
        expires_at=expires_at, task_id=task_id, reason=reason)
    verified = {a["receipt_id"] for a in load_spend_approvals(ledger)}
    if row.get("receipt_id") not in verified:
        raise HarnessError(
            "the spend approval was appended but does not verify in the "
            "ledger chain; treating the write as failed")
    return row


def _parse_approval_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if row.get("event") != SPEND_APPROVAL_EVENT:
        return None
    receipt = row.get("receipt_id")
    if not receipt or receipt != row.get("hash"):
        return None
    model = row.get("model")
    approver = row.get("approver")
    cap = row.get("max_multiplier")
    if not isinstance(model, str) or not model.strip():
        return None
    if not isinstance(approver, str) or not approver.strip():
        return None
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not cap > 0:
        return None
    expiry = _parse_expiry(row.get("expires_at"))
    if expiry is None:
        return None
    return {"model": model.strip(), "max_multiplier": float(cap),
            "approver": approver.strip(), "expires_at": row.get("expires_at"),
            "expires_at_dt": expiry, "receipt_id": receipt,
            "reason": row.get("reason") or ""}


def load_spend_approvals(ledger) -> List[Dict[str, Any]]:
    """The chain-verified approval records in ``ledger`` (possibly none).

    The ledger's own chain verification gates extraction first: when
    ``ledger.verify()`` fails, only the valid prefix ahead of the first
    bad seq is read -- a row at or after a broken link is dropped no
    matter how well-formed it is, because a receipt stamp matching the
    row's own hash does not establish that the chain around it is
    intact. A ledger whose verification cannot name the bad seq yields
    no approvals at all (fail closed, like an unreadable ledger).
    Stand-ins without a ``verify`` method (unit-test doubles) keep the
    per-row stamp check only.

    Rows that fail the per-row verification -- a receipt id that is not
    the row's own chain hash, a missing approver, a non-positive cap, an
    unparseable expiry -- are dropped silently here and can never cover
    a dispatch; the fence's currency check runs again at decision time.
    """
    out: List[Dict[str, Any]] = []
    if ledger is None:
        return out
    rows = ledger.entries()
    verify = getattr(ledger, "verify", None)
    if callable(verify):
        ok, bad_seq = verify()
        if not ok:
            if bad_seq is None:
                return out
            rows = [row for row in rows
                    if isinstance(row.get("seq"), int)
                    and row["seq"] < bad_seq]
    for row in rows:
        parsed = _parse_approval_row(row)
        if parsed is not None:
            out.append(parsed)
    return out


def find_covering_approval(approvals, canonical_model: str,
                            multiplier: float,
                            *, now: Optional[datetime] = None
                            ) -> Optional[Dict[str, Any]]:
    """The approval record covering this model at this effective rate, or
    None. Coverage is exact: the record names this model (or ``*``), its
    cap reaches the model's current multiplier, and it has not expired."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    for record in approvals or ():
        if record.get("model") not in (canonical_model, "*"):
            continue
        cap = record.get("max_multiplier")
        if isinstance(cap, bool) or not isinstance(cap, (int, float)):
            continue
        if float(cap) < multiplier:
            continue
        expiry = record.get("expires_at_dt") or _parse_expiry(
            record.get("expires_at"))
        if expiry is None or expiry <= ref_now:
            continue
        if not str(record.get("approver") or "").strip():
            continue
        if not str(record.get("receipt_id") or "").strip():
            continue
        return record
    return None
