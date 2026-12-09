"""Claim and file one authenticated, immutable GitHub FreeBuff restart dispatch."""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from driver_core.audit import AuditLog
from driver_core.observation import GUI, Target
from driver_core.osal import _WindowsWindowApi

from .windows_freebuff_capture import FreeBuffWindow
from . import claim_receipt
from . import driver_state_store
from .windows_focus import activate_exact
from .lane_manifest import CONTINUATION
from .windows_freebuff_dispatch import (
    DISK_THREAD, QUEUE_PLACEHOLDER, QUEUE_REGION, THREAD, Deferred, Dispatch,
    LaneTurnBoundary, delivery_proof, live_pin,
)
from .windows_notepad_window import WindowsWindowScreen
from . import freebuff_queue

# The queue endpoint is resolved per call through ``freebuff_queue``, never at
# import: a module-level constant froze an install-time id, and an import that
# read the record would turn an absent designation into an import failure.
LEDGER = "repos/Treystu/slow-lane-ledger"
BRANCH = "laptop-vision-20261122"
OWNER_ID = 6300031
DEMO_COMMENT = 7091945084
DEMO_SHA256 = "f681100dcf1350fef5f66927912be3b1ad7d61d58a75c12c53ca825086356526"
TRIGGER = re.compile(r"VISION-DISPATCH (dispatch/laptop-driver/inbox/[a-zA-Z0-9_-]+\.json) ([a-f0-9]{40})")
FIELDS = {"action", "thread", "text", "expires_at"}
PHASES = ("search", "query", "select", "prepare", "send")

#: Cold-run budgets, per phase. One flat 65 s deadline killed the whole search
#: phase mid-census on 2026-11-27 (standing-20261127-coldlane2: six roster scroll
#: rounds, still advancing, terminated by the parent): the census is the longest
#: leg by design, so it gets a census-sized budget and the kill names the budget
#: instead of reporting an anonymous deadline.
PHASE_TIMEOUTS = {"search": 240, "query": 240, "select": 180,
                  "prepare": 120, "send": 120}
DEFAULT_PHASE_TIMEOUT = 90


def _phase_deadline(phase, override=None):
    """The seconds a phase may run: the caller's override, else its own budget."""
    if override:
        return float(override)
    return float(PHASE_TIMEOUTS.get(phase, DEFAULT_PHASE_TIMEOUT))


class UncertainDriverExit(RuntimeError):
    """The driver process tree could not be confirmed stopped."""


def _hidden_subprocess_kwargs():
    """Return Windows CREATE_NO_WINDOW kwargs so background subprocesses never flash a console."""
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


_TRANSIENT_GH_MARKERS = (
    "unexpected end of json input",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "timed out",
    "rate limit",
    "connection reset",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
)


#: A test run never speaks as the operator. The suite designates its own synthetic
#: bus (``tests/__init__.py`` pins #900001), but a run that does not load the
#: package - ``python -m unittest test_freebuff_watch`` from inside ``tests/``, or
#: the traced coverage battery - falls through to the live ``queue.json``, which on
#: the operator laptop names a real open issue that accepts comments. Measured
#: 2026-12-09 at b1aacf53: two suite tests reached this unstubbed and posted
#: ``gh api --method POST .../issues/900001/comments`` as Lucas (404, nothing
#: created). The fence lives here, at the one function every watch filing passes
#: through and hands every write to ``gh``; a test that patches ``api`` keeps
#: posting against its own fake, and a test that means a real write sets the
#: opt-in.
TEST_POST_OPT_IN = "HARNESS_TEST_ALLOW_POSTS"

#: The real gh seam, captured at import. A test that patches ``subprocess.run``
#: (the retry tests do) is hermetic and never reaches gh, so it keeps posting.
_REAL_SUBPROCESS_RUN = subprocess.run


def _a_test_run_must_not_post():
    if os.environ.get(TEST_POST_OPT_IN) == "1":
        return False
    argv = " ".join(sys.argv).lower() if hasattr(sys, "argv") else ""
    if not ("unittest" in argv or "pytest" in argv):
        return False
    return subprocess.run is _REAL_SUBPROCESS_RUN


def _is_transient_gh_error(message):
    text = (message or "").casefold()
    return any(marker in text for marker in _TRANSIENT_GH_MARKERS)


def api(endpoint, *, method="GET", body=None, attempts=3):
    if method != "GET" and _a_test_run_must_not_post():
        raise RuntimeError(
            "test-run write refused: a test run never speaks as the operator; "
            f"set {TEST_POST_OPT_IN}=1 to post from a test that means it")
    args = ["gh", "api", "--method", method, endpoint]
    if body is not None:
        args.extend(("--input", "-"))
    payload = json.dumps(body) if body is not None else None
    delays = (1.5, 3.0)
    last_error = None
    for attempt in range(max(1, attempts)):
        try:
            result = subprocess.run(
                args, input=payload, capture_output=True, text=True, encoding="utf-8",
                timeout=20, check=False, **_hidden_subprocess_kwargs())
        except subprocess.TimeoutExpired as exc:
            last_error = RuntimeError(f"GitHub {method} timed out for {endpoint}: {exc}")
            if attempt + 1 < attempts:
                time.sleep(delays[min(attempt, len(delays) - 1)])
                continue
            raise last_error from exc
        if result.returncode == 0:
            if not (result.stdout or "").strip():
                return {}
            try:
                return json.loads(result.stdout)
            except ValueError as exc:
                last_error = RuntimeError(f"GitHub {method} invalid JSON for {endpoint}: {exc}")
                if attempt + 1 < attempts:
                    time.sleep(delays[min(attempt, len(delays) - 1)])
                    continue
                raise last_error from exc
        err_text = result.stderr.strip()[:220]
        last_error = RuntimeError(f"GitHub {method} failed for {endpoint}: {err_text}")
        if attempt + 1 < attempts and _is_transient_gh_error(err_text):
            time.sleep(delays[min(attempt, len(delays) - 1)])
            continue
        raise last_error
    raise last_error


def approved(comment, now):
    match = TRIGGER.fullmatch((comment.get("body") or "").lstrip("\ufeff").strip())
    if comment.get("user", {}).get("id") != OWNER_ID or not match:
        return None
    path, digest = match.groups()
    blob = api(f"{LEDGER}/contents/{path}?ref=main")
    if blob.get("sha") != digest or blob.get("size", 0) > 2048:
        raise RuntimeError("the pinned private ledger blob did not match")
    raw = base64.b64decode(blob["content"])
    git_data = f"blob {len(raw)}\0".encode("ascii") + raw
    if hashlib.sha1(git_data, usedforsecurity=False).hexdigest() != digest:
        raise RuntimeError("the decoded mission bytes did not match the pinned blob")
    mission = json.loads(raw)
    if (not isinstance(mission, dict) or mission.keys() != FIELDS
            or mission["action"] != "restart-existing"
            or mission["thread"] not in (THREAD, DISK_THREAD)
            or mission["text"] != CONTINUATION):
        raise RuntimeError("dispatch is outside the exact restart vocabulary")
    expiry = datetime.fromisoformat(mission["expires_at"])
    if expiry.tzinfo is None or expiry <= now:
        raise RuntimeError("dispatch expiry is missing or has passed")
    return mission, digest


def queue_endpoints():
    """Every queue this driver reads: the live queue first, then its history."""
    return freebuff_queue.endpoints()


def post_queue_comment(body):
    """Post to the live dispatch queue, rolling over when it is comment-capped.

    #684 stopped accepting comments at GitHub's 2,500-comment ceiling, so a POST
    that fails on the cap must move the queue rather than end the tick: the
    mapping is recorded and the comment lands on the replacement.
    """
    def _post(issue, text):
        response = api(freebuff_queue.comments_endpoint(issue), method="POST",
                       body={"body": text})
        echoed = dict(response or {})
        echoed["queue_issue"] = int(issue)
        return echoed

    return freebuff_queue.post(body, post_to=_post)


def recent_queue_comments(since, per_page=100):
    """Dispatch comments across every queue this driver reads, live queue first."""
    comments = []
    for endpoint in queue_endpoints():
        comments.extend(api(f"{endpoint}?since={since}&per_page={per_page}"))
    return comments


def one_shot_dispatch():
    comment = api(f"repos/Treystu/harness/issues/comments/{DEMO_COMMENT}")
    digest = hashlib.sha256(comment["body"].encode("utf-8")).hexdigest()
    if (comment["id"] != DEMO_COMMENT or comment["user"]["id"] != OWNER_ID
            or not freebuff_queue.comment_belongs_to_queue(comment)
            or digest != DEMO_SHA256):
        raise RuntimeError("the one-shot oversight comment failed identity or content verification")
    return {"thread": THREAD, "fallback": DISK_THREAD}, digest


class Bystander:
    def __init__(self, title, freebuff):
        self.api = _WindowsWindowApi()
        matches = self.api.find_exact_visible(title)
        if len(matches) != 1 or matches[0] == freebuff.handle:
            raise RuntimeError("bystander title did not resolve to one distinct visible window")
        self.hwnd = matches[0]
        self.title = title
        self.pid = freebuff.pid
        self.process = self.pid(self.hwnd)

    def require_window(self):
        if self.pid(self.hwnd) != self.process or self.api.title_of(self.hwnd) != self.title:
            raise RuntimeError("bystander window identity changed")
        return self.hwnd


def capture_set(output, phase, windows, audit):
    from PIL import Image

    hashes = {}
    for label, window in windows:
        capture = WindowsWindowScreen(window, source=label).capture(Target(label, GUI))
        (output / f"{phase}-{label}.png").write_bytes(capture.payload)
        hashes[label] = hashlib.sha256(capture.payload).hexdigest()
        image = Image.open(io.BytesIO(capture.payload))
        stop_cue = Dispatch.stop_visible(image) if label == "freebuff" and image.size == (1800, 1131) else None
        audit.append("capture", step_id=phase, target=label,
                     sha256=hashes[label], stop_cue=stop_cue)
    return hashes


def publish(output, number):
    paths = [output / "runner.jsonl", *sorted(output.glob("**/driver.jsonl")),
             *sorted(output.glob("t5-*/observe-running/observed-stop.png")),
             *sorted(output.glob("project-census/project-*.json")),
             *sorted(output.glob("project-census/candidate-*/visual-census-*-open.png")),
             *sorted(output.glob("before-*.png")), *sorted(output.glob("after-*.png"))]
    links = []
    for path in paths:
        if not path.is_file():
            continue
        parts = path.relative_to(output).parts
        name = "-".join(parts[:-1]) + ".jsonl" if path.name == "driver.jsonl" else "-".join(parts)
        destination = f"dispatch/laptop-driver/evidence/t8/{number}/{name}"
        body = {
            "branch": BRANCH, "message": f"File T8 trace {number} {name}",
            "content": base64.b64encode(path.read_bytes()).decode("ascii"),
        }
        # Measured 2026-11-30 01:00:09Z: the second run of an item PUT the
        # same evidence path without its blob sha, and GitHub answered
        # 422 '"sha" wasn't supplied'. A path that already exists must name the
        # blob it replaces. A 404 (first write) has no sha and needs none.
        try:
            existing = api(f"{LEDGER}/contents/{destination}?ref={BRANCH}")
        except RuntimeError:
            existing = {}
        if isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
        receipt = api(f"{LEDGER}/contents/{destination}", method="PUT", body=body)
        links.append(receipt["content"]["html_url"])
    return links


def same_pixels(before, after):
    from PIL import Image, ImageChops

    with Image.open(before) as first, Image.open(after) as second:
        return first.size == second.size and not ImageChops.difference(
            first.convert("RGB"), second.convert("RGB")).getbbox()


def reconcile_demo(output):
    """File a read-only verdict for the original demo after its state classifier timed out."""
    from PIL import Image, ImageOps

    runner = output / "runner.jsonl"
    send = output / "send" / "driver.jsonl"
    for trace in (runner, send):
        if not trace.is_file() or not AuditLog(trace).verify().ok:
            raise RuntimeError("the original hash-chained demo traces are required")
    records = [json.loads(line) for line in send.read_text(encoding="utf-8").splitlines()]
    sends = [r for r in records if r["step_id"] == "send-once"]
    if (len(sends) != 1 or not sends[0]["ok"]
            or sends[0]["consent"]["params"]["thread"] != THREAD
            or sends[0]["consent"]["params"]["text"] != CONTINUATION
            or not any(r.get("exact_label") == CONTINUATION and r["seq"] < sends[0]["seq"]
                       for r in records)):
        raise RuntimeError("the trace did not bind one successful send to the exact OCR draft")
    captures = [row for line in runner.read_text(encoding="utf-8").splitlines()
                if (row := json.loads(line))["kind"] == "capture"]
    if {(row["step_id"], row["target"]) for row in captures} != {
        (phase, target) for phase in ("before", "after")
        for target in ("freebuff", "bystander-1", "bystander-2")
    }:
        raise RuntimeError("the original capture inventory is incomplete")
    for row in captures:
        png = output / f"{row['step_id']}-{row['target']}.png"
        if hashlib.sha256(png.read_bytes()).hexdigest() != row["sha256"]:
            raise RuntimeError(f"capture changed after recording: {png.name}")
    if not all(same_pixels(output / f"before-bystander-{n}.png",
                           output / f"after-bystander-{n}.png") for n in (1, 2)):
        raise RuntimeError("the archived bystander pixels differ")
    with Image.open(output / "before-freebuff.png") as before, Image.open(output / "after-freebuff.png") as after:
        if Dispatch.stop_visible(before) or not Dispatch.stop_visible(after):
            raise RuntimeError("the captured target Stop cue did not change from idle to running")
        crop = after.crop(QUEUE_REGION)
        png = output / "reconciled-queue-ocr.png"
        ImageOps.invert(ImageOps.grayscale(crop.resize((crop.width * 3, crop.height * 3)))).save(png)
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
         str(Path(__file__).with_name("windows_ocr_exact.ps1")), "-Path", str(png), "-Label", QUEUE_PLACEHOLDER],
        check=True, timeout=10, capture_output=True, **_hidden_subprocess_kwargs())
    receipt = post_queue_comment((
        f"T8 reconciled #{DEMO_COMMENT}: one exact OCR-verified send to `{THREAD}`. "
        "Archived PNG hashes match the sealed trace. Stop changed false→true, exact queue placeholder verified, "
        "and both bystander RGB comparisons are identical. Read-only reconciliation. "
        f"[Original runner trace](https://github.com/Treystu/slow-lane-ledger/blob/{BRANCH}/"
        f"dispatch/laptop-driver/evidence/t8/{output.name}/runner.jsonl)."))
    print(receipt["html_url"])
    return 0


def _platform_state_lines(stdout):
    return [line.strip() for line in (stdout or "").splitlines() if line.strip().startswith("Platform state:")]


def phase_child_env(env=None):
    """Environment for a phase child, with the runtime home on the module path.

    F10: the helper imports ``scripts.windows_freebuff_dispatch`` with ``-m``.
    The watch is launched by Task Scheduler, whose cwd is not the runtime home,
    so the import failed with "No module named 'scripts'" and the restart parked
    before any input (standing-20261129-061753-315608d2). The home is placed on
    PYTHONPATH per child, so a phase can never be decided by the caller's cwd.
    """
    root = str(Path(__file__).resolve().parent.parent)
    child = {**os.environ, **(env or {})}
    parts = [part for part in str(child.get("PYTHONPATH") or "").split(os.pathsep)
             if part]
    if root not in parts:
        parts.insert(0, root)
    child["PYTHONPATH"] = os.pathsep.join(parts)
    return child


def phase_error(phase, message):
    """The type a phase failure carries: a boundary is not a park.

    The deliver child says "the lane was still mid-turn at the turn boundary"
    when its window closed inside the lane's own turn. Read as a plain
    RuntimeError that sentence became a park, and a park arms runner execution +
    a claimable retry (#889 Codex review c.4732401948; measured 2026-11-29
    22:14:56Z on b9a383cb: the retry re-claimed every ~10 s).
    """
    if "mid-turn at the turn boundary" in str(message):
        return LaneTurnBoundary(f"{phase}: {message}")
    return RuntimeError(f"{phase}: {message}")


def last_audit_step(evidence_dir, limit=400):
    """The last step the child recorded in its own audit, or None (R5).

    Measured 2026-11-30T01:17:26Z on 43e747e0: the deliver child exited
    nonzero with EMPTY stdout and stderr one second after its audit recorded
    ``session-list-1-0``, so the result could only say "driver exited
    unsuccessfully". The child's own last record is the one piece of evidence
    a silent exit leaves behind; naming it is what turns the class from
    unknown into a step.
    """
    path = Path(evidence_dir) / "driver.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        step = record.get("step_id")
        if step:
            return str(step)
    return None


def silent_exit_message(evidence_dir, returncode, phase):
    """Name a child exit that carried no output at all (R5)."""
    step = last_audit_step(evidence_dir)
    return (f"driver-exit rc={returncode} phase={phase} "
            f"last_step={step or 'none'}: the child exited without writing "
            "stdout or stderr")


def write_exit_receipt(evidence_dir, returncode, phase, last_step):
    """Persist the silent-exit evidence beside the frames it died over (R5)."""
    try:
        directory = Path(evidence_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "driver-exit.json").write_text(
            json.dumps({"rc": int(returncode), "phase": phase,
                        "last_step": last_step, "silent": True,
                        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                       indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError:
        pass


def store_claim_state(item, dispatch):
    """R3: the runner executes inside the watch's lease, never a second one.

    Measured 2026-11-30 (census, #295 c.7266405738): the restart path and the
    watch path co-claimed, co-acked and co-parked the same duty - restart 11
    acks/10 parks, watch 16 acks/8 parks. The lease existed in code but the
    runner never read it, so "one claimant per duty" was true of one path only.
    The watch takes the lease before its ack, so the runner verifies it instead
    of taking another: a terminal HELD duty is refused, and so is a live lease
    held by a different dispatch. Reads only - an unopenable store is not a
    reason to refuse, because the watch's own gate already refused what must
    not run.
    """
    try:
        store = driver_state_store.Store()
    except (driver_state_store.StateStampMissing, OSError, ValueError):
        return True, ""
    held = store.held(item)
    if held:
        return False, f"terminal HELD ({held.get('fingerprint') or 'unspecified'})"
    live = store.claim_live(item)
    if live is not None and str(live.get("dispatch") or "") not in ("", str(dispatch)):
        return False, f"a live claim already holds this duty (#{live.get('dispatch')})"
    return True, ""


def require_delivery_receipt(evidence, thread, audit, prompt_sha256=None):
    """Item-12: the phase's own receipt proves the delivery, not a surface read.

    The phase child writes ``send-receipt-<thread>.json`` inside its own
    evidence directory when the act ran. This gate reads that receipt - never
    the control row, and never a stored rectangle - so a delivery whose surface
    could not be read (an ad card across the band, an unattributable control
    row) still verifies clean, and a send that wrote no stamped receipt is
    refused by name instead of counted on its surface.
    """
    ok, source, reason = delivery_proof(Path(evidence), pin=live_pin(), thread=thread,
                                        prompt_sha256=prompt_sha256)
    audit.append("verification", step_id="delivery-receipt", target=thread, ok=ok,
                 source=source, reason=str(reason)[:200])
    if not ok:
        raise RuntimeError(reason)
    return True


def run_phases(output, thread, audit, phases=PHASES, *, standing=False, timeout=None, text_file=None,
               env=None, prompt_sha256=None):
    """Run each phase in its own trusted child, forwarding ``env`` to it (G7 uses
    this to hand the declared launch identity to the launch phase)."""
    child_env = phase_child_env(env)
    for phase in phases:
        budget = _phase_deadline(phase, timeout)
        audit.append("verification", step_id=f"phase-budget-{phase}", seconds=budget)
        helper = Path(__file__).with_name("windows_freebuff_runner_action.ps1")
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                   str(helper), "-Python", sys.executable, "-Thread", thread, "-Phase", phase,
                   "-Evidence", str(output / phase), *(["-Standing"] if standing else []),
                   *(["-TextFile", str(text_file)] if text_file else []),
                   *(["-WaitSeconds", str(max(30.0, budget - 180.0))] if phase == "deliver" else [])]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=child_env, cwd=str(Path(__file__).resolve().parent.parent),
                                   **_hidden_subprocess_kwargs())
        try:
            stdout, stderr = process.communicate(timeout=budget)
        except subprocess.TimeoutExpired as cause:
            try:
                ended = subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                                       capture_output=True, timeout=10, check=False,
                                       **_hidden_subprocess_kwargs())
                if ended.returncode:
                    raise UncertainDriverExit(f"{phase}: driver tree termination unverified") from cause
                process.communicate(timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise UncertainDriverExit(f"{phase}: driver tree termination unverified") from error
            raise RuntimeError(
                f"{phase}: driver tree terminated after deadline "
                f"({budget:g}s budget)") from cause
        platform_states = _platform_state_lines(stdout)
        refused = [line for line in platform_states if line.lower().startswith("platform state: refused")]
        if refused:
            audit.append("escalation", step_id=phase, target=thread, state=refused[-1])
            raise RuntimeError(f"{phase}: {refused[-1]}")
        resumed = [line for line in platform_states if "resumed-and-running" in line]
        if resumed and not process.returncode:
            # R7: the expired session's own staged mission was resumed and
            # started, so the continuation must NOT be sent over it.
            audit.append("verification", step_id="resumed-without-send", target=thread,
                         state=resumed[-1])
            time.sleep(2)
            return True
        if process.returncode == 75:
            detail = stdout.strip().splitlines()
            message = detail[-1] if detail else "the lane was not released"
            audit.append("verification", step_id=f"{phase}-deferred", target=thread,
                         state=message[:200])
            raise Deferred(message)
        if process.returncode:
            detail = stdout.strip().splitlines()
            if phase in {"prepare", "vision-resume"} and detail and "already running; no restart input" in detail[-1]:
                audit.append("verification", step_id=phase, target=thread, state="already running")
                return False
            errors = stderr.strip().splitlines()
            if detail:
                message = detail[-1]
            elif errors:
                message = errors[-1][:200]
            else:
                # R5: a silent exit is a class, not an unknown. rc + phase +
                # the child's own last recorded step is every piece of evidence
                # a child that wrote nothing leaves behind, and it is filed as
                # its own receipt rather than as a generic failure.
                evidence = Path(output) / phase
                message = silent_exit_message(evidence, process.returncode, phase)
                write_exit_receipt(evidence, process.returncode, phase,
                                   last_audit_step(evidence))
            error = phase_error(phase, message)
            if isinstance(error, LaneTurnBoundary):
                # The child said the window closed inside the lane's own turn.
                # That is a boundary, not a park: carrying it as its own type is
                # what keeps execute() from handing the duty to the runner and
                # the watch from re-claiming it every tick (#889 Codex review
                # c.4732401948; measured 22:14:56Z on b9a383cb).
                audit.append("verification", step_id=f"{phase}-boundary", target=thread,
                             state=message[:200])
            raise error
        audit.append("verification", step_id=phase, target=thread, passed=True,
                     platform_state=platform_states[-1] if platform_states else None)
        if phase in {"send", "deliver"}:
            # Item-12: a phase that returned success must have written its own
            # receipt. The verdict is the receipt's, not the surface's.
            require_delivery_receipt(output / phase, thread, audit, prompt_sha256)
        if phase == "select":
            # Measured 2026-11-27 (dyn-7227546381, dyn-7227786555, dyn-7228017982):
            # select proved this lane's selection on screen and prepare, seconds
            # later, could not re-derive it - this theme paints the selected row
            # as a faint outline the pixel probe cannot see. The phase that did
            # the proving records it once, in the run, for the phases that follow;
            # prepare accepts it only for the same thread and only while it is
            # fresh, so a stale or foreign run can never vouch for a lane.
            (output / "selection.json").write_text(json.dumps({
                "thread": thread, "phase": phase, "passed": True,
                "at": datetime.now(timezone.utc).isoformat(),
            }), encoding="utf-8")
        time.sleep(2)
    return True


BYSTANDER_IDLE = "no live turn"


def bystander_needs_pair(value):
    """Only a live observation is paired; an idle or failed one is not."""
    return value is True


def observe_bystander(output, audit, phase):
    """Observe the separate lane, telling an idle lane apart from a failed read.

    Measured 2026-11-24 on dispatch 7125497229 (an SCMessenger boundary restart):
    the precheck demanded Lane 1's Stop square and refused with "the separate
    Lane 1 Stop square is absent" thirteen times running, so the dispatch never
    reached its own phases. Lane 1 was idle, which is why the square could not be
    there - and an idle lane has no live turn for this dispatch to disturb, so
    the observation it guards is not applicable rather than failed. Any other
    failure still parks: a lane that will not render is not evidence of safety.
    """
    folder = output / f"t5-{phase}"
    folder.mkdir()
    try:
        # A bystander observation is evidence, not the dispatch's own gate: it
        # gets a short budget so an idle or unreadable lane cannot eat the run.
        # Measured on 7125647656: the probe alone exceeded its deadline and every
        # retry paid it again before the dispatch's own phases began.
        # The probe is several captures (verify the lane, find the Stop square,
        # read the queue, read the working banner), and the literal 20 s cut it
        # mid-capture on dyn-7226574169 (measured: killed 20.15 s in, before any
        # reading). Budgets live in the phase table, so this one does too; the
        # probe is still best-effort and never blocks the dispatch.
        run_phases(folder, THREAD, audit, ("observe-running",), standing=True,
                   timeout=_phase_deadline("observe-running"))
        return True
    except UncertainDriverExit:
        raise
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        if "Stop square is absent" in str(error):
            audit.append("verification", step_id=f"t5-{phase}-idle", target=THREAD,
                         state=BYSTANDER_IDLE, detail=str(error))
            return BYSTANDER_IDLE
        audit.append("escalation", step_id=f"t5-{phase}", reason=str(error), target=THREAD)
        return False


def _utc_iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pickup_latency_note(filed_at, claimed_at, completed_at):
    filed = str(filed_at or "").strip()
    pickup = ""
    if filed:
        try:
            fdt = datetime.fromisoformat(filed.replace("Z", "+00:00"))
            cdt = datetime.fromisoformat(claimed_at.replace("Z", "+00:00"))
            pickup = f", pickup {max(0.0, (cdt - fdt).total_seconds()):.1f}s"
        except ValueError:
            pickup = ""
    return f" Timestamps: filed {filed or 'unknown'}, claimed {claimed_at}, completed {completed_at}{pickup}."


def execute(output, number, mission, digest, bystanders, outcome=None):
    audit = AuditLog(output / "runner.jsonl")
    claimed_at = _utc_iso_now()
    filed_at = str(mission.get("filed_at") or "").strip()
    audit.append("decision", step_id="claim", comment=number, thread=mission["thread"],
                 blob=digest, filed_at=filed_at or None, claimed_at=claimed_at,
                 **({k: mission[k] for k in ("prompt_sha256", "prompt_file")
                     if mission.get(k)}))
    dispatch_id = mission.get("dispatch", number)
    item = f"dyn-{dispatch_id}-{mission['thread']}"
    held_ok, held_why = store_claim_state(item, dispatch_id)
    if not held_ok:
        audit.append("escalation", step_id="store-claim-refused", reason=held_why)
        raise RuntimeError(
            f"the runner will not execute a duty it does not hold: {held_why}")
    # Item 13: this process executes from the materialized home, so its own path
    # is the authority on which bytes run. A dispatch whose claim pin does not
    # match that home - or that carries no pin at all - is refused here, before
    # any window is touched: an unstamped claim is never submitted.
    pin_ok, pin_why, pin_detail = claim_receipt.gate(mission.get("pin"))
    audit.append("verification" if pin_ok else "escalation",
                 step_id="claim-pin-verified" if pin_ok else "claim-pin-refused",
                 state=pin_why or "stamped", detail=pin_detail,
                 head_sha=str((mission.get("pin") or {}).get("head_sha") or "")[:12])
    if not pin_ok:
        raise RuntimeError(f"{pin_why}: {pin_detail}; no desktop action taken")
    # Claim-path performance (c.7412067857): the canary tick's envelope was
    # spent before its first phase record existed, so the unit could not say
    # which leg consumed it and the scan step was blamed instead. One timing
    # record per leg makes the next occurrence name its own consumer.
    _mark_at = [time.monotonic()]

    def mark(leg):
        now = time.monotonic()
        audit.append("verification", step_id="unit-timing", leg=leg,
                     seconds=round(now - _mark_at[0], 2))
        _mark_at[0] = now

    mark("claim-pin")
    ack_timing = f" (filed {filed_at}, claimed {claimed_at})" if filed_at else f" (claimed {claimed_at})"
    if not mission.get("skip_pre_ack"):
        post_queue_comment(f"Vision restart ack #{dispatch_id}: `{mission['thread']}`, "
                           f"receipt {number}{ack_timing}.")
    # G13: the typed text is the lane's registered prompt, byte for byte. It is
    # handed to the child as a file so a newline or a quote in a prompt cannot
    # be rewritten by a shell, and so the evidence holds the exact bytes the
    # verdict's prompt_sha256 names.
    text_file = None
    if mission.get("text"):
        text_file = output / "prompt.txt"
        text_file.write_bytes(str(mission["text"]).encode("utf-8"))
        audit.append("decision", step_id="prompt-delivered",
                     prompt_file=mission.get("prompt_file"),
                     prompt_sha256=mission.get("prompt_sha256"),
                     bytes=len(text_file.read_bytes()))
    state = "verified running"
    windows = []
    before = {}
    foreground = None
    prior = None
    uncertain = None
    try:
        freebuff = FreeBuffWindow()
        if mission.get("standing"):
            foreground = freebuff.api.foreground()
            if not foreground:
                raise RuntimeError("the original foreground window could not be identified")
            prior = (freebuff.pid(foreground), freebuff.api.title_of(foreground))
        mark("window")
        windows = [("freebuff", freebuff)]
        windows.extend((f"bystander-{index}", Bystander(title, freebuff))
                       for index, title in enumerate(bystanders, start=1))
        before = capture_set(output, "before", windows, audit)
        mark("capture-before")
        phases = mission.get("phases", ("prepare", "send") if mission.get("resume_inside") else PHASES)
        t5_before = False
        if mission.get("standing") and not mission.get("skip_t5") and mission["thread"] != THREAD:
            # Never a gate: this dispatch does not touch that lane, and the
            # before/after pixel comparison still records whether it moved.
            t5_before = observe_bystander(output, audit, "before")
        launch = mission.get("launch") or {}
        launch_env = ({"HARNESS_LAUNCH_PROJECT": str(launch.get("project") or ""),
                       "HARNESS_LAUNCH_TITLE": str(launch.get("title") or ""),
                       "HARNESS_LAUNCH_THREAD": str(launch.get("thread_uuid") or ""),
                       "HARNESS_LAUNCH_MODEL": str(launch.get("model") or "")}
                      if launch else None)
        if not run_phases(output, mission["thread"], audit, phases, standing=mission.get("standing", False),
                          timeout=mission.get("phase_timeout"), text_file=text_file,
                          env=launch_env, prompt_sha256=mission.get("prompt_sha256")):
            fallback = mission.get("fallback")
            if not fallback:
                # The child proved the session's identity and then found its turn
                # already running, so no input was sent: that is a standup, not a park.
                state = "verified running: the session was already in a turn; no input sent"
                audit.append("verification", step_id="already-running", target=mission["thread"],
                             passed=True)
            else:
                folder = output / "disk-fallback"
                folder.mkdir()
                if not run_phases(folder, fallback, audit):
                    raise RuntimeError("both authorized sessions are already running")
        if bystander_needs_pair(t5_before):
            paired = observe_bystander(output, audit, "after")
            audit.append("verification", step_id="t5-pair", target=THREAD, passed=paired)
        mark("phases")
    except LaneTurnBoundary as error:
        # A delivery window that closed inside the lane's turn: the duty stays
        # owed to the lane. Deferred, never parked, so no runner execution is
        # armed for work the lane will take at its next stop.
        state = f"deferred: {error}"
        audit.append("verification", step_id="lane-turn-boundary", target=mission["thread"],
                     state=str(error)[:200])
    except Deferred as error:
        # Not a park: the restart arrived while its lane was still in a turn and
        # the app said the text would be queued behind it. The watch retries on
        # the next still tick, so the cycle lands when the lane is released.
        state = f"deferred: {error}"
    except UncertainDriverExit as error:
        uncertain = error
        state = f"parked: {error}"
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        if "ui-unreadable" in str(error).casefold():
            # Queue item 3: a surface the gate could not verify is a terminal
            # named fault. It is not a park (which arms the runner) and not a
            # boundary (which retries); the duty is held by name until the
            # surface changes. Measured 2026-11-30: every retry of the old
            # deliver window re-reached clear-foreign-composer for 780 s.
            state = str(error)
            audit.append("verification", step_id="ui-unreadable",
                         target=mission["thread"], state=state[:300])
        else:
            state = f"parked: {error}"
    finally:
        if (not uncertain and prior and freebuff.api.foreground() == freebuff.handle
                and foreground != freebuff.handle):
            try:
                pid, title = prior
                if (freebuff.pid(foreground) != pid or freebuff.api.title_of(foreground) != title
                        or not Dispatch.emit_local_input(activate_exact, foreground, freebuff.api.foreground)
                        or freebuff.api.foreground() != foreground):
                    raise RuntimeError("the exact original foreground could not be restored")
                audit.append("verification", step_id="foreground-restored", hwnd=foreground, pid=pid)
            except (OSError, RuntimeError) as error:
                audit.append("escalation", step_id="foreground-restore", reason=str(error))
                if state == "verified running":
                    state = f"parked after verified send: {error}"
        if windows:
            try:
                after = capture_set(output, "after", windows, audit)
                mark("capture-after")
                for label in before.keys() & after.keys():
                    if label != "freebuff":
                        audit.append("verification", step_id="bystander-comparison",
                                     target=label, same_pixels=same_pixels(
                                         output / f"before-{label}.png", output / f"after-{label}.png"))
            except (OSError, RuntimeError) as error:
                audit.append("escalation", step_id="after", reason=str(error))
        if (output / "foreign-staged-send-only.json").is_file() and state == "verified running":
            state = "verified running (send-only; foreign staged draft preserved)"
        audit.append("verification", step_id="result", state=state,
                     **({k: mission[k] for k in ("prompt_sha256", "prompt_file")
                         if mission.get(k)}))
        note = ""
        try:
            links = publish(output, number)
        except (RuntimeError, OSError) as error:
            # An evidence-upload failure must never silence the verdict.
            audit.append("escalation", step_id="publish", reason=str(error))
            links = []
            note = f" Evidence upload failed: {error}"
        completed_at = _utc_iso_now()
        latency_note = _pickup_latency_note(filed_at, claimed_at, completed_at)
        label = (mission.get("launch") or {}).get("project") or mission["thread"]
        if mission.get("launch"):
            prefix = f"Vision launch result #{dispatch_id} / `{label}`: {state}."
        elif mission.get("skip_pre_ack"):
            prefix = f"Vision standing restart log (Rule 7183684276) / `{label}`: {state}."
        else:
            prefix = f"Vision restart result #{dispatch_id} / `{label}`: {state}."
        post_queue_comment(
            f"{prefix} Evidence: "
            + " ".join(f"[{index}]({url})" for index, url in enumerate(links, start=1)) + note + latency_note)
    print(state)
    if outcome is not None:
        outcome["state"] = state
    if uncertain:
        raise uncertain
    if state.startswith("ui-unreadable"):
        return 76
    if state.startswith("deferred"):
        return 75
    return int(not state.startswith("verified running"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--since", help="UTC GitHub comment timestamp to watch from")
    source.add_argument("--oversight-demo", action="store_true", help="execute comment 7091945084 once")
    source.add_argument("--reconcile-demo", action="store_true", help="verify recorded evidence with no desktop input")
    source.add_argument("--resume-before-input", action="store_true",
                        help="resume the one-shot demo after a verified pre-input refusal")
    source.add_argument("--resume-selection-cure", action="store_true",
                        help="resume the one-shot demo after the recorded selection refusal")
    source.add_argument("--resume-highlight-cure", action="store_true",
                        help="resume after the recorded inside-view refusal")
    source.add_argument("--resume-cache-cure", action="store_true",
                        help="resume after the recorded recent-cache refusal")
    source.add_argument("--resume-placeholder-cure", action="store_true",
                        help="resume after the plain empty composer was not classified")
    source.add_argument("--resume-keyboard-cure", action="store_true",
                        help="resume after the scoped composer rejected character input")
    parser.add_argument("--wait", type=int, default=120)
    parser.add_argument("--bystander-title", action="append", default=[])
    args = parser.parse_args()
    if args.reconcile_demo:
        return reconcile_demo(args.state / f"{DEMO_COMMENT}-keyboard-cure")
    args.state.mkdir(parents=True, exist_ok=True)
    if (args.oversight_demo or args.resume_before_input or args.resume_selection_cure
            or args.resume_highlight_cure or args.resume_cache_cure or args.resume_placeholder_cure
            or args.resume_keyboard_cure):
        mission, digest = one_shot_dispatch()
        execution = args.state / str(DEMO_COMMENT)
        if (args.resume_highlight_cure or args.resume_cache_cure or args.resume_placeholder_cure
                or args.resume_keyboard_cure):
            if args.resume_keyboard_cure:
                previous_stage, current_stage = "placeholder-cure", "keyboard-cure"
                reason = "read-exact-draft-retry: exact OCR label"
            elif args.resume_placeholder_cure:
                previous_stage, current_stage = "cache-cure", "placeholder-cure"
                reason = "composer-route: Jev choice 'stop' confidence was 0.63"
            elif args.resume_cache_cure:
                previous_stage, current_stage = "highlight-cure", "cache-cure"
                reason = "Lane 1 UUID absent from recent FreeBuff local state"
            else:
                previous_stage, current_stage = "selection-cure", "highlight-cure"
                reason = "verify-lane1: Jev target confidence was 0.34"
            previous = args.state / f"{DEMO_COMMENT}-{previous_stage}"
            prepared = previous / "prepare" / "driver.jsonl"
            if ((previous / "send").exists() or not prepared.is_file()
                    or not AuditLog(prepared).verify().ok
                    or reason not in prepared.read_text(encoding="utf-8")):
                parser.error("no verified inside-view refusal to resume")
            actions = [record["step_id"] for line in prepared.read_text(encoding="utf-8").splitlines()
                       if (record := json.loads(line))["kind"] == "action"]
            expected = ["focus-verified-composer", "type-continuation"] if args.resume_keyboard_cure else []
            if actions != expected:
                parser.error("unexpected actions in the previous attempt")
            execution = args.state / f"{DEMO_COMMENT}-{current_stage}"
            try:
                execution.mkdir()
            except FileExistsError:
                parser.error("this highlight cure was already claimed")
            mission["resume_inside"] = True
            return execute(execution, f"{DEMO_COMMENT}-{current_stage}", mission, digest,
                           args.bystander_title)
        if args.resume_selection_cure:
            previous = args.state / f"{DEMO_COMMENT}-pre-input-retry"
            traces = sorted(previous.glob("**/driver.jsonl"))
            runner_trace = previous / "runner.jsonl"
            if (not runner_trace.is_file() or not AuditLog(runner_trace).verify().ok
                    or {trace.parent.name for trace in traces} != {"search", "query", "select"}
                    or any(not AuditLog(trace).verify().ok for trace in traces)
                    or any(json.loads(line)["kind"] == "action" for trace in traces
                           if trace.parent.name == "select"
                           for line in trace.read_text(encoding="utf-8").splitlines())
                    or "verify-existing-search-result: Jev target confidence was 0.88"
                    not in runner_trace.read_text(encoding="utf-8")):
                parser.error("no verified selection refusal to resume")
            execution = args.state / f"{DEMO_COMMENT}-selection-cure"
            try:
                execution.mkdir()
            except FileExistsError:
                parser.error("this selection cure was already claimed")
            return execute(execution, f"{DEMO_COMMENT}-selection-cure", mission, digest, args.bystander_title)
        if args.resume_before_input:
            traces = sorted(execution.glob("**/driver.jsonl"))
            if (len(traces) != 1 or traces[0].parent.name != "search"
                    or not AuditLog(traces[0]).verify().ok
                    or any(json.loads(line)["kind"] == "action"
                           for line in traces[0].read_text(encoding="utf-8").splitlines())):
                parser.error("no verified pre-input refusal to resume")
            execution = args.state / f"{DEMO_COMMENT}-pre-input-retry"
            try:
                execution.mkdir()
            except FileExistsError:
                parser.error("the bounded pre-input retry was already claimed")
            return execute(execution, f"{DEMO_COMMENT}-retry", mission, digest, args.bystander_title)
        try:
            (args.state / f"blob-{digest}").mkdir()
            execution.mkdir()
        except FileExistsError:
            parser.error("this oversight demo was already claimed")
        return execute(execution, DEMO_COMMENT, mission, digest, args.bystander_title)
    deadline = time.monotonic() + args.wait
    seen = set()
    while True:
        for comment in recent_queue_comments(args.since):
            number = comment["id"]
            execution = args.state / str(number)
            if number in seen or execution.exists():
                continue
            seen.add(number)
            try:
                result = approved(comment, datetime.now(timezone.utc))
            except (RuntimeError, KeyError, ValueError, TypeError) as error:
                post_queue_comment(f"T8 refused #{number}: {error}")
                continue
            if result is None:
                continue
            mission, digest = result
            try:
                (args.state / f"blob-{digest}").mkdir()
                execution.mkdir()
            except FileExistsError:
                continue
            return execute(execution, number, mission, digest, args.bystander_title)
        if time.monotonic() >= deadline:
            print("No approved dispatch in the watch window.")
            return 0
        time.sleep(min(12, max(0, deadline - time.monotonic())))


if __name__ == "__main__":
    raise SystemExit(main())
