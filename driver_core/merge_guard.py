"""Fail-closed merge admission and evidence reporting (issues #969/#1194).

No GitHub client or external writes live here. The caller must supply trusted,
repository-bound readers, an owner-authorized shared exclusive lease and a
merge adapter passing the checked head as GitHub's expected SHA. Required CI
contexts and expected owner identity come from trusted policy, not a receipt.
Two fresh reads narrow TOCTOU but cannot make GitHub and the owner-control
surface atomic. Enforce strict required status checks/no bypass on the platform
and serialize every writer/owner-stop through the same authority mechanism.
Without that integration this helper alone is NOT enforcement evidence.
"""
from __future__ import annotations

import hashlib
import json
import re

VERDICT_AUTHORIZED = "merge_authorized"
VERDICT_NO_RECEIPT = "merge_refused_no_receipt"
VERDICT_HEAD_MOVED = "merge_refused_head_moved"
VERDICT_BASE_MOVED = "merge_refused_base_moved"
VERDICT_BODY_HASH_MISMATCH = "merge_refused_body_hash_mismatch"
VERDICT_RECEIPT_MALFORMED = "merge_refused_receipt_malformed"
VERDICT_UNREADABLE = "merge_refused_unreadable"
VERDICT_STOP_IN_FORCE = "merge_refused_stop_in_force"
VERDICT_PR_NOT_OPEN = "merge_refused_pr_not_open"
VERDICT_AUTHORITY = "merge_refused_authority"
VERDICT_CI = "merge_refused_ci"
VERDICT_LEASE = "merge_refused_lease"
VERDICT_FAILED = "merge_attempt_failed"
VERDICT_UNCONFIRMED = "merge_attempt_unconfirmed"

_RECEIPT_BEGIN = "MERGE-RECEIPT"
_RECEIPT_END = "END-MERGE-RECEIPT"
_RECEIPT_LINE = re.compile(r"([a-z_]+):\s*(\S+)")
_SHA = re.compile(r"[0-9a-f]{40}")
_HASH = re.compile(r"[0-9a-f]{64}")
_REQUIRED = {"repository", "comment", "owner", "pr", "head", "base", "verdict"}


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def body_hash(body: str) -> str:
    """SHA-256 over exact authorization body, not a coerced value."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def parse_receipt(body: str) -> dict | None:
    """Exactly one complete block, no duplicate/unknown/invalid fields."""
    if not isinstance(body, str):
        return None
    lines = [line.strip() for line in body.splitlines()]
    starts = [i for i, line in enumerate(lines) if line == _RECEIPT_BEGIN]
    ends = [i for i, line in enumerate(lines) if line == _RECEIPT_END]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        return None
    fields = {}
    for line in lines[starts[0]+1:ends[0]]:
        match = _RECEIPT_LINE.fullmatch(line)
        if match is None or match[1] in fields or match[1] not in _REQUIRED | {"gate"}:
            return None
        fields[match[1]] = match[2]
    if not _REQUIRED <= fields.keys() or fields["verdict"] != "proceed":
        return None
    if "gate" in fields and fields["gate"].split("/", 1)[0] != "proceed":
        return None
    if not all(_match(_SHA, fields[k]) for k in ("head", "base")):
        return None
    return fields


def _refusal(verdict: str, **detail) -> dict:
    return {"verdict": verdict, "authorized": False, "merge_attempted": False,
            "merged": False, **detail}


def verify_merge(*, pr_number: int, expected_body_hash: str,
                 read_pr_head, read_authorization_body,
                 read_stop_state=None, read_pr_state=None, read_pr_base=None,
                 read_authority=None, read_ci=None, repository=None,
                 comment_id=None, owner_id=None, required_contexts=()) -> dict:
    """Read exact current evidence. Unknown/missing evidence is not approval.

    `read_stop_state` returns literal False for an explicitly absent STOP.
    `read_authority` returns the current trusted owner authority for this exact
    operation, including repository, pr, comment, owner, body_hash, head, base,
    authorized=True, reserved=False or owner_approved=True. It must incorporate
    current withdrawal/revocation, authentic comment author/id and reservation
    policy. `read_ci(pr, head, base)` returns a complete current snapshot bound
    to repository/pr/head/base, up_to_date=True and contexts mapping each
    policy-required context to literal 'success'. No absent policy or contexts.
    Readers must not infer success from cache, a previous head, or caller text.
    """
    readers = (read_pr_head, read_authorization_body, read_stop_state,
               read_pr_state, read_pr_base, read_authority, read_ci)
    if not all(callable(reader) for reader in readers):
        return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="mandatory reader absent")
    if (type(pr_number) is not int or pr_number <= 0 or
            not isinstance(repository, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or
            type(comment_id) is not int or comment_id <= 0 or
            type(owner_id) is not int or owner_id <= 0 or
            not _match(_HASH, expected_body_hash) or
            not isinstance(required_contexts, (tuple, list, set, frozenset)) or
            not required_contexts or any(not isinstance(c, str) or not c for c in required_contexts)):
        return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="missing trusted policy or exact hash")
    leg = "stop"
    try:
        stop = read_stop_state()
        if stop is True:
            return _refusal(VERDICT_STOP_IN_FORCE, pr=pr_number)
        if stop is not False:
            return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="STOP state unknown")
        leg = "pr_state"
        state = read_pr_state(pr_number)
        if state not in ("open", "closed", "merged"):
            return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="PR state unknown")
        if state != "open":
            return _refusal(VERDICT_PR_NOT_OPEN, pr=pr_number, pr_state=state)
        leg = "head/base"
        head, base = read_pr_head(pr_number), read_pr_base(pr_number)
        if not _match(_SHA, head) or not _match(_SHA, base):
            return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="head/base unreadable")
        leg = "authorization_body"
        body = read_authorization_body()
        if not isinstance(body, str):
            return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="authorization body unreadable")
        if not body:
            return _refusal(VERDICT_NO_RECEIPT, pr=pr_number, head=head)
        actual_hash = body_hash(body)
        if actual_hash != expected_body_hash:
            return _refusal(VERDICT_BODY_HASH_MISMATCH, pr=pr_number, head=head,
                            expected=expected_body_hash, actual=actual_hash)
        receipt = parse_receipt(body)
        if receipt is None:
            verdict = VERDICT_RECEIPT_MALFORMED if _RECEIPT_BEGIN in body or _RECEIPT_END in body else VERDICT_NO_RECEIPT
            return _refusal(verdict, pr=pr_number, head=head)
        if any(receipt[key] != value for key, value in {
                "repository": repository, "pr": str(pr_number),
                "comment": str(comment_id), "owner": str(owner_id)}.items()):
            return _refusal(VERDICT_RECEIPT_MALFORMED, pr=pr_number, head=head)
        if receipt["head"] != head:
            return _refusal(VERDICT_HEAD_MOVED, pr=pr_number, head=head, authorized_head=receipt["head"])
        if receipt["base"] != base:
            return _refusal(VERDICT_BASE_MOVED, pr=pr_number, head=head, base=base, authorized_base=receipt["base"])
        leg = "owner_authority"
        authority = read_authority(pr_number)
        bindings = {"repository": repository, "pr": pr_number, "head": head,
                    "base": base, "comment": comment_id, "owner": owner_id,
                    "body_hash": actual_hash}
        if (not isinstance(authority, dict) or any(type(authority.get(k)) is not type(v) or authority[k] != v for k,v in bindings.items()) or
                authority.get("authorized") is not True or
                (authority.get("reserved") is not False and not (
                    authority.get("reserved") is True and authority.get("owner_approved") is True))):
            return _refusal(VERDICT_AUTHORITY, pr=pr_number, head=head)
        leg = "required_ci"
        ci = read_ci(pr_number, head, base)
        ci_binding = {k: bindings[k] for k in ("repository", "pr", "head", "base")}
        if (not isinstance(ci, dict) or any(type(ci.get(k)) is not type(v) or ci[k] != v for k,v in ci_binding.items()) or
                ci.get("complete") is not True or ci.get("up_to_date") is not True or
                not isinstance(ci.get("contexts"), dict) or
                any(ci["contexts"].get(c) != "success" for c in required_contexts)):
            return _refusal(VERDICT_CI, pr=pr_number, head=head, base=base)
        leg = "final_stop"
        stop = read_stop_state()
        if stop is True:
            return _refusal(VERDICT_STOP_IN_FORCE, pr=pr_number, head=head)
        if stop is not False:
            return _refusal(VERDICT_UNREADABLE, pr=pr_number, error="final STOP state unknown")
    except Exception as exc:
        return _refusal(VERDICT_UNREADABLE, pr=pr_number, leg=leg, error=type(exc).__name__)
    return {"verdict": VERDICT_AUTHORIZED, "authorized": True, "pr": pr_number,
            "head": head, "base": base, "body_hash": actual_hash, "receipt": receipt}


def _bounded_body(body):
    if isinstance(body, str):
        return body[:4096]
    if isinstance(body, dict):
        return json.dumps(body, ensure_ascii=True, default=str)[:4096]
    return None


def guarded_merge(*, merge, acquire_lease=None, read_merge_state=None, **evidence) -> dict:
    """Acquire caller's cross-writer lease, verify twice, submit exactly once.

    `acquire_lease()` is a context manager yielding literal True only when
    acquired; it must serialize writers and authority changes across processes.
    `merge(pr, head)` uses head as server CAS and returns (HTTP status, body).
    `read_merge_state(pr)` is independent API readback returning repository,
    pr, merged bool, head, base (the authorized base at execution, if provable)
    and merge_sha. A GitHub API adapter must establish these from actual
    readback, never copy expected inputs. If base cannot be proven, return None.
    An HTTP/transport failure is never retried here. A readback conflict or
    uncertain result remains unconfirmed, not a success or safe-to-retry claim.
    """
    pr = evidence.get("pr_number")
    if not all(callable(x) for x in (merge, acquire_lease, read_merge_state)):
        return _refusal(VERDICT_UNREADABLE, pr=pr, error="merge/lease/readback adapter absent")
    attempted = False
    result = None
    try:
        with acquire_lease() as acquired:
            if acquired is not True:
                return _refusal(VERDICT_LEASE, pr=pr)
            for _ in range(2):
                ruling = verify_merge(**evidence)
                if not ruling["authorized"]:
                    return ruling
            target = f"/repos/{evidence['repository']}/pulls/{pr}/merge"
            status, body, error = None, None, None
            attempted = True
            try:
                status, body = merge(pr, ruling["head"])
                if type(status) is not int or not 100 <= status <= 599:
                    status = None
            except Exception as exc:
                error = type(exc).__name__
                supplied = getattr(exc, "status", None)
                status = supplied if type(supplied) is int and 100 <= supplied <= 599 else None
                body = getattr(exc, "body", None)
            try:
                observed = read_merge_state(pr)
            except Exception as exc:
                observed = None
                error = error or type(exc).__name__
            same = (isinstance(observed, dict) and observed.get("repository") == evidence['repository'] and
                    type(observed.get("pr")) is int and observed["pr"] == pr and
                    observed.get("head") == ruling["head"] and observed.get("base") == ruling["base"])
            sha = body.get("sha") if isinstance(body, dict) else None
            confirmed = (status == 200 and isinstance(body, dict) and body.get("merged") is True and
                         _match(_SHA, sha) and same and observed.get("merged") is True and observed.get("merge_sha") == sha)
            not_merged = (same and observed.get("merged") is False and
                          (status in (400, 401, 403, 404, 405, 409, 422) or
                           (status == 200 and isinstance(body, dict) and body.get("merged") is False)) and
                          not (isinstance(body, dict) and body.get("merged") is True))
            verdict = VERDICT_AUTHORIZED if confirmed else VERDICT_FAILED if not_merged else VERDICT_UNCONFIRMED
            result = {**ruling, "verdict": verdict, "merge_attempted": True,
                      "merged": True if confirmed else False if not_merged else None,
                      "http_status": status, "response_body": _bounded_body(body),
                      "request_target": target, "readback": observed, "error": error}
    except Exception as exc:
        if not attempted:
            return _refusal(VERDICT_LEASE, pr=pr, error=type(exc).__name__)
        # Lease release failure must not imply the PUT did not happen.
        return {**(result or {"pr": pr}), "verdict": VERDICT_UNCONFIRMED,
                "merge_attempted": True, "merged": None, "lease_error": type(exc).__name__}
    if result is None:
        if attempted:
            return {"pr": pr, "verdict": VERDICT_UNCONFIRMED, "merge_attempted": True, "merged": None}
        return _refusal(VERDICT_LEASE, pr=pr, error="lease suppressed outcome")
    return result


def receipt_block(*, pr_number: int, head: str, base: str, repository: str,
                  comment_id: int, owner_id: int, gate: str = "", verdict: str = "proceed") -> str:
    lines = [_RECEIPT_BEGIN, f"repository: {repository}", f"comment: {comment_id}",
             f"owner: {owner_id}", f"pr: {pr_number}", f"head: {head}",
             f"base: {base}", f"verdict: {verdict}"]
    if gate:
        lines.append(f"gate: {gate}")
    return "\n".join(lines + [_RECEIPT_END])


def refusal_filing(ruling: dict) -> str:
    """Render a truthful refusal or post-attempt fault; never imply no PUT after one."""
    prefix = (f"MERGE {'ATTEMPT' if ruling.get('merge_attempted') else 'REFUSED'} at the merge path: "
              f"pr {ruling.get('pr')}, live_head {ruling.get('head') or 'unread'}, "
              f"receipt_head {ruling.get('authorized_head') or 'none'}, failing_leg {ruling.get('verdict')}.")
    if ruling.get("merge_attempted"):
        return (f"{prefix} PUT {ruling.get('request_target') or 'unknown'} returned HTTP "
                f"{ruling.get('http_status') or 'unknown'}, body {ruling.get('response_body')!r}; "
                f"readback {ruling.get('readback')!r}; confirmed merged {ruling.get('merged')!r}. No retry.")
    return prefix + " The merge call was not made."


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))
