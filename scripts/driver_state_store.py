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
#: A claim whose holder has not heart-beaten for this long MAY be an orphan, but
#: staleness alone is never a reclaim: the holder's identity must also be
#: provably dead (see :func:`pid_alive`). Two conditions, both required.
ORPHAN_HEARTBEAT_SECONDS = 120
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


def pid_alive(pid):
    """Whether a process id is alive: ``True``, ``False``, or ``None`` unknown.

    ``None`` is not dead. A reclaim needs a positive reading that the holder is
    gone, so an access denial or an unreadable platform answer refuses the
    reclaim instead of licensing it - the failure mode being guarded is two
    claimants on one duty, which no timer justifies.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)
        except (AttributeError, OSError):
            return None
        if handle:
            kernel32.CloseHandle(handle)
            return True
        # 87 = ERROR_INVALID_PARAMETER: no such process. Anything else (5 =
        # access denied) is not a death certificate.
        return False if ctypes.get_last_error() == 87 else None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _hostname():
    try:
        import socket
        return socket.gethostname()[:64]
    except (OSError, AttributeError):
        return ""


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


def backoff_seconds(attempts, *, base=BACKOFF_BASE_SECONDS, cap=BACKOFF_CAP_SECONDS):
    """Exponential backoff from one failed attempt, capped, never negative."""
    if attempts <= 0:
        return 0
    return min(cap, base * (2 ** (attempts - 1)))


class Store:
    """Typed, SHA-stamped records under one root."""

    def __init__(self, root=None, sha=None, status_path=None):
        self.root = Path(root) if root else state_root()
        self._sha = sha
        self._status_path = status_path

    @property
    def sha(self):
        if self._sha is None:
            status = self._status_path or (self.root.parent / "status.json")
            self._sha = deployed_sha(status)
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
            # The holder's identity, so a lease whose owner died can be
            # reclaimed on evidence instead of on the TTL alone.
            "holder": {
                "pid": os.getpid(),
                "host": _hostname(),
                "heartbeat_at": _stamp(started),
            },
        }, exclusive=True)

    def orphan_holder(self, item, *, now=None, alive=None,
                      heartbeat_seconds=ORPHAN_HEARTBEAT_SECONDS):
        """The dead holder of ``item``'s claim, or ``None`` when not provable.

        Both conditions are required: (a) the recorded holder's identity is
        present, and (b) the platform says that pid is dead **and** its
        heartbeat is older than ``heartbeat_seconds``. A claim with no holder,
        an unreadable pid, or a holder whose liveness cannot be read is never an
        orphan - unknown is not dead.
        """
        record = self.read(KIND_CLAIM, item)
        if not record or record.get("state") != "claimed":
            return None
        holder = record.get("holder")
        if not isinstance(holder, dict) or not holder.get("pid"):
            return None
        beat = holder.get("heartbeat_at") or ""
        if not beat:
            return None
        try:
            age = (_utc(now) - _parse(beat)).total_seconds()
        except (TypeError, ValueError):
            return None
        if age < heartbeat_seconds:
            return None
        check = pid_alive if alive is None else alive
        if check(holder.get("pid")) is not False:
            return None
        return record

    def reclaim_orphan(self, item, *, now=None, alive=None,
                       heartbeat_seconds=ORPHAN_HEARTBEAT_SECONDS,
                       dispatch=None, thread=None):
        """Release a provably orphaned claim and receipt the reclamation.

        The receipt names the previous holder, so a reclamation is auditable and
        never silent. Returns the receipt, or ``None`` when nothing was proven.
        """
        orphan = self.orphan_holder(item, now=now, alive=alive,
                                    heartbeat_seconds=heartbeat_seconds)
        if orphan is None:
            return None
        holder = orphan.get("holder") or {}
        detail = ("reclaimed-orphan-lease: previous holder "
                  f"pid={holder.get('pid')} host={holder.get('host') or 'unknown'} "
                  f"dispatch=#{orphan.get('dispatch')} "
                  f"heartbeat_at={holder.get('heartbeat_at')} "
                  f"claimed_at={orphan.get('claimed_at')} (holder provably gone)")
        receipt = self.receipt(item, "deferred",
                               dispatch=dispatch or orphan.get("dispatch"),
                               thread=thread or orphan.get("thread"),
                               detail=detail)
        self.delete(KIND_CLAIM, item)
        return receipt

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

    def retry_ready(self, item, now=None):
        """False while a hold stands or the last failure's backoff has not elapsed."""
        if self.held(item) is not None:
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
        try:
            return self.store.claim(item, dispatch=dispatch or "", thread=thread or "",
                                    ttl=ttl, now=now)
        except StateConflict as error:
            # A lease whose holder is provably gone is reclaimed here, with a
            # receipt naming it; a live holder is refused exactly as before.
            reclaimed = self.store.reclaim_orphan(item, now=now, dispatch=dispatch,
                                                  thread=thread)
            if reclaimed is None:
                raise ClaimRefused(
                    f"a live claim already holds this duty ({error})") from error
            try:
                return self.store.claim(item, dispatch=dispatch or "",
                                        thread=thread or "", ttl=ttl, now=now)
            except StateConflict as again:
                raise ClaimRefused(
                    f"a live claim already holds this duty ({again})") from again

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
