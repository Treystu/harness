"""C1: the driver's runtime state, in one typed local store.

The failure this module exists for (#295 c.7265509649, verdict W1-W4 UNSOUND):
the driver's state was spread across marker files, an 800 kB monitor cache and
GitHub comment bodies, so "what is owed" and "what was claimed" were answers
read back from a mirror. A claim that exists only as a comment is not state; a
hold that exists only as a filed comment is not terminal; and a run that does
not record the SHA it ran on cannot be credited to any pin.

The rules, stated once here:

* Every record is typed (``claim``, ``dispatch``, ``hold``, ``receipt``), lives
  under one root, and is written atomically.
* Every record is stamped with the deployed SHA it was written under. A store
  that cannot resolve a pin refuses the write (``StateStampMissing``): an
  unstamped run is not evidence, so it is not recorded as if it were.
* A claim is a lease with an expiry, created with ``O_EXCL`` so two ticks can
  never both hold it. An expired lease is reclaimable; a live one conflicts.
* A hold is terminal. The same cause observed again is the same state and is not
  news (``observed`` increments, ``first`` is False).
* Attempts are capped and backed off: at the cap the item is HELD, not retried
  forever. Backoff is exponential from ``BACKOFF_BASE_SECONDS`` to
  ``BACKOFF_CAP_SECONDS``.
* GitHub is a mirror: a record may be marked ``pending`` for filing, then
  ``mirrored`` with the comment id. Nothing reads its state back from GitHub.

Pure stdlib, Python 3.9+.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIND_CLAIM = "claim"
KIND_DISPATCH = "dispatch"
KIND_HOLD = "hold"
KIND_RECEIPT = "receipt"
KINDS = (KIND_CLAIM, KIND_DISPATCH, KIND_HOLD, KIND_RECEIPT)

#: Per-kind required fields and the states each kind may carry. A record that
#: does not satisfy its schema is refused, not silently written.
SCHEMAS = {
    KIND_CLAIM: {
        "required": ("dispatch", "thread", "state", "claimed_at", "expires_at"),
        "states": ("claimed", "released", "expired"),
    },
    KIND_DISPATCH: {
        "required": ("dispatch", "lane", "text_sha256", "state"),
        "states": ("armed", "consumed", "revoked"),
    },
    KIND_HOLD: {
        "required": ("reason", "fingerprint", "state", "attempts", "cap"),
        "states": ("held",),
    },
    KIND_RECEIPT: {
        "required": ("dispatch", "state"),
        "states": ("delivered", "failed", "deferred"),
    },
}

CLAIM_TTL_SECONDS = 900
MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 1800
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
STAMP_ENV = "HARNESS_DRIVER_SHA"


class StateError(RuntimeError):
    """Base class for this module's refusals."""


class StateStampMissing(StateError):
    """No deployed SHA could be resolved, so nothing may be recorded."""


class StateRecordInvalid(ValueError):
    """A record does not satisfy its kind's schema."""


class StateConflict(StateError):
    """The item already has a live claim."""


class PinCarrierDisagreement(StateError):
    """The stamp and the executing home name two different pins.

    F2 (#1061 c.7579250903): records are stamped from ``status.json``'s
    ``head_sha``, while the bytes that execute are the home verified against
    its own ``.runtime-pin.json``. No record bound the two, so a stamp could
    name a pin the run never executed on - the shape this store's own
    docstring records as measured 2026-11-29.
    """


def state_root():
    """One root for all driver state, honouring the watch's own override."""
    raw = os.environ.get("HARNESS_DRIVER_STATE_DIR", "").strip()
    if raw:
        return Path(raw)
    watch = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    base = Path(watch) if watch else Path.home() / ".harness" / "driver-watch"
    return base / "state"


def _utc(value=None):
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)


def _stamp(value=None):
    return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _read_status_json(path, *, attempts=2, pause=0.15):
    """Read the watch's status file, tolerating one torn read.

    Measured 2026-11-30 03:51:46Z-03:52:12Z on pin f93b10a2: ten claims, in two
    bursts of five, were refused `store-unavailable: the deployed pin could not
    be stamped`, and the burst stopped without a deploy or a config change. A
    writer that is not the pinned template (the installed shim was still the
    12:35 build then - STATUS 40's addendum) can be caught mid-write, and a
    half-written status.json decodes as ``ValueError``. A missing pin and a
    pin caught mid-write are different faults, so one re-read separates them;
    a genuinely absent or invalid file still raises.
    """
    last = None
    for attempt in range(max(1, attempts)):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            last = error
            if attempt + 1 < max(1, attempts):
                time.sleep(pause)
    raise last


def deployed_sha(status_path=None):
    """The pin every record is stamped with: env, then the watch's own status.

    Measured 2026-11-29: a run's SHA was inferred from the merge list after the
    fact, so a cure could be credited to a pin it never executed on. The pin is
    now read from the same ``status.json`` the watch publishes, or supplied
    explicitly; there is no third source.
    """
    env = os.environ.get(STAMP_ENV, "").strip()
    if env:
        if not SHA_RE.match(env):
            raise StateStampMissing(f"{STAMP_ENV} is not a 40-hex SHA: {env!r}")
        return env
    path = Path(status_path) if status_path else state_root().parent / "status.json"
    try:
        record = _read_status_json(path)
    except (OSError, ValueError) as error:
        raise StateStampMissing(
            f"no deployed SHA: {STAMP_ENV} unset and {path} unreadable ({error})") from error
    sha = str(record.get("head_sha") or "").strip()
    if not SHA_RE.match(sha):
        raise StateStampMissing(f"no deployed SHA: {path} carries head_sha={sha!r}")
    return sha


#: The pin record's name and nothing else: taken from its one writer when
#: this module is imported as a package, restated only when it is loaded by
#: path (the ctl's producer load), where a package import is not available.
try:  # pragma: no cover - the package import is the normal path
    from .driver_runtime_home import PIN_NAME
except Exception:  # pragma: no cover
    PIN_NAME = ".runtime-pin.json"


def _home_pin_sha(home):
    """The commit the executing home's own pin record names, or ""."""
    if not home:
        return ""
    try:
        data = json.loads((Path(home) / PIN_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    return str((data or {}).get("sha") or "").strip()


def pin_carriers(status_path=None, home=None):
    """One record binding the status stamp to the executing home's pin.

    F2 (#1061 c.7579250903). Returns ``{"status_sha", "home_sha", "home",
    "path", "ok", "detail"}``. A disagreement is named
    ``pin_carrier_disagreement`` and names both shas, so a reader does not
    have to open two files to learn which one moved.
    """
    path = Path(status_path) if status_path else state_root().parent / "status.json"
    record = {"status_sha": "", "home_sha": _home_pin_sha(home),
              "home": str(home or ""), "path": str(path),
              "ok": False, "detail": ""}
    try:
        record["status_sha"] = str((_read_status_json(path) or {})
                                   .get("head_sha") or "").strip()
    except (OSError, ValueError) as error:
        record["detail"] = f"the status carrier at {path} is unreadable ({error})"
        return record
    if not home:
        record["detail"] = "no executing home was named, so nothing binds the stamp"
        return record
    if not record["home_sha"]:
        record["detail"] = (f"the home {home} carries no readable pin, so no "
                            "carrier can bind the stamp")
        return record
    if not record["status_sha"]:
        record["detail"] = (f"the status carrier at {path} names no head_sha, so "
                            f"the stamp cannot be bound to {record['home_sha'][:12]}")
        return record
    if record["status_sha"] != record["home_sha"]:
        record["detail"] = ("pin_carrier_disagreement: the status stamp names "
                            f"{record['status_sha'][:12]}, the executing home "
                            f"pins {record['home_sha'][:12]} ({home})")
        return record
    record["ok"] = True
    record["detail"] = (f"{record['status_sha'][:12]} is both the stamp and the "
                        "executing home's pin")
    return record


def backoff_seconds(attempts, *, base=BACKOFF_BASE_SECONDS, cap=BACKOFF_CAP_SECONDS):
    """Exponential backoff from one failed attempt, capped, never negative."""
    if attempts <= 0:
        return 0
    return min(cap, base * (2 ** (attempts - 1)))


class Store:
    """Typed, SHA-stamped records under one root."""

    def __init__(self, root=None, sha=None, status_path=None, home=None):
        self.root = Path(root) if root else state_root()
        self._sha = sha
        self._status_path = status_path
        #: The home whose bytes will execute. Named, every record this store
        #: writes is bound to that home's pin as well as to the status stamp;
        #: a disagreement refuses the write (F2). Unset, the stamp is the only
        #: carrier, exactly as before - no existing caller changes meaning.
        self._home = home

    @property
    def sha(self):
        if self._sha is None:
            status = self._status_path or (self.root.parent / "status.json")
            self._sha = deployed_sha(status)
            if self._home:
                binding = pin_carriers(status, self._home)
                if not binding["ok"] and binding["home_sha"]:
                    raise PinCarrierDisagreement(binding["detail"])
        return self._sha

    def path(self, kind, item):
        if kind not in KINDS:
            raise StateRecordInvalid(f"unknown record kind: {kind!r}")
        if not SLUG_RE.match(str(item)):
            raise StateRecordInvalid(f"invalid item name: {item!r}")
        return self.root / kind / f"{item}.json"

    def _validate(self, kind, record):
        if kind not in SCHEMAS:
            raise StateRecordInvalid(f"unknown record kind: {kind!r}")
        schema = SCHEMAS[kind]
        missing = [key for key in schema["required"] if record.get(key) in (None, "")]
        if missing:
            raise StateRecordInvalid(f"{kind} record missing {', '.join(missing)}")
        state = record.get("state")
        if state not in schema["states"]:
            raise StateRecordInvalid(f"{kind} record has invalid state {state!r}")

    def write(self, kind, item, payload, *, exclusive=False):
        """Write one record atomically, stamped with the deployed SHA.

        ``exclusive=True`` creates the file with ``O_EXCL``: that is the claim
        lock, so two ticks cannot both believe they hold the same item.
        """
        record = dict(payload)
        record.update({"kind": kind, "item": str(item), "sha": self.sha, "at": _stamp()})
        self._validate(kind, record)
        path = self.path(kind, item)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(record, sort_keys=True)
        if exclusive:
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError as error:
                raise StateConflict(f"{item} already has a {kind} record") from error
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(data)
            return record
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(path)
        return record

    def read(self, kind, item):
        path = self.path(kind, item)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    def delete(self, kind, item):
        path = self.path(kind, item)
        if not path.exists():
            return False
        path.unlink()
        return True

    def records(self, kind):
        directory = self.root / kind
        out = []
        if not directory.is_dir():
            return out
        for path in sorted(directory.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(record, dict):
                out.append(record)
        return out

    # -- claims ---------------------------------------------------------

    def claim(self, item, *, dispatch, thread, ttl=CLAIM_TTL_SECONDS, now=None):
        """Take the item's lease, or raise ``StateConflict`` while one is live."""
        current = self.read(KIND_CLAIM, item)
        if current is not None:
            live = (current.get("state") == "claimed"
                    and _parse(current["expires_at"]) > _utc(now))
            if live:
                raise StateConflict(
                    f"{item} is claimed until {current['expires_at']} by #{current.get('dispatch')}")
            self.delete(KIND_CLAIM, item)
        started = _utc(now)
        return self.write(KIND_CLAIM, item, {
            "dispatch": dispatch,
            "thread": thread,
            "state": "claimed",
            "claimed_at": _stamp(started),
            "expires_at": _stamp(started + timedelta(seconds=ttl)),
            "attempts": int((current or {}).get("attempts") or 0) + 1,
            # The cap rides with the record that spends it, so a claim carrying
            # no hold can still be judged against the policy that made it.
            "cap": int((current or {}).get("cap") or MAX_ATTEMPTS),
        }, exclusive=True)

    def claim_live(self, item, now=None):
        record = self.read(KIND_CLAIM, item)
        if not record or record.get("state") != "claimed":
            return None
        return record if _parse(record["expires_at"]) > _utc(now) else None

    def live_claims(self, now=None):
        """Every lease still live, so a deploy can wait for a duty boundary (R4).

        Measured 2026-11-30 (#295 c.7266405738): the watch adopted a newly
        published pin at the start of a claim, so the code under a duty in
        flight changed mid-run (two "published driver changed during the
        dispatch" blocks, 00:55Z and 01:00Z). A live lease is the boundary's own
        definition: while one exists, no deploy may move the pin.
        """
        moment = _utc(now)
        live = []
        for record in self.records(KIND_CLAIM):
            if record.get("state") != "claimed" or not record.get("expires_at"):
                continue
            try:
                expired = _parse(record["expires_at"]) <= moment
            except ValueError:
                expired = False
            if not expired:
                live.append(record)
        return live

    def renew(self, item, *, ttl=CLAIM_TTL_SECONDS, now=None):
        """Extend a live lease from this moment; refuse to resurrect a lapsed one.

        A claim that has already expired is not renewed: the at-most-once claim
        is never quietly re-issued. Returns the renewed record, or ``None``
        when there is no live lease to extend.
        """
        record = self.read(KIND_CLAIM, item)
        if not record or record.get("state") != "claimed":
            return None
        try:
            if _parse(record["expires_at"]) <= _utc(now):
                return None
        except (ValueError, KeyError, TypeError):
            return None
        moment = _utc(now)
        record["claimed_at"] = _stamp(moment)
        record["expires_at"] = _stamp(moment + timedelta(seconds=ttl))
        record["renewed_at"] = _stamp(moment)
        return self.write(KIND_CLAIM, item, record)

    def release(self, item, state="released"):
        record = self.read(KIND_CLAIM, item)
        if record is None:
            return None
        record["state"] = state
        record["released_at"] = _stamp()
        return self.write(KIND_CLAIM, item, record)

    # -- holds and retries ----------------------------------------------

    def hold(self, item, reason, *, fingerprint="", attempts=0,
             cap=MAX_ATTEMPTS, dispatch=None, thread=None):
        """Hold an item terminally. Returns ``(record, first)``.

        The same cause is one state, not one event per tick: a repeat bumps
        ``observed`` and files nothing. A different fingerprint is a new cause
        and is recorded as one.
        """
        fingerprint = fingerprint or "unspecified"
        existing = self.read(KIND_HOLD, item)
        if existing is not None and existing.get("fingerprint") == fingerprint:
            existing["observed"] = int(existing.get("observed") or 1) + 1
            existing["observed_at"] = _stamp()
            return self.write(KIND_HOLD, item, existing), False
        return self.write(KIND_HOLD, item, {
            "reason": str(reason)[:400],
            "fingerprint": fingerprint,
            "state": "held",
            "attempts": int(attempts),
            "cap": int(cap),
            "dispatch": dispatch,
            "thread": thread,
            "observed": 1,
            "held_at": _stamp(),
            "mirror": "pending",
        }), True

    def held(self, item):
        return self.read(KIND_HOLD, item)

    def release_hold(self, item):
        """A hold ends when its cause moves; the item is claimable again."""
        return self.delete(KIND_HOLD, item)

    def failed_attempt(self, item, reason, *, fingerprint="", cap=MAX_ATTEMPTS,
                       dispatch=None, thread=None, now=None):
        """Count one failed attempt: back off, or hold terminally at the cap.

        Returns the claim record with ``terminal`` and ``next_attempt_at``, so
        the caller never has to recompute the policy.
        """
        current = self.read(KIND_CLAIM, item) or {}
        attempts = int(current.get("attempts") or 0) + 1
        if attempts >= int(cap):
            record, first = self.hold(item, reason, fingerprint=fingerprint,
                                      attempts=attempts, cap=cap,
                                      dispatch=dispatch, thread=thread)
            return dict(record, terminal=True, first=first, attempts=attempts)
        next_at = _stamp(_utc(now) + timedelta(seconds=backoff_seconds(attempts)))
        record = dict(current, attempts=attempts, state="claimed",
                      failed_reason=str(reason)[:400], next_attempt_at=next_at,
                      expires_at=_stamp(_utc(now) + timedelta(seconds=CLAIM_TTL_SECONDS)))
        record.pop("released_at", None)
        return dict(self.write(KIND_CLAIM, item, record), terminal=False)

    def exhaustion(self, item, cap=MAX_ATTEMPTS):
        """The spent attempts of an exhausted record, or ``None``.

        A10 (#295 c.7391603315, dot's audit c.7391481814): admission checked a
        hold and a backoff, never exhaustion. Measured offline at cebac587 and
        702a8fd8, a released record already at five attempts re-acquired (-> 6)
        and a failed park then held terminally at 7. The cap is therefore a
        property of the record, not of whichever hold file happens to survive
        it: a record at or past its cap is exhausted whether or not a hold
        stands beside it.
        """
        current = self.read(KIND_CLAIM, item) or self.read(KIND_DISPATCH, item) or {}
        try:
            spent = int(current.get("attempts") or 0)
            limit = int(current.get("cap") or cap)
        except (TypeError, ValueError):
            return None
        if spent >= limit:
            return {"attempts": spent, "cap": limit}
        return None

    def retry_ready(self, item, now=None):
        """False while a hold stands, an exhausted record is spent, or backoff runs."""
        if self.held(item) is not None:
            return False
        if self.exhaustion(item) is not None:
            return False
        current = self.read(KIND_CLAIM, item) or self.read(KIND_DISPATCH, item) or {}
        next_at = current.get("next_attempt_at")
        if not next_at:
            return True
        return _parse(next_at) <= _utc(now)

    # -- receipts and the mirror ---------------------------------------

    def receipt(self, item, state, *, dispatch=None, thread=None, detail=""):
        if state not in SCHEMAS[KIND_RECEIPT]["states"]:
            raise StateRecordInvalid(f"invalid receipt state: {state!r}")
        return self.write(KIND_RECEIPT, item, {
            "dispatch": dispatch,
            "thread": thread,
            "state": state,
            "detail": str(detail)[:400],
            "mirror": "pending",
        })

    def pending_mirror(self):
        """Local records GitHub has not been told about yet (the mirror's queue)."""
        out = []
        for kind in KINDS:
            out.extend(record for record in self.records(kind)
                       if record.get("mirror") == "pending")
        return out

    def mark_mirrored(self, kind, item, comment_id=None):
        record = self.read(kind, item)
        if record is None:
            return None
        record["mirror"] = "mirrored"
        record["mirror_comment"] = comment_id
        record["mirrored_at"] = _stamp()
        return self.write(kind, item, record)

    def summary(self):
        counts = {kind: len(self.records(kind)) for kind in KINDS}
        counts["held"] = len(self.records(KIND_HOLD))
        counts["sha"] = self.sha
        return counts


class ClaimRefused(StateError):
    """A claim this store refuses by name: a terminal hold or a live lease."""


class ClaimGate:
    """The store as the one claim authority (R3, #295 c.7267829759).

    Before this gate no live path imported the store, so a duty filed
    terminally could be claimed again by the next tick and two channels could
    take the same duty at once (census of 2026-11-29: the restart path filed 11
    acks/10 parks and the watch 16 acks/8 parks for the same dispatches). A
    directive on the tracker never bound the scan; only this record does.

    Every claim passes here first: a terminal HELD refuses the claim, and a
    live lease refuses a second claimant, so "one claimant per duty" is a
    property of the record rather than a statement of intent.
    """

    def __init__(self, store):
        self.store = store

    def acquire(self, item, *, dispatch=None, thread=None, ttl=CLAIM_TTL_SECONDS,
                now=None):
        held = self.store.held(item)
        if held:
            raise ClaimRefused(
                f"terminal HELD ({held.get('fingerprint') or 'unspecified'})")
        spent = self.store.exhaustion(item)
        if spent:
            # A10: the cap holds the duty even when the hold record is gone; a
            # claim at the cap is a sixth attempt on a five-attempt policy.
            raise ClaimRefused(
                f"attempts exhausted ({spent['attempts']}/{spent['cap']} spent): "
                "the record is not claimable until its cause is discharged")
        try:
            return self.store.claim(item, dispatch=dispatch or "", thread=thread or "",
                                    ttl=ttl, now=now)
        except StateConflict as error:
            raise ClaimRefused(f"a live claim already holds this duty ({error})") from error

    def renew(self, item, *, ttl=CLAIM_TTL_SECONDS, now=None):
        """Renew a live lease, or return ``None`` for a lapsed/absent one."""
        held = self.store.held(item)
        if held:
            return None
        record = self.store.claim_live(item, now=now)
        if record is None:
            return None
        return self.store.renew(item, ttl=ttl, now=now)

    def discharge(self, item, state, *, dispatch=None, thread=None, detail=""):
        """Record the outcome and release the lease: a receipt ends the claim."""
        receipt = self.store.receipt(item, state, dispatch=dispatch, thread=thread,
                                     detail=detail)
        self.store.release(item)
        return receipt

    def hold(self, item, reason, *, fingerprint="", dispatch=None, thread=None,
             attempts=0, cap=MAX_ATTEMPTS):
        """Terminal hold: refused for every later claim until it is released."""
        record = self.store.hold(item, reason, fingerprint=fingerprint,
                                 attempts=attempts, cap=cap, dispatch=dispatch,
                                 thread=thread)
        self.store.release(item)
        return record


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read the driver's C1 state store.")
    parser.add_argument("--root", default=None)
    parser.add_argument("--sha", default=None)
    parser.add_argument("command", choices=("summary", "list", "show", "holds", "mirror"),
                        nargs="?", default="summary")
    parser.add_argument("kind", nargs="?", choices=KINDS)
    parser.add_argument("item", nargs="?")
    args = parser.parse_args(argv)
    store = Store(root=args.root, sha=args.sha)
    try:
        if args.command == "summary":
            print(json.dumps(store.summary(), indent=2))
        elif args.command == "holds":
            print(json.dumps(store.records(KIND_HOLD), indent=2))
        elif args.command == "mirror":
            print(json.dumps(store.pending_mirror(), indent=2))
        elif args.command == "list":
            print(json.dumps(store.records(args.kind or KIND_CLAIM), indent=2))
        else:
            print(json.dumps(store.read(args.kind or KIND_CLAIM, args.item or ""), indent=2))
    except StateStampMissing as error:
        print(f"state store: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
