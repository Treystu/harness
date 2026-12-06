"""Merge-path check: a merge executes only against a live, head-bound gate receipt.

The defect this closes (harness issue #995, GAP 3): PR #958 merged at head
0afd9404 during the owner's full stop, after its authorization had been
voided twice (issue #295 comments 7362639270 and 7363027609) -- and the
voids never reached the executing lane's surface. The authorization lived
on one surface, the merge executed from another, and nothing at the merge
path itself re-checked either the head or the authorization. A head move
voided the receipt in fact but not at the path, so the merge went through
on a dead authorization.

The rule, stated once here:

* **The check runs at the path, at merge time.** :func:`verify_merge`
  re-reads, through injected readers, (a) the PR's *current* head and
  (b) the authorization comment's *current* body, at the moment the merge
  is attempted. Nothing is trusted from the merging caller's memory: not
  the head it saw when it was authorized, not the receipt text it was
  handed.
* **The receipt is bound twice.** The authorization comment body must
  carry a merge-receipt block naming the PR and the exact head it
  authorizes; and the SHA-256 of the comment's body as re-read must equal
  the body hash the caller presents (the M5 binding). A receipt edited
  after issue, a receipt for another head, a receipt for another PR, or
  no receipt at all each refuse the merge by name.
* **Refusal is the default.** Every failure to establish the binding --
  unreadable PR, unreadable authorization, malformed receipt block,
  mismatched hash, moved head -- returns a named refusal verdict and the
  merge does not execute. :func:`guarded_merge` calls the injected merge
  function only on the single pass verdict.
* **One home for the verdicts.** The verdict strings below are the named
  outcomes every surface reports; a refusal is a complete result, not an
  exception, so the merging lane can file it verbatim.

Readers and the merge itself are injected, so the module stays
self-contained (no network, no GitHub client) and hermetically testable;
the wiring that binds it to a live repository lives with the caller.
"""

from __future__ import annotations

import hashlib
import json
import re

VERDICT_AUTHORIZED = "merge_authorized"
VERDICT_NO_RECEIPT = "merge_refused_no_receipt"
VERDICT_HEAD_MOVED = "merge_refused_head_moved"
VERDICT_BODY_HASH_MISMATCH = "merge_refused_body_hash_mismatch"
VERDICT_RECEIPT_MALFORMED = "merge_refused_receipt_malformed"
VERDICT_UNREADABLE = "merge_refused_unreadable"
VERDICT_STOP_IN_FORCE = "merge_refused_stop_in_force"
VERDICT_PR_NOT_OPEN = "merge_refused_pr_not_open"

_RECEIPT_BEGIN = "MERGE-RECEIPT"
_RECEIPT_END = "END-MERGE-RECEIPT"
_RECEIPT_LINE = re.compile(r"^([a-z_]+):\s*(\S+)\s*$")


def body_hash(body: str) -> str:
    """The M5 binding hash: SHA-256 over the authorization body as read."""
    return hashlib.sha256(str(body).encode("utf-8")).hexdigest()


def parse_receipt(body: str) -> dict | None:
    """Extract the merge-receipt block from an authorization comment body.

    The block is a fenced region delimited by MERGE-RECEIPT /
    END-MERGE-RECEIPT lines carrying ``key: value`` pairs. Returns the
    fields dict, or None when no complete block is present.
    """
    if not isinstance(body, str):
        return None
    lines = body.splitlines()
    try:
        start = next(i for i, ln in enumerate(lines)
                     if ln.strip() == _RECEIPT_BEGIN)
        end = next(i for i, ln in enumerate(lines)
                   if ln.strip() == _RECEIPT_END and i > start)
    except StopIteration:
        return None
    fields: dict = {}
    for ln in lines[start + 1:end]:
        match = _RECEIPT_LINE.match(ln.strip())
        if match:
            fields[match.group(1)] = match.group(2)
    return fields or None


def _refusal(verdict: str, **detail) -> dict:
    return {"verdict": verdict, "authorized": False, **detail}


def verify_merge(*, pr_number: int, expected_body_hash: str,
                 read_pr_head, read_authorization_body,
                 read_stop_state=None, read_pr_state=None) -> dict:
    """Re-read the head and the authorization at merge time; rule on them.

    ``read_pr_head(pr_number)`` returns the PR's current head SHA (or
    raises / returns falsy when unreadable). ``read_authorization_body()``
    returns the authorization comment's current body text. The merge is
    authorized only when the re-read body hashes to ``expected_body_hash``
    AND its receipt block names this PR and the PR's current head.

    Two further legs run when their readers are injected (spec Part A, in
    its order): the stop leg -- ``read_stop_state()`` returns a truthy
    value when a stop is in force, and a stop in force refuses the merge
    before anything else is read; and the PR-state leg --
    ``read_pr_state(pr_number)`` returns the PR's state, and anything
    other than ``"open"`` (already merged, closed) refuses.
    """
    if read_stop_state is not None:
        try:
            stop = read_stop_state()
        except Exception as exc:  # the path refuses what it cannot read
            return _refusal(VERDICT_UNREADABLE, pr=pr_number,
                            error=f"{type(exc).__name__}: {exc}")
        if stop:
            return _refusal(VERDICT_STOP_IN_FORCE, pr=pr_number,
                            stop_state=stop)
    if read_pr_state is not None:
        try:
            state = read_pr_state(pr_number)
        except Exception as exc:
            return _refusal(VERDICT_UNREADABLE, pr=pr_number,
                            error=f"{type(exc).__name__}: {exc}")
        if state != "open":
            return _refusal(VERDICT_PR_NOT_OPEN, pr=pr_number,
                            pr_state=state)
    try:
        current_head = read_pr_head(pr_number)
    except Exception as exc:  # the path refuses what it cannot read
        return _refusal(VERDICT_UNREADABLE, pr=pr_number,
                        error=f"{type(exc).__name__}: {exc}")
    if not current_head:
        return _refusal(VERDICT_UNREADABLE, pr=pr_number,
                        error="pr head read returned nothing")
    try:
        body = read_authorization_body()
    except Exception as exc:
        return _refusal(VERDICT_UNREADABLE, pr=pr_number,
                        error=f"{type(exc).__name__}: {exc}")
    if not body:
        return _refusal(VERDICT_NO_RECEIPT, pr=pr_number,
                        head=current_head)
    actual_hash = body_hash(body)
    if expected_body_hash and actual_hash != expected_body_hash:
        return _refusal(VERDICT_BODY_HASH_MISMATCH, pr=pr_number,
                        head=current_head, expected=expected_body_hash,
                        actual=actual_hash)
    receipt = parse_receipt(body)
    if receipt is None:
        return _refusal(VERDICT_NO_RECEIPT, pr=pr_number,
                        head=current_head)
    if receipt.get("pr") != str(pr_number) or not receipt.get("head") \
            or not receipt.get("verdict"):
        return _refusal(VERDICT_RECEIPT_MALFORMED, pr=pr_number,
                        head=current_head, receipt=receipt)
    if receipt["head"] != current_head:
        return _refusal(VERDICT_HEAD_MOVED, pr=pr_number,
                        head=current_head, authorized_head=receipt["head"])
    return {"verdict": VERDICT_AUTHORIZED, "authorized": True,
            "pr": pr_number, "head": current_head,
            "body_hash": actual_hash, "receipt": receipt}


def guarded_merge(*, pr_number: int, expected_body_hash: str,
                  read_pr_head, read_authorization_body, merge,
                  read_stop_state=None, read_pr_state=None) -> dict:
    """Run the merge-path check; call ``merge`` only on the pass verdict.

    ``merge(pr_number, head)`` performs the actual merge (its return value
    is carried into the result). On any refusal the merge function is
    never invoked and the refusal verdict is the result.
    """
    ruling = verify_merge(pr_number=pr_number,
                          expected_body_hash=expected_body_hash,
                          read_pr_head=read_pr_head,
                          read_authorization_body=read_authorization_body,
                          read_stop_state=read_stop_state,
                          read_pr_state=read_pr_state)
    if not ruling["authorized"]:
        return ruling
    outcome = merge(pr_number, ruling["head"])
    return {**ruling, "merged": True, "merge_result": outcome}


def receipt_block(*, pr_number: int, head: str, gate: str = "",
                  verdict: str = "proceed") -> str:
    """Render the receipt block an authorization comment carries.

    The authorizing surface embeds this block in its comment; the body
    hash the merging lane presents is :func:`body_hash` over the whole
    comment body including this block. The block carries the gate's
    verdict explicitly; the receipt's comment id stays caller-presented
    (the merging lane names the comment it read).
    """
    lines = [_RECEIPT_BEGIN, f"pr: {pr_number}", f"head: {head}",
             f"verdict: {verdict}"]
    if gate:
        lines.append(f"gate: {gate}")
    lines.append(_RECEIPT_END)
    return "\n".join(lines)


def refusal_filing(ruling: dict) -> str:
    """The refusal comment the merging caller files on the PR.

    Filing a refusal is the caller's contract duty (the guard itself has
    no network); this renders its text so every surface files the same
    shape, naming {pr, live_head, receipt_head or "none", failing_leg}.
    """
    receipt_head = ruling.get("authorized_head") or "none"
    live_head = ruling.get("head") or "unread"
    return (f"MERGE REFUSED at the merge path: pr {ruling.get('pr')}, "
            f"live_head {live_head}, receipt_head {receipt_head}, "
            f"failing_leg {ruling.get('verdict')}. "
            f"The merge call was not made.")


def canonical_json(obj) -> str:
    """Canonical JSON for any record a caller files from a ruling."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))
