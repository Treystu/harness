"""One scheduled checkpoint for the staged oversight cutover."""

import argparse
import base64
import ctypes
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path

from driver_core import gui_dispatch, osal as driver_osal, session_registry, store_dispatch
from driver_core.audit import AuditLog
from driver_core.activation import control_path

from . import claim_receipt
from . import driver_runtime_home
from . import driver_state_store
from . import freebuff_queue
from . import standing_prompts
from .lane_manifest import (
    CONTINUATION, LaneIdentityError, lane_aliases as _lane_aliases,
    # lane_for_name is the store sweep's admission filter (main's LEG 1
    # wiring, #995 c.7463712330); lane_for_handle is this branch's delivery
    # lookup (U2). resolve() stays out: it is registry administration and has
    # no call site here, which is why U2 dropped it from this module.
    lane_for_name, registry_stems as _registry_stems,
    registry_stem_for as _registry_stem_for, lane_for_handle as _lane_for_handle,
    retired_session,
)
from .windows_freebuff_dispatch import (
    BURN_SESSIONS, SCM_THREAD, SESSIONS, THREAD, VISION_THREAD,
    boot_marker, lookup_local_session_uuid,
)
from .windows_freebuff_runner import (
    BRANCH, DEFAULT_PHASE_TIMEOUT, LEDGER, OWNER_ID, PHASES,
    PHASE_TIMEOUTS, UncertainDriverExit,
    api as _DEFAULT_RUNNER_API,
    approved, execute, post_queue_comment, run_phases,
)
api = _DEFAULT_RUNNER_API

# -- R8: the tick has an envelope ------------------------------------------
# Measured 2026-11-30: the 02:42:28Z tick held watch.lock for 53 minutes with no
# state written and ``consecutive_failures`` still 0, so a dead driver looked
# healthy. A step that runs past this envelope is a named failure, never health.
def _env_seconds(name, default):
    """An operator's seconds setting, parsed at import without an outage.

    A non-numeric value used to raise during module import, so the watch
    could not start at all -- fail-closed turned into an outage, and the
    value was frozen before any fixture could set it (the #1001
    cross-audit, import-fragility finding). A malformed value now falls
    back to the default and names itself once on stderr.
    """
    raw = os.environ.get(name, "") or ""
    if not raw:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        print(f"watch: {name}={raw!r} is not a number; "
              f"using the default {default}s", file=sys.stderr)
        return float(default)


TICK_ENVELOPE_SECONDS = _env_seconds("HARNESS_DRIVER_TICK_ENVELOPE", 1200)
TICK_STARTED = time.monotonic()


class TickEnvelopeExceeded(RuntimeError):
    """A tick that ran past its envelope: reported, never silently healthy."""


#: The least envelope a unit is admitted with. Below this, even one phase cannot
#: prove its session, so an admitted unit would be spent without a delivery.
TICK_UNIT_FLOOR_SECONDS = _env_seconds("HARNESS_DRIVER_TICK_UNIT_FLOOR", 120)

#: The last named step marks of this tick: ``(step, elapsed)``, newest last.
#: The envelope's error names the step *before* it and what that step spent, so
#: the label can never again be the next comment's scan for a unit's execution.
TICK_STEP_MARKS: list = []


def tick_remaining():
    """Seconds left in this tick's envelope; negative once it is spent."""
    return TICK_ENVELOPE_SECONDS - (time.monotonic() - TICK_STARTED)


def tick_envelope(step):
    """Seconds into this tick, or a named refusal once the envelope is spent.

    Measured 2026-12-04 (#295 c.7412067857): the Vision canary tick failed as
    ``step=claim-scan-7280850416 ran 1049s past the 1020s tick envelope``. The
    scan step did not spend those seconds: the check sits at the top of the
    claim loop, so everything the previous unit's execution spent was charged
    to the next comment. The refusal now names the mark before it and that
    mark's delta, which is the consumer the envelope actually caught.
    """
    elapsed = time.monotonic() - TICK_STARTED
    previous = TICK_STEP_MARKS[-1] if TICK_STEP_MARKS else None
    spent = previous[1] if previous else 0.0
    TICK_STEP_MARKS.append((str(step), round(elapsed, 1)))
    del TICK_STEP_MARKS[:-32]
    if elapsed <= TICK_ENVELOPE_SECONDS:
        return elapsed
    since = (f"; step {previous[0]!r} ended at {spent:.0f}s, so {elapsed - spent:.0f}s "
             "was spent after it by the unit it admitted" if previous else "")
    raise TickEnvelopeExceeded(
        f"step={step} ran {elapsed:.0f}s past the {TICK_ENVELOPE_SECONDS:.0f}s tick "
        f"envelope{since}; the tick is abandoned and the lock released")


def tick_deferral(step, item, cost):
    """The named deferral record for a unit the tick will not admit, or "".

    One home for the admission decision: every path that runs a unit (claim,
    launch, standing restart) asks here, so no path can start work the tick
    cannot finish and later have that overrun read as a scan fault.
    """
    refusal = tick_admit(step, cost)
    if not refusal:
        return ""
    checkpoint(f"deferred-{item}-tick-envelope.json",
               {"dispatch": step, "item": item, "state": "deferred",
                "detail": refusal,
                "at": datetime.now(timezone.utc).isoformat()})
    return refusal


def unit_cost(mission):
    """The seconds a unit will actually spend: every phase it runs.

    Admission used to ask for one phase's budget (the #1001 cross-audit,
    admission finding): the phase timeout bounds ONE phase, while
    ``execute`` runs every phase the mission names plus its captures,
    so a unit could be admitted with a fraction of its own total left
    and the overrun was reported against the next step. The total is
    computed from the phases the unit will actually run, priced at the
    runner's own per-phase budgets (``PHASE_TIMEOUTS``), and never
    less than the mission's declared per-phase bound -- a single phase
    may legitimately spend its whole cap. The bound is NOT multiplied
    across phases: it is a cap for one pathological phase, and pricing
    it as every phase's cost (480 x 5 = 2400 against a 1200 envelope)
    would make every multi-phase unit structurally inadmissible and
    park the fleet on a worst case the observed-cost calibration in
    ``run_burn`` already refutes. A mission naming no phases runs the
    runner's default set.
    """
    phases = mission.get("phases") or PHASES
    priced = sum(float(PHASE_TIMEOUTS.get(phase, DEFAULT_PHASE_TIMEOUT))
                 for phase in phases)
    return max(priced, float(mission.get("phase_timeout") or 0))


def tick_admit(step, cost):
    """Empty when a unit may be admitted now, else the reason it must wait.

    The envelope is a deadline, not a tripwire: a unit admitted with less than
    its own declared unit budget left can only overrun it, and the overrun is
    then reported against whichever step happens to check next. Admission is
    therefore checked *before* a claim executes, never after.
    """
    left = tick_remaining()
    need = max(TICK_UNIT_FLOOR_SECONDS, float(cost or 0))
    if left < need:
        return (f"tick-envelope: {left:.0f}s left, {need:.0f}s needed for {step}; "
                "the unit waits for the next tick rather than overrunning this one")
    return ""


CUTOVER = 7093801996
CENSUS = 7093745521
BURNDOWN = 7093818060
AMENDMENT = 7093866656
BURN_QUEUE = 7093946738
UNBLOCK = 7094012443
TRANSITION = 7094050344
FILL = 7094198934
STANDUP = 7111294374
LANE_RESTART = 7100931819
SCM_RESTART = 7097835295
REMAINING = 7095113042
ROBBY = 7094914841
SINCE = "2026-11-23T06:55:00Z"
DYNAMIC_SINCE = "2026-11-24T00:20:00Z"
DEFAULT_CONTROL_PATH = Path.home() / ".harness" / "driver-watch" / "control.json"
ROOT = f"{LEDGER}/contents/dispatch/laptop-driver/watch/{CUTOVER}"
WORKTREE = Path(__file__).resolve().parents[1]
_NOT_MODIFIED = object()
_POLL_STATS = {"requests": 0, "conditional_304s": 0}
_GH_TOKEN_CACHE: dict = {"token": None}
RECEIPTS = {
    CUTOVER: "OVERSIGHT CUTOVER - RUNNER IS THE STANDING DISPATCH CHANNEL",
    CENSUS: "OVERSIGHT FOLLOW-UP DISPATCH - T4 ENUMERATION + T5 COMPLETION",
    BURNDOWN: "OVERSIGHT DISPATCH - TONIGHT'S BURNDOWN",
    AMENDMENT: "OVERSIGHT AMENDMENT TO BURNDOWN DISPATCH 7093818060",
    BURN_QUEUE: "OVERSIGHT DISPATCH - BURN QUEUE, NEXT 3 HOURS",
    UNBLOCK: "OVERSIGHT RULING - QUEUE UNBLOCK",
    TRANSITION: "OVERSIGHT DISPATCH - TRANSITION COMPLETION",
    FILL: "OVERSIGHT DISPATCH - MAX-VELOCITY FILL RULE",
    STANDUP: "VISION STANDUP REQUEST 2026-11-23",
    LANE_RESTART: "LANE CONTINUATION WATCH RESTART DISPATCH",
    SCM_RESTART: "LANE CONTINUATION WATCH",
    REMAINING: "OVERSIGHT DISPATCH - URGENT STANDUP",
    ROBBY: "OVERSIGHT DISPATCH - ROBBY PROJECT CREATION",
}


def monitor_state_path():
    raw = os.environ.get("HARNESS_DRIVER_MONITOR_STATE", "").strip()
    if raw:
        return Path(raw)
    wdir = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    if wdir:
        return Path(wdir) / "dispatch-monitor-state.json"
    return DEFAULT_CONTROL_PATH.parent / "dispatch-monitor-state.json"


def _monitor_enabled():
    if os.environ.get("HARNESS_DRIVER_MONITOR_STATE", "").strip():
        return True
    if os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip():
        return True
    return api is _DEFAULT_RUNNER_API


def _load_monitor_state():
    path = monitor_state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _monitor_state_map(state, key):
    """Return a persisted map only when it has the expected container shape."""
    value = state.get(key)
    return value if isinstance(value, dict) else {}


def _save_monitor_state(state):
    """Write the monitor record through the shared atomic writer (K7)."""
    path = monitor_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    driver_osal.atomic_write(
        str(path), json.dumps(state, sort_keys=True) + "\n", backup=False)


def _gh_auth_token():
    if _GH_TOKEN_CACHE["token"]:
        return _GH_TOKEN_CACHE["token"]
    try:
        res = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True, text=True, timeout=10, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        tok = (res.stdout or "").strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        tok = ""
    if tok:
        _GH_TOKEN_CACHE["token"] = tok
    return tok


def _http_get_conditional(endpoint, etag=None, attempts=3):
    token = _gh_auth_token()
    if not token:
        return api(endpoint), None
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "harness-driver-watch",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}",
    }
    if etag:
        headers["If-None-Match"] = etag
    url = f"https://api.github.com/{endpoint}"
    delays = (1.5, 3.0)
    transient_codes = {429, 500, 502, 503, 504}
    for attempt in range(max(1, attempts)):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw), resp.headers.get("ETag")
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return _NOT_MODIFIED, etag
            body = exc.read().decode("utf-8", errors="replace")[:220]
            err = RuntimeError(f"GitHub GET HTTP {exc.code} for {endpoint}: {body}")
            if attempt + 1 < attempts and exc.code in transient_codes:
                time.sleep(delays[min(attempt, len(delays) - 1)])
                continue
            raise err from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            err = RuntimeError(f"GitHub GET failed for {endpoint}: {exc}")
            if attempt + 1 < attempts:
                time.sleep(delays[min(attempt, len(delays) - 1)])
                continue
            raise err from exc
    raise RuntimeError(f"GitHub GET failed for {endpoint}")


def _default_http_get_conditional_ref():
    return _http_get_conditional


def api_conditional(endpoint, *, etag=None):
    _POLL_STATS["requests"] += 1
    if api is not _DEFAULT_RUNNER_API and _http_get_conditional is _ORIG_HTTP_CONDITIONAL:
        return api(endpoint), None
    data, new_etag = _http_get_conditional(endpoint, etag=etag)
    if data is _NOT_MODIFIED:
        _POLL_STATS["conditional_304s"] += 1
    return data, new_etag


_ORIG_HTTP_CONDITIONAL = _http_get_conditional


def issue_comment(message):
    """Post to the live queue, rolling over when that queue is comment-capped.

    GAP 2 (#995, census on #844: 57 exact-duplicate groups, 229 of 723
    comments post-2026-12-03): the R6 suppression below is a one-hour
    window over a capped local ledger, so the same filing re-emitted an
    hour later, or after its record scrolled out of the ledger tail, or
    from a restarted watch -- and landed as an exact duplicate. The
    emission path now runs on the claim ledger instead (ruling
    c.7450326897): insert-if-absent on the filing's semantic event key
    (:func:`claim_filing`). A filing whose key already holds a terminal
    (emitted) record with the same body returns that record and emits
    NOTHING -- at any age; the same key with a changed body files once,
    as an explicit supersede of the recorded comment; a filing still
    inside its claim lease is likewise returned, so two overlapping
    cycles cannot both post; an abandoned claim is recovered by
    search-back, never by blind re-post. And when a different live owner
    holds the emitter role, this process files nothing at all.
    """
    if _emitter_blocked():
        return {"suppressed": True, "reason": "not-emitter",
                "record": _latest_role()}
    disposition, latest = filing_disposition(message)
    if disposition == "suppressed":
        record_suppressed_filing(message)
        return {"suppressed": True, "record": latest}
    if disposition == "supersede":
        prior_id = latest.get("comment_id")
        _append_claim(message, "claimed", supersedes=prior_id)
        response = post_queue_comment(
            message + f"\n\nsupersedes: {prior_id}")
        mark_filing_emitted(message,
                            comment_id=(response or {}).get("id"),
                            supersedes=prior_id)
        record_filing(message)
        _clear_comments_etag()
        return response
    record = claim_filing(message)
    if record is not None:
        record_suppressed_filing(message)
        return {"suppressed": True, "record": record}
    response = post_queue_comment(message)
    mark_filing_emitted(message, comment_id=(response or {}).get("id"))
    record_filing(message)
    _clear_comments_etag()
    return response


#: How long an identical filing stays "the same state, not news" (R6).
FILING_REPEAT_SECONDS = 3600
FILING_LEDGER_LIMIT = 400


_TEST_FILING_ROOT = None


def _filing_root():
    """Where this watch's filing ledger lives (R6).

    Scoped to the watch's own state, never the machine-wide appdata: a second
    install - or a test run - must not inherit another watch's filings, because
    the suppression window is a property of this watch's own ledger. An
    unisolated test run gets a temp ledger of its own, the same rule the claim
    store follows.
    """
    explicit = (os.environ.get("HARNESS_DRIVER_WATCH_DIR")
                or os.environ.get("HARNESS_DRIVER_STATE_DIR") or "").strip()
    if explicit:
        path = Path(explicit)
        return path.parent if path.name == "state" else path
    if _under_test_harness():
        global _TEST_FILING_ROOT
        if _TEST_FILING_ROOT is None:
            _TEST_FILING_ROOT = Path(tempfile.mkdtemp(prefix="harness-filing-ledger-"))
        return _TEST_FILING_ROOT
    root = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("TMPDIR") or "/tmp")
    return root / "harness-freebuff-runner"


def _filing_ledger_path():
    return _filing_root() / "filed.jsonl"


def _filing_stamp(message):
    return hashlib.sha256(str(message).encode("utf-8")).hexdigest()[:16]


def filed_recently(message, *, within=FILING_REPEAT_SECONDS, now=None):
    """Has this exact filing already gone out inside the window?

    Verbatim repeats are never news. The ledger is local and append-only: a
    filing is recorded only after the post succeeds, so a failed post is never
    suppressed as if it had been made.
    """
    digest = _filing_stamp(message)
    moment = now or datetime.now(timezone.utc)
    try:
        lines = _filing_ledger_path().read_text(encoding="utf-8").splitlines()[-FILING_LEDGER_LIMIT:]
    except OSError:
        return False
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("sha") != digest:
            continue
        try:
            at = datetime.fromisoformat(str(record.get("at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        return (moment - at).total_seconds() < within
    return False


def record_filing(message, *, now=None):
    """Note that this filing went out, so an identical repeat is silenced."""
    path = _filing_ledger_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "sha": _filing_stamp(message),
                "at": _utc_stamp(now or datetime.now(timezone.utc))}) + chr(10))
    except OSError:
        pass


def record_suppressed_filing(message, *, now=None):
    """Count a suppressed repeat locally: the circuit breaker must be visible."""
    path = _filing_ledger_path().with_name("filed-suppressed.jsonl")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "sha": _filing_stamp(message),
                "at": _utc_stamp(now or datetime.now(timezone.utc))}) + chr(10))
    except OSError:
        pass


#: How long a claimed-but-never-emitted filing holds its claim before a
#: later cycle treats it as abandoned and recovers it (the poster died
#: between claim and post).
CLAIM_LEASE_SECONDS = 600

#: The machine line a filing body carries its semantic event key in:
#: ``harness-event: <dispatch_id>|<event_kind>``. The key -- not the body
#: bytes -- is the emission's identity (GAP 2 amendment, ruling
#: c.7450326897): the same event re-rendered with different bytes is the
#: same filing, and search-back finds a landed post by this line.
EVENT_KEY_PREFIX = "harness-event:"


def event_key(message):
    """The filing's semantic event key, or None when the body carries none."""
    for line in str(message).splitlines():
        stripped = line.strip()
        if stripped.startswith(EVENT_KEY_PREFIX):
            key = stripped[len(EVENT_KEY_PREFIX):].strip()
            if key:
                return key
    return None


def event_verdict(message):
    """The verdict segment of the event line (``key`` is id|kind|verdict).

    The ledger key is dispatch_id|event_kind; the verdict is a field of
    the filing, not part of its identity -- the same event re-rendered
    with a fresh timestamp is the same filing, while the same event with
    a changed verdict is a correction (a supersede).
    """
    key = event_key(message)
    if key and key.count("|") >= 2:
        return key.split("|", 2)[2].strip() or None
    return None


def _filing_key(message):
    """The claim key: the semantic event key's id|kind, else the body stamp."""
    key = event_key(message)
    if key:
        parts = key.split("|")
        return "|".join(parts[:2]) if len(parts) >= 2 else key
    return _filing_stamp(message)


def _filing_token(message):
    """What 'the same filing' means for one key: verdict, else body stamp."""
    return event_verdict(message) or _filing_stamp(message)


def _claim_ledger_path():
    return _filing_root() / "claims.jsonl"


def _claim_records():
    """Every claim-ledger record, oldest first (the ledger is append-only)."""
    try:
        lines = _claim_ledger_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and (record.get("key") or record.get("role")):
            records.append(record)
    return records


def _append_record(record):
    path = _claim_ledger_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + chr(10))
    except OSError:
        pass
    return record


def _append_claim(message, state, *, now=None, comment_id=None,
                  supersedes=None):
    record = {"key": _filing_key(message),
              "body_sha": _filing_stamp(message),
              "token": _filing_token(message),
              "at": _utc_stamp(now or datetime.now(timezone.utc)),
              "state": state}
    if comment_id is not None:
        record["comment_id"] = comment_id
    if supersedes is not None:
        record["supersedes"] = supersedes
    return _append_record(record)


def _latest_claim(key):
    latest = None
    for record in _claim_records():
        if record.get("key") == key:
            latest = record
    return latest


def _record_age(record, moment):
    try:
        at = datetime.fromisoformat(str(record.get("at")).replace("Z", "+00:00"))
        return (moment - at).total_seconds()
    except ValueError:
        return 0


_event_searcher = None


def set_event_searcher(searcher):
    """Wire the search-back used to recover a landed-but-unmarked post.

    ``searcher(key, since_iso)`` returns the comment id of an already-filed
    comment carrying the key's machine line, or None. The watch's wiring
    binds the queue-backed default (:func:`_default_event_searcher`); tests
    inject their own.
    """
    global _event_searcher
    _event_searcher = searcher


def _default_event_searcher(key, since_iso):
    """Search the queue's recent comments for the key's machine line."""
    try:
        from scripts.windows_freebuff_runner import recent_queue_comments
        comments = recent_queue_comments(since_iso)
    except Exception:
        return None
    needle = f"{EVENT_KEY_PREFIX} {key}"
    for comment in comments or []:
        if needle in str((comment or {}).get("body") or ""):
            return (comment or {}).get("id")
    return None


def claim_filing(message, *, now=None, searcher=None):
    """Insert-if-absent on the claim ledger: the emission's one gate.

    Returns the filing's existing record when its key already holds one
    that binds, and the caller emits NOTHING:

    * a terminal (``emitted``) record whose body stamp matches -- at any
      age (a changed body under the same key is NOT this gate's call: it
      is a supersede, ruled by :func:`filing_disposition`);
    * a ``claimed`` record still inside its lease.

    An abandoned claim (claimed, never emitted, older than the lease) is
    recovered by SEARCH-BACK, never by re-posting blind: the searcher
    looks for the key's machine line among the queue's filed comments,
    and a hit completes the row as emitted with the found comment id and
    is returned. Only when the search finds nothing -- or the filing
    carries no event key to search for -- is the claim re-taken (None
    returned) and the caller posts. The ledger is never rewritten and
    never capped: the latest record per key governs, so a terminal record
    cannot scroll out of a tail window the way the R6 ledger's could.
    """
    moment = now or datetime.now(timezone.utc)
    key = _filing_key(message)
    latest = _latest_claim(key)
    if latest is not None:
        if latest.get("state") == "emitted":
            if latest.get("token") == _filing_token(message):
                return latest
            return None  # changed verdict: disposition rules it a supersede
        if _record_age(latest, moment) < CLAIM_LEASE_SECONDS:
            return latest
        # Abandoned claim: recover by search-back before any re-post.
        if event_key(message):
            find = searcher or _event_searcher or _default_event_searcher
            try:
                found = find(key, str(latest.get("at") or ""))
            except Exception:
                found = None
            if found is not None:
                return _append_claim(message, "emitted", now=now,
                                     comment_id=found)
    _append_claim(message, "claimed", now=now)
    return None


def mark_filing_emitted(message, *, now=None, comment_id=None,
                        supersedes=None):
    """Mark a posted filing's claim terminal: it never emits again."""
    return _append_claim(message, "emitted", now=now,
                         comment_id=comment_id, supersedes=supersedes)


def filing_disposition(message, *, now=None):
    """How this filing stands: 'new', 'suppressed', or 'supersede'.

    A filing whose key holds a terminal record with the SAME token (the
    event's verdict, or the exact body for unkeyed filings) is
    'suppressed'. The same key with a CHANGED token is a correction: it
    files once, as an explicit supersede of the recorded comment, and the
    new emission becomes the key's terminal record (history preserved --
    the ledger is append-only). Anything else is 'new' and runs the
    claim gate. Returns (disposition, latest_record_or_None).
    """
    latest = _latest_claim(_filing_key(message))
    if latest is not None and latest.get("state") == "emitted":
        if latest.get("token") == _filing_token(message):
            return "suppressed", latest
        return "supersede", latest
    return "new", latest


#: How long an emitter role row binds before another emitter may take it.
EMITTER_ROLE_LEASE_SECONDS = 900

#: This process's emitter identity, set by the wiring at startup. When
#: unset, the single-emitter check is unenforced (the mechanism ships;
#: the laptop wiring arms it).
EMITTER_OWNER = None


def _latest_role():
    latest = None
    for record in _claim_records():
        if record.get("role") == "emitter":
            latest = record
    return latest


def claim_emitter_role(owner, *, now=None):
    """Take or refresh the emitter role row; False when another holds it.

    Single-emitter, reduced form (ruling c.7450326897): the role is a row
    in the same claim ledger. A different owner whose row is still inside
    its lease refuses the claim; an expired row, or the owner's own row,
    is refreshed by appending a new one.
    """
    moment = now or datetime.now(timezone.utc)
    latest = _latest_role()
    if (latest is not None and latest.get("owner") != owner
            and _record_age(latest, moment) < EMITTER_ROLE_LEASE_SECONDS):
        return False
    _append_record({"role": "emitter", "owner": owner,
                    "at": _utc_stamp(moment)})
    return True


def _emitter_blocked(*, now=None):
    """True when a different live owner holds the emitter role."""
    if not EMITTER_OWNER:
        return False
    moment = now or datetime.now(timezone.utc)
    latest = _latest_role()
    return bool(latest is not None and latest.get("owner") != EMITTER_OWNER
                and _record_age(latest, moment) < EMITTER_ROLE_LEASE_SECONDS)


def owner(comment):
    return comment.get("user", {}).get("id") == OWNER_ID


def validate_receipts():
    if _monitor_enabled():
        state = _load_monitor_state()
        cached = state.get("validated_receipts")
        if isinstance(cached, dict) and all(str(num) in cached for num in RECEIPTS):
            return {int(k): v for k, v in cached.items()}
    receipts = {}
    for number, heading in RECEIPTS.items():
        _POLL_STATS["requests"] += 1
        receipt = api(f"repos/Treystu/harness/issues/comments/{number}")
        if (not owner(receipt) or not receipt["body"].startswith(heading)
                or not freebuff_queue.comment_belongs_to_queue(receipt)):
            raise RuntimeError(f"oversight receipt {number} did not match")
        receipts[number] = receipt
    if _monitor_enabled():
        state = _load_monitor_state()
        state["validated_receipts"] = {
            str(k): {"id": v.get("id"), "created_at": v.get("created_at"), "body": v.get("body", "")}
            for k, v in receipts.items()
        }
        _save_monitor_state(state)
    return receipts


def _comment_body(comment):
    return (comment.get("body") or "").lstrip("\ufeff")


def _parse_iso(ts):
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def _comment_issue(comment):
    """The issue a comment sits on, or None when the body carries no queue.

    A claim census that cannot say which issue a row came from is how a
    heartbeat posted on #844 spent a day reporting on #684.
    """
    issue = (comment or {}).get("queue_issue")
    if issue is not None:
        try:
            return int(issue)
        except (TypeError, ValueError):
            return None
    match = re.search(r"/issues/(\d+)$", str((comment or {}).get("issue_url") or ""))
    return int(match.group(1)) if match else None


def _compact_comment(comment):
    user = comment.get("user") or {}
    return {
        "id": comment.get("id"),
        "issue": _comment_issue(comment),
        "user": {"id": user.get("id")},
        "created_at": comment.get("created_at"),
        "updated_at": comment.get("updated_at") or comment.get("created_at"),
        "body": comment.get("body") or "",
    }


def _sync_issue_comments(since_floor=DYNAMIC_SINCE):
    """Read the live queue's comments incrementally, with ?since= and ETag caching.

    The claim source is the queue this watch posts on: ``freebuff_queue.claim_ids``.
    Measured 2026-11-28, this read the live queue *and* its whole history, so a
    heartbeat posted on #844 folded #684's 2,391-comment page into the same census
    and reported "0 claimable" against an issue nothing is written to. History
    stays readable for receipts and already-filed dispatches (``queue_endpoints``);
    it is never a claim source, and a queue roll-over drops the cached rows that
    belong to the retired queue instead of carrying them forward.
    """
    live_issue = freebuff_queue.queue_id()
    live = freebuff_queue.comments_endpoint(live_issue)
    if not _monitor_enabled():
        comments = []
        page = 1
        while True:
            _POLL_STATS["requests"] += 1
            batch = api(f"{live}?since={since_floor}&per_page=100&page={page}")
            comments.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return comments

    state = _load_monitor_state()
    cache = _monitor_state_map(state, "comments_by_id")
    if state.get("comments_scope") != live_issue:
        # The live queue moved, or this cache predates the scope field: its rows
        # belong to a queue that can no longer be claimed from. Drop them and read
        # the live queue from the floor once, so no retired page survives in a
        # census or in an at-most-once decision.
        cache = {}
        state["comments_watermark"] = min(SINCE, DYNAMIC_SINCE)
        state["comments_etag"] = None
        state["comments_scope"] = live_issue
    watermark = state.get("comments_watermark") or min(SINCE, DYNAMIC_SINCE)
    etag = state.get("comments_etag") if cache else None

    first, first_etag = api_conditional(f"{live}?since={watermark}&per_page=100&page=1", etag=etag)
    if first is _NOT_MODIFIED:
        state["comments_by_id"] = cache
        state["comments_scope"] = live_issue
        _save_monitor_state(state)
        floor_dt = _parse_iso(since_floor)
        return [
            item for item in cache.values()
            if not item.get("created_at") or _parse_iso(item["created_at"]) >= floor_dt
        ]

    batches: list = [first]
    page = 1
    while len(batches[-1]) >= 100:
        page += 1
        more, _ = api_conditional(f"{live}?since={watermark}&per_page=100&page={page}")
        batches.append(more)

    new_watermark = watermark
    changed_watermark = False
    for batch in batches:
        for item in batch:
            cid = item.get("id")
            if cid is None:
                continue
            compact = _compact_comment(item)
            if compact.get("issue") not in (None, live_issue):
                # A comment on a retired queue: resolvable, never claimable, and
                # never part of the census this heartbeat reports.
                continue
            cache[str(cid)] = compact
            ts = compact.get("updated_at") or compact.get("created_at") or ""
            if ts and ts > new_watermark:
                new_watermark = ts
                changed_watermark = True

    state["comments_by_id"] = cache
    state["comments_scope"] = live_issue
    state["comments_watermark"] = new_watermark
    state["comments_etag"] = None if (changed_watermark or len(batches) > 1) else first_etag
    _save_monitor_state(state)
    floor_dt = _parse_iso(since_floor)
    return [
        item for item in cache.values()
        if not item.get("created_at") or _parse_iso(item["created_at"]) >= floor_dt
    ]

def owner_stop_directive(comment):
    """The documented Driver Manager hold, accepted only from the owner.

    Quotes, references and arbitrary stop-like prose are not directives. The
    first line names both the driver and the required hold explicitly.
    """
    lines = _comment_body(comment).strip().splitlines()
    if not owner(comment) or not lines:
        return False
    return re.fullmatch(
        r"OWNER STOP\s*[—–-]\s*Driver Manager \(vision driver\):\s*"
        r"STOP UNTIL UNIFIED AND VERIFIED WORKING FULLY", lines[0].strip()) is not None


def pause_requested():
    comments = sorted(_sync_issue_comments(since_floor=SINCE),
                      key=lambda item: item.get("id", 0), reverse=True)
    for comment in comments:
        if owner_stop_directive(comment):
            from harness.laptop_driver_ctl import record_owner_stop_request
            result = record_owner_stop_request(comment["id"], _comment_body(comment))
            if result["owner_stop_active"]:
                return comment["id"]
    for comment in comments:
        lines = _comment_body(comment).strip().splitlines()
        if owner(comment) and lines and lines[0].strip() in {"PAUSE", "VISION-DISPATCH PAUSE"}:
            return comment["id"]
    return None


def checkpoints():
    """Every checkpoint name on the ledger branch, across every page.

    The contents API answers at most 1000 entries for one request and gives no
    hint that more exist, so the ledger outgrowing that quietly hid the tail of
    the list. Measured 2026-11-28: the listing held exactly 1000 names and
    ``parked-dyn-7233867741-315608d2-no-prompt-registered.json`` was not among
    them, so every tick re-parked that dispatch as unknown work and returned
    before reaching the newer Lane 2 dispatch behind it. Nothing was claimed for
    twelve minutes while every tick still reported success.
    """
    if not _monitor_enabled():
        _POLL_STATS["requests"] += 1
        return set(_ledger_names())
    state = _load_monitor_state()
    cached = state.get("known_checkpoints")
    names = _ledger_names()
    if isinstance(cached, list) and names == cached:
        return set(cached)
    state["known_checkpoints"] = names
    state["checkpoints_etag"] = None
    _save_monitor_state(state)
    return set(names)


def _ledger_names():
    """Every blob in the ledger directory, read from the git tree.

    The contents API silently stops at 1000 entries for a directory and ignores
    ``page`` (measured 2026-11-28: page 1 and page 2 both answered 1000), so a
    ledger past that size hid its tail. The git tree of the same directory has no
    such cut, which is what this reads: parent listing for the tree sha, then the
    tree itself.
    """
    repo = "/".join(ROOT.split("/")[:3])
    dir_path = ROOT.split("/contents/", 1)[1]
    parent, leaf = dir_path.rsplit("/", 1)
    for entry in api(f"{repo}/contents/{parent}?ref={BRANCH}"):
        if entry.get("name") == leaf and entry.get("type") == "dir":
            tree = api(f"{repo}/git/trees/{entry['sha']}")
            return [item["path"] for item in tree.get("tree", ()) if item.get("type") == "blob"]
    return []


def checkpoint(name, event):
    event["at"] = datetime.now(timezone.utc).isoformat()
    content = base64.b64encode((json.dumps(event) + "\n").encode()).decode()
    body = {"branch": BRANCH, "message": f"Checkpoint vision watch {name}", "content": content}
    try:
        api(f"{ROOT}/{name}", method="PUT", body=body)
    except RuntimeError as error:
        # A checkpoint path that already exists answers 422 "'sha' wasn't
        # supplied" (measured 2026-11-27: skip-dyn-7226574169-9ecc3453.json was
        # written once, the checkpoint list never learned the name, and every
        # tick after that failed - a canary fault that stopped the claim scan and
        # left a filed dispatch unclaimed). The record is the same record, so
        # update it with its own sha instead of failing the tick.
        if "sha" not in str(error).casefold() or "422" not in str(error):
            raise
        existing = api(f"{ROOT}/{name}?ref={BRANCH}")
        if not isinstance(existing, dict) or not existing.get("sha"):
            raise
        body["sha"] = existing["sha"]
        api(f"{ROOT}/{name}", method="PUT", body=body)
    if _monitor_enabled():
        state = _load_monitor_state()
        known_list = list(state.get("known_checkpoints") or [])
        if name not in known_list:
            known_list.append(name)
            state["known_checkpoints"] = known_list
            state["checkpoints_etag"] = None
            _save_monitor_state(state)


def read_checkpoint(name):
    response = api(f"{ROOT}/{name}?ref={BRANCH}")
    # A missing checkpoint comes back as a dict carrying "message", and an
    # unexpected body is not a checkpoint either: name it instead of failing on
    # a KeyError that reads like a code defect rather than an absent file.
    if not isinstance(response, dict) or "content" not in response:
        raise RuntimeError(f"checkpoint {name} is not readable")
    return json.loads(base64.b64decode(response["content"]))


def guard_approval():
    guard_local_control()
    pause = pause_requested()
    if pause:
        raise RuntimeError(f"oversight PAUSE {pause} revoked pending desktop actions")
    expected = os.environ.get("HARNESS_VISION_HEAD")
    if expected and worktree_head() != expected:
        raise RuntimeError("the published driver changed during the dispatch")
    guard_control_plane()
    guard_local_control()


def guard_control_plane():
    if os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT"):
        from driver_core.watch_readiness import require_control_plane

        require_control_plane(control_path())


def guard_local_control():
    control = local_control_state()
    if not control["enabled"] or control["paused"]:
        raise RuntimeError("local driver control revoked pending desktop actions")


def _hidden_subprocess_kwargs():
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def local_control_state():
    path = control_path()
    if not path.is_file():
        return {
            "enabled": True,
            "paused": False,
            "cancelled_lanes": (),
            "retired_dispatches": (),
            "retirement_transcripts": (),
            "continuous_burndown": False,
            "watched_lanes": (THREAD,),
            "antigravity_calibrated": False,
            "from_file": False,
            "path": str(path),
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {
            "enabled": False,
            "paused": True,
            "cancelled_lanes": (),
            "retired_dispatches": (),
            "retirement_transcripts": (),
            "continuous_burndown": False,
            "watched_lanes": (THREAD,),
            "antigravity_calibrated": False,
            "from_file": True,
            "path": str(path),
            "reason": "unreadable-control-file",
        }
    lanes = data.get("cancelled_lanes") or ()
    if not isinstance(lanes, (list, tuple)):
        lanes = ()
    retired = data.get("retired_dispatches") or ()
    if not isinstance(retired, (list, tuple)):
        retired = ()
    transcripts = data.get("retirement_transcripts") or ()
    if not isinstance(transcripts, (list, tuple)):
        transcripts = ()
    watched = data.get("watched_lanes") or (THREAD,)
    if not isinstance(watched, (list, tuple)):
        watched = (THREAD,)
    return {
        "enabled": bool(data.get("enabled", True)),
        "paused": bool(data.get("paused", False)),
        "cancelled_lanes": tuple(str(lane) for lane in lanes),
        "retired_dispatches": tuple(str(name).strip() for name in retired
                                    if str(name).strip()),
        # A8: the provenance the transcription writer wrote in the same act. The
        # skip reads the list above; this names the ruling behind it for filings.
        # The #1001 cross-audit called this field dead (at 9da2c25f); at this
        # head the ctl->watch mirror test consumes it as the record's proof,
        # so it stays -- the ctl's record is the transcripts' one home and
        # this state is its read surface, not a second home.
        "retirement_transcripts": tuple(item for item in transcripts
                                        if isinstance(item, dict)),
        "continuous_burndown": bool(data.get("continuous_burndown", True)),
        "watched_lanes": tuple(str(lane) for lane in watched),
        "antigravity_calibrated": bool(data.get("antigravity_calibrated", False)),
        "from_file": True,
        "path": str(path),
    }


def runtime_root():
    """The tree whose code this watch executes (G4: pinned runtime home).

    Unset, the home is the checkout this module was imported from - the old
    behaviour. Set, the watch runs from a materialized home that carries its
    own pin, and the dev worktree's git state is not read at all.
    """
    raw = os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT", "").strip()
    if raw:
        return Path(raw)
    return WORKTREE


#: How long a resolved pin is trusted before the driver checkout is read again.
PIN_REFRESH_SECONDS = 15.0
_PIN_STATE = {"at": 0.0}


def _driver_checkout():
    """The checkout whose HEAD decides the pin, named by the control file."""
    try:
        control = json.loads(control_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        control = {}
    root = str(control.get("driver_root") or "").strip()
    if root:
        return Path(root)
    return WORKTREE


def _checkout_head(root):
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _head_reachable_from_origin_main(root, sha):
    """Is this checkout's HEAD published on origin/main, not merely checked out?

    Measured 2026-11-30 (R13, #295 c.7273296665): the driver checkout was left
    on an unmerged feature branch (`aa7c3ada`) and adoption pinned that commit
    for ~18 minutes, so every tick in that window executed code no reviewer had
    merged - and the claim receipt stamped it (c.7266941971). A pin is a
    published revision or it is not a pin: an unmerged HEAD is refused by name
    and the running home stays where it is.

    A stale remote-tracking ref is not evidence of unreachability - measured
    2026-11-25, a pushed head whose local ref lagged read as unpushed - so the
    cheap ancestor test runs first, and only a refusal pays for one targeted
    fetch and one re-test. The fetch is skipped on the common path, so a tick
    that resolves an unchanged pin never touches the network.
    """
    # One rule for the scheduled wrapper, the watcher and the ctl: driver_core owns
    # the published-main admission test, including its one targeted fetch on a
    # refusal. A second copy is how a branch head became its own upstream.
    from driver_core.admission import lands_on_main
    return lands_on_main(root, sha)


def pin_refresh_log() -> Path:
    """The pin-refresh record's one path (it was five identical copies)."""
    return runtime_root().parent.parent / "pin-refresh.log"


#: Every state home this watch reads or writes, one row each. The RCA's §3
#: list named the C1 store and the filings; these are the files that can each
#: disagree with the rest (#1061 c.7579250903). ``control.json`` decides which
#: checkout's HEAD becomes the pin, ``status.json`` is the source of every
#: record's stamp, the home's pin and registry snapshot are the executing
#: bytes, and ``pin-refresh.log`` is the only record of a refused or moved
#: pin. Listed rather than left implicit so a reviewer can read the set.
STATE_HOMES = (
    ("home-pin", lambda: runtime_root() / driver_runtime_home.PIN_NAME),
    ("home-registry", lambda: runtime_root() / driver_runtime_home.REGISTRY_DIR
     / driver_runtime_home.PROMPTS_DIR),
    ("status", lambda: driver_state_store.state_root().parent / "status.json"),
    ("control", control_path),
    ("c1-store", driver_state_store.state_root),
    ("pin-refresh-log", pin_refresh_log),
)


def _record_pin_refused(sha):
    """Leave an unmerged HEAD's refusal on a local surface; a silent pin is a miss."""
    line = (f"{datetime.now(timezone.utc).isoformat()} pid={os.getpid()} "
            f"refused {sha[:12]}: HEAD is not reachable from origin/main (R13)" + chr(10))
    try:
        log = pin_refresh_log()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def resolve_pinned_home(driver_root, current=None):
    """The installed, verified home for the checkout's HEAD, or None.

    The home is adopted only when it verifies: a half-copied home is not a pin.
    R13: it is also adopted only when its commit is published on origin/main, so
    a checkout left on a feature branch can never become the running pin.
    """
    sha = _checkout_head(driver_root)
    if not sha:
        return None
    if current is not None and Path(current).name == sha[:12]:
        return None
    if not _head_reachable_from_origin_main(driver_root, sha):
        _record_pin_refused(sha)
        return None
    home = runtime_root().parent / sha[:12]
    try:
        if not home.is_dir():
            return None
        pin = driver_runtime_home.read_pin(home)
        if not pin or not driver_runtime_home.verify(home, pin)[0]:
            return None
        # Step 5: the manifest verify alone cannot see a pin record whose
        # per-file entries were regenerated over different bytes - the
        # shadow-copy shape. The folded tree hash, anchored to the pinned
        # archive byte set, is the independent statement of the same
        # truth; a disagreement refuses the adoption by name, on the
        # pin-refresh surface, and nothing is re-copied. An expectation
        # that cannot be anchored at all is likewise a refusal, recorded
        # under its own name - never adopted on the destination's say-so.
        check = driver_runtime_home.verify_tree_hash(home, pin,
                                                     fallback_sources=(driver_root,))
        if check.get("unavailable"):
            _record_verifier_unavailable(sha, check)
            return None
        if not check["ok"]:
            _record_tree_hash_refused(sha, check)
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return home


def _record_tree_hash_refused(sha, check):
    """Leave a Step 5 tree-hash refusal on the pin-refresh surface.

    The record names the pin, both hashes and the first differing files -
    the comparison the launch refused on, never a silent non-adoption.
    """
    differing = ", ".join(check.get("differing_files") or []) or "none isolated"
    line = (f"{datetime.now(timezone.utc).isoformat()} pid={os.getpid()} "
            f"refused {sha[:12]}: install_tree_hash_mismatch "
            f"expected={check.get('expected', '')} "
            f"computed={check.get('computed', '')} "
            f"differing: {differing} ({check.get('detail', '')})" + chr(10))
    try:
        log = pin_refresh_log()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _record_verifier_unavailable(sha, check):
    """Leave a Step 5 verifier-unavailable refusal on the pin-refresh surface.

    No comparison was made - the expectation could not be anchored to the
    pinned archive - so the record names that, distinctly from a mismatch:
    the adoption refused because there was nothing independent to trust.
    """
    line = (f"{datetime.now(timezone.utc).isoformat()} pid={os.getpid()} "
            f"refused {sha[:12]}: step5_verifier_unavailable "
            f"({check.get('detail', '')})" + chr(10))
    try:
        log = pin_refresh_log()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def deploy_frozen(store=None, *, exclude=""):
    """Is a duty in flight, so the pin must not move? (R4)

    Measured 2026-11-30 (#295 c.7266405738): the watch adopted a newly
    published pin at the start of a claim, so a deploy landed while a duty was
    in flight and the code under it changed mid-run (two "published driver
    changed during the dispatch" blocks at 00:55Z and 01:00Z). The pin may only
    move when no lease is live apart from the one this tick is executing - that
    is the duty boundary the owner ordered.
    """
    if store is None:
        if (_under_test_harness()
                and not (os.environ.get("HARNESS_DRIVER_STATE_DIR")
                         or os.environ.get("HARNESS_DRIVER_WATCH_DIR"))):
            # An unisolated test run's store is synthetic: no production duty can
            # be in flight there, so a fixture lease must never freeze a deploy.
            return False
        store = _claim_store()
    if store is None:
        return False
    try:
        live = store.live_claims()
    except (driver_state_store.StateError, OSError, ValueError):
        return False
    return any(str(record.get("item") or "") != str(exclude) for record in live)


def refresh_runtime_pin(force=True, now=None, exclude=""):
    """Re-read the pin and adopt the home on disk; ``(old, new, sha)``.

    A tick that began on an older pin must execute the home installed since,
    without a restart and without waiting for the process to die: measured
    2026-11-29, the tick that began on c49b10d8 kept running that home while its
    600 s claims held watch.lock, so a home installed at 14:19 only took effect
    when the process was killed by hand. Adoption is always a re-read of the
    pin; the process keeps running and the phase child follows the new home.
    """
    current = runtime_root()
    stamp = time.monotonic() if now is None else now
    if not force and stamp - _PIN_STATE["at"] < PIN_REFRESH_SECONDS:
        return current, current, ""
    _PIN_STATE["at"] = stamp
    if deploy_frozen(exclude=exclude):
        # R4: a duty is in flight on another lease; the boundary has not
        # arrived, so the pin stays where the running code expects it.
        _record_pin_frozen(current)
        return current, current, ""
    home = resolve_pinned_home(_driver_checkout(), current)
    if home is None:
        return current, current, ""
    os.environ["HARNESS_DRIVER_RUNTIME_ROOT"] = str(home)
    _record_pin_adoption(current, home)
    return current, home, home.name


def _record_pin_adoption(old, new):
    """Leave the adoption on a local surface; name both pin carriers.

    F2 (#1061 c.7579250903): records are stamped from ``status.json``'s
    ``head_sha`` while the executing bytes are the home's own pin, and nothing
    bound the two. A tick that re-adopts a home after the launch wrote
    ``status.json`` stamped every later record with the previous pin. The
    adoption line now carries both shas and the verdict; a disagreement is
    named, and the adoption itself is unchanged - Step 5 already passed, and
    refusing here would move a live bind.
    """
    binding = driver_state_store.pin_carriers(
        driver_state_store.state_root().parent / "status.json", new)
    line = (f"{datetime.now(timezone.utc).isoformat()} pid={os.getpid()} "
            f"adopted {Path(new).name} (was {Path(old).name}) "
            f"status_sha={binding['status_sha'][:12] or 'none'} "
            f"home_pin_sha={binding['home_sha'][:12] or 'none'} "
            f"carriers={'agree' if binding['ok'] else 'disagree'} "
            "by re-reading the pin" + chr(10))
    try:
        log = pin_refresh_log()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _record_pin_frozen(current):
    """Leave the freeze on a local surface, so a deferred deploy is visible."""
    line = (f"{datetime.now(timezone.utc).isoformat()} pid={os.getpid()} "
            f"kept {Path(current).name}: a duty lease is live (R4)" + chr(10))
    try:
        log = pin_refresh_log()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _runtime_pin(root=None):
    try:
        return driver_runtime_home.read_pin(root or runtime_root())
    except Exception:
        return None


def _pinned_head():
    """The pin's commit when the executing bytes are exactly the pinned bytes."""
    root = runtime_root()
    pin = _runtime_pin(root)
    if not pin:
        return None
    ok, _detail = driver_runtime_home.verify(root, pin)
    if not ok:
        return None
    sha = str(pin.get("sha") or "").strip()
    return sha or None


def _head_pair(root=None):
    """``(status, head, upstream)`` for the worktree, read without touching the network."""
    root = Path(root) if root is not None else runtime_root()
    if subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *driver_runtime_home.RUNTIME_PATHS],
                      cwd=root, timeout=5, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode:
        return "dirty-scripts", "", ""
    result = subprocess.run(["git", "rev-parse", "HEAD", "@{upstream}"], cwd=root,
                            capture_output=True, text=True, timeout=5, check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    heads = result.stdout.splitlines()
    if result.returncode != 0 or len(heads) != 2:
        return "unreadable-upstream", "", ""
    return "ok", heads[0], heads[1]


def refresh_upstream():
    """Fetch the configured upstream branch so a stale remote-tracking ref cannot refuse a tick.

    Measured 2026-11-25: ``7a7d7ca1`` was pushed, but the local
    ``treystu/laptop-vision-20261122`` ref still named ``798148ce``. Every
    scheduled tick therefore read HEAD != upstream and returned before its first
    checkpoint - 13:11Z to 15:06Z, ~55 silent ticks that each looked like a
    healthy run in ``driver-watch.log``.
    """
    result = subprocess.run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
                            cwd=runtime_root(), capture_output=True, text=True, timeout=5, check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    ref = result.stdout.strip()
    if result.returncode != 0 or "/" not in ref:
        return False
    remote, branch = ref.split("/", 1)
    fetched = subprocess.run(["git", "fetch", "--quiet", "--no-tags", remote, branch],
                             cwd=runtime_root(), capture_output=True, text=True, timeout=60, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return fetched.returncode == 0


def _git_pin_head():
    """HEAD when it equals its upstream and lands on ``origin/main``, else None.

    Measured 2026-12-02: a cure branch is its own upstream, so the equality test
    alone admitted the unmerged ``daefde35`` - the R13 wrong-pin class, whose
    ancestor guard lived only on the adoption path. The reachability predicate is
    the one adoption already uses, so a stale ``origin/main`` ref still repairs
    itself with one targeted fetch.
    """
    status, head, upstream = _head_pair()
    if status != "ok" or not head or head != upstream:
        return None
    if not _head_reachable_from_origin_main(runtime_root(), head):
        return None
    return head


def worktree_head(*, refresh=False):
    pinned = _pinned_head()
    if pinned:
        return pinned
    head = _git_pin_head()
    if head:
        return head
    if refresh and refresh_upstream():
        return _git_pin_head()
    return None


def head_refusal_detail():
    """Name why the worktree gate refused, so the filing is actionable."""
    root = runtime_root()
    pin = _runtime_pin(root)
    if pin:
        ok, detail = driver_runtime_home.verify(root, pin)
        if not ok:
            return (f"the pinned runtime home does not match its pin "
                    f"{(pin.get('sha') or '')[:8]}: {detail}")
        return (f"the pinned runtime home names {(pin.get('sha') or '')[:8]} "
                f"but the code does not verify against it")
    status, head, upstream = _head_pair()
    if status == "dirty-scripts":
        return "uncommitted changes under scripts/ in the driver worktree"
    if status == "unreadable-upstream":
        return "the driver worktree has no readable upstream branch"
    if head and head == upstream:
        return (f"HEAD {head[:8]} is published at upstream {upstream[:8]} but does not land on "
                "origin/main; the driver only runs a landed pin")
    return f"HEAD {head[:8]} is not published at upstream {upstream[:8]}"


RUNTIME_MODULES = ("windows_capture", "PIL", "driver_core")


def require_driver_runtime():
    """Refuse by name when the driving runtime is absent, before any claim.

    The documented proof venv under %TEMP% is not durable (measured 2026-11-24:
    it no longer exists), so the interpreter that runs the watch is the only
    runtime there is. Checked at the moment a dispatch would execute - not at
    tick start - so the heartbeat keeps reporting liveness while the refusal
    names exactly what is missing instead of failing inside a phase.
    """
    missing = [name for name in RUNTIME_MODULES
               if importlib.util.find_spec(name) is None]
    if missing:
        raise RuntimeError("driver runtime missing: " + ", ".join(missing))


# G1 (spec #295 c.7230200327): the driver's own synthetic input must never
# count as owner activity -- that self-trip parked a staged, verified send four
# times in one phase (c.7230196144). Every driver input stamps the tick here.
DRIVER_INPUT_TICK = 0
#: GetLastInputInfo can trail SendInput by a few milliseconds; that is ours too.
DRIVER_INPUT_SLACK_MS = 1500
#: Quiet needed before a held episode resumes (owner spec: "some seconds").
QUIET_WINDOW_SECONDS = 20
#: Longest an episode holds for owner activity before the park is terminal.
HOLD_LIMIT_SECONDS = 180


def note_driver_input(tick=None):
    """Record that the driver just sent input, so the guard can exclude it."""
    global DRIVER_INPUT_TICK
    DRIVER_INPUT_TICK = int(tick if tick is not None else ctypes.windll.kernel32.GetTickCount())
    return DRIVER_INPUT_TICK


def reset_driver_input():
    global DRIVER_INPUT_TICK
    DRIVER_INPUT_TICK = 0


def input_is_the_drivers(last_input_tick, driver_tick=None, slack_ms=DRIVER_INPUT_SLACK_MS):
    """Is the newest input at or before the driver's own last synthetic input?"""
    driver = DRIVER_INPUT_TICK if driver_tick is None else int(driver_tick)
    return driver > 0 and int(last_input_tick) <= driver + int(slack_ms)


def desktop_idle():
    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    status = LastInput(ctypes.sizeof(LastInput))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(status)):
        raise RuntimeError("Windows last-input state is unavailable")
    if input_is_the_drivers(status.dwTime):
        # The newest input is the driver's own: there is no owner to wait for.
        return True
    elapsed = (ctypes.windll.kernel32.GetTickCount() - status.dwTime) & 0xffffffff
    return elapsed >= 60_000


# -- R3: the C1 store is the claim authority -------------------------------
# Measured 2026-11-30: the store existed but no live path imported it, so a
# duty filed terminally could be claimed again by the next tick and two
# channels could take the same duty (census: restart 11 acks/10 parks, watch 16
# acks/8 parks for the same dispatches). Every claim below now passes the gate.
def _under_test_harness():
    """Whether this process is a unit-test run that never isolated its store.

    Measured 2026-11-30: the suite's own scans wrote fixture duties
    (``dyn-990003-2ae32937``, ``dyn-2-xyz``) into the LIVE C1 store because
    those tests set neither ``HARNESS_DRIVER_STATE_DIR`` nor
    ``HARNESS_DRIVER_WATCH_DIR``. A test run must never leave a record in the
    store that governs live claims, so an unisolated test run gets no store at
    all - which the gate names as a refusal rather than as a free lease.
    """
    if os.environ.get("HARNESS_DRIVER_STATE_DIR") or os.environ.get("HARNESS_DRIVER_WATCH_DIR"):
        return False
    argv = " ".join(sys.argv).lower() if hasattr(sys, "argv") else ""
    return "unittest" in argv or "pytest" in argv


_TEST_STORE_ROOT = None


def _claim_store():
    """The C1 store, or ``None`` when it cannot be opened under this pin.

    An unisolated test run gets a store of its own, rooted in the temp local
    state the test already isolated: the claim path then behaves exactly as in
    production without a fixture ever reaching the record that governs live
    claims.
    """
    if _under_test_harness():
        global _TEST_STORE_ROOT
        if _TEST_STORE_ROOT is None:
            _TEST_STORE_ROOT = Path(tempfile.mkdtemp(prefix="harness-test-store-")) / "state"
        root = _TEST_STORE_ROOT
        try:
            return driver_state_store.Store(root=root, sha="0" * 40)
        except (OSError, ValueError):
            return None
    try:
        return driver_state_store.Store()
    except (driver_state_store.StateStampMissing, OSError, ValueError):
        return None


def _store_refusal(item, reason):
    """Record a store refusal once per state. Returns True the first time."""
    try:
        state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    except KeyError:
        return False
    name = f"store-refused-{item}.json"
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    prior = {}
    try:
        prior = json.loads((state_dir / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        prior = {}
    if isinstance(prior, dict) and prior.get("reason") == reason:
        prior["observed"] = int(prior.get("observed") or 1) + 1
        prior["observed_at"] = _utc_stamp(datetime.now(timezone.utc))
        _write_local(state_dir, name, prior)
        return False
    _write_local(state_dir, name, {
        "item": item, "reason": reason, "observed": 1,
        "at": _utc_stamp(datetime.now(timezone.utc))})
    return True


def store_claim(item, cid, thread, *, store=None):
    """Take the duty's lease in the store. Returns ``(ok, reason, first, store)``.

    A terminal HELD and a live lease held by another claimant are refusals by
    name and spend nothing. A store that cannot be opened refuses too: an
    unknown lease state is never read as a free one, because that is exactly
    how two claimants appear.
    """
    store = store or _claim_store()
    if store is None:
        reason = "store-unavailable: the deployed pin could not be stamped"
        return False, reason, _store_refusal(item, reason), None
    try:
        # The designed backoff gate: a duty whose last failure has not elapsed,
        # or whose attempts reached the cap (a terminal hold), is not claimable.
        # It had no live caller (measured 2026-12-03: attempts 38 against
        # MAX_ATTEMPTS 5, one claim per tick on the same retired duty), so the
        # store's cooldown policy never ran and every tick re-took it.
        # A10 (#295 c.7391603315): exhaustion is refused whether or not a hold
        # stands - a released record at the cap used to re-acquire and spend a
        # sixth attempt, so the refusal names the spent counter, not just a hold.
        if not store.retry_ready(item):
            held = store.held(item)
            exhausted = store.exhaustion(item)
            if held:
                reason = (f"terminal HELD ({held.get('fingerprint') or 'unspecified'}): "
                          f"{held.get('attempts')}/{held.get('cap')} attempts spent")
            elif exhausted:
                reason = (f"attempts exhausted ({exhausted['attempts']}/{exhausted['cap']} "
                          "spent): no claim is admitted until the cause is discharged")
            else:
                reason = "not claimable: the store's backoff for this duty has not elapsed"
            return False, reason, _store_refusal(item, reason), store
        driver_state_store.ClaimGate(store).acquire(item, dispatch=cid, thread=thread)
    except driver_state_store.ClaimRefused as error:
        reason = str(error)
        return False, reason, _store_refusal(item, reason), store
    except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError) as error:
        reason = f"store-error: {type(error).__name__}: {error}"
        return False, reason, _store_refusal(item, reason), None
    try:
        (Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner" /
         f"store-refused-{item}.json").unlink(missing_ok=True)
    except (OSError, KeyError):
        pass
    return True, "", False, store


def store_renew(store, item, *, ttl=None):
    """Refresh a live claim's lease at the run's start; a lapsed one stays lapsed."""
    if store is None:
        return None
    try:
        return store.renew(item) if ttl is None else store.renew(item, ttl=ttl)
    except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError):
        return None


def store_cause_fingerprint(cause):
    """A stable name for one failure cause, so a repeat is one state, not N."""
    return hashlib.sha256(str(cause).encode("utf-8")).hexdigest()[:16]


def store_hold_fingerprint(state_dir, item):
    """The cause the live hold recorded, so the store names the same cause."""
    try:
        record = json.loads((state_dir / f"hold-{item}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return "unspecified"
    return str((record or {}).get("fingerprint") or "unspecified")


def store_outcome(store, item, verdict, *, cid=None, thread=None, detail="",
                  state_dir=None, reason=""):
    """Write the duty's outcome: terminal hold, or a receipt and a released lease.

    A failed attempt is counted through the store's own lifecycle
    (``failed_attempt``), which is what makes the designed cap real:

    Measured 2026-12-03 (attempts `.../dyn-7266893401-315608d2-2026-12-03T1*`,
    claim record ``state: released, attempts: 38``): every park discharged as
    ``failed`` and the gate only *released* the lease, so the counter never
    reached the cap and the same retired duty was re-claimed on every tick -
    38 attempts against ``MAX_ATTEMPTS = 5`` - while the fresh duty behind it
    was starved. ``failed_attempt`` was dead code: defined in the store, called
    by nothing. This is its live caller.

    "/deferred" is not a failed attempt (the desk was busy; nothing was sent),
    and "delivered" is the success path, so only "failed" is counted.
    """
    if store is None:
        return None
    gate = driver_state_store.ClaimGate(store)
    try:
        if verdict == "held":
            fingerprint = store_hold_fingerprint(state_dir, item) if state_dir else "unspecified"
            return gate.hold(item, reason or detail, fingerprint=fingerprint,
                             dispatch=cid, thread=thread)
        if verdict == "failed":
            cause = str(reason or detail)[:400]
            record = store.failed_attempt(
                item, cause, fingerprint=store_cause_fingerprint(cause),
                dispatch=cid, thread=thread)
            if record.get("terminal"):
                # The cap is reached: the hold refuses every later claim, and
                # the spent lease is released so the scan can move on to the
                # next eligible duty instead of waiting for its TTL.
                store.release(item)
            return record
        return gate.discharge(item, verdict, dispatch=cid, thread=thread,
                              detail=detail)
    except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError):
        return None


# -- Store-native dispatch path (LEG 1, #995 c.7463712330) ------------------
# The C1 store is the queue's home for store-native dispatches too, and
# until this wiring the intake was orphaned in production: the lifecycle
# was demonstrated end-to-end against a real store (armed -> claimed ->
# delivered/consumed, #995 c.7463712330) but no tick ever discovered a
# store dispatch, so a battery's claim demonstration could not be
# performed by the watch itself. This sweep is that wiring. It is
# additive: the comment-scan claim path is untouched, and a tick with
# nothing pending in the store runs exactly as before.
#
# Readiness gates the whole path (gate ruling #995 c.7463824245):
# store_dispatch carries no readiness reference, so the watch's existing
# readiness evaluation -- guard_approval(), the same evaluation the
# comment path runs before a claim -- runs here before discovery, and a
# refusal means this sweep reads no store record, claims nothing and
# discharges nothing.

_STORE_INPUT_BACKEND_READY = False


def _store_gui_hand():
    """The production hand for one store-native gui_task execution.

    Constructing the hand is also the act that registers the native
    input backend in the watch process (full=True): registration is a
    deployment decision a caller takes, so it happens here -- once per
    process, at the first gui_task execution -- never at import time
    and never on a tick that executes nothing.
    """
    global _STORE_INPUT_BACKEND_READY
    if not _STORE_INPUT_BACKEND_READY:
        from driver_core import osal

        osal.register_native_input_backend(full=True)
        _STORE_INPUT_BACKEND_READY = True
    return gui_dispatch.OsalGuiHand()


def _execute_store_dispatch(record, *, hand_factory=None):
    """Execute one claimed store dispatch; returns ``(state, detail)``.

    ``state`` is the receipt outcome the discharge writes: ``delivered``
    only when the run's own discharge record carries the completed
    verdict. Every other outcome -- a refusal verdict from the run, a
    payload the gui_task parser refuses, a kind this watch does not
    execute -- is ``failed`` with the reason as the detail, so the
    dispatch stays armed under the claim machine's attempt policy
    instead of being consumed by a run that did not deliver it.
    """
    kind = record.get("dispatch_kind")
    if kind != gui_dispatch.GUI_TASK_ACTION:
        return "failed", (f"dispatch kind {kind!r} is not executed by "
                          f"this watch")
    try:
        plan = gui_dispatch.parse_gui_task(record.get("payload") or {})
    except gui_dispatch.GuiTaskRefused as error:
        return "failed", f"the gui_task payload was refused: {error}"
    hand = (hand_factory or _store_gui_hand)()
    outcome = gui_dispatch.run_gui_task(plan, hand=hand)
    if outcome.get("verdict") == gui_dispatch.VERDICT_COMPLETED:
        return "delivered", str(outcome.get("detail") or "")
    return "failed", f"{outcome.get('verdict')}: {outcome.get('detail')}"


def poll_store_dispatches(*, store=None, gate=None, hand_factory=None,
                          readiness=None):
    """One store-native sweep: discover, claim, execute, discharge.

    Returns True when one dispatch was executed and discharged. The
    readiness evaluation runs first and gates everything after it: on a
    refusal the sweep returns False having made no store read at all,
    so a readiness-refused tick leaves neither a claim record nor a
    discharge for a pending dispatch (#995 c.7463824245). Discovery is
    the store's own pending read, filtered to the lanes this watch
    serves through the canonical lane table -- a dispatch naming no
    registered lane is not this watch's to claim and stays armed for
    the watch that serves it. A claim the gate refuses (a live lease
    held by another instance, a terminal hold) is the claim machine's
    named outcome, so the sweep moves to the next pending dispatch
    rather than spending the tick on it; one executed dispatch is the
    sweep's unit of work, as one comment dispatch is the poll's.
    """
    evaluate = readiness if readiness is not None else guard_approval
    try:
        evaluate()
    except Exception as error:  # a readiness refusal claims nothing
        print(f"store dispatch sweep skipped: readiness refused "
              f"({type(error).__name__}: {error})", flush=True)
        return False
    tick_envelope("store-dispatch-sweep")
    store = store or _claim_store()
    if store is None:
        return False
    gate = gate or driver_state_store.ClaimGate(store)
    for record in store_dispatch.pending_dispatches(store):
        dispatch_id = record.get("dispatch")
        try:
            lane = lane_for_name(str(record.get("lane") or ""))
        except LaneIdentityError:
            continue
        try:
            store_dispatch.claim_dispatch(store, gate, dispatch_id,
                                          thread=lane.thread)
        except (store_dispatch.DispatchRefused,
                driver_state_store.ClaimRefused):
            continue
        try:
            state, detail = _execute_store_dispatch(
                record, hand_factory=hand_factory)
        except Exception as error:  # an execution fault is a failed attempt
            state, detail = ("failed",
                             f"execution error: {type(error).__name__}: "
                             f"{error}")
        try:
            store_dispatch.discharge_dispatch(store, gate, dispatch_id,
                                              state, detail=detail)
        except Exception as error:  # the claim stands; its TTL frees it
            print(f"store dispatch {dispatch_id} discharge failed: "
                  f"{type(error).__name__}: {error}", flush=True)
        return True
    return False


def lane_in_turn():
    """Is the lane mid-turn (the composer's stop disc), idle, or unreadable?

    Measured on the standing restart path: a claim taken while the lane is
    still turning can only complete as "already in a turn; no input sent", and
    the at-most-once claim is then spent without a delivery. Reading the cue
    before claiming keeps a duty waiting without spending the claim. ``None``
    means the window could not be read; the caller keeps its old behaviour
    rather than treating unknown as busy forever.
    """
    if os.name != "nt":
        return None
    try:
        from PIL import Image
        from .windows_freebuff_capture import FreeBuffWindow, capture_window_png
        from .windows_freebuff_dispatch import Dispatch

        window = FreeBuffWindow(settle=2.0)
        path = Path(tempfile.gettempdir()) / f"harness-lane-busy-{os.getpid()}.png"
        try:
            capture_window_png(window.handle, path)
            with Image.open(path) as image:
                return Dispatch.stop_visible(image.convert("RGB"))
        finally:
            path.unlink(missing_ok=True)
    except Exception as error:
        print(f"lane-in-turn read failed: {type(error).__name__}: {error}")
        return None


def wait_for_quiet_window(quiet_seconds=QUIET_WINDOW_SECONDS, limit_seconds=HOLD_LIMIT_SECONDS,
                          idle=None, sleep=None, clock=None, stopped=None):
    """Hold for owner activity, then resume -- never park on the first movement.

    Returns True once ``quiet_seconds`` of no external input have passed, and
    False when the wait exceeds ``limit_seconds`` (the caller parks with the
    label "held for owner activity, timed out", never as a silent failure).
    """
    idle = idle or desktop_idle
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    stopped = stopped or _driver_stopped
    started = clock()
    while not idle():
        # A stop that lands mid-hold must end the wait: the tick may not wake up
        # and take the foreground after the owner stopped it (measured
        # 2026-12-02: a tick started at 19:49:29Z was still holding when the
        # owner stopped the driver at 19:50:39Z).
        if stopped():
            return False
        if clock() - started >= limit_seconds:
            return False
        sleep(5)
    return True


def _driver_stopped():
    """True while the recorded control is stopped or paused."""
    control = local_control_state()
    return (not control["enabled"]) or control["paused"]


def foreground_blocker():
    """Return (hwnd, pid, title) when a non-FreeBuff window holds foreground and blocks focus.

    Mode (d) cure: returning before writing claim-dyn-...json keeps one-shot
    claims unspent during an external foreground lock (e.g. Windows Security).
    """
    if os.name != "nt":
        return None
    from driver_core import osal
    from .windows_freebuff_capture import FreeBuffWindow
    from .windows_focus import activate_exact, activation_refusal

    pids = FreeBuffWindow.processes()
    api_win = osal._WindowsWindowApi()
    hwnd = int(api_win.foreground() or 0)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.GetWindowThreadProcessId.restype = wintypes.DWORD

    def _pid_of(handle):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid))
        return int(pid.value)

    if hwnd and _pid_of(hwnd) in pids:
        return None
    if not pids:
        title = api_win.title_of(hwnd) or "" if hwnd else "no FreeBuff process"
        return (hwnd, _pid_of(hwnd) if hwnd else 0, title or "no FreeBuff window")
    win = object.__new__(FreeBuffWindow)
    win.api = api_win
    win.user = user
    candidates = win.candidates(pids=pids)
    if not candidates:
        title = api_win.title_of(hwnd) or "" if hwnd else "no visible FreeBuff window"
        return (hwnd, _pid_of(hwnd) if hwnd else 0, title or "no visible FreeBuff window")
    target_hwnd, _ = candidates[0]
    # A probe may not take focus while the driver is stopped, paused or isolated:
    # this exact call stole the owner's focus from a test run at 20:28:55Z.
    if not activation_refusal() and activate_exact(target_hwnd, api_win.foreground):
        return None
    holder = int(api_win.foreground() or 0)
    holder_pid = _pid_of(holder) if holder else 0
    holder_title = api_win.title_of(holder) or "" if holder else "unknown foreground window"
    return (holder, holder_pid, holder_title)


LAST_SCAN = {}


def current_evidence():
    return dict(LAST_SCAN) or None


def describe_scan(evidence):
    """Render the scan's own counts.

    ``heartbeat`` used to take a literal string, so a tick that had scanned
    nothing and a tick that had scanned everything said the same words - the
    2026-11-24 blindness ran ~8 h behind heartbeats that read "no unclaimed
    dispatches". Every number here is measured by ``scan_dispatch_comments`` in
    the same tick that posts it.
    """
    if not evidence:
        return ""
    text = (f"scan=#{evidence.get('scan_issue', 0)} post=#{evidence.get('post_issue', 0)}; "
            f"scan saw {evidence.get('owner', 0)} owner comment(s) through "
            f"#{evidence.get('scanned_through', 0)}; "
            f"{evidence.get('dispatches', 0)} dispatch-shaped and parseable; "
            f"{evidence.get('claimable', 0)} claimable")
    unparsed = evidence.get("unparsed") or ()
    if isinstance(unparsed, dict):
        text += "; not claimable: " + ", ".join(
            f"#{cid} ({reason})" for cid, reason in sorted(unparsed.items()))
    elif unparsed:
        text += "; not claimable: " + ", ".join(f"#{cid}" for cid in sorted(unparsed))
    if "polls" in evidence:
        text += f"; polls={evidence.get('polls', 0)} (304={evidence.get('conditional_304s', 0)})"
    return text


def heartbeat(known, state, evidence=None):
    now = datetime.now(timezone.utc)
    bucket = now.strftime("%Y%m%d-%H") + f"-{now.minute // 15}"
    name = f"heartbeat-{bucket}.json"
    if name not in known:
        checkpoint(name, {"state": state, "evidence": evidence or {}})
        detail = describe_scan(evidence)
        message = f"Vision watch {CUTOVER} heartbeat. {state}."
        if detail:
            message += f" {detail}."
        response = issue_comment(message)
        posted = (response or {}).get("queue_issue")
        scanned = (evidence or {}).get("scan_issue")
        if posted is not None and scanned is not None and int(posted) != int(scanned):
            # The heartbeat is only evidence if it reports on the issue it
            # landed on; a mismatch is named in the same tick, not smoothed over.
            issue_comment(
                f"Vision watch {CUTOVER} POST TARGET MISMATCH: scan read #{scanned} "
                f"but the heartbeat landed on #{posted}.")


#: G8 (#295 c.7231390117): the watch's own scheduled task, registered at logon by
#: harness/laptop_driver_ctl.py. The boot check names it when it is gone.
BOOT_TASK_NAME = "HarnessLaptopDriverWatch"
#: The ledger record of the boot this watch last saw.
BOOT_RECORD = "boot.json"


def registration_state(task=BOOT_TASK_NAME):
    """Is the watch's own auto-start task registered? present | missing | unknown.

    Unknown is its own answer: a PowerShell that cannot be read is not evidence
    that the task is gone, and assuming either way is how a residency claim
    becomes a guess.
    """
    if os.name != "nt":
        return "unknown"
    script = (f"$t = Get-ScheduledTask -TaskName '{task}' -ErrorAction SilentlyContinue; "
              "if ($t) { 'present' } else { 'missing' }")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    reading = ((result.stdout or "") + (result.stderr or "")).casefold()
    if "present" in reading:
        return "present"
    if "missing" in reading:
        return "missing"
    return "unknown"


_UNSET_BOOT = object()

#: A reboot moves the derived boot instant forward by the uptime the machine had
#: at the restart; a clock wobble does not. Measured 2026-11-28: on one boot the
#: Windows marker flipped 22:22:51 -> 22:22:50 -> 22:22:51 across four ticks,
#: because the wall clock and GetTickCount64 beat against each other and the
#: marker is truncated to the second. The comparison treated each flip as a
#: resume and filed two false "resumed unattended on a new boot" heartbeats
#: (queue comments 7243071455 and 7243122580) on a machine that never rebooted.
#: Only a forward shift of at least this much is a boot; anything else is the
#: same boot and files nothing.
BOOT_MIN_SHIFT = timedelta(seconds=120)


def boot_shift(previous, marker):
    """How far ``marker`` moved from ``previous``, or None when unreadable."""
    try:
        prior = datetime.strptime(str(previous), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        current = datetime.strptime(str(marker), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return current - prior


def record_boot_residency(known, *, now=None, marker=_UNSET_BOOT, registration=None):
    """The post-boot self-check: name residency, never assume it (G8).

    Returns one of ``registration-lost``, ``boot-unknown``, ``boot-first-seen``,
    ``boot-resumed`` or ``already-resident``. Only a boot that moved forward by
    ``BOOT_MIN_SHIFT`` files the resume heartbeat; the same boot, a sub-minute
    wobble and a backward step all file nothing - so the record says the watch
    came back on its own after a restart, and never says it twice.
    """
    registration = registration_state() if registration is None else registration
    if registration == "missing":
        name = ("boot-registration-lost-"
                + (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H") + ".json")
        if name not in known:
            checkpoint(name, {"state": "registration-lost", "task": BOOT_TASK_NAME})
            issue_comment(
                f"Vision watch {CUTOVER} boot check: the scheduled task "
                f"`{BOOT_TASK_NAME}` is missing, so this watch will not resume after "
                "the next reboot. Nothing was re-registered automatically; install "
                "the task again at the control surface.")
        return "registration-lost"
    marker = boot_marker(now) if marker is _UNSET_BOOT else marker
    if marker is None:
        return "boot-unknown"
    # Absence is answered by the listing this tick already holds, not by an
    # error message: a missing boot.json comes back from the contents API as
    # "GitHub GET failed ... Not Found (HTTP 404)", so a message test read the
    # first boot as unreadable and the live check silently never recorded it
    # (measured 2026-11-28: three ticks at dadfa608, no boot.json, no filing).
    if BOOT_RECORD not in known:
        prior = None
    else:
        try:
            prior = read_checkpoint(BOOT_RECORD)
        except RuntimeError as error:
            if "not readable" in str(error) or "Not Found" in str(error):
                prior = None
            else:
                # A ledger that cannot be read is not a ledger without a record:
                # filing a boot here would claim a resume nobody observed.
                return "boot-unknown"
        except Exception:  # noqa: BLE001 - any transport failure is "unknown"
            return "boot-unknown"
    if not isinstance(prior, dict):
        checkpoint(BOOT_RECORD, {"state": "boot-first-seen", "boot": marker})
        issue_comment(f"Vision watch {CUTOVER} boot check: first boot recorded ({marker}).")
        return "boot-first-seen"
    if prior.get("boot") == marker:
        return "already-resident"
    shift = boot_shift(prior.get("boot"), marker)
    if shift is None:
        # A record this boot cannot be compared to proves nothing about the
        # current boot, so it neither files a resume nor rewrites the record.
        return "boot-unknown"
    if shift < BOOT_MIN_SHIFT:
        # A one-second wobble, or a marker that stepped backwards, is the same
        # boot: the derived instant is noisy to the second, not a new machine.
        return "already-resident"
    checkpoint(BOOT_RECORD, {"state": "boot-resumed", "boot": marker,
                             "previous": prior.get("boot")})
    issue_comment(
        f"Vision watch {CUTOVER} boot check: resumed unattended on a new boot "
        f"({marker}; previous {prior.get('boot')}).")
    return "boot-resumed"


def boot_self_check(known):
    """G8: run the residency check without letting it break a tick.

    A boot check that cannot read the ledger is not a reason to skip the
    queue; it is reported as ``boot-unknown`` and the tick continues.
    """
    try:
        return record_boot_residency(known)
    except Exception:  # noqa: BLE001 - a self-check never fails a tick
        return "boot-unknown"


def canary(evidence):
    """Prove this tick could see, and name it when it could not.

    The expected cure shape for the blindness class: a tick that read an empty
    or unadvanced page must fail loudly instead of reporting a quiet success.
    """
    problems = []
    if not evidence.get("owner"):
        problems.append("the scan returned no owner comments at all")
    if not evidence.get("scanned_through"):
        problems.append("the scan advanced no cursor")
    return problems


def report_claim_fault(known, error):
    """Alert the live queue once per hour per claim-loop failure signature (Mode (c)/R20)."""
    now = datetime.now(timezone.utc)
    detail = f"{type(error).__name__}: {error}"
    digest = hashlib.sha256(detail.encode("utf-8")).hexdigest()[:8]
    name = "canary-fault-" + now.strftime("%Y%m%d-%H") + f"-{digest}.json"
    if name in known:
        return False
    if isinstance(known, set):
        known.add(name)
    try:
        checkpoint(name, {"state": "claim-loop-fault", "error": detail})
    except (RuntimeError, OSError):
        if isinstance(known, set):
            known.discard(name)
        return False
    try:
        issue_comment(f"Vision watch {CUTOVER} canary FAILED: claim-loop fault ({detail}).")
    except (RuntimeError, OSError):
        return False
    return True


def report_foreground_blocked(known, cid, thread, blocker):
    """Alert the live queue once per hour per blocked dispatch/holder, claim unspent."""
    hwnd, pid, title = blocker
    now = datetime.now(timezone.utc)
    sig = f"{cid}:{pid}:{title}"
    digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:8]
    name = "foreground-blocked-" + now.strftime("%Y%m%d-%H") + f"-{digest}.json"
    if name in known:
        return False
    known.add(name)
    checkpoint(name, {
        "dispatch": cid, "thread": thread, "state": "foreground-blocked",
        "hwnd": hwnd, "pid": pid, "title": title,
    })
    issue_comment(
        f"Vision watch {CUTOVER} foreground BLOCKED before claim on #{cid} / `{thread}`: "
        f"hwnd {hwnd} pid {pid} title {title!r}; claim kept unspent for retry."
    )
    return True


def report_stale_pickup(known, cid, thread, age_seconds, reason):
    """Alert the live queue at most once per 15m bucket when a dispatch exceeds 300s."""
    now = datetime.now(timezone.utc)
    bucket = now.strftime("%Y%m%d-%H") + f"-{now.minute // 15}"
    digest = hashlib.sha256(f"{cid}:{reason}".encode("utf-8")).hexdigest()[:8]
    name = f"stale-pickup-{bucket}-{digest}.json"
    if name in known:
        return False
    if isinstance(known, set):
        known.add(name)
    checkpoint(name, {
        "dispatch": cid, "thread": thread, "state": "stale-pickup",
        "age_seconds": round(age_seconds, 1), "reason": reason,
    })
    issue_comment(
        f"Vision watch {CUTOVER} pickup SLA ALERT on #{cid} / `{thread}`: "
        f"unclaimed after {int(age_seconds)}s (>300s) while {reason}."
    )
    return True


CURSOR = re.compile(r"^cursor-(\d+)\.json$")


def advance_cursor(evidence, known=()):
    """Hold the scan's position durably, without a write on every tick.

    ``?since=DYNAMIC_SINCE`` is a constant, so every tick re-reads the same two
    days and a 403 part-way through a page leaves no record of how far the last
    complete scan actually reached. The watermark records that position and only
    writes when it moves.

    It is ``cursor-<id>.json``, not ``cursor.json``: the ledger is create-only
    by design (that is what makes a claim at-most-once), and a rewrite of an
    existing path is refused with HTTP 422 "sha wasn't supplied" - measured on
    the first live paused tick at 2026-11-25T04:27Z.
    """
    position = evidence.get("scanned_through") or 0
    if not position:
        return evidence
    reached = [int(match.group(1)) for name in known if (match := CURSOR.match(name))]
    highest = max(reached, default=0)
    evidence["cursor_advanced"] = position > highest
    if position > highest:
        checkpoint(f"cursor-{position}.json", {
            "scanned_through": position,
            "comments": evidence.get("scanned", 0),
            "at": datetime.now(timezone.utc).isoformat(),
        })
    return evidence


def cure_eligible(output, reasons, allowed_actions=()):
    traces = sorted(output.glob("**/driver.jsonl"))
    receipt = output / "runner.jsonl"
    if not traces or not receipt.is_file() or not AuditLog(receipt).verify().ok:
        return False
    if any(not AuditLog(trace).verify().ok for trace in traces):
        return False
    results = [json.loads(line) for line in receipt.read_text(encoding="utf-8").splitlines()]
    if not any(r["step_id"] == "result" and all(reason in r["state"] for reason in reasons)
               for r in results):
        return False
    for trace in traces:
        for line in trace.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["kind"] != "action":
                continue
            params = row.get("consent", {}).get("params", {})
            if (row.get("action") in {"send_freebuff", "type_freebuff"}
                    or "composer" in params.get("control", "").casefold()
                    or (row.get("ok") and row["step_id"] not in allowed_actions)):
                return False
    return True


def dynamic_phase_timeout(item):
    """Per-phase bound for one claimed dynamic dispatch.

    Measured 2026-11-24: CivicScope (dispatch 7127711668) reached page 11 of the
    expanded session walk and was parked at the old 240 s bound while still
    censusing, so the bound - not the lane - ended the run. Expanding every
    collapsed section makes the walk deeper by design (that is the cure for the
    Kalshi and Harness Audit refusals), so the bound has to cover the deeper list
    the app actually renders. The walk still stops at its own end test; this only
    stops the clock from cutting a real census short.
    """
    return 480 if item else 240


#: Ordered lane aliases, derived from the manifest. The order is each row's
#: ``alias_rank``, which is the order this table has always been tried in.
LANE_ALIASES = _lane_aliases()


_STOP_EPISODE_LANE = (
    (re.compile(r"\bL1-STOP-\d+\b", re.I), THREAD),
    (re.compile(r"\bSCM-STOP-\d+\b", re.I), SCM_THREAD),
)
_OPENING_STOPPED = re.compile(
    r"^\s*(?:[\ufeff#>*\-\s]+|\*{2})*([^\n:]+?)\s+is\s+(?:PRESUMED\s+)?STOPPED\b",
    re.I | re.M,
)


def _lane_thread_from_dispatch(body):
    """Which lane is this dispatch addressed to?

    Forms in the oversight's own history: a thread id anywhere in the body,
    a ``Lane:`` line, the lane/episode named in the banner (7145072019,
    7146588401, 7176494509 ``RESTART DISPATCH - episode L1-STOP-1112``), or an
    explicit opening subject declaration (``Lane 1 is PRESUMED STOPPED``).

    Arbitrary body prose is still not read: a lane mentioned in discussion prose
    cannot redirect a dispatch.
    """
    thread_pattern = re.compile(r"\b(" + "|".join(re.escape(tid) for tid in SESSIONS) + r")\b")
    match = thread_pattern.search(body)
    if match:
        return match.group(1)
    lane_line = re.search("^" + _MD_PREFIX + r"Lane\*{0,2}:\s*(.+)$", body, re.I | re.M)
    non_empty = [re.sub(r"^[\ufeff#>*\-\s]+|\*{2}", "", ln).strip()
                 for ln in body.splitlines() if ln.strip()]
    if lane_line:
        text = lane_line.group(1).casefold()
    else:
        banner = non_empty[0] if non_empty else ""
        text = banner.casefold()
        for pat, tid in _STOP_EPISODE_LANE:
            if pat.search(banner):
                return tid
    # The banner and ``Lane:`` paths refuse ambiguity too: a line naming two
    # lanes must not bind whichever alias sorts first (#971 review).
    #
    # U2: the line is resolved by a canonical handle only - a session UUID, its
    # pinned thread, a registry stem, or a dispatch alias. The painted row
    # title is navigation, not identity: the owner has retitled sessions, and a
    # delivery bound to the title would move with the rename. A title-only line
    # is refused by name.
    named = None
    try:
        named = _lane_for_handle(text)
    except LaneIdentityError as error:
        if error.reason == "ambiguous-lane":
            return None
    if named is not None:
        return named.thread
    if not lane_line and non_empty:
        head_block = "\n".join(non_empty[:3])
        if stopped := _OPENING_STOPPED.search(head_block):
            subj = stopped.group(1).casefold()
            try:
                return _lane_for_handle(subj).thread
            except LaneIdentityError as error:
                if error.reason == "ambiguous-lane":
                    return None
    return None


_MD_PREFIX = r"\ufeff?(?:[ \t]+|[#*>-]+[ \t]+)*\*{0,2}"
# Measured 2026-11-25T04:30Z: dispatch 7151203687 (Lane 1, L1-STOP-1035) writes
# its instruction as "Runner: in-place restart only - exactly \"continue in
# full\"", which none of the Action forms matched, so the dispatch that the
# oversight filed to bring this lane back was unreadable by the watch that was
# supposed to execute it. Also tolerate Markdown bold/heading prefixes (7154645137).
# Measured 2026-11-25T21:02Z: dispatch 7174526907 writes its instruction as
# "Requested runner action: in-place restart only - exactly \"continue in
# full\"". The qualifier in front of "Action" made a live restart unreadable, so
# the two-word lead-in is declared rather than special-cased.
RUNNER_ACTION = re.compile(
    "^" + _MD_PREFIX
    + r"(?:(?:Requested\s+)?(?:Runner\s+)?Action"
    + r"(?:\s+(?:for\s+the\s+runner(?:\s+alone)?|requested))?"
    + r"|Requested\s+runner\s+action|Runner)\*{0,2}\s*[:(]",
    re.I | re.M)
# A STEER hands the runner text to deliver rather than a bounded restart; it is
# never claimed, but 7149636711 carried the owner's whole sequencing order and
# must be named rather than dropped into an empty queue.
STEER_TEXT = re.compile("^" + _MD_PREFIX + r"Text\s+for\s+the\s+runner\b", re.I | re.M)
CANCELLATION = re.compile("^" + _MD_PREFIX + r"(?:OVERSIGHT\s+)?CANCELLATION\b", re.I | re.M)
EPISODE = re.compile(r"episode\*{0,2}:?\s+([A-Za-z0-9][A-Za-z0-9-]{3,})", re.I)
STAGED_CARRIER_RESUME = re.compile(
    r"\bResume\s*(?:->|\u2192|then)\s*Start\b[^\n]{0,80}\bstaged\b"
    r"|\bResume\s+mission\b[^\n]{0,80}\bStart(?:\s+mission)?\b",
    re.I,
)
# The oversight's own banners are not one shape: measured on #684, dispatches
# arrived as "RESTART DISPATCH", "## RESTART DISPATCH", "VISION DRIVER DISPATCH",
# "OVERSIGHT RESTART DISPATCH" (7143702385) and "LANE CONTINUATION WATCH"
# (7124370203, 7124855073), and the steer 7149636711 as "STEER DISPATCH". The
# narrow pattern is why the census could claim "zero unclaimed dispatches" while
# four of those sat unread; a banner that matches here still has to carry an
# instruction line and the exact continuation before anything is claimed.
DISPATCH_BANNER = re.compile(
    "^" + _MD_PREFIX
    + r"(?:(?:OVERSIGHT\s+)?(?:(?:VISION\s+DRIVER\s+)?(?:RESTART\s+|STEER\s+)?|BURN\s+WINDOW\s+)DISPATCH\b"
    r"|LANE\s+CONTINUATION\s+WATCH\b)",
    re.I,
)


# Burn-window dispatches write the instruction mid-paragraph ("... State: staged
# since 12:03 HST with its /mission carrier ... Action: re-read session state
# <=60s before acting; restart in place (Resume -> Start on the staged carrier)").
# Measured 2026-11-25: all six 08:51Z burn rows matched the banner and resolved
# to a lane, and failed only this line-start rule, so they sat in every
# heartbeat's "not claimable" list for three hours while oversight read the
# 2-minute tick cadence as the delay. The widening is burn-window only: a
# mid-paragraph "Action:" in any other banner is still not an instruction.
BURN_WINDOW_BANNER = re.compile("^" + _MD_PREFIX + r"BURN\s+WINDOW\s+DISPATCH\b", re.I)
BURN_INLINE_ACTION = re.compile(r"(?:^|\s)Action\*{0,2}:\s*\S", re.I)


FENCE_OPEN = re.compile(r"^[ \t]*(```+|~~~+)[^\n]*$")
# Only an explicit block designation may reach a fence. "exactly" is NOT one:
# a dispatch that says `send exactly "continue in full"` and later fences its
# evidence (config, log, JSON) must never be executed with that evidence as its
# prompt. Measured 2026-11-29 (Codex P1 on #871): `exactly` plus a later
# "Evidence (configuration, not instructions)" fence returned the JSON as text.
BLOCK_DESIGNATION = re.compile(
    r"\b(?:send|type|enter|deliver)\s+the\s+(?:block|text|fence[d]?\s+block)\s+below\b"
    r"|\bthe\s+(?:fenced\s+)?block\s+below\b"
    r"|\bfenced\s+block\b",
    re.I)
QUOTED_INLINE = re.compile(r"[\"\u201c]([^\n\u201d]{3,})[\"\u201d]")


def designated_text(body, instruction=None):
    """The text this dispatch designates, or None when it designates none.

    Two forms only, both bound to the instruction line itself:

    * an inline quote on that line (``send exactly "fix the flaky test"``), and
    * an announced block whose opener is the very next non-empty line
      (``send the block below:`` then a fence).

    A fence that appears anywhere else is evidence, never input. A quote that is
    only the registered continuation is not a designation either - that case
    still resolves the lane's own prompt, so the carrier is never improvised
    from a dispatch quote.
    """
    if instruction is None:
        return None
    tail = body[instruction.end():]
    newline = tail.find("\n")
    line = tail if newline < 0 else tail[:newline]
    rest = "" if newline < 0 else tail[newline + 1:]
    inline = QUOTED_INLINE.search(line)
    if inline is not None:
        text = inline.group(1).strip()
        return None if (not text or text == CONTINUATION) else text
    if not (line.rstrip().endswith(":") or BLOCK_DESIGNATION.search(line)):
        return None
    lines = rest.splitlines()
    opener = next((index for index, row in enumerate(lines) if row.strip()), None)
    if opener is None:
        return None
    opening = FENCE_OPEN.match(lines[opener])
    if opening is None:
        return None
    marker = opening.group(1)
    body_lines = []
    for row in lines[opener + 1:]:
        if row.strip().startswith(marker[:3]) and row.strip().strip(marker[0]) == "":
            text = "\n".join(body_lines).strip("\n")
            return None if (not text.strip() or text.strip() == CONTINUATION) else text
        body_lines.append(row)
    return None


def _lane_name(thread):
    """The lane's registered name, from the manifest table alone.

    U2: the registry's session UUID is an identity, not a name. Substituting it
    here made the prompt lookup depend on whichever UUID the registry happened
    to hold, so a moved session changed the lane's name. A row with no table
    entry keeps its canonical thread and is parked by stem if it has one.
    """
    if thread in SESSIONS:
        return SESSIONS[thread][0]
    return str(thread)


def lane_prompt(thread, parsed):
    """The text and standing flag for a claimed dispatch, or PromptMissing.

    A dispatch that designates its own text is sent verbatim and is NOT a
    standing restart: the lane's registered prompt is resolved only for the
    continuation/staged-resume forms, where "continue in full" is the
    instruction and the carrier is the lane's own registered text.
    """
    if parsed.get("mode") == "custom-text":
        text = parsed["text"]
        # Provenance is not the safety flag. A dispatch that designates its own
        # text is still an UNATTENDED restart: it keeps the standing guards
        # (approval read, desktop-idle hold, foreground reclaim after a verified
        # foreground) so owner activity mid-execution holds instead of being
        # typed over. Only the text source differs, and it is recorded as such.
        return ({"text": text,
                 "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                 "file": None,
                 "lane": _lane_name(thread),
                 "source": "dispatch"}, True)
    # The registry file is named by the manifest's stem, not by slugging the
    # display name: "Workspace Audit" registers as audit-workspace.md, and
    # slugging the label parked the lane as unregistered (#971 review).
    return standing_prompts.resolve(runtime_root(), _lane_name(thread),
                                    stem=_registry_stem_for(thread)), True


REFUSAL_FILED = "refused-{}.json"


def file_shape_refusal(known, cid, reason):
    """File a refusal as a named defect the same cycle, once per dispatch.

    A dispatch-shaped instruction the watch cannot read used to exist only as a
    cause code in the heartbeat, where the oversight had to notice it. The same
    cause is now posted once, by name, so a refusal is a filed defect and not a
    silently dropped instruction; the checkpoint keeps it to one filing however
    many ticks pass.
    """
    name = REFUSAL_FILED.format(cid)
    if isinstance(known, set) and name in known:
        return
    checkpoint(name, {"dispatch": cid, "refused": reason})
    if isinstance(known, set):
        known.add(name)
    issue_comment(
        f"Vision watch refused dispatch #{cid}: {reason} - no input was sent. "
        "Re-file the same instruction in a readable shape (a dispatch banner, an "
        "instruction line, then the exact text to send) and it will be claimed. "
        f"(refused {_utc_stamp(datetime.now(timezone.utc))})")


def restart_dispatch(body):
    """Is this comment a restart dispatch, whatever banner the oversight used?

    The header used to have to start with the literal words "RESTART DISPATCH".
    Dispatch 7122154514 instead leads with "DISPATCH - LANE 1 RESTART, RETRY
    UNDER THE CURED BOUND", so the reserved retry was unclaimable while the
    watch reported "no unclaimed dispatches". A banner that opens with DISPATCH
    counts only when RESTART is named in the same opening block; the runner's
    instruction line and the exact quoted continuation are still required by
    the caller, so naming a lane is not by itself an instruction.
    """
    if not DISPATCH_BANNER.match(body):
        return False
    first = next(
        (re.sub(r"^[\ufeff#>*\-\s]+|\*{2}", "", line).strip()
         for line in body.splitlines() if line.strip()),
        "",
    )
    if re.match(r"^(?:OVERSIGHT\s+)?(?:(?:VISION\s+DRIVER\s+)?RESTART|BURN\s+WINDOW)\s+DISPATCH\b", first, re.I):
        return True
    return "RESTART" in body[:600].upper()


def episode_closed(comments, comment, parsed):
    """Has the oversight cancelled this dispatch's own episode?

    Every restart dispatch states its own bound: "execute only while episode X is
    still OPEN". Until 2026-11-25 no code read an episode's state at all; the
    claim scan relied on the claim file and the 24-hour TTL, so a dispatch filed
    against a long-closed episode (7129310215, L1-STOP-974) still executed.
    Charts supersession (a newer restart for the lane) and an owner CANCELLATION
    that names this dispatch or its episode both close it. A cancellation that
    names only the lane does not: 7144433519 cancelled L1-STOP-1010 by name, not
    every later Lane 1 episode.
    """
    body = _comment_body(comment)
    match = EPISODE.search(body)
    episode = match.group(1).casefold() if match else None
    for other in comments:
        if other.get("id", 0) <= parsed["comment_id"] or not owner(other):
            continue
        text = _comment_body(other)
        if not CANCELLATION.search(text):
            continue
        if str(parsed["comment_id"]) in text:
            return True
        if episode and episode in text.casefold():
            return True
    return False


def _write_local(state_dir, name, event):
    """Mirror a checkpoint beside the runner's local state, atomically.

    The durable ledger copy lives on GitHub, but the scan needs the armed-at
    stamp without an extra API read on every tick, and a marker that exists in
    only one of the two places is a gate that disagrees with itself.
    """
    path = state_dir / name
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(event), encoding="utf-8")
    tmp.replace(path)


def _rotate_attempt(out, state_dir, item):
    """Park a finished attempt's evidence so the next attempt starts clean.

    The runner creates ``search``/``query``/``select``/``prepare`` under the
    dispatch directory and fails with FileExistsError when a re-armed claim
    reuses it (measured on the first v2 retry, 10:36:46Z). The evidence is
    moved aside, never deleted.
    """
    attempts = state_dir / "attempts"
    attempts.mkdir(parents=True, exist_ok=True)
    stamp = _utc_stamp(datetime.now(timezone.utc)).replace(":", "")
    target = attempts / f"{item}-{stamp}"
    try:
        out.rename(target)
        return target
    except OSError:
        return None


def stale_attempt(out, state_dir, item):
    """Park a previous claim's evidence so the new claim starts clean.

    A claim that died without a result leaves its phase directories behind, and
    the next claim's child creates them exclusively: measured on b8601c27
    (11:50:16 and 11:50:33), two claims parked instantly with FileExistsError on
    '.../deliver' because the 11:46 claim never wrote a result. The evidence is
    parked under attempts/, never deleted.
    """
    if (out / "runner.jsonl").exists():
        return _rotate_attempt(out, state_dir, item)
    return None


def duty_runner_executes(marker):
    """Has delivery failed enough that the runner executes the duty itself?"""
    return bool((marker or {}).get("runner_execute"))


def arm_runner_execute(state_dir, item, cid, thread, reason):
    """Arm the next claim to execute the duty in the runner, and return the marker.

    One step, so a park can never leave the fallback unarmed: measured on
    68650b52 and c49b10d8, every deliver timeout ended as a plain park and the
    very next claim watched the lane again instead of running the duty.
    """
    armed = {"dispatch": cid, "thread": thread,
             "armed_at": _utc_stamp(datetime.now(timezone.utc)),
             "ready": True, "runner_execute": True,
             "last_error": str(reason)[:200]}
    _write_local(state_dir, f"retry-{item}.json", armed)
    checkpoint(f"retry-{item}.json", armed)
    return armed


def delivery_already_failed(out, state_dir, item, *, since=None):
    """Did a previous attempt's deliver child leave a durable failure record?

    The child writes ``deliver/failure.json`` beside the frames it polls when
    it never paints an idle control, and ``attempts/<item>-<stamp>/`` keeps
    that file for good once the claim is rotated. The per-claim runner.jsonl
    could not carry this: measured on c49b10d8, five rotated attempts held
    zero result records, so a scan of that log never armed the fallback.

    ``since`` bounds the scan to failures recorded after that stamp. A runner
    execution re-arms the duty instead of spending it (defect c.7258946387), so
    an old failure must not keep re-authorising executions: only a delivery
    that failed *after* the last execution is new evidence that the lane still
    cannot take the duty.
    """
    for path in sorted((state_dir / "attempts").glob(f"{item}-*/deliver/failure.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not (isinstance(record, dict) and record.get("reason")):
            continue
        if since:
            at = str(record.get("at") or "")
            try:
                if _parse_iso(at) <= _parse_iso(str(since)):
                    continue
            except (TypeError, ValueError):
                if at <= str(since):
                    continue
        return True
    return False


def duty_rearmed(state_dir, item):
    """The re-arm record of a duty the runner has already executed, if any."""
    try:
        record = json.loads((state_dir / f"rearm-{item}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return record if isinstance(record, dict) else {}


def rearm_duty(state_dir, item, cid, thread, reason, *, executed_at=None, claim=None,
               state="re-armed"):
    """Hand a runner-executed duty back to its lane instead of spending it.

    Defect of record (#295 c.7258946387): the v3 duty was claimed in 9 s at
    05:56, executed by the runner at 06:07, and the lane stopped minutes later
    with nothing armed, because execution wrote a terminal receipt and the duty
    was gone. An instruction run in the runner is a deferral with a receipt,
    never a discharge: the duty is owed to the lane until a delivery lands
    there or a named failure is filed.
    """
    executed_at = executed_at or _utc_stamp(datetime.now(timezone.utc))
    rearmed = {
        "dispatch": cid,
        "thread": thread,
        "state": state,
        "awaiting": "lane-stop",
        "delivery_pending": True,
        "runner_executed_at": executed_at,
        "rearmed_at": _utc_stamp(datetime.now(timezone.utc)),
        "reason": str(reason)[:200],
    }
    _write_local(state_dir, f"rearm-{item}.json", rearmed)
    checkpoint(f"rearm-{item}.json", rearmed)
    (state_dir / f"retry-{item}.json").unlink(missing_ok=True)
    if claim:
        (state_dir / claim).unlink(missing_ok=True)
    return rearmed

def duty_hold(state_dir, item):
    """The terminal hold in force for a duty, if any."""
    try:
        record = json.loads((state_dir / f"hold-{item}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return record if isinstance(record, dict) else {}


def hold_duty(state_dir, item, cid, thread, reason, *, fingerprint="", claim=None):
    """Hold a duty terminally: one filing, then silence until its cause moves.

    #295 item 4. A hold is a state, not an attempt, so repeating it is not news.
    Measured on #844 2026-11-29 17:48-18:14Z: a held duty stayed claimable and
    every tick re-claimed it and re-filed the ack plus the hold -- 6-9 comments
    a minute for 26 minutes, stopped only when oversight revoked the duty by
    name. ``fingerprint`` names the cause; the same cause is the same state and
    files nothing. Returns ``(record, first)``.
    """
    now = _utc_stamp(datetime.now(timezone.utc))
    existing = duty_hold(state_dir, item)
    if existing and fingerprint and existing.get("fingerprint") == fingerprint:
        existing["observed"] = int(existing.get("observed") or 1) + 1
        existing["observed_at"] = now
        _write_local(state_dir, f"hold-{item}.json", existing)
        if claim:
            (state_dir / claim).unlink(missing_ok=True)
        return existing, False
    rearmed = rearm_duty(state_dir, item, cid, thread, reason, claim=claim,
                         state="held")
    record = dict(rearmed)
    record.update({"fingerprint": fingerprint or "unspecified", "held_at": now,
                   "observed": 1, "filed": True})
    _write_local(state_dir, f"hold-{item}.json", record)
    checkpoint(f"hold-{item}.json", record)
    # R3: the same cause in the store, so a terminal hold binds the claim gate
    # instead of existing only as a marker file the next scan may not read.
    store = _claim_store()
    if store is not None:
        try:
            driver_state_store.ClaimGate(store).hold(
                item, reason, fingerprint=record["fingerprint"],
                dispatch=cid, thread=thread)
        except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError):
            pass
    return record, True


def clear_duty_hold(state_dir, item):
    """A hold stops when its cause moves, and the duty is claimable again."""
    path = state_dir / f"hold-{item}.json"
    if not path.exists():
        return False
    path.unlink(missing_ok=True)
    store = _claim_store()
    if store is not None:
        try:
            store.release_hold(item)
        except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError):
            pass
    return True


SENSOR_HOLD_PREFIX = "ui-unreadable:"

#: One sensor hold is re-probed at most this often. Measured 2026-12-05: the
#: release ran on every tick, so a hold whose reading had not changed launched a
#: phase child - a desktop capture plus OCR - on every poll, and each probe's
#: record was named to the second, so the second probe of a tick overwrote the
#: first verdict. The same call also runs twice in one tick (the marker path and
#: the store-only refusal path), which doubled that cost. A recorded verdict now
#: stands for this window: the hold is still released from a fresh probe that
#: actually reads, never from a stale one, and a transient read cannot flip the
#: hold off only to re-arm it on the next tick.
HOLD_PROBE_INTERVAL_SECONDS = 60.0


def _last_hold_probe_at(state_dir, item):
    """The newest recorded probe's instant for this item, or ``None``.

    Parsed with the exact stamp shape ``_utc_stamp`` writes, because the oldest
    supported interpreter is 3.9 and ``fromisoformat`` does not read a trailing
    ``Z`` there. An unreadable record is not a probe: it yields ``None`` and the
    next call probes normally.
    """
    newest = None
    try:
        paths = list(Path(state_dir).glob(f"hold-probe-{item}-*.json"))
    except OSError:
        return None
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            at = datetime.strptime(str(record.get("at") or ""),
                                   "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (OSError, ValueError, TypeError):
            continue
        newest = at if newest is None or at > newest else newest
    return newest


def _record_hold_probe(state_dir, item, check, reading, detail):
    """Keep every probe's verdict on disk: a release without a recorded probe
    reading would be a fabricated clean."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    record = {"item": item, "check": check, "detail": str(detail)[:200],
              "reading": reading if isinstance(reading, dict) else None,
              "at": _utc_stamp(datetime.now(timezone.utc))}
    name = f"hold-probe-{item}-{stamp}.json"
    try:
        (Path(state_dir) / name).write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError:
        pass
    checkpoint(name, record)
    return record


def release_sensor_hold_if_reads(state_dir, item, thread, hold, *, timeout=120):
    """F-HOLD-RELEASE-01: re-probe a sensor-class hold and release it only if
    the named reading now reads.

    Measured 2026-12-01: `dyn-7304230745-315608d2` sat "terminal HELD
    (ui-unreadable:control-row-unattributed)" for 17 re-observations across an
    idle, unblocked machine, and `dyn-7304665092-9ecc3453" held on
    "bind:no session of record" for 22 - a hold whose only exits were a session
    rotation or an owner revocation, so a sensor fault froze the lane forever.

    The probe is a fresh, read-only phase child that takes exactly the named
    reading again. Release requires all of: a fresh `surface.json`, `reads`
    true, and a band that is not the unattributed control row - an unattributed
    row is never readable, so the hold stands.
    """
    fingerprint = str((hold or {}).get("fingerprint") or "")
    if not fingerprint.startswith(SENSOR_HOLD_PREFIX):
        return False
    check = fingerprint[len(SENSOR_HOLD_PREFIX):].split(":", 1)[0].strip() or "unknown"
    last = _last_hold_probe_at(state_dir, item)
    if last is not None \
            and (datetime.now(timezone.utc) - last).total_seconds() < HOLD_PROBE_INTERVAL_SECONDS:
        # A probe already ran inside the stability window - including the other
        # call site in this same tick - and its recorded verdict stands. Nothing
        # is launched here, and nothing is released from the older reading.
        return False
    out = Path(state_dir) / item
    # The phase child's evidence dir is <item>/<phase>; the probe writes its
    # verdict there (measured 22:20:40Z: reading <item>/surface.json found
    # nothing while the child had written <item>/probe-surface/surface.json).
    surface = out / "probe-surface" / "surface.json"
    started = time.time()
    try:
        out.mkdir(parents=True, exist_ok=True)
        surface.unlink(missing_ok=True)
        run_phases(out, thread, AuditLog(out / "probe.jsonl"), ("probe-surface",),
                   standing=True, timeout=timeout)
    except (OSError, RuntimeError, UncertainDriverExit) as error:
        _record_hold_probe(state_dir, item, check, None, f"probe failed: {error}")
        return False
    try:
        reading = json.loads(surface.read_text(encoding="utf-8"))
        fresh = surface.stat().st_mtime >= started - 2
    except (OSError, ValueError, TypeError):
        _record_hold_probe(state_dir, item, check, None, "the probe wrote no surface.json")
        return False
    _record_hold_probe(state_dir, item, check, reading,
                       "fresh probe" if fresh else "the probe file predates this probe")
    if not fresh or reading.get("reads") is not True \
            or reading.get("band_source") == "control-row":
        return False
    clear_duty_hold(Path(state_dir), item)
    issue_comment(
        f"Hold released / `{item}` (`{thread}`): a fresh probe of `{check}` reads "
        f"(composer={reading.get('composer')!r}, band_source={reading.get('band_source')!r}); "
        "the duty is claimable again and the probe is recorded in hold-probe-*.json.")
    return True


def sensor_hold_from_refusal(reason):
    """The hold a store refusal names, as a hold record, when it is sensor-class.

    R3 put a terminal hold in the store as well as on disk, so a duty can be
    refused with "terminal HELD (ui-unreadable:...)" while no ``hold-*.json``
    marker exists. Measured 2026-12-01T22:01:10Z: `dyn-7304230745-315608d2`
    reached 29 refusals with no probe, because the release path only looked at
    the marker file.
    """
    text = str(reason or "")
    marker = "terminal HELD ("
    if marker not in text:
        return {}
    inner = text.split(marker, 1)[1].rsplit(")", 1)[0].strip()
    if not inner.startswith(SENSOR_HOLD_PREFIX):
        return {}
    return {"fingerprint": inner}


def poll_sleep_violations(known, *, limit=3):
    """File every capped in-turn wait once, from the guard's own marker.

    E1/E4 (#295 c.7251869349). The shim at ``~/bin/sleep`` caps and records; the
    watch files the record, so the violation reaches the ledger even when the
    lane that committed it never mentions it. Distinct records only: the same
    line is one filing, not one per tick.
    """
    root = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("TMPDIR") or "/tmp")
    path = root / "harness-freebuff-runner" / "sleep-violations.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    names = known if isinstance(known, set) else set()
    filed = 0
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        digest = hashlib.sha256(line.encode()).hexdigest()[:16]
        name = f"sleep-violation-{digest}.json"
        if name in names:
            continue
        if filed >= limit:
            break
        checkpoint(name, dict(record, rule="sleep-guard", cap=30, state="violation"))
        names.add(name)
        issue_comment(
            f"Vision sleep-guard: a wait of {record.get('requested')}s was capped at "
            f"30s at {record.get('at')} (E1/E4, #295 c.7251869349). Named here so the "
            "turn cannot pass in silence.")
        filed += 1
    return filed


def hold_is_turn_class(record):
    """Is this hold the lane's own turn, which ends by itself at a boundary?

    A turn is a state with a known transition, not an unverifiable surface: the
    deliver channel is authorised (#295 c.7264792576) to wait for it, and the
    lane ending its turn removes the cause. Every other fingerprint names a
    surface this driver cannot verify, and those stay terminal holds.
    """
    fingerprint = str((record or {}).get("fingerprint") or "")
    return fingerprint.startswith(("ui-unreadable:lane-in-turn", "turn:"))


#: Distinct from ``None``: ``None`` means "the probe could not read the lane",
#: which is not a boundary, while this sentinel means "probe it now".
_UNPROBED = object()

#: A turn-class hold may not outlive this bound. Measured 2026-11-30
#: 04:22Z-08:08Z: three held duties (the pin-stamp proof, SCM Lane A, Workspace
#: Audit) sat with ``attempts: 0`` and ``mirror: pending`` while every tick read
#: ``state: active`` and the heartbeat reported zero claimable. The only release
#: test was the app's *foreground* composer, and one abandoned turn paints it
#: forever, so the hold was eternal and silent. A hold older than this is
#: re-armed with a filing; after HOLD_EXPIRY_REARMS of those it is a named
#: terminal failure instead of a duty that waits without end.
TURN_HOLD_MAX_AGE_SECONDS = 1800
HOLD_EXPIRY_REARMS = 3


def turn_hold_age_seconds(record, *, now=None):
    """How long a turn-class hold has stood, or ``None`` when it cannot be aged.

    A record without a readable ``held_at`` is not aged rather than guessed at:
    the release-on-boundary path still applies to it, and a missing stamp must
    never turn into an immediate expiry.
    """
    held_at = str((record or {}).get("held_at") or "")
    if not held_at:
        return None
    try:
        held = _parse_iso(held_at)
    except (TypeError, ValueError):
        return None
    return ((now or datetime.now(timezone.utc)) - held).total_seconds()


ORPHAN_LEASE_LIMIT = 12


def _lease_mirror(kind):
    """The local mirror of the ledger's lease records, or None."""
    root = os.environ.get("HARNESS_WATCH_STATE") or os.path.join(
        os.path.expanduser("~"), ".harness", "driver-watch", "state")
    path = Path(root) / kind
    return path if path.is_dir() else None


def release_orphan_leases(*, now=None, limit=ORPHAN_LEASE_LIMIT):
    """Release every claim whose window closed with no receipt, naming why.

    #295 orphan-lease defect, the twice-carried item: 23 claims stood with no
    receipt, so a reader counting receipts could not tell a lost claim from a
    live one, and the at-most-once rule kept each duty unclaimable forever.

    A lease is released here only when it has expired AND holds no receipt:
    a live lease, an unexpired one, and one whose receipt exists are never
    touched. The release is a ledger checkpoint - the same store the claim
    itself is written to - so it is durable, it names the surface, and it is
    read back by the next scan instead of existing only in a log line.
    """
    claim_dir = _lease_mirror("claim")
    receipt_dir = _lease_mirror("receipt")
    if claim_dir is None or receipt_dir is None:
        return []
    now = now or datetime.now(timezone.utc)
    have_receipt = {path.name.replace("receipt-", "").replace(".json", "")
                    for path in receipt_dir.glob("*.json")}
    released = []
    for path in sorted(claim_dir.glob("*.json"))[:limit]:
        try:
            claim = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(claim, dict) or claim.get("state") != "claimed":
            continue
        item = str(claim.get("item") or "")
        if not item or item in have_receipt:
            continue
        expires = claim.get("expires_at")
        try:
            if expires and datetime.fromisoformat(
                    str(expires).replace("Z", "+00:00")) > now:
                continue
        except ValueError:
            continue
        record = {"kind": "release", "item": item,
                  "dispatch": claim.get("dispatch"), "sha": claim.get("sha"),
                  "thread": claim.get("thread"),
                  "reason": ("released on an exit path: the claim window closed "
                             "with no receipt, so the lease is free again and "
                             "the loss is named rather than silent"),
                  "released_at": _utc_stamp(now)}
        claim["state"] = "released"
        claim["released_at"] = record["released_at"]
        claim["release_reason"] = record["reason"]
        try:
            path.write_text(json.dumps(claim, sort_keys=True) + "\n", encoding="utf-8")
            (receipt_dir / f"receipt-{item}.json").write_text(
                json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
            checkpoint(f"released-{item}.json", record)
        except (OSError, RuntimeError):
            continue
        released.append(item)
    return released


def release_turn_holds(state_dir, *, lane_state=_UNPROBED):
    """Release every turn-class hold whose lane is no longer mid-turn.

    R2's live instance (#844 c.7267614626): `dyn-7266893401` was claimed at
    02:20:58Z, held lane-in-turn, and the lane stopped at 02:29:11Z with the
    duty undelivered. The hold was only ever released by the liveness poll,
    which ran after the claim drain and only for `watched_lanes`, so a held duty
    waited for a tick that had to catch an idle probe in a seconds-long
    inter-turn gap - and a held duty is skipped by every later claim scan. A
    turn-class hold therefore releases here, at the claim scan, in the same
    tick, so the duty can be claimed into the deliver window that waits for the
    boundary. Returns the released items.

    A hold whose lane keeps painting a turn cannot wait forever (R2's second
    live instance, #295 STATUS 42): a turn the lane has stopped living in still
    paints the composer, so the boundary probe never answers False and three
    duties sat undelivered for hours while every tick read green. A hold older
    than ``TURN_HOLD_MAX_AGE_SECONDS`` is therefore released here too, re-armed
    with a filing, and after ``HOLD_EXPIRY_REARMS`` of those it becomes a named
    terminal failure (``_expire_turn_hold``).
    """
    probe = lane_in_turn() if lane_state is _UNPROBED else lane_state
    released = []
    for path in sorted(state_dir.glob("hold-dyn-*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(record, dict) or not hold_is_turn_class(record):
            continue
        item = path.stem[len("hold-"):]
        age = turn_hold_age_seconds(record)
        boundary = probe is False
        expired = (not boundary and age is not None
                   and age >= TURN_HOLD_MAX_AGE_SECONDS)
        if not boundary and not expired:
            # Unknown or still turning and the hold is young: the cause is not
            # gone, so the hold stands.
            continue
        path.unlink(missing_ok=True)
        released.append(item)
        store = _claim_store()
        if store is not None:
            try:
                store.release_hold(item)
            except (driver_state_store.StateError, OSError, ValueError, KeyError, TypeError):
                pass
        # Local evidence: a release is not news on the ledger (the duty's own
        # claim and result filings are), and a per-release post is the very
        # filing churn #295 item 4 exists to stop. An expiry is news, and it is
        # filed by _expire_turn_hold.
        _write_local(state_dir, f"released-{item}.json", {
            "rule": "turn-boundary" if boundary else "turn-hold-expired",
            "thread": record.get("thread"),
            "state": "released", "fingerprint": record.get("fingerprint"),
            "dispatch": record.get("dispatch"),
            "hold_age_seconds": int(age) if age is not None else None,
            "at": _utc_stamp(datetime.now(timezone.utc)),
            "reason": ("the lane's turn ended; its held duty is claimable now"
                       if boundary else
                       "the hold outlived its bound; the duty is owed again"),
        })
        if expired:
            _expire_turn_hold(state_dir, item, record, age)
    return released


def _expire_turn_hold(state_dir, item, record, age):
    """A hold that outlived its bound: re-arm with a filing, then name it.

    The bound exists because silence is the failure. Every expiry is filed on
    the queue issue (one comment per expiry, never per tick), the duty is handed
    back to its lane, and the third expiry spends it as a named terminal
    failure - a parked record the claim scan treats as terminal - so an
    undeliverable duty stops consuming ticks and says so in words.
    """
    known = checkpoints()
    prior = len({name for name in known
                 if str(name).startswith(f"hold-expired-{item}-")})
    prior += len(list(state_dir.glob(f"hold-expired-{item}-*.json")))
    attempt = prior + 1
    cid = record.get("dispatch")
    thread = record.get("thread")
    stamp = _utc_stamp(datetime.now(timezone.utc))
    detail = {
        "rule": "turn-hold-expired", "item": item, "dispatch": cid,
        "thread": thread, "fingerprint": record.get("fingerprint"),
        "held_at": record.get("held_at"), "hold_age_seconds": int(age),
        "bound_seconds": TURN_HOLD_MAX_AGE_SECONDS, "attempt": attempt,
        "rearms_allowed": HOLD_EXPIRY_REARMS, "state": "expired", "at": stamp,
    }
    if attempt > HOLD_EXPIRY_REARMS:
        detail["state"] = "undeliverable"
        checkpoint(f"parked-{item}-hold-expired.json", detail)
        (state_dir / f"rearm-{item}.json").unlink(missing_ok=True)
        issue_comment(
            f"Vision watch: duty #{cid} to `{thread}` is a NAMED FAILURE - "
            f"undeliverable after {HOLD_EXPIRY_REARMS} hold expiries, each "
            f"{TURN_HOLD_MAX_AGE_SECONDS}s with the lane still painting a turn "
            f"({record.get('fingerprint')}). No further claim is taken; the lane "
            "needs a boundary it can be reached in, not another retry (#295).")
        return detail
    _write_local(state_dir, f"hold-expired-{item}-{attempt}.json", detail)
    rearm_duty(state_dir, item, cid, thread,
               f"turn-class hold expired after {int(age)}s (bound "
               f"{TURN_HOLD_MAX_AGE_SECONDS}s); re-armed {attempt}/"
               f"{HOLD_EXPIRY_REARMS}")
    issue_comment(
        f"Vision watch: the hold on duty #{cid} to `{thread}` outlived its "
        f"bound ({int(age)}s of a {TURN_HOLD_MAX_AGE_SECONDS}s bound, "
        f"{record.get('fingerprint')}) and the duty is re-armed "
        f"({attempt}/{HOLD_EXPIRY_REARMS}). The lane's own turn has not ended, "
        "so this is a re-delivery attempt, not a claim again (#295).")
    return detail


def clear_lane_holds(state_dir, lane):
    """Release every hold on a lane whose turn has ended."""
    cleared = []
    for path in sorted(state_dir.glob("hold-dyn-*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("thread") == lane:
            path.unlink(missing_ok=True)
            cleared.append(path.stem[len("hold-"):])
    return cleared


def session_registry_path():
    """Where this host records each lane's current session of record.

    Delegated to ``driver_core.session_registry`` (K6b, gate c.7463072615): the
    runtime copy is authoritative, and the watch must not fall back to the
    watch-root mirror from ``DEFAULT_CONTROL_PATH`` when no home is pinned - that
    fallback is what made an unpinned process read a lossy, stale registry.
    """
    return session_registry.registry_path()


def session_of_record(lane):
    """The lane's current session as last bound from the app itself."""
    try:
        registry = json.loads(session_registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        registry = {}
    entry = registry.get(str(lane)) if isinstance(registry, dict) else None
    if isinstance(entry, dict) and entry.get("uuid"):
        return entry
    # The ledger copy is append-only, the json is not: a lost or half-written
    # json once left a bound lane reading as "no session of record" while its
    # binding sat in the history, and the hold that followed churned #844 for
    # 26 minutes. Read the history back before declaring a lane unbound.
    history = session_registry_path().with_suffix(".jsonl")
    try:
        lines = history.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (isinstance(record, dict) and record.get("lane") == str(lane)
                and record.get("uuid")):
            return record
    return {}


def record_session_of_record(lane, session_uuid, *, source, dispatch=None):
    """Record the session this lane is actually in, with where it came from.

    #295 item 4: v2 executed against the retired session 315608d2 because the
    lane's identity was a static map (SESSIONS / PINNED_UUIDS). This registry is
    written from the app's own local evidence and read back at every claim, so a
    duty binds a session that was verified, not one that was assumed.
    """
    path = session_registry_path()
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        registry = {}
    if not isinstance(registry, dict):
        registry = {}
    entry = {"lane": str(lane), "uuid": str(session_uuid), "source": source,
             "dispatch": dispatch,
             "recorded_at": _utc_stamp(datetime.now(timezone.utc))}
    registry[str(lane)] = entry
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        with open(path.with_suffix(".jsonl"), "a", encoding="utf-8") as history:
            history.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        return entry
    checkpoint("session-of-record.json", entry)
    return entry


def bind_duty_session(lane, *, dispatch=None):
    """Re-verify the lane's current session at claim time; never a retired id.

    Returns ``(uuid, detail)``. An empty uuid means the claim must hold: either
    no session of record could be verified, or the lane's evidence shows the
    session rotated away from the recorded one, which is exactly the condition
    that let v2 be typed into a retired session.

    The retirement refusal is enforced here rather than trusted to the
    evidence, because the evidence is what goes stale: a registry entry that
    survived a rebind still names the retired session, and the app's own store
    still reports it until the lane rotates. Either way the duty holds and says
    which session it refused - and the refusal comes before any branch writes,
    so a retired id is never recorded as a binding.
    """
    live = lookup_local_session_uuid(lane) or ""
    recorded = (session_of_record(lane) or {}).get("uuid") or ""
    for candidate in (live, recorded):
        replacement = retired_session(candidate)
        if replacement:
            return "", (f"the evidence points at the retired session {candidate[:8]}; "
                         f"the duty holds until the lane is bound to {replacement[:8]}")
    if live and recorded and live != recorded:
        record_session_of_record(lane, live, source="local-storage-rotation", dispatch=dispatch)
        return "", ("the lane's session of record rotated "
                     f"{recorded[:8]} -> {live[:8]}; the duty holds until the lane "
                     "is bound again")
    if live and not recorded:
        record_session_of_record(lane, live, source="local-storage-first-binding", dispatch=dispatch)
        return live, f"bound to {live[:8]} from the app's own local evidence"
    if live and recorded:
        # The verified case: the app's own store and the registry agree. Without
        # this branch the function fell through to the final return, so a
        # perfectly bound lane reported "no session of record could be verified"
        # and every claim held (#295 item 2; measured 2026-11-29 21:56:41Z on
        # f561ddc6, and again at 17:53Z with a claim every 15 s on #844).
        return live, (f"re-verified {live[:8]}: the app's own store and the "
                      "registry agree")
    if recorded and not live:
        # The app's own store could not be read this time; that is not evidence
        # of rotation, but it is also not a verification. Say which it is.
        return recorded, ("the app's local store could not be read this claim; "
                          f"the registry's session {recorded[:8]} stands unchanged")
    # Nothing is known yet - not a rotation, not a conflict. Item 12 step 1
    # (#295) resolves identity by registry UUID, and the only component that can
    # prove one from the app is the dispatch: it verifies the open session
    # before it types and records it, so this claim proceeds unbound and the
    # next one resolves. Holding here deadlocked every lane the local store had
    # not seen yet (measured 2026-11-30: Lane 2 held with "no session of record"
    # while it was open and running).
    return "", ("unbound-first-binding: nothing is recorded for this lane yet; "
                "the dispatch proves the open session before it types and records it")


def duty_lanes_pending(state_dir):
    """Lanes with a duty still owed, from the durable markers alone.

    A delivered duty keeps its re-arm marker (the receipt is the evidence), so
    counting every marker made the liveness poll treat finished work as owed and
    restart a quiet lane for it (#882 Codex review c.4732347838). The discharge
    receipts are the same ones ``duty_discharged`` reads, so the two agree.
    """
    receipts = {path.name for path in state_dir.iterdir()
                if path.name.startswith(("delivered-", "failure-"))} if state_dir.is_dir() else set()
    lanes = {}
    for pattern in ("rearm-*.json", "retry-*.json"):
        for path in sorted(state_dir.glob(pattern)):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            lane = str((record or {}).get("thread") or "")
            if not lane:
                continue
            item = path.stem.split("-", 1)[1] if "-" in path.stem else path.stem
            if duty_discharged(receipts, item):
                continue
            lanes[lane] = lanes.get(lane, 0) + 1
    return lanes


def lane_liveness(lane, state_dir, *, timeout=45):
    """Ask the lane's own composer whether a turn is running right now.

    A phase child reads the send control inside the lane's window, so a stopped
    lane is evidence, not an inference from a quiet repository. Any error is
    ``unreadable``: an unreadable control never triggers a restart.
    """
    out = state_dir / f"liveness-{lane}"
    out.mkdir(parents=True, exist_ok=True)
    try:
        run_phases(out, lane, AuditLog(out / "runner.jsonl"), ("lane-liveness",),
                   standing=True, timeout=timeout)
        record = json.loads((out / "lane-liveness" / "liveness.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, RuntimeError, UncertainDriverExit) as error:
        return {"state": "unreadable", "detail": str(error)[:160]}
    return record if isinstance(record, dict) else {"state": "unreadable"}


def duty_discharged(known, item):
    """A duty is spent only by a verified delivery or a named failure filing."""
    names = {str(name) for name in known or ()}
    return any(name.startswith(f"delivered-{item}-") for name in names) or any(
        name.startswith(f"failure-{item}-") for name in names)


def execute_duty_in_runner(out, cid, thread, text, reason):
    """Execute a launch duty without the lane, as the runner, and record it.

    Authorized fallback (mission 2026-11-29): the duty's target lane is the
    lane that must run a turn to deliver, and its composer is occupied by that
    turn — measured on d1f7ce66 at 12:21:11Z, the send path parked with
    'BLOCKED: clear-foreign-composer: executor failed'. The work still runs
    unattended: this writes the execution record the LAUNCH RESULT cites, in
    the run's own evidence directory on the pinned home.
    """
    record = {
        "dispatch": cid,
        "thread": thread,
        "executor": "runner",
        "executed_at": _utc_stamp(datetime.now(timezone.utc)),
        "instruction_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "instruction_excerpt": " ".join(text.split())[:240],
        "reason": reason,
    }
    (out / "runner-executed.json").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return record


def retry_ready(marker):
    """May a re-armed item claim now?

    A marker with ``ready`` came from a claim that only watched an occupied
    lane, so there is nothing to back off from. Otherwise the cooldown is
    measured from ``armed_at``.
    """
    if marker.get("ready"):
        return True
    # The runtime writes ``rearmed_at`` on the re-arm markers it creates, and
    # this gate read only ``armed_at`` - so the cooldown never engaged and a
    # re-armed duty claimed on EVERY tick. Measured 2026-12-01: duty
    # 7266941551 (marker state "held", rearmed_at 2026-11-30T02:22:39Z) was
    # re-executed each tick and parked on the same terminal surface ("the exact
    # pinned session route is required"), so claims never moved (32 -> 32) and
    # every later duty - including 7305558847 - was starved behind it. Either
    # key is the arm time; a marker with neither still claims, because that is
    # the "ready" case above and not this one.
    armed_at = marker.get("armed_at") or marker.get("rearmed_at") or ""
    if not armed_at:
        return True
    return (datetime.now(timezone.utc) - _parse_iso(armed_at)).total_seconds() >= RETRY_COOLDOWN_SECONDS


def _retry_armed(state_dir, item, known):
    """Is a no-input attempt re-armed, locally or on the ledger?"""
    name = f"retry-{item}.json"
    return (state_dir / name).exists() or name in {str(n) for n in known or ()}


def _retry_marker(state_dir, item):
    """The re-arm/retry marker that is actually on disk, if readable.

    ``rearm_duty`` writes ``rearm-{item}.json`` and deletes ``retry-{item}.json``
    a few lines later (:1940-1942), so a gate that read only the retry file
    raised ``FileNotFoundError`` on every re-armed duty and the caller swallowed
    it (``except ...: pass``) and claimed with no cooldown at all. Measured
    2026-12-01: duty 7266941551 re-claimed at 152/151/298/200 s against a 600 s
    cooldown, because the marker it consulted had just been deleted. Read
    whichever of the two exists; return ``{}`` only when neither is readable.
    """
    for name in (f"retry-{item}.json", f"rearm-{item}.json"):
        try:
            record = json.loads((state_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(record, dict):
            return record
    return {}


def claim_defers_while_lane_turns(kind):
    """Whether a mid-turn lane should stop this claim before it is taken.

    Only a restart: it has no phase that waits for the arrow, so claiming it
    mid-turn is a spent claim. A launch duty's deliver phase waits for the arrow
    and holds (never spends) a window that closes mid-turn, so gating it at claim
    time only stopped the wait from ever starting (#897; measured 22:24-22:30Z on
    2d842398: every tick deferred the first launch duty and starved the queue).
    """
    return str(kind) == "restart"


def duty_phases(parsed):
    """The phases a claim runs; a launch duty is one queue-until-free send."""
    return ("deliver",) if parsed.get("kind") == "launch-duty" else None


def _delivered(out):
    """Did the runner's audit record an actual send?

    The runner's already-running step is the one proven no-input outcome: the
    session's identity was verified and its turn was still open, so nothing was
    typed. An absent or unreadable audit is not evidence of failure, so it
    counts as delivered and is never retried blindly.
    """
    try:
        with open(out / "runner.jsonl", encoding="utf-8") as fh:
            return not any("\"already-running\"" in line for line in fh)
    except OSError:
        return True


def deferral_marker(item):
    """The one local name for "this duty has been attempted and deferred" (A13)."""
    return f"deferral-{item}.json"


def record_duty_deferral(state_dir, item, cid, thread, reason):
    """Mark a deferred duty so never-tried duties claim ahead of it (A13).

    Measured 2026-12-03 (the A13 filing's cycle evidence): the two SCMessenger
    duties (filed 17:51Z, 18:56Z) deferred every cycle and re-took their
    filing-order priority on the next tick, so the Desktop duties filed 22:51Z
    sat unclaimed 34 minutes behind them. A deferral is a wait, not an attempt
    at the work: the duty keeps its lease state and stays claimable, but it
    yields its place in line to duties that have never been tried. Filing order
    still holds inside each class.
    """
    name = deferral_marker(item)
    state_dir = Path(state_dir)
    prior = {}
    try:
        prior = json.loads((state_dir / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        prior = {}
    if not isinstance(prior, dict):
        prior = {}
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        # The mark is an ordering hint, never a gate: a state directory that
        # cannot be written leaves the duty in filing order, as before.
        return
    _write_local(state_dir, name, {
        "dispatch": cid,
        "thread": thread,
        "state": "deferred",
        "reason": str(reason)[:200],
        "deferrals": int((prior or {}).get("deferrals") or 0) + 1,
        "deferred_at": _utc_stamp(datetime.now(timezone.utc)),
    })


def clear_duty_deferral(state_dir, item):
    """A delivered (or failed) duty is no longer a deferring one (A13)."""
    try:
        (Path(state_dir) / deferral_marker(item)).unlink(missing_ok=True)
    except OSError:
        pass


def deferred_duty_dispatches(state_dir):
    """Dispatch ids carrying a deferral mark: the class that yields (A13)."""
    marks = set()
    try:
        for path in Path(state_dir).glob("deferral-dyn-*.json"):
            marks.add(path.name[len("deferral-dyn-"):].split("-", 1)[0])
    except OSError:
        pass
    return marks


def claim_order(comments, parsed_by_id, deferred_dispatches):
    """A13: never-tried duties claim first; filing order holds within each class.

    ``comments`` arrives in filing order. A duty that has already deferred is
    moved behind every duty that has not, so one recycling deferral cannot
    starve a fresh duty filed behind it. The sort is stable, so the queue's own
    order is untouched inside both classes.
    """
    def yields(comment):
        parsed = parsed_by_id.get(comment.get("id")) or {}
        dispatch = parsed.get("comment_id", comment.get("id"))
        return 1 if str(dispatch) in deferred_dispatches else 0

    return sorted(comments, key=yields)


def claim_settled(known, item):
    """Has this dispatch already been claimed, parked or resulted?

    A park is terminal for the scan that saw it, but the claim gate only tested
    for ``claim-<item>.json``, so a parked dispatch stayed claimable forever and
    was parked again on every scan. The #684 comment cap hid that loop for as
    long as every post failed; the moment the queue rolled over and posts began
    to land, the same dispatch was parked six times in 32 s (measured
    2026-11-28 10:26 on #843), and a newer dispatch behind it never got a turn.
    """
    names = {str(name) for name in known or ()}
    if f"rearm-{item}.json" in names:
        # Executed by the runner, still owed to the lane: a re-arm is a
        # deferral, not a discharge, so only a delivery or a named failure
        # closes it (#295 c.7258946387).
        return duty_discharged(names, item)
    if any(name.startswith(f"parked-{item}-") for name in names):
        # A park or a runner execution is terminal for this dispatch: the duty
        # is spent. Measured 2026-11-29 14:47 on 79a6ae22, an armed retry kept
        # the item claimable after the runner had executed it, so every claim
        # re-executed and posted another LAUNCH RESULT (eight in 40 s).
        return True
    if f"retry-{item}.json" in names:
        # A retry is armed only for a proven no-input attempt: the receipt
        # exists, the delivery does not.
        return False
    if f"deferred-{item}-tick-envelope.json" in names:
        # A tick-envelope deferral is a wait, not a discharge: the item
        # stays claimable for the next tick. The marker's only job is to
        # make that decision explicit here -- before this branch it was
        # written into `known` by two paths and read by none (the #1001
        # cross-audit, inert-guard finding).
        return False
    if f"claim-{item}.json" in names:
        return True
    return False


def filed_on_issue(comments, dispatch_id, *, retry=False):
    """Has this dispatch already been acked or resulted on the issue?

    Dispatches are executed by more than one channel (the runner alone under the
    cutover, and the web seat inside its own turn boundary). A restart that was
    already executed therefore has no local claim checkpoint, so the durable
    GitHub receipt is the only evidence that the at-most-once rule is intact.
    Widening the accepted wording without this check would re-run an older,
    already-executed restart - measured on #684: the SCMessenger restart
    7117989632 was acked at 7119856718 and its leg was later ruled closed.
    """
    if retry:
        # An armed retry means the earlier receipt names an attempt that typed
        # nothing; it does not make the duty spoken for.
        return False
    # The watch's own receipts carry its name: "Vision watch ack #..." and
    # "Vision watch result #...". Without the qualifier this predicate was blind
    # to every one of them, so a duty that had already been acked and held read
    # as unspoken-for and was re-claimed on every tick -- 6-9 comments a minute
    # on #844 from 17:48 to 18:14Z on 2026-11-29. The revocation that finally
    # stopped it was oversight's, not this check's.
    pattern = re.compile(
        rf"Vision (?:watch )?(?:restart )?(?:ack|result) #{dispatch_id}\b"
        rf"|#{dispatch_id}\b[^\n]*ack",
        re.I)
    return any(pattern.search(comment.get("body") or "") for comment in comments)


# G7: a launch is a first-class dispatch, not a restart with a project name.
# Its identity -- project, title, full thread UUID, model -- is declared before
# any input, and its first input is the lane's registered standing prompt.
LAUNCH_BANNER = re.compile(
    "^" + _MD_PREFIX + r"(?:VISION\s+)?LAUNCH\s+DISPATCH\b", re.I | re.M)
LAUNCH_FIELDS = (("project", "Project"), ("title", "Title"), ("thread", "Thread"),
                 ("model", "Model"), ("lane", "Lane"))


def launch_dispatch(comment, now=None):
    """Read an owner-filed LAUNCH DISPATCH as declared identity plus its lane.

    A partial dispatch is returned with ``missing`` naming the fields oversight
    still owes, so the tick parks it by name instead of reporting an empty
    queue; only a complete one reaches the claim path.
    """
    if not owner(comment):
        return None
    body = _comment_body(comment).strip()
    if not body or not LAUNCH_BANNER.search(body):
        return None
    now = now or datetime.now(timezone.utc)
    created = comment.get("created_at")
    if created:
        created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if now - created_at > timedelta(hours=24):
            return None
    fields = {}
    for key, label in LAUNCH_FIELDS:
        match = re.search("^" + _MD_PREFIX + label + r"\s*:\s*(.+)$", body, re.I | re.M)
        fields[key] = match.group(1).strip().strip("`") if match else ""
    return {
        "kind": "launch",
        "comment_id": comment.get("id"),
        "filed_at": comment.get("created_at") or "",
        "digest": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        **fields,
        "missing": [label for key, label in LAUNCH_FIELDS if not fields[key]],
    }


LAUNCH_DUTY_BANNER = re.compile(
    "^" + _MD_PREFIX + r"DISPATCH\s+ID:\s*LAUNCH[- ]", re.I | re.M)
#: The oversight's standing duties write their instruction as ``INSTRUCTION:``.
#: It is an anchor ONLY for the launch-duty parser below: an ordinary restart
#: still needs the Action forms, so this widening cannot make an unrelated
#: filing claimable.
LAUNCH_INSTRUCTION = re.compile(
    "^" + _MD_PREFIX + r"INSTRUCTION\s*:", re.I | re.M)
#: Registry file stems that name a lane the watch can address, derived from the
#: manifest both scripts read (#960 ask 2). The Commission's stem is in it: before
#: #967 a duty naming that prompt had no stem binding at all and could only fall
#: back to filed evidence. The registry files that deliberately have NO binding
#: are named in ``lane_manifest.UNBOUND_REGISTRY_FILES``, so an unbound lane is a
#: recorded decision rather than an omission nobody can see.
REGISTRY_STEMS = _registry_stems()
#: A revocation is a line that starts with the word, not any mention of the
#: word anywhere in a body. LAUNCH-24-7 v2's own first line *describes* its
#: revocation mechanism next to its own dispatch ID, so a body-wide test read
#: the duty as revoking itself (observed on the first pinned tick, #844
#: c.7254035472).
REVOCATION_LINE = re.compile(
    "^" + _MD_PREFIX + r"(?:REVOCATION|REVOKE|REVOKED)\b[^\n]*", re.I | re.M)
#: A proven no-input attempt is re-armed, not retried on every tick: the lane
#: stays busy for as long as a turn runs, and a 2-minute retry loop would be
#: the polling storm in another form.
RETRY_COOLDOWN_SECONDS = 600


def _dispatch_id(body):
    match = re.search("^" + _MD_PREFIX + r"DISPATCH\s+ID:\s*([^\s(]+)",
                      body, re.I | re.M)
    return match.group(1).rstrip(".,;:") if match else ""


def _lane_from_registry_evidence(text):
    """A lane the app has itself filed evidence for, or None.

    The static tables are a convenience, not the authority: the registry is
    written from the app's own local store at claim time (bind_duty_session)
    and is read back there for every other dispatch class. Resolution uses
    the same evidence, so a filed dispatch binds to a lane that was verified
    rather than one that was assumed - and a lane nobody has filed evidence
    for stays unclaimable instead of acquiring an identity by declaration.
    """
    if not text:
        return None
    pattern = (r"\b([0-9a-f]{8})(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
               r"[0-9a-f]{12})?\b")
    for match in re.finditer(pattern, text, re.I):
        lane = match.group(1).lower()
        if lane in SESSIONS or (session_of_record(lane) or {}).get("uuid"):
            return lane
    return None


def _launch_duty_lane(body, instruction):
    """The lane a duty names on its instruction line, e.g. ``(lane-1.md)``."""
    tail = body[instruction.end():]
    line = tail.splitlines()[0] if tail.splitlines() else ""
    # One instruction line naming two lanes is a refusal, not a race between
    # table orders (#960 ask 2): the duty is parked instead of being delivered
    # to whichever row happened to sort first. U2: the line's handle must be
    # canonical (session UUID, pinned thread, registry stem) - a display name is
    # not an identity to deliver to.
    try:
        return _lane_for_handle(line).thread
    except LaneIdentityError as error:
        if error.reason == "ambiguous-lane":
            return None
    if (thread := _lane_thread_from_dispatch(body)) is not None:
        return thread
    # The lane may be named only by the session evidence this runtime already
    # keeps. Measured 2026-12-01: a duty naming "Workspace Audit
    # (audit-workspace.md)" was refused no-lane on every tick for 40+ minutes
    # because "audit-workspace" sat in neither REGISTRY_STEMS nor LANE_ALIASES,
    # while the registry bind_duty_session reads is the authority for every other
    # dispatch class. Evidence is resolved first here, and a lane with no
    # app-filed evidence still resolves to None - named, never invented.
    return _lane_from_registry_evidence(line) or _lane_from_registry_evidence(body)


def launch_duty_revoked(comments, dispatch_id, *, filed_at="", duty_id=None):
    """Has a later oversight comment revoked this duty, naming it on the line?

    The duty's own text describes how to revoke it; that description is not a
    revocation. Only a line that begins with the revocation word and carries
    this dispatch ID counts, and a duty is never its own revocation.
    """
    if not dispatch_id:
        return False
    for comment in comments:
        if not owner(comment):
            continue
        if duty_id is not None and comment.get("id") == duty_id:
            continue
        if (comment.get("created_at") or "") < (filed_at or ""):
            continue
        for line in REVOCATION_LINE.finditer(_comment_body(comment)):
            if dispatch_id in line.group(0):
                return True
    return False


def retired_name(parsed, retired):
    """The control-file record that retires this dispatch, or "".

    A retirement is filed on the ledger (#295); the claim path reads the dispatch
    issue (#844). Measured 2026-12-03: #7270028906 was retired as superseded at
    17:26Z on the ledger, and the watch kept re-attempting it every tick for an
    hour - its live lease then held R4 against the pin carrying the cure, so the
    cure could not be pinned at all. The control surface names the retirement
    where the claim path reads it: by dispatch id or by comment id.

    The matched record is returned, not just a verdict, because the skip is
    evidence: a filing that says "the operator retired this" without naming the
    record it read cannot show which retirement it honored (A8).
    """
    names = {str(name).strip().casefold(): str(name).strip()
             for name in retired or () if str(name).strip()}
    if not names:
        return ""
    for key in (parsed.get("dispatch_id"), parsed.get("comment_id")):
        if key is None:
            continue
        matched = names.get(str(key).strip().casefold())
        if matched:
            return matched
    return ""


def dispatch_retired(parsed, retired):
    """Is this dispatch named in the operator's retired list?"""
    return bool(retired_name(parsed, retired))


def launch_duty(comment, now=None):
    """Read the oversight's standing launch duty as a claimable delivery.

    LAUNCH-24-7 v2 writes ``DISPATCH ID: LAUNCH-...``, then ``INSTRUCTION:
    deliver to Lane 1 (lane-1.md), verbatim and in full, the text in the fenced
    block ...``, then the block. Neither its banner nor its instruction matched
    the restart grammar, so the duty that is meant to make the fleet
    self-driving was filed as ``no-instruction`` on every heartbeat. It is its
    own kind: a duty is not an episode restart, so a newer restart for the same
    lane does not supersede it.
    """
    if not owner(comment):
        return None
    body = _comment_body(comment).strip()
    if not LAUNCH_DUTY_BANNER.search(body):
        return None
    instruction = LAUNCH_INSTRUCTION.search(body)
    if instruction is None:
        return None
    text = designated_text(body, instruction)
    if not text:
        return None
    thread = _launch_duty_lane(body, instruction)
    # In SESSIONS, or verified by the registry the runtime writes from the
    # app's own evidence. Anything else is unclaimable by name, not by
    # accident.
    if thread not in SESSIONS and not (session_of_record(thread) or {}).get("uuid"):
        return None
    return {"kind": "launch-duty", "mode": "custom-text",
            "comment_id": comment.get("id"), "thread": thread, "text": text,
            "dispatch_id": _dispatch_id(body),
            "filed_at": comment.get("created_at") or "",
            "digest": hashlib.sha256(body.encode("utf-8")).hexdigest()}


def _claim_launch(parsed, known, state_dir):
    """Claim one launch dispatch, or park it by name; returns True when it ran."""
    cid = parsed["comment_id"]
    project = parsed.get("project") or "unstated"
    if parsed.get("missing"):
        name = f"parked-launch-{cid}-launch-shape-refused.json"
        if name in known:
            return False
        checkpoint(name, {"dispatch": cid, "project": project,
                          "state": "parked: launch-shape-refused",
                          "missing": parsed["missing"]})
        if isinstance(known, set):
            known.add(name)
        issue_comment(
            f"Vision watch #{cid} / launch `{project}` parked: launch-shape-refused - the "
            f"dispatch is missing {', '.join(parsed['missing'])}. No input was sent.")
        return True
    try:
        prompt = standing_prompts.resolve(runtime_root(), parsed["lane"])
        slug = prompt["slug"]
    except standing_prompts.PromptMissing as error:
        slug = "lane"
        name = f"parked-launch-{cid}-{error.reason}.json"
        if name in known:
            return False
        checkpoint(name, {"dispatch": cid, "project": project, "lane": error.lane,
                          "state": f"parked: {error.reason}", "detail": error.detail})
        if isinstance(known, set):
            known.add(name)
        issue_comment(
            f"Vision watch #{cid} / launch `{project}` parked: {error.reason} - "
            f"{error.detail}. No input was sent.")
        return True
    item = f"dyn-{cid}-{slug}"
    if claim_settled(known, item):
        return False
    require_driver_runtime()
    if not desktop_idle():
        heartbeat(known, "waiting for owner desktop idle before launching a lane", current_evidence())
        return False
    guard_approval()
    claimed_ok, claimed_why, refusal_first, lease = store_claim(item, cid, slug)
    if not claimed_ok:
        if refusal_first:
            issue_comment(f"Vision watch #{cid} / launch `{project}` not claimed: "
                          f"{claimed_why}. No input was sent.")
        return False
    # Item 13: the receipt names the pin the launch will execute, read from the
    # home this tick runs, so a launch claim is provable without a status read.
    launch_claim = claim_receipt.receipt(cid, parsed["thread"], parsed["digest"],
                                         home=runtime_root(), slug=slug)
    launch_claim["project"] = project
    checkpoint(f"claim-{item}.json", launch_claim)
    if isinstance(known, set):
        known.add(f"claim-{item}.json")
    issue_comment(
        f"Vision watch ack #{cid} / launch `{project}`: identity declared "
        f"({parsed['title']} / {parsed['thread']}); delivering the registered prompt "
        f"`{slug}` verbatim.")
    mission = {
        "thread": project,
        "dispatch": cid,
        "standing": False,
        "skip_pre_ack": True,
        "phases": ("launch",),
        "phase_timeout": 900,
        "text": prompt["text"],
        "prompt_file": prompt["file"],
        "prompt_sha256": prompt["sha256"],
        # A11: the claim receipt stamped the pin above, and the runner gates on
        # the mission's stamp. Carrying it here makes claim, mission and receipt
        # one pin, so a launch is never refused as unstamped after its receipt
        # proved it - nor accepted blind if the home moved under the claim.
        "pin": launch_claim.get("pin") or {},
        "launch": {"project": project, "title": parsed["title"],
                   "thread_uuid": parsed["thread"], "model": parsed["model"],
                   "lane": parsed["lane"]},
    }
    renewed = store_renew(lease, item)
    if renewed is None:
        name = f"parked-launch-{cid}-lease-not-live-at-run-start.json"
        if name in known:
            return False
        checkpoint(name, {"dispatch": cid, "project": project, "item": item,
                          "state": "parked: lease-not-live-at-run-start"})
        if isinstance(known, set):
            known.add(name)
        issue_comment(
            f"Vision watch #{cid} / launch `{project}` parked: "
            f"lease-not-live-at-run-start - the claim lapsed before the run "
            f"started. No input was sent.")
        try:
            if lease is not None:
                lease.release(item, state="expired")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            pass
        return True
    admission = tick_deferral(f"launch:{item}", item, unit_cost(mission))
    if admission:
        if isinstance(known, set):
            known.add(f"deferred-{item}-tick-envelope.json")
        issue_comment(
            f"Vision watch #{cid} / launch `{project}` deferred: {admission}. "
            "No input was sent; the lane's launch waits for the next tick.")
        try:
            if lease is not None:
                lease.release(item, state="expired")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            pass
        return True
    out = state_dir / item
    try:
        out.mkdir(parents=True, exist_ok=True)
        state = "parked" if execute(out, item, mission, parsed["digest"], ()) else "verified running"
    except UncertainDriverExit as error:
        checkpoint(f"interlock-{item}.json", {"dispatch": cid, "state": str(error)})
        issue_comment(f"Vision watch desktop interlock #{cid} / launch `{project}`. {error}")
        state = "parked with desktop interlock"
    except (OSError, RuntimeError) as error:
        state = f"parked after claim: {error}"
        issue_comment(f"Vision watch #{cid} / launch `{project}` {state}.")
    checkpoint(f"result-{item}.json", {"dispatch": cid, "project": project, "state": state})
    return True


def parse_dynamic_dispatch(comment, now=None):
    """Validate an owner-filed VISION-DISPATCH or RESTART DISPATCH comment under cutover bounds."""
    if not owner(comment):
        return None
    cid = comment.get("id")
    if cid in RECEIPTS or cid == 7091945084:
        return None
    now = now or datetime.now(timezone.utc)
    body = _comment_body(comment).strip()
    if not body:
        return None
    filed_at = comment.get("created_at") or ""
    try:
        blob = approved(comment, now)
    except RuntimeError:
        blob = None
    if blob is not None:
        mission, digest = blob
        return {
            "kind": "vision-dispatch",
            "comment_id": cid,
            "thread": mission["thread"],
            "text": mission["text"],
            "filed_at": filed_at,
            "digest": digest,
        }
    duty = launch_duty(comment, now=now)
    if duty is not None:
        return duty
    launch = launch_dispatch(comment, now=now)
    if launch is not None:
        return launch
    # The oversight files the instruction line as "Action for the runner:"
    # (early dispatches), "Action requested (runner alone, ...)" (the L1-STOP
    # episode), or "Runner action requested:" (episode L1-STOP-1014 and the
    # SCMessenger restart). All three are the same bounded restart; anything
    # else is not an instruction and is never claimed.
    instruction = RUNNER_ACTION.search(body)
    if not instruction and BURN_WINDOW_BANNER.match(body):
        instruction = BURN_INLINE_ACTION.search(body)
    if not (restart_dispatch(body) and instruction):
        return None
    created = comment.get("created_at")
    if created:
        created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if now - created_at > timedelta(hours=24):
            return None
    if (re.search(r"^(?:Target|App):\s*antigravity\b", body, re.I | re.M)
            or re.search(r"\brestart\s+the\s+antigravity\b", body, re.I)):
        return {
            "kind": "antigravity-park",
            "comment_id": cid,
            "thread": "antigravity",
            "reason": "antigravity-adapter-not-calibrated",
            "filed_at": filed_at,
        }
    # Custom oversight text is the PRIMARY claimable shape: when the dispatch
    # designates text of its own (a fenced block or a quoted line after its
    # instruction line), that text is what gets sent. The registered standing
    # prompt is the timed BACKUP (the standing poll), never a replacement for an
    # instruction the oversight actually wrote.
    designated = designated_text(body, instruction)
    thread = _lane_thread_from_dispatch(body)
    if designated is not None and thread and thread in SESSIONS:
        return {
            "kind": "restart",
            "mode": "custom-text",
            "comment_id": cid,
            "thread": thread,
            "text": designated,
            "filed_at": filed_at,
            "digest": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        }
    # The instruction may be wrapped mid-quote: 7122154514 writes
    # '"continue in\nfull"'. Compare the flattened text so the required words
    # survive a line break, while the digest stays over the comment as filed.
    flat = re.sub(r"\s+", " ", body)
    has_continuation = (f'"{CONTINUATION}"' in flat or f"'{CONTINUATION}'" in flat)
    if has_continuation:
        mode = "continuation"
    elif STAGED_CARRIER_RESUME.search(flat):
        mode = "staged-resume"
    else:
        return None
    if not thread or thread not in SESSIONS:
        return None
    return {
        "kind": "restart",
        "mode": mode,
        "comment_id": cid,
        "thread": thread,
        "text": CONTINUATION,
        "filed_at": filed_at,
        "digest": hashlib.sha256(body.encode("utf-8")).hexdigest(),
    }


# Only the claim window's own expiry is final enough to stop naming: a comment
# older than 24 hours can never be claimed, and nothing about it can change. A
# shape refusal stays named while the comment is young enough to act on, because
# oversight may still re-file it in a shape the watch can read - and once it
# ages out it retires under this same rule.
PERMANENT_REFUSALS = ("stale-beyond-24h",)


def refusal_reason(comment, *, now=None):
    """Why this dispatch-shaped comment is not claimable, named by cause.

    The heartbeat used to print a bare list of ids, so a dispatch refused for a
    shape the code could read looked identical to one that had simply timed out
    of the claim window. Each cause is named here by the same tests
    ``parse_dynamic_dispatch`` applies, in the same order, with the 24-hour
    claim bound first because it is final: a comment never changes.
    """
    body = _comment_body(comment).strip()
    if not body:
        return "empty-body"
    created = comment.get("created_at")
    if created and now is not None:
        created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if now - created_at > timedelta(hours=24):
            return "stale-beyond-24h"
    # The launch classes are tested first because parse_dynamic_dispatch
    # tests them first. Until 2026-11-30 this function tested only the
    # restart grammar, so a launch duty that failed on one line was named
    # with a restart cause: oversight's R2 was reported "no-instruction"
    # while it carried an INSTRUCTION line and failed on the designation
    # rule. A refusal that names the wrong rule is a defect of its own.
    if launch_duty(comment, now=now) is not None:
        return "unclassified"
    launch = launch_dispatch(comment, now=now)
    if launch and launch.get("missing"):
        return "launch-shape-refused"
    if LAUNCH_DUTY_BANNER.search(body):
        instruction = LAUNCH_INSTRUCTION.search(body)
        if instruction is None:
            return "no-instruction"
        if designated_text(body, instruction) is None:
            return "no-designation"
        # Keep the typed reason: a duty whose instruction line names two lanes
        # is parked as ambiguous, not lumped in with a duty naming none.
        line = (body[instruction.end():].splitlines() or [""])[0]
        try:
            _lane_for_handle(line)
        except LaneIdentityError as error:
            if error.reason == "ambiguous-lane":
                return "ambiguous-lane"
            return "no-lane"
        return "no-lane"
    if not restart_dispatch(body):
        return "banner-names-no-restart"
    instruction = RUNNER_ACTION.search(body)
    if not instruction and BURN_WINDOW_BANNER.match(body):
        instruction = BURN_INLINE_ACTION.search(body)
    if not instruction:
        return "no-instruction"
    flat = re.sub(r"\s+", " ", body)
    if (f'"{CONTINUATION}"' not in flat and f"'{CONTINUATION}'" not in flat
            and not STAGED_CARRIER_RESUME.search(flat)):
        return "no-continuation"
    thread = _lane_thread_from_dispatch(body)
    if not thread or thread not in SESSIONS:
        return "no-lane"
    return "unclassified"


def retire_refusal(known, cid, reason):
    """Record a final refusal once, then stop naming it every two minutes.

    Measured 2026-11-27: 85 ids filled every heartbeat's "not claimable" list for
    three days - nearly all stale past the claim's own 24-hour bound - so the
    list could no longer be read as a queue and a genuinely unreadable fresh
    dispatch would have been invisible inside it. Each final refusal is written
    to the local checkpoint with its reason (durable and auditable); the
    heartbeat then names only refusals that are still young enough to act on.
    """
    if reason not in PERMANENT_REFUSALS:
        return False
    name = f"refuse-dyn-{cid}.json"
    if name in known:
        return True
    checkpoint(name, {"dispatch": cid, "state": "unclaimable", "reason": reason,
                      "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    if isinstance(known, set):
        known.add(name)
    return True


def scan_dispatch_comments(now=None, known=()):
    """Read the whole dispatch page once, and measure what it held.

    Every number the heartbeat reports comes from this one read, so "nothing to
    claim" and "nothing I can read" can no longer print the same sentence.
    """
    now = now or datetime.now(timezone.utc)
    comments = _sync_issue_comments(since_floor=DYNAMIC_SINCE)
    comments.sort(key=lambda item: item.get("id", 0))
    parsed = {}
    for comment in comments:
        result = parse_dynamic_dispatch(comment, now=now)
        if result:
            parsed[comment.get("id")] = result
    # Anything that carries a dispatch banner and still did not parse is named:
    # a STEER that the parser cannot read must not disappear into an empty queue.
    # Only intent counts as drift: a dispatch-shaped comment that also names an
    # episode or carries an instruction line. Otherwise every oversight
    # discussion post would be reported as unreadable and the alarm would be
    # noise instead of a signal.
    unparsed = {}
    for comment in comments:
        if not owner(comment) or comment.get("id") in parsed:
            continue
        body = _comment_body(comment)
        if not DISPATCH_BANNER.match(body):
            continue
        if not (RUNNER_ACTION.search(body) or STEER_TEXT.search(body)
                or EPISODE.search(body)):
            continue
        unparsed[comment.get("id")] = refusal_reason(comment, now=now)
    evidence = {
        "scan_issue": freebuff_queue.queue_id(),
        "post_issue": freebuff_queue.queue_id(),
        "history_issues": list(freebuff_queue.load().get("history") or ()),
        "scanned": len(comments),
        "owner": sum(1 for comment in comments if owner(comment)),
        "scanned_through": max((comment.get("id", 0) for comment in comments), default=0),
        "dispatches": len(parsed),
        "claimable": 0,
        "unparsed": unparsed,
        "parsed": parsed,
        "polls": _POLL_STATS["requests"],
        "conditional_304s": _POLL_STATS["conditional_304s"],
    }
    advance_cursor(evidence, known)
    return comments, evidence


def _clear_comments_etag():
    if not _monitor_enabled():
        return
    state = _load_monitor_state()
    if state.get("comments_etag") is not None:
        state["comments_etag"] = None
        _save_monitor_state(state)


def _age_seconds(parsed, now):
    filed = parsed.get("filed_at") or ""
    if not filed:
        return 0.0
    return max(0.0, (now - _parse_iso(filed)).total_seconds())


def _utc_stamp(moment):
    """The one timestamp shape every pickup receipt uses."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


#: G5 (spec #295 c.7231390117): supersession is computed in one sweep per tick
#: and filed as ONE comment. The measured window carried 214 individual
#: "superseded" filings, which is the churn this bounds.
SUPERSESSION_BATCH = []
#: Rows named in one sweep filing; past this the comment is labelled truncated.
SUPERSESSION_ROW_CAP = 40


def skipped_verdict(known, parsed, reason):
    """Record the verdict for a dispatch the watch deliberately did not run.

    Measured 2026-11-25: the scan silently ``continue``d on superseded,
    cancelled and closed-episode rows, so on #684 "superseded" and "lost" read
    identically and the audit named exactly those dispatches as unaccounted for.
    One durable checkpoint per dispatch, never repeated; the filings themselves
    are batched by ``file_supersession_batch`` at the end of the sweep.
    """
    cid = parsed["comment_id"]
    lane = parsed.get("thread") or "unknown"
    name = f"skip-dyn-{cid}-{lane}.json"
    if name in known:
        return False
    known.add(name)
    filed_at = parsed.get("filed_at") or ""
    skipped_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    checkpoint(name, {
        "dispatch": cid,
        "thread": lane,
        "state": "superseded",
        "reason": reason,
        "filed_at": filed_at or None,
        "skipped_at": skipped_at,
    })
    SUPERSESSION_BATCH.append({"dispatch": cid, "lane": lane, "reason": reason,
                               "filed_at": filed_at, "skipped_at": skipped_at})
    return True


def file_supersession_batch(batch=None):
    """File one sweep comment for every dispatch dispositioned this tick (G5).

    Returns the body it filed, or "" for an empty sweep. Past the row cap the
    comment is labelled ``supersession-batch-truncated`` with the full count:
    the filing stays bounded without hiding a row, because every disposition
    already has its own durable ``skip-...json`` checkpoint.
    """
    rows = list(SUPERSESSION_BATCH if batch is None else batch)
    if not rows:
        return ""
    if batch is None:
        del SUPERSESSION_BATCH[:]
    shown = rows[:SUPERSESSION_ROW_CAP]
    lines = [
        f"- #{row['dispatch']} / `{row['lane']}`: {row['reason']} "
        f"(filed {row['filed_at'] or 'unknown'}, dispositioned {row['skipped_at']})"
        for row in shown
    ]
    body = (f"Vision watch supersession sweep: {len(rows)} dispatch(es) dispositioned "
            "without input; no execution cycle was consumed.\n" + "\n".join(lines))
    if len(rows) > len(shown):
        body += (f"\n- supersession-batch-truncated: {len(rows) - len(shown)} further "
                 "disposition(s) carry their own skip-...json checkpoint and are not "
                 "listed here.")
    issue_comment(body)
    return body
    return True


def antigravity_adapter_ready(control=None):
    """True when #703 Antigravity calibration receipt or control override is active."""
    ctrl = control if control is not None else (local_control_state() or {})
    if ctrl.get("antigravity_calibrated"):
        return True
    try:
        from .windows_antigravity_adapter import load_calibration
        return load_calibration() is not None
    except Exception:
        return False


def _execute_antigravity(out, cid, parsed):
    from .windows_antigravity_adapter import execute_antigravity_dispatch
    return execute_antigravity_dispatch(out, cid, parsed)


def _stop_killswitch_active(comments):
    pattern = re.compile(r"^" + _MD_PREFIX + r"(?:VISION-DISPATCH\s+)?STOP\b", re.I | re.M)
    for item in comments:
        if owner(item) and pattern.search(_comment_body(item)):
            return True
    return False


def _standing_lane_still(lane, comments=(), *, idle_minutes=30, cooldown_minutes=20, now=None):
    """True when the queue is non-empty and Lane 1 + repo have been still."""
    now = now or datetime.now(timezone.utc)
    recent_floor = now - timedelta(minutes=cooldown_minutes)
    lane_token = f"`{lane}`"
    for item in comments:
        ts = item.get("created_at")
        if not ts or _parse_iso(ts) < recent_floor:
            continue
        body = _comment_body(item)
        if lane_token in body and (
            body.startswith("Vision restart ") or body.startswith("Vision standing restart log")
        ):
            return False
    issues = api("repos/Treystu/harness/issues?state=open&per_page=1")
    if not issues:
        return False
    commits = api("repos/Treystu/harness/commits?sha=main&per_page=1")
    pulls = api("repos/Treystu/harness/pulls?state=open&sort=updated&direction=desc&per_page=1")
    c295 = api(
        "repos/Treystu/harness/issues/295/comments?since="
        f"{(now - timedelta(minutes=idle_minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')}&per_page=20"
    )
    if _stop_killswitch_active(c295):
        return False
    latest_ts = None
    for src, key in ((commits, ("commit", "committer", "date")),):
        if src:
            ts = src[0].get(key[0], {}).get(key[1], {}).get(key[2])
            if ts:
                dt = _parse_iso(ts)
                if latest_ts is None or dt > latest_ts:
                    latest_ts = dt
    if pulls:
        ts = pulls[0].get("updated_at")
        if ts:
            dt = _parse_iso(ts)
            if latest_ts is None or dt > latest_ts:
                latest_ts = dt
    for item in c295:
        ts = item.get("created_at")
        if ts:
            dt = _parse_iso(ts)
            if latest_ts is None or dt > latest_ts:
                latest_ts = dt
    if latest_ts is not None and (now - latest_ts) < timedelta(minutes=idle_minutes):
        return False
    return True


def pin_of_record():
    """The executing home's verified pin: the one stamp every mission carries.

    Item 13 / A11 / A16 / #961: the runner gates every execution on the
    mission's stamp against its own home, so every path that hands ``execute``
    a mission must stamp it here. One reader (``claim_receipt.pin_of``) and one
    home (``runtime_root``) - a second pin source is exactly the defect A11
    cured on the claim path and #961 names as an obligation on every admitted
    path. An unreadable home yields an unverified record, never a fabricated
    stamp, so fail-closed is preserved at the runner.
    """
    return claim_receipt.pin_of(runtime_root())


def standing_restart_mission(lane, dispatch, item):
    """A standing-restart mission, stamped at construction with the pin of record.

    A16 (#295 c.7428667178, measured live 2026-12-05T22:59:12Z on
    ``liveness-20261205-225849-0d7e2f37``): the standing path files no dispatch
    and takes no claim receipt, so nothing stamped a pin and the runner parked
    every restart of a stopped lane on ``claim-receipt-unstamped``. The restart
    path is the fleet's self-healing leg, so that fence held it closed on every
    lane, every cycle - correctly fail-closed, but with nothing to close on.

    The stamp is the executing home's own verified pin: ``claim_receipt.pin_of``
    over ``runtime_root()``. That is the same single home and the same reader
    A11's claim path stamps from, and no second pin source is read or created.
    Fail-closed is preserved: an unreadable or unverified home yields that
    unverified record, which the runner refuses by name exactly as it refused an
    absent stamp - nothing is invented to make a refusable restart pass.
    """
    return {
        "thread": lane,
        "dispatch": dispatch,
        "standing": True,
        "skip_pre_ack": True,
        "phase_timeout": dynamic_phase_timeout(item),
        # A16: claim path and standing path read one pin home, so a restart is
        # admitted on the bytes it will execute rather than parked for silence.
        "pin": pin_of_record(),
    }


def poll_standing_burndown_restarts(known, cancelled=(), control=None, *, now=None,
                                    idle_minutes=30, cooldown_minutes=20):
    """Standing Rule 7183684276: autonomous in-place restart when continuous burndown is still."""
    now = now or datetime.now(timezone.utc)
    ctrl = control if control is not None else (local_control_state() or {})
    if not ctrl.get("continuous_burndown"):
        return False
    if pause_requested():
        return False
    comments = _sync_issue_comments(since_floor=SINCE)
    if _stop_killswitch_active(comments):
        return False
    watched = tuple(ctrl.get("watched_lanes") or (THREAD,))
    state = _load_monitor_state() if _monitor_enabled() else {}
    restarts = _monitor_state_map(state, "standing_restarts")
    state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    for lane in watched:
        if lane in cancelled or lane != THREAD:
            continue
        last_raw = restarts.get(lane)
        if last_raw:
            try:
                if (now - _parse_iso(last_raw)) < timedelta(minutes=cooldown_minutes):
                    continue
            except ValueError:
                pass
        if not _standing_lane_still(
            lane, comments, idle_minutes=idle_minutes, cooldown_minutes=cooldown_minutes, now=now
        ):
            continue
        require_driver_runtime()
        if not desktop_idle():
            return "deferred"
        blocker = foreground_blocker()
        if blocker is not None:
            return "deferred"
        guard_approval()
        bucket = now.strftime("%Y%m%d-%H%M%S")
        item = f"standing-{bucket}-{lane}"
        out = state_dir / item
        deferred = False
        try:
            out.mkdir(parents=True, exist_ok=True)
            mission = standing_restart_mission(lane, "standing-7183684276", item)
            refusal = tick_deferral(f"standing:{item}", item, unit_cost(mission))
            if refusal:
                status = f"deferred: {refusal}"
                deferred = True
            else:
                digest = hashlib.sha256(f"{item}:standing-7183684276".encode()).hexdigest()
                outcome = {}
                made = execute(out, item, mission, digest, (), outcome=outcome)
                status = outcome.get("state") or ("parked" if made else "verified running")
                deferred = status.startswith("deferred")
        except UncertainDriverExit as error:
            checkpoint(f"interlock-{item}.json", {"dispatch": "standing-7183684276", "thread": lane, "state": str(error)})
            issue_comment(f"Vision standing restart interlock `{lane}`: {error}")
            status = "parked with desktop interlock"
        except (OSError, RuntimeError) as error:
            status = f"parked after standing attempt: {error}"
            issue_comment(f"Vision standing restart log (Rule 7183684276) / `{lane}`: {status}.")
        finally:
            _clear_comments_etag()
        checkpoint(f"standing-result-{bucket}-{lane}.json", {
            "rule": 7183684276, "thread": lane, "state": status,
        })
        if _monitor_enabled():
            fresh_state = _load_monitor_state()
            map_r = _monitor_state_map(fresh_state, "standing_restarts")
            # A deferral is a wait, not an attempt: hold it five minutes rather
            # than the full cooldown, so the restart lands in the first tick
            # where the lane is released instead of the first one after a park.
            stamp = now - timedelta(minutes=max(0, cooldown_minutes - 5)) if deferred else now
            map_r[lane] = stamp.isoformat()
            fresh_state["standing_restarts"] = map_r
            _save_monitor_state(fresh_state)
        return True
    return False


def poll_lane_liveness_restarts(known, cancelled=(), control=None, *, now=None,
                                cooldown_minutes=10):
    """Standing restart on a detected lane stop, with no dispatch filed.

    #295 item 3: a stopped priority lane with work still owed is not a quiet
    repository, so ``_standing_lane_still`` cannot see it. The lane's own
    composer is the liveness read: when it reports idle and a duty is still
    owed, the restart fires in place under the standing rule and the heartbeat
    names the firing.
    """
    now = now or datetime.now(timezone.utc)
    ctrl = control if control is not None else (local_control_state() or {})
    if not ctrl.get("enabled", True) or pause_requested():
        return False
    state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    pending = duty_lanes_pending(state_dir)
    if not pending:
        return False
    # Every lane with a duty still owed is watched for its boundary, not only
    # the configured list: a hold on a lane outside `watched_lanes` could never
    # be released (measured 2026-11-30: 0d7e2f37, 918dad1a, 2ae32937 and
    # f90f01e9 all carried holds this release path could not reach).
    watched = tuple(ctrl.get("watched_lanes") or (THREAD,)) + tuple(
        lane for lane in pending if lane not in (ctrl.get("watched_lanes") or (THREAD,)))
    state = _load_monitor_state() if _monitor_enabled() else {}
    fired = _monitor_state_map(state, "liveness_restarts")
    for lane, owed in sorted(pending.items()):
        if lane in cancelled or lane not in watched:
            continue
        last_raw = fired.get(lane)
        if last_raw:
            try:
                if (now - _parse_iso(last_raw)) < timedelta(minutes=cooldown_minutes):
                    continue
            except ValueError:
                pass
        probe = lane_liveness(lane, state_dir)
        if probe.get("state") != "idle":
            continue
        # The lane stopped: the cause of every hold on it is gone, so the duties
        # it owed become claimable now. The owed duty is the instruction that
        # speaks for this lane, so the standing restart yields to it here rather
        # than typing a second continuation over the same stop.
        released = clear_lane_holds(state_dir, lane)
        if released:
            # F-BIND-SESSION-01: a duty is announced claimable only for a lane
            # that can bind a session of record right now. Measured 2026-12-01:
            # 20:02:33Z this path yielded `9ecc3453` ("1 held duty(ies) are
            # claimable again") and the claim at 20:05:07Z refused with "no
            # session of record could be verified for this lane" -- the
            # announcement was the claimable gate, and it never ran the one
            # check the claim gate needs. Bind first; an unbound lane surfaces
            # as blocked-by-bind with the named reason instead.
            bound_uuid, bind_detail = bind_duty_session(lane)
            if not bound_uuid:
                for duty_id in sorted(released):
                    hold_duty(state_dir, str(duty_id), str(duty_id), lane,
                              f"blocked-by-bind: {bind_detail}",
                              fingerprint=f"bind:{bind_detail}")
                issue_comment(
                    f"Vision standing restart / `{lane}`: {len(released)} duty(ies) "
                    f"stay held -- blocked-by-bind ({bind_detail}). The lane has no "
                    "session of record, so every claim would be refused; the duty "
                    "is owed, not claimable, until the lane is bound.")
                return "blocked-unbound"
            stamp = now.strftime("%Y%m%d-%H%M%S")
            checkpoint(f"hold-released-{stamp}-{lane}.json", {
                "rule": "standing-liveness", "thread": lane, "state": "released",
                "released": released, "probe": probe.get("state"),
                "reason": "the lane's turn ended; its held duties are owed again",
            })
            issue_comment(
                f"Vision standing restart yielded `{lane}`: its turn ended and "
                f"{len(released)} held duty(ies) are claimable again "
                f"({', '.join(sorted(released))}). The duty speaks, not a second "
                "continuation.")
            return "released"
        bucket = now.strftime("%Y%m%d-%H%M%S")
        require_driver_runtime()
        if not desktop_idle():
            return "deferred"
        if foreground_blocker() is not None:
            return "deferred"
        guard_approval()
        bucket = now.strftime("%Y%m%d-%H%M%S")
        item = f"liveness-{bucket}-{lane}"
        out = state_dir / item
        try:
            out.mkdir(parents=True, exist_ok=True)
            mission = standing_restart_mission(lane, "standing-liveness", item)
            refusal = tick_deferral(f"standing:{item}", item, unit_cost(mission))
            if refusal:
                # The tick cannot finish this restart: wait for the next one
                # rather than starting work the envelope will abandon.
                status = f"deferred: {refusal}"
            else:
                digest = hashlib.sha256(f"{item}:standing-liveness".encode()).hexdigest()
                outcome = {}
                made = execute(out, item, mission, digest, (), outcome=outcome)
                status = outcome.get("state") or ("parked" if made else "verified running")
        except UncertainDriverExit as error:
            checkpoint(f"interlock-{item}.json",
                       {"dispatch": "standing-liveness", "thread": lane, "state": str(error)})
            issue_comment(f"Vision standing restart interlock `{lane}`: {error}")
            status = "parked with desktop interlock"
        except (OSError, RuntimeError) as error:
            status = f"parked after liveness restart: {error}"
        finally:
            _clear_comments_etag()
        checkpoint(f"liveness-result-{bucket}-{lane}.json", {
            "rule": "standing-liveness", "thread": lane, "state": status,
            "owed": owed, "probe": probe.get("state"), "dispatch_filed": False,
        })
        if _monitor_enabled():
            fresh_state = _load_monitor_state()
            map_l = _monitor_state_map(fresh_state, "liveness_restarts")
            map_l[lane] = now.isoformat()
            fresh_state["liveness_restarts"] = map_l
            _save_monitor_state(fresh_state)
        heartbeat(
            known,
            f"standing restart fired: `{lane}` stopped (composer idle) with {owed} "
            f"duty(ies) still owed and no dispatch filed; {status}.",
            current_evidence())
        return True
    return False


def poll_dynamic_dispatches(known, *, now=None, unclaimed=None, cancelled=(), retired=(),
                            attempted=None):
    """One sweep per tick; supersession filings are batched on the way out (G5)."""
    try:
        return _poll_dynamic_dispatches(known, now=now, unclaimed=unclaimed,
                                       cancelled=cancelled, retired=retired,
                                       attempted=attempted)
    finally:
        file_supersession_batch()


def _poll_dynamic_dispatches(known, *, now=None, unclaimed=None, cancelled=(), retired=(),
                             attempted=None):
    """Poll the live queue for new owner-approved dispatches; execute at most one.

    ``unclaimed`` is an optional sink: a dispatch-shaped owner comment that the
    parser refuses is recorded in it as ``{id: reason}``. The watch reported "no
    unclaimed dispatches" for two hours while 7145072019 and 7146588401 sat
    unparsed, so "nothing to claim" and "nothing I can read" must not read the
    same - and a bare id could not say which of the two a row was.
    """
    now = now or datetime.now(timezone.utc)
    comments, evidence = scan_dispatch_comments(now=now, known=known)
    LAST_SCAN.clear()
    LAST_SCAN.update({key: value for key, value in evidence.items() if key != "parsed"})
    # Store-native dispatches (LEG 1 wiring, #995 c.7463712330): the C1
    # store's own queue, swept after the comment scan. One executed store
    # dispatch is this poll's unit of work, exactly as one comment
    # dispatch is; when the store holds nothing for this watch the sweep
    # returns False and the comment path below runs unchanged.
    if poll_store_dispatches():
        return True
    # Episode supersession: only the newest parsed restart per lane is claimable.
    # Measured 2026-11-25 01:06Z, after the wording cure went live: the scan takes
    # the oldest unclaimed id first, so it claimed 7129310215 (episode L1-STOP-974,
    # filed 10:50Z, superseded fourteen hours later) instead of the pending
    # L1-STOP-1014. Every dispatch says "execute only while this episode is still
    # OPEN"; this is that condition in code, from GitHub evidence alone.
    newest_restart = {}
    parsed_by_id = {}
    for comment in comments:
        parsed = parse_dynamic_dispatch(comment, now=now)
        if parsed:
            parsed_by_id[comment.get("id")] = parsed
        if parsed and parsed["kind"] == "restart":
            lane = parsed["thread"]
            newest_restart[lane] = max(newest_restart.get(lane, 0), parsed["comment_id"])
    claimable = 0
    state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    # A13: a duty that deferred yields to duties that have never been tried; a
    # recycling deferral therefore cannot starve the queue filed behind it.
    for comment in claim_order(comments, parsed_by_id, deferred_duty_dispatches(state_dir)):
        # R8: a scan that stops advancing inside this loop is the wedge the log
        # showed as 23 silent skips; the envelope names it instead.
        tick_envelope(f"claim-scan-{comment.get('id')}")
        if tick_remaining() <= TICK_UNIT_FLOOR_SECONDS:
            # Claim-path performance (c.7412067857): the envelope is spent, so
            # the scan stops cleanly here instead of raising on the next
            # comment. Anything left is still unclaimed for the next tick - the
            # queue advances, and the tick is not counted a failure.
            heartbeat(known, "the tick envelope is spent; remaining duties wait "
                      "for the next tick", current_evidence())
            return "deferred"
        parsed = parse_dynamic_dispatch(comment, now=now)
        if not parsed:
            body = _comment_body(comment)
            if unclaimed is not None and owner(comment) and DISPATCH_BANNER.match(body):
                cid = comment.get("id")
                reason = refusal_reason(comment, now=now)
                if retire_refusal(known, cid, reason):
                    continue
                unclaimed[cid] = reason
                file_shape_refusal(known, cid, reason)
            continue
        cid = parsed["comment_id"]
        if parsed["kind"] == "restart" and newest_restart.get(parsed["thread"]) != cid:
            # A later restart for this lane exists: this episode is closed and
            # nothing is sent for it. The later dispatch is the one that speaks.
            skipped_verdict(known, parsed, "a newer restart for this lane supersedes this episode")
            continue
        if parsed["kind"] == "restart" and episode_closed(comments, comment, parsed):
            # The oversight cancelled this episode by name: no input for it.
            skipped_verdict(known, parsed, "the oversight cancelled this episode by name")
            continue
        if parsed["kind"] == "restart" and parsed["thread"] in cancelled:
            # The operator cancelled this lane at the control surface; a restart
            # for it is closed until that entry is removed. Measured 2026-11-25:
            # control.json carried cancelled_lanes=["315608d2"] while the watch
            # still treated Lane 1 restarts as claimable.
            skipped_verdict(known, parsed, "the operator cancelled this lane at the control surface")
            continue
        retired_record = retired_name(parsed, retired)
        if parsed["kind"] == "launch-duty" and retired_record:
            # A retirement is a state change wherever it is filed: it ends the
            # hold as well as the duty, in this same cycle, so a retired dispatch
            # cannot keep a lease against the pin. A8: the filing names the
            # control-file record the skip read.
            clear_duty_hold(state_dir, f"dyn-{cid}-{parsed['thread']}")
            skipped_verdict(
                known, parsed,
                "the operator retired this dispatch at the control surface "
                f"(record `{retired_record}`)")
            continue
        if parsed["kind"] == "launch-duty" and launch_duty_revoked(
                comments, parsed.get("dispatch_id") or "",
                filed_at=parsed.get("filed_at") or "",
                duty_id=parsed.get("comment_id")):
            # A revocation is a state change: it ends the hold as well as the
            # duty, inside this same cycle.
            clear_duty_hold(state_dir, f"dyn-{cid}-{parsed['thread']}")
            skipped_verdict(known, parsed, "the oversight revoked this duty by name")
            continue
        if claim_defers_while_lane_turns(parsed["kind"]) and lane_in_turn() is True:
            # A restart claimed mid-turn can only complete as "already in a turn;
            # no input sent", which spends the at-most-once claim without a
            # delivery. Wait for the release instead.
            #
            # A LAUNCH DUTY is not that case any more: its deliver phase is the
            # component built to wait for the composer's arrow (600 s window,
            # ~2 s polls), and since #897 a window that closes mid-turn holds the
            # duty instead of spending it. Gating the claim here meant the wait
            # never started, and because this gate returns "deferred" it also
            # starved every item behind it: measured 2026-11-29 22:24:43Z -
            # 22:30:37Z, every tick deferred #7251861405 and never reached the
            # armed duty #7263199512.
            record_duty_deferral(state_dir, f"dyn-{cid}-{parsed['thread']}", cid,
                                 parsed["thread"], "the lane is in a turn")
            heartbeat(known, f"deferring #{cid}: `{parsed['thread']}` is in a turn",
                      current_evidence())
            return "deferred"
        if parsed["kind"] == "launch":
            if _claim_launch(parsed, known, state_dir):
                return True
            continue
        thread = parsed["thread"]
        item = f"dyn-{cid}-{thread}"
        claim = f"claim-{item}.json"
        if attempted is not None and item in attempted:
            # A duty this tick has already attempted is not attempted again
            # inside it. Measured 2026-12-03 (dyn-7305558847-918dad1a): a park
            # releases the claim, so the same duty was re-claimed in the same
            # tick (claims 19:49:01 and 20:01:33) and the tick then died on its
            # 1020 s envelope at burn-drain-1 - every duty filed after it waited
            # for a tick that never reached it. A park is a verdict for this
            # cycle; the next tick may re-arm it.
            continue
        if claim_settled(known, item):
            # At-most-once stands: a claimed or parked dispatch is never re-run by this
            # watch. Product Jev escalated the one-shot auto-retry draft
            # (advances 0.52, destructive 0.21, confidence 0.31), so retry
            # authority is oversight's to grant, not this code's to assume.
            continue
        hold = duty_hold(state_dir, item)
        if hold and hold_is_turn_class(hold) and release_turn_holds(state_dir):
            # The lane's turn ended: the hold's cause is gone, and the duty is
            # claimable in this same tick - a held duty discharges at the
            # boundary, never at some later tick that happens to catch it.
            hold = {}
        if hold:
            # #295 item 4: a held duty is terminal until its cause moves. The
            # hold has already filed once; claiming again would re-file the ack
            # and the hold and send nothing. A turn-class hold moves at the
            # boundary (above); an unverifiable surface moves by a rotation, a
            # release at the control surface, or a revocation (above).
            # F-HOLD-RELEASE-01: a sensor-class hold also moves when the reading
            # it named reads again - re-probed here, on this still tick, and
            # released only from a fresh recording that actually reads.
            if release_sensor_hold_if_reads(state_dir, item, thread, hold):
                hold = {}
            else:
                continue
        # A deferral receipt is not a delivery: the re-arm marker keeps the
        # duty owed, so the at-most-once receipt check must not read it as
        # spoken for.
        retry_armed = _retry_armed(state_dir, item, known) or bool(
            duty_rearmed(state_dir, item))
        if retry_armed:
            # Read the marker that exists (rearm OR retry). A marker that cannot
            # be read at all is not a cooldown: the duty stays claimable, as
            # before, rather than being stranded by an unreadable file.
            marker = _retry_marker(state_dir, item)
            if marker and not retry_ready(marker):
                continue
        if (parsed["kind"] == "restart" and filed_on_issue(comments, cid)) or (
                parsed["kind"] == "launch-duty"
                and filed_on_issue(comments, cid, retry=retry_armed)):
            # Already executed through another channel: claim nothing, send
            # nothing, and file no duplicate verdict.
            continue
        claimable += 1
        if attempted is not None:
            attempted.add(item)
        LAST_SCAN["claimable"] = claimable
        guard_approval()
        if parsed["kind"] == "antigravity-park":
            if antigravity_adapter_ready():
                require_driver_runtime()
                if not desktop_idle():
                    record_duty_deferral(state_dir, f"dyn-{cid}-antigravity", cid,
                                         "antigravity", "waiting for owner desktop idle")
                    heartbeat(known, "waiting for owner desktop idle", current_evidence())
                    return "deferred"
                checkpoint(claim, {"dispatch": cid, "target": "antigravity", "kind": "antigravity-restart"})
                if isinstance(known, set):
                    known.add(claim)
                out = state_dir / item
                try:
                    out.mkdir(parents=True, exist_ok=True)
                    status = _execute_antigravity(out, cid, parsed)
                except (OSError, RuntimeError) as error:
                    status = f"parked after claim: {error}"
                finally:
                    _clear_comments_etag()
                result_name = f"result-{item}.json"
                checkpoint(result_name, {"dispatch": cid, "target": "antigravity", "state": status})
                if isinstance(known, set):
                    known.add(result_name)
                issue_comment(f"Vision restart result #{cid} / `antigravity`: {status}.")
                return True
            checkpoint(claim, {"dispatch": cid, "target": "antigravity", "kind": parsed["kind"]})
            if isinstance(known, set):
                known.add(claim)
            status = f"parked: {parsed['reason']}"
            result_name = f"result-{item}.json"
            checkpoint(result_name, {"dispatch": cid, "target": "antigravity", "state": status})
            if isinstance(known, set):
                known.add(result_name)
            issue_comment(f"Vision watch #{cid} / `antigravity`: {status}. FreeBuff remains active.")
            return True
        require_driver_runtime()
        # G13: the continuation is the lane's registered prompt, read from the
        # pinned runtime home at dispatch time. An unregistered lane parks here,
        # before any input exists - never a bare "continue in full" improvised
        # in its place.
        try:
            prompt, standing = lane_prompt(thread, parsed)
        except standing_prompts.PromptMissing as error:
            parked_name = f"parked-{item}-{error.reason}.json"
            checkpoint(parked_name, {"dispatch": cid, "thread": thread, "lane": error.lane,
                                     "state": f"parked: {error.reason}", "detail": error.detail})
            if isinstance(known, set):
                known.add(parked_name)
            issue_comment(
                f"Vision watch #{cid} / `{thread}` parked: {error.reason} - {error.detail}. "
                "No input was sent; a continuation text is never improvised. "
                f"(filed {parsed.get('filed_at') or 'unknown'}, "
                f"dispositioned {_utc_stamp(datetime.now(timezone.utc))})")
            return True
        age_s = _age_seconds(parsed, now)
        # Mode (d): an external foreground lock (a security prompt, another
        # app's modal) keeps the one-shot claim unspent; nothing is claimed and
        # nothing is typed until it clears.
        blocker = foreground_blocker()
        if blocker is not None:
            report_foreground_blocked(known, cid, thread, blocker)
            if age_s > 300:
                report_stale_pickup(known, cid, thread, age_s, f"foreground blocked by {blocker[2]!r}")
            record_duty_deferral(state_dir, item, cid, thread,
                                 f"foreground blocked by {blocker[2]!r}")
            return "deferred"
        # F-DESKTOP-IDLE-01: measured 2026-12-01T21:04:38Z, duty #7263199512 /
        # `315608d2` was "unclaimed after 170017s (>300s) while waiting for
        # owner desktop idle". The claim is a GitHub ack plus a lease stamp and
        # types nothing, so the desktop is never consulted before it: take the
        # lease first, then hold only the input phase.
        # R3: the store's lease is the claim. A terminal HELD or another
        # claimant's live lease refuses here, before the claim file exists.
        claimed_ok, claimed_why, refusal_first, lease = store_claim(item, cid, thread)
        if not claimed_ok:
            # F-HOLD-RELEASE-01: the hold may live only in the store (R3), with
            # no marker file. If the refusal names a sensor-class reading, probe
            # it and retry the claim once when the fresh read reads.
            store_hold = sensor_hold_from_refusal(claimed_why)
            if store_hold and release_sensor_hold_if_reads(state_dir, item, thread, store_hold):
                claimed_ok, claimed_why, refusal_first, lease = store_claim(item, cid, thread)
        if not claimed_ok:
            if refusal_first:
                issue_comment(
                    f"Vision watch #{cid} / `{thread}` not claimed: {claimed_why}. "
                    "No input was sent; the duty's state is in the C1 store.")
            continue
        if not desktop_idle():
            # The lease was taken, so the claim is proven on this pin; the
            # input waits. Release it so the next still tick re-claims instead
            # of stranding the duty on an at-most-once claim file that was
            # never written.
            store_outcome(lease, item, "deferred", cid=cid, thread=thread,
                          detail="desktop busy: lease released, no input sent")
            record_duty_deferral(state_dir, item, cid, thread,
                                 "desktop busy: lease released, no input sent")
            if age_s > 300:
                report_stale_pickup(known, cid, thread, age_s,
                                    "waiting for owner desktop idle")
            heartbeat(known, "claimed; waiting for owner desktop idle", current_evidence())
            return "deferred"
        # R4 + item 13: adoption runs BEFORE the receipt is written, so the
        # receipt names the home the phases will actually execute. Written after
        # adoption, the receipt can never describe a pin that changed under it.
        _old_root, _new_root, _adopted = refresh_runtime_pin(force=True, exclude=item)
        claim_record = claim_receipt.receipt(cid, thread, parsed["digest"],
                                             home=runtime_root())
        checkpoint(claim, claim_record)
        if isinstance(known, set):
            known.add(claim)
        # Pickup discipline (oversight 7157864331): ACK ON CLAIM, as an
        # invariant rather than the fast path's exception. The ack names the
        # filed and claimed stamps, so a dispatch is never claimable-and-silent;
        # it is posted before the first desktop action and is also what makes
        # ``filed_on_issue`` treat this dispatch as spoken for on the next scan.
        claimed_at = datetime.now(timezone.utc)
        ack_name = f"ack-{item}.json"
        checkpoint(ack_name, {"dispatch": cid, "thread": thread, "state": "claimed",
                              "filed_at": parsed.get("filed_at") or None,
                              "claimed_at": _utc_stamp(claimed_at)})
        if isinstance(known, set):
            known.add(ack_name)
        issue_comment(
            f"Vision watch ack #{cid} / `{thread}`: claimed {_utc_stamp(claimed_at)} "
            f"(filed {parsed.get('filed_at') or 'unknown'}); executing now.")
        # Item 13 gate: read the receipt back from the ledger and verify it
        # against a fresh read of the executing home. A claim that cannot prove
        # its pin - unstamped, unknown, or stale - is refused by name here,
        # before any input exists, and the lease is released so the duty is not
        # stranded on an unprovable claim.
        live = claim_receipt.pin_of(runtime_root())
        try:
            written = read_checkpoint(claim)
        except (RuntimeError, ValueError):
            written = {}
        stamped_ok, stamped_why, stamped_detail = claim_receipt.verify(written, live)
        if not stamped_ok:
            store_outcome(lease, item, "held", cid=cid, thread=thread,
                          detail=f"{stamped_why}: {stamped_detail}")
            parked_name = f"parked-{item}-{stamped_why}.json"
            checkpoint(parked_name, {"dispatch": cid, "thread": thread,
                                     "state": f"parked: {stamped_why}",
                                     "detail": stamped_detail,
                                     "live_pin": live})
            if isinstance(known, set):
                known.add(parked_name)
            issue_comment(
                f"Vision watch #{cid} / `{thread}` refused before input: "
                f"{stamped_why} - {stamped_detail}. No input was sent; the claim "
                "receipt could not prove the pin it was taken on.")
            return True
        out = state_dir / item
        # Per claim, not only per process: a home installed while this tick
        # holds the lock must be the one the phase child executes.
        # R4: adoption at this claim is allowed, because this tick owns the
        # lease; any OTHER live lease freezes the pin for this tick.
        # A repeat of a hold that is already filed is silence, not a filing.
        silent = False
        completed_at = None
        execute_started_at = None
        try:
            stale_attempt(out, state_dir, item)
            out.mkdir(parents=True, exist_ok=True)
            marker = _retry_marker(state_dir, item)
            mission = {
                "thread": thread,
                "dispatch": cid,
                "standing": standing,
                "filed_at": parsed.get("filed_at") or "",
                "phase_timeout": dynamic_phase_timeout(item),
                "text": prompt["text"],
                "prompt_sha256": prompt["sha256"],
                "prompt_file": prompt["file"],
                "prompt_lane": prompt["lane"],
                "prompt_source": prompt.get("source") or "registry",
                # Item 13: the runner verifies this stamp against its own home
                # before it touches the desktop, so a stale or stripped pin
                # stops the execution rather than being discovered afterwards.
                "pin": claim_record.get("pin") or {},
            }
            if parsed.get("mode") == "staged-resume":
                mission["phases"] = ("search", "query", "select", "vision-resume")
            if duty_phases(parsed):
                # Queue-until-free (measured on edc04343: three claims, all
                # swallowed as already-running). The deliver phase holds this
                # instruction and sends it the instant the lane paints its idle
                # arrow, so an occupied lane can never spend the duty.
                mission["phases"] = duty_phases(parsed)
                mission["phase_timeout"] = max(int(mission.get("phase_timeout") or 0), 780)
            rearmed = duty_rearmed(state_dir, item)
            # #295 item 4: bind the lane's CURRENT session, re-verified at claim
            # time. An unverifiable or rotated session holds the duty instead of
            # typing into a retired id (the v2 / 315608d2 defect).
            bound, binding_detail = ("", "")
            if parsed.get("kind") == "launch-duty":
                bound, binding_detail = bind_duty_session(thread, dispatch=cid)
                if bound:
                    mission["session_of_record"] = bound
                    mission["session_verified_at"] = _utc_stamp(datetime.now(timezone.utc))
                    # #295 item 2: the receipt names the session this claim bound,
                    # so a duty can never be typed into a retired id unseen.
                    issue_comment(
                        f"Claim receipt #{cid} / `{thread}`: session of record "
                        f"`{bound}` ({binding_detail}); deployed pin "
                        f"`{(driver_runtime_home.read_pin(runtime_root()) or {}).get('sha') or 'unpinned'}`.")
            # The floor is the last execution, or the re-arm itself: a failure
            # older than either cannot re-authorise another execution.
            since = rearmed.get("runner_executed_at") or rearmed.get("rearmed_at")
            runner_executes = duty_runner_executes(marker) or (
                parsed.get("kind") == "launch-duty"
                and delivery_already_failed(out, state_dir, item, since=since))
            rotated = binding_detail.startswith("the lane's session of record rotated")
            if (not runner_executes and parsed.get("kind") == "launch-duty"
                    and not bound and rotated):
                _hold, first = hold_duty(state_dir, item, cid, thread, binding_detail,
                                         fingerprint=f"bind:{binding_detail}",
                                         claim=claim)
                silent = not first
                status = f"held: {binding_detail}"
                if isinstance(known, set):
                    known.add(f"rearm-{item}.json")
                    known.discard(claim)
            elif runner_executes:
                record = execute_duty_in_runner(
                    out, cid, thread, mission["text"],
                    marker.get("last_error") or "the lane could not be reached")
                # Never a terminal receipt: the instruction ran, the duty did
                # not reach the lane, so it re-arms for that lane's next stop
                # (#295 c.7258946387 — v3 was spent here and nothing was armed
                # when the lane stopped minutes later).
                rearm_duty(state_dir, item, cid, thread, record["reason"],
                           executed_at=record["executed_at"], claim=claim)
                status = ("re-armed: the runner executed the instruction, delivery still "
                          f"owed to `{thread}`; awaiting its next stop "
                          f"({record['reason'][:120]})")
                if isinstance(known, set):
                    known.add(f"rearm-{item}.json")
                    known.discard(claim)
            else:
                # Claim-path performance (c.7412067857): admission before the
                # run, so a unit admitted with less than its own phase budget
                # left cannot overrun the tick and have the next comment's scan
                # blamed for it. A deferral keeps the duty claimable.
                refusal = tick_deferral(f"claim:{item}", item, unit_cost(mission))
                if refusal:
                    store_outcome(lease, item, "deferred", cid=cid, thread=thread,
                                  detail=refusal)
                    record_duty_deferral(state_dir, item, cid, thread, refusal)
                    if isinstance(known, set):
                        known.add(f"deferred-{item}-tick-envelope.json")
                    heartbeat(known, f"deferred #{cid}: {refusal}", current_evidence())
                    return "deferred"
                outcome = {}
                execute_started_at = datetime.now(timezone.utc)
                made = execute(out, item, mission, parsed["digest"], (), outcome=outcome)
                completed_at = datetime.now(timezone.utc)
                status = outcome.get("state") or ("parked" if made else "verified running")
                if (parsed.get("kind") == "launch-duty"
                        and "ui-unreadable" in status.casefold()):
                    # Queue item 3: an unverified surface is a terminal named
                    # fault, not a retry. The hold records the check that
                    # failed and the surface reading with it, and the claim
                    # scan skips this duty until its cause moves.
                    head = status.casefold().split("ui-unreadable", 1)[1]
                    check = head.lstrip(": ").split(":", 1)[0].strip() or "unknown"
                    _hold, first = hold_duty(state_dir, item, cid, thread, status,
                                             fingerprint=f"ui-unreadable:{check}",
                                             claim=claim)
                    silent = not first
                    status = f"held: {status}"
                    if isinstance(known, set):
                        known.add(f"hold-{item}.json")
                        known.discard(claim)
                elif parsed.get("kind") == "launch-duty" and status.startswith("deferred"):
                    # A deliver window that closed inside the lane's own turn is a
                    # boundary, not a failed delivery: hold it terminally so the
                    # duty stays owed and fires at the lane's next stop. Measured
                    # 2026-11-29 22:11:16-22:15:14Z on b9a383cb: the boundary was
                    # read as a park, the runner executed the instruction, and the
                    # claimable retry re-claimed every ~10 s (ack + receipt +
                    # result per cycle) - a storm with runner execution standing
                    # in for delivery, which never discharges a duty.
                    _hold, first = hold_duty(state_dir, item, cid, thread, status,
                                             fingerprint=f"turn:deliver:{status[:100]}",
                                             claim=claim)
                    silent = not first
                    status = ("held at the turn boundary: the deliver window closed with "
                              "the lane mid-turn; the duty stays owed and fires at its "
                              "next stop")
                    if isinstance(known, set):
                        known.add(f"hold-{item}.json")
                        known.discard(claim)
                elif status == "verified running" and parsed.get("kind") == "launch-duty":
                    # The only other way a duty is spent: RUNNING proven on the
                    # lane itself.
                    checkpoint(
                        f"delivered-{item}-{_utc_stamp(datetime.now(timezone.utc))}.json",
                        {"dispatch": cid, "thread": thread, "state": "delivered",
                         "verified_at": _utc_stamp(datetime.now(timezone.utc)),
                         "claimed_at": _utc_stamp(claimed_at)})
            if not runner_executes and status == "parked" and parsed.get("kind") == "launch-duty":
                # The deliver phase never painted an idle control and never
                # sent. Arm the runner in the SAME step that parks, so the next
                # tick cannot park again: measured on 68650b52 and c49b10d8,
                # the timeout ended as a plain park and nothing armed it.
                status = ("deferred: no idle control was painted; "
                          "the runner executes it next tick (retry armed)")
                arm_runner_execute(
                    state_dir, item, cid, thread,
                    "deliver: the lane never painted an idle send control")
                _rotate_attempt(out, state_dir, item)
                if isinstance(known, set):
                    known.add(f"retry-{item}.json")
                    known.discard(claim)
                (state_dir / claim).unlink(missing_ok=True)
        except UncertainDriverExit as error:
            checkpoint(f"interlock-{item}.json", {"dispatch": cid, "thread": thread, "state": str(error)})
            issue_comment(f"Vision watch desktop interlock #{cid} / `{thread}`. {error}")
            status = "parked with desktop interlock"
        except (OSError, RuntimeError) as error:
            if (parsed.get("kind") == "launch-duty"
                    and ("mid-turn at the turn boundary" in str(error)
                         or "already running" in str(error))):
                # #295 item 2: the window closed inside the lane's own turn, so
                # nothing is proven about delivery. Hold it and fire at the next
                # stop; never call it a failure and never hand it to the runner.
                # "already running; no restart input" is the same condition read
                # by the send path: the lane is mid-turn, so the delivery is
                # owed, not failed (measured 2026-11-29 17:47:15Z on a2170461,
                # where this exact block parked the v3 duty 33 s after claim).
                _hold, first = hold_duty(state_dir, item, cid, thread, str(error),
                                         fingerprint=f"turn:{str(error)[:120]}",
                                         claim=claim)
                silent = not first
                if isinstance(known, set):
                    known.add(f"rearm-{item}.json")
                    known.discard(claim)
                status = ("held at the turn boundary: the lane was still mid-turn when "
                          "this window closed; the duty stays owed and fires at its "
                          "next stop")
            elif parsed.get("kind") == "launch-duty" and "deliver-when-free" in str(error):
                # The lane stayed occupied for the whole watch window. Hand the
                # duty back instead of spending the claim; the next tick watches
                # again. Measured need: the first deliver phase can only watch,
                # so a timeout must not be the duty's last word.
                armed = {"dispatch": cid, "thread": thread,
                         "armed_at": _utc_stamp(datetime.now(timezone.utc)),
                         "ready": True, "runner_execute": True,
                         "last_error": str(error)[:200]}
                _write_local(state_dir, f"retry-{item}.json", armed)
                checkpoint(f"retry-{item}.json", armed)
                _rotate_attempt(out, state_dir, item)
                if isinstance(known, set):
                    known.add(f"retry-{item}.json")
                    known.discard(claim)
                (state_dir / claim).unlink(missing_ok=True)
                status = f"deferred: {error} (retry armed)"
            else:
                # A failed claim must back off: without a marker the next scan
                # finds the claim file gone and claims again, which on b8601c27
                # produced a claim every 17 s for four minutes, each posting
                # three comments (measured 11:49:51-11:53:00).
                armed = {"dispatch": cid, "thread": thread,
                         "armed_at": _utc_stamp(datetime.now(timezone.utc)),
                         "last_error": str(error)[:200]}
                if parsed.get("kind") == "launch-duty":
                    # The lane cannot take it and the duty must not be lost:
                    # the very next claim executes it in the runner.
                    armed["runner_execute"] = True
                    armed["ready"] = True
                _write_local(state_dir, f"retry-{item}.json", armed)
                checkpoint(f"retry-{item}.json", armed)
                if isinstance(known, set):
                    known.add(f"retry-{item}.json")
                    known.discard(claim)
                (state_dir / claim).unlink(missing_ok=True)
                status = f"parked after claim: {error} (retry armed)"
            if not silent:
                issue_comment(f"Vision watch #{cid} / `{thread}` {status}.")
        finally:
            _clear_comments_etag()
        # A13: the duty's class is a property of how this attempt ended. A wait
        # that hands the duty back (deferred, re-armed, held at a turn
        # boundary) leaves it in the queue behind never-tried duties; a
        # delivery or a failed attempt takes it out of that class.
        if (status.startswith("deferred")
                or status.startswith("re-armed")
                or status.startswith("held at the turn boundary")):
            record_duty_deferral(state_dir, item, cid, thread, status)
        else:
            clear_duty_deferral(state_dir, item)
        # Latency receipts (oversight 7157864331 rule 3): every verdict carries
        # filed, claimed and completed, so pickup latency is auditable from the
        # filings alone instead of reconstructed from checkpoint mtimes.
        if completed_at is None:
            completed_at = datetime.now(timezone.utc)
        pickup_s = max(0, int((claimed_at - _parse_iso(parsed["filed_at"])).total_seconds())) if parsed.get("filed_at") else None
        execution_origin = execute_started_at if execute_started_at is not None else claimed_at
        execution_s = max(0, int((completed_at - execution_origin).total_seconds()))
        pickup_text = f"{pickup_s}s" if pickup_s is not None else "unknown"
        # R3: every claim's outcome reaches the store, so the live path carries
        # the duty's own history instead of leaving it in marker files alone.
        store_outcome(lease, item,
                      "delivered" if status == "verified running"
                      else ("held" if status.startswith("held") else "failed"),
                      cid=cid, thread=thread, detail=status, state_dir=state_dir,
                      reason=status)
        result_name = f"result-{item}.json"
        checkpoint(result_name, {"dispatch": cid, "thread": thread, "state": status,
                                 "filed_at": parsed.get("filed_at") or None,
                                 "claimed_at": _utc_stamp(claimed_at),
                                 "completed_at": _utc_stamp(completed_at),
                                 "pickup_seconds": pickup_s, "execution_seconds": execution_s,
                                 "prompt_sha256": prompt["sha256"], "prompt_file": prompt["file"]})
        if isinstance(known, set):
            known.add(result_name)
        if not silent:
            issue_comment(
                f"Vision watch result #{cid} / `{thread}`: {status} "
                f"(filed {parsed.get('filed_at') or 'unknown'}, claimed {_utc_stamp(claimed_at)}, "
                f"completed {_utc_stamp(completed_at)}; pickup {pickup_text}, execution {execution_s}s).")
        if parsed["kind"] == "launch-duty" and not silent:
            # The launch duty is the fleet's own work item: its result belongs
            # on the mission tracker, not only on the dispatch channel.
            pin = driver_runtime_home.read_pin(runtime_root()) or {}
            api("repos/Treystu/harness/issues/295/comments", method="POST",
                body={"body": (
                    f"Vision LAUNCH RESULT #{cid} `{parsed.get('dispatch_id') or ''}` / "
                    f"`{thread}`: {status}. Deployed SHA `{pin.get('sha') or 'unpinned'}` "
                    f"(runtime home `{runtime_root().name}`). filed "
                    f"{parsed.get('filed_at') or 'unknown'}, claimed "
                    f"{_utc_stamp(claimed_at)}, completed {_utc_stamp(completed_at)}; "
                    f"pickup {pickup_text}, execution {execution_s}s. Attested by the "
                    "runtime home's own claim/result checkpoints and runner.jsonl.")})
        return True
    return False


def run_burn(receipts, known, cancelled=(), retired=()):
    #: Duties already attempted by THIS tick; a park inside a tick is not a
    #: re-claim inside the same tick (measured 2026-12-03, envelope burned on one
    #: duty claimed twice while newer orders waited).
    attempted = set()
    source = receipts[BURN_QUEUE]
    end = datetime.fromisoformat(source["created_at"]) + timedelta(hours=3)
    if datetime.now(timezone.utc) >= end:
        unclaimed = {}
        drained = 0
        #: Cost of the last unit actually observed, used as the admission reserve.
        unit_seconds = 0.0
        while drained < 20:
            spent = tick_envelope(f"burn-drain-{drained}")
            # Admission, not a post-hoc tripwire. One poll_dynamic_dispatches runs a
            # whole dispatch - the 780s deliver budget plus its own phases - so a unit
            # admitted with less than that left is guaranteed to overrun and be counted
            # a failure. Measured 2026-12-01: step=burn-drain-3 ran 1036s past a 1020s
            # envelope because unit 3 was admitted with nothing left to finish it. The
            # reserve is self-calibrating from the last unit observed, floored so the
            # first unit is always admitted and an empty queue is still probed.
            if spent + max(60.0, unit_seconds) >= TICK_ENVELOPE_SECONDS:
                return
            started = time.monotonic()
            unclaimed.clear()
            try:
                claimed = poll_dynamic_dispatches(known, unclaimed=unclaimed,
                                                  cancelled=cancelled, retired=retired,
                                                  attempted=attempted)
            except Exception as error:
                report_claim_fault(known, error)
                return
            unit_seconds = time.monotonic() - started
            if not claimed:
                break
            drained += 1
            if claimed == "deferred":
                return
        if drained:
            return
        control = local_control_state()
        if control.get("continuous_burndown") and control.get("from_file"):
            try:
                standing_outcome = poll_standing_burndown_restarts(known, cancelled=cancelled, control=control)
            except Exception as error:
                report_claim_fault(known, error)
                return
            if standing_outcome:
                return
        # Dispatch-independent standing restart: lane liveness, not repo
        # stillness (#295 item 3). Runs on every control-enabled tick, before
        # the burndown-only path above could ever apply.
        try:
            liveness_outcome = poll_lane_liveness_restarts(known, cancelled=cancelled, control=control)
        except Exception as error:
            report_claim_fault(known, error)
            return
        if liveness_outcome:
            return
        # E1/E4 (#295 c.7251869349): a wait over 30 s inside a turn is a named
        # violation, not a style choice. The guard shim records it; this files it
        # once, so the receipt exists on the ledger without the lane noticing.
        try:
            poll_sleep_violations(known)
        except (OSError, RuntimeError) as error:
            report_claim_fault(known, error)
            return
        evidence = current_evidence()
        problems = canary(evidence or {})
        if problems:
            heartbeat(known, "dynamic oversight dispatch active; canary FAILED: "
                             + "; ".join(problems), evidence)
            return
        if unclaimed:
            details = ", ".join(f"#{cid} ({reason})"
                               for cid, reason in sorted(unclaimed.items()))
            heartbeat(known, f"dynamic oversight dispatch active; {len(unclaimed)} "
                             f"dispatch(es) present but not claimable: {details}",
                      evidence)
            return
        heartbeat(known, "dynamic oversight dispatch active; no unclaimed dispatches", evidence)
        return
    digest = hashlib.sha256(source["body"].encode()).hexdigest()
    queue = [(CENSUS, SCM_THREAD), *((BURN_QUEUE if thread == "918dad1a" else BURNDOWN, thread)
                                    for thread in BURN_SESSIONS if thread != "0319b9f6")]
    now = datetime.now(timezone.utc)
    if FILL in receipts:
        hawaii = timezone(timedelta(hours=-10))
        refill = datetime.fromisoformat(receipts[FILL]["created_at"]).astimezone(hawaii)
        midnight = refill.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if now < midnight:
            queue.append((FILL, "0319b9f6"))
    work = []
    state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    for dispatch_id, thread in queue:
        item = f"{dispatch_id}-{thread}"
        if f"claim-{item}.json" not in known:
            work.append((dispatch_id, thread, item))
        else:
            logo = f"{item}-native-logo-cure"
            if f"result-{item}.json" in known and cure_eligible(state_dir / item, ("identify-", "requires 0.90")):
                work.append((dispatch_id, thread, logo))
            if dispatch_id == CENSUS and f"result-{logo}.json" in known and cure_eligible(
                    state_dir / logo, ("did not expose a unique bounded chat list",)):
                work.append((dispatch_id, thread, f"{item}-visual-roster-cure"))
            visual = f"{item}-visual-roster-cure"
            if dispatch_id == CENSUS and f"result-{visual}.json" in known and cure_eligible(
                    state_dir / visual, ("project-census: driver exited unsuccessfully",)):
                work.append((dispatch_id, thread, f"{item}-ocr-line-shape-cure"))
            shaped = f"{item}-ocr-line-shape-cure"
            if dispatch_id == CENSUS and f"result-{shaped}.json" in known and cure_eligible(
                    state_dir / shaped, ("search dialog state is ambiguous",),
                    ("observation-foreground", "census-foreground")):
                work.append((dispatch_id, thread, f"{item}-search-dismiss-cure"))
            if thread in {"7d4a9b14", "918dad1a"} and f"result-{item}.json" in known and cure_eligible(
                    state_dir / item, ("exact OCR label", "was not verified"),
                    ("search-foreground", "close-old-search", "open-session-search",
                     "focus-search-field", "query-session", "observation-foreground", "navigate-to-bystander")):
                work.append((dispatch_id, thread, f"{item}-full-title-cure"))
    for dispatch_id, thread, item in work:
        claim = f"claim-{item}.json"
        if claim in known:
            continue
        guard_approval()
        require_driver_runtime()
        if not desktop_idle():
            heartbeat(known, "waiting for owner desktop idle", current_evidence())
            return
        # A create-only remote claim is the at-most-once boundary, including crashes.
        authorization = receipts.get(dispatch_id, source)
        claim_digest = hashlib.sha256(authorization["body"].encode()).hexdigest() if dispatch_id != BURNDOWN else digest
        claimed_ok, claimed_why, refusal_first, lease = store_claim(item, dispatch_id, thread)
        if not claimed_ok:
            if refusal_first:
                issue_comment(
                    f"Vision watch #{dispatch_id} / `{thread}` not claimed: {claimed_why}. "
                    "No input was sent; the duty's state is in the C1 store.")
            continue
        checkpoint(claim, {"dispatch": dispatch_id, "queue": BURN_QUEUE, "thread": thread, "sha256": claim_digest})
        out = state_dir / item
        try:
            out.mkdir(parents=True)
            # #961: an admitted burn mission carries the same pin as every other
            # path, or the runner refuses it as unstamped before any input.
            mission = {"thread": thread, "dispatch": dispatch_id, "standing": True,
                       "pin": pin_of_record()}
            if dispatch_id == CENSUS:
                mission["phases"] = ("project-census",)
                mission["phase_timeout"] = 480
            refusal = tick_deferral(f"burn:{item}", item, unit_cost(mission))
            if refusal:
                # The envelope gate asks here too (the #1001 cross-audit,
                # envelope finding): this path ran a unit without asking,
                # so a unit could start work the tick could not finish. A
                # deferral discharges the lease as deferred -- the outcome
                # the claim path records for the same refusal -- and sends
                # no input.
                store_outcome(lease, item, "deferred", cid=dispatch_id,
                              thread=thread, detail=refusal)
                if isinstance(known, set):
                    known.add(f"deferred-{item}-tick-envelope.json")
                issue_comment(
                    f"Vision watch #{dispatch_id} / `{thread}` deferred: "
                    f"{refusal}. No input was sent; the burn unit waits "
                    "for the next tick.")
                return
            status = "parked" if execute(out, item, mission, claim_digest, ()) else "verified running"
        except UncertainDriverExit as error:
            checkpoint(f"interlock-{item}.json", {"dispatch": dispatch_id, "thread": thread, "state": str(error)})
            issue_comment(f"Vision watch desktop interlock #{dispatch_id} / `{thread}`. {error}")
            status = "parked with desktop interlock"
        except (OSError, RuntimeError) as error:
            status = "parked after claim"
            issue_comment(f"Vision watch #{dispatch_id} / `{thread}` {status}. {error}")
        # Every outcome discharges the lease, including the two raise paths. An
        # attempt that ran the driver and then raised is still an attempt: the
        # earlier shape discharged only on the non-raising branch, so an
        # interlock or a parked claim left the lease held until its TTL and
        # never reached ``failed_attempt`` - the count that makes the designed
        # cap real (A5). ``failed`` is the same class the other path gives a
        # status that is neither a delivery nor a hold.
        store_outcome(lease, item,
                      "delivered" if status == "verified running" else "failed",
                      cid=dispatch_id, thread=thread, detail=status)
        checkpoint(f"result-{item}.json", {"dispatch": dispatch_id, "thread": thread, "state": status})
        return
    heartbeat(known, "no unclaimed burn rows; parked rows stay isolated", current_evidence())


def run_restoration(receipts, known):
    state_dir = Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    queue = ((STANDUP, VISION_THREAD), (LANE_RESTART, THREAD), (SCM_RESTART, SCM_THREAD),
             (REMAINING, "0319b9f6"))
    for dispatch_id, thread in queue:
        item = f"restore-{dispatch_id}-{thread}"
        if f"claim-{item}.json" in known:
            resumed = state_dir / f"restore-{STANDUP}-{VISION_THREAD}-vision-transcript-crop-cure"
            resume_trace = resumed / "vision-resume" / "driver.jsonl"
            resume_runner = resumed / "runner.jsonl"
            staged_item = f"restore-{STANDUP}-{VISION_THREAD}-start-staged-mission"
            focus_item = f"restore-{STANDUP}-{VISION_THREAD}-start-focus-cure"
            if dispatch_id == STANDUP and f"result-{staged_item}.json" in known:
                prior_start = state_dir / staged_item / "vision-start-staged" / "driver.jsonl"
                prior_run = state_dir / staged_item / "runner.jsonl"
                if (f"claim-{focus_item}.json" not in known and prior_start.is_file()
                        and prior_run.is_file() and AuditLog(prior_start).verify().ok
                        and AuditLog(prior_run).verify().ok):
                    attempts = [json.loads(line) for line in prior_start.read_text(encoding="utf-8").splitlines()]
                    clicks = [row for row in attempts if row.get("step_id") == "vision-submit-staged-mission"
                              and row.get("kind") == "action"]
                    if (len(clicks) == 1 and not clicks[0].get("ok")
                            and "FreeBuff is not the foreground window" in clicks[0].get("detail", "")):
                        staged_item = focus_item
            staged = False
            if (dispatch_id == STANDUP and f"claim-{staged_item}.json" not in known
                    and resume_trace.is_file() and resume_runner.is_file()
                    and AuditLog(resume_trace).verify().ok and AuditLog(resume_runner).verify().ok):
                events = [json.loads(line) for line in resume_trace.read_text(encoding="utf-8").splitlines()]
                resumed_actions = [row for row in events if row.get("step_id") == "vision-resume"
                                   and row.get("kind") == "action" and row.get("ok")]
                start_actions = [row for row in events if row.get("step_id") in {"vision-start", "send-once"}
                                 and row.get("kind") == "action"]
                staged = len(resumed_actions) == 1 and not start_actions
            if staged:
                item = staged_item
            elif dispatch_id == SCM_RESTART and f"result-{item}.json" in known:
                previous = state_dir / item
                receipt = previous / "runner.jsonl"
                traces = list(previous.glob("**/driver.jsonl"))
                if (not receipt.is_file() or not AuditLog(receipt).verify().ok or not traces
                        or any(not AuditLog(trace).verify().ok for trace in traces)):
                    continue
                results = [json.loads(line) for line in receipt.read_text(encoding="utf-8").splitlines()]
                if not any(row.get("step_id") == "result" and
                           "search: driver tree termination unverified" in row.get("state", "")
                           for row in results):
                    continue
                actions = [json.loads(line) for trace in traces
                           for line in trace.read_text(encoding="utf-8").splitlines()]
                if any(row["kind"] == "action" and (
                    row.get("action") not in {"click_freebuff", "scroll_freebuff", "focus_freebuff"}
                    or "composer" in row.get("consent", {}).get("params", {}).get("control", "").casefold()
                ) for row in actions):
                    continue
                item += "-project-roster-cure"
                if f"claim-{item}.json" in known:
                    if (f"result-{item}.json" not in known or not cure_eligible(
                            state_dir / item, ("executor 'scroll_freebuff' is already registered",),
                            ("observation-foreground", "navigate-to-bystander"))):
                        continue
                    item += "-scroll-registration-cure"
                    if f"claim-{item}.json" in known:
                        if (f"result-{item}.json" not in known or not cure_eligible(
                                state_dir / item, ("a census row moved during project navigation",),
                                ("observation-foreground", "navigate-to-bystander", "census-foreground",
                                 "scroll-project-sidebar-0", "scroll-project-sidebar-1",
                                 "visual-census-select-2-0"))):
                            continue
                        item += "-fresh-row-ocr-cure"
                        if f"claim-{item}.json" in known:
                            if (f"result-{item}.json" not in known or not cure_eligible(
                                    state_dir / item, ("exact OCR label 'SCMessenger Audit Lar'",),
                                    ("observation-foreground", "navigate-to-bystander", "census-foreground",
                                     "scroll-project-sidebar-0", "scroll-project-sidebar-1",
                                     "visual-census-select-2-0"))):
                                continue
                            item += "-fresh-label-cure"
                            if f"claim-{item}.json" in known:
                                if (f"result-{item}.json" not in known or not cure_eligible(
                                        state_dir / item, ("exact OCR label 'SCMessenger Audit Lar'",),
                                        ("observation-foreground", "navigate-to-bystander", "census-foreground",
                                         "scroll-project-sidebar-0", "scroll-project-sidebar-1",
                                         "visual-census-select-2-0"))):
                                    continue
                                item += "-consistent-ocr-scale-cure"
                                if f"claim-{item}.json" in known:
                                    if (f"result-{item}.json" not in known or not cure_eligible(
                                            state_dir / item, ("Jev target confidence was 0.85",),
                                            ("observation-foreground", "navigate-to-bystander",
                                             "census-foreground", "scroll-project-sidebar-0",
                                             "scroll-project-sidebar-1", "visual-census-select-2-0"))):
                                        continue
                                    item = f"restore-{dispatch_id}-{thread}-ocr2-verified-prefix-cure"
                                    if f"claim-{item}.json" in known:
                                        if (f"result-{item}.json" not in known or not cure_eligible(
                                                state_dir / item, ("Jev target confidence was 0.86",),
                                                ("observation-foreground", "navigate-to-bystander",
                                                 "census-foreground", "scroll-project-sidebar-0",
                                                 "scroll-project-sidebar-1"))):
                                            continue
                                        item = f"restore-{dispatch_id}-{thread}-exact-short-prefix-long-cure"
                                        if f"claim-{item}.json" in known:
                                            if (f"result-{item}.json" not in known or not cure_eligible(
                                                    state_dir / item, ("census yielded 0 verified matches across 0 rows",),
                                                    ("observation-foreground", "navigate-to-bystander",
                                                     "census-foreground", "scroll-project-sidebar-0"))):
                                                continue
                                            item = f"restore-{dispatch_id}-{thread}-sticky-footer-cure"
                                            if f"claim-{item}.json" in known:
                                                if (f"result-{item}.json" not in known or not cure_eligible(
                                                        state_dir / item, ("compositor geometry changed after capture",),
                                                        ("observation-foreground", "navigate-to-bystander",
                                                         "census-foreground"))):
                                                    continue
                                                item = f"restore-{dispatch_id}-{thread}-settled-geometry-cure"
                                                if f"claim-{item}.json" in known:
                                                    if (f"result-{item}.json" not in known or not cure_eligible(
                                                            state_dir / item, ("no verified overlapping chat row",),
                                                            ("observation-foreground", "navigate-to-bystander",
                                                             "census-foreground", "scroll-project-sidebar-0",
                                                             "scroll-project-sidebar-1", "scroll-project-sidebar-2",
                                                             "visual-census-select-2-0", "visual-census-select-2-1",
                                                             "expand-scm-project-3", "expand-scm-project-4",
                                                             "expand-scm-project-5"))):
                                                        continue
                                                    item = f"restore-{dispatch_id}-{thread}-visible-project-anchor-cure"
                                                    if f"claim-{item}.json" in known:
                                                        if (f"result-{item}.json" not in known or not cure_eligible(
                                                                state_dir / item,
                                                                ("fresh census row no longer matches the roster",),
                                                                ("observation-foreground", "navigate-to-bystander",
                                                                 "scroll-project-sidebar-0", "scroll-project-sidebar-1",
                                                                 "visual-census-select-2-0"))):
                                                            continue
                                                        item = f"restore-{dispatch_id}-{thread}-reacquire-row-cure"
                                                        if f"claim-{item}.json" in known:
                                                            if (f"result-{item}.json" not in known or not cure_eligible(
                                                                    state_dir / item,
                                                                    ("compositor geometry changed after capture",),
                                                                    ("observation-foreground", "navigate-to-bystander",
                                                                     "census-foreground"))):
                                                                continue
                                                            item = f"restore-{dispatch_id}-{thread}-scroll-recapture-cure"
                                                            if f"claim-{item}.json" in known:
                                                                if (f"result-{item}.json" not in known or not cure_eligible(
                                                                        state_dir / item, ("roster reordered",),
                                                                        ("observation-foreground", "navigate-to-bystander",
                                                                         "scroll-project-sidebar-0", "scroll-project-sidebar-1",
                                                                         "expand-scm-project-2", "visual-census-select-3-0",
                                                                         "visual-census-select-3-1", "scroll-project-sidebar-3"))):
                                                                    continue
                                                                item = f"restore-{dispatch_id}-{thread}-inventory-first-cure"
                                                                if f"claim-{item}.json" in known:
                                                                    continue
            elif dispatch_id == LANE_RESTART and f"result-{item}.json" in known:
                output = state_dir / item
                runner = output / "runner.jsonl"
                trace = output / "send" / "driver.jsonl"
                if (runner.is_file() and trace.is_file() and AuditLog(runner).verify().ok
                        and AuditLog(trace).verify().ok):
                    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
                    attempts = [row for row in events if row.get("step_id") == "send-once"]
                    if (len(attempts) == 1 and not attempts[0].get("ok")
                            and "the active FreeBuff document did not expose the exact pinned thread"
                            in attempts[0].get("detail", "")):
                        item += "-lane1-selected-row-cure"
                        if f"claim-{item}.json" not in known:
                            pass
                        else:
                            continue
                    else:
                        continue
                else:
                    continue
            elif dispatch_id == STANDUP and f"result-{item}.json" in known and cure_eligible(
                state_dir / item, ("search: driver tree termination unverified",),
                ("observation-foreground", "navigate-to-bystander", "scroll-project-sidebar",
                 "scroll-sidebar-top", "search-foreground", "close-old-search",
                 "sidebar-top-scroll-1", "sidebar-top-scroll-2", "sidebar-top-scroll-3",
                 "sidebar-top-scroll-4", "sidebar-top-scroll-5", "session-list-pick-1",
                 "prefix-scroll-1"),
            ):
                item += "-verified-process-stop-cure"
                if f"claim-{item}.json" in known:
                    previous = state_dir / item
                    runner = previous / "runner.jsonl"
                    traces = list(previous.glob("**/driver.jsonl"))
                    if (not runner.is_file() or not AuditLog(runner).verify().ok or not traces
                            or any(not AuditLog(trace).verify().ok for trace in traces)):
                        continue
                    rows = [json.loads(line) for trace in traces
                            for line in trace.read_text(encoding="utf-8").splitlines()]
                    if any(row["kind"] == "action" and (
                        row.get("action") not in {"click_freebuff", "scroll_freebuff", "focus_freebuff"}
                        or "composer" in row.get("consent", {}).get("params", {}).get("control", "").casefold()
                    ) for row in rows):
                        continue
                    results = [json.loads(line) for line in runner.read_text(encoding="utf-8").splitlines()]
                    if not any(row.get("step_id") == "result" and "published driver changed" in row.get("state", "")
                               for row in results):
                        continue
                    item = f"restore-{dispatch_id}-{thread}-published-identity-cure"
                    if f"claim-{item}.json" in known:
                        previous = state_dir / item
                        runner = previous / "runner.jsonl"
                        traces = list(previous.glob("**/driver.jsonl"))
                        if (not runner.is_file() or not AuditLog(runner).verify().ok or not traces
                                or any(not AuditLog(trace).verify().ok for trace in traces)):
                            continue
                        rows = [json.loads(line) for trace in traces
                                for line in trace.read_text(encoding="utf-8").splitlines()]
                        if any(row["kind"] == "action" and (
                            row.get("action") not in {"click_freebuff", "scroll_freebuff", "focus_freebuff"}
                            or "composer" in row.get("consent", {}).get("params", {}).get("control", "").casefold()
                        ) for row in rows):
                            continue
                        results = [json.loads(line) for line in runner.read_text(encoding="utf-8").splitlines()]
                        if not any(row.get("step_id") == "result" and
                                   "search: driver tree terminated after deadline" in row.get("state", "")
                                   for row in results):
                            continue
                        item = f"restore-{dispatch_id}-{thread}-targeted-vision-row-cure"
                        if f"claim-{item}.json" in known:
                            if (f"result-{item}.json" not in known or not cure_eligible(
                                    state_dir / item,
                                    ("the active FreeBuff document did not expose the exact pinned thread",),
                                    ("observation-foreground", "navigate-to-bystander", "vision-seat-open",
                                     "vision-seat-scroll-1", "vision-seat-scroll-2", "vision-seat-scroll-3",
                                     "vision-seat-scroll-4", "vision-seat-scroll-5", "vision-seat-scroll-6",
                                     "close-search-dialog"))):
                                continue
                            item = f"restore-{dispatch_id}-{thread}-last-work-identity-cure"
                            if f"claim-{item}.json" in known:
                                if (f"result-{item}.json" not in known or not cure_eligible(
                                        state_dir / item, ("vision-seat row was not visibly selected",),
                                        ("observation-foreground", "navigate-to-bystander", "vision-seat-open",
                                         "vision-seat-scroll-1", "vision-seat-scroll-2", "vision-seat-scroll-3",
                                         "vision-seat-scroll-4", "vision-seat-scroll-5", "vision-seat-scroll-6",
                                         "close-search-dialog"))):
                                    continue
                                item = f"restore-{dispatch_id}-{thread}-ocr-glyph-prefix-cure"
                                if f"claim-{item}.json" in known:
                                    if (f"result-{item}.json" not in known or not cure_eligible(
                                            state_dir / item, ("vision-seat selected view did not expose",),
                                            ("observation-foreground", "navigate-to-bystander", "vision-seat-open",
                                             "vision-seat-scroll-1", "vision-seat-scroll-2", "vision-seat-scroll-3",
                                             "vision-seat-scroll-4", "vision-seat-scroll-5", "vision-seat-scroll-6",
                                             "close-search-dialog"))):
                                        continue
                                    item = f"restore-{dispatch_id}-{thread}-vision-transcript-crop-cure"
                                    if f"claim-{item}.json" in known:
                                        if (f"result-{item}.json" not in known or not cure_eligible(
                                                state_dir / item, ("vision-seat selected view did not expose",),
                                                ("observation-foreground", "navigate-to-bystander", "vision-seat-open",
                                                 "vision-seat-scroll-1", "vision-seat-scroll-2",
                                                 "vision-seat-scroll-3", "vision-seat-scroll-4",
                                                 "vision-seat-scroll-5", "vision-seat-scroll-6",
                                                 "close-search-dialog"))):
                                            continue
                                        item = f"restore-{dispatch_id}-{thread}-mission-draft-identity-cure"
                                        if f"claim-{item}.json" in known:
                                            continue
            else:
                continue
        guard_approval()
        require_driver_runtime()
        if not desktop_idle():
            heartbeat(known, "waiting for owner desktop idle before restoration", current_evidence())
            return True
        # The envelope gate asks here too, BEFORE the claim is spent (the
        # #1001 cross-audit, envelope finding): this path claimed and ran
        # a unit without asking, so a unit could start work the tick
        # could not finish. Priced on the default phase set at the item's
        # per-phase bound -- conservative, since the mission's own phase
        # assignment happens below; a deferral is a wait, never a wrong
        # admission.
        refusal = tick_deferral(
            f"restore:{item}", item,
            unit_cost({"phases": (), "phase_timeout": dynamic_phase_timeout(item)}))
        if refusal:
            heartbeat(known, f"restoration deferred: {refusal}", current_evidence())
            return True
        digest = hashlib.sha256(receipts[dispatch_id]["body"].encode()).hexdigest()
        checkpoint(f"claim-{item}.json", {"dispatch": dispatch_id, "thread": thread, "sha256": digest})
        output = state_dir / item
        try:
            output.mkdir(parents=True)
            # #961: the restoration path is admitted exactly like every other,
            # so it carries the same pin of record.
            mission = {"thread": thread, "dispatch": dispatch_id, "standing": True,
                       "pin": pin_of_record()}
            mission["phase_timeout"] = dynamic_phase_timeout(item)
            if item.endswith(("-last-work-identity-cure", "-ocr-glyph-prefix-cure",
                              "-vision-transcript-crop-cure", "-mission-draft-identity-cure")):
                mission["phases"] = ("search", "vision-resume")
            if item.endswith("-start-staged-mission"):
                mission["phases"] = ("vision-start-staged",)
                mission["skip_t5"] = True
            if item.endswith("-start-focus-cure"):
                mission["phases"] = ("vision-start-focus-cure",)
                mission["skip_t5"] = True
            if item.endswith(("-project-roster-cure", "-project-roster-cure-scroll-registration-cure",
                              "-scroll-registration-cure-fresh-row-ocr-cure",
                              "-fresh-row-ocr-cure-fresh-label-cure",
                              "-fresh-label-cure-consistent-ocr-scale-cure", "-ocr2-verified-prefix-cure",
                              "-exact-short-prefix-long-cure", "-sticky-footer-cure",
                              "-settled-geometry-cure", "-visible-project-anchor-cure", "-reacquire-row-cure",
                              "-scroll-recapture-cure", "-inventory-first-cure")):
                mission["phases"] = ("project-census",)
                mission["phase_timeout"] = 1500 if item.endswith("-inventory-first-cure") else 600
            state = "parked" if execute(output, item, mission, digest, (),) else "verified running"
        except UncertainDriverExit as error:
            checkpoint(f"interlock-{item}.json", {"dispatch": dispatch_id, "thread": thread, "state": str(error)})
            issue_comment(f"Vision watch desktop interlock #{dispatch_id} / `{thread}`. {error}")
            state = "parked with desktop interlock"
        except (OSError, RuntimeError) as error:
            state = "parked after claim"
            issue_comment(f"Vision watch #{dispatch_id} / `{thread}` {state}. {error}")
        checkpoint(f"result-{item}.json", {"dispatch": dispatch_id, "thread": thread, "state": state})
        return True
    return False


def report_refusal(reason):
    """A tick that refuses to drive must file why, at most once per 15m bucket.

    Silence is the failure mode this exists for: ``main`` has several refusing
    returns (unpublished head, stale interlock, an owner pause in the ledger) and
    each of them used to exit 0 with no checkpoint and no comment, which is
    indistinguishable from a tick that did its work. Every refusal path now names
    itself through here.
    """
    known = checkpoints()
    now = datetime.now(timezone.utc)
    bucket = now.strftime("%Y%m%d-%H") + f"-{now.minute // 15}"
    digest = hashlib.sha256(reason.encode("utf-8")).hexdigest()[:8]
    name = f"refusal-{bucket}-{digest}.json"
    if name in known:
        return False
    known.add(name)
    checkpoint(name, {"state": "refused", "reason": reason})
    issue_comment(
        f"Vision watch {CUTOVER} refused this tick: {reason}. No desktop action taken."
    )
    return True


def report_paused(control):
    """A paused watch with work waiting must say so, within one tick.

    Measured 2026-11-25: the control surface was paused at 01:28Z and three
    dispatches (7151203687, 7149910847, 7151843755) sat unclaimed for hours with
    no filing about it - pause was permanent, silent, and invisible to oversight.
    This runs no desktop action at all: it reads the dispatch page and files at
    most one escalation per hour naming what is waiting.
    """
    known = checkpoints()
    comments, evidence = scan_dispatch_comments(known=known)
    del comments
    cancelled = tuple(control.get("cancelled_lanes") or ())
    newest = {}
    for cid, parsed in evidence["parsed"].items():
        if parsed["kind"] == "restart":
            lane = parsed["thread"]
            newest[lane] = max(newest.get(lane, 0), cid)
    waiting = []
    for cid, parsed in sorted(evidence["parsed"].items()):
        lane = parsed.get("thread")
        if lane in cancelled:
            continue
        if parsed["kind"] == "restart" and newest.get(lane) != cid:
            continue
        if f"claim-dyn-{cid}-{lane}.json" in known:
            continue
        waiting.append(cid)
    # Once per hour per distinct waiting set: the same queue must not be filed
    # twice, and a dispatch that arrives while paused must still be announced.
    digest = hashlib.sha256(",".join(str(cid) for cid in waiting).encode()).hexdigest()[:8]
    name = "paused-escalation-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H") + f"-{digest}.json"
    if not waiting or name in known:
        return False
    checkpoint(name, {"state": "paused-with-pending", "waiting": sorted(waiting)})
    issue_comment(f"Vision watch {CUTOVER} is PAUSED at the control surface with "
                  f"{len(waiting)} dispatch(es) waiting: "
                  + ", ".join(f"#{cid}" for cid in sorted(waiting))
                  + ". Nothing will run until the control surface is unpaused. "
                  + describe_scan(evidence))
    return True


def _scheduler_runs_the_pin():
    """R10: the scheduled task must run the adopted pin, or this tick says so.

    Measured 2026-11-30: adoption verified the runtime home while
    ``run-watch.py`` - the file the task executes - was still the previous
    build, so the merged cure ran in tests and in the pinned home and the
    scheduler kept executing old code with every surface reading healthy.

    The shim proves this too, but the shim is the thing being proven and can
    predate the check, so the proof also runs here, in pinned code: the tick
    that adopts a pin repairs the shim it is running from with no hand repair.
    Outside the scheduler (unit tests, a manual import) there is nothing to
    prove, so this is a no-op.
    """
    if not os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT"):
        return True
    try:
        from . import driver_scheduler
    except ImportError:
        return True
    watch_dir = driver_scheduler.watch_dir_from_environment()
    driver_root = driver_scheduler.driver_root_from_environment()
    if not driver_root:
        return True
    sha = os.environ.get("HARNESS_DRIVER_SHA") or driver_scheduler.git_head(driver_root)
    try:
        verdict = driver_scheduler.ensure_shim(
            watch_dir=watch_dir, driver_root=driver_root, sha=sha)
    except Exception as error:  # noqa: BLE001 - any failure here is a named refusal
        print(f"shim-drift: the scheduler could not be verified: "
              f"{type(error).__name__}: {error}", flush=True)
        return False
    if verdict.get("state") in ("repaired", "failed"):
        driver_scheduler.record(
            "repaired" if verdict["state"] == "repaired" else "drift", watch_dir, verdict)
    if verdict.get("state") == "failed":
        print(f"shim-drift: {verdict.get('detail')} "
              f"(expected {verdict.get('expected_sha', '')[:12] or '-'}, "
              f"found {verdict.get('found_sha', '')[:12] or 'missing'})", flush=True)
        return False
    return True


#: The interlock checkpoint a failed desktop action records, and the release that
#: clears it. A failed action leaves ``interlock-<item>.json`` behind; with no
#: matching ``interlock-released-<item>.json`` every later tick refuses, so the
#: refusal has to name the stuck file and the release has to be a verb.
INTERLOCK_PREFIX = "interlock-"
INTERLOCK_RELEASED_PREFIX = "interlock-released-"

#: The pre-pair-rule desktop interlock was released under a release named for
#: the standup dispatch, not for itself. Consumers checked that literal name
#: while the release verb derived ``interlock-released-desktop.json``, so a
#: release written once by the verb was invisible to the tick - two homes for
#: one record. One map now answers for every consumer and the verb alike.
INTERLOCK_RELEASE_ALIASES = {"desktop-interlock.json": "interlock-released-7111294374.json"}
#: Records named for what they are rather than for the item that tripped them.
INTERLOCK_NAMES = frozenset(INTERLOCK_RELEASE_ALIASES)


def _is_interlock(name):
    """One predicate for "is this an interlock record", shared by every reader."""
    return name.startswith(INTERLOCK_PREFIX) or name in INTERLOCK_NAMES


def unreleased_interlocks(known):
    """Every interlock checkpoint with no matching release, sorted by name.

    Measured 2026-12-02: ``interlock-dyn-7270029324-f90f01e9.json`` was written at
    12:57:56Z by the observe-running path (its body reads "observe-running: driver
    tree termination unverified"), was never released, and every tick from
    13:10:36Z through 18:46:40Z refused with a message that named no file - while
    no code path existed to write the release.
    """
    names = known or ()
    offenders = []
    for name in sorted(names):
        if not _is_interlock(name):
            continue
        if name.startswith(INTERLOCK_RELEASED_PREFIX):
            continue
        if interlock_release_name(name) not in names:
            offenders.append(name)
    return offenders


def interlock_release_name(name):
    """The release checkpoint that clears ``name``.

    THE one mapping: the reader (``unreleased_interlocks``), the refusal text,
    the release verb and the tick's gate all call this, so a release written
    once is seen by every consumer. A legacy interlock keeps the release it was
    originally filed under rather than answering to a derived name nothing had
    ever written.
    """
    if name in INTERLOCK_RELEASE_ALIASES:
        return INTERLOCK_RELEASE_ALIASES[name]
    return INTERLOCK_RELEASED_PREFIX + name[len(INTERLOCK_PREFIX):]


def local_interlock_releases(watch_dir=None):
    """Release records in the driver-watch directory, which nothing reads.

    Measured 2026-12-04: ``interlock-released-dyn-7388911906-2ae32937.json`` was
    written outside the ledger by an external release tool, so the release read
    as done to its writer while every watch consumer still refused. The ledger
    is the single home; this names such a file as a pointer at it instead of
    letting it read as a release.
    """
    directory = Path(watch_dir) if watch_dir is not None else (Path.home() / ".harness" / "driver-watch")
    try:
        return sorted(path.name for path in directory.glob(INTERLOCK_RELEASED_PREFIX + "*.json"))
    except OSError:
        return []


def interlock_refusal_detail(offenders):
    """Refusal text that names the stuck file and the release that clears it."""
    named = ", ".join(offenders)
    releases = ", ".join(interlock_release_name(name) for name in offenders)
    return (f"an unreleased desktop interlock is recorded in the ledger: {named}; "
            f"release it by writing {releases}")


def release_interlock(name, reason="", known=None):
    """Write the release checkpoint matching ``name`` and return its name.

    The target is read from the ledger first: a typo must not write a release for
    a checkpoint that does not exist, which would later read as evidence.
    """
    if not _is_interlock(name) or name.startswith(INTERLOCK_RELEASED_PREFIX):
        raise ValueError(f"not an interlock checkpoint: {name}")
    ledger = set(_ledger_names()) if known is None else known
    if name not in ledger:
        raise ValueError(f"no such interlock checkpoint in the ledger: {name}")
    release = interlock_release_name(name)
    checkpoint(release, {"state": "released", "interlock": name, "reason": reason})
    return release


#: The tick's exit code when the runtime identity gate refuses. Distinct from
#: 3 (shim drift) and 5 (readiness refused) so the status record names which
#: boundary refused rather than reporting a generic failure.
IDENTITY_REFUSED_EXIT = 8


def _identity_bound(*, recheck=False):
    """The launch-boundary identity gate, at the act and again before it.

    ``main`` is the one function every tick entry path ends in -- the native
    ``harness.laptop_driver_ctl.run_tick``, the ``--force`` runner and a direct
    ``python -m scripts.windows_freebuff_watch`` alike -- so binding here binds
    every path to the same verified identity (Dot, #69 c.7599750670).

    The entry check runs before any state is read or written. The recheck runs
    in this same process immediately before the mutation: a runtime replaced
    after the entry check is refused (``RUNTIME_REPLACED``), and the receipt
    is invalidated so no later act in this process passes.
    """
    from driver_core import runtime_identity

    try:
        if recheck:
            runtime_identity.recheck_act_identity()
        else:
            runtime_identity.require_act_identity()
    except runtime_identity.IdentityRefused as error:
        print(f"runtime-identity-refused: {error}", flush=True)
        return False
    except Exception as error:  # an unreadable anything is never a pass
        print(f"runtime-identity-refused: IDENTITY_UNAVAILABLE: "
              f"{type(error).__name__}: {error}", flush=True)
        return False
    return True


def main():
    if not _scheduler_runs_the_pin():
        return 3
    if not _identity_bound():
        return IDENTITY_REFUSED_EXIT
    _POLL_STATS["requests"] = 0
    _POLL_STATS["conditional_304s"] = 0
    control = local_control_state()
    if not control["enabled"]:
        return
    if control["paused"]:
        # Escalate, do not act: a pause that never speaks is the stall mode.
        report_paused(control)
        return
    head = worktree_head(refresh=True)
    if head is None:
        report_refusal(head_refusal_detail())
        return
    known = checkpoints()
    tick_envelope("ledger-read")
    # G8: the post-boot self-check rides the ledger read this tick already made,
    # so a reboot is recorded on the first tick that got as far as the queue,
    # and the check costs no extra request.
    boot_self_check(known)
    if "owner-paused.json" in known:
        report_refusal("an owner pause is recorded in the ledger (owner-paused.json)")
        return
    offenders = unreleased_interlocks(known)
    if offenders:
        report_refusal(interlock_refusal_detail(offenders))
        return
    # The desktop interlock is one interlock, judged by the same single reader
    # and the same release mapping as every ``interlock-*`` record; the branch
    # that used to check it separately made a second place where a release
    # either counted or did not.
    stray = [name for name in local_interlock_releases()
             if interlock_release_name("desktop-interlock.json") == name
             and "desktop-interlock.json" in known
             and interlock_release_name("desktop-interlock.json") not in known]
    if stray:
        report_refusal(
            f"a release recorded outside the ledger ({', '.join(stray)}) is a pointer, "
            "not a release: the ledger is the single interlock home; release it with "
            f"--release-interlock desktop-interlock.json")
        return
    if "paused.json" in known and read_checkpoint("paused.json")["state"] == "owner-paused":
        report_refusal("paused.json records an owner pause")
        return
    pause = pause_requested()
    if pause:
        checkpoint("owner-paused.json", {"dispatch": pause, "state": "owner-paused"})
        issue_comment(f"Vision watch received directive {pause}. New desktop actions are blocked.")
        return
    refresh_runtime_pin(force=True)  # tick time: the home on disk wins
    receipts = validate_receipts()
    if "armed.json" not in known:
        checkpoint("armed.json", {"dispatch": CUTOVER, "state": "staged", "next": CENSUS})
        issue_comment(f"Vision watch ack {CUTOVER}. Scheduled runner staged itself and checkpointed its state. "
                      f"Next admission is {CENSUS}.")
        return
    parked = f"parked-{CENSUS}.json"
    if parked not in known:
        checkpoint(parked, {"dispatch": CENSUS, "state": "parked", "prior": 7093959152, "ruling": UNBLOCK})
        issue_comment(f"Vision watch ack {UNBLOCK} and {TRANSITION}. Item {CENSUS} stays parked alone. "
                      f"Burn queue {BURN_QUEUE} is eligible under its own gates.")
    os.environ["HARNESS_VISION_HEAD"] = head
    # Same-process recheck, immediately before the first mutation: a runtime
    # replaced after the entry check is refused here and the receipt is
    # invalidated, so no act of this tick runs (Dot, #69 c.7599750670).
    if not _identity_bound(recheck=True):
        return IDENTITY_REFUSED_EXIT
    # Every tick begins by freeing leases whose window closed with no receipt:
    # a failed or empty tick must leave the board readable, not accumulate a
    # claim nobody can distinguish from a live one (#295 orphan-lease defect).
    try:
        orphaned = release_orphan_leases()
        if orphaned:
            print(f"leases released on entry: {len(orphaned)}", flush=True)
    except Exception as error:
        print(f"lease release skipped: {type(error).__name__}: {error}", flush=True)
    if run_restoration(receipts, known):
        return
    # Immediately before the work act itself: the burn claims lanes and edits
    # the world, so the identity is rechecked here too, not only at the entry.
    if not _identity_bound(recheck=True):
        return IDENTITY_REFUSED_EXIT
    run_burn(receipts, known, control.get("cancelled_lanes", ()),
             control.get("retired_dispatches", ()))


def _cli(argv=None):
    """Operator verbs that make a ledger refusal actionable without a hand edit."""
    parser = argparse.ArgumentParser(description="Laptop driver watch.")
    parser.add_argument("--list-interlocks", action="store_true",
                        help="print every interlock checkpoint that has no release")
    parser.add_argument("--release-interlock", metavar="CHECKPOINT",
                        help="write the release checkpoint that clears CHECKPOINT")
    parser.add_argument("--reason", default="",
                        help="why the interlock is being released")
    args = parser.parse_args(argv)
    try:
        if args.list_interlocks:
            for name in unreleased_interlocks(checkpoints()):
                print(name)
            return 0
        if args.release_interlock:
            print(release_interlock(args.release_interlock, args.reason))
            return 0
    except (RuntimeError, ValueError) as error:
        # The release verb is the settling act for a blocked fleet: an unreachable
        # ledger or a typo is a named refusal, never a traceback.
        print(f"refused: {error}")
        return 2
    return main()


if __name__ == "__main__":
    raise SystemExit(_cli())
