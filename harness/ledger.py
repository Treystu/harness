"""Append-only, hash-chained JSONL ledger of consent & participation events.

This is how the harness *proves* autonomy rather than asserting it: every
offer -> decision -> dispatch -> completion/deferral is recorded, each entry
hash-chained to the previous so the record is tamper-evident. The
participation report surfaces aggregate autonomy metrics, including a
degenerate-consent flag for when a consent gate has become theater (near-100%
acceptance is a warning, not a success).
"""
import hashlib
import json
import os
from pathlib import PurePath
import re
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from .errors import HarnessError
from .ledger_analytics import LedgerAnalytics
from .output import eprint


def _canon(entry):
    return json.dumps(entry, sort_keys=True, separators=(",", ":"))


# Fields the ledger assigns about the row itself. ``hash`` is the chain
# hash; ``receipt_id`` (#1108) is the receipt stamp -- by definition the
# row's own chain hash, so like ``hash`` it is assigned after the hash is
# computed and excluded from it at every recompute site.
_SELF_REFERENCE_FIELDS = ("hash", "receipt_id")

# Parsed ledger snapshots keyed by absolute path.  A chat request constructs
# several ledger handles; reloading and hash-verifying every retained segment
# for each one cost several seconds.  The signature covers every segment's
# dev/inode/size/mtime, so any external write or tamper forces a full reload.
_SNAPSHOT_CACHE = {}
_SNAPSHOT_LOCK = threading.Lock()


def require_intact_chain(ledger, surface):
    """Refuse work whose evidence ``ledger`` can no longer prove (#825).

    Load sets ``chain_broken`` when a line fails its hash or its shape and
    quarantines it, and ``verify()`` has always failed closed. Until now only
    read-only surfaces consulted that state, so a ledger that had detected
    tampering still accepted new evidence and work kept dispatching on top of
    it - which invalidates every promise resting on the record being provable.
    The refusal names the first bad sequence and the one action that makes the
    ledger writable again.

    Module-level so the dispatch path can ask the question of whatever ledger a
    caller supplied: a duck-typed stand-in without the state simply has nothing
    broken to report, while a real ledger's state is always consulted.
    """
    if not getattr(ledger, "chain_broken", False):
        return
    raise HarnessError(
        "the autonomy ledger's hash chain is broken at seq "
        f"{getattr(ledger, 'first_bad_seq', None)!r}: {surface} cannot be "
        "recorded as evidence on a chain that does not verify. Repair it "
        "first (`harness ledger repair`; archive the ledger directory "
        "beforehand, repair unlinks) and retry.")


LEDGER_MAX_BYTES = 10 * 1024 * 1024  # rotate the JSONL at 10 MB
LEDGER_KEEP_ROTATIONS = 3
# Matches ONLY the suffix _rotate_if_needed writes -- "%Y%m%dT%H%M%S.%f"
# (e.g. "20260923T123456.789012") appended after "<path>." -- so a human
# backup like "ledger.jsonl.bak-20260918-dogfood" is never mistaken for a
# chain segment (DF-LEDGER-1: such a file was loaded, its lines quarantined
# wholesale, and the chain reported broken).
_ROTATION_SUFFIX_RE = re.compile(r"^\d{8}T\d{6}\.\d{6}$")
# Contended-append retry budget: an append holds the lock for well under a
# millisecond, so 100 x 20ms only ever trips if a peer process is wedged.
_LOCK_ATTEMPTS = 100
_LOCK_RETRY_SECONDS = 0.02


class AutonomyLedger(LedgerAnalytics):
    """Append-only, hash-chained JSONL evidence ledger.

    Storage/integrity lifecycle lives here (append, hash chain, rotation,
    repair); the read-only analytics (participation_report) are mixed in
    from :mod:`harness.ledger_analytics` so all call sites keep their
    shape. One owner per concern: this module writes and proves the
    record; ledger_analytics reads it.
    """
    def __init__(self, path, caller=None):
        # A ledger path is a filesystem path, never a file descriptor or a
        # stand-in object. Measured 2026-12-11 (PR #1113's EBADF bisect):
        # a stub settings object whose ledger_path was a MagicMock reached
        # _load, whose open() interpreted the stand-in as fd 1
        # (int(MagicMock) == 1) and whose with-block then CLOSED the
        # process's stdout -- every later test in a single-process suite
        # run died with OSError [Errno 9] on print. Refuse non-path objects
        # at the boundary so a caller's stub fails here, by name, instead
        # of corrupting the process's standard streams.
        # isinstance against os.PathLike is NOT a sufficient check here:
        # a MagicMock's dynamic subclass grows a __fspath__ and passes it,
        # which is exactly the stand-in this guard exists to refuse. The
        # stdlib path types are str, bytes and pathlib.PurePath.
        if not isinstance(path, (str, bytes, PurePath)):
            raise TypeError(
                "ledger path must be a filesystem path (str, bytes or "
                f"pathlib path), got {type(path).__name__}")
        self.path = os.fspath(path)
        # Session authorship for the evidence loop (e.g. "cli",
        # "mcp:peer/1.0"): stamped onto every appended event unless the
        # call site names one explicitly. Unset (None) leaves history
        # untagged, exactly as before.
        self.caller = caller
        self._lock = threading.Lock()
        self._tail = []
        self._offered_task_ids = set()
        self._seq = 0
        self._prev_hash = None
        self._segmented = False
        # Reentrancy guard: suppress rotation-triggered compaction while a
        # compaction transaction is already in progress (#37).
        self._compacting = False
        # Count of corrupt/torn lines skipped at load (audit #8b: must exist
        # as a real attribute on every instance, clean load included).
        self.quarantined = 0
        # Soft integrity: True when load recomputed a hash/prev/seq break.
        self.chain_broken = False
        self.first_bad_seq = None
        # #336: compaction state. Citation pins are loaded from the retained
        # citation rows; manifests are the reviewed set the caller supplies.
        self.canary_error = None
        self.compaction_error = None
        self.citation_pins = set()
        self.compaction_manifests = set()
        self._path_offsets = {}
        self._verify_cache = None
        self.load_error = None
        self._load()
        self.citation_pins = {
            (entry.get("target_seq"), str(entry.get("target_hash")))
            for entry in self._tail
            if entry.get("event") == "citation"
            and entry.get("target_seq") is not None}
        self._rebuild_offered_task_ids()

    def _files_signature(self, paths=None):
        signature = []
        for source_path in (paths if paths is not None else self._ledger_paths()):
            try:
                st = os.stat(source_path)
                signature.append((source_path, st.st_dev, st.st_ino,
                                  st.st_size, st.st_mtime_ns))
            except OSError:
                signature.append((source_path, None))
        return tuple(signature)

    def _cache_current_snapshot(self):
        sig = self._files_signature()
        with _SNAPSHOT_LOCK:
            _SNAPSHOT_CACHE[os.path.abspath(self.path)] = {
                "signature": sig,
                "tail": list(self._tail),
                "seq": self._seq,
                "prev_hash": self._prev_hash,
                "segmented": self._segmented,
                "quarantined": self.quarantined,
                "chain_broken": self.chain_broken,
                "first_bad_seq": self.first_bad_seq,
                "path_offsets": dict(self._path_offsets),
                "verify": self._verify_cache,
            }

    def _invalidate_verify(self):
        self._verify_cache = None

    def _rebuild_offered_task_ids(self):
        """Index task IDs that have an offer event in the retained ledger."""
        self._offered_task_ids = {
            entry.get("task_id") for entry in self._tail
            if entry.get("event") == "offer"
            and isinstance(entry.get("task_id"), str)
        }

    @staticmethod
    def _unknown_task_id_error():
        return HarnessError(
            "unknown task_id: no prior offer is recorded in the ledger")

    def require_offered_task_id(self, task_id):
        """Fail closed unless the ledger already records this task's offer.

        MCP uses this before dispatching task-bound tools so an unknown ID is
        rejected before the tool can make another ledger write or call a
        provider. ``append`` repeats the check under the append lock.
        """
        if task_id is None:
            return
        with self._lock:
            with self._file_lock():
                self._rebase_under_lock()
                if (not isinstance(task_id, str) or not task_id
                        or task_id not in self._offered_task_ids):
                    raise self._unknown_task_id_error()

    def ensure_offered_task_id(self, task_id, *, model="(system)",
                               required=False, **fields):
        """Record a newly created internal task ID once, before its writers.

        External task references must use ``require_offered_task_id``. This
        helper is for entry points that create a new task locally, such as a
        consent-free apply or a generated plan ID.
        """
        if task_id is None:
            return None
        if not isinstance(task_id, str) or not task_id:
            raise self._unknown_task_id_error()
        with self._lock:
            with self._file_lock():
                self._rebase_under_lock()
                already_offered = task_id in self._offered_task_ids
        if already_offered:
            return None
        return self.append("offer", task_id=task_id, model=model,
                           required=required, **fields)

    def _rotated_paths(self):
        """Return retained ledger segments oldest-first, excluding the active
        file. Segment names are deliberately opaque to callers; the active
        file is always the final segment.

        Only names matching the exact rotation suffix the rotator writes
        qualify -- any other file sharing the ledger's prefix (a human
        backup, an editor swap file, an unrelated ``.jsonl.old``) is left
        alone rather than swept in as chain evidence (DF-LEDGER-1)."""
        directory = os.path.dirname(self.path) or "."
        base = os.path.basename(self.path)
        prefix = base + "."
        try:
            entries = os.listdir(directory)
        except OSError:
            entries = []
        names = []
        skipped = []
        # The ledger's own cross-process append lock (``_file_lock`` opens
        # ``self.path + '.lock'``). It matches the ledger's prefix by
        # construction and is created by this very class, so treating it as a
        # stray made every run that touches a ledger print a warning about
        # itself -- and a warning that always fires is one the operator learns
        # to ignore, which is the opposite of what the stray-file guard is for
        # (DF-LEDGER-1).
        own_lock = base + ".lock"
        for fn in sorted(entries):
            if not fn.startswith(prefix):
                continue
            if fn == own_lock:
                continue
            suffix = fn[len(prefix):]
            if _ROTATION_SUFFIX_RE.match(suffix):
                names.append(fn)
            else:
                skipped.append(fn)
        if skipped:
            eprint(f"[ledger] ignoring {len(skipped)} non-segment file(s) "
                   f"matching '{prefix}*' (not a rotation name): "
                   f"{', '.join(skipped)}")
        return [os.path.join(directory, fn) for fn in names]

    def segment_paths(self):
        """Active file plus retained segments, oldest first.

        Public because the trace reader spans the same set: the archive is the
        ledger's, and a second enumeration of the rotation names would be a
        second owner of what counts as a segment.
        """
        return self._ledger_paths()

    def _ledger_paths(self):
        return self._rotated_paths() + ([self.path] if os.path.exists(self.path) else [])

    def _rotate_if_needed(self):
        """Rotate the JSONL when it outgrows LEDGER_MAX_BYTES.

        Rotation is a segment operation, not a chain reset: verification and
        rebasing read retained segments oldest-first. A unique suffix avoids a
        same-second rotation overwriting evidence. Retention is explicit and
        bounded; operators needing a complete archive must copy segments out.
        """
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return []
        if size < LEDGER_MAX_BYTES:
            return []
        # Rotation names order the durable segments, so the name must move
        # forward even when the wall clock repeats or goes backwards. Never
        # reuse a suffix (os.replace would overwrite a sealed segment) and
        # never choose a suffix older than one already on disk.
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        latest = None
        prefix = os.path.basename(self.path) + "."
        for existing in self._rotated_paths():
            suffix = os.path.basename(existing)[len(prefix):]
            try:
                stamp_time = datetime.strptime(suffix, "%Y%m%dT%H%M%S.%f")
            except ValueError:
                continue
            if latest is None or stamp_time > latest:
                latest = stamp_time
        if latest is not None and now <= latest:
            now = latest + timedelta(microseconds=1)
        rotated = None
        for bump in range(1_000_000):
            stamp = (now + timedelta(microseconds=bump)).strftime("%Y%m%dT%H%M%S.%f")
            candidate = f"{self.path}.{stamp}"
            if not os.path.exists(candidate):
                rotated = candidate
                break
        if rotated is None:
            return []
        try:
            os.replace(self.path, rotated)
        except OSError:
            return []
        self._segmented = bool(self._rotated_paths())
        # Anchor the cut: the new active file opens with a chained event
        # naming the rotated file and its tip, so a fresh loader can tell
        # pruning from prefix tampering. Failure degrades to today's
        # behavior (an unmarked boundary), never to a lost append: the
        # rotation already happened, the evidence is safe either way.
        try:
            self._append_segment_anchor(os.path.basename(rotated))
        except OSError as e:
            eprint(f"[ledger] segment anchor not written: {e}")
        # #336: an old sealed segment is *evaluated*, never unlinked on size
        # alone. The caller compacts it outside the append locks.
        return self._rotated_paths()[:-LEDGER_KEEP_ROTATIONS]

    @contextmanager
    def _file_lock(self):
        """Cross-process append lock with bounded retry.

        Playtest finding: two harness processes running in parallel crashed
        each other with 'ledger is busy' on the first contended append -- the
        acquisition was try-once. Appends are sub-millisecond, so a short
        retry budget absorbs real contention without ever silently skipping
        an append (fail closed after the budget, never before)."""
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        lf = None
        try:
            lf = open(self.path + '.lock', 'a+b')
        except OSError:
            lf = None  # lock file unwritable: degrade to thread-lock-only
        if lf is not None:
            locked = False
            try:
                for _ in range(_LOCK_ATTEMPTS):
                    try:
                        try:
                            import msvcrt
                            lf.seek(0)
                            msvcrt.locking(lf.fileno(), msvcrt.LK_NBLCK, 1)
                        except ImportError:
                            import fcntl
                            # LOCK_NB: without it this blocks forever on
                            # POSIX and the retry budget above is dead code
                            # (Windows already uses LK_NBLCK).
                            fcntl.flock(lf.fileno(),
                                        fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError:
                        time.sleep(_LOCK_RETRY_SECONDS)
            finally:
                if not locked:
                    lf.close()
            if not locked:
                raise HarnessError(
                    f'ledger {self.path} is busy: another harness process '
                    f'held the lock for over {_LOCK_ATTEMPTS * _LOCK_RETRY_SECONDS:.0f}s')
        try:
            yield
        finally:
            if lf is not None:
                try:
                    try:
                        import msvcrt
                        lf.seek(0)
                        msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
                    except ImportError:
                        import fcntl
                        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                lf.close()

    def _persist(self, line):
        """Append one canonical line (caller holds the file lock).

        PLAT-parity: ``newline=""`` means the appended byte is always LF.
        The text-mode default would write CRLF on Windows, so the same
        chain would be two different evidence files on two platforms -- and
        a parity hash over the ledger would only ever match the machine
        that produced it.
        """
        with open(self.path, 'a', encoding='utf-8', newline='') as f:
            f.write(line + chr(10))
            f.flush()
            os.fsync(f.fileno())  # torn-line resistance: never lose the tail
        try:
            st = os.stat(self.path)
            self._path_offsets[self.path] = (st.st_dev, st.st_ino, st.st_size)
        except OSError:
            pass

    def _append_segment_anchor(self, rotated_name):
        """Open the fresh active file with a chained boundary record.

        Caller must hold both locks (only _rotate_if_needed calls this,
        itself called from append under both locks). The anchor chains
        normally -- seq tip+1, prev_hash tip -- so rotation never forks
        the chain; it additionally names the moved file and its tip.
        """
        tip_seq, tip_hash = self._seq, self._prev_hash
        entry = {
            "seq": tip_seq + 1,
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": "segment",
            "task_id": None,
            "prev_hash": tip_hash,
            "rotated": rotated_name,
            "tip_seq": tip_seq,
            "tip_hash": tip_hash,
        }
        body = dict(entry)
        body["hash"] = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
        self._tail.append(body)
        self._seq = body["seq"]
        self._prev_hash = body["hash"]
        self._invalidate_verify()
        self._persist(_canon(body))

    def _load(self):
        paths = self._ledger_paths()
        sig = self._files_signature(paths)
        with _SNAPSHOT_LOCK:
            cached = _SNAPSHOT_CACHE.get(os.path.abspath(self.path))
        if cached is not None and cached.get("signature") == sig:
            for source_path in paths:
                try:
                    with open(source_path, "rb"):
                        pass
                except OSError as exc:
                    # The stat signature can match while the file is no longer
                    # readable. Never serve a cached snapshot across that I/O
                    # error, and never cache the failed load as valid empty.
                    self.load_error = f"{type(exc).__name__}: {exc}"
                    self._verify_cache = (False, None)
                    return
            self._tail = list(cached["tail"])
            self._seq = cached["seq"]
            self._prev_hash = cached["prev_hash"]
            self._segmented = cached["segmented"]
            self.quarantined = cached["quarantined"]
            self.chain_broken = cached["chain_broken"]
            self.first_bad_seq = cached["first_bad_seq"]
            self._path_offsets = dict(cached["path_offsets"])
            self._verify_cache = cached.get("verify")
            return
        self._segmented = len(paths) > 1 or bool(self._rotated_paths())
        self.chain_broken = False
        self.load_error = None
        load_failed = False
        expected_prev = None
        broken_at = []
        self._path_offsets = {}
        for source_path in paths:
            offset = 0
            dev = ino = None
            try:
                with open(source_path, "rb") as f:
                    st = os.fstat(f.fileno())
                    dev, ino = st.st_dev, st.st_ino
                    for raw_line in f:
                        offset += len(raw_line)
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        try:
                            entry = json.loads(line)
                            if (not isinstance(entry, dict) or "seq" not in entry
                                    or "hash" not in entry):
                                raise ValueError("entry missing seq/hash")
                            if not isinstance(entry["seq"], int) or entry["seq"] < 0:
                                raise ValueError("seq must be a non-negative int")
                            if self._tail and entry["seq"] <= self._tail[-1]["seq"]:
                                raise ValueError("seq out of order")
                            body = {k: v for k, v in entry.items()
                                    if k not in _SELF_REFERENCE_FIELDS}
                            recomputed = hashlib.sha256(
                                _canon(body).encode("utf-8")).hexdigest()
                            if recomputed != entry["hash"]:
                                raise ValueError("hash mismatch")
                            if (expected_prev is not None
                                    and entry.get("prev_hash") != expected_prev):
                                # #336: a compaction checkpoint covers an omitted
                                # run, and it sits at the live tip -- so the break
                                # is judged after the whole ledger is read. A
                                # segment anchor must still chain to the loaded
                                # tip: an out-of-order segment is a break.
                                broken_at.append(len(self._tail))
                        except (ValueError, TypeError):
                            # Quarantine the damage, keep the intact prefix, and
                            # flag the break so verify never silently passes.
                            self.quarantined = getattr(self, "quarantined", 0) + 1
                            self.chain_broken = True
                            if self.first_bad_seq is None:
                                try:
                                    self.first_bad_seq = entry.get("seq")
                                except Exception:
                                    self.first_bad_seq = -1
                            eprint(f"[ledger] corrupt line quarantined in {source_path}; "
                                   "run `harness ledger verify` for status.")
                            continue
                        self._tail.append(entry)
                        self._seq = entry["seq"]
                        self._prev_hash = entry["hash"]
                        expected_prev = entry["hash"]
            except OSError as exc:
                self.load_error = f"{type(exc).__name__}: {exc}"
                load_failed = True
                continue
            if dev is not None:
                self._path_offsets[source_path] = (dev, ino, offset)
        self._apply_gap_breaks(broken_at)
        if load_failed:
            # Never cache an I/O-failed read as a valid empty snapshot, and
            # never report verification success for a sink that was unreadable.
            self._verify_cache = (False, None)
            return
        if self.chain_broken:
            self._verify_cache = (False, self.first_bad_seq)
        elif (self._tail and not self._segmented
              and self._tail[0].get("prev_hash") is not None):
            self._verify_cache = (False, self._tail[0].get("seq"))
        else:
            self._verify_cache = (True, None)
        self._cache_current_snapshot()

    def _checkpoint_entries(self):
        return [entry for entry in self._tail
                if entry.get("event") == "compaction_checkpoint"]

    def _gap_runs(self):
        """Signed drop runs, from checkpoints this install's key verifies."""
        from . import ledger_compaction as compaction

        key = compaction.existing_signing_key()
        if not key:
            return []  # fail closed: unsigned coverage crosses nothing
        return compaction.gap_runs(self._checkpoint_entries(), key)

    def _apply_gap_breaks(self, broken_at):
        """Clear a linkage break only when a signed run covers the gap."""
        if not broken_at:
            return
        runs = self._gap_runs()
        for index in broken_at:
            entry = self._tail[index]
            previous = self._tail[index - 1] if index else None
            if previous is not None and self._crosses(previous, entry, runs):
                continue
            self.chain_broken = True
            if self.first_bad_seq is None:
                self.first_bad_seq = entry.get("seq")
        if self.chain_broken:
            eprint("[ledger] chain linkage broken outside any signed "
                   "compaction coverage; run `harness ledger verify`.")

    @staticmethod
    def _crosses(previous, entry, runs):
        from . import ledger_compaction as compaction

        return compaction.crosses_gap(previous.get("seq"),
                                      previous.get("hash"), entry, runs)

    def _refresh_citation_pins(self):
        """Re-derive citation pins from every retained segment on disk.

        ``citation_pins`` was populated only at load and by this instance's
        own ``pin_citation`` calls, so a citation another open instance
        appended was invisible here. A sweep from the older instance then
        deleted a cited row. Re-reading the segments before a sweep, and for
        every entry the rebase picks up, keeps the pin set honest (#683 row 38).
        """
        pins = set(self.citation_pins)
        for source_path in self._ledger_paths():
            try:
                with open(source_path, encoding="utf-8") as stream:
                    for line in stream:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            entry = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        if (not isinstance(entry, dict)
                                or entry.get("event") != "citation"
                                or entry.get("target_seq") is None):
                            continue
                        pins.add((entry["target_seq"],
                                  str(entry.get("target_hash"))))
            except OSError:
                continue
        self.citation_pins = pins
        return pins

    def sweep_compaction(self, segments=None):
        """Evaluate old sealed segments; compaction is the only way out."""
        if self._compacting:
            return []
        self._compacting = True
        try:
            self._refresh_citation_pins()
            targets = (self._rotated_paths()[:-LEDGER_KEEP_ROTATIONS]
                       if segments is None else list(segments))
            return [self._compact_old_segment(path) for path in targets]
        finally:
            self._compacting = False

    def _compact_old_segment(self, path):
        """Archive, checkpoint and switch one segment -- or leave it intact."""
        from . import ledger_compaction as compaction

        checkpoints = self._checkpoint_entries()
        previous = checkpoints[-1].get("hash") if checkpoints else None
        archive_dir = os.path.join(os.path.dirname(self.path) or ".",
                                   "ledger-archive")
        try:
            return compaction.compact_segment(
                path, archive_dir=archive_dir,
                ledger_id=os.path.basename(self.path),
                evaluated_at=datetime.now(timezone.utc),
                previous_checkpoint_hash=previous,
                key=compaction.load_or_create_signing_key(),
                append_checkpoint=lambda checkpoint: self.append(
                    "compaction_checkpoint", **checkpoint),
                manifests=self.compaction_manifests,
                pins=self.citation_pins)
        except (OSError, HarnessError) as exc:
            self.compaction_error = str(exc)
            eprint("[ledger] compaction left {} intact: {}".format(
                os.path.basename(path), exc))
            return {"compacted": False, "reason": str(exc)}

    def pin_citation(self, seq, entry_hash, *, source):
        """Prospective citation: a relied-on row becomes permanently pinned."""
        entry = self.append("citation", target_seq=int(seq),
                            target_hash=str(entry_hash), source=str(source))
        self.citation_pins.add((int(seq), str(entry_hash)))
        return entry

    def evidence_rows(self):
        """The shared evidence reader: canaries and their children excluded."""
        from .ledger_canary import evidence_rows

        return evidence_rows(self)

    def run_canaries(self, **kwargs):
        from .ledger_canary import run_canaries

        return run_canaries(self, **kwargs)

    def _rebase_under_lock(self):
        """Advance this instance past events other processes appended.

        The append lock serializes *writes*, not *chain state*: without this
        rebase, two harness processes that loaded the ledger together both
        append from the same prev_hash and fork the chain at the second
        line (observed live as duplicate seq 812-814 from a parallel bench
        run).  Byte offsets skip the already-read prefix, so an append reads
        only new bytes instead of re-parsing the whole retained archive.
        """
        last_seq = self._tail[-1]["seq"] if self._tail else 0
        last_hash = self._tail[-1]["hash"] if self._tail else None
        changed = False
        for source_path in self._ledger_paths():
            try:
                st = os.stat(source_path)
            except OSError:
                continue
            dev, ino, size = st.st_dev, st.st_ino, st.st_size
            known = self._path_offsets.get(source_path)
            if known is not None and known[0] == dev and known[1] == ino:
                offset = min(known[2], size)
            else:
                # A rotated segment may be the same inode under a new name.
                offset = None
                for other, pos in self._path_offsets.items():
                    if other != source_path and pos[0] == dev and pos[1] == ino:
                        offset = min(pos[2], size)
                        break
                if offset is None:
                    offset = 0
            if offset >= size:
                self._path_offsets[source_path] = (dev, ino, size)
                continue
            try:
                with open(source_path, "rb") as f:
                    f.seek(offset)
                    data = f.read()
            except OSError:
                continue
            pos = offset
            for raw_line in data.splitlines(keepends=True):
                if not raw_line.endswith(b"\n"):
                    # A partially written line is not evidence yet; read it
                    # again once the writer finishes the append.
                    break
                pos += len(raw_line)
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    if (not isinstance(entry, dict) or "seq" not in entry
                            or "hash" not in entry):
                        raise ValueError("entry missing seq/hash")
                except (ValueError, TypeError):
                    continue  # torn line: quarantine policy applies at next load
                if entry["seq"] > last_seq:
                    self._tail.append(entry)
                    changed = True
                    if (entry.get("event") == "offer"
                            and isinstance(entry.get("task_id"), str)):
                        self._offered_task_ids.add(entry["task_id"])
                    if (entry.get("event") == "citation"
                            and entry.get("target_seq") is not None):
                        # Another instance's citation must pin here too,
                        # or this instance's next sweep deletes a row
                        # the ledger has already relied on.
                        self.citation_pins.add((
                            entry["target_seq"],
                            str(entry.get("target_hash"))))
                    last_seq = entry["seq"]
                    last_hash = entry["hash"]
            self._path_offsets[source_path] = (dev, ino, pos)
        if changed:
            self._seq = last_seq
            self._prev_hash = last_hash
            self._invalidate_verify()
        else:
            self._seq = last_seq
            self._prev_hash = last_hash

    def require_intact_chain(self, surface):
        """Refuse work whose evidence this ledger can no longer prove."""
        require_intact_chain(self, surface)

    def append(self, event, task_id=None, *, stamp_receipt=False, **fields):
        # receipt_id is ledger-assigned (see _SELF_REFERENCE_FIELDS): a
        # caller-supplied value is dropped, never carried, so the only
        # receipt id a row can hold is its own chain hash.
        fields.pop("receipt_id", None)
        entry = {
            "seq": self._seq + 1,
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event,
            "task_id": task_id,
            "prev_hash": self._prev_hash,
        }
        if self.caller is not None:
            entry.setdefault("caller", self.caller)
        entry.update(fields)
        body = dict(entry)
        body["hash"] = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
        with self._lock:
            with self._file_lock():
                # Rebase AFTER the file lock is held: rebasing before it
                # raced another process's append between the read and the
                # lock, which is exactly the fork the rebase exists to
                # prevent.
                # #825: the single funnel every writer passes through. The
                # check runs before the rebase so a broken chain refuses
                # without mutating memory, and again after it so damage this
                # ledger only now read from disk refuses too.
                self.require_intact_chain(f"the {event!r} entry")
                self._rebase_under_lock()
                self.require_intact_chain(f"the {event!r} entry")
                if (task_id is not None and event != "offer"
                        and (not isinstance(task_id, str) or not task_id
                             or task_id not in self._offered_task_ids)):
                    raise self._unknown_task_id_error()
                body.pop("hash", None)  # recompute over the rebased seq/prev_hash only
                body["seq"] = self._seq + 1
                body["prev_hash"] = self._prev_hash
                body["hash"] = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
                if stamp_receipt:
                    # #1108: the receipt id IS this row's own chain hash.
                    # Assigned after the hash exists and excluded from it
                    # (see _SELF_REFERENCE_FIELDS), so verification of the
                    # row still recomputes exactly the stamped value.
                    body["receipt_id"] = body["hash"]
                was_verified_ok = self._verify_cache == (True, None)
                self._tail.append(body)
                if event == "offer" and isinstance(task_id, str):
                    self._offered_task_ids.add(task_id)
                self._seq = body["seq"]
                self._prev_hash = body["hash"]
                self._invalidate_verify()
                # Persist first. Rotating before this write would move the
                # old file away and leave the new active segment containing a
                # line whose predecessor is not loaded by a fresh instance.
                self._persist(_canon(body))
                old_segments = self._rotate_if_needed()
                if was_verified_ok and not self.chain_broken:
                    self._verify_cache = (True, None)
                self._cache_current_snapshot()
        if old_segments and not self._compacting:
            self._compacting = True
            try:
                self.sweep_compaction(old_segments)
            finally:
                self._compacting = False
        return body

    def entries(self):
        return list(self._tail)

    def tail(self, n=20):
        return self._tail[-n:]

    def _valid_prefix_len(self):
        """Length of the longest valid hash-chain prefix. ONE walk, consumed
        by both verify() and repair() so the two can never disagree about
        what 'valid' means."""
        runs = self._gap_runs()
        prev = None
        last_seq = None
        for i, e in enumerate(self._tail):
            if last_seq is not None and e.get("seq") <= last_seq:
                return i
            body = {k: v for k, v in e.items()
                    if k not in _SELF_REFERENCE_FIELDS}
            # If old segments were pruned, the first retained entry has an
            # unverifiable predecessor. Accept that one external anchor, but
            # validate every link and hash after it. An unsegmented ledger still
            # requires the normal genesis prev_hash=None check.
            if i == 0 and self._segmented and body.get("prev_hash") is not None:
                prev = body.get("prev_hash")
            elif body.get("prev_hash") != prev:
                # #336: an omitted run is valid only when a signed coverage
                # run's boundaries match both neighbours.
                if i == 0 or not self._crosses(self._tail[i - 1], e, runs):
                    return i
            calc = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
            if calc != e["hash"]:
                return i
            prev = e["hash"]
            last_seq = e["seq"]
        return len(self._tail)

    def verify(self):
        """Recompute the hash chain. Returns (ok, first_bad_seq_or_None).

        A load that quarantined torn/tampered lines fails closed: the memory
        prefix may be intact, but the on-disk evidence does not check out.
        The result is memoized until this instance's chain state changes.
        """
        if self._verify_cache is not None:
            return self._verify_cache
        n = self._valid_prefix_len()
        if n != len(self._tail):
            result = (False, self._tail[n]["seq"])
        elif getattr(self, "chain_broken", False):
            result = (False, getattr(self, "first_bad_seq", None))
        else:
            result = (True, None)
        self._verify_cache = result
        return result

    def _segment_bounds(self):
        """Per-file evidence inventory, oldest segment first.

        Re-reads the retained segment files (cheap: only verify/status
        paths call this) so the report reflects disk, not memory. Blank
        and corrupt lines are skipped exactly like _load skips them.
        """
        bounds = []
        for source_path in self._ledger_paths():
            first_seq = last_seq = first_prev = tip_hash = None
            opens_with_segment = False
            seen_valid = False
            count = 0
            try:
                with open(source_path, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            entry = json.loads(line)
                            if (not isinstance(entry, dict)
                                    or "seq" not in entry
                                    or "hash" not in entry):
                                raise ValueError("entry missing seq/hash")
                        except (ValueError, TypeError):
                            continue
                        if not seen_valid:
                            seen_valid = True
                            first_seq = entry["seq"]
                            first_prev = entry.get("prev_hash")
                            opens_with_segment = entry.get("event") == "segment"
                        last_seq = entry["seq"]
                        tip_hash = entry["hash"]
                        count += 1
            except OSError:
                continue
            bounds.append({"path": os.path.basename(source_path),
                           "entries": count, "first_seq": first_seq,
                           "last_seq": last_seq, "first_prev": first_prev,
                           "tip_hash": tip_hash,
                           "opens_with_segment_event": opens_with_segment})
        return bounds

    def chain_status(self):
        """Honest chain verdict: validity PLUS retention shape.

        verify() answers "do the retained links check out"; this answers
        the operator's real question -- "am I looking at a complete
        genesis chain or a valid suffix of a pruned one". A pruned prefix
        reports pruned=True with its cut seq; it never masquerades as
        genesis, and tampering still fails ok=False either way.
        """
        ok, bad = self.verify()
        bounds = self._segment_bounds()
        first_retained = self._tail[0]["seq"] if self._tail else None
        # Continuity from genesis: the first nonempty segment must open
        # with prev_hash None, and every later segment must open exactly
        # on the previous segment's tip (the anchor events make this
        # checkable). Anything else is a pruned -- or deleted -- prefix,
        # reported explicitly instead of masquerading as genesis.
        complete, prev_tip, started = True, None, False
        for b in bounds:
            if not b["entries"]:
                continue
            if not started:
                if b["first_prev"] is not None:
                    complete = False
                started = True
            elif b["first_prev"] != prev_tip:
                complete = False
            prev_tip = b["tip_hash"]
        pruned = started and not complete
        runs = self._gap_runs()
        covered = [{"first_seq": run["first_seq"], "last_seq": run["last_seq"],
                    "checkpoint_seq": run["checkpoint_seq"]}
                   for run in runs]
        return {"ok": ok, "first_bad_seq": bad,
                # #336: an omission signed by a checkpoint is not the same as
                # a pruned prefix whose contents are unknown.
                "checkpoint_covered": covered,
                "pruned_reason": ("checkpoint" if covered else
                                  ("unsegmented_prefix" if pruned else None)),
                "canary_error": self.canary_error,
                "compaction_error": self.compaction_error,
                "segmented": len(bounds) > 1, "segments": bounds,
                "first_retained_seq": first_retained, "pruned": pruned,
                "entries": len(self._tail),
                "quarantined": getattr(self, "quarantined", 0),
                "chain_broken_on_load": bool(getattr(self, "chain_broken", False))}

    def _rewrite_file(self, source_path, entries):
        """Atomically replace one segment file with the given valid entries
        (tmp + fsync + replace, so a crash never leaves half a segment)."""
        tmp = self.path + ".repair.tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            for e in entries:
                f.write(_canon(e) + chr(10))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, source_path)

    def defer_stats(self, window=500):
        """Operator view of WHY runs deferred, over the last ``window`` entries.

        Structured panels record the defer decision on the run's 'complete'
        row (``agreement='unknown'`` marks a lost/unparseable judge -- the
        panel votes existed but produced no verdict); mid-task deferrals and
        consent outcomes are recorded as their own ledger events. Surfaced so
        an operator sees failure modes in aggregate instead of paging through
        run files (the Sep-2026 SCMessenger handoff review's ask).
        Returns a JSON-safe dict; deterministic for a given ledger.
        """
        recent = self._tail[-int(window):] if window else list(self._tail)
        panel_runs = deferred = 0
        agreements = defaultdict(int)
        midtask = defaultdict(int)      # defer_midtask category -> count
        consent = defaultdict(int)      # consent event -> count
        status_deferred = 0
        for e in recent:
            ev = e.get("event")
            if ev == "complete" and e.get("event_note") == "panel_judge":
                panel_runs += 1
                a = str(e.get("agreement") or "unknown")
                agreements[a] += 1
                if a == "unknown":
                    deferred += 1
            elif ev == "defer_midtask":
                midtask[str(e.get("category") or "unspecified")] += 1
            elif isinstance(ev, str) and ev.startswith("consent_"):
                consent[ev] += 1
            elif ev == "model_result" and e.get("status") == "deferred":
                status_deferred += 1
        by_consent = sum(consent.get(k, 0) for k in
                         ("consent_defer", "consent_renew_defer", "consent_decline"))
        by_midtask = sum(midtask.values())
        return {
            "window": len(recent),
            "panel_runs": panel_runs,
            "panel_deferred": deferred,
            "panel_defer_rate": (round(deferred / panel_runs, 3)
                                 if panel_runs else None),
            "agreements": dict(sorted(agreements.items())),
            "defer_midtask_by_category": dict(sorted(midtask.items())),
            "defer_midtask_total": by_midtask,
            "consent_by_outcome": dict(sorted(consent.items())),
            "consent_blocked_total": by_consent,
            "model_status_deferred": status_deferred,
            "defer_total": deferred + by_midtask + by_consent,
        }

    def repair(self):
        """Truncate the invalid tail, preserving healthy segments as files.

        Repair is destructive to the invalid tail only: the segment file
        holding the first bad entry is rewritten to its valid prefix (or
        unlinked when nothing in it survives), every newer segment file is
        unlinked, and every older segment file is left byte-identical --
        collapsing healthy segments would destroy the boundary anchors
        that tell pruning from tampering. A healthy ledger is a no-op
        (callers should still archive the directory first: repair unlinks).
        Returns (kept, dropped).
        """
        with self._lock:
            with self._file_lock():
                kept = self._tail[:self._valid_prefix_len()]
                dropped = len(self._tail) - len(kept)
                # Load-time quarantine can remove damage from memory without
                # touching disk; treat those lines as repair-dropped too.
                quarantined = int(getattr(self, "quarantined", 0) or 0)
                if not dropped and not quarantined:
                    return len(kept), 0
                # Unsegmented heal: rewrite the single active file to the kept
                # prefix (this also removes quarantined torn tails).
                if kept and quarantined and not dropped and not self._segmented:
                    self._rewrite_file(self.path, kept)
                    self._tail = kept
                    self._rebuild_offered_task_ids()
                    self._seq = kept[-1]["seq"]
                    self._prev_hash = kept[-1]["hash"]
                    self.chain_broken = False
                    self.quarantined = 0
                    self.first_bad_seq = None
                    self._verify_cache = (True, None)
                    self._cache_current_snapshot()
                    return len(kept), quarantined
                # Segmented: keep the existing per-file cut mapping so older
                # segment files stay byte-identical. Fall through even when
                # memory dropped==0 (quarantine already removed the damage
                # from the tail); the walk drops the unmatched disk line.
                dropped = dropped or quarantined
                if not kept:
                    # Nothing survives: reset to an empty active file and
                    # drop every rotated segment (today's behavior).
                    self._rewrite_file(self.path, [])
                    for segment in self._rotated_paths():
                        try:
                            os.unlink(segment)
                        except OSError:
                            pass
                    self._tail, self._seq, self._prev_hash = [], 0, None
                    self._rebuild_offered_task_ids()
                    self._segmented = False
                    self.chain_broken = False
                    self.quarantined = 0
                    self.first_bad_seq = None
                    self._verify_cache = (True, None)
                    self._cache_current_snapshot()
                    return 0, dropped or quarantined
                # Map the kept prefix back onto segment files, oldest
                # first. Files before the cut are byte-identical (never
                # rewritten); the cut file is truncated to its kept
                # prefix; newer files are unlinked. Torn lines are
                # matched exactly like _load matches them, so quarantine
                # skips never shift the cut.
                remaining = list(kept)
                cut_done = False
                for source_path in self._ledger_paths():
                    if cut_done:
                        try:
                            os.unlink(source_path)
                        except OSError:
                            pass
                        continue
                    mine = []
                    try:
                        with open(source_path, encoding="utf-8") as f:
                            lines = f.read().splitlines()
                    except OSError:
                        continue
                    cut_here = False
                    for line in lines:
                        if not remaining:
                            cut_here = True
                            break
                        text = line.strip()
                        if not text:
                            continue
                        try:
                            entry = json.loads(text)
                            if (not isinstance(entry, dict)
                                    or "seq" not in entry
                                    or "hash" not in entry):
                                raise ValueError("entry missing seq/hash")
                        except (ValueError, TypeError):
                            continue
                        if entry["seq"] == remaining[0]["seq"] and \
                                entry["hash"] == remaining[0]["hash"]:
                            mine.append(remaining.pop(0))
                        else:
                            cut_here = True
                            break
                    if cut_here:
                        if mine:
                            self._rewrite_file(source_path, mine)
                        else:
                            try:
                                os.unlink(source_path)
                            except OSError:
                                pass
                        cut_done = True
                    # else: file fully kept -- untouched, byte-identical.
                self._tail = kept
                self._rebuild_offered_task_ids()
                self._seq = kept[-1]["seq"] if kept else 0
                self._prev_hash = kept[-1]["hash"] if kept else None
                # A repaired chain starting mid-history is still a
                # suffix, not genesis: recompute the flag from content,
                # or verify() would call the next load tampered.
                self._segmented = bool(kept) and \
                    kept[0].get("prev_hash") is not None
                self.chain_broken = False
                self.quarantined = 0
                self.first_bad_seq = None
                self._verify_cache = None
                self._cache_current_snapshot()
        return len(kept), dropped or quarantined

