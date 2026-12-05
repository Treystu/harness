"""A12: the laptop-side lane wake and read-back sidecar.

DEFINITION (#295 c.7424578801, A12): a stopped laptop lane has no mechanism that
wakes it on a new ruling or dispatch. Wakefulness depends on a human seat
noticing and steering, and the measured cost is the 25m56s authorization-to-
pointer and 1h00m11s to cutoff. The dot sidecar is the proven pattern - it polls
its register and relays - and this is the laptop-side equivalent: a poll of the
dispatch bus that turns a filed ruling directed at a stopped lane into that
lane's next turn, and confirms the lane read it by a token in its first filing.

WHY A SEPARATE POLL. The claim path (:mod:`scripts.windows_freebuff_watch`)
claims *dispatches* - comments that carry a dispatch banner and a bounded
instruction. A ruling is not a dispatch: it is an owner comment on the bus that
names a lane and settles something. Nothing claims it, so a stopped lane never
sees it. This sidecar reads that class only, and leaves every dispatch to the
claim path.

THE READ-BACK IS THE EVIDENCE. A wake is not a delivery. The wake text requires
the lane's first filing of the turn to open with ``WAKE-READBACK <thread> <id>``,
so the sidecar can tell "the turn started" from "the turn started and read the
ruling". An unread wake is recorded missed after the bound, never assumed read.

LIVE DEMONSTRATION IS STAGED. Building and fixture tests are this module's scope;
the one live demonstration on a named lane waits for the owner's re-enable
(OWNER STOP in force). Until then A12 is NOT MET and the driving seat's steer
remains the wake of record - this module does not claim otherwise.

One concept, one home: the register is the dispatch bus (``freebuff_queue``),
lane identity is ``lane_manifest``, the pin and the desktop bounds are the
watch's own (``standing_restart_mission`` / ``execute``), and the wake ledger
lives beside the tick evidence in the driver watch dir.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

from .lane_manifest import LANES
from .windows_freebuff_runner import OWNER_ID

#: How long a wake may stay unread before it is recorded missed. A lane woken
#: while busy paints its turn in seconds; a quarter hour is well past the
#: observed paints and still inside the delivery bound the watch uses.
READBACK_TIMEOUT_SECONDS = 900

#: A dispatch is the claim path's; this sidecar never touches one.
_DISPATCH_LIKE = re.compile(
    r"^\W*(?:VISION-DISPATCH|RESTART\s+DISPATCH|STEER\s+DISPATCH|LAUNCH\s+DISPATCH"
    r"|DISPATCH\s+ID\s*:)", re.I | re.M)

#: Recorded once per comment: the sidecar dispositions every comment it reads.
WOKEN = "woken"
DEFERRED = "deferred"
SKIPPED = "skipped"


class WakeRefused(RuntimeError):
    """The ledger cannot be read, so no wake may be sent.

    Fail-closed: waking on an unreadable ledger can duplicate a wake the file
    already recorded, and a duplicate steer is a second turn typed over a lane
    that may still be reading the first.
    """


def _utc(now=None):
    return (now or datetime.now(timezone.utc)).isoformat()


def _parse(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def ledger_path():
    """The wake ledger: beside the tick evidence, one file for the sidecar."""
    override = os.environ.get("HARNESS_LANE_WAKE_LEDGER", "").strip()
    if override:
        return Path(override)
    watch = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    base = Path(watch) if watch else Path.home() / ".harness" / "driver-watch"
    return base / "lane-wake.json"


def load_ledger(path):
    """The ledger, or a refusal - never an empty ledger standing in for one."""
    path = Path(path)
    if not path.is_file():
        return {"seen_through": 0, "wakes": {}, "dispositions": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise WakeRefused(f"the wake ledger is unreadable ({type(error).__name__}: "
                          f"{error}); no wake is sent until it can be read") from error
    if not isinstance(data, dict):
        raise WakeRefused("the wake ledger is not an object; no wake is sent")
    data.setdefault("seen_through", 0)
    data.setdefault("wakes", {})
    data.setdefault("dispositions", {})
    if not isinstance(data["wakes"], dict) or not isinstance(data["dispositions"], dict):
        raise WakeRefused("the wake ledger's records are malformed; no wake is sent")
    return data


def save_ledger(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _word(phrase):
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.I)


def lane_reference(body):
    """The one lane a ruling names, or None.

    Precedence is identity over prose: the session thread id first (an exact
    8-char token), then the manifest's label and alias phrases, longest first so
    ``Driver Manager Unification Commission`` is never read as
    ``Driver Manager Unification``. A lane mentioned in passing prose is still a
    directed ruling - the owner's own filings name the lane this way - but the
    match must be a whole word: ``Lane 1`` is not ``Lane 12``.
    """
    text = str(body or "")
    if not text.strip():
        return None
    for lane in LANES:
        if lane.thread and _word(lane.thread).search(text):
            return lane
    phrases = []
    for lane in LANES:
        for phrase in (lane.label, lane.alias):
            if phrase:
                phrases.append((len(phrase), phrase, lane))
    for _length, phrase, lane in sorted(phrases, key=lambda row: -row[0]):
        if _word(phrase).search(text):
            return lane
    return None


def readback_token(thread, comment_id):
    return f"WAKE-READBACK {thread} {comment_id}"


def wake_text(lane, comment, issue):
    """The steer a woken lane receives: read the ruling, then echo it.

    The first line is a required token, not a courtesy: the sidecar confirms the
    read from it, so "the turn started" and "the ruling was read" are different
    records. The instruction line is only a pointer - the ruling itself is on the
    bus and the lane reads it there, so the wake cannot rewrite it.
    """
    cid = comment.get("id")
    return (
        "WAKE (A12) - a ruling was filed while this lane was stopped.\n"
        f"Read ruling #{cid} on issue #{issue} ({comment.get('created_at') or 'unknown'}) "
        "before anything else in this turn.\n"
        "Your first filing this turn must open with exactly:\n"
        f"{readback_token(lane.thread, cid)}\n"
        "Then continue with what the ruling instructs. Do not reply to this wake "
        "on the bus beyond that token line."
    )


def _owner(comment):
    return (comment.get("user") or {}).get("id") == OWNER_ID


def _is_dispatch(comment):
    return bool(_DISPATCH_LIKE.search(str(comment.get("body") or "")))


def _pending(wakes, lane):
    record = wakes.get(lane.thread) or {}
    if record.get("read_back_at") or record.get("missed_at"):
        return {}
    return record


def confirm_read_backs(comments, ledger, *, now=None):
    """Close every pending wake whose token appears in a later filing."""
    confirmed = []
    for comment in comments:
        body = str(comment.get("body") or "")
        if "WAKE-READBACK" not in body:
            continue
        for thread, record in list(ledger["wakes"].items()):
            if record.get("read_back_at") or record.get("missed_at"):
                continue
            if readback_token(thread, record.get("comment")) in body:
                record["read_back_at"] = _utc(now)
                record["read_back_comment"] = comment.get("id")
                confirmed.append({"lane": thread, "comment": record.get("comment"),
                                  "read_back_comment": comment.get("id")})
    return confirmed


def mark_missed(ledger, *, now=None, timeout=READBACK_TIMEOUT_SECONDS):
    """Record wakes whose read-back never arrived; never assume one did."""
    now = now or datetime.now(timezone.utc)
    missed = []
    for thread, record in ledger["wakes"].items():
        if record.get("read_back_at") or record.get("missed_at"):
            continue
        woken = _parse(record.get("woken_at"))
        if woken and now - woken >= timedelta(seconds=timeout):
            record["missed_at"] = _utc(now)
            missed.append({"lane": thread, "comment": record.get("comment"),
                           "woken_at": record.get("woken_at")})
    return missed


def run_once(comments, *, lane_probe, wake, ledger, issue, now=None,
             readback_timeout=READBACK_TIMEOUT_SECONDS):
    """One poll: confirm read-backs, wake stopped lanes, disposition the rest.

    ``lane_probe(thread) -> state`` is the watch's own liveness read ("idle" when
    the lane has stopped). ``wake(thread, text, item) -> state`` is the watch's
    own execution path, so the pin and desktop bounds are one home. ``ledger`` is
    a :func:`load_ledger` record which this function mutates.
    """
    now = now or datetime.now(timezone.utc)
    ordered = sorted((item for item in comments if item.get("id") is not None),
                     key=lambda item: item["id"])
    summary = {"woken": [], "deferred": [], "skipped": [], "read_back": [],
               "missed": []}
    summary["read_back"] = confirm_read_backs(ordered, ledger, now=now)
    seen = int(ledger.get("seen_through") or 0)
    for comment in ordered:
        cid = int(comment["id"])
        if cid <= seen:
            continue
        body = str(comment.get("body") or "")
        if not _owner(comment):
            reason = "not the owner"
            ledger["dispositions"][str(cid)] = {"state": SKIPPED, "reason": reason}
            summary["skipped"].append({"comment": cid, "reason": reason})
            seen = cid
            continue
        if "WAKE-READBACK" in body:
            # The lane's own read-back, not a ruling addressed to it. Waking on
            # this comment would overwrite the closed wake with a new one and
            # type a second steer over the turn that just proved it read the
            # first (found by the read-back fixture).
            reason = "wake read-back"
            ledger["dispositions"][str(cid)] = {"state": SKIPPED, "reason": reason}
            summary["skipped"].append({"comment": cid, "reason": reason})
            seen = cid
            continue
        if _is_dispatch(comment):
            # The claim path owns dispatches; a second path waking on one would
            # type two continuations for a single instruction.
            reason = "dispatch: the claim path owns it"
            ledger["dispositions"][str(cid)] = {"state": SKIPPED, "reason": reason}
            summary["skipped"].append({"comment": cid, "reason": reason})
            seen = cid
            continue
        lane = lane_reference(body)
        if lane is None:
            reason = "names no lane"
            ledger["dispositions"][str(cid)] = {"state": SKIPPED, "reason": reason}
            summary["skipped"].append({"comment": cid, "reason": reason})
            seen = cid
            continue
        if _pending(ledger["wakes"], lane):
            reason = "a wake for this lane is still unread"
            ledger["dispositions"][str(cid)] = {
                "state": DEFERRED, "lane": lane.thread, "reason": reason}
            summary["deferred"].append({"comment": cid, "lane": lane.thread,
                                       "reason": reason})
            seen = cid
            continue
        state = lane_probe(lane.thread)
        if str(state).strip().lower() != "idle":
            # The lane is awake and owns its turn; waking it would type a
            # second steer over a turn already in flight. Recorded, not retried
            # later against a stale ruling.
            reason = f"the lane is not stopped ({state or 'unreadable'})"
            ledger["dispositions"][str(cid)] = {
                "state": DEFERRED, "lane": lane.thread, "reason": reason}
            summary["deferred"].append({"comment": cid, "lane": lane.thread,
                                       "reason": reason})
            seen = cid
            continue
        item = f"wake-{lane.thread}-{cid}"
        text = wake_text(lane, comment, issue)
        result = wake(lane.thread, text, item)
        ledger["wakes"][lane.thread] = {
            "comment": cid, "item": item, "woken_at": _utc(now),
            "state": str(result or ""), "read_back_at": None,
            "read_back_comment": None, "missed_at": None,
        }
        ledger["dispositions"][str(cid)] = {"state": WOKEN, "lane": lane.thread,
                                            "item": item}
        summary["woken"].append({"lane": lane.thread, "comment": cid, "item": item,
                                 "state": str(result or "")})
        seen = cid
    summary["missed"] = mark_missed(ledger, now=now, timeout=readback_timeout)
    ledger["seen_through"] = max(seen, int(ledger.get("seen_through") or 0))
    return summary


def _comments(issue):
    from . import windows_freebuff_runner as runner
    page, out = 1, []
    while True:
        batch = runner.api(f"repos/Treystu/harness/issues/{issue}/comments"
                           f"?per_page=100&page={page}")
        out.extend(batch)
        if len(batch) < 100:
            return out
        page += 1


def _state_dir():
    return Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"


def main(argv=None):
    """The sidecar's one poll. Staged: the live demonstration waits for re-enable."""
    parser = argparse.ArgumentParser(description="Lane wake / read-back sidecar (A12).")
    parser.add_argument("--once", action="store_true", help="One poll, then exit.")
    parser.add_argument("--issue", type=int, default=None, help="The dispatch bus issue.")
    parser.add_argument("--json", action="store_true", help="Emit the summary as JSON.")
    args = parser.parse_args(argv)
    from . import windows_freebuff_watch as watch

    issue = args.issue or int(watch.freebuff_queue.queue_id())
    ledger_file = ledger_path()
    ledger = load_ledger(ledger_file)

    def wake(thread, text, item):
        mission = watch.standing_restart_mission(thread, f"wake-{item}", item)
        mission["text"] = text
        out = _state_dir() / item
        out.mkdir(parents=True, exist_ok=True)
        outcome = {}
        made = watch.execute(out, item, mission, item, (), outcome=outcome)
        return outcome.get("state") or ("parked" if made else "verified running")

    def probe(thread):
        return watch.lane_liveness(thread, _state_dir()).get("state") or "unreadable"

    summary = run_once(_comments(issue), lane_probe=probe, wake=wake,
                       ledger=ledger, issue=issue)
    save_ledger(ledger_file, ledger)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"woken={len(summary['woken'])} deferred={len(summary['deferred'])} "
              f"read_back={len(summary['read_back'])} missed={len(summary['missed'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
