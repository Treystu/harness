"""Store-native dispatch intake: the Driver Manager's queue lives in C1.

Until this module, a dispatch reached the driver by being *read back from
GitHub*: the tracker was both the filing surface and the state surface, so
"what is owed" was an answer reconstructed from comment bodies, and a claim
existed only where a comment said it did. That is the failure the C1 store
(:mod:`scripts.driver_state_store`) was built to close for claims, holds and
receipts; this module closes it for the dispatch itself.

The rules, stated once here:

* **The store is the only state.** A dispatch is a record in the driver's
  C1 runtime state store, written directly by :func:`file_dispatch`. No
  code path in this module reads GitHub -- or any network surface -- to
  discover, state or verify a dispatch. Discovery is a store read
  (:func:`pending_dispatches`); every lifecycle question is answered from
  the record, its claim and its receipt.
* **One claim path.** Claiming rides the C1 claim machine the driver
  already uses: the injected gate's ``acquire`` is a single store write
  (the claim record created ``O_EXCL``), so two driver instances racing
  the same dispatch cannot both hold it -- the loser's write conflicts and
  the claim is refused by name. This module adds no lease, lock or claim
  table of its own. Discharge is the same machine's ``discharge``: a
  receipt record plus the claim's release.
* **The record is the dispatch.** The record carries the schema version
  (:data:`DISPATCH_SCHEMA`), the dispatch's kind and its payload, and the
  payload's SHA-256 over its canonical JSON, so what was filed is what a
  later read can prove was filed. Re-filing the same id with the same
  payload is the same dispatch (idempotent re-delivery: the existing
  record is returned, never rewritten, never resurrected); the same id
  with a different payload is refused, because it is a different dispatch
  wearing a spent name.
* **A dispatch's named code home is judged at intake.** A payload
  that names a code home is validated against the canon marker this
  package carries (``driver_core/UPSTREAM.json``) by
  :func:`validate_dispatch_code_home` before the record is written:
  a dispatch naming a non-canonical home -- above all the retired
  upstream as a code source -- is refused at intake with the canon
  verdict, never launched and corrected later (Segmentation RCA
  Step 3, the dispatch-side leg of the CI floor gate).
* **GitHub is a mirror, filed from the record, after the fact.**
  :func:`mirror_pending` is a separate step that hands each pending
  record to an injected poster and marks the record mirrored with the
  comment id it gets back. A poster failure is collected and returned,
  never raised into the dispatch path: the record stays ``pending`` and a
  later :func:`mirror_pending` retries it, independently of the dispatch,
  which has already claimed and discharged from the store alone.

The store and the gate are **injected**, not imported: this package is
vendored self-contained (stdlib plus relative imports only), while the C1
store lives in ``scripts/``. Production wiring passes the real
``scripts.driver_state_store.Store`` and ``ClaimGate``; the record-kind
literals below are bound to that store's kinds (``RECORD_DISPATCH`` /
``RECORD_RECEIPT`` / ``RECORD_CLAIM``), and the tests exercise the real store,
so a drift in either surface fails loudly instead of silently splitting
the queue's home.
"""
from __future__ import annotations

import hashlib
import json
import re

from .errors import DriverError

#: The dispatch record's schema name. Versioned like every other record
#: the driver keeps: a reader that meets a newer schema refuses by name
#: rather than guessing at fields it was not written against.
DISPATCH_SCHEMA = "store-dispatch@1"

#: The C1 record kinds this intake touches, bound to
#: ``scripts.driver_state_store``'s ``KIND_*`` constants by value. The
#: store is injected, so the binding is by contract and by test, not by
#: import (see the module docstring). They are not named ``KIND_*`` here:
#: that prefix is the audit log's own vocabulary, owned by
#: :mod:`driver_core.audit`, and a second declaration of it is exactly
#: the split this package refuses.
RECORD_DISPATCH = "dispatch"
RECORD_RECEIPT = "receipt"
RECORD_CLAIM = "claim"

#: The dispatch record's states -- the C1 dispatch kind's own states. A
#: store-native dispatch is ``armed`` when filed, ``consumed`` once its
#: delivery is discharged, and ``revoked`` when withdrawn before claim.
STATE_ARMED = "armed"
STATE_CONSUMED = "consumed"
STATE_REVOKED = "revoked"

#: The discharge outcomes the C1 receipt kind carries. A ``delivered``
#: discharge consumes the dispatch; ``failed`` and ``deferred`` release
#: the claim and leave the dispatch armed, so the existing attempt and
#: exhaustion policy -- not this module -- decides whether it is claimed
#: again.
RECEIPT_STATES = ("delivered", "failed", "deferred")

#: One dispatch id is a plain identifier, never a path fragment. The same
#: shape the C1 store enforces on item names, checked here so a refusal
#: names the intake rather than surfacing as a store error.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


class DispatchRefused(DriverError):
    """A store-native dispatch this intake refuses by name."""


#: The canon marker this package carries beside the intake. The code
#: home a dispatch may name is read from it at intake time, never
#: restated here: the marker is the canon's one home, and a second
#: declaration of its values in this module would be exactly the
#: split the canon exists to refuse.
_CANON_MARKER = (__file__.replace("\\", "/").rsplit("/", 1)[0]
                 + "/UPSTREAM.json")

#: Payload keys that name a dispatch's code home. A value under one of
#: these keys is a claim about where the dispatch's code lives, and
#: intake judges the claim against the marker.
_CODE_HOME_KEYS = frozenset(
    {"code_home", "codehome", "code_source", "codebase"})

#: Payload keys that name a source repository wherever they sit in a
#: payload. Naming the retired upstream under one of these is naming
#: it as a code source, whatever the surrounding shape.
_SOURCE_KEYS = frozenset({"repository", "source", "repo"})


def _canon_homes():
    """The marker's (home repository, home path, retired repository).

    Returns None when the marker cannot be read or parsed: intake
    then refuses any dispatch that names a code home at all, rather
    than guessing the canon it could not read.
    """
    try:
        with open(_CANON_MARKER, encoding="utf-8") as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    home = data.get("home")
    retired = data.get("retired_upstream")
    if not isinstance(home, dict) or not isinstance(retired, dict):
        return None
    return (home.get("repository"), home.get("path"),
            retired.get("repository"))


def validate_dispatch_code_home(payload):
    """Refuse a dispatch whose payload names a non-canonical code home.

    The verdict is the canon marker's own vocabulary: the canon home
    is the marker's ``home``; the retired upstream may be named as
    history in the marker and nowhere as a dispatch's code source.
    A payload that names no code home is untouched by this check.
    """
    homes = _canon_homes()
    home_repo = homes[0] if homes else None
    home_path = homes[1] if homes else None
    retired_repo = homes[2] if homes else None

    def refuse(value):
        if homes:
            raise DispatchRefused(
                f"dispatch names code home {value!r}; canon is "
                f"{home_repo} {home_path} and {retired_repo} is the "
                f"retired upstream (driver_core/UPSTREAM.json): a "
                f"dispatch naming a non-canonical home is refused at "
                f"intake")
        raise DispatchRefused(
            f"dispatch names code home {value!r} but the canon "
            f"marker (driver_core/UPSTREAM.json) cannot be read; "
            f"refusing at intake rather than guessing the canon")

    def walk(node, key=None):
        if isinstance(node, dict):
            if (key is not None
                    and re.sub(r"[^a-z0-9]", "", str(key).lower())
                    in _CODE_HOME_KEYS):
                named = node.get("repository")
                if isinstance(named, str) and named.strip():
                    if retired_repo and named.strip().lower() \
                            == retired_repo.lower():
                        refuse(named)
                    if home_repo and named.strip() != home_repo:
                        refuse(named)
            for child_key, value in node.items():
                walk(value, child_key)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value, key)
        elif isinstance(node, str) and key is not None:
            norm = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if retired_repo and retired_repo.lower() in node.lower() \
                    and (norm in _CODE_HOME_KEYS
                         or norm in _SOURCE_KEYS):
                refuse(node)
            if norm in _CODE_HOME_KEYS:
                named = node.strip()
                if named and "/" in named \
                        and named not in (home_repo, home_path):
                    refuse(node)

    walk(payload)


def payload_sha256(payload):
    """The digest that binds a dispatch record to its exact payload.

    Canonical JSON -- sorted keys, tight separators -- so two filings of
    the same payload digest identically regardless of the key order the
    caller happened to build the mapping in.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_id(dispatch_id):
    if not isinstance(dispatch_id, str) or not _ID.match(dispatch_id):
        raise DispatchRefused(
            f"dispatch id {dispatch_id!r} is not a plain identifier")


def _is_ours(record):
    return isinstance(record, dict) and record.get("schema") == DISPATCH_SCHEMA


def file_dispatch(store, dispatch_id, *, kind, payload, lane):
    """File one dispatch directly into the C1 store.

    Returns ``(record, created)``. Filing is idempotent: the same id with
    the same payload returns the existing record with ``created`` False
    and writes nothing -- a re-delivered dispatch after a crash resumes
    from the record that is already there, in whatever state it reached,
    and is never duplicated or reset. The same id with a different
    payload, or an id already held by a record this intake did not write,
    is refused.
    """
    _check_id(dispatch_id)
    if not isinstance(kind, str) or not kind.strip():
        raise DispatchRefused(
            f"a dispatch needs a named kind, got {kind!r}")
    if not isinstance(lane, str) or not lane.strip():
        raise DispatchRefused(
            f"a dispatch needs a named lane, got {lane!r}")
    if not isinstance(payload, dict):
        raise DispatchRefused(
            f"a dispatch payload is a mapping, got {type(payload).__name__}")
    validate_dispatch_code_home(payload)
    try:
        digest = payload_sha256(payload)
    except (TypeError, ValueError) as exc:
        raise DispatchRefused(
            f"the payload for dispatch {dispatch_id!r} is not "
            f"JSON-serialisable: {exc}") from None
    existing = store.read(RECORD_DISPATCH, dispatch_id)
    if existing is not None:
        if not _is_ours(existing):
            raise DispatchRefused(
                f"dispatch {dispatch_id!r} already names a record this "
                f"intake did not write (schema "
                f"{existing.get('schema')!r}); refusing to adopt it")
        if existing.get("text_sha256") != digest:
            raise DispatchRefused(
                f"dispatch {dispatch_id!r} was already filed with a "
                "different payload; a refiled dispatch under a spent id "
                "is a different dispatch and needs a new id")
        return existing, False
    record = store.write(RECORD_DISPATCH, dispatch_id, {
        "schema": DISPATCH_SCHEMA,
        "dispatch": dispatch_id,
        "lane": lane,
        "dispatch_kind": kind,
        "payload": payload,
        "text_sha256": digest,
        "state": STATE_ARMED,
        "mirror": "pending",
    })
    return record, True


def read_dispatch(store, dispatch_id):
    """The dispatch record, from the store only, or ``None``."""
    _check_id(dispatch_id)
    record = store.read(RECORD_DISPATCH, dispatch_id)
    return record if _is_ours(record) else None


def pending_dispatches(store):
    """Every armed store-native dispatch, oldest filing first.

    Discovery is a store read: the records under the dispatch kind,
    filtered to this intake's schema and the armed state. Nothing here --
    or anywhere in this module -- consults GitHub to learn what is owed.
    """
    records = [record for record in store.records(RECORD_DISPATCH)
               if _is_ours(record) and record.get("state") == STATE_ARMED]
    records.sort(key=lambda record: (str(record.get("at") or ""),
                                     str(record.get("item") or "")))
    return records


def claim_dispatch(store, gate, dispatch_id, *, thread, ttl=None, now=None):
    """Claim one armed dispatch through the C1 claim gate.

    The claim itself is the gate's single store write; this function only
    establishes, from the store, that the dispatch exists and is still
    armed, and refuses by name when it is not. A dispatch already
    discharged refuses here even if its claim was released, because its
    receipt is on record. The gate's own refusals (a live lease held by
    another instance, a terminal hold, exhaustion) propagate unchanged --
    they are the claim machine's named outcomes, not this module's to
    re-word.
    """
    record = read_dispatch(store, dispatch_id)
    if record is None:
        raise DispatchRefused(
            f"no store-native dispatch {dispatch_id!r} exists to claim")
    if record.get("state") != STATE_ARMED:
        raise DispatchRefused(
            f"dispatch {dispatch_id!r} is {record.get('state')!r}; only "
            "an armed dispatch can be claimed")
    receipt = store.read(RECORD_RECEIPT, dispatch_id)
    if receipt is not None and receipt.get("state") == "delivered":
        raise DispatchRefused(
            f"dispatch {dispatch_id!r} already carries a delivered "
            "receipt; it was discharged and cannot be claimed again")
    kwargs = {"dispatch": dispatch_id, "thread": thread, "now": now}
    if ttl is not None:
        kwargs["ttl"] = ttl
    return gate.acquire(dispatch_id, **kwargs)


def discharge_dispatch(store, gate, dispatch_id, state, *, detail=""):
    """Discharge one claimed dispatch: receipt, release, record state.

    Idempotent across a crash: a dispatch already discharged as
    ``delivered`` returns that receipt, completing only the release and
    record transition a crash may have interrupted, and never writes a
    second one. A ``failed`` or ``deferred`` receipt is an attempt's
    outcome, not the dispatch's end: discharging again (after a fresh
    claim) replaces it through the gate, the way the claim machine's own
    retries do. On a ``delivered`` discharge the dispatch record itself
    moves to ``consumed``; on ``failed`` or ``deferred`` it stays armed
    under the released claim, for the claim machine's own attempt policy
    to judge.
    """
    if state not in RECEIPT_STATES:
        raise DispatchRefused(
            f"a dispatch cannot be discharged as {state!r}; outcomes "
            f"are {list(RECEIPT_STATES)}")
    record = read_dispatch(store, dispatch_id)
    if record is None:
        raise DispatchRefused(
            f"no store-native dispatch {dispatch_id!r} exists to discharge")
    receipt = store.read(RECORD_RECEIPT, dispatch_id)
    if receipt is not None and receipt.get("state") == "delivered":
        if state != "delivered":
            raise DispatchRefused(
                f"dispatch {dispatch_id!r} was already discharged as "
                f"delivered; it cannot be discharged as {state!r}")
        # A crash between the gate's receipt write and its claim release
        # leaves the lease standing over a discharged dispatch; completing
        # the release is the rest of that same discharge, not a new one.
        claim = store.read(RECORD_CLAIM, dispatch_id)
        if claim is not None and claim.get("state") == "claimed":
            store.release(dispatch_id)
    else:
        receipt = gate.discharge(dispatch_id, state,
                                 dispatch=dispatch_id, detail=detail)
    if state == "delivered" and record.get("state") == STATE_ARMED:
        updated = dict(record)
        updated["state"] = STATE_CONSUMED
        store.write(RECORD_DISPATCH, dispatch_id, updated)
    return receipt


def resume_dispatch(store, dispatch_id):
    """Where a dispatch stands after a crash, from the store alone.

    Returns ``(phase, record)``: ``"discharged"`` with its receipt when a
    delivered receipt is on record, ``"claimed"`` with the claim record
    while a claim stands, ``"armed"`` with the dispatch record when it
    waits unclaimed (a ``failed`` or ``deferred`` receipt is an attempt's
    outcome and leaves it here), and ``("absent", None)`` when the store
    holds no such dispatch. This is the restart read: it creates nothing,
    claims nothing and files nothing, so a driver that died mid-lifecycle
    resumes from exactly the state the store recorded.
    """
    record = read_dispatch(store, dispatch_id)
    if record is None:
        return "absent", None
    receipt = store.read(RECORD_RECEIPT, dispatch_id)
    if receipt is not None and receipt.get("state") == "delivered":
        return "discharged", receipt
    claim = store.read(RECORD_CLAIM, dispatch_id)
    if claim is not None and claim.get("state") == "claimed":
        return "claimed", claim
    return "armed", record


def mirror_text(record):
    """The mirror filing for one record, built from the record alone.

    The dispatch ID is carried on the first line, because the mirror's
    whole job is to let a human reading the tracker find the store record
    it reflects; the store remains the state, the text is only its
    reflection.
    """
    kind = record.get("kind")
    if kind == RECORD_RECEIPT:
        return (
            f"store-dispatch receipt: dispatch {record.get('dispatch')} "
            f"state {record.get('state')}\n"
            f"schema: {DISPATCH_SCHEMA}\n"
            f"detail: {record.get('detail') or ''}")
    return (
        f"store-dispatch: dispatch {record.get('dispatch')} "
        f"state {record.get('state')}\n"
        f"schema: {record.get('schema')}\n"
        f"kind: {record.get('dispatch_kind')}\n"
        f"lane: {record.get('lane')}\n"
        f"payload_sha256: {record.get('text_sha256')}")


def mirror_pending(store, post):
    """File the GitHub mirror for every pending record of this intake.

    ``post(record, text)`` is the injected filing hand: it files the text
    on the tracker and returns the comment id. It is the only
    GitHub-ward callable in the design, it is write-only, and it runs
    here -- after the store write, as its own step -- never inside
    filing, claiming or discharging.

    A post that fails is collected into the result's ``failed`` list and
    the record stays ``pending`` for a later retry; a post that succeeds
    marks the record mirrored with the returned id. Returns
    ``{"mirrored": [...], "failed": [...]}`` of ``(kind, item)`` pairs
    (``failed`` entries carry the error as a third element). This
    function raises only for a broken store, never for a failed mirror.
    """
    mirrored, failed = [], []
    for record in store.pending_mirror():
        kind = record.get("kind")
        item = record.get("item")
        if kind == RECORD_DISPATCH:
            if not _is_ours(record):
                continue
        elif kind == RECORD_RECEIPT:
            owner = store.read(RECORD_DISPATCH, str(record.get("dispatch")))
            if not _is_ours(owner):
                continue
        else:
            continue
        try:
            comment_id = post(record, mirror_text(record))
        except Exception as exc:  # a failed mirror is a retry, not a fault
            failed.append((kind, item, str(exc)))
            continue
        store.mark_mirrored(kind, item, comment_id)
        mirrored.append((kind, item))
    return {"mirrored": mirrored, "failed": failed}
