"""Run the operator-approved FreeBuff Lane 1 dispatch with Harness vision."""

import argparse
import base64
import ctypes
import hashlib
import io
from typing import cast
import json
import os
import re
import time
import traceback
from difflib import SequenceMatcher
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path

from driver_core import osal, transport
from driver_core.actions import MUTATING, Action, Vocabulary
from driver_core.audit import AuditLog
from driver_core.config import Settings
from driver_core.driver import Driver
from driver_core.executor import Consent
from driver_core.jev_client import SYSTEM_ONE_URL
from driver_core.observation import GUI, Target

from .lane_manifest import (
    CONTINUATION as CONTINUATION,
    LANE_BY_KEY, LANE_BY_THREAD, LaneIdentityError, lane_for_uuid,
    registry_may_stand,
    burn_sessions as _burn_sessions, lane_markers as _lane_markers,
    pinned_uuids as _pinned_uuids, project_of as _project_of,
    session_titles as _session_titles, sessions as _sessions,
)
from .windows_freebuff_capture import TITLE, FreeBuffWindow
from .windows_focus import activate_exact
from .windows_notepad_window import WindowsWindowScreen

# Read from the manifest row, never restated (A7): this string had gone stale
# naming the retired 315608d2, and any literal here is a second copy of the
# lane's identity that no round-trip test can keep true.
GOAL = ("Restart the existing Harness Lane 1 local FreeBuff session "
        f"({LANE_BY_KEY['lane-1'].thread}) once in place.")
LANE = "Lane 1 navigation row directly below the Harness project heading"
FOCUS = Action("focus_freebuff", MUTATING, "focus_freebuff", ("title",),
               "Bring the existing FreeBuff window forward.", "gui")
CLICK = Action("click_freebuff", MUTATING, "click_freebuff", ("control", "point", "size"),
               "Click the vision-verified FreeBuff control.", "gui")
TYPE = Action("type_freebuff", MUTATING, "type_freebuff", ("text",),
              "Type the exact approved continuation into the empty verified composer.", "gui")
#: How a send submits. ``arrow`` clicks the composer's own send control;
#: ``return-key`` presses Return on the composer's keyboard channel, the only
#: submit available when that control cannot be read (measured 2026-12-01: the
#: live 1920x1140 window paints warm=0 in every control region, so each delivery
#: on it is arrow-free). The mode is a declared parameter, never instance state:
#: the send runs in its own child process and does not inherit the preflight's
#: flag, and a key the action does not declare is refused by
#: ``Action.check_params`` before the executor runs at all - which is exactly how
#: the arrow-free submit died ("undeclared parameter(s) ['submit']").
SEND_SUBMIT_MODES = ("arrow", "return-key")
SEND = Action("send_freebuff", MUTATING, "send_freebuff",
              ("thread", "text", "control", "point", "size", "submit"),
              "Send the exact authorized draft in the verified session once.", "gui")
QUERY = Action("query_freebuff", MUTATING, "query_freebuff", ("thread", "text", "control"),
               "Search FreeBuff for the exact existing session title.", "gui")
SCROLL = Action("scroll_freebuff", MUTATING, "scroll_freebuff", ("point", "size", "delta"),
                "Scroll visible SCM content without focusing its composer.", "gui")
# A1 (owner ruling 2026-11-26, #684 c.7208601549): a composer holding
# unrecognizable machine text is not an owner draft, so it is dismissed and the
# approved continuation is typed after it. The action carries the control it
# dismisses so the executor can refuse a request aimed anywhere else.
CLEAR = Action("clear_freebuff_composer", MUTATING, "clear_freebuff_composer",
               ("control",),
               "Dismiss composer text that is not the owner's draft, after that "
               "text is relayed verbatim on the live dispatch queue.", "gui")
VOCABULARY = Vocabulary("windows-freebuff-dispatch", "1.3.0",
                        [FOCUS, CLICK, TYPE, SEND, QUERY, SCROLL, CLEAR])
# The lane identities below are the manifest's rows, not copies of them: the
# watch imports the same module, so a row corrected once is corrected on every
# surface that resolves a lane (#960 ask 2). The constant names are the ones the
# rest of this file has always used, so nothing downstream changes.
THREAD = LANE_BY_KEY["lane-1"].thread
DISK_THREAD = LANE_BY_KEY["disk-audit"].thread
SCM_THREAD = LANE_BY_KEY["scm-lane-a"].thread
VISION_THREAD = LANE_BY_KEY["vision-driver"].thread
# The Commission's own session, settled provider-side on 2026-12-02 (console
# census, #295 c.7357126120). 2ae32937 resolves to SCMessenger's session, so the
# two rows never share an entry.
COMMISSION_THREAD = LANE_BY_KEY["driver-manager-unification"].thread
# Full session UUIDs derived by read-only FreeBuff storage lookup (7118494622).
PINNED_UUIDS = _pinned_uuids()


def lookup_local_session_uuid(short_id, *, appdata=None):
    """Read-only lookup of a full session UUID from local FreeBuff Partitions stores."""
    short = str(short_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", short):
        return None
    root = Path(appdata) if appdata is not None else Path(os.environ.get("APPDATA", "")) / "Freebuff" / "Partitions"
    if not root.is_dir():
        return None
    pattern = re.compile(rf"\b({short}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}})\b", re.I)
    # The IndexedDB *blob* store is where the app keeps the session records it
    # renders: measured 2026-11-30, ids that read as absent from the leveldb
    # pages are present 456 and 487 times in
    # ``IndexedDB/*.indexeddb.blob/1/00/*`` (2ae32937 and f90f01e9 both
    # re-derived to their pinned UUIDs). Reading only ``.log``/``.ldb`` made two
    # live lanes look unreachable and filed a named failure against them, so
    # both shapes are read and any file may carry a session record.
    for store, suffixes in (("*/Local Storage/leveldb", (".log", ".ldb")),
                            ("*/IndexedDB/https_freebuff.com_0.indexeddb.leveldb", (".log", ".ldb")),
                            ("*/IndexedDB/*.blob", None)):
        for directory in sorted(root.glob(store)):
            paths = []
            try:
                for entry in sorted(directory.iterdir()):
                    if entry.is_dir():
                        # Blob records nest three levels (…blob/1/00/<n>), so
                        # the blob store is walked whole.
                        try:
                            paths.extend(sorted(entry.rglob("*")))
                        except OSError:
                            continue
                    else:
                        paths.append(entry)
            except OSError:
                continue
            for path in paths:
                if not path.is_file() or (suffixes and path.suffix not in suffixes):
                    continue
                try:
                    if path.stat().st_size > 64 * 1024 * 1024:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                match = pattern.search(data.decode("utf-8", errors="ignore"))
                if match:
                    return match.group(1).lower()
    return None
def registry_identity(thread, *, live=""):
    """A4: ``(uuid, reason)`` from the registry, or ``("", refusal)``.

    The registry entry is read here and judged by the manifest's one rule; an
    entry that contradicts the canon row is refused with the reason the audit
    carries. Nothing is invented for a lane with no entry.
    """
    recorded = recorded_session_uuid(thread)
    if not recorded:
        return "", "registry-fallback: no session of record is filed for this lane"
    may_stand, reason = registry_may_stand(thread, recorded, live=live)
    return (recorded if may_stand else ""), reason


def session_registry_path():
    """Where this host records each lane's current session of record.

    The watch resolves the same file from its pinned runtime home; a dispatch
    runs from the driver checkout, where ``runtime_root().parent`` is the
    repository's parent directory - the registry then read as absent (measured
    2026-12-01: ``C:/Users/SCM/Documents/GitHub/session-registry.json``). The
    installed home is stable from both, and the environment override is kept so
    a test or a second install can address its own registry.
    """
    override = os.environ.get("HARNESS_SESSION_REGISTRY", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".harness" / "driver-watch" / "session-registry.json"


def recorded_session_uuid(lane):
    """The lane's session of record, from the registry and its append-only history."""
    path = session_registry_path()
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        registry = {}
    entry = registry.get(str(lane)) if isinstance(registry, dict) else None
    if isinstance(entry, dict) and entry.get("uuid"):
        return str(entry["uuid"]).lower()
    try:
        lines = path.with_suffix(".jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (isinstance(record, dict) and record.get("lane") == str(lane)
                and record.get("uuid")):
            return str(record["uuid"]).lower()
    return ""


def record_session_uuid(lane, session_uuid, *, source):
    """Record the session this dispatch proved, for the next claim to resolve.

    A lane whose local store carries no record yet could never be bound - Lane 2
    ``9ecc3453`` held with "no session of record" while it was open and running
    (measured 2026-11-30 08:16Z). The dispatch is the only component that can
    prove a session from the app itself, so its proof becomes the registry entry
    the watch reads at the next claim.
    """
    uuid = str(session_uuid or "").strip().lower()
    if not uuid:
        return None
    path = session_registry_path()
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        registry = {}
    if not isinstance(registry, dict):
        registry = {}
    entry = {"lane": str(lane), "uuid": uuid, "source": source,
             "dispatch": None,
             "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    registry[str(lane)] = entry
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        with open(path.with_suffix(".jsonl"), "a", encoding="utf-8") as history:
            history.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        return None
    return entry


# The burn-down lanes are the manifest's ``burn`` rows; the label each carries is
# the name the dispatch and its receipts use.
BURN_SESSIONS = _burn_sessions()
# Some lanes were created with a friendly name that the app never adopted: it
# titled the session itself and there is no rename control, so a census can
# never find the lane by the name the dispatch uses (measured 2026-11-27: Lane 2
# `9ecc3453` is the row "Carrier Census Verifica-" under the Harness heading,
# and every pick refused it as absent). The title below is the app's, read from
# the live sidebar; the label stays the name the dispatch and the receipts use.
SESSION_TITLES = _session_titles()
# What a lane's own transcript must contain for the app to identify it when its
# row name cannot (BigEnergyCo has five sessions that all open with its name).
LANE_MARKERS = _lane_markers()
DISK_POINTER = ("Run D-007 from Treystu/slow-lane-ledger. Read "
                "DISK-AUDIT-MISSION-V3-2026-11-22.md in oversight/disk-audit-2026-11-19.")
# The label a dispatch and its receipts use, per lane, all from the manifest.
SESSIONS = _sessions()
# A title is not an identity: the app keeps a CLOUD and a LOCAL "Lane 1", and a
# local session and a same-named chat can both sit in one sidebar. Every row is
# therefore bound to the project heading printed above it; a row whose heading
# is not in the same frame is refused rather than guessed.
PROJECT_OF = _project_of()
PROJECT_HEADINGS = ("GitHub", "harness CLOUD", "Harness", "SCMessenger",
                    "SCMessenger CLOUD",
                    "DriverUnificationVerification",
                    "Kalshi-Trader", "BigEnergyCo CLOUD", "BigEnergyCo",
                    "Agensi Skills Local", "agensi-skills", "civicscope(cloud)")
COMPOSER = (630, 918, 1550, 1110)
# The editor's own text band only: the toolbar below it carries labels
# (Build/Plan/Mission/Skills) that are not a draft.
COMPOSER_TEXT = (650, 930, 1520, 1050)
# An empty composer's own placeholder, as this app has worded it. The current one
# normalizes to thirty unbroken letters, which is exactly the shape the
# machine-text rule treats as a platform label - so an empty composer was being
# relayed and "cleared" as if it held a robot's text (measured 2026-11-27,
# dyn-7228544294: "composer-route: the machine text survived the clear
# ('typeamessagesentbeforethequeue')"). The placeholder list is therefore part of
# the route, not a guess: text that matches one of these is an empty composer.
COMPOSER_PLACEHOLDERS = (
    "Ask Freebuff... Use / for commands, @ for files",
    "Type a message — sent before the queue",
    "Type a message - sent before the queue",
    "Type a message",
)
LANE_NAV = (80, 590, 390, 750)
SEND_CONTROL = (1480, 1043, 1535, 1100)
# -- Surface integrity (queue item 3, #295) -------------------------------
# Measured 2026-11-30 on the two captured mid-turn surfaces (runner attempts
# ...T005412Z and ...T010042Z, both 1800x1131): the running turn paints 1231
# warm pixels in this region; an idle send arrow paints 219. The old rule
# counted 120, so an idle arrow read as a running turn - every "the lane is
# always mid-turn" reading in this campaign was that arrow. A stop square fills
# the control; an arrow is a thin glyph inside a small button.
SURFACE_CONTROL_REGION = (1080, 1010, 1240, 1090)
SURFACE_RUNNING_WARM = 600
SURFACE_ARROW_MIN_WARM = 60
#: The composer card's own right edge. Measured 2026-11-30: the card border is
#: at 1251 and the in-app browser pane starts at ~1290; the pane divider scored
#: 26.7 while the composer edge detector found no dominant edge at all, so the
#: band was never clipped and the pane's login card read as composer text
#: ("Log in with Bitbucket Cloud", "Protected by reCAPTCHA"). This cap is the
#: second half of that cure: even an unread column edge cannot reach the pane.
COMPOSER_CARD_RIGHT = 1265
#: The composer's own text row, measured on both captures: blank when the
#: composer is empty (955-1025), while the transcript above and the toolbar
#: below carry text.
SURFACE_COMPOSER_ROW = (640, 950, 1265, 1035)
#: Text only the adjacent pane carries. Seeing any of it inside the composer
#: band proves the band crossed the column edge, so the read is refused as a
#: wrong read instead of being reported as foreign composer text.
PANE_BLEED_MARKERS = ("bitbucket", "logingithub", "loggingin", "recaptcha",
                      "saasagreement", "privacy policy")
#: Copy that only the client's own Sponsored card carries (R1, #295
#: c.7265897201). The owner identified "Log in with Bitbl Skills..." as an ad
#: rendered directly above the composer: a read that captures it is a MISREAD
#: of the ad surface, not a foreign draft in the input, and select-all+delete
#: can never clear it. Rotating copy means no marker list can enumerate the
#: ads - which is why the cure is the anchored read - so this list only names
#: the class when a contaminated sample still reaches the classifier.
#: "promoted" left this list 2026-11-30 (R19): the re-pin run's decisive read
#: (dyn-7287174198) was the lane's own status prose - "...keep the readines
#: on the promoted state" - and the single word filed the delivery as an ad.
#: The card's measured copy carries bitbl/sponsored; "promoted" is ordinary
#: prose in this fleet's work product and is not ad evidence.
AD_SURFACE_MARKERS = ("bitbl", "sponsored", "advertisement")
#: The input band is derived from an anchor the app itself draws - its prompt
#: line, or failing that its control row - and never grows above that anchor:
#: the Sponsored card sits directly above the composer, so an upward-growing
#: band re-admits the ad copy this read exists to exclude.
INPUT_BAND_PAD = (12, 6, 12, 24)
INPUT_BAND_GROW_RIGHT = 420
#: A control-row anchor puts the input band this far above the control's top.
#: Measured on the live 2026-11-30 window (pin 0d89c20c, 1800x1131): transcript
#: tail at y=868-881, toolbar labels ("Mission Skills") at 1020-1030, model chip
#: at 1064-1078. A band that ran down to the chip read the toolbar's own
#: "Skills" as composer text, so an idle composer would have refused as
#: occupied; a band above the transcript reads the sent prompt instead. The
#: fallback band is therefore 900-1010: the input's text row only.
INPUT_ROW_HEIGHT = 110
INPUT_ROW_GAP = 54
#: Text the app itself prints while a turn runs.
RUNNING_TEXT_MARKERS = ("stopmission", "workingfor")
UI_PROBE_BUDGET_SECONDS = 20.0
#: How long a deliver window may wait for the lane's own boundary to arrive.
#: Measured 2026-11-30 (R2, #844 c.7267614626): `deliver_when_free` clamped the
#: claim's 780-900 s window to the 20 s probe budget, so its one channel for
#: reaching a turn boundary made a single 3 s read and refused (every attempt:
#: ``probes: 1``, ``budget_seconds: 20.0``, ``warm: 1231``). A duty then held
#: forever, because a hold is skipped by every later claim scan. The window is
#: the boundary wait; the probe budget stays the stability budget for a surface
#: that is already readable.
DELIVER_BOUNDARY_SECONDS = 300.0
# A draft this channel typed names its duty; OCR of a scrolled multi-line draft
# drops words, but the marker survives.
UI_PROBE_INTERVAL_SECONDS = 0.5
UI_MIN_STABLE_READS = 2
QUEUE_PLACEHOLDER = "Type a message — added to the queue"
QUEUE_REGION = (644, 947, 1250, 1020)
SIDEBAR = (88, 225, 390, 1060)
# The app's new-chat page, i.e. its own statement that the session is gone.
# Measured 2026-12-03 on the canary window (1800x1131) whose lane was open:
# only the greeting may stand as reload evidence. The composer's placeholder
# sits inside the prompt line band (y 971-1018 on this geometry) and is drawn
# on every healthy window before a draft is staged, so reading it declared a
# reload on a lane that was open, selected and on screen.
RELOAD_GREETING = "What can I help build?"
RELOAD_GREETING_REGION = (700, 280, 1460, 430)
# The dialog panel only covers its own rows; a taller region picks up the
# transcript behind it (measured: prose lines censused as search results).
SEARCH_RESULTS = (546, 232, 1300, 470)
SEARCH_PLACEHOLDER = (527, 168, 774, 228)
SEARCH_PLACEHOLDER_TAIL = (626, 180, 700, 216)
# The open session's own title, top-left of the transcript pane: measured
# 2026-11-27 on dyn-7227296013's after capture (1800x1131), where the strip reads
# "Code | Chat | Lane 1". This is the app stating which session is open, which
# is a stronger identity than a selection band the theme may not paint.
OPEN_TAB_REGION = (350, 6, 900, 42)
SEARCH_CLOSE = (1257, 185, 1278, 207)
COUNTS = (6, 16, 26, 36, 46)


# A3 (2026-11-27, #684 c.7219862556): the standing watch parked Lane 1 on
# 'sidebar-top-10-after: capture exceeded 5s on 2 attempts (last 5.321s)'. A
# capture is a snapshot, so a frame that lands just past the last budget is a
# slow render, not a lost identity - the third attempt runs under a budget wide
# enough to absorb the measured case, and only then does the run escalate.
CAPTURE_BUDGETS = (2.0, 5.0, 10.0)
_COMPOSER_SIZE = (COMPOSER[2] - COMPOSER[0], COMPOSER[3] - COMPOSER[1])


def _crop_rgb_bytes(crop):
    if crop is None:
        return b"", None
    if isinstance(crop, (bytes, bytearray, memoryview)):
        return bytes(crop), None
    return crop.tobytes(), getattr(crop, "size", None)


def composer_unchanged(before_crop, after_crop, *, size=_COMPOSER_SIZE,
                       diff_threshold=12):
    """Compare COMPOSER crops while tolerating only Electron's 1x25px blinking caret.

    Measured 2026-11-25 across dyn-7149910847, dyn-7153590244, and dyn-7153647643
    (#684 7153690483): glyphs in 'continue in full' span 16px vertically while the
    focused insertion caret spans 1px x 25px (lit_pixels=25, density=1.00, well
    above the toolbar). Raw .tobytes() equality trips whenever the caret blinks
    between captures. Only a 1-2px wide, 21-30px tall solid vertical bar inside the
    text editor interior is tolerated; any glyph, punctuation, suggestion, banner,
    or toolbar change returns False.
    """
    before_bytes, b_size = _crop_rgb_bytes(before_crop)
    after_bytes, a_size = _crop_rgb_bytes(after_crop)
    if before_bytes == after_bytes:
        return True
    width, height = b_size or a_size or size
    expected_len = width * height * 3
    if len(before_bytes) != expected_len or len(after_bytes) != expected_len:
        return False
    row_bytes = width * 3
    min_x, max_x = width, -1
    min_y, max_y = height, -1
    lit_pixels = 0
    inner_right = width - 30
    inner_bottom = min(height, 115)
    for y in range(height):
        row_start = y * row_bytes
        row_end = row_start + row_bytes
        if before_bytes[row_start:row_end] == after_bytes[row_start:row_end]:
            continue
        if y < 15 or y >= inner_bottom:
            return False
        for x in range(width):
            off = row_start + x * 3
            if (abs(before_bytes[off] - after_bytes[off]) > diff_threshold
                    or abs(before_bytes[off + 1] - after_bytes[off + 1]) > diff_threshold
                    or abs(before_bytes[off + 2] - after_bytes[off + 2]) > diff_threshold):
                if x < 10 or x >= inner_right:
                    return False
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
                lit_pixels += 1
    if max_x < min_x or max_y < min_y:
        return True
    box_w = max_x - min_x + 1
    box_h = max_y - min_y + 1
    if not (1 <= box_w <= 2 and 21 <= box_h <= 30):
        return False
    return lit_pixels >= int(box_w * box_h * 0.85)


# R10: the New-project dialog as exact OCR anchors. Each entry is the control's
# printed label and the region it must appear in; a missing anchor is a refusal,
# never a guessed click. The register closes this adapter on Stage 3 evidence.
PROJECT_DIALOG = {
    "new": ("New project", (60, 60, 340, 200)),
    "name": ("Project name", (480, 280, 1520, 760)),
    "create": ("Create project", (480, 620, 1520, 1120)),
}
JSON_ACT = 0


NARROW_FLAG = "narrow-walk.flag"


def narrowing_enabled(appdata=None):
    """Is the narrowed walk switched on for this machine?

    The narrowed path is being proven against the live panel one claim at a
    time, so it is opt-in rather than default: the flag is a local file beside
    the run receipts, it is visible in the evidence, and removing it puts the
    exhaustive walk back without a code change. A narrowed path that is not yet
    proven must never be the one the watch uses by default.
    """
    root = Path(appdata or os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner"
    return (root / NARROW_FLAG).is_file()


def project_anchor(surface, step, frame, key):
    """Locate one dialog control by its exact label, or refuse by name."""
    label, region = PROJECT_DIALOG[key]
    try:
        return surface.locate_exact_text(step, frame, label, region), region
    except RuntimeError:
        raise RuntimeError(
            f"project-creation adapter: the {key} control {label!r} was not visible; "
            "not clicking a guess") from None


PROJECT_NAME_FIELD = (648, 545, 1160, 605)


def project_name_reads(reading, name):
    """Does the field hold this name, allowing the slips the OCR engine makes?

    Measured 2026-11-24 on the launch cold run: the field held
    'robby-battery-helper' and the reader returned 'robby-battery-helped'. The
    adapter had also been reading a region wider than the field, so it compared
    the whole dialog and the surrounding chat against the name. The read is now
    the field's own box, and one misread glyph is tolerated the way every other
    exact read in this driver tolerates it; a different name is still refused.
    """
    got = "".join(str(reading).casefold().split())
    want = "".join(str(name).casefold().split())
    if not want or not got:
        return False
    return got == want or SequenceMatcher(None, want, got).ratio() >= 0.9


def project_dialog_anchors(surface, key, *, attempts=6, delay=0.7):
    """Read the opened dialog until its controls exist, or refuse by name.

    Measured 2026-11-24 on the launch cold run: the adapter captured once, one
    second after clicking New project, and refused with "the name control 'Project
    name' was not visible" while the dialog was still animating in. The same frame
    one settle later resolves every anchor, so a single fixed sleep is the defect,
    not the dialog. The read is retried inside a bounded window and the measured
    Create button (y 698 in the live dialog) is inside its region.
    """
    last = None
    for attempt in range(1, attempts + 1):
        frame = surface.frame(f"project-dialog-open-{attempt}")
        try:
            name_point, name_region = project_anchor(surface, f"project-name-ocr-{attempt}",
                                                     frame, "name")
            create_point, create_region = project_anchor(
                surface, f"project-create-ocr-{attempt}", frame, "create")
        except RuntimeError as error:
            last = error
            if attempt < attempts:
                time.sleep(delay)
            continue
        if attempt > 1:
            surface.audit.append("verification", step_id="project-dialog-settled",
                                 attempt=attempt)
        return frame, name_point, name_region, create_point, create_region
    raise last if last is not None else RuntimeError(
        "project-creation adapter: the dialog could not be read")


def create_project(surface, name):
    """R10: create a project from a dispatch and hand its session row back.

    Opens the New project dialog, names the project, creates it, and proves the
    new row exists before handing off: the returned row is the handoff, so the
    caller can target the new session. Every step is exact-OCR anchored and Jev
    confirmed, the name is read back off the field before creation, and a dialog
    that differs in any control refuses by name rather than creating something
    unnamed.
    """
    frame = surface.frame("project-before-new")
    point, region = project_anchor(surface, "project-new-ocr", frame, "new")
    surface.yes("project-new-confirm", frame, "Is the button labeled New project?",
                region=region)
    surface.act("project-new", CLICK,
                {"control": "New project", "point": point, "size": list(frame.size)})
    frame, name_point, name_region, create_point, create_region = project_dialog_anchors(
        surface, "project-dialog")
    surface.yes("project-dialog-confirm", frame,
                "Does this show a project name field and a create button?",
                region=(480, 240, 1520, 1120))
    surface.act("project-name-focus", CLICK,
                {"control": "Project name field", "point": name_point,
                 "size": list(frame.size)})
    surface.type_literal(name)
    frame = surface.frame("project-name-readback")
    reading = " ".join(surface.read_lines("project-name-read", frame, PROJECT_NAME_FIELD))
    if not project_name_reads(reading, name):
        raise RuntimeError(
            f"project-creation adapter: the name field reads {reading!r}, not {name!r}")
    surface.act("project-create", CLICK,
                {"control": "Create project", "point": create_point,
                 "size": list(frame.size)})
    frame, rows = surface.settled_roster("project-created", SIDEBAR, attempts=6)
    for row in rows:
        # Measured 2026-11-24: a created project's row reads 'B robby-battery-helper',
        # where the leading glyph is the folder icon the OCR cannot resolve. An exact
        # equality over the whole row therefore loses the project it just created; the
        # title rule this codebase already uses for session rows reads it correctly.
        if Dispatch.exact_session_title(row["text"], name):
            surface.audit.append("verification", step_id="project-created",
                                 row=row["text"], name=name)
            return row
    raise RuntimeError(
        f"project-creation adapter: no session row reads {name!r} after {create_region}")


LAUNCH_PLACEHOLDER = "Ask Freebuff... Use / for commands, @ for files"
LAUNCH_MARKER = "harness-freebuff-launch-{name}.json"


def launch_after_project(surface, row, name, mission, carrier, *, observation=25):
    """Launch one session carrying a mission of record, or refuse by name.

    Composed from the pieces that are already proven: the caller hands the row of
    the project it owns, the composer is typed into only after its own empty
    placeholder is read by exact OCR, the carrier line is read back off the field
    before anything is sent, and the send is one click on the arrow whose outline
    is measured in the same frame. A one-send marker keyed by the project name
    bounds the launch even though a brand-new chat has no session UUID yet.

    Split from the creation step so an interrupted launch resumes on the project it
    already created instead of making a second one.
    """
    time.sleep(1.5)
    frame = surface.settle_view("launch-after-create")
    try:
        point = surface.locate_exact_text("launch-composer-empty", frame, LAUNCH_PLACEHOLDER,
                                          (640, 925, 1540, 1060))
    except RuntimeError:
        # The new project may open its chat only when its row is opened.
        surface.act("launch-open-project", CLICK,
                    {"control": f"{name} project row",
                     "point": [int(row["x"]) + 20, int(row["y"]) + 8],
                     "size": list(frame.size)})
        time.sleep(1.5)
        frame = surface.settle_view("launch-after-open")
        point = surface.locate_exact_text("launch-composer-empty", frame, LAUNCH_PLACEHOLDER,
                                          (640, 925, 1540, 1060))
    surface.yes("launch-composer-confirm", frame,
                "Is this an empty composer showing the Ask Freebuff placeholder?",
                region=(640, 925, 1540, 1060))
    surface.text = mission
    surface.act("launch-focus-composer", CLICK,
                {"control": f"{name} composer", "point": point, "size": list(frame.size)})
    surface.act("launch-type-mission", TYPE, {"text": mission})
    time.sleep(1.5)
    frame = surface.frame("launch-mission-typed")
    reading = surface._norm(" ".join(surface.read_lines(
        "launch-carrier-readback", frame, (640, 900, 1540, 1080))))
    if surface._norm(carrier) not in reading:
        raise RuntimeError(
            f"launch: the carrier line {carrier!r} was not read back off the composer")
    surface.audit.append("verification", step_id="launch-carrier", carrier=carrier)
    region = SEND_CONTROL
    surface.yes("launch-send-arrow", frame,
                "Does this image show a white button containing a black upward arrow?",
                region=region)
    left, top, _, _ = region
    box = frame.crop(region).convert("L").point(
        lambda level: 255 if level >= 205 else 0).getbbox()
    if box is None or not (26 <= box[2] - box[0] <= 47 and 26 <= box[3] - box[1] <= 47):
        raise RuntimeError("launch: the send arrow outline was not located")
    send_point = [left + (box[0] + box[2]) // 2, top + (box[1] + box[3]) // 2]
    marker = surface.output / LAUNCH_MARKER.format(name=name)
    if marker.exists():
        raise RuntimeError("launch: the one-send marker already exists; inspect the prior outcome")
    with marker.open("x", encoding="utf-8") as handle:
        json.dump({"project": name, "carrier": carrier, "step": "launch-send"}, handle)
    surface.act("launch-send-once", SEND,
                {"thread": name, "text": mission, "control": f"{name} Send (up arrow)",
                 "point": send_point, "size": list(frame.size),
                 "submit": "arrow"})
    for attempt in range(1, 4):
        time.sleep(observation // 3)
        current = surface.frame(f"launch-response-{attempt}")
        if surface.stop_visible(current):
            surface.audit.append("verification", step_id="launch-running", stop_cue=True,
                                 observation_seconds=observation // 3 * attempt)
            return attempt
    raise RuntimeError("launch: the mission was submitted once but no running Stop cue appeared")


def launch_project_session(surface, name, mission, carrier, *, observation=25):
    """Create the owner-ordered project, then launch one session carrying it."""
    frame, rows = surface.settled_roster("launch-roster", SIDEBAR, attempts=5)
    if any(surface._norm(candidate["text"]) == surface._norm(name) for candidate in rows):
        raise RuntimeError(
            f"launch: the roster already holds {name!r}; launching would duplicate a session")
    row = create_project(surface, name)
    surface.audit.append("verification", step_id="launch-project-created",
                         row=row["text"], name=name)
    return launch_after_project(surface, row, name, mission, carrier, observation=observation)


EXPIRED_BANNER_REGION = (630, 560, 1550, 860)
RESUME_CONTROL_REGION = (630, 590, 1550, 960)
START_CONTROL_REGION = (500, 180, 1600, 1100)
RESUMED_WITHOUT_SEND = "resumed-and-running"


def expired_with_staged_mission(banner_lines, staged_lines):
    """R7: is this composer an expired session holding a staged /mission?

    Exact OCR of both halves, never a model opinion: the banner must say the
    free session expired and the editor must hold a /mission draft. This is the
    state the restart path used to refuse outright.
    """
    banner = "".join(banner_lines).casefold().replace(" ", "")
    staged = " ".join(staged_lines).casefold().replace(" ", "")
    return "yourfreesessionhasexpired" in banner and ("/mission" in staged or "missionstart" in staged)


def resume_staged_session(surface, frame, *, attempts=6):
    """R7: click Resume mission, then Start mission, and leave the lane starting.

    The staged /mission is the owner's own work, so it is resumed rather than
    overwritten with the continuation. Each click is exact-OCR located, Jev
    confirmed, and re-read before input; a running Stop cue is the proof. The
    returned outcome tells the caller a send already happened, so the phase list
    stops instead of sending 'continue in full' over a running mission.
    """
    point = surface.locate_exact_text("resume-staged-ocr", frame, "Resume mission",
                                      RESUME_CONTROL_REGION)
    surface.yes("resume-staged-confirm", frame, "Does the button say Resume mission?",
                region=RESUME_CONTROL_REGION)
    surface.frame("resume-staged-readback")
    surface.act("resume-staged", CLICK,
                {"control": "Resume mission", "point": point, "size": list(frame.size)})
    time.sleep(2)
    frame = surface.settle_view("resume-staged-response")
    if surface.stop_visible(frame):
        surface.audit.append("verification", step_id="resume-staged-running", stop_cue=True)
        return "resumed"
    point = surface.locate_exact_text("start-staged-ocr", frame, "Start mission",
                                      START_CONTROL_REGION)
    surface.yes("start-staged-confirm", frame, "Does the button say Start mission?",
                region=START_CONTROL_REGION)
    surface.frame("start-staged-readback")
    surface.act("start-staged", CLICK,
                {"control": "Start mission", "point": point, "size": list(frame.size)})
    for attempt in range(1, attempts + 1):
        time.sleep(3)
        frame = surface.frame(f"start-staged-response-{attempt}")
        if surface.stop_visible(frame):
            surface.audit.append("verification", step_id="start-staged-running",
                                 stop_cue=True, attempts=attempt)
            return "started"
    raise RuntimeError(
        "Resume mission and Start mission were clicked but no running Stop cue appeared")


# A1 composer gate: what the composer's own text IS, before any model opinion.
# The owner's ruling of 2026-11-26 (#684 c.7208601549) followed four parked
# Lane 1 restarts in one afternoon: the composer read
# 'typeamessagesentbeforethequeue' - the platform's own control labels
# ("type a message", "sent", "before the queue") glued together by the
# renderer, with no word boundary. That is not a draft and the lane must not
# stop on it. Parking stays reserved for text that reads as a person's writing,
# and even then the text is relayed verbatim before anything touches it
# (#684 c.7125400686, bounded by the ruling).
UI_LABEL_FRAGMENTS = (
    "typeamessage", "typeyourmessage", "askfreebuff", "useforcommands",
    "forfiles", "beforethequeue", "addedtothequeue", "sendamessage",
    "searchchats",
)
MIN_RUN_TOGETHER = 18


def composer_text_verdict(reading):
    """Classify the composer's own reading: 'empty', 'machine' or 'draft'.

    'machine' is the only verdict that authorizes a clear, and it is earned
    deterministically - a platform label joined into one unbroken alphabetic run
    (the measured instance is 30 characters with no space), or a known control
    label with its spaces lost. Everything else is treated as 'draft': text that
    could be the owner's own writing is never typed over, and is relayed
    verbatim and parked for the oversight's ruling instead.
    """
    text = " ".join(str(reading or "").split())
    folded = text.casefold()
    if not folded:
        return "empty"
    squashed = "".join(folded.split())
    machine = any(fragment in squashed for fragment in UI_LABEL_FRAGMENTS)
    if not machine:
        machine = (" " not in folded and len(squashed) >= MIN_RUN_TOGETHER
                   and squashed.isalpha())
    return "machine" if machine else "draft"


def composer_empty_reading(reading):
    """Is this composer reading an EMPTY composer, placeholder included? (G6)

    The clear's own read-back cannot ask ``composer_text_verdict``: that
    function answers what the text *is* (machine label vs draft), and the
    placeholder of an empty composer is itself a machine label - which is how
    "the machine text survived the clear" fired on a composer that had in fact
    cleared (measured 2026-11-27, dyn-7228544294). Emptiness is a different
    question, answered from the placeholder list and a blank reading.

    Returns ``(empty, normalized, matched_placeholder_or_None)``.
    """
    if isinstance(reading, (list, tuple)):
        reading = " ".join(str(part) for part in reading)
    text = " ".join(str(reading or "").split())
    if not text:
        return True, "", "blank"

    def squash(value):
        return "".join(character for character in value.casefold()
                       if character.isalnum())

    squashed = squash(text)
    if not squashed:
        return True, text, "blank"
    for placeholder in COMPOSER_PLACEHOLDERS:
        key = squash(placeholder)
        # A partial reading is still the placeholder: OCR drops words and the
        # caret hides the tail. A short fragment is not evidence either way.
        if len(squashed) >= 6 and key.startswith(squashed):
            return True, text, placeholder
        if len(squashed) >= 12 and squashed in key:
            return True, text, placeholder
    return False, text, None


def squash_text(value):
    """Letters and digits only, casefolded: the OCR engine's own slip space."""
    return "".join(character for character in str(value or "").casefold()
                   if character.isalnum())


#: The frame the stored surface rectangles were measured on. It is the
#: calibration for the ratios below and the fallback when a frame carries no
#: card edge - never a gate: every read measures the frame it was given.
CALIBRATED_FRAME = (1800, 1131)

#: The widest crop the OCR engine reads. Measured 2026-12-02: 3840 px (a
#: 1920-wide band at 2x) made the engine throw and took the composer's last
#: anchor with it; 3600 px is the width the 1800-wide captures already used.
OCR_MAX_WIDTH = 3600


def composer_card_right(frame, *, min_run=200,
                       ratio_rows=(0.905, 0.915, 0.925, 0.94, 0.955)):
    """The composer card's own right edge, measured on this frame, or None.

    The card is near-white and the page behind it is not, so the control row
    carries the widest light run in the composer's lower band. Measured
    2026-12-01: the live 1920x1140 window ends that run at 1595 on every
    sampled row, while the stored rectangle's 1265 sits inside the card - a
    send target built on 1265 aims at the model chip, not the control.

    A run that reaches the frame's own edge is not a card edge (a uniform
    fixture, or a card drawn full width on the calibrated layout), so this
    returns None and the calibrated rectangle is used instead.
    """
    try:
        width, height = frame.size
        rgb = frame.convert("RGB")
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width < 1 or height < 1:
        return None
    best = 0
    for ratio in ratio_rows:
        y = max(0, min(height - 1, round(height * ratio)))
        try:
            raw = rgb.crop((0, y, width, y + 1)).tobytes()
        except (AttributeError, TypeError, ValueError):
            continue
        if not isinstance(raw, (bytes, bytearray)):
            # A stub frame (a Mock, a closed window) is not a card edge; the
            # calibrated rectangle is used instead of raising out of the read.
            return None
        run = start = 0
        for x in range(width):
            index = x * 3
            light = (raw[index] >= 238 and raw[index + 1] >= 238
                     and raw[index + 2] >= 238)
            if light:
                if run == 0:
                    start = x
                run += 1
                continue
            if run >= min_run:
                best = max(best, start + run - 1)
            run = 0
        if run >= min_run:
            best = max(best, start + run - 1)
    if best and best < width - 40:
        return best
    # The fixed rows are not the composer's alone: measured 2026-12-03 on the
    # canary frames, the adjacent browser pane's own white card won rows
    # 0.905-0.955 with runs ending at 1788 and 1678, while the composer's own
    # run ends at 1207. This stays None (a run that reaches the frame edge is
    # not a card edge, and the calibrated rectangle is then the honest read);
    # the composer keeps an anchor through ``composer_control_candidate``,
    # which needs no edge, so a hidden prompt line no longer leaves the read
    # with nothing at all (dyn-7266893401-315608d2, 17:14:36Z).
    return None


#: How much of the composer's own span must be card-white for a row to count
#: as inside the card, and how far above the control row to look. Measured
#: 2026-12-01 on all three captures: a card row reads 0.88-1.00 of the span as
#: card white, a draft row dips to 0.34 at worst (the glyphs), and a row of the
#: page above the card reads exactly 0.00 - the page is tinted, not white, the
#: same distinction the card-right detector uses.
CARD_ROW_FRACTION = 0.15
CARD_TOP_SCAN_ROWS = 400


def composer_card_top(frame, control_top, *, card_right=None,
                      fraction=CARD_ROW_FRACTION, scan=CARD_TOP_SCAN_ROWS):
    """The composer card's own top edge, measured on this frame, or None.

    The composer is a bordered card whose interior is white while the page
    behind it is tinted, so walking up from the control row through card-white
    rows ends at the card's top edge: 1920x1140 measures 937 and 963 on two
    captures, 1800x1131 measures 910 (2026-12-01).

    This is what makes a control-row read attributable. The band above the
    control row is the input's own text area only if it starts inside the card;
    a band that starts above it samples the transcript's tail, which is why a
    real draft in the composer was refused as ``control-row-unattributed`` on
    dyn-7305558847 (band top 908 against a card top of 937). A frame with no
    measurable edge - a stub frame, or a card drawn to the frame's own top -
    returns None, and the caller keeps the fixed strip and cannot attribute
    what it reads.
    """
    try:
        width, height = frame.size
        rgb = frame.convert("RGB")
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width < 1 or height < 1:
        return None
    edge = card_right if isinstance(card_right, int) else COMPOSER_CARD_RIGHT
    left = max(0, min(COMPOSER[0] + 10, width - 1))
    right = max(left + 1, min(width, edge, COMPOSER[0] + 560))
    span = right - left
    if span < 40:
        return None
    try:
        lowest = int(control_top) - 1
    except (TypeError, ValueError):
        return None
    lowest = max(0, min(height - 1, lowest))
    top = None
    for y in range(lowest, max(-1, lowest - scan), -1):
        try:
            raw = rgb.crop((left, y, right, y + 1)).tobytes()
        except (AttributeError, TypeError, ValueError):
            return None
        if not isinstance(raw, (bytes, bytearray)):
            return None
        light = 0
        for index in range(0, len(raw) - 2, 3):
            if (raw[index] >= 238 and raw[index + 1] >= 238
                    and raw[index + 2] >= 238):
                light += 1
        if light / span < fraction:
            break
        top = y
    else:
        # Card-white rows ran to the top of the scan: no page separates the
        # card from what is above it, so the edge was never measured.
        return None
    return top


def composer_card_edge(frame):
    """The card's right edge on this frame, calibrated when no edge is visible."""
    measured = composer_card_right(frame)
    return measured if measured is not None else COMPOSER_CARD_RIGHT


#: The shortest card interior, in rows, that is treated as a composer card.
#: The live card is 139 px tall (963-1102); a run of white shorter than this is
#: a toolbar, a toast or a pane, not the composer, and is not an anchor.
CARD_MIN_HEIGHT = 40
#: The shortest white run that can be the card's own width, in pixels.
CARD_MIN_WIDTH = 200
#: Rows at or below this luma carry the app's own furniture (labels, chips,
#: controls). Measured 2026-12-04 on the live 1808x1136 frame: the card's
#: placeholder is drawn light, while the "Build Plan Mission Skills" row and
#: the model chip are dark - which is what separates the input's text row from
#: the furniture beneath it.
CARD_FURNITURE_INK = 120
#: Ink blocks closer together than this many rows are one furniture row: the
#: toolbar labels and the control row sit 34 rows apart on the calibrated
#: layout, and the input's text row does not.
CARD_FURNITURE_GAP = 45
#: The top of the composer's own furniture row - the toolbar labels and the
#: control row - as a fraction of the frame's height. Measured at 0.902-0.911
#: on the 1800x1131 captures ("Mission Skills" at 1020-1030, chip at 1064-1078)
#: and 0.905 on the 1920x1140 window. 0.89 keeps the input band above that row:
#: a band that ran down to the chip read the toolbar's own "Skills" as composer
#: text (measured 2026-11-30).
CARD_FURNITURE_RATIO = 0.89
#: Padding for a card-interior band: it keeps the card's own 1 px border out of
#: the crop at every edge, and stops the read before the furniture row.
CARD_INTERIOR_PAD = (10, 6, 10, 6)


def composer_card_rect(frame, *, card_right=None, fraction=CARD_ROW_FRACTION,
                      scan=CARD_TOP_SCAN_ROWS):
    """The composer card's own interior rectangle, measured on this frame.

    The composer is a bordered card whose interior is near-white while the page
    behind it - and the client's Sponsored card drawn on that page directly
    above - is tinted. This walks that distinction in pixels, so the input has
    an anchor on a frame where no text anchor exists: an empty composer paints
    no warm control disc, and its placeholder line and model chip are exactly
    what OCR misses when the window is not the calibrated size. Every anchor
    the read owned before this one was text or warm furniture, so the surface
    the driver is most often told to deliver into - an empty composer - was the
    one surface with no anchor at all (A14: ``input-unlocated`` on the live
    probe reads, #844).

    A rectangle is returned only when both ends were measured on this frame:
    rows of card-white that run to the top of the scan are not a card the read
    can prove sits below the ad slot, so the answer is ``None`` and the caller
    refuses by name. That is the whole point of measuring here - a band inside
    a measured card cannot include the ad slot, while a stored rectangle can.
    """
    try:
        width, height = frame.size
        rgb = frame.convert("RGB")
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width < 1 or height < 1:
        return None

    # The card is searched across the whole frame. Measured 2026-12-04 on the
    # live 1808x1136 window: the composer sits at y 585-729 - mid-window, above
    # the transcript area - so a scan anchored on the frame's own bottom, or on
    # the calibrated right edge, cannot see the one card the app has drawn, and
    # every delivery on that layout refused as ``input-unlocated``.
    try:
        # A pixel counts only if each channel reaches the measured card range.
        # Pillow builds the mask and the regex scans each row in native code.
        limits = (254, 240, 238)
        lookup = [255 if value >= limit else 0 for limit in limits for value in range(256)]
        mask = rgb.point(lookup).convert("L").tobytes()
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(mask, bytes) or len(mask) != width * height:
        return None
    card_run = re.compile(rb"\xff{%d,}" % CARD_MIN_WIDTH)

    def widest_run(y):
        matches = card_run.finditer(mask[y * width:(y + 1) * width])
        largest = max(matches, key=lambda hit: hit.end() - hit.start(), default=None)
        if largest is None:
            return None
        return largest.start(), largest.end() - largest.start()

    blocks = []
    start_row = None
    runs = {}
    for y in range(height):
        run = widest_run(y)
        if run is not None:
            if start_row is None:
                start_row = y
            runs[y] = run
            continue
        if start_row is not None:
            blocks.append((start_row, y - 1))
            start_row = None
    if start_row is not None:
        blocks.append((start_row, height - 1))
    best = None
    for top, bottom in blocks:
        if top == 0 or bottom == height - 1 or bottom - top + 1 < CARD_MIN_HEIGHT:
            continue
        inset = (bottom - top) // 4
        central = (runs[y] for y in range(top + inset, bottom - inset + 1))
        bounded = (run for run in central if run[0] > 0 and run[0] + run[1] < width - 40)
        sides = max(bounded, key=lambda run: run[1], default=None)
        if sides is not None and (best is None or bottom - top > best[1] - best[0]):
            best = (top, bottom, sides)
    if best is None:
        return None
    top, bottom, (run_left, run_width) = best
    return (max(0, run_left), top, min(width, run_left + run_width), bottom)


def card_ink_rows(frame, rect, *, ink=CARD_FURNITURE_INK):
    """The card's own rows that carry dark furniture, top to bottom.

    Measured 2026-12-04 on the live frame: the card's placeholder is drawn
    light, and the "Build Plan Mission Skills" row and the model chip are dark.
    That is the difference between the input's own text row and the furniture
    under it, and it is measured on the frame rather than assumed from a
    fraction of the card's height.
    """
    left, top, right, bottom = rect
    try:
        crop = frame.crop(rect).convert("L")
    except (AttributeError, TypeError, ValueError):
        return None
    if crop.size != (right - left, bottom - top):
        return None
    width = crop.size[0]
    margin = max(4, width // 12)
    rows = []
    pixels = crop.load()
    for y in range(crop.size[1]):
        dark = 0
        for x in range(margin, max(margin + 1, width - margin)):
            if pixels[x, y] <= ink:
                dark += 1
        if dark >= 3:
            rows.append(top + y)
    return rows


def card_furniture_top(frame, rect, *, gap=CARD_FURNITURE_GAP):
    """The top of the card's own furniture, measured inside the card.

    The band must stop above the toolbar and the control row, or their labels
    read as a draft (measured 2026-11-30: "Skills" filed an empty composer as
    occupied). Blocks closer together than ``gap`` rows are one furniture row -
    the toolbar and the control row sit 34 rows apart on the calibrated layout -
    while the input's text row is separated from them by more than that.
    """
    rows = card_ink_rows(frame, rect)
    if not rows:
        return None
    blocks = []
    start = previous = rows[0]
    for y in rows[1:]:
        if y - previous > 8:
            blocks.append((start, previous))
            start = y
        previous = y
    blocks.append((start, previous))
    top = blocks[-1][0]
    for block in reversed(blocks[:-1]):
        if top - block[1] <= gap:
            top = block[0]
            continue
        break
    return top


def card_interior_band(rect, size, *, card_right=None, furniture_top=None,
                       ratio=CARD_FURNITURE_RATIO, pad=CARD_INTERIOR_PAD):
    """The input's own band inside the composer card's measured interior.

    The text area is the top of the card: it starts below the card's border and
    stops above the furniture row, so the toolbar's labels are never read as a
    draft. ``rect`` is a rectangle this frame measured (``composer_card_rect``),
    never a stored constant - a band derived from one layout is exactly what
    sampled the Sponsored card (R1, #295 c.7265897201).
    """
    left, top, right, bottom = rect
    width, height = size
    # The card's own measured right edge is the clip: the calibrated constant
    # belongs to a layout where the card ends at 1265, and the live 2026-12-04
    # frame draws it at 1550, so clipping there would cut the input in half.
    edge = card_right if isinstance(card_right, int) else right
    if furniture_top is None:
        return None
    try:
        furniture = int(furniture_top)
    except (TypeError, ValueError):
        return None
    band_left = max(0, left + pad[0])
    band_top = max(0, top + pad[1])
    band_right = min(width, edge, right - pad[2])
    band_bottom = min(bottom, furniture) - pad[3]
    if band_right - band_left < 40 or band_bottom - band_top < 8:
        return None
    return (band_left, band_top, band_right, band_bottom)


def ocr_scale(width, scale=2, max_width=OCR_MAX_WIDTH):
    """The upscale that fits the OCR engine's own limit.

    Measured 2026-12-02: a 1920-wide control-row band upscaled 2x (3840 px)
    made ``windows_ocr_exact.ps1`` throw, so the chip - the composer's last
    anchor once a draft hides the prompt line - was never read and the input
    was refused as unlocated. Capping the width keeps every band readable on a
    window larger than the calibrated 1800x1131 instead of only the ones it was
    measured on. Never below 1x: shrinking a crop loses the line the engine
    exists to read, and a region that is already too wide is a caller's bug.
    """
    try:
        scale = float(scale)
        width = float(width)
    except (TypeError, ValueError):
        return 1.0
    if scale < 1.0:
        scale = 1.0
    if width > 0 and width * scale > max_width:
        scale = max(1.0, max_width / width)
    return scale


def _scaled_control_region(frame):
    """The calibrated control rectangle scaled to this frame, with no card read.

    Split out of ``control_region`` so the card-edge fallback can find the send
    control before any edge is known: asking ``control_region`` there would ask
    ``composer_card_right``, which is precisely the question being answered.
    """
    try:
        width, height = frame.size
    except (AttributeError, TypeError, ValueError):
        return SURFACE_CONTROL_REGION
    left, top, edge, bottom = SURFACE_CONTROL_REGION
    return (round(left * width / CALIBRATED_FRAME[0]),
            round(top * height / CALIBRATED_FRAME[1]),
            round(edge * width / CALIBRATED_FRAME[0]),
            round(bottom * height / CALIBRATED_FRAME[1]))


def control_region(frame):
    """The composer's control region on this frame, measured, never size-gated.

    On the calibrated 1800x1131 captures the control sits in
    ``SURFACE_CONTROL_REGION`` with the card edge at 1265. Here the region is
    the card's last 180 px on a ratio band of the frame's height, so a resized
    window reads the same control instead of returning 0 for every size it was
    not measured on (measured 2026-12-01: the 1920x1140 window returned warm=0
    and killed two deliveries by name).
    """
    try:
        width, height = frame.size
    except (AttributeError, TypeError, ValueError):
        return SURFACE_CONTROL_REGION
    right = composer_card_right(frame)
    if right is None:
        return _scaled_control_region(frame)
    return (max(0, right - 180), round(height * 0.905),
            max(1, right - 8), round(height * 0.955))


#: The composer's own control box, measured 2026-12-02 on the live 1920x1140
#: window: a solid warm rounded square 37x27 at (1548,1062)-(1584,1088) with a
#: black up-arrow 15x15 inside it. It is drawn only while the composer holds
#: text; an empty composer on this theme paints no control at all, and the send
#: is then the authorised arrow-free Return path, never a click at a guess.
CONTROL_MIN_SIDE = 14
CONTROL_MAX_SIDE = 90
CONTROL_MIN_WARM = 200
CONTROL_SOLIDITY = 0.55
GLYPH_MIN_SIDE = 6
GLYPH_MAX_SIDE = 34
GLYPH_MIN_INK = 0.12
GLYPH_MAX_INK = 0.72


def _warm_pixel(red, green, blue):
    return red - blue >= 40 and red >= 150 and green < 140


def boxes_overlap(left, right):
    """Do two (left, top, right, bottom) boxes share any area?"""
    return (min(left[2], right[2]) > max(left[0], right[0])
            and min(left[3], right[3]) > max(left[1], right[1]))


def warm_bounds(frame, region=None):
    """The warm pixels in a region: their own box and count (or None, 0)."""
    try:
        area = control_region(frame) if region is None else region
        crop = frame.crop(area).convert("RGB")
    except (AttributeError, TypeError, ValueError):
        return None, 0
    width, _height = crop.size
    raw = crop.tobytes()
    left = top = right = bottom = None
    count = 0
    for index in range(0, len(raw) - 2, 3):
        if not _warm_pixel(raw[index], raw[index + 1], raw[index + 2]):
            continue
        pixel = index // 3
        x, y = pixel % width, pixel // width
        count += 1
        left = x if left is None or x < left else left
        top = y if top is None or y < top else top
        right = x if right is None or x > right else right
        bottom = y if bottom is None or y > bottom else bottom
    if not count or left is None:
        return None, 0
    left = int(cast(int, left or 0))
    top = int(cast(int, top or 0))
    right = int(cast(int, right or 0))
    bottom = int(cast(int, bottom or 0))
    return (int(cast(int, area[0])) + left, int(cast(int, area[1])) + top,
            int(cast(int, area[0])) + right + 1, int(cast(int, area[1])) + bottom + 1), count


def dark_bounds(frame, box):
    """The dark pixels inside a box: their own box and count (or None, 0)."""
    try:
        crop = frame.crop(box).convert("L")
    except (AttributeError, TypeError, ValueError):
        return None, 0
    width, height = crop.size
    raw = crop.tobytes()
    left = top = right = bottom = None
    count = 0
    for index, level in enumerate(raw):
        if level > 120:
            continue
        x, y = index % width, index // width
        count += 1
        left = x if left is None or x < left else left
        top = y if top is None or y < top else top
        right = x if right is None or x > right else right
        bottom = y if bottom is None or y > bottom else bottom
    if not count or left is None:
        return None, 0
    left = int(cast(int, left or 0))
    top = int(cast(int, top or 0))
    right = int(cast(int, right or 0))
    bottom = int(cast(int, bottom or 0))
    return (int(cast(int, box[0])) + left, int(cast(int, box[1])) + top,
            int(cast(int, box[0])) + right + 1, int(cast(int, box[1])) + bottom + 1), count


def control_warm(frame):
    """Warm pixels in the composer's control region, measured per frame."""
    return warm_bounds(frame)[1]


def composer_control_candidate(frame, region=None):
    """A warm control-shaped box in the control region, edge or no edge.

    ``composer_control_box`` adds the requirement that the card's right edge was
    measured; this is the same shape test without it, so the control is an
    anchor on a frame whose edge a neighbouring pane's white card defeats.
    Searching the calibrated rectangle never reads the pane or the ad column,
    because that rectangle ends inside the card on the calibrated layout.
    """
    area = _scaled_control_region(frame) if region is None else region
    try:
        box, count = warm_bounds(frame, area)
    except (AttributeError, TypeError, ValueError):
        return None
    if box is None:
        return None
    width, height = box[2] - box[0], box[3] - box[1]
    if not (CONTROL_MIN_SIDE <= width <= CONTROL_MAX_SIDE
            and CONTROL_MIN_SIDE <= height <= CONTROL_MAX_SIDE):
        return None
    if count < CONTROL_MIN_WARM:
        return None
    if count / float(width * height) < CONTROL_SOLIDITY:
        return None
    return box


def composer_control_box(frame):
    """The composer control's own drawn box on this frame, or None.

    The anchor of last resort for a composer whose prompt line is hidden by a
    draft and whose model chip no longer returns its caret to OCR (measured
    2026-12-02 on the live window: the chip read "DeepSeek V4.1 Flash
    Efficient" with no chevron, so ``chip_control`` saw a single control and
    refused the whole row while the row was fully drawn). A box is accepted
    only when the card's own right edge was measured on this frame, so the
    region searched is the card's, and only when it is warm, solid and
    control-sized: a pane, a rule or a gradient is none of those, and a frame
    with no measurable card returns None so the caller still refuses.
    """
    try:
        if composer_card_right(frame) is None:
            return None
    except (AttributeError, TypeError, ValueError):
        return None
    return composer_control_candidate(frame, control_region(frame))


def up_arrow_glyph(frame, box):
    """The send arrow's own glyph inside the control's box, or None.

    Measured 2026-12-02 on the live send disc: a 15x15 black up-arrow inside a
    warm 37x27 rounded square - a chevron that widens over the top half, then a
    3 px stem down the middle, 36% ink. The shape is what separates it from a
    running turn's control, which is not an up-arrow: a filled square is ~100%
    ink and a stop glyph is white, and neither has the chevron-over-stem shape.
    Only ever asked of a warm control box, so the mic and the spinner beside it
    are never candidates.
    """
    def read(area):
        glyph, count = dark_bounds(frame, area)
        if glyph is None:
            return None
        width, height = glyph[2] - glyph[0], glyph[3] - glyph[1]
        if not (GLYPH_MIN_SIDE <= width <= GLYPH_MAX_SIDE
                and GLYPH_MIN_SIDE <= height <= GLYPH_MAX_SIDE):
            return None
        if not 0.6 <= height / float(width) <= 1.7:
            return None
        ink = count / float(width * height)
        if not GLYPH_MIN_INK <= ink <= GLYPH_MAX_INK:
            return None
        try:
            pixels = frame.crop(glyph).convert("L").load()
        except (AttributeError, TypeError, ValueError):
            return None
        widest, widest_row = 0, 0
        for y in range(height):
            dark = sum(1 for x in range(width) if pixels[x, y] <= 120)
            if dark > widest:
                widest, widest_row = dark, y
        # The chevron sits above the stem: the widest dark row is in the top 60%.
        if widest_row > int(height * 0.6):
            return None
        # And the stem runs down the middle of the lower half.
        lower = range(int(height * 0.6), height)
        stem = 0
        for x in range(width):
            if sum(1 for y in lower if pixels[x, y] <= 120) >= max(1, int(len(lower) * 0.6)):
                stem += 1
        if not stem:
            return None
        return glyph

    glyph = read(box)
    if glyph is not None:
        return glyph
    # A disc can carry a darker bottom edge (the button's own shadow) that the
    # dark read counts, widening the glyph box to the whole disc so every shape
    # test fails and an idle send arrow is read as a running turn by warm count
    # alone. Measured 2026-12-03 on the canary frames: the 36x36 disc's shadow
    # put the glyph at the disc's own bounds, and an eighth-inset read found the
    # arrow at (1171,1064)-(1186,1079) on both. The direct read is always tried
    # first, so a control whose arrow already reads is unchanged.
    try:
        inset = max(3, min(box[2] - box[0], box[3] - box[1]) // 8)
        inner = (box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset)
        if (inner[2] - inner[0] >= GLYPH_MIN_SIDE
                and inner[3] - inner[1] >= GLYPH_MIN_SIDE):
            return read(inner)
    except (TypeError, IndexError):
        return None
    return None


#: A0 (#295 c.7394485392): the one name for a surface whose turn state cannot
#: be read. Unreadable is its own outcome, never a stand-in for "busy".
LANE_UNREADABLE = "neither the prompt line nor the send control could be read"


def control_state(frame):
    """``(state, warm)`` for the composer's control: running, arrow or absent.

    Measured 2026-11-30: the running turn paints 1231 warm pixels in the
    control region, the idle white arrow 219. Measured again 2026-12-02: this
    theme paints the send control as a warm orange disc (912) only while the
    composer holds text and puts a black up-arrow inside it - so the warm count
    alone called every enabled send arrow a running turn, so a surface holding a
    draft was refused ``lane-in-turn`` instead of naming the draft.

    The arrow's own glyph decides first: a warm control box with an up-arrow in
    it is the send arrow whatever its colour. The warm thresholds still answer
    for the controls this theme does not paint a disc for, and a region with no
    control at all is absent - the empty composer on this theme paints none, so
    the send is the arrow-free Return path rather than a click at a guess.
    """
    warm = control_warm(frame)
    # The edge is not required to see the control the app drew: on a frame where
    # a neighbouring pane wins the edge rows, requiring it refused the disc and
    # the warm count alone called an idle send arrow a running turn - which is
    # what parked duties with "the requested session is already running; no
    # restart input" (measured 2026-12-03, dyn-7270028906-2ae32937).
    disc = composer_control_box(frame) or composer_control_candidate(frame)
    if disc is not None and up_arrow_glyph(frame, disc) is not None:
        return "arrow", warm
    if warm >= SURFACE_RUNNING_WARM:
        return "running", warm
    if warm >= SURFACE_ARROW_MIN_WARM:
        return "arrow", warm
    try:
        raw = frame.crop(control_region(frame)).convert("RGB").tobytes()
    except (AttributeError, TypeError, ValueError):
        return "absent", warm
    # Measured 2026-11-29: an idle arrow drawn dark on light paints no warm
    # pixels at all, and the control row is still not flat - its stem is what
    # makes the surface a control rather than a blank rectangle. A flat region
    # is no control, and that is never read as idle.
    reds = raw[0::3]
    blues = raw[2::3]
    if len(set(reds)) <= 2 and len(set(blues)) <= 2:
        return "absent", warm
    return "arrow", warm


def placeholder_hit(text):
    """The composer placeholder this read matches, or ``None``.

    Matching is segment-wise, not anchored to the entry's opening characters.
    Measured 2026-12-01 (#844 c.7304284328): the app's own hint was read as
    ``send a message to continue. Bsk Freebuff... Use / for commands, @ for
    files`` - the OCR engine slipped ``Ask`` into ``Bsk`` - so a first-18-char
    anchor missed it and an EMPTY composer was classified ``occupied``, which
    is what produced ``control-row-unattributed`` on that surface. A squashed
    segment of at least 12 characters is stable against that class of slip.
    """
    squashed = squash_text(text)
    if not squashed:
        return None
    for entry in COMPOSER_PLACEHOLDERS:
        for chunk in str(entry).replace(",", ".").split("."):
            part = squash_text(chunk)
            if len(part) >= 12 and part in squashed:
                return entry
    return None


def composer_text_is_empty(text):
    """Is this composer-line read the app saying "nothing typed here"?

    The app draws an empty input as blank or as its own placeholder hint, so a
    read that is blank or placeholder-shaped is emptiness - not a draft. Pure,
    so the rule can be pinned by a test against captured control-row evidence.
    """
    return not squash_text(text) or placeholder_hit(text) is not None


def matching_lines_band(lines, wanted, *, pad=(6, 4, 6, 4), min_run=12):
    """The union of the OCR lines that carry ``wanted``, or None.

    A promo card or a toast that sits above the composer lands inside the band
    derived from the card's own geometry, and the model confirmation then
    answers about the overlay instead of the draft (measured 2026-12-03:
    ``verify-staged-text`` 0.42 on a band whose top was the ad card's bottom
    edge, with a "Resume mission" toast across the input). The draft's own OCR
    lines are inside that band, so the confirmation can be asked about their
    union: a locator that survives partial occlusion because it is anchored on
    the text the driver itself staged.

    Matching is the codebase's own run standard (``min_run`` normalised
    characters), the same one ``saw_text`` uses for a window of the approved
    text, so an OCR slip inside a line does not drop it.
    """
    target = squash_text(wanted)
    if not target:
        return None
    boxes = []
    for line in lines or ():
        text = squash_text(line.get("text") if isinstance(line, dict) else "")
        if len(text) < min_run:
            continue
        match = SequenceMatcher(None, target, text).find_longest_match(
            0, len(target), 0, len(text))
        if match.size < min_run:
            continue
        box = line.get("box")
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            continue
        boxes.append(tuple(int(value) for value in box))
    if not boxes:
        return None
    return (max(0, min(box[0] for box in boxes) - pad[0]),
            max(0, min(box[1] for box in boxes) - pad[1]),
            max(box[2] for box in boxes) + pad[2],
            max(box[3] for box in boxes) + pad[3])


def surface_reading(frame, text, *, warm=None, digest="", control=None):
    """Classify one surface read. Pure: the OCR text is the only content input.

    ``control`` is the composer's own control (running disc vs send arrow),
    ``composer`` is the text read inside the column-clipped band. Pane text is
    a wrong read, never a foreign draft: it means the band crossed the column
    edge, and the only safe answer is to refuse by name.
    """
    warm = control_warm(frame) if warm is None else int(warm)
    if control is None:
        if warm >= SURFACE_RUNNING_WARM:
            control = "running"
        elif warm >= SURFACE_ARROW_MIN_WARM:
            control = "arrow"
        else:
            control = "absent"
    squashed = squash_text(text)
    pane = [marker for marker in PANE_BLEED_MARKERS if squash_text(marker) in squashed]
    ad = [marker for marker in AD_SURFACE_MARKERS if squash_text(marker) in squashed]
    running_text = [marker for marker in RUNNING_TEXT_MARKERS if marker in squashed]
    placeholder = placeholder_hit(text)
    if pane:
        composer = "pane-bleed"
    elif ad:
        # The client's ad surface, not the input: its copy rotates, so a
        # delivery must never be refused as FOREIGN_TEXT for it (R1,
        # #295 c.7265897201).
        composer = "ad-surface"
    elif running_text:
        composer = "lane-running"
    elif placeholder is not None or not squashed:
        composer = "empty"
    else:
        composer = "occupied"
    return {"control": control, "warm": warm, "composer": composer,
            "placeholder": placeholder, "pane": pane, "ad": ad,
            "running_text": running_text,
            "text": str(text or "")[:240], "sha256": digest,
            "size": list(frame.size)}


def restart_composer_action(route, standing):
    """F-COMPOSER-DRAFT-01: only this lane's own staged text may be sent.

    ``staged`` is text valid for this lane, and it is sent as-is; the
    continuation is never typed over it. Every other reading (``foreign``) is
    text this dispatch did not write - an owner draft or any unrecognized
    content - so it is relayed verbatim and left byte-identical: no clear, no
    overwrite, no typing. The duty defers instead of parking, because a park is
    not a lawful outcome of a foreign-text frame.
    """
    if route == "staged":
        return "send-as-is"
    if route == "foreign":
        # The prepare path keeps the preserve contract (its tests and the
        # restart verdict are pinned to it). The amended ruling
        # c.7323245569 - relay, clear, then send - is applied on the standing
        # delivery surface, where a draft used to end the whole duty
        # (``surface_preflight(clear_foreign=True)``).
        return "preserve"
    return "refuse"


def boot_marker(now=None):
    """The current boot's identity, to the second, or None when unknown (G8).

    Windows exposes milliseconds since boot (GetTickCount64); POSIX exposes
    /proc/uptime. Boot instant = now - uptime, which is stable within one boot
    and changes on every restart - so a tick can tell a fresh boot from a long
    session without anyone guessing whether a reboot happened (plan #295
    c.7231390117, G8). An unreadable uptime returns None: unknown is never
    reported as a boot.
    """
    now = now or datetime.now(timezone.utc)
    uptime = None
    if os.name == "nt":
        try:
            uptime = ctypes.windll.kernel32.GetTickCount64() / 1000.0
        except (AttributeError, OSError):
            uptime = None
    if uptime is None:
        try:
            with open("/proc/uptime", encoding="utf-8") as handle:
                uptime = float(handle.read().split()[0])
        except (OSError, ValueError, IndexError):
            uptime = None
    if uptime is None:
        return None
    return (now - timedelta(seconds=uptime)).strftime("%Y-%m-%dT%H:%M:%SZ")


# A4: a restart never lands a lane on the free tier. The session's own model
# chip is the primary source; the free pool rate-limits (2026-09-21 probe: a
# 429 on the free gemma rung) and the model policy of record is the cheap PAID
# rung, so an explicit free marker is the one reading that refuses a send.
FREE_TIER = re.compile(r"\bfree\b|:free\b", re.I)


TIER_WORD = re.compile(r"[a-z0-9][a-z0-9.+-]*")


def tier_verdict(reading):
    """Classify the session's model chip: 'free', 'paid' or 'unknown'.

    An explicit free marker disqualifies. A reading with no recognizable word is
    'unknown' - OCR noise and a half-rendered chip are not a paid tier - and the
    gate refuses an unknown reading rather than assuming the seat of record.
    """
    text = " ".join(str(reading or "").split()).casefold()
    if not text:
        return "unknown"
    if FREE_TIER.search(text):
        return "free"
    if not any(len(token) >= 3 for token in TIER_WORD.findall(text)):
        return "unknown"
    return "paid"


# A4 cure (2026-11-29, #295): the chip BOX is a layout fact, not an install
# fact. Measured on the live window: the box calibrated on 2026-11-27
# (925,1048,1185,1088) read "" while the chip sat at (470,1040,645,1065) - the
# in-app browser pane had narrowed the message column, so the composer's whole
# control row moved left. A stored rectangle cannot survive that, and parking
# forever on an empty box is not a tier reading. A blank box now searches the
# row the chip lives on: the model selector and the scope selector are the one
# pair of adjacent chevron controls at the bottom of the window, and the model
# selector is the left one.
CHEVRON_TOKENS = frozenset({"v", "▾", "⌄", "▼", "∨"})
CHIP_FOOTER = (0.0, 0.84, 1.0, 1.0)  # fractions of the captured window
CHIP_MAX_GAP = 80  # px allowed between the paired controls on one row


def footer_band(size):
    """The band holding the composer's control row, in frame coordinates."""
    width, height = size
    left, top, right, bottom = CHIP_FOOTER
    return (round(width * left), round(height * top),
            round(width * right), round(height * bottom))


def split_chevrons(text):
    """Return (label, count): the text before a row's first chevron, and how
    many chevrons the row carries. OCR sometimes merges the selector pair into
    one line, so the count - not the last token - is what proves the shape."""
    tokens = str(text or "").split()
    chevrons = [index for index, token in enumerate(tokens)
                if token.casefold() in CHEVRON_TOKENS]
    if not chevrons:
        return " ".join(tokens), 0
    return " ".join(tokens[:chevrons[0]]), len(chevrons)


def padded_box(box, size, pad=4):
    """Grow a located box by a small margin so the next read is not clipped."""
    left, top, right, bottom = box
    width, height = size
    return (max(0, left - pad), max(0, top - pad),
            min(width, right + pad), min(height, bottom + pad))


def same_control_row(left, right):
    """Do two boxes share one control row and sit close enough to be a pair?"""
    l1, t1, r1, b1 = left
    l2, t2, r2, b2 = right
    overlap = min(b1, b2) - max(t1, t2)
    shortest = min(b1 - t1, b2 - t2)
    if shortest <= 0 or overlap < 0.5 * shortest:
        return False
    gap = l2 - r1 if l2 >= r1 else l1 - r2
    return abs(gap) <= CHIP_MAX_GAP


def chip_control(lines):
    """Pick the model chip out of the composer's control row.

    Returns ``(label, box, route)`` or None. A row with one chevron control is
    some other selector; a row with three is not this composer; two controls
    far apart are not a pair. Only the measured shape of this app's composer
    - the model selector immediately left of the scope selector - is accepted,
    because a loose pick could read any UI text as a "paid" tier and let a free
    lane through, which is the one failure A4 exists to prevent.
    """
    controls = []
    for line in lines:
        label, chevrons = split_chevrons(line.get("text"))
        if chevrons:
            controls.append(dict(line, label=label, chevrons=chevrons))
    merged = [control for control in controls if control["chevrons"] > 1]
    if len(controls) == 1 and len(merged) == 1:
        # OCR merged the selectors into one line: the chip is its left half, and
        # the second chevron is the proof that a second control is on the row.
        return merged[0]["label"], merged[0]["box"], "merged-control-row"
    if len(controls) != 2:
        return None
    chip, scope = sorted(controls, key=lambda control: control["box"][0])
    if not same_control_row(chip["box"], scope["box"]):
        return None
    return chip["label"], chip["box"], "adjacent-control-row"


# Same cure, same reason (measured 2026-11-29): the stored composer rectangles
# (640,925,1540,1045) read the in-app browser pane's login notice once that pane
# narrowed the message column, and the placeholder crop missed the prompt's own
# first words. The composer is found by its prompt line instead, and the text
# region is grown from the row that line was measured on.
COMPOSER_BAND = (0.10, 0.74)  # fractions of the window: x start, y start


def composer_band(size):
    """The band a composer's prompt line lives in, in frame coordinates."""
    width, height = size
    return (round(width * COMPOSER_BAND[0]), round(height * COMPOSER_BAND[1]),
            width, height)


def message_column_right(frame, *, floor=40.0, dominance=3.0, search=(0.45, 0.98)):
    """The message column's own right edge, read from the captured frame.

    The in-app browser pane is a vertical boundary: measured 2026-11-29, the
    strongest column edge in the right half scored 105.7 while the next did
    18.9. When no edge is that dominant - a window with the pane closed - the
    frame's own width is the column, which is the stored layout's assumption.
    """
    from PIL import ImageChops, ImageStat

    width, height = frame.size
    gray = frame.convert("L")
    band = gray.crop((0, int(height * 0.10), width, int(height * 0.90)))
    scores = []
    for x in range(max(1, int(width * search[0])), int(width * search[1])):
        before = band.crop((x - 1, 0, x, band.height))
        after = band.crop((x, 0, x + 1, band.height))
        scores.append((ImageStat.Stat(ImageChops.difference(before, after)).mean[0], x))
    if not scores:
        return width
    top_score, top_x = max(scores)
    competing = [score for score, x in scores if abs(x - top_x) > 3]
    if top_score < floor or (competing and top_score < dominance * max(competing)):
        # No dominant column edge: with the in-app pane closed the frame's own
        # width is not the message column, and a send target built on it lands
        # outside the composer card (measured 2026-12-01 on 1920x1140: the card
        # ends at 1595 while the frame is 1920). The card's own edge is the
        # column, and the frame width is only the last resort when no card is
        # visible at all.
        measured = composer_card_right(frame)
        return measured if measured is not None else width
    return top_x


def send_control_region(column_right, chip_box, *, inset=16, span=71, rise=12, depth=45):
    """The Send control's region: the end of the composer's control row.

    Reconstructing it this way reproduces the measured constant on the layout
    the stored regions were read from: column 1551 -> (1480, 1048, 1535, 1105)
    against SEND_CONTROL's (1480, 1043, 1535, 1100).
    """
    return (column_right - span, chip_box[1] - rise,
            column_right - inset, chip_box[1] + depth)


def composer_text_region(box, size, *, grow_right=420, pad=(12, 14, 12, 34),
                         card_right=None):
    """The composer's text row, grown from its prompt line's own box.

    The right edge stops at the composer card's own edge: the adjacent pane and
    the client's ad slot live outside it, and a strip that crosses the edge is
    what read 'loginwithbitbuclskills' as composer text (R1, #295 c.7265897201).
    ``card_right`` is measured on the caller's frame (``composer_card_edge``);
    the stored constant is only the fallback when no frame was measured.
    """
    left, top, right, bottom = box
    width, height = size
    edge = COMPOSER_CARD_RIGHT if card_right is None else int(card_right)
    return (max(0, left - pad[0]), max(0, top - pad[1]),
            min(width, edge, right + grow_right), min(height, bottom + pad[3]))


def clip_to_card(region, card_right=None):
    """A stored rectangle, clipped to the composer card's own right edge.

    Used only where no semantic anchor could be read: even then the sample can
    never reach the pane or the ad column (R1, #295 c.7265897201). ``card_right``
    is the edge measured on the frame; the stored constant is the fallback.
    """
    left, top, right, bottom = region
    edge = COMPOSER_CARD_RIGHT if card_right is None else int(card_right)
    return (left, top, min(right, edge), bottom)


def input_band_from_anchor(box, size, *, card_right=COMPOSER_CARD_RIGHT,
                           grow_right=INPUT_BAND_GROW_RIGHT, pad=INPUT_BAND_PAD):
    """The input element's own band, anchored on something the app draws.

    ``box`` is the anchor's own box - the composer's prompt line when it is
    readable, otherwise its control row. The band never starts above the
    anchor: the client's Sponsored card is rendered directly above the
    composer, so any band that grows upward samples the ad instead of the input
    (R1, #295 c.7265897201).
    """
    left, top, right, bottom = box
    width, height = size
    return (max(0, left - pad[0]), max(0, top - pad[1]),
            min(width, card_right, right + grow_right), min(height, bottom + pad[3]))


def input_row_band(control_box, size, *, card_right=COMPOSER_CARD_RIGHT,
                   card_top=None, height=INPUT_ROW_HEIGHT, gap=INPUT_ROW_GAP):
    """The input band derived from the composer's control row.

    The fallback anchor for a composer whose own prompt line is hidden by a
    draft: the control row is drawn by the app, sits inside the card, and is
    below the Sponsored card, so the band it derives still isolates the input.

    ``card_top`` is the card's own top edge when the frame carried one. With it
    the band starts inside the card - the input's own text area - instead of a
    fixed height above the control, which reached 42 px above the card on the
    live window and sampled the transcript's tail (dyn-7305558847: band top 908,
    card top 937). Without it the fixed strip is kept, and the read it produces
    cannot be attributed to the input.
    """
    width, _height = size
    bottom = max(0, int(control_box[1]) - gap)
    if card_top is None:
        top = max(0, bottom - height)
    else:
        top = max(0, min(int(card_top), bottom))
    return (max(0, COMPOSER[0]), top, min(width, card_right), bottom)


CHIP_CALIBRATION = Path.home() / ".harness" / "driver-watch" / "model-chip.json"


def _calibrated_chip_box():
    """The install's own chip calibration, if one has been recorded.

    The env var is an override; this file is what survives a scheduled task.
    The watch runs from Task Scheduler, so a variable set during a session does
    not reliably reach the task's next tick, and an uncalibrated install refuses
    every restart by design. A file the child reads at prepare time is seen by
    the very next tick, which is what makes calibration an act rather than a
    reboot.
    """
    try:
        raw = CHIP_CALIBRATION.read_text(encoding="utf-8")
    except OSError:
        return ""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    value = data.get("region") if isinstance(data, dict) else data
    if isinstance(value, (list, tuple)):
        return ",".join(str(int(part)) for part in value)
    return str(value or "").strip()


def model_chip_region(default=None):
    """The model chip's box: ``HARNESS_FREEBUFF_MODEL_CHIP``, else the file.

    The chip's position is an install fact, not something code may guess: a
    region read off the wrong place would refuse a paid lane or clear a free
    one, and both failures are silent. Until it is calibrated the gate refuses
    the restart as tier-unverified.
    """
    raw = os.environ.get("HARNESS_FREEBUFF_MODEL_CHIP", "").strip()
    if not raw:
        raw = _calibrated_chip_box()
    if not raw:
        return default
    try:
        left, top, right, bottom = (int(part) for part in raw.split(","))
    except ValueError:
        raise RuntimeError(
            "HARNESS_FREEBUFF_MODEL_CHIP must be 'left,top,right,bottom' integers") from None
    if not (0 <= left < right and 0 <= top < bottom):
        raise RuntimeError("HARNESS_FREEBUFF_MODEL_CHIP names an empty box")
    return (left, top, right, bottom)


def bounded_capture(capture, *, budgets=CAPTURE_BUDGETS, clock=time.monotonic):
    """Capture the window, tolerating one slow frame before escalating.

    A single 2 s budget escalated dispatch 7122154514 in its search walk
    (`sidebar-top-3-after: capture exceeded 2s`, 2026-11-24T04:38:53Z) while the
    window was healthy: the frame took longer than the budget because the app
    was rendering, not because ownership or identity had changed. A capture is
    only ever a snapshot, so a slow one is re-taken once under a wider budget
    instead of failing the run; if the retry is also slow the run escalates with
    the same refusal as before. Returns (payload, elapsed, attempts).
    """
    elapsed = 0.0
    for attempt, budget in enumerate(budgets, start=1):
        started = clock()
        payload = capture()
        elapsed = clock() - started
        if elapsed <= budget:
            return payload, elapsed, attempt
    raise RuntimeError(
        f"capture exceeded {budgets[-1]:.0f}s on {len(budgets)} attempts "
        f"(last {elapsed:.3f}s)")


def same_rows(previous, current):
    """Do two censuses describe the same list?

    Identical positions settle. A single extra row also settles: the OCR engine
    invents rows on this app (measured: a phantom "\u00b0 8-9" line appearing and
    disappearing above the same rows), and a phantom only ever adds or drops
    one entry without moving the rest. A row that MOVES is not a superset and
    must never settle.
    """
    if previous == current:
        return True
    small, large = sorted((tuple(previous), tuple(current)), key=len)
    return len(large) - len(small) == 1 and set(small) <= set(large)


class ForegroundLost(RuntimeError):
    """The desktop moved off FreeBuff, so no input in this run landed anywhere.

    Distinct from every other runtime refusal on purpose: a census that cannot
    scroll is not evidence about which sessions the list holds, and reporting it
    as one sends the next reader to the wrong place (measured 2026-11-24, Kalshi
    7127830177, held by a 'Windows Security' prompt on pid 12304).
    """


def _send_arrow_bbox(frame, region=SEND_CONTROL):
    """Locate the Send control's up-arrow in ``region``, or None.

    Two themes, two readings. The dark theme paints a white control on a dark
    page, so the control itself is the bright blob. The light theme paints a white
    control on a white page, where only the arrow has contrast: measured
    2026-11-27 on dyn-7229334626, the whole 55x57 region read 249 except the glyph,
    so the bright-blob rule returned a blob the size of the region, the locate
    failed, and the send phase parked on a 0.3 model guess. The dark-glyph pass is
    the same measurement on the other side of the contrast, and the composer's own
    bottom border is cropped out first so a line cannot pass for an arrow.
    """
    left, top, _, _ = region
    # The current theme paints the send control as a warm disc with a black
    # up-arrow inside it (measured 2026-12-02), so the whole region is not a
    # page and the compare-against-white passes below cannot see the glyph.
    disc = composer_control_box(frame)
    if disc is not None and boxes_overlap(disc, region):
        glyph = up_arrow_glyph(frame, disc)
        if glyph is not None:
            return [int((glyph[0] + glyph[2]) // 2),
                    int((glyph[1] + glyph[3]) // 2)]
    try:
        crop = frame.crop(region).convert("L")
    except (AttributeError, TypeError, ValueError):
        return None
    outline = crop.point(lambda level: 255 if level >= 205 else 0).getbbox()
    if (isinstance(outline, tuple) and len(outline) == 4
            and all(isinstance(v, (int, float)) for v in outline)):
        if 26 <= outline[2] - outline[0] <= 47 and 26 <= outline[3] - outline[1] <= 47:
            return [int(left + (outline[0] + outline[2]) // 2),
                    int(top + (outline[1] + outline[3]) // 2)]
    # Only a page as bright as the control itself is read this way: that is the
    # light theme's signature, and it keeps the dark-glyph pass from ever looking
    # for an arrow on a surface that is not one.
    if not (isinstance(outline, tuple) and len(outline) == 4
            and outline[2] - outline[0] >= crop.width - 2
            and outline[3] - outline[1] >= crop.height - 2):
        return None
    # A rule of the composer can run across this region; a line is wide and one
    # row tall or two, while the glyph is neither. Rows that are mostly dark are
    # dropped before the glyph is measured, so the point lands on the arrow.
    mask = crop.crop((0, 0, crop.width, max(1, int(crop.height * 0.6))))
    mask = mask.point(lambda level: 255 if level <= 120 else 0)
    keep = mask.copy()
    pixels = mask.load()
    kept = keep.load()
    wide = max(1, int(mask.width * 0.6))
    for y in range(mask.height):
        dark = sum(1 for x in range(mask.width) if pixels[x, y])
        if dark >= wide:
            for x in range(mask.width):
                kept[x, y] = 0
    glyph = keep.getbbox()
    if (isinstance(glyph, tuple) and len(glyph) == 4
            and all(isinstance(v, (int, float)) for v in glyph)):
        width, height = glyph[2] - glyph[0], glyph[3] - glyph[1]
        if 6 <= width <= 45 and 4 <= height <= 40:
            return [int(left + (glyph[0] + glyph[2]) // 2),
                    int(top + (glyph[1] + glyph[3]) // 2)]
    return None


def has_send_arrow_outline(frame, region=SEND_CONTROL):
    """True when the bright white circular Send button (luma >= 205) is visible."""
    return _send_arrow_bbox(frame, region=region) is not None


class RendererLost(RuntimeError):
    """A renderer handle went stale and could not be re-acquired in one retry.

    G3 (driver fix plan #295 c.7231390117): the handle a click captured is
    re-verified at the point of use, and a re-render between those moments used
    to strand the phase in PREPARE ("the verified composer renderer is no
    longer available"). The label `renderer-reacquire-exhausted` keeps that
    park distinct from a generic prepare failure when the bounded retry cannot
    recover.
    """


#: Messages that mean "the handle I hold is no longer the live renderer".
RENDERER_LOSS_MESSAGES = (
    "renderer is no longer available",
    "renderer changed",
)


def renderer_lost(error):
    """Is this failure a stale renderer handle rather than something else?"""
    text = str(error).casefold()
    return any(fragment in text for fragment in RENDERER_LOSS_MESSAGES)


class LaneTurnBoundary(RuntimeError):
    """The delivery window closed while the target lane was still mid-turn.

    #295 c.7258946387 item 2: a busy lane never paints an idle send control, so
    closing the window inside its turn proves nothing about delivery. This is a
    hold, not a failure: the duty stays owed to the lane and fires at its next
    stop. It must never be read as authority for a runner execution.
    """


SEND_RECEIPT_PREFIX = "send-receipt-"


def live_pin():
    """The pin the executing bytes carry, or "" when these bytes are not the pin.

    Item-12: a receipt is only proof when the stamp it carries is the pin the
    act ran under. The home that is executing is the pin (the watch installs a
    verified home per commit and points ``HARNESS_DRIVER_RUNTIME_ROOT`` at it),
    so the stamp is read from the same bytes - never from a summary.
    """
    try:
        import driver_runtime_home
    except ImportError:  # the package form used by tests and the watch
        from . import driver_runtime_home

    roots = [Path(os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT") or ""),
             Path(__file__).resolve().parent.parent]
    for root in roots:
        try:
            if not root or not root.is_dir():
                continue
            pin = driver_runtime_home.read_pin(root)
            if pin and driver_runtime_home.verify(root, pin)[0]:
                return str(pin.get("sha") or "").strip()
        except Exception:
            continue
    return ""


def send_receipt(*, thread, pin, prompt_sha256, channel, composer_sha256="",
                 control="", at=None):
    """The act's own receipt: what was sent, from which pinned bytes, how.

    Item-12 replaces the post-send OCR read-back as the proof of the act. The
    receipt is written by the send itself, so it exists exactly when the act
    ran, and it stamps the pin, the thread, the approved prompt's digest and the
    submit channel - the facts a verifier can check without reading the surface.
    """
    return {"thread": str(thread), "pin": str(pin or ""),
            "prompt_sha256": str(prompt_sha256 or ""),
            "channel": str(channel or ""),
            "composer_sha256": str(composer_sha256 or ""),
            "control": str(control or ""),
            "at": at or datetime.now(timezone.utc).isoformat()}


def verify_send_receipt(record, *, pin, thread, prompt_sha256):
    """Prove the act from its receipt and stamp; refuse by name otherwise.

    Returns ``(ok, reason)``. A receipt that names no pin, another pin, another
    thread or another prompt proves a different act than the one claimed, so it
    is a refusal - never an inference. ``pin`` is the live pin; when it is empty
    the executing bytes are not the pinned bytes and nothing is proven.
    """
    if not isinstance(record, dict) or not record:
        return False, ("send-receipt-missing: no receipt proves the act; refused "
                       "(item-12: a claim is never counted on an inferred send)")
    if not pin:
        return False, ("send-receipt-pin-unknown: the executing bytes carry no "
                       "verified pin, so no receipt can be checked against it; refused")
    stamped = str(record.get("pin") or "")
    if not stamped:
        return False, "send-receipt-unstamped: the receipt names no pin; refused"
    if stamped != str(pin):
        return False, (f"send-receipt-pin-mismatch: the receipt stamps {stamped[:12]!r} but "
                       f"the live pin is {str(pin)[:12]!r}; refused")
    if str(record.get("thread") or "") != str(thread):
        return False, ("send-receipt-thread-mismatch: the receipt names "
                       f"{record.get('thread')!r} but this act is {str(thread)!r}; refused")
    if str(record.get("prompt_sha256") or "") != str(prompt_sha256 or ""):
        return False, ("send-receipt-prompt-mismatch: the receipt's prompt digest is not "
                       "the approved prompt; refused")
    if str(record.get("channel") or "") not in ("arrow", "return-key", "queue"):
        return False, (f"send-receipt-channel-unknown: {record.get('channel')!r} is not a "
                       "proven submit channel; refused")
    return True, ""


def delivery_proof(output, *, pin, thread, prompt_sha256=None):
    """Prove a delivery from the act's own receipt, never a control-row read.

    Item-12: the receipt is written by the send itself
    (``record_send_receipt``), so it exists exactly when the act ran, and it
    stamps the pin, the thread and the approved prompt's digest. A surface that
    cannot be read - an ad card or a resume toast across the composer band, or a
    control row that cannot be attributed to the input - therefore never decides
    whether a delivery happened: the receipt does.

    Returns ``(ok, source, reason)``. A delivery whose receipt is missing,
    unreadable, or stamped for another act is not proven and is refused by
    name. When the executing bytes carry no pin (a launch dispatch, by design -
    see ``record_send_receipt``) the receipt's presence proves the act and the
    result is recorded unstamped: the pin rule applies only where there is a
    pin to check.
    """
    path = Path(output) / f"{SEND_RECEIPT_PREFIX}{thread}.json"
    if not path.is_file():
        return False, "", (f"delivery-receipt-missing: no {path.name} beside the "
                            "frames; a delivery is never counted on an unreadable surface")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return False, "", f"delivery-receipt-unreadable: {error}"
    if not str(pin or ""):
        return True, "send-receipt-unstamped", ""
    if prompt_sha256 is None:
        # The caller carries no approved digest of its own: the receipt must
        # then at least stamp one, and the pin and thread are still checked
        # against the live pin below.
        prompt_sha256 = str(record.get("prompt_sha256") or "")
    ok, why = verify_send_receipt(record, pin=pin, thread=thread,
                                   prompt_sha256=prompt_sha256)
    if ok:
        return True, "send-receipt", ""
    return False, "", why


class UIUnreadable(RuntimeError):
    """The surface could not be verified; terminal, and never a retry.

    Queue item 3 (#295). The send path used to infer "the composer is free"
    from two frames without the running cue, and a repaint gap satisfies that:
    on 2026-11-30T00:55:16Z (0ecaecc5) and 01:00:42Z (43e747e0) the deliver
    phase reached clear-foreign-composer while the lane was mid-turn, and the
    "foreign text" it tried to clear was the in-app browser pane's login card,
    read because the composer band was never clipped to its own column. The
    fault is terminal: the check that failed and what the surface showed are
    recorded with it, so the duty is held by name instead of retried.
    """

    def __init__(self, check, detail, observed=None, budget=None, refusal_class=""):
        self.check = str(check)
        #: The taxonomy the owner ordered on #295 c.7265897201: AD_SURFACE (a
        #: sample contaminated by the client's ad copy), FOREIGN_TEXT (a real
        #: draft in the input), LOGIN_WALL (kept as a class), plus the surface
        #: states that are neither.
        self.refusal_class = str(refusal_class)
        self.observed = dict(observed or {})
        self.budget = budget
        super().__init__(f"ui-unreadable: {self.check}: {detail}")


class Deferred(RuntimeError):
    """The lane is not released yet: the restart must be retried, not parked.

    A standing restart that finds its lane mid-turn has not failed — it has
    arrived early. Measured 2026-11-29 (standing-20261129-041835-315608d2): the
    turn cue was a fixed 1501,1066 patch that the in-app browser pane covered,
    so "is this lane running" was answered from the pane, and a restart could
    either park on an unrelated readback or read the running turn's stop square
    as its own success. The composer's own placeholder answers the question in
    words, and a busy answer means wait.
    """


class Dispatch:
    #: One in-episode re-acquire is the bound the fix plan allows.
    RENDERER_REACQUIRE_RETRIES = 1

    def __init__(self, output, key, *, thread=THREAD, scoped_input=False, standing=False):
        from PIL import Image, ImageOps

        self.image = Image
        self.image_ops = ImageOps
        self.window = FreeBuffWindow()
        self.user = self.window.user
        self.user.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        self.user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        self.user.SetThreadDpiAwarenessContext(-4)
        self.user.WindowFromPoint.argtypes = (wintypes.POINT,)
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        self.user.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.dwm = ctypes.WinDLL("dwmapi")
        self.dwm.DwmGetWindowAttribute.argtypes = (
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        self.output = output
        self.key = key
        # U2: a delivery arrives with a lane reference, and a full session UUID
        # resolves to its canonical row before anything else runs. The row - not
        # the caller's string - supplies the thread, label, project and goal;
        # a launch still names a project slug that has no row yet.
        try:
            thread = lane_for_uuid(thread).thread
        except LaneIdentityError:
            row = LANE_BY_THREAD.get(str(thread or "").strip().lower())
            thread = row.thread if row is not None else thread
        self.thread = thread
        self.scoped_input = scoped_input
        self.standing = standing
        # G7: a launch names a project that has no session yet, so the thread is
        # the project slug and the lane table has no row for it. Everything
        # downstream (control labels, the send's thread comparison) then speaks
        # about that project instead of borrowing another lane's identity.
        self.label, self.text = SESSIONS[thread] if thread in SESSIONS else (thread, "")
        self.project = PROJECT_OF.get(thread, self.label)
        self.goal = (GOAL if thread == THREAD else
                     f"Restart the existing {self.label} FreeBuff session ({thread}) once in place.")
        self.composer_renderer = None
        self.search_renderer = None
        # The boot each handle was bound under (G8): a handle from before a
        # reboot cannot be the renderer of the session that now exists.
        self.composer_boot = None
        self.search_boot = None
        # The verified point each handle was bound to, so a stale handle can be
        # re-acquired from the same geometry instead of guessing again (G3).
        self.composer_point = None
        self.composer_size = None
        #: The composer's text row, measured from its prompt line this run.
        self.composer_text_region = None
        self.search_point = None
        self.search_size = None
        self.allow_navigation = False
        self.phase: object = None
        self.send_deadline = None
        self.send_composer = None
        self.audit = AuditLog(output / "driver.jsonl")
        self.screen = WindowsWindowScreen(self.window, source="windows-freebuff")
        self.driver = Driver(settings=Settings(jev_api_key=key, allow_write=True),
                             vocabulary=VOCABULARY, audit=self.audit)
        self.driver.register_executor(FOCUS.name, self.focus)
        self.driver.register_executor(CLICK.name, self.click)
        self.driver.register_executor(TYPE.name, self.type_text)
        self.driver.register_executor(SEND.name, self.send)
        self.driver.register_executor(QUERY.name, self.query)
        self.driver.register_executor(SCROLL.name, self.scroll)
        self.driver.register_executor(CLEAR.name, self.clear_composer)

    def describe(self, hwnd):
        if not hwnd:
            return "no foreground window"
        return (f"hwnd {hwnd} pid {self.window.pid(hwnd)} "
                f"title {self.window.api.title_of(hwnd)!r}")

    def transient_holder(self, hwnd):
        """Is the foreground holder a console that lives in the temp tree?

        Measured 2026-11-23: a scheduler starts the standing watch every two
        minutes from a temp venv, and its console window takes the foreground
        for a few seconds before exiting. That holder is the driver's own
        machinery, so it may be displaced. Any other window is the owner's
        surface and is never taken.
        """
        if not hwnd:
            return False
        title = self.window.api.title_of(hwnd) or ""
        roots = (os.environ.get("TEMP"), os.environ.get("TMP"), os.environ.get("LOCALAPPDATA"))
        if not any(root and root.casefold() in title.casefold() for root in roots):
            return False
        # The console host owns the window (measured: Windows Terminal hosts it
        # in another process), so the class varies; the title is the stable
        # fact and names the temp interpreter that was launched.
        buffer = ctypes.create_unicode_buffer(64)
        self.user.GetClassNameW(hwnd, buffer, 64)
        console = buffer.value.casefold() in {"consolewindowclass", "cascadia_hosting_window_class",
                                              "pseudoconsolewindow"}
        return console or title.strip().casefold().endswith("python.exe")

    def probe_control_row(self):
        """Read the deliver surface once, without input, for a held sensor fault.

        F-HOLD-RELEASE-01. A hold filed as ``ui-unreadable:control-row-unattributed``
        names a reading, not a permanent state. This probe takes exactly that
        reading again - ``measure_surface`` on a fresh frame, no click and no
        type - and answers one question: does the control-row strip still carry
        text that cannot be attributed to the input? An unattributed row is NOT
        readable, so ``reads`` is false and the hold stands.
        """
        frame = self.frame("probe-surface")
        reading = self.measure_surface(frame)
        unattributed = (reading.get("composer") == "occupied"
                        and reading.get("band_source") == "control-row")
        verdict = {"check": "control-row-unattributed",
                   "reads": not unattributed,
                   "unattributed": bool(unattributed),
                   "composer": reading.get("composer"),
                   "band_source": reading.get("band_source"),
                   "control": reading.get("control"),
                   "at": datetime.now(timezone.utc).isoformat()}
        self.audit.append("verification", step_id="probe-surface",
                          reads=verdict["reads"], composer=verdict["composer"],
                          band_source=verdict["band_source"])
        try:
            (Path(self.output) / "surface.json").write_text(
                json.dumps(verdict, sort_keys=True), encoding="utf-8")
        except (OSError, TypeError):
            pass
        print(f"Platform state: probe-surface {json.dumps(verdict, sort_keys=True)}")
        return verdict

    def require_foreground(self, attempts=6, timeout=8.0):
        """FreeBuff must hold the foreground; obtain and prove it before giving up.

        The measured holder of a lost foreground was a transient temp console
        (the standing watch), so one observation that FreeBuff is not in front
        is not a reason to park a lane. Every executor path re-asserts and
        re-proves the foreground here; a standing run reclaims only a verified
        transient console and refuses from any other surface.
        """
        hwnd = self.window.require_window()
        started = time.monotonic()
        deadline = started + timeout
        for attempt in range(1, attempts + 1):
            current = self.window.api.foreground()
            if current == hwnd:
                return hwnd
            # Name the holder: an unnamed park cannot be resolved from its evidence.
            self.audit.append("escalation", step_id=f"foreground-{attempt}", expected=hwnd,
                              holder=current, holder_detail=self.describe(current))
            # A standing run never takes the foreground from an owner surface
            # (the guard is a proof, not a preference); the holder it may
            # reclaim is a verified transient console.
            if self.standing and not self.transient_holder(current):
                break
            if not self.emit_local_input(activate_exact, hwnd, self.window.api.foreground):
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.6)
                continue
            time.sleep(0.5)
            if self.window.api.foreground() == hwnd:
                self.audit.append("verification", step_id="foreground-obtained", attempt=attempt,
                                  holder=current, holder_detail=self.describe(current),
                                  age_seconds=round(time.monotonic() - started, 3))
                return hwnd
            if time.monotonic() >= deadline:
                break
        current = self.window.api.foreground()
        # F-FOREGROUND-01: measured 2026-12-01T20:53:27Z (identify-scroll-1),
        # Chrome held the foreground and this raised RuntimeError, which the
        # runner files as "parked" and the streak reads as a reset. Nothing was
        # typed and the owner's focus was never taken, so the duty is owed, not
        # failed: Deferred (rc 75) makes the watch retry on the next still tick.
        raise Deferred(f"FreeBuff is not the foreground window; held by {self.describe(current)}")

    def hold_for_owner(self, step, where):
        """G1: genuine owner input HOLDS the episode; it does not park it.

        The guard stays (the driver never fights the owner), but the first
        mouse move no longer terminates a staged, verified send: the episode
        waits for a quiet window and then resumes unattended. Only a wait past
        the hold limit parks, and that park names itself.
        """
        from .windows_freebuff_watch import wait_for_quiet_window

        self.audit.append("hold", step_id=step,
                          reason=f"owner activity {where}; waiting for a quiet window")
        if not wait_for_quiet_window():
            raise RuntimeError(f"held for owner activity, timed out {where}")

    def focus(self, action, params):
        hwnd = self.window.require_window()
        if params["title"] not in (TITLE, self.window.title):
            raise RuntimeError("the requested window title differs")
        if self.standing:
            from .windows_freebuff_watch import desktop_idle

            if not desktop_idle():
                self.hold_for_owner("focus", "before taking FreeBuff focus")
        if not self.emit_local_input(activate_exact, hwnd, self.window.api.foreground):
            raise RuntimeError("Windows did not grant exact FreeBuff foreground")
        self.require_foreground()

    def compositor_bounds(self):
        hwnd = self.require_foreground()
        rect = wintypes.RECT()
        if self.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)):
            raise RuntimeError("could not read FreeBuff compositor bounds")
        return rect

    def renderer_point(self, params):
        hwnd = self.require_foreground()
        rect = self.compositor_bounds()
        width, height = params["size"]
        if abs(rect.right - rect.left - width) > 2 or abs(rect.bottom - rect.top - height) > 2:
            raise RuntimeError("FreeBuff compositor geometry changed after capture")
        px, py = params["point"]
        if not (0 <= px < width and 0 <= py < height):
            raise RuntimeError("the proposed click is outside the verified frame")
        x, y = rect.left + px, rect.top + py
        hit = self.user.WindowFromPoint(wintypes.POINT(x, y))
        if not hit or self.user.GetAncestor(hit, 2) != hwnd:
            raise RuntimeError("the click point is obstructed by a different window")
        name = ctypes.create_unicode_buffer(128)
        self.user.GetClassNameW(hit, name, len(name))
        if name.value != "Chrome_RenderWidgetHostHWND":
            raise RuntimeError("the verified point did not land in the FreeBuff renderer")
        return hit, x, y

    def click(self, action, params):
        hit, x, y = self.renderer_point(params)
        client = wintypes.POINT(x, y)
        if not self.user.ScreenToClient(hit, ctypes.byref(client)):
            raise RuntimeError("could not convert the click into renderer coordinates")
        packed = (client.x & 0xFFFF) | ((client.y & 0xFFFF) << 16)
        for message, keys in ((0x0200, 0), (0x0201, 1), (0x0202, 0)):
            if self.require_foreground() != self.user.GetAncestor(hit, 2):
                raise RuntimeError("the FreeBuff renderer changed before the click")
            if not self.post_renderer_input(hit, message, keys, packed):
                raise RuntimeError(f"renderer rejected click message (Win32 {ctypes.get_last_error()})")
            time.sleep(0.05)
        if params["control"] == f"{self.label} composer":
            self.composer_renderer = hit
            self.composer_boot = boot_marker()
            self.composer_point = tuple(params["point"])
            self.composer_size = tuple(params["size"])
        if params["control"] == "Search chats field":
            self.search_renderer = hit
            self.search_boot = boot_marker()
            self.search_point = tuple(params["point"])
            self.search_size = tuple(params["size"])

    @staticmethod
    def emit_local_input(emit, *args):
        from .windows_freebuff_watch import control_path, guard_local_control

        # The STOP writer takes this same lock. Only one bounded native input
        # call runs under it; no network checks or input loops hold the lock.
        with osal.audit_path_lock(str(control_path()), timeout=3):
            guard_local_control()
            return emit(*args)

    def post_renderer_input(self, handle, message, wparam, lparam):
        return self.emit_local_input(self.user.PostMessageW, handle, message, wparam, lparam)

    def renderer_alive(self, handle):
        """Is this handle still the renderer in the FreeBuff foreground window?"""
        if not handle:
            return False
        try:
            return self.user.GetAncestor(handle, 2) == self.require_foreground()
        except (OSError, ValueError):
            return False

    def reacquire_renderer(self, role):
        """Re-bind a renderer from its last verified point, or refuse by label."""
        point = self.composer_point if role == "composer" else self.search_point
        size = self.composer_size if role == "composer" else self.search_size
        if not point or not size:
            raise RendererLost(
                f"renderer-reacquire-exhausted: no verified point was recorded for the "
                f"{role} renderer")
        try:
            hit, _x, _y = self.renderer_point({"point": list(point), "size": list(size)})
        except RuntimeError as error:
            raise RendererLost(
                f"renderer-reacquire-exhausted: the {role} renderer could not be "
                f"re-acquired ({error})") from error
        setattr(self, f"{role}_renderer", hit)
        setattr(self, f"{role}_boot", boot_marker())
        self.audit.append("renderer-reacquired", step_id=f"{role}-renderer",
                          point=list(point), size=list(size))
        return hit

    def renderer_boot_changed(self, role):
        """Was this role's renderer bound under a different boot? (G8)

        Unknown either side is not evidence: only two known, different markers
        prove the reboot, and only that proof refuses the old handle.
        """
        bound = getattr(self, f"{role}_boot", None)
        current = boot_marker()
        return bool(bound and current and bound != current)

    def with_renderer(self, role, handle, operation):
        """Run ``operation(handle)``; one re-acquire and retry when it goes stale."""
        handle = handle or (self.composer_renderer if role == "composer" else self.search_renderer)
        if self.renderer_boot_changed(role):
            # The handle predates a reboot: refuse it by name and re-bind from
            # the recorded point instead of spending the stale-retry budget on
            # a renderer that cannot come back.
            self.audit.append("renderer-stale-boot", step_id=f"{role}-renderer",
                              bound=getattr(self, f"{role}_boot", None),
                              boot=boot_marker())
            return operation(self.reacquire_renderer(role))
        try:
            return operation(handle)
        except RuntimeError as error:
            if not renderer_lost(error):
                raise
            self.audit.append("renderer-stale", step_id=f"{role}-renderer",
                              reason=str(error)[:200])
        fresh = self.reacquire_renderer(role)
        try:
            return operation(fresh)
        except RuntimeError as error:
            if not renderer_lost(error):
                raise
            raise RendererLost(
                f"renderer-reacquire-exhausted: the {role} renderer went stale again "
                f"after one re-acquire ({error})") from error

    def type_text(self, action, params):
        # Persist intent before input; only a matching post-action observation
        # can establish ownership of a complete or partially typed draft.
        if params["text"] != self.text:
            raise RuntimeError("the text differs from the approved continuation")
        self.verify_composer_session()
        proof, reading = self.composer_write_proof(focused=True)
        if str(getattr(self, "composer_renderer", "")) != proof.binding.get("renderer"):
            raise RuntimeError("composer-write-renderer-changed-before-typing")
        if reading != "":
            raise RuntimeError("composer-write-refused: input changed before typing")
        proof.start()
        self._composer_posted = 0
        try:
            return self._type_text_impl(action, params)
        finally:
            time.sleep(0.3)  # posted characters need a render before read-back
            self._observe_composer_write(self._composer_posted, proof.binding)

    def _type_text_impl(self, action, params):
        hit = self.composer_renderer
        for index, character in enumerate(self.text, start=1):
            if not self.renderer_alive(hit):
                raise RuntimeError("the verified composer renderer is no longer available")
            # WM_CHAR takes UTF-16 units. A newline here is content; the later
            # submit action is the only place a Return key may be dispatched.
            encoded = character.encode("utf-16-le")
            for offset in range(0, len(encoded), 2):
                unit = int.from_bytes(encoded[offset:offset + 2], "little")
                if not self.post_renderer_input(hit, 0x0102, unit, 1):
                    raise RuntimeError("the verified FreeBuff composer refused a character")
            self._composer_posted = index

    def record_send_receipt(self, step):
        """Item-12: the send writes its own receipt; a standing send needs it.

        Measured 2026-12-01: the standing duty `dyn-7304230745-315608d2` was
        held on `ui-unreadable:control-row-unattributed` because delivery had to
        be proven by reading the composer again. The receipt proves the act from
        the act itself - pin, thread, prompt digest, submit channel - so a send
        is never counted on a surface that could not be read, and a send that
        cannot produce a stamped receipt is refused by name instead.
        """
        digest = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        channel = "return-key" if getattr(self, "_arrow_free_submit", False) else "arrow"
        record = send_receipt(thread=self.thread, pin=live_pin(), prompt_sha256=digest,
                              channel=channel)
        self.send_receipt_record = record
        path = Path(self.output) / f"{SEND_RECEIPT_PREFIX}{self.thread}.json"
        try:
            path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n",
                            encoding="utf-8")
        except (OSError, TypeError) as error:
            self.audit.append("escalation", step_id=f"{step}-receipt-write",
                              reason=str(error)[:200])
            if self.standing:
                raise RuntimeError(f"send-receipt-unwritable: {error}") from error
            return record
        # Verified against the live pin, not against the receipt's own copy: a
        # receipt that stamps a pin the bytes do not carry proves nothing.
        ok, why = verify_send_receipt(record, pin=live_pin(), thread=self.thread,
                                      prompt_sha256=digest)
        self.audit.append("verification", step_id=f"{step}-send-receipt", ok=ok,
                          reason=why[:200], pin=record["pin"][:12], channel=channel)
        if not ok and self.standing:
            raise RuntimeError(why)
        return record

    def send(self, action, params):
        if params["thread"] != self.thread or params["text"] != self.text:
            raise RuntimeError("the thread or text differs from the approved continuation")
        if self.standing:
            if self.thread in {THREAD, VISION_THREAD}:
                self.verify_session_identity()
            else:
                self.verify_active_session()
            fresh = self.frame("send-executor-fresh")
            if not composer_unchanged(self.send_composer, fresh.crop(COMPOSER)):
                raise RuntimeError("the standing composer changed after approval")
            busy = self.turn_running(fresh)
            if busy is None:
                # A0: unreadable is its own refusal, named; it is never read as
                # a released lane and never folded into "busy".
                raise RuntimeError(
                    f"lane unreadable: {LANE_UNREADABLE}; the standing send "
                    "refuses an unknown composer by name")
            if busy:
                raise RuntimeError("the standing composer changed after approval")
        if self.send_deadline is None or time.monotonic() > self.send_deadline:
            # The executor's own identity pass can outlive the window the caller
            # armed (measured 2026-11-27, dyn-7229793962: prepared, staged, exact
            # read-back, identity, arrow measured, then "the verified send window
            # expired before input" twice over). A fresh, unchanged composer is a
            # stronger statement than elapsed time, so it re-anchors the window
            # here too; anything else still refuses by name.
            recheck = self.frame("send-window-recheck")
            if (self.send_composer is None
                    or not composer_unchanged(self.send_composer, recheck.crop(COMPOSER))):
                raise RuntimeError("the verified send window expired before input")
            self.audit.append("escalation", step_id="send-window-reanchor",
                              reason="the executor's identity pass outlasted the window; the composer re-read unchanged")
            self.send_deadline = time.monotonic() + 60
        submit_mode = params.get("submit") or "arrow"
        if submit_mode not in SEND_SUBMIT_MODES:
            raise RuntimeError(
                f"unknown submit mode {submit_mode!r}: a send submits with "
                f"{' or '.join(SEND_SUBMIT_MODES)}")
        if submit_mode == "return-key":
            # item 12 step 3b: submit with the Return key and verify by the
            # composer reading empty again - the same two facts queue_submit
            # accepts, and the only ones available when the arrow is invisible.
            keyboard = osal._WindowsInputApi()
            self._consume_composer_write(focused=True)
            self.emit_local_input(keyboard.type_text, "\n")
            submit_deadline = time.monotonic() + 8.0
            submit_probes = 1
            last = self.measure_surface(self.frame("arrow-free-submit-before"))
            while time.monotonic() < submit_deadline:
                time.sleep(0.5)
                last = self.measure_surface(self.frame("arrow-free-submit-verify"))
                submit_probes += 1
                if last.get("composer") == "empty":
                    self.audit.append("verification", step_id="arrow-free-submit",
                                      state="sent", probes=submit_probes,
                                      warm=last.get("warm"),
                                      at=datetime.now(timezone.utc).isoformat())
                    return None
            raise RuntimeError("the Return-key submit left the composer occupied; "
                               "no send was verified")
        self._consume_composer_write()
        self.click(action, params)

    def query(self, action, params):
        from .windows_freebuff_watch import guard_control_plane

        guard_control_plane()
        if (params["thread"] != self.thread or params["text"] != self.session_name
                or params["control"] != "Search chats field"):
            raise RuntimeError("search parameters differ from the approved session")
        typed = 0

        def query_on(renderer):
            nonlocal typed
            while typed < len(self.session_name):
                if not self.renderer_alive(renderer):
                    raise RuntimeError("the verified search renderer changed")
                if not self.post_renderer_input(renderer, 0x0102, ord(self.session_name[typed]), 1):
                    raise RuntimeError("FreeBuff refused a search character")
                typed += 1
            return renderer

        self.search_renderer = self.with_renderer("search", self.search_renderer, query_on)

    def act(self, step, action, params):
        from .windows_freebuff_watch import desktop_idle, guard_approval, guard_control_plane, note_driver_input

        if self.standing:
            guard_approval()
            if not desktop_idle():
                self.hold_for_owner(step, "before input")
        else:
            guard_control_plane()
        grant = Consent(True, action.name, params, by=f"operator:freebuff-{self.thread}")
        result = self.driver.executor.execute(action.name, params, consent=grant, step_id=step)
        # Our own input must not read back as owner activity on the next guard.
        # Imported here, not under `standing`: a non-standing dispatch (the
        # clear/recovery path) crashed with UnboundLocalError on every act
        # (measured 11:34Z by the operator clear experiment).
        note_driver_input()
        if not result.ok:
            raise RuntimeError(f"{step}: {result.detail}")
        if action.name == SEND.name:
            self.record_send_receipt(step)

    def frame(self, step):
        try:
            capture, elapsed, attempts = bounded_capture(
                lambda: self.screen.capture_isolated(
                    Target("existing FreeBuff desktop", GUI), self.output / f"{step}.png"))
        except RuntimeError as error:
            raise RuntimeError(f"{step}: {error}") from error
        if capture.payload is None:
            raise RuntimeError(f"{step}: capture produced no payload")
        (self.output / f"{step}.png").write_bytes(capture.payload)
        self.audit.append("capture", step_id=step, **capture.summary(),
                          foreground=self.window.api.foreground() == self.window.handle,
                          capture_seconds=round(elapsed, 3), capture_attempts=attempts)
        return self.image.open(io.BytesIO(capture.payload)).convert("RGB")

    def ask(self, step, frame, questions, *, region):
        left, top, right, bottom = region
        if not (0 <= left < right <= frame.width and 0 <= top < bottom <= frame.height):
            raise RuntimeError(f"{step}: the required crop falls outside the captured window")
        image = frame.crop(region)
        if max(image.size) < 200:
            image = image.resize((image.width * 4, image.height * 4))
        data = io.BytesIO()
        image.save(data, format="PNG")
        fitted, why = osal.prepare_image_bytes(data.getvalue())
        if fitted is None:
            raise RuntimeError(f"{step}: {why}")
        assets = {"frame": {"type": "image", "format": "png",
                            "data_base64": base64.b64encode(fitted).decode("ascii")}}
        started = time.monotonic()
        response = transport.call_service(
            SYSTEM_ONE_URL, questions, headers={"Authorization": f"Bearer {self.key}"},
            timeout=10, body_extra={"state": {"goal": self.goal, "screen": "frame"},
                                    "model": "jev-1.14.0"},
            assets=assets, images_enabled=True)
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        if not response.ok:
            raise RuntimeError(f"{step}: {response.outcome}: {response.detail}")
        payload = response.payload or {}
        answers = payload["answers"]
        usage = payload.get("usage")
        self.audit.append("decision", step_id=step, goal=self.goal, model=payload.get("model"),
                          answers=answers, usage=usage, latency_ms=latency_ms)
        return answers

    def yes(self, step, frame, question, *, region):
        answers = self.ask(step, frame, {"yes": transport.noul(question)}, region=region)
        probability = answers.get("yes", {}).get("noul", 0)
        if not isinstance(probability, (int, float)) or not 0.9 <= probability <= 1:
            raise RuntimeError(f"{step}: Jev target confidence was {probability}, requires 0.90")

    def choose(self, step, frame, question, choices, *, region, threshold=0.9):
        answers = self.ask(step, frame, {"choice": transport.choice(question, choices)},
                           region=region)
        choice = answers.get("choice", {})
        selected = choice.get("choice")
        probability = choice.get("probabilities", {}).get(selected, 0)
        if selected not in choices or not isinstance(probability, (int, float)):
            raise RuntimeError(f"{step}: malformed Jev choice")
        if not threshold <= probability <= 1:
            raise RuntimeError(f"{step}: Jev choice {selected!r} confidence was {probability}")
        return selected

    def locate_exact_text(self, step, frame, label, region, *, whole=False, with_bounds=False, scale=3):
        left, top, right, bottom = region
        crop = frame.crop(region).resize(((right - left) * scale, (bottom - top) * scale))
        # Windows OCR resolves files by absolute path only.
        path = (self.output / f"{step}-ocr.png").resolve()
        self.image_ops.invert(self.image_ops.grayscale(crop)).save(path)
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                   str(Path(__file__).with_name("windows_ocr_exact.ps1")),
                   "-Path", str(path), "-Label", label]
        if whole:
            command.append("-WholeText")
        result = osal.run(command, timeout=8)
        if not result.ok:
            raise RuntimeError(f"{step}: exact OCR label {label!r} was not verified")
        point = json.loads(result.stdout)
        xy = [left + round(point["x"] / scale), top + round(point["y"] / scale)]
        self.audit.append("extraction", step_id=step, source="windows-ocr",
                          exact_label=label, point=xy)
        if with_bounds:
            bounds = [round(value / scale) + origin for value, origin in
                      zip(point["bounds"], (left, top, left, top), strict=True)]
            return xy, bounds
        return xy

    def probe_liveness(self, probes=3, gap=0.4):
        """Is this lane running a turn right now? The composer answers.

        #295 item 3: repo stillness is not lane liveness. A stopped priority
        lane with work still owed looks exactly like a quiet repository, so the
        standing restart has to read the lane's own send control: a live turn
        paints its stop disc, a stopped lane its arrow. An unreadable control is
        reported as such and never counted as a stop, because restarting into an
        unknown composer is worse than waiting a tick.
        """
        states = []
        for _ in range(max(1, int(probes))):
            frame = self.frame("lane-liveness")
            states.append(self.control_running(frame))
            if states[-1] is not None:
                break
            time.sleep(gap)
        if any(state is True for state in states):
            verdict = "running"
        elif states and states[-1] is False:
            verdict = "idle"
        else:
            verdict = "unreadable"
        record = {"thread": self.thread, "state": verdict, "probes": len(states),
                  "at": datetime.now(timezone.utc).isoformat()}
        output = getattr(self, "output", None)
        try:
            if output is not None:
                (output / "liveness.json").write_text(
                    json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            pass
        return record

    def open_lane(self):
        frame = self.frame("before-focus")
        self.yes("identify-freebuff", frame,
                 "Does the image contain the clearly printed word Freebuff beside a white logo?",
                 region=(65, 55, 285, 130))
        self.act("foreground", FOCUS, {"title": TITLE})
        frame = self.frame("foreground")
        self.require_foreground()
        self.yes("identify-lane1", frame, f"Is the exact {LANE} visible?",
                 region=(80, 590, 350, 690))
        point = self.locate_exact_text("locate-lane1", frame, "Lane 1", (128, 638, 300, 686))
        self.act("open-lane1", CLICK, {"control": LANE, "point": point, "size": list(frame.size)})
        time.sleep(0.7)
        frame = self.frame("lane1-open")
        self.verify_lane(frame)

    def read_roster(self, step, frame, region):
        """OCR one candidate list: the printed text and where its first word starts."""
        left, top, right, bottom = region
        crop = frame.crop(region)
        crop = crop.resize((crop.width * 2, crop.height * 2))
        path = (self.output / f"{step}-roster.png").resolve()
        self.image_ops.invert(self.image_ops.grayscale(crop)).save(path)
        result = osal.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                           str(Path(__file__).with_name("windows_ocr_exact.ps1")),
                           "-Path", str(path), "-ReadLines"], timeout=15)
        if not result.ok:
            raise RuntimeError(f"{step}: the roster OCR could not be read")
        rows = []
        for line in json.loads(result.stdout).get("lines") or []:
            words = line.get("words") or []
            label = (line.get("text") or "").strip()
            if not words or not label:
                continue
            rows.append({"text": label,
                         "x": left + min(word["x"] for word in words) / 2,
                         "y": top + min(word["y"] for word in words) / 2,
                         "x1": left + max(word["x"] for word in words) / 2 + 12})
        self.audit.append("extraction", step_id=f"{step}-roster", rows=len(rows),
                          texts=[row["text"] for row in rows][:16])
        return rows

    @classmethod
    def identity_of(cls, rows):
        """The roster's rows as an order-free identity set.

        Lanes start and finish while the list is open, so the same rows move;
        identity is what the census must agree on, geometry is what a click
        must re-prove immediately before it lands.
        """
        return tuple(sorted(cls._norm(row["text"]) for row in rows))

    @classmethod
    def identities_compatible(cls, previous, current):
        """Whether two censuses read the same rows, allowing OCR slips.

        Geometry alone is not enough: a different row can occupy the same slot
        (measured: a whole roster changing under one stationary position), while
        the OCR engine also re-reads a stationary row differently ("Kalshi Paper
        Bumd" vs "Kalshi Paper Burndc V").
        """
        if previous == current:
            return True
        if not previous or not current or len(previous) != len(current):
            return False
        return all(SequenceMatcher(None, left, right).ratio() >= 0.7
                   for left, right in zip(previous, current))

    def settled_roster(self, step, region, attempts=6):
        """A roster two consecutive censuses agree on, or a refusal naming both."""
        previous = None
        previous_identity = None
        previous_rows = []
        rows = []
        frame = self.frame(f"{step}-0")
        for attempt in range(1, attempts + 1):
            rows = self.read_roster(f"{step}-{attempt}", frame, region)
            # Settling is about where the rows ARE: the OCR engine alternates
            # icons and truncations on a stationary list (measured: "Kalshi
            # Paper Bumd" vs "Kalshi Paper Burndc V" on one unchanged row), so
            # comparing text can never settle and comparing geometry can.
            current = tuple(round(row["y"] / 2) for row in rows)
            identity = self.identity_of(rows)
            if (rows and previous is not None and same_rows(previous, current)
                    and self.identities_compatible(previous_identity, identity)):
                self.audit.append("verification", step_id=f"{step}-settled", rows=len(rows),
                                  censuses=attempt, settled_by="geometry",
                                  texts=[row["text"] for row in rows][:16])
                return frame, rows
            previous = current
            # A live lane reorders the list while it renders (measured: the
            # SCM walk never settled in five censuses while other lanes moved).
            # The same rows in a different order is a usable census as long as
            # every click re-proves its own row in a fresh frame. An empty read
            # is never a census: the app re-renders with an empty sidebar for a
            # while (measured R17: three empty censuses "settled" during a
            # reload and the selection probe then refused a correct click).
            if (attempt >= 3 and rows and previous_identity is not None
                    and identity == previous_identity and len(rows) == len(previous_rows)):
                self.audit.append("verification", step_id=f"{step}-settled", rows=len(rows),
                                  censuses=attempt, settled_by="identity",
                                  texts=[row["text"] for row in rows][:16])
                return frame, rows
            previous_identity = identity
            previous_rows = rows
            time.sleep(0.7)
            frame = self.frame(f"{step}-resettle-{attempt}")
        raise RuntimeError(f"{step}: the roster did not settle in {attempts} censuses; "
                           f"last rows: {[row['text'] for row in rows][:12]}")

    @staticmethod
    def _norm(text):
        return "".join(character for character in text.casefold() if character.isalnum())

    @classmethod
    def _row_norm_forms(cls, text):
        forms = {cls._norm(text)}
        head, _, tail = text.strip().partition(" ")
        if len(head) <= 3 and tail:
            forms.add(cls._norm(tail))
        # The last character of a clipped title is the least reliable one the
        # engine reads. One walk censused the same physical row as "Carrier
        # Census Verifica•" and "Carrier Census Verificaø" (measured
        # 2026-11-28, dyn-7232458803): _norm drops the bullet but keeps ø, so
        # that single row counted as two rivals, the exactly-one-rival pick
        # refused, and send spent its whole 480 s budget walking the list.
        # A trailing non-ASCII glyph is an artefact of the clip edge, never
        # part of a name.
        forms |= {cls._trim_glyph_tail(form) for form in forms if form}
        return {item for item in forms if item}

    @staticmethod
    def _trim_glyph_tail(form):
        """Drop trailing non-ASCII characters the engine added at the clip edge."""
        while form and not form[-1].isascii():
            form = form[:-1]
        return form

    @property
    def session_name(self):
        """The name the app prints for this session: its title, or our label.

        A property rather than a stored field so a lane whose title differs is
        found by every path that matches or types a name, including the harness
        doubles that set only ``thread`` and ``label``.
        """
        return SESSION_TITLES.get(str(getattr(self, "thread", "") or ""), self.label)

    @classmethod
    def row_matches(cls, text, label):
        """Exact title, or the same row read through OCR slips and sidebar clipping.

        Real rows read "Kalshi Paper Bumdown V" for "Kalshi Paper Burndown"
        (the engine joins rn into m) and are cut off at the sidebar edge, so a
        prefix rule cannot work. A long shared opening plus a high similarity
        over the clipped length can; ambiguity is still refused downstream by
        requiring exactly one matching row.
        """
        wanted = cls._norm(label)
        # Rows carry their status glyph into the OCR text ("B Lane 1",
        # "Ra Kalshi Paper Burndown"), so the leading one-to-three character
        # token is not part of the name - without this, a short label like
        # "Lane 1" could never match its own row at all (measured, l5).
        candidates = cls._row_norm_forms(text)
        _, _, tail = text.strip().partition(" ")
        if not wanted or not any(candidates):
            return False
        if wanted in candidates:
            return True
        # A row that OPENS with the configured name is that name (its tail is
        # the app's own longer title); this is what lets a short label match
        # "Ra Lane 2 Waist Composition Mission Brief".
        for name in (text.strip(), tail):
            if name and name.casefold().startswith(label.strip().casefold()):
                return True
        for seen in candidates:
            if len(seen) < 10:
                continue
            common = 0
            for left, right in zip(seen, wanted):
                if left != right:
                    break
                common += 1
            if common < 6:
                continue
            if wanted.startswith(seen):
                return True
            window = wanted[:len(seen)] if len(seen) <= len(wanted) else wanted
            if SequenceMatcher(None, seen, window).ratio() >= 0.85:
                return True
        return False

    @classmethod
    def heading_name(cls, text):
        """Which project heading this row is, if it is one.

        Headings carry the project's icon glyph into the OCR text ("B GitHub"),
        so the leading one-to-three character token is stripped exactly as
        row_matches does for session titles. "harness CLOUD" and "Harness" are
        distinct headings and must never collapse into one another.
        """
        normed = cls._norm(text)
        for name in PROJECT_HEADINGS:
            if normed == cls._norm(name):
                return name
        head, _, tail = text.strip().partition(" ")
        if len(head) <= 3 and tail:
            for name in PROJECT_HEADINGS:
                if cls._norm(tail) == cls._norm(name):
                    return name
        return None

    @classmethod
    def project_of_row(cls, rows, row):
        """The project heading above a row in this frame, or None if offscreen."""
        heading = None
        for candidate in sorted(rows, key=lambda item: item["y"]):
            if candidate["y"] > row["y"] + 2:
                break
            name = cls.heading_name(candidate["text"])
            if name:
                heading = name
        return heading

    @classmethod
    def session_candidates(cls, rows, label, project):
        """Rows that are the session, and the project heading if it collided.

        The app names a project and a chat alike (measured: heading
        "B SCMessenger", chat "SCMessenger"). The heading carries the icon
        glyph into the OCR text; the chat does not, so a prefixed row that
        reads as a heading is the section, never the session.
        """
        found, heading = [], None
        has_exact_heading = any(cls.heading_name(row["text"]) == project for row in rows)
        for row in rows:
            row_project = cls.project_of_row(rows, row)
            if row_project != project and (
                    has_exact_heading or not cls._in_project(row_project, project)):
                continue
            if not cls.row_matches(row["text"], label):
                continue
            if cls.heading_name(row["text"]) and row["text"].strip() != label.strip():
                heading = row
                continue
            found.append(row)
        if len(found) > 1:
            # Prefix rivals are distinct chats, not clipped copies of this one
            # (measured: the SCMessenger project holds "SCMessenger", "SCMessenger
            # Audit Lar", "SCMessenger Fresh Re", "SCMessenger Bumdown Tc", "Ra
            # SCMessenger Fast Mode Pc"). The row whose title IS the label wins;
            # any other tie is still refused.
            exact = [row for row in found
                     if row["text"].strip() == label.strip()
                     or cls._norm(row["text"].partition(" ")[2] or "") == cls._norm(label)]
            if len(exact) == 1:
                found = exact
        return found, heading

    @classmethod
    def scoped_row(cls, rows, row, label, project):
        """Is this row the configured session, in its own project?

        Title alone is not identity: the app has a CLOUD "Lane 1" and a LOCAL
        "Lane 1", and the 19:30Z receipt read the CLOUD row green for the local
        lane. A row with no visible heading above it is unscoped and refused.
        """
        return (cls.row_matches(row["text"], label)
                and cls.project_of_row(rows, row) == project)

    def scroll(self, action, params):
        """Scroll the renderer read-only: hover, then one wheel step."""
        hit, x, y = self.renderer_point(params)
        client = wintypes.POINT(x, y)
        if not self.user.ScreenToClient(hit, ctypes.byref(client)):
            raise RuntimeError("could not bind the scroll point to the renderer")
        hover = (client.x & 0xFFFF) | ((client.y & 0xFFFF) << 16)
        if not self.post_renderer_input(hit, 0x0200, 0, hover):
            raise RuntimeError("the renderer rejected the hover")
        packed = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        if not self.post_renderer_input(hit, 0x020A, (params["delta"] & 0xFFFF) << 16, packed):
            raise RuntimeError("the renderer rejected scrolling")

    def relocated_click(self, step, label):
        """Click a row that moved after its census: re-census, then click where it is."""
        frame, rows = self.settled_roster(f"{step}-relocate", SIDEBAR, attempts=4)
        found, _ = self.session_candidates(rows, label, self.project)
        if not found:
            lane_row = self._lane_row_in(rows, label)
            found = [lane_row] if lane_row is not None else []
        if len(found) != 1:
            raise RuntimeError(f"{step}: the row moved and was not uniquely relocatable "
                               f"({len(found)} matches, label {label!r})")
        row = found[0]
        point = [round((row["x"] + row["x1"]) / 2), round(row["y"] + 8)]
        self.act(f"{step}-relocated", CLICK,
                 {"control": f"session row {label}", "point": point,
                  "size": list(frame.size)})
        self.audit.append("action", step_id=f"{step}-relocated", row=row["text"],
                          reason="the census row moved; re-located by text")
        return row

    def click_exact_row(self, step, frame, row):
        """Click one row already chose from a settled census."""
        point = [round((row["x"] + row["x1"]) / 2), round(row["y"] + 8)]
        scope = (round(row["x"] - 6), round(row["y"] - 4),
                 round(row["x1"] + 6), round(row["y"] + 20))
        fresh = self.frame(f"{step}-readback")
        if fresh.crop(scope).tobytes() != frame.crop(scope).tobytes():
            return self.relocated_click(step, row["text"])
        self.act(step, CLICK, {"control": f"session row {row['text']}", "point": point,
                               "size": list(frame.size)})
        return row

    def lane_selected(self, step, wait=0):
        """Is this lane the app's selected session? The band first, then its title.

        The selection band is what the sidebar paints for the selected row, and
        this theme does not always paint one. Measured 2026-12-03
        (dyn-7266893401-315608d2): after a renderer reload the picker clicked
        `Lane 1`, the band never read as selected, and prepare refused
        `the clicked row did not become this lane's selected session` on a
        session the app had in fact opened - so the lane could never be
        re-established and every retry parked on the same line.

        The transcript pane's own title is the app stating which session it is
        showing, and the reload branch already trusts it (`open_tab_matches`).
        A click is proven by either reading; a row's text alone never proves it,
        and a refusal is only raised when both readings fail.
        """
        if self.selected_label_matches(wait=wait):
            return True
        try:
            titled = self.open_tab_matches(f"{step}-open-tab")
        except RuntimeError as error:
            # A probe that cannot read the pane is not the app saying the lane is
            # closed: it is recorded, and the band reading stands as the verdict.
            self.audit.append("escalation", step_id=f"{step}-title-probe",
                              reason=str(error)[:200])
            titled = False
        if titled:
            self.audit.append("verification", step_id=f"{step}-selected-by-title",
                              label=self.label,
                              source="the open session title, where the theme paints no band")
            return True
        return False

    def _click_proven_lane_row(self, step, frame, rows, name):
        """Click a session row only when it is the lane and the app selects it.

        A settled roster can still carry the project's own heading (its icon
        glyph is not always read), and a click on a heading collapses a section
        instead of selecting a session. Measured 2026-12-01
        (liveness-20261201-173847-2ae32937): the pick clicked `SCMessenger`
        while the lane row read `Ra Driver Manager Unr`; the click never became
        the selected session and prepare then refused on the exact-route guard.
        That refusal is right, but the picker reported success for the click that
        caused it. Now a click succeeds only when the census binds exactly one
        session row and the app's own selection becomes this lane; otherwise it
        is a refusal and no further click is issued from it.
        """
        found, heading = self.session_candidates(rows, name, self.project)
        if len(found) != 1:
            self.audit.append("escalation", step_id=f"{step}-refused",
                              reason=f"{name!r} is not one provable session row "
                                     f"({len(found)} candidates); no click issued",
                              label=self.label, heading=bool(heading))
            return False
        row = found[0]
        self.click_exact_row(step, frame, row)
        time.sleep(1.2)
        if not self.lane_selected(f"{step}-selection", wait=8):
            self.audit.append("escalation", step_id=f"{step}-unproven-selection",
                              reason="the clicked row did not become this lane's "
                                     "selected session; no further click",
                              row=row["text"], label=self.label)
            return False
        self.audit.append("verification", step_id=f"{step}-proven",
                          row=row["text"], label=self.label)
        return True

    def click_roster_row(self, step, frame, rows, label):
        matches = [row for row in rows if self.row_matches(row["text"], label)]
        if len(matches) > 1:
            # The app names a chat the same as its project (measured: the
            # SCMessenger project heading and one chat both read "SCMessenger").
            # The heading carries the project's icon glyph into the OCR text,
            # the chat does not, so exactly one plain row is the unique match.
            plain = [row for row in matches if row["text"].strip() == label.strip()]
            if len(plain) == 1:
                self.audit.append("verification", step_id=f"{step}-unique-plain",
                                  row=plain[0]["text"], rivals=len(matches))
                matches = plain
        if len(matches) != 1:
            raise RuntimeError(f"{step}: {label!r} matched {len(matches)} settled rows; "
                               f"roster: {[row['text'] for row in rows][:14]}")
        row = matches[0]
        point = [round((row["x"] + row["x1"]) / 2), round(row["y"] + 8)]
        scope = (round(row["x"] - 6), round(row["y"] - 4),
                 round(row["x1"] + 6), round(row["y"] + 20))
        fresh = self.frame(f"{step}-readback")
        if fresh.crop(scope).tobytes() != frame.crop(scope).tobytes():
            return self.relocated_click(step, row["text"])
        self.act(step, CLICK, {"control": f"session row {row['text']}", "point": point,
                               "size": list(frame.size)})
        return row

    def selection_band(self, gray, x, y, *, above=40, below=30, run=8, floor=38, contrast=12):
        """Does a selection band cover this row, read from the band's own fill?

        Measured 2026-11-24 on claim 7124952240: the app paints a uniform
        brighter fill (47 against a 24 background) across the selected row, and
        the old probe compared one pixel eight rows below the OCR baseline with
        one twenty-six above it. The band sat a few pixels off that assumption,
        so a visibly selected Lane 1 (archived frame, 47/47/47 across the band)
        read as no selection at all and prepare parked on identity.

        The band is read where only the fill exists - the row's left padding,
        left of the first glyph - as a vertical run of bright pixels. Glyph
        strokes cannot produce the run, so an unselected row stays dark there.
        """
        if x < 0 or x >= gray.width:
            return False
        column = [(row, gray.getpixel((x, row))) for row in range(max(0, y - above),
                                                                 min(gray.height, y + below))]
        if not column:
            return None
        values = [value for _, value in column]
        if max(values) < floor or max(values) - min(values) < contrast:
            return None
        longest = current = 0
        start = best_start = None
        for row, value in column:
            if value >= floor:
                current += 1
                if start is None:
                    start = row
                if current > longest:
                    longest, best_start = current, start
            else:
                current, start = 0, None
        if longest < run or best_start is None:
            return None
        return best_start + longest / 2

    def highlighted_row(self, frame, rows):
        """The row whose own text the selection band is centred on.

        The band's centre is measured, not assumed: OCR row geometry can be a
        text top, a baseline or a centre, and the earlier fixed-offset probe
        read a visibly selected row as unselected for exactly that reason. Two of
        three sample columns must agree, and the band has to sit within about
        half a row of the row's own baseline.
        """
        gray = frame.convert("L")
        best = None
        for row in rows:
            x0, y0 = round(row["x"]), round(row["y"])
            centres = [centre for centre in
                       (self.selection_band(gray, x0 - gap, y0) for gap in (6, 10, 14))
                       if centre is not None]
            close = [centre for centre in centres if abs(centre - y0) <= 18]
            if len(close) < 2:
                continue
            distance = min(abs(centre - y0) for centre in close)
            if best is None or distance < best[0]:
                best = (distance, row)
        return best[1] if best else None

    @classmethod
    def clipped_row(cls, text, label):
        """Is this row the lane's own title, cut off by the sidebar edge?

        The app clips at whatever width it has, and the engine then misreads the
        last letter of the cut: the same row reads "Carrier Census Verificav" on
        one page and "Carrier Census Verifica" on the next. Both are shorter
        readings of THIS title, so similarity over the clipped window is the
        test, not a literal prefix. A different chat that merely opens with the
        name ("SCMessenger Audit Lar" for "SCMessenger") is longer than the
        name and is refused by the length bound.
        """
        wanted = cls._norm(label)
        seen = cls._norm(text)
        if not wanted or len(seen) < 10 or len(seen) >= len(wanted):
            return False
        return SequenceMatcher(None, seen, wanted[:len(seen)]).ratio() >= 0.9

    @classmethod
    def same_clipped_row(cls, left, right, label):
        """Two readings of ONE clipped title, not two chats that share an opening."""
        if not (cls.clipped_row(left, label) and cls.clipped_row(right, label)):
            return False
        first, second = cls._norm(left), cls._norm(right)
        if first == second:
            return True
        if abs(len(first) - len(second)) > 2:
            return False
        return SequenceMatcher(None, first, second).ratio() >= 0.9

    @classmethod
    def exact_session_title(cls, text, label):
        """Is this row's title exactly the lane, not a heading or a rival?

        Measured on the SCMessenger project: heading 'B SCMessenger', the lane
        'SCMessenger', and four chats that only OPEN with the name. Only the
        plain row whose title is the label qualifies.
        """
        stripped = text.strip()
        if stripped == label.strip():
            return True
        return cls._norm(stripped.partition(" ")[2] or "") == cls._norm(label)

    def _selection_proof(self, frame, rows):
        """Read the app's own selection as this lane, or say what it read instead.

        Returns ``(row, source)`` when the selection is positively this lane's
        exact row in the pinned project, else ``(None, reading)`` so the caller
        can record why the bind did not land.
        """
        row = self.highlighted_row(frame, rows)
        exacts = [candidate for candidate in rows
                  if (self.exact_session_title(candidate["text"], self.session_name)
                      or self.clipped_row(candidate["text"], self.session_name))
                  and self._in_project(self.project_of_row(rows, candidate), self.project)]
        # Keep the census that decided this proof: a parked deliver phase
        # leaves no audit file, so the receipt's detail is the only channel
        # (measured 2026-12-02 10:56:14Z, dispatch 7270029324, which parked
        # on "could not be bound" with no reading to tell an unread sidebar
        # from a missing highlight).
        self._selection_reading = {
            "highlighted": row["text"] if row else None,
            "lane_rows": [candidate["text"] for candidate in exacts][:4],
            "headings": sorted({self.project_of_row(rows, candidate) or "<none>"
                                for candidate in rows})[:4],
            "census": len(rows),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if row is None:
            return None, "no highlighted row in this census"
        # A project heading and one chat can share a name (SCMessenger); the
        # chat is always the lower of the two rows, so the selection must be
        # the lowest exact title in this project, never the heading.
        lowest = max(exacts, key=lambda candidate: candidate["y"]) if exacts else None
        if lowest is not None and row["y"] == lowest["y"]:
            return row, "the lowest exact title under its project heading"
        if lowest is not None:
            return None, (f"the app's selection {row['text']!r} is not the lowest exact "
                          "title in this project")
        heading = self.project_of_row(rows, row)
        if heading is None:
            # The heading can sit outside the frame while the selected row is
            # still visible (measured 2026-11-27, dyn-7226817360, which is why
            # selected_label_matches reads the row's own name then). The Disk
            # Audit bind demanded a readable heading and refused its own open
            # lane: dispatch 7270029324 parked deliver three times on "could not
            # be bound" while the app's selection was the lane itself. Without a
            # heading the row's exact title decides, and only when nothing else
            # in the frame carries that name.
            if ((self.exact_session_title(row["text"], self.session_name)
                 or self.clipped_row(row["text"], self.session_name))
                    and self._no_rival_for_name(rows, row)):
                return row, "heading outside the frame; no rival row carries this name"
            return None, (f"the selection {row['text']!r} is not this lane's exact "
                          "title and its project heading is outside the frame")
        return None, (f"the selection {row['text']!r} is under {heading!r}, "
                      f"not {self.project!r}")

    def selected_exact_session(self, wait=8, reanchor=False):
        """Prove the lane from the app's own selection when no route is exposed.

        Chromium publishes no route on this window (measured 2026-11-24: three
        structure reads returned nothing after a clean selection), so the
        selection is the primary source. It must be this lane's exact title
        inside the pinned project; a project heading or a title that merely
        opens with the name is refused. A heading that has scrolled out of the
        frame is not a missing project, so the row's own name then decides, by
        the same measured rule ``selected_label_matches`` already applies.

        ``reanchor`` adds one bounded, read-only walk of the project list when
        the in-frame census cannot see the selection at all, so a list scrolled
        away from a lane that stayed open still proves the app's own highlight
        instead of refusing a live lane. Identity is still only ever the app's
        selected row: a walk that finds nothing refuses.
        """
        deadline = time.monotonic() + wait
        why = "no census was read"
        while True:
            try:
                frame, rows = self.settled_roster("selected-exact-probe", SIDEBAR, attempts=5)
            except RuntimeError as error:
                # A census that could not settle is not a verdict on the click:
                # the app can be re-rendering. Retry until the wait is spent.
                self.audit.append("escalation", step_id="selected-exact-probe",
                                  reason=str(error))
                why = f"no settled census ({error})"
                if time.monotonic() >= deadline:
                    self._selection_reading = {"census": "unreadable",
                                               "detail": str(error)[:160],
                                               "at": datetime.now(timezone.utc).isoformat()}
                    break
                time.sleep(1.2)
                continue
            row, why = self._selection_proof(frame, rows)
            if row is not None:
                self.audit.append("verification", step_id="selected-exact-session",
                                  row=row["text"], project=self.project, source=why)
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.8)
        if not reanchor:
            return False
        found = self.find_highlighted_row()
        if found is not None and (self.exact_session_title(found["text"], self.session_name)
                                  or self.clipped_row(found["text"], self.session_name)):
            self.audit.append("verification", step_id="selected-exact-session",
                              row=found["text"], project=self.project,
                              source="bounded highlight walk")
            return True
        self.audit.append("escalation", step_id="selected-exact-session",
                          reason="the app's own selection could not be read as this lane",
                          last_reading=why,
                          walked=found["text"] if found is not None else None,
                          thread=self.thread, project=self.project)
        return False

    def selection_reading(self):
        """The last selection proof's own readings, named in a refusal.

        The deliver phase keeps no audit file when it parks, so its receipt
        detail is the evidence a reader gets. Naming the census, the highlighted
        row, the lane rows and the visible project headings turns "could not be
        bound" into a fact the next cure can be aimed at.
        """
        reading = getattr(self, "_selection_reading", None) or {}
        return (f"highlighted={reading.get('highlighted')!r} "
                f"lane_rows={reading.get('lane_rows')} "
                f"headings={reading.get('headings')} "
                f"census={reading.get('census')} "
                f"detail={reading.get('detail') or ''}")

    def selected_label_matches(self, wait=0):
        deadline = time.monotonic() + wait
        while True:
            try:
                frame, rows = self.settled_roster("selected-row-probe", SIDEBAR, attempts=5)
            except RuntimeError as error:
                # Same rule as the exact probe: an unsettled census is not the
                # app saying the click failed.
                self.audit.append("escalation", step_id="selected-row-probe", reason=str(error))
                if time.monotonic() >= deadline:
                    return False
                time.sleep(1.2)
                continue
            row = self.highlighted_row(frame, rows)
            # A highlighted row whose reading is this lane's own title cut off by
            # the sidebar is this lane: after the click the list re-renders
            # narrower and the selected row reads "Carrier Census Ver V" while the
            # title is "Carrier Census Verification Mission" (measured
            # 2026-11-28, dyn-7238342289). A different chat is refused because its
            # reading is not a truncated form of THIS title.
            if row and self._is_lane_row(row["text"]):
                project = self.project_of_row(rows, row)
                # The lane lives under the cloud/local variant on this box
                # (measured 2026-11-27, dyn-7226574169: the selected row read
                # "Ra Lane 2" under "harness CLOUD"). Demanding the exact
                # heading here rejected the lane that was already open, so the
                # query phase re-walked the list and refused a live lane. Same
                # binding as the census: exact heading, then the project family.
                if project == self.project or self._same_project_family(project, self.project):
                    self.audit.append("verification", step_id="selected-row", row=row["text"],
                                      project=project)
                    return True
                if project is None and self._no_rival_for_name(rows, row):
                    # The heading can sit outside the frame while the selected
                    # row is visible (measured 2026-11-27, dyn-7226817360: the
                    # probe read "Ra Lane 2" with no heading, so no project could
                    # be compared and the open lane was refused twice). Without a
                    # heading the row's own name decides, and only when nothing
                    # else in the frame carries it.
                    self.audit.append("verification", step_id="selected-row-unbound",
                                      row=row["text"],
                                      reason="heading outside the frame; no rival row carries this name")
                    return True
                # A highlighted same-titled row in another project is the
                # false-green defect, not this lane.
                self.audit.append("escalation", step_id="selected-row-project", row=row["text"],
                                  project=project, expected=self.project)
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.8)

    def _is_lane_row(self, text):
        """Does this reading name this lane, whole or clipped by the sidebar?"""
        return self.row_matches(text, self.session_name) \
            or self.clipped_row(text, self.session_name)

    def _no_rival_for_name(self, rows, row):
        """Is the selected row the only row in this frame carrying its name?"""
        here = (row.get("x"), row.get("y"))
        for candidate in rows:
            if (candidate.get("x"), candidate.get("y")) == here:
                continue
            if self._is_lane_row(candidate["text"]):
                return False
        return True

    def reloaded(self, frame):
        """Has the renderer thrown its session away and landed on a new chat?

        Measured 2026-11-23: mid-phase the app replaces the session view with a
        blank "What can I help build?" page - the draft vanishes, the sidebar
        censuses empty, and the accessibility tree goes quiet. That greeting is
        the app stating its own state, so it is the detector.

        Measured 2026-12-03 (dyn-7266893401-315608d2, attempt 18:43:17Z,
        ``prepare-reload-detect.png``): the probe used to read the composer's
        own placeholder in (640, 930)-(1300, 1000) as a second reload signal.
        This window draws its prompt line at y 971-1018, so the placeholder sat
        inside that crop and an EMPTY composer - the state every prepare is in
        before the draft is staged - read as "the renderer reloaded". The frame
        it declared reloaded carried the lane's own chat tab, its highlighted
        sidebar row and its whole conversation on screen; the driver then went
        to re-open an open lane, could not prove the click, and refused
        delivery as "prepare: the app reloaded and 'Lane 1' could not be
        re-opened from the project session list".

        The placeholder is not evidence of a reload on any geometry: the app
        draws it on every healthy window before a draft exists, and a draft is
        what hides it. Only the greeting page is the app stating that it threw
        the session away, so only the greeting is read.
        """
        lines = self.read_lines("reload-greeting", frame, RELOAD_GREETING_REGION)
        reading = self._norm(" ".join(lines))
        if reading and self._norm(RELOAD_GREETING) in reading:
            self.audit.append("extraction", step_id="reload-greeting-reading",
                              text=reading[:160])
            return True
        return False

    def stable_window(self, step, seconds=25, attempts=12):
        """Wait for a window that has finished re-rendering.

        A reloaded app answers with an empty sidebar for a while. Nothing may be
        selected or typed until the roster is non-empty and two consecutive
        censuses agree, which is the same two-census rule the order requires.
        """
        deadline = time.monotonic() + seconds
        previous = None
        rows = []
        frame = self.frame(f"{step}-0")
        for attempt in range(1, attempts + 1):
            rows = self.read_roster(f"{step}-{attempt}", frame, SIDEBAR)
            current = tuple(round(row["y"] / 2) for row in rows)
            if rows and previous is not None and same_rows(previous, current):
                self.audit.append("verification", step_id=f"{step}-stable", rows=len(rows),
                                  censuses=attempt)
                return frame, rows
            if time.monotonic() >= deadline:
                break
            previous = current
            time.sleep(1.0)
            frame = self.frame(f"{step}-{attempt}-resettle")
        raise RuntimeError(f"{step}: the window did not reach a stable roster in {seconds}s "
                           f"(last census {len(rows)} rows)")

    def _selection_proves_lane(self, wait=4):
        """Read-only identity proof for the session that is selected now.

        Evidence, strongest first: the app's own route naming the pinned
        thread; the transcript pane's title matching this lane exactly; then the
        settled exact selection under this lane's project when the accessibility
        tree publishes no route (measured 2026-11-24: three structure reads
        returned nothing after a clean selection). None is a model confidence,
        and a route naming a different thread is not proof.
        """
        routes = self.routes()
        if routes:
            pinned = PINNED_UUIDS.get(self.thread) or lookup_local_session_uuid(self.thread)
            wanted = str(pinned or self.thread).casefold()
            return "route" if len(routes) == 1 and routes[0].casefold() == wanted else None
        if self.open_tab_matches("rebind-open-tab"):
            return "open-tab"
        if self.selected_exact_session(wait=wait):
            return "selection"
        return None

    def verify_composer_session(self):
        """Prove the live lane without navigation or draft-derived identity."""
        if not self._selection_proves_lane():
            raise RuntimeError("composer-write-session-not-proved")
        self.require_foreground()

    def rebind_lane(self, step, wait=4):
        """Re-bind this lane from its own evidence, not from one row click.

        Measured 2026-12-03 19:1xZ: after the app reloaded, the clicked row did
        not become this lane's selected session and ``prepare`` parked with
        "could not be re-opened from the project session list". The name row is
        only one route, and a click that does not prove the lane is not a
        verdict. Each evidence route runs in cost order and a failed proof
        moves to the next: unique prefix, the app's own search panel, the
        session-list census, the lane's recorded content markers, then the
        pinned thread UUID in the app's route. The first route whose result
        PROVES the lane wins; several failing proofs are one named refusal.

        Returns the evidence that bound the lane, or None.
        """
        proof = self._selection_proves_lane(wait=wait)
        if proof:
            self.audit.append("verification", step_id=f"{step}-rebind",
                              source="already-selected", proof=proof)
            return "already-selected"
        ladder = (
            ("unique-prefix", self.navigate_by_unique_prefix),
            ("panel-exact", self.navigate_by_panel_exact),
            ("session-list", self.navigate_by_session_list),
            ("content-markers", self.identify_by_content),
            ("pinned-route", self.identify_by_route),
        )
        attempted = []
        for name, route in ladder:
            attempted.append(name)
            try:
                clicked = route()
            except RuntimeError as error:
                self.audit.append("escalation", step_id=f"{step}-rebind-{name}",
                                  reason=str(error))
                continue
            if not clicked:
                self.audit.append("extraction", step_id=f"{step}-rebind-{name}",
                                  picked=False)
                continue
            proof = self._selection_proves_lane(wait=wait)
            if proof:
                self.audit.append("verification", step_id=f"{step}-rebind-{name}",
                                  source=name, proof=proof, attempted=attempted)
                return name
            # A click that does not select this lane is the measured failure,
            # not the end: the reload can leave the name row pointing at a new
            # chat, and content markers or the pinned route still name the lane.
            self.audit.append("escalation", step_id=f"{step}-rebind-{name}",
                              reason="the click did not become this lane's selected "
                                     "session; trying the next evidence route")
        return None

    def reestablish_if_reloaded(self, step):
        """Detect a reload, wait it out, re-open the lane and re-stage the draft.

        This is the cure for the defect that killed Lane 1's proof: the app
        reloaded between the draft check and the click, so the send had nothing
        to send into. Waiting for stability first and re-preparing inside the
        settled window is the only version of the send that is not a race.
        """
        frame = self.frame(f"{step}-reload-detect")
        if not self.reloaded(frame):
            return False
        self.audit.append("escalation", step_id=f"{step}-reload",
                          reason="the renderer reloaded onto a new chat; re-establishing the lane")
        self.stable_window(f"{step}-reload-stable")
        # A greeting page can be drawn while the app is still on the lane it was
        # told to open (measured 2026-12-03: the reopen walked the list, clicked
        # `Lane 1`, and could not prove a selection on a session that was already
        # the open one, because this theme paints no selection band the probe can
        # read). The transcript pane's own title is the stronger proof, so it is
        # asked first: a lane that is already open needs re-anchoring, not a new
        # pick that cannot be proven.
        if self.open_tab_matches(f"{step}-reload-open-tab"):
            self.audit.append("verification", step_id=f"{step}-reload-already-open",
                              label=self.label)
            self.recovering = True
            try:
                self.prepare_draft()
            finally:
                self.recovering = False
            return True
        allowed = self.allow_navigation
        self.allow_navigation = True
        try:
            evidence = self.rebind_lane(step)
        finally:
            self.allow_navigation = allowed
        if evidence is None:
            raise RuntimeError(
                f"{step}: the app reloaded and {self.label!r} could not be re-bound from its own "
                "evidence (unique prefix, search panel, session list, lane markers, pinned route)")
        self.audit.append("verification", step_id=f"{step}-reopened", label=self.label,
                          evidence=evidence)
        self.settle_view(f"{step}-reopened-settle", seconds=25)
        self.recovering = True
        try:
            self.prepare_draft()
        finally:
            self.recovering = False
        return True

    def scroll_by(self, step, frame, point, delta):
        """A scroll step; a compositor change between capture and input is retried.

        A lost foreground is NOT a scroll that failed: it means no input landed at
        all, so every later census reads the same viewport. Measured 2026-11-24 on
        Kalshi (7127830177): every scroll in the run returned "FreeBuff is not the
        foreground window; held by hwnd 1049510 pid 12304 title 'Windows Security'",
        the walk then found identical rosters page after page, and it reported "the
        project session list does not hold 'Kalshi Paper Burndown'" - a misleading
        cause that sends the next reader to the lane instead of to the desktop.
        """
        try:
            self.act(step, SCROLL, {"point": point, "size": list(frame.size), "delta": delta})
            return True
        except RuntimeError as error:
            self.audit.append("escalation", step_id=step, reason=str(error))
            if "not the foreground window" in str(error):
                raise ForegroundLost(str(error)) from error
            return False

    def scroll_sidebar_to_top(self, steps=25):
        """Reach the top of the project list, proven by two censuses that agree.

        Settling is about where the rows ARE, not how the OCR reads them: on a
        stationary list the engine alternates icons and truncations, so text
        equality can never settle. Measured 2026-11-28 on dyn-7230559860, this
        loop spent an entire 480 s search budget scrolling a list that had
        already stopped moving, and the claim parked without searching at all.
        The roster settle already compares geometry (b4f2e40); this does too.
        """
        previous = None
        frame = self.frame("sidebar-top-0")
        for attempt in range(1, steps + 1):
            rows = self.read_roster(f"sidebar-top-{attempt}", frame, SIDEBAR)
            current = tuple(round(row["y"] / 2) for row in rows)
            # Geometry only, and deliberately so. This asks one question - did
            # the scroll move the list? - and text cannot answer it: a running
            # lane's row carries "Working for 32s", which changes every census,
            # so measured 2026-11-28 (dyn-7231719484) this loop scrolled fifty
            # times, settled zero times, and spent the whole search budget.
            if rows and previous is not None and same_rows(previous, current):
                self.audit.append("verification", step_id="sidebar-top-settled",
                                  rows=len(rows), censuses=attempt, settled_by="geometry")
                return frame
            previous = current
            if not self.scroll_by(f"sidebar-top-scroll-{attempt}", frame, [196, 600], 1200):
                frame = self.frame(f"sidebar-top-{attempt}-recapture")
                continue
            time.sleep(0.8)
            frame = self.frame(f"sidebar-top-{attempt}-after")
        return frame

    def advance_sidebar(self, step, frame, deltas=(-240, -900)):
        """Scroll the sidebar down one page, proving the census actually moved.

        Measured (R16): a single -240 wheel step can land on a viewport whose
        rows read identically to the one before it (the app's clipped column
        and the wheel's rounding both absorb small steps), and the walk's
        "same page twice" test then concluded the list had ENDED with the
        SCMessenger section still below it - twice (runs 1620 and 1740). One
        census is evidence of a viewport, never of the list's depth, so the
        step is retried with a larger delta before the end is believed.
        """
        before = self.identity_of(self.read_roster(f"{step}-before", frame, SIDEBAR))
        for index, delta in enumerate(deltas, 1):
            if not self.scroll_by(f"{step}-scroll-{index}", frame, [196, 850], delta):
                frame = self.frame(f"{step}-recapture-{index}")
                continue
            time.sleep(0.9)
            frame = self.frame(f"{step}-after-{index}")
            after = self.identity_of(self.read_roster(f"{step}-after-{index}", frame, SIDEBAR))
            if after and after != before:
                self.audit.append("verification", step_id=f"{step}-advanced",
                                  delta=delta, rows=len(after))
                return frame, True
        self.audit.append("verification", step_id=f"{step}-end",
                          reason="the census stopped changing; this is the end of the list")
        return frame, False

    def walk_session_list(self, pages=20):
        """Walk the project session list page by page until the LIST itself ends.

        Twenty pages is a bound, not the plan: the walk stops when a further
        scroll stops changing the census (R16), so a longer list is censused
        in full and the end is never inferred from one repeated page.

        A page that holds only chats which OPEN with the configured name
        cannot decide which chat a lane is (measured: the SCMessenger project
        holds "SCMessenger", "SCMessenger Audit Lar", "SCMessenger Fresh Re",
        "SCMessenger Bumdown Tc", "Ra SCMessenger Fast Mode Pc"), so a clipped
        candidate is held back and only an exact title is picked on sight.
        """
        frame = self.scroll_sidebar_to_top()
        seen, rivals = [], []
        for page in range(1, pages + 1):
            try:
                frame, rows = self.settled_roster(f"session-list-{page}", SIDEBAR, attempts=5)
            except RuntimeError as error:
                # A page that never settles (the list is reordering under the
                # census) must not end the walk; the next page may settle.
                self.audit.append("escalation", step_id=f"walk-session-list-{page}",
                                  reason=str(error))
                frame, moved = self.advance_sidebar(f"walk-session-list-{page}", frame)
                if not moved:
                    break
                continue
            texts = [row["text"] for row in rows]
            if texts in seen:
                frame, moved = self.advance_sidebar(f"walk-session-list-{page}", frame)
                if not moved:
                    break
                continue
            seen.append(texts)
            matches = [row for row in rows if self.row_matches(row["text"], self.session_name)]
            unrelated = [row["text"] for row in matches
                         if self.project_of_row(rows, row) != self.project]
            if unrelated:
                self.audit.append("escalation", step_id=f"session-list-foreign-{page}",
                                  rows=unrelated[:6], expected=self.project)
            scoped, heading = self.session_candidates(rows, self.session_name, self.project)
            if not scoped and heading is not None:
                # A collapsed project shows its heading and no chats; open it
                # once, then census the same page again.
                try:
                    self.click_exact_row(f"session-list-open-project-{page}", frame, heading)
                    time.sleep(1.0)
                    frame, rows = self.settled_roster(f"session-list-{page}-opened", SIDEBAR,
                                                      attempts=4)
                    scoped, heading = self.session_candidates(rows, self.session_name, self.project)
                    self.audit.append("verification", step_id=f"session-list-open-project-{page}",
                                      opened=True, rows=len(rows))
                except RuntimeError as error:
                    self.audit.append("escalation", step_id=f"session-list-open-project-{page}",
                                      reason=str(error))
            exact = [row for row in scoped
                     if self.exact_session_title(row["text"], self.session_name)]
            if not exact and len(scoped) == 1 and self.clipped_row(scoped[0]["text"],
                                                                   self.session_name):
                # One row under this lane's own project, carrying a clipped form of
                # this lane's title: that is the lane, not a rival. Measured
                # 2026-11-28 on #7238092443: "Carrier Census Verificav" was on the
                # first page while the walk held its later readings as separate
                # chats, scrolled seventeen pages and refused at the end.
                self.click_exact_row(f"session-list-clipped-pick-{page}", frame, scoped[0])
                self.audit.append("verification", step_id=f"session-list-clipped-pick-{page}",
                                  row=scoped[0]["text"], project=self.project, clipped=True)
                return True
            if len(exact) == 1:
                # Click the scoped row itself: the title-only matcher would see
                # the same-titled row in the other project and refuse.
                self.click_exact_row(f"session-list-pick-{page}", frame, exact[0])
                self.audit.append("verification", step_id=f"session-list-pick-{page}",
                                  row=exact[0]["text"], project=self.project)
                return True
            for row in (() if exact else scoped):
                forms = self._row_norm_forms(row["text"])
                if any(forms & self._row_norm_forms(item["text"])
                       or self.same_clipped_row(row["text"], item["text"], self.session_name)
                       for item in rivals):
                    continue
                rivals.append(row)
            if len(scoped) > 1 and not exact:
                self.audit.append("escalation", step_id=f"session-list-ambiguous-{page}",
                                  rows=[row["text"] for row in scoped])
            # Several sections can be collapsed at once, and a single-row click
            # cannot choose between them (measured: 7127392246 aborted the whole
            # walk here on page one). Expand what is visible, then keep walking.
            frame, rows, expanded_sections = self.expand_sections(
                page, frame, rows, "session-list")
            if expanded_sections:
                continue
            frame, moved = self.advance_sidebar(f"session-list-{page}", frame)
            if not moved:
                break
        if len(rivals) == 1:
            # The whole list was censused and exactly one chat opens with this
            # name: the app clipped that one title, and it is the pick.
            self.audit.append("verification", step_id="session-list-clipped-unique",
                              row=rivals[0]["text"], label=self.label)
            return self.click_row_by_text(rivals[0]["text"], pages=pages)
        self.audit.append("escalation", step_id="session-list-census", label=self.label,
                          candidates=[row["text"] for row in rivals][:8],
                          reason="no exact session row in the whole list; not guessing")
        return False

    def routes(self):
        """Whatever routes the app exposes, whatever shape the helper returns.

        Measured: the helper answers `[]` on most handles (dead accessibility
        tree) and a list of routes when the tree is live; it is never assumed
        to be either.
        """
        payload = None
        for attempt in (1, 2, 3):
            try:
                payload = self.read_app_structure()
            except RuntimeError as error:
                self.audit.append("escalation", step_id=f"routes-{attempt}", reason=str(error))
                payload = None
            if payload:
                if attempt > 1:
                    self.audit.append("verification", step_id="routes-retry", attempt=attempt)
                break
            time.sleep(0.7)
        if payload is None:
            return []
        if isinstance(payload, dict):
            items = payload.get("documents") or payload.get("routes") or []
        elif isinstance(payload, list):
            items = payload
        else:
            return []
        return [str(item.get("route") or item.get("url") or item)
                if isinstance(item, dict) else str(item) for item in items]

    def expand_sections(self, page, frame, rows, step, limit=4):
        """Expand every visible section control, the target's own section first.

        Measured 2026-11-24 on dispatch 7127392246 (Kalshi Paper Burndown): the
        sidebar carries one "Show more" per project section, so the first page
        held two, the single-row click refused with "'Show more' matched 2 settled
        rows", and that refusal aborted the ENTIRE session-list walk on page one -
        above the Kalshi-Trader heading the lane lives under. A later page in the
        same run censused "B Kalshi-Trader, Kalshi Paper Burndown" without ever
        getting there through this walk.

        So: every control is expanded in turn (the target project's section first
        when its heading is on the page), each click is coordinate-bound to the row
        already censused, and a control that cannot be clicked is skipped rather
        than ending the walk. Expansion is visibility only - the pick still has to
        prove the lane afterwards.
        """
        controls = [row for row in rows
                    if row["text"].strip() in {"Show more", "More chats"}]
        if not controls:
            return frame, rows, 0
        ordered = sorted(controls,
                         key=lambda row: self.project_of_row(rows, row) != self.project)
        expanded = 0
        for index, control in enumerate(ordered[:limit], start=1):
            try:
                self.click_exact_row(f"{step}-expand-{page}-{index}", frame, control)
            except RuntimeError as error:
                self.audit.append("escalation", step_id=f"{step}-expand-{page}-{index}",
                                  reason=str(error))
                continue
            expanded += 1
            time.sleep(1.0)
            frame = self.frame(f"{step}-{page}-expanded-{index}")
            rows = self.read_roster(f"{step}-{page}-expanded-{index}", frame, SIDEBAR)
        if expanded:
            self.audit.append("verification", step_id=f"{step}-expanded-{page}",
                              controls=len(controls), expanded=expanded)
        return frame, rows, expanded

    def expand_project(self, page, frame, rows, step):
        """Open a collapsed project before censusing its sessions.

        Measured after a reload: the SCMessenger project was collapsed, so its
        sessions were nowhere in the eight censused pages and the lane looked
        absent. "Show more" is the app's own control for that, so it is clicked
        once per page and the page is re-censused.
        """
        expand = next((row for row in rows
                       if row["text"].strip() in {"Show more", "More chats"}), None)
        if expand is None:
            return frame, rows
        try:
            self.click_exact_row(f"{step}-expand-{page}", frame, expand)
        except RuntimeError as error:
            self.audit.append("escalation", step_id=f"{step}-expand-{page}", reason=str(error))
            return frame, rows
        time.sleep(1.1)
        try:
            return self.settled_roster(f"{step}-{page}-expanded", SIDEBAR, attempts=4)
        except RuntimeError as error:
            self.audit.append("escalation", step_id=f"{step}-expand-{page}", reason=str(error))
            return frame, rows

    def query_search_field(self, frame, attempts=2):
        """Focus the search field, type the label, and prove the text landed.

        Measured on claim 7123056197: the click missed the field, the keystrokes
        went nowhere, and the results panel still showed four rows for a
        different query. A stale panel read as a census is worse than a refusal,
        so the field's own text is the proof - type, read it back, and refuse by
        name rather than narrow from a panel the query never reached. A second
        attempt retypes only into an empty field: text this lane did not put
        there is left alone, never typed over.
        """
        wanted = self._norm(self.session_name)
        for attempt in range(1, attempts + 1):
            try:
                point = self.locate_exact_text(f"narrow-search-field-{attempt}", frame,
                                               "Search chats", SEARCH_PLACEHOLDER)
            except RuntimeError:
                # The placeholder can be hidden by a caret; the field's own row
                # is the anchor, and the readback below is what proves focus.
                left, top, _right, bottom = SEARCH_PLACEHOLDER
                point = [left + 40, (top + bottom) // 2]
                self.audit.append("verification", step_id=f"narrow-anchor-{attempt}",
                                  source="field-row anchor, proven by readback")
            self.act(f"narrow-focus-{attempt}", CLICK,
                     {"control": "Search chats field", "point": point,
                      "size": list(frame.size)})
            self.act(f"narrow-query-{attempt}", QUERY,
                     {"thread": self.thread, "text": self.session_name,
                      "control": "Search chats field"})
            time.sleep(1.3)
            frame = self.frame(f"narrow-readback-{attempt}")
            try:
                reading = " ".join(self.read_lines(f"narrow-field-verify-{attempt}",
                                                   frame, SEARCH_PLACEHOLDER))
            except RuntimeError:
                reading = ""
            seen = self._norm(reading)
            if wanted and (
                    wanted in seen
                    or SequenceMatcher(None, wanted, seen).ratio() >= 0.9
                    or (len(seen) >= 12 and len(wanted) > len(seen)
                        and SequenceMatcher(None, wanted[:len(seen)], seen).ratio() >= 0.88)):
                # A one-glyph OCR slip is not foreign text: measured 2026-11-24, the
                # field read 'Kalshi Paper Burndow' for the query this run typed, and
                # the exact test then parked the lane as if someone else had written
                # in the box. The readback keeps its job - it proves the query landed
                # and that this run did not type over another lane's text - while
                # tolerating the same single-glyph error every other exact read here
                # tolerates.
                self.audit.append("verification", step_id="narrow-query-landed",
                                  attempt=attempt, reading=reading[:60],
                                  exact=wanted in seen)
                return frame
            self.audit.append("escalation", step_id=f"narrow-query-{attempt}",
                              reason="the field did not show the query after typing",
                              reading=reading[:60])
            if self._norm(reading):
                raise RuntimeError(
                    "the search field holds text this query did not write "
                    f"({reading[:60]!r}); not typing over it")
            frame = self.frame(f"narrow-retry-{attempt}")
        raise RuntimeError(
            f"the search field never showed the query after {attempts} attempts; "
            "refusing to narrow from a stale results panel")

    def resolve_unique(self, found):
        """Exactly one candidate row, or a named refusal - never a guess."""
        if len(found) > 1:
            # Chats that merely OPEN with this name are rivals, not copies of it
            # (measured: five chats open with "SCMessenger", one IS SCMessenger).
            exact = [(page, name) for page, name in found
                     if name.strip() == self.session_name.strip()
                     or self._norm(name.partition(" ")[2] or "") == self._norm(self.session_name)]
            if len(exact) == 1:
                self.audit.append("verification", step_id="prefix-exact-wins",
                                  row=exact[0][1], rivals=len(found))
                found = exact
        if len(found) != 1:
            self.audit.append("escalation", step_id="prefix-census", label=self.label,
                              candidates=[name for _, name in found][:8], count=len(found),
                              reason="no unique session row for this lane; not guessing")
            return None
        page, name = found[0]
        self.audit.append("verification", step_id="prefix-unique", label=self.label,
                          row=name, page=page)
        return page, name

    def exact_label_rows(self, rows, page, found):
        """Candidates in a search-results panel: rows whose text IS the label.

        No project heading exists in the panel, so a prefix match is only a
        rival chat that opens with the same words; placeholders are not rows.
        Ambiguity is still refused downstream by ``resolve_unique``.
        """
        want = self._norm(self.session_name)
        if not want:
            return found
        for row in rows:
            text = str(row.get("text", "")).strip()
            if not text:
                continue
            seen = self._norm(text).rstrip("-")
            if seen != want and not (len(seen) >= 18 and want.startswith(seen)):
                # The sidebar clips long titles ("Carrier Census Verifica-",
                # measured 2026-11-27). Only a SHORTER form of this lane's own
                # title is that clipping; a longer title that merely opens with
                # the same words is a different chat and is refused here, so
                # resolve_unique never sees it as a candidate.
                continue
            # Every exact row is counted: two rows with one name are two
            # sessions (the app keeps a CLOUD and a LOCAL of one lane), and
            # collapsing them would be the guess this proof exists to prevent.
            found.append((page, row["text"]))
        self.audit.append("verification", step_id="narrow-exact-rows",
                          label=self.label, rows=[r.get("text", "") for r in rows][:8],
                          exact=len(found))
        return found

    @staticmethod
    def _in_project(heading, project):
        """Is this row's heading this lane's project, or its CLOUD/LOCAL twin?"""
        return heading == project or Dispatch._same_project_family(heading, project)

    @staticmethod
    def _same_project_family(heading, project):
        """The app keeps a CLOUD and a LOCAL of one project under two headings.

        Measured 2026-11-27 (standing-20261127-coldlane2c): the roster held the
        row "Lane 2" under "harness CLOUD" while the lane is bound to "Harness",
        so the strict heading check dropped the only row that is the lane.
        """
        if not heading or not project:
            return False
        def norm(value):
            return "".join(character for character in str(value).casefold()
                           if character.isalnum())

        left, right = norm(heading), norm(project)
        if not left or not right:
            return False
        return left == right or left == right + "cloud" or right == left + "cloud"

    def _lane_row_in(self, rows, name):
        """The row that is this lane in one settled frame, by the census's binding.

        The pick leg used to re-derive what the census had already proved, with a
        stricter rule than the census used: it demanded an exact project heading
        even when the census had accepted the cloud/local variant, and it dropped
        the row outright when the heading had scrolled out of the frame. Measured
        2026-11-27 (standing-20261127-coldlane2e): the census resolved "Lane 2"
        under "harness CLOUD" at page 8 and the pick then lost it on every page it
        re-walked, which is how a located lane became a not-found verdict.

        The binding is: an exact heading outranks the variant, the variant counts
        only when nothing exact matched, a heading outside the frame leaves the
        exact text itself, and two rows for one name stay unresolved.
        """
        wanted = self._norm(name)
        exact, family, unbound = [], [], []
        for row in rows:
            if self._norm(row["text"]) != wanted:
                continue
            heading = self.project_of_row(rows, row)
            if heading is None:
                unbound.append(row)
            elif heading == self.project:
                exact.append(row)
            elif self._same_project_family(heading, self.project):
                family.append(row)
        for bucket in (exact, family, unbound):
            if bucket:
                return bucket[0] if len(bucket) == 1 else None
        return None

    def _remember_located(self, frame, rows, texts):
        """Keep the census frame and row that resolved a lane, for the pick.

        The pick must land on the row the census found. Remembering it is what
        makes that checkable instead of assumed: the audit records whether the
        clicked row sits where the census saw it.
        """
        memory = getattr(self, "_located_rows", None)
        if memory is None:
            memory = self._located_rows = {}
        wanted = {self._norm(text) for text in texts}
        for row in rows:
            if self._norm(row["text"]) in wanted:
                memory.setdefault(self._norm(row["text"]), (frame, row))

    def candidates_in(self, rows, page, found):
        """Collect the rows on one page that could be this lane, by identity.

        An exact heading outranks the cloud/local variant: when both surfaces
        carry one lane, the row under the bound heading is the one meant, and the
        other is left alone rather than turning a known lane into an ambiguity.
        """
        exact, family = [], []
        for row in rows:
            if not (self._prefix_matches(row["text"], self.session_name)
                    or self.row_matches(row["text"], self.session_name)):
                continue
            heading = self.project_of_row(rows, row)
            if heading == self.project:
                exact.append(row)
            elif self._same_project_family(heading, self.project):
                family.append(row)
        for row in (exact or family):
            if all(self._norm(row["text"]) != self._norm(name) for _, name in found):
                found.append((page, row["text"]))
        if not exact and family:
            self.audit.append("verification", step_id="project-family-heading",
                              project=self.project, rows=[r["text"] for r in family][:4])
        return found

    def narrow_session_list(self, steps=3):
        """Filter the session list with the app's own search field.

        Measured 2026-11-24T04:48-04:52Z: the exhaustive sidebar walk needed
        eight pages at roughly 30 s each and spent the register's whole 240 s
        bound before it could pick, so no dispatch ever reached its phases. The
        field returns every row whose text carries the label - rivals and
        clipped rows included, which is exactly the set the uniqueness proof
        needs - so the same proof runs over far fewer pages while the bound and
        the no-guessing rule stay as they are. Refuses by name when the field
        itself cannot be located, rather than silently falling back to a walk
        that cannot finish.
        """
        self.require_foreground()
        frame = self.ensure_search_dialog(self.frame("narrow-before-search"))
        # Each phase is its own process, and the query phase has usually already
        # put this label in the field. Typing again would read "Lane 1Lane 1" and
        # match nothing, so the field's own text decides.
        try:
            typed = " ".join(self.read_lines("narrow-field-read", frame, SEARCH_PLACEHOLDER))
        except RuntimeError:
            typed = ""
        if self._norm(self.session_name) and self._norm(self.session_name) in self._norm(typed):
            self.audit.append("verification", step_id="narrow-reused-query",
                              reason="the search field already carries this label")
        else:
            frame = self.query_search_field(frame)
        # Measured on claim 7122996519: the field filters the dialog's result
        # panel, not the sidebar - reading the sidebar after typing returned 54
        # unfiltered rows. The results panel is the narrowed set.
        frame, rows = self.settled_roster("narrowed-results", SEARCH_RESULTS, attempts=3)
        self.audit.append("verification", step_id="narrowed-roster", label=self.label,
                          rows=len(rows), source="search-results panel")
        return frame, rows

    def _prefix_matches(self, text, label):
        """Is this row plausibly the configured lane, allowing app clipping?"""
        seen, wanted = self._norm(text), self._norm(label)
        return bool(seen and wanted and len(wanted) >= 4
                    and (seen.startswith(wanted) or wanted.startswith(seen)))

    def _census_prefix_walk(self, pages=8, found=None):
        """Scroll the whole session list and collect every candidate row.

        Returns (complete, found). ``complete`` is False only when a page could
        not be censused at all, and the caller then refuses rather than
        concluding anything from a partial list. A repeated page ends the walk
        because the list itself ended there.
        """
        found = [] if found is None else found
        frame = self.scroll_sidebar_to_top()
        seen = []
        for page in range(1, pages + 1):
            try:
                frame, rows = self.settled_roster(f"prefix-{page}", SIDEBAR, attempts=4)
            except RuntimeError as error:
                self.audit.append("escalation", step_id="prefix-walk", reason=str(error))
                return False, found
            frame, rows = self.expand_project(page, frame, rows, "prefix")
            texts = [self._norm(row["text"]) for row in rows]
            if texts in seen:
                break
            seen.append(texts)
            found = self.candidates_in(rows, page, found)
            self._remember_located(frame, rows, [name for _, name in found])
            if not self.scroll_by(f"prefix-scroll-{page}", frame, [196, 850], -400):
                frame = self.frame(f"prefix-{page}-recapture")
                continue
            time.sleep(0.9)
            frame = self.frame(f"prefix-{page}-after")
        return True, found

    def navigate_by_unique_prefix(self, pages=8, narrow=None):
        """Open the configured lane when exactly ONE session list row can be it.

        The configured names are ours and the app clips its own rows (measured:
        no row reads "Lane 2", one reads "Lane 2 Waist Composition Mission
        Brief"; none reads "BigEnergyCo", five read "BigEnergyCo ..."). One
        candidate is a pick; several are named and refused, never guessed.

        `narrow=True` restricts the candidate set with the app's search results
        panel first and runs the same exact-wins and one-candidate rules over
        what is left. Unproven live, so it is opt-in: `None` resolves through
        `narrowing_enabled()`, and with no flag the exhaustive walk runs.
        """
        if narrow is None:
            narrow = narrowing_enabled()
        found = []
        if narrow:
            def _close_narrow_modal():
                if hasattr(self, "window") and hasattr(self, "ensure_search_closed"):
                    self.ensure_search_closed(self.frame("narrow-cleanup"))

            try:
                frame, rows = self.narrow_session_list()
                # The results panel carries no project headings, so the
                # heading binding the sidebar walk relies on is unavailable
                # here; identity in the panel is the label itself. Measured
                # 2026-11-27 on standing-20261127-coldlane2b: the panel for
                # "Lane 2" held "Lane 2", "Lane 2 Waist Composition Mission
                # Brief" and "Loading...". The titled chat is a different
                # session and the placeholder is not a row, so an exact-only
                # read picks the lane instead of demanding a unique prefix.
                found = self.exact_label_rows(rows, 1, found)
                picked = self.resolve_unique(found)
                if picked is not None:
                    self.click_roster_row("narrow-pick", frame, rows, picked[1])
                    time.sleep(1.2)
                    if not self.lane_selected("narrow-pick-selection", wait=8):
                        self.audit.append("escalation", step_id="narrow-pick-unproven-selection",
                                          reason="the narrowed row did not become this "
                                                 "lane's selected session; no further click",
                                          row=picked[1], label=self.label)
                        return False
                    return True
                self.audit.append("escalation", step_id="narrow-no-unique-row",
                                  label=self.label,
                                  reason="the narrowed panel held no unique row; a "
                                         "not-found verdict needs the full census")
            except RuntimeError as error:
                self.audit.append("escalation", step_id="narrow-walk", reason=str(error))
            _close_narrow_modal()
            # A3 (2026-11-27): a narrowed pass that cannot pick is not a census.
            # The field misses clipped rows and lookalike families, so the
            # exhaustive scroll walk runs before any not-found verdict is filed.
        ok, found = self._census_prefix_walk(pages, found)
        if not ok:
            return False
        picked = self.resolve_unique(found)
        if picked is None:
            return False
        page, name = picked
        frame = self.scroll_sidebar_to_top()
        # Page boundaries drift between walks (measured: the candidate was one
        # page past where the first walk found it), so the re-walk looks for the
        # row from the top through one page beyond the recorded one.
        for index in range(1, min(page + 2, pages + 1)):
            try:
                frame, rows = self.settled_roster(f"prefix-pick-{index}", SIDEBAR, attempts=6)
            except RuntimeError as error:
                # A re-rendering list is not a reason to lose the pick: the click
                # itself re-captures and refuses if the row moved, so one census
                # is enough evidence to attempt it.
                self.audit.append("escalation", step_id=f"prefix-pick-{index}", reason=str(error))
                frame = self.frame(f"prefix-pick-{index}-single")
                rows = self.read_roster(f"prefix-pick-{index}-single", frame, SIDEBAR)
            row = self._lane_row_in(rows, name)
            if row is not None:
                located = getattr(self, "_located_rows", {}).get(self._norm(name))
                same = bool(located and [located[1].get("x"), located[1].get("y")]
                            == [row.get("x"), row.get("y")])
                self.audit.append("verification", step_id="prefix-pick-census-row",
                                  row=row["text"], census_page=page,
                                  same_position=same)
                return self._click_proven_lane_row("prefix-pick", frame, rows, name)
            if not self.scroll_by(f"prefix-pick-scroll-{index}", frame, [196, 850], -400):
                frame = self.frame(f"prefix-pick-{index}-recapture")
            time.sleep(0.9)
            frame = self.frame(f"prefix-pick-{index}-after")
        self.audit.append("escalation", step_id="prefix-pick", row=name,
                          reason="the candidate row was not on any page when re-walked")
        return False

    def identify_by_content(self, limit=8, deadline=None):
        """Pick the lane whose own transcript carries the marker the order names.

        BigEnergyCo has five sessions that all open with its name, so the name
        cannot choose between them. The transcripts can: the order describes
        `0d7e2f37` as the Codex #466/#467 queue, and a transcript that mentions
        both is that lane. Several or none is a refusal naming the census.
        """
        markers = LANE_MARKERS.get(self.thread, ())
        if not markers:
            return False
        # F-SEARCH-BIND-01: bind the row already on screen first, and never
        # spend a page past the phase's remaining budget. Measured 2026-12-01
        # 20:14:54Z (liveness-20261201-200513-0d7e2f37): this walk read 18
        # unrelated rows a page and scrolled until the 480 s phase budget died.
        visible = self._bind_visible_lane_row()
        if visible is not None:
            return visible
        budget_end = deadline if deadline is not None else time.monotonic() + 240.0
        frame = self.scroll_sidebar_to_top()
        seen, hits = [], []
        for page in range(1, 9):
            if time.monotonic() > budget_end:
                self.audit.append("escalation", step_id="identify-budget",
                                  reason="identify budget spent before the markers were read")
                return False
            try:
                frame, rows = self.settled_roster(f"content-{page}", SIDEBAR, attempts=4)
            except RuntimeError as error:
                self.audit.append("escalation", step_id="content-walk", reason=str(error))
                return False
            frame, rows = self.expand_project(page, frame, rows, "content")
            texts = [self._norm(row["text"]) for row in rows]
            if texts in seen:
                break
            seen.append(texts)
            for row in rows:
                if not self._prefix_matches(row["text"], self.session_name):
                    continue
                if self._norm(row["text"]) in [self._norm(name) for name in hits]:
                    continue
                if limit <= 0:
                    break
                limit -= 1
                try:
                    self.click_exact_row(f"content-{page}-{len(hits)}", frame, row)
                except RuntimeError as error:
                    self.audit.append("escalation", step_id="content-click", reason=str(error))
                    frame = self.frame(f"content-{page}-after")
                    continue
                time.sleep(1.2)
                frame = self.settle_view(f"content-{page}-{len(hits)}-settle", seconds=8)
                lines = self.read_lines(f"content-{page}-{len(hits)}-transcript", frame,
                                        (560, 180, 1720, 900))
                reading = self._norm(" ".join(lines))
                found = all(self._norm(marker) in reading for marker in markers)
                self.audit.append("extraction", step_id=f"content-{page}-{len(hits)}-markers",
                                  row=row["text"], matched=found)
                if found:
                    hits.append(row["text"])
            if not self.scroll_by(f"content-scroll-{page}", frame, [196, 850], -400):
                frame = self.frame(f"content-{page}-recapture")
                continue
            time.sleep(0.9)
            frame = self.frame(f"content-{page}-after")
        if len(hits) != 1:
            self.audit.append("escalation", step_id="content-census", label=self.label,
                              matched=hits[:6], reason="no unique transcript carries the markers")
            return False
        self.audit.append("verification", step_id="content-unique", label=self.label, row=hits[0])
        return self.click_row_by_text(hits[0])

    def click_row_by_text(self, name, pages=20):
        """Re-open one row by its own text, wherever the list now has it.

        F-SELECT-BIND-01: this walker produced the 18-page `pick-*` walk in
        liveness-20261201-190846-2ae32937. It scrolled up to 20 pages while
        `Ra Driver Manager UnV *` sat in the first roster, because its match
        demanded an exact normalized form; the OCR reading never matched and
        select died on its 480 s budget. The visible roster is bound first now,
        with the same census and post-click selection proof as every pick, and
        the per-page match accepts the OCR/clipped readings `row_matches` was
        built for.
        """
        visible = self._bind_visible_lane_row(name)
        if visible is not None:
            return visible
        frame = self.scroll_sidebar_to_top()
        target_forms = self._row_norm_forms(name)
        proj = getattr(self, "project", None)
        for page in range(1, pages + 1):
            try:
                frame, rows = self.settled_roster(f"pick-{page}", SIDEBAR, attempts=6)
            except RuntimeError as error:
                self.audit.append("escalation", step_id="pick-walk", reason=str(error))
                frame = self.frame(f"pick-{page}-single")
                rows = self.read_roster(f"pick-{page}-single", frame, SIDEBAR)
            row = next(
                (item for item in rows
                 if ((self._row_norm_forms(item["text"]) & target_forms)
                     or self.row_matches(item["text"], name)
                     or self.same_clipped_row(item["text"], name, self.session_name))
                 and (not proj or "y" not in item or self.project_of_row(rows, item) in {None, proj})),
                None,
            )
            if row is not None:
                return self._click_proven_lane_row("pick-row", frame, rows, row["text"])
            if not self.scroll_by(f"pick-scroll-{page}", frame, [196, 850], -400):
                frame = self.frame(f"pick-{page}-recapture")
                continue
            time.sleep(0.9)
            frame = self.frame(f"pick-{page}-after")
        return False

    def identify_by_route(self, limit=8, deadline=None):
        """Open candidate sessions until the app's own route names the pinned thread.

        Configured session names are ours; the app's are not always the same
        string (measured: no session is titled "Lane 2", but one is titled
        "Lane 2 Waist Composition Mission Brief"). The route is the only
        identity the app states itself, so an unnamed lane is resolved by
        opening its candidates and reading what the app says it opened.
        """
        wanted = self._norm(self.session_name)
        # F-SEARCH-BIND-01: same visible-row-first bind and bounded walk as
        # identify_by_content (see its docstring for the measured failure).
        visible = self._bind_visible_lane_row()
        if visible is not None:
            return visible
        budget_end = deadline if deadline is not None else time.monotonic() + 240.0
        # Opening a candidate types nothing, so this stays available in the
        # select phase; the callers (search and select) are the ones that run
        # before a draft exists, and send never calls it.
        frame = self.ensure_search_closed(self.frame("identify-before-close"))
        frame = self.scroll_sidebar_to_top()
        seen = []
        for page in range(1, 9):
            if time.monotonic() > budget_end:
                self.audit.append("escalation", step_id="identify-budget",
                                  reason="identify budget spent before the lane was bound")
                return False
            try:
                frame, rows = self.settled_roster(f"identify-{page}", SIDEBAR, attempts=3)
            except RuntimeError as error:
                self.audit.append("escalation", step_id="identify-route", reason=str(error))
                return False
            texts = [self._norm(row["text"]) for row in rows]
            if texts in seen:
                break
            seen.append(texts)
            # The app prints a long title clipped ("Carrier Census Verifica-"),
            # so an exact-title test can never accept it and this walk spent eight
            # pages clicking candidates whose routes the app does not expose at
            # all (measured 2026-11-28, dyn-7230748580). One row matching this
            # lane's title under this lane's own project heading is the same proof
            # the session-list pick uses; two or more is still a refusal.
            scoped_here = [row for row in rows
                           if self.project_of_row(rows, row) == self.project
                           and self.row_matches(row["text"], self.session_name)]
            unique_scoped = len(scoped_here) == 1
            for index, row in enumerate(rows):
                seen_text = self._norm(row["text"])
                # Rows are clipped by the app's own column width (measured:
                # "SCMessenger Audit L"), so a plain substring test misses the
                # very rows this path exists to find.
                if wanted and wanted not in seen_text and not self.row_matches(
                        row["text"], self.session_name):
                    continue
                if seen_text == wanted and self.project_of_row(rows, row) != self.project:
                    # A bare label is also how the app names project headings and
                    # duplicate sessions in OTHER projects; those are still never
                    # clicked blind. But when the exact title sits under this lane's
                    # own project heading it IS the lane: measured 2026-11-24, this
                    # walk censused "B Kalshi-Trader, Kalshi Paper Burndown" and then
                    # skipped its own exact row, so the fleet refused a lane that
                    # was on screen and scoped.
                    continue
                if limit <= 0:
                    return False
                limit -= 1
                try:
                    self.click_exact_row(f"identify-{page}-{index}", frame, row)
                except RuntimeError as error:
                    self.audit.append("escalation", step_id=f"identify-{page}-{index}",
                                      reason=str(error))
                    frame = self.frame(f"identify-{page}-{index}-after")
                    continue
                if seen_text == wanted or (unique_scoped and row in scoped_here):
                    # The title, under this lane's own project heading, is the
                    # pick: measured 2026-11-24, this walk censused exactly that row
                    # for Kalshi and then read an empty route table, which on this
                    # app is the usual answer (dead accessibility tree). Title plus
                    # project scope is the same proof the session-list pick uses,
                    # and prepare still re-proves the lane before any input.
                    self.audit.append(
                        "verification",
                        step_id="identify-exact-scoped" if seen_text == wanted
                        else "identify-scoped-unique",
                        row=row["text"], project=self.project, page=page)
                    return True
                frame = self.frame(f"identify-{page}-{index}-opened")
                routes = self.routes()
                hit = [route for route in routes if self.thread in route]
                if hit:
                    self.audit.append("verification", step_id="identify-route", row=row["text"],
                                      exact_id=hit[0], exposed=routes[:6])
                    return True
                self.audit.append("extraction", step_id=f"identify-{page}-{index}-routes",
                                  row=row["text"], exposed=routes[:6])
            if not self.scroll_by(f"identify-scroll-{page}", frame, [196, 850], -400):
                frame = self.frame(f"identify-{page}-recapture")
                continue
            time.sleep(0.9)
            frame = self.frame(f"identify-{page}-after")
        return False

    def find_highlighted_row(self, pages=8):
        """Find the selected row wherever the project list has it, read-only."""
        frame = self.scroll_sidebar_to_top()
        seen = []
        for page in range(1, pages + 1):
            try:
                frame, rows = self.settled_roster(f"highlight-{page}", SIDEBAR, attempts=3)
            except RuntimeError as error:
                self.audit.append("escalation", step_id="find-highlight", reason=str(error))
                return None
            texts = [self._norm(row["text"]) for row in rows]
            if texts in seen:
                return None
            seen.append(texts)
            row = self.highlighted_row(frame, rows)
            if row and self.project_of_row(rows, row) == self.project:
                return row
            band = frame.crop((SIDEBAR[0], SIDEBAR[1], SIDEBAR[2], SIDEBAR[3] - 10)).tobytes()
            if not self.scroll_by(f"highlight-scroll-{page}", frame, [196, 850], -400):
                frame = self.frame(f"highlight-{page}-recapture")
                continue
            time.sleep(0.9)
            frame = self.frame(f"highlight-{page}-after")
            if frame.crop((SIDEBAR[0], SIDEBAR[1], SIDEBAR[2], SIDEBAR[3] - 10)).tobytes() == band:
                return None
        return None

    def _bind_visible_lane_row(self, name=None):
        """Bind the lane from the roster already on screen, before any scroll.

        F-SELECT-BIND-01: measured 2026-12-01T19:14:59Z
        (liveness-20261201-190846-2ae32937), the first settled roster held
        `B DriverUnificationVerification` + `Ra Driver Manager UnV *`, yet the
        phase walked 18 pages into archived sections and died on the 480 s
        select budget. A row that is on screen is picked here, through the same
        census and post-click selection proof as every other pick.

        True: the lane is picked and the app selected it. False: its own project
        is open but the row is absent - a named refusal, never a walk. None: the
        project heading is not in this roster, so the bounded walk may still find
        it.
        """
        wanted = name or self.session_name
        frame, rows = self.settled_roster("session-list-first", SIDEBAR, attempts=4)
        found, _ = self.session_candidates(rows, wanted, self.project)
        if len(found) == 1:
            return self._click_proven_lane_row("session-list-visible", frame, rows,
                                               found[0]["text"])
        if len(found) > 1:
            self.audit.append("escalation", step_id="session-list-visible-ambiguous",
                              reason="several visible rows match this lane; not guessing",
                              rows=[row["text"] for row in found][:6])
            return False
        exact = [row for row in rows if self.heading_name(row["text"]) == self.project]
        family = [row for row in rows if self._in_project(self.heading_name(row["text"]),
                                                           self.project)]
        headings = exact or family
        heading = headings[0] if len(headings) == 1 else None
        if heading is None:
            return None
        # The lane's project is on screen but collapsed: open it once, re-census,
        # then refuse by name rather than walking the archived tail.
        try:
            self.click_exact_row("session-list-open-own-project", frame, heading)
        except RuntimeError as error:
            self.audit.append("escalation", step_id="session-list-open-own-project",
                              reason=str(error))
            return False
        time.sleep(1.0)
        frame, rows = self.settled_roster("session-list-first-opened", SIDEBAR, attempts=4)
        found, _ = self.session_candidates(rows, wanted, self.project)
        if len(found) == 1:
            return self._click_proven_lane_row("session-list-visible", frame, rows,
                                               found[0]["text"])
        self.audit.append("escalation", step_id="session-list-own-project-empty",
                          reason="the lane's project is open but its session row is "
                                 "not in the roster; refusing instead of walking the "
                                 "archived tail",
                          project=self.project, label=self.label,
                          rows=[row["text"] for row in rows][:12])
        return False

    def navigate_by_session_list(self):
        """Open the lane from the project session list: no dialog, no typing."""
        if self.lane_selected("navigate-session-list-open"):
            self.audit.append("verification", step_id="navigate-session-list", state="already open")
            return True
        try:
            visible = self._bind_visible_lane_row()
        except RuntimeError as error:
            self.audit.append("escalation", step_id="session-list-visible", reason=str(error))
            visible = None
        if visible is not None:
            return visible
        try:
            if not self.walk_session_list():
                self.audit.append("escalation", step_id="navigate-session-list",
                                  reason=f"{self.label!r} is not in the project session list "
                                         "within the bounded walk")
                return False
        except ForegroundLost:
            # Do not convert a lost desktop into a statement about the lane.
            raise
        except RuntimeError as error:
            self.audit.append("escalation", step_id="navigate-session-list", reason=str(error))
            return False
        time.sleep(1.2)
        if self.lane_selected("navigate-session-list-pick", wait=8):
            self.audit.append("verification", step_id="navigate-session-list", label=self.label,
                              source="project session list")
            return True
        self.audit.append("escalation", step_id="navigate-session-list",
                          reason="the clicked session row did not become the selected session")
        return False

    def list_only(self):
        """Standup lanes navigate by the session list, never by the dialog.

        The dialog is the last resort in the approved order, and in the filed
        runs it is also the least reliable surface on this app: a toggle that
        closes what it is asked to open, an icon that scrolls out of reach, and
        a result list that shows transcript when the panel is gone. The project
        session list, walked and censused, has been correct every time.
        """
        return self.thread in SESSIONS and self.thread != DISK_THREAD

    def open_search(self):
        frame = self.frame("freebuff-before-search")
        if self.window.api.foreground() != self.window.handle:
            self.verify_freebuff_logo(frame, "identify-freebuff-for-search")
            self.act("search-foreground", FOCUS, {"title": self.window.title})
            frame = self.frame("freebuff-search-foreground")
        self.require_foreground()
        if self.thread == VISION_THREAD and self.standing:
            self.open_vision_seat()
            return
        # Search must try the row already visible before the top-reset can move
        # it offscreen. The shared bind uses the scoped census and selection
        # proof; only a proven selection ends search here. A miss continues into
        # the existing census/fallback paths, which may see rows below the fold.
        try:
            visible = self._bind_visible_lane_row()
        except ForegroundLost:
            raise
        except RuntimeError as error:
            self.audit.append("escalation", step_id="search-visible-bind", reason=str(error))
            visible = None
        if visible:
            return
        # Each claim starts from whatever the previous one left behind. Measured
        # 2026-11-27 (dyn-7227021046): the prior run had scrolled the list deep,
        # the Search icon could not be located, and the panel route that carried
        # the two claims before it was simply unavailable - the phase then spent
        # its budget on an eighteen-page walk. A proven top-of-list state costs
        # one scroll and makes the route choice deterministic.
        try:
            self.scroll_sidebar_to_top()
            self.frame("freebuff-search-reset")
        except RuntimeError as error:
            self.audit.append("escalation", step_id="search-state-reset", reason=str(error))
        # The panel is three steps and the roster walk is minutes; measured
        # 2026-11-27 (standing-20261127-coldlane2b) the walk spent the search
        # phase's whole budget on a lane whose sidebar row is clipped, while the
        # panel returned "Lane 2" itself. Cheap exact route first; the census
        # stays the fallback.
        # The census-bound prefix pick goes first. It is the route that actually
        # selects a lane whose row the app prints clipped: measured five times on
        # 2026-11-28 (dyn-7230285733 search and query; dyn-7231960038 search, query
        # and select), while the page-by-page walk ahead of it burned whole phase
        # budgets - the send phase of dyn-7231960038 reached page twelve and
        # parked without ever sending. The panel and the walk stay as fallbacks
        # for lanes whose row the app prints in full.
        if self.navigate_by_unique_prefix():
            return
        if self.navigate_by_panel_exact():
            return
        if self.navigate_by_session_list():
            return
        if self.list_only():
            if (self.identify_by_content() or self.identify_by_route()):
                return
            raise RuntimeError(f"the project session list does not hold {self.label!r} "
                               "and no candidate exposes this thread's route")
        self.ensure_search_dialog(frame)

    def navigate_by_panel_exact(self):
        """Pick the lane from the app's own search panel when it holds the row.

        Measured 2026-11-27: no sidebar row reads "Lane 2" (the app clips it to
        "Lane 2 Waist Composition Mission Brief"), so the sidebar's exact-row
        rule can never match this lane, and the search phase spent its entire
        budget walking to the same conclusion. The search panel returns "Lane 2"
        as a row of its own, so it is tried first, with the exact-only read, and
        the exhaustive walk remains the fallback it was written to be.
        """
        try:
            frame, rows = self.narrow_session_list()
            found = self.exact_label_rows(rows, 1, [])
            picked = self.resolve_unique(found)
            if picked is None:
                return False
            self.click_roster_row("panel-pick", frame, rows, picked[1])
            time.sleep(1.2)
            return True
        except RuntimeError as error:
            self.audit.append("escalation", step_id="panel-pick", reason=str(error))
            if hasattr(self, "ensure_search_closed"):
                self.ensure_search_closed(self.frame("panel-cleanup"))
            return False

    def ensure_search_dialog(self, frame):
        """Open the session-search dialog, verified, without touching the list.

        The narrowed prefix walk needs this field in whichever phase it runs,
        and each phase is its own process, so the dialog is usually closed by
        then. It is opened here by the same verified Search-icon click open_search
        uses - not by open_search itself, which falls back to walking the whole
        list and would put the 240 s cost straight back.
        """
        if self.dialog_open(frame):
            return frame
        frame = self.ensure_search_closed(frame)
        region = (296, 75, 333, 104)
        left, top, _, _ = region
        for attempt in (1, 2):
            pixels = frame.crop(region).convert("L")
            box = pixels.point(lambda level: 255 if level >= 140 else 0).getbbox()
            if box is None or not (8 <= box[2] - box[0] <= 25 and 8 <= box[3] - box[1] <= 25):
                raise RuntimeError("the verified Search icon outline could not be located")
            point = [left + (box[0] + box[2]) // 2, top + (box[1] + box[3]) // 2]
            self.act(f"open-session-search-{attempt}", CLICK,
                     {"control": "FreeBuff session search", "point": point,
                      "size": list(frame.size)})
            try:
                return self.wait_dialog(True, seconds=8)
            except RuntimeError:
                # A toggle that closed a stale dialog reads the same as one that
                # failed to open it; one more verified click settles which it was.
                self.audit.append("escalation", step_id=f"open-session-search-{attempt}",
                                  reason="the dialog was not open after the click")
                frame = self.frame(f"search-open-retry-{attempt}")
        raise RuntimeError("the search dialog did not open after two verified search clicks")

    def open_vision_seat(self):
        """Inspect the observed GitHub-project row, then require the pinned route."""
        frame = self.ensure_search_closed(self.frame("vision-seat-sidebar"))
        for page in range(1, 7):
            frame, rows = self.settled_roster(f"vision-seat-{page}", SIDEBAR, attempts=4)
            matches = [row for row in rows if self.row_matches(row["text"], self.session_name)]
            if len(matches) > 1:
                raise RuntimeError("more than one visible vision-seat row matched")
            if matches:
                row = matches[0]
                scope = (round(row["x"] - 6), round(row["y"] - 4),
                         round(row["x1"] + 6), round(row["y"] + 20))
                self.yes("vision-seat-row", frame,
                         "Does this label contain the words Vision Driver Standup?", region=scope)
                self.click_exact_row("vision-seat-open", frame, row)
                time.sleep(2)
                self.verify_session_identity()
                return
            if not self.scroll_by(f"vision-seat-scroll-{page}", frame, [196, 850], -400):
                raise RuntimeError("the project sidebar could not advance to the vision seat")
            time.sleep(0.8)
            frame = self.frame(f"vision-seat-after-{page}")
        raise RuntimeError("the vision-seat row was not visible in the bounded project-list walk")

    def wait_dialog(self, open_state, seconds=4):
        """Poll the dialog state until it matches, then return that frame."""
        deadline = time.monotonic() + seconds
        frame = self.frame("dialog-wait")
        while True:
            if self.dialog_open(frame) == open_state:
                return frame
            if time.monotonic() >= deadline:
                state = "open" if open_state else "closed"
                raise RuntimeError(f"the search dialog did not become {state} within {seconds}s")
            time.sleep(0.5)
            frame = self.frame("dialog-wait-again")

    def cross_glyph(self, frame):
        """The dialog's own close control: a small four-cornered X in its header."""
        cross = frame.crop(SEARCH_CLOSE).convert("L").point(lambda level: 255 if level > 160 else 0)
        box = cross.getbbox()
        if not box:
            return False
        x, y, right, bottom = box
        if not (8 <= right - x <= 16 and 8 <= bottom - y <= 16):
            return False
        return all(cross.crop(corner).getbbox() for corner in (
            (x, y, x + 3, y + 3), (right - 3, y, right, y + 3),
            (x, bottom - 3, x + 3, bottom), (right - 3, bottom - 3, right, bottom)))

    def dialog_open(self, frame):
        """The dialog's own text and close control are the state, not a model opinion."""
        if self.cross_glyph(frame):
            return True
        for step, label, region in (("probe-search-placeholder", "Search chats", SEARCH_PLACEHOLDER),
                                    ("probe-search-placeholder-tail", "chats", SEARCH_PLACEHOLDER_TAIL)):
            try:
                self.locate_exact_text(step, frame, label, region)
                return True
            except RuntimeError:
                continue
        return False

    def close_search_if_open(self, frame):
        """Backwards-compatible name for the deterministic dialog reset."""
        return self.ensure_search_closed(frame)

    def ensure_search_closed(self, frame):
        """Reset to a known dismissed dialog state, then re-census until it settles."""
        if not self.dialog_open(frame):
            return frame
        self.audit.append("verification", step_id="search-reset", state="open")
        self.act("close-search-dialog", CLICK, {"control": "FreeBuff search Close",
                                                "point": [1269, 197], "size": list(frame.size)})
        frame = self.wait_dialog(False)
        self.audit.append("verification", step_id="search-reset", state="closed")
        return frame

    def search_for_session(self):
        self.require_foreground()
        if self.list_only():
            if self.selected_label_matches(wait=2):
                self.audit.append("verification", step_id="query-skip",
                                  reason="the target row is already the selected session")
                return
            if (self.navigate_by_session_list() or self.navigate_by_unique_prefix()
                    or self.identify_by_content() or self.identify_by_route()):
                return
            raise RuntimeError(f"the project session list does not hold {self.label!r} "
                               "and no candidate exposes this thread's route")
        if self.selected_label_matches():
            self.audit.append("verification", step_id="query-skip",
                              reason="the target row is already the selected session")
            return
        frame = self.frame("freebuff-before-query")
        if not self.dialog_open(frame):
            # The search phase may have opened the lane from the session list
            # instead, so this phase makes the dialog itself rather than assume it.
            self.audit.append("escalation", step_id="query",
                              reason="no dialog was open; ensuring the lane is open")
            self.open_search()
            if self.selected_label_matches(wait=4):
                return
            frame = self.frame("freebuff-before-query-open")
            if not self.dialog_open(frame):
                raise RuntimeError("the search dialog is not open for the query")
        try:
            point = self.locate_exact_text("locate-search-field", frame, "Search chats",
                                           SEARCH_PLACEHOLDER)
        except RuntimeError:
            frame = self.frame("search-field-caret")
            # A caret can touch the first glyph. Locate the unaffected second word.
            point = self.locate_exact_text("locate-search-field-unobscured", frame, "chats",
                                           SEARCH_PLACEHOLDER_TAIL)
        self.act("focus-search-field", CLICK,
                 {"control": "Search chats field", "point": point, "size": list(frame.size)})
        self.act("query-session", QUERY, {"thread": self.thread, "text": self.session_name,
                                          "control": "Search chats field"})
        time.sleep(1.4)
        self.frame("freebuff-search-results")

    def select_search_result(self):
        self.require_foreground()
        if self.selected_label_matches():
            self.audit.append("verification", step_id="select-skip",
                              reason="the target row is already the selected session")
            return
        # The census-bound prefix pick goes first. It is the route that actually
        # selects a lane whose row the app prints clipped: measured five times on
        # 2026-11-28 (dyn-7230285733 search and query; dyn-7231960038 search, query
        # and select), while the page-by-page walk ahead of it burned whole phase
        # budgets - the send phase of dyn-7231960038 reached page twelve and
        # parked without ever sending. The panel and the walk stay as fallbacks
        # for lanes whose row the app prints in full.
        if self.navigate_by_unique_prefix():
            return
        if self.navigate_by_panel_exact():
            return
        if self.navigate_by_session_list():
            return
        if self.list_only():
            if (self.identify_by_content() or self.identify_by_route()):
                return
            raise RuntimeError(f"the project session list does not hold {self.label!r} "
                               "and no candidate exposes this thread's route")
        frame = self.frame("before-select-session-0")
        if not self.dialog_open(frame):
            # Each phase is its own process: a phase may not assume the one
            # before it left the dialog standing.
            self.audit.append("escalation", step_id="select",
                              reason="the dialog was closed behind this phase; establishing it")
            self.search_for_session()
            if self.selected_label_matches(wait=3):
                return
            frame = self.frame("before-select-session-reopened")
            if not self.dialog_open(frame):
                raise RuntimeError("the search dialog is not open for the selection")
        frame, rows = self.settled_roster("before-select-session", SEARCH_RESULTS)
        try:
            row = self.click_roster_row("select-existing-session", frame, rows, self.label)
        except RuntimeError:
            # No result carries the configured name: the name is ours, not the
            # app's. Let the app's own route say which candidate this thread is.
            if self.identify_by_route():
                return
            raise
        time.sleep(1.5)
        self.frame("existing-session-selected")
        self.audit.append("verification", step_id="select", row=row["text"],
                          source="settled search results")

    def disk_bind_reading(self):
        """Name what the Disk bind actually read, so a refusal is diagnosable.

        The park this replaces said only "could not be bound" three times in a
        row (dispatch 7270029324), which cannot distinguish a dead route tree, a
        census with no highlighted row, a selection under another project, and a
        lane whose title the frame never showed. This reads one settled census
        and states each of those, and mirrors the reading into the audit trail so
        the receipt carries it too. It never raises and never decides anything:
        the refusal itself is fail-closed either way.
        """
        try:
            frame, rows = self.settled_roster("disk-bind-reading", SIDEBAR, attempts=3)
            row = self.highlighted_row(frame, rows)
            headings = [self.heading_name(candidate["text"]) for candidate in rows
                        if self.heading_name(candidate["text"])]
            lanes = [candidate["text"] for candidate in rows
                     if self._is_lane_row(candidate["text"])]
            reading = (f"routes={len(self.routes())}, census={len(rows)} rows, "
                       f"headings={[name for name in headings if name][:4]}, "
                       f"lane rows={lanes[:3]}, "
                       f"highlighted={row['text'] if row is not None else None}, "
                       f"project={self.project!r}")
        except Exception as error:  # noqa: BLE001 - a reading must never mask the refusal
            reading = f"no settled census could be read ({error})"
        try:
            self.audit.append("escalation", step_id="disk-bind-reading", reason=reading,
                              thread=self.thread)
        except Exception:  # noqa: BLE001 - same rule: the refusal outranks the record
            pass
        return reading

    def verify_lane(self, frame):
        self.require_foreground()
        if self.thread != DISK_THREAD:
            # One identity proof for every local lane: the fixed LANE_NAV crop
            # only works while the list happens to be scrolled to it (measured:
            # Lane 1 parked at send with its draft staged and verified when the
            # row had scrolled out of that box).
            self.verify_session_identity()
            return
        if self.thread == DISK_THREAD:
            # Bind Disk Audit to the active session before verifying tab/cache (Codex P1):
            # a global LevelDB UUID hit plus the word 'Disk' can pass while another
            # Disk-labeled session is open.
            sessions = self.routes()
            if sessions:
                matched = [route for route in sessions if self.thread in route]
                if not matched:
                    raise RuntimeError(
                        "the active FreeBuff document does not match Disk Audit (f90f01e9)")
                self.audit.append("verification", step_id="active-session-id", exact_id=matched[0],
                                  exposed=sessions[:8])
            elif not self.selected_exact_session(wait=3, reanchor=True):
                raise RuntimeError(
                    "Disk Audit (f90f01e9) could not be bound to the active session: "
                    + self.disk_bind_reading()
                    + "; proof reading: " + self.selection_reading())
            self.yes("verify-disk-audit-tab", frame,
                     "Does the selected dark tab show the word 'Disk'?",
                     region=(1436, 0, 1551, 60))
            self.require_cached_session("verify-disk-audit-id",
                                        PINNED_UUIDS[DISK_THREAD].encode())
            return
        region = LANE_NAV
        if self.scoped_input:
            (_, y), box = self.locate_exact_text("locate-selected-lane1", frame, self.label,
                                                (128, 300, 300, 850), with_bounds=True)
            gray = frame.convert("L")
            samples = [gray.getpixel((x, y)) - gray.getpixel((x, y - 23))
                       for x in (210, 235, 260, 285, 310)]
            if sum(value >= 10 for value in samples) < 4:
                raise RuntimeError("the OCR Lane 1 row has no verified selection highlight")
            self.audit.append("verification", step_id="lane1-selection-highlight", samples=samples)
            region = (box[0] - 6, box[1] - 5, box[2] + 6, box[3] + 5)
            self.require_cached_session("verify-lane1-id", PINNED_UUIDS[THREAD].encode())
            self.yes("verify-lane1", frame, "Does the printed text read 'Lane 1'?", region=region)
            return
        self.yes("verify-lane1", frame,
                 "Is the navigation row labeled exactly Lane 1 visibly selected or highlighted "
                 "in the sidebar? Reject a plain unselected row.",
                 region=region)

    def verify_tier(self, frame):
        """Refuse a restart unless the session's own chip reads a paid tier (A4).

        Fail-closed by decision: an unreadable tier is not a reason to proceed.
        A restart that cannot prove where it lands is refused by name, because
        the failure it prevents - a lane burning its work on a free,
        rate-limited pool - is silent and expensive, while the refusal is loud,
        names the missing input, and leaves the run's own capture as the evidence
        that calibrates the chip box for the next attempt. Only a positive paid
        reading lets a restart through.
        """
        region = model_chip_region()
        if region is None:
            self.audit.append(
                "escalation", step_id="tier-unverified",
                reason="no model chip region is calibrated on this install "
                       "(HARNESS_FREEBUFF_MODEL_CHIP)")
            raise RuntimeError(
                "tier-unverified: the target session's tier cannot be read - no model chip "
                "region is calibrated (set HARNESS_FREEBUFF_MODEL_CHIP to "
                "'left,top,right,bottom'); refusing to restart a lane whose tier is "
                "unknown") from None
        try:
            lines = self.read_lines("tier-chip", frame, region)
        except RuntimeError as error:
            self.audit.append("escalation", step_id="tier-unverified", reason=str(error))
            raise RuntimeError(
                f"tier-unverified: the model chip could not be read ({error}); refusing to "
                "restart a lane whose tier is unknown") from None
        reading = " ".join(lines)
        verdict = tier_verdict(reading)
        self.audit.append("verification", step_id="tier-checked", verdict=verdict,
                          reading=reading[:80], region=list(region))
        note = ""
        if verdict == "unknown" and not reading.strip():
            # A4 cure: an empty box is the calibration's age, not the lane's
            # tier. The chip is somewhere on this frame; read it where it is.
            found = self.locate_chip(frame)
            if found is None:
                note = ("; the composer's control row was searched and held no "
                        "unambiguous model chip")
            else:
                reading, box = found
                verdict = tier_verdict(reading)
                self.audit.append("verification", step_id="tier-checked-located",
                                  verdict=verdict, reading=reading[:80], box=list(box))
                if verdict != "unknown":
                    # The box that produced a proven reading IS the calibration:
                    # recording it turns this observation into the next tick's
                    # fast path instead of another search.
                    self.record_chip_calibration(box, reading, frame)
        if verdict == "free":
            raise RuntimeError(
                "tier-unverified: the target session reads as the free tier "
                f"({reading[:80]!r}); refusing to restart a lane onto it")
        if verdict != "paid":
            raise RuntimeError(
                "tier-unverified: the model chip read carries no recognizable tier "
                f"({reading[:80]!r}){note}; refusing to restart a lane whose tier is unknown")
        return verdict

    def locate_chip(self, frame):
        """Find the model chip on the composer's control row, on this frame.

        Returns ``(reading, box)`` or None. Never raises: a search that cannot
        run is not a tier reading, so the gate still refuses by name rather
        than presenting a broken search as an answer.
        """
        try:
            # A frame without a size (a stub, or a window that closed) is not a
            # tier reading: the failure is caught below, never raised as a crash
            # out of the locator (R1's control-row fallback asks this during a
            # delivery read).
            band = footer_band(frame.size)
            lines = self.read_line_boxes("tier-chip-locate", frame, band)
        except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as error:
            self.audit.append("escalation", step_id="chip-locate-failed",
                              reason=str(error)[:200])
            return None
        self.audit.append("extraction", step_id="chip-locate-band", band=list(band),
                          lines=[line["text"][:60] for line in lines][:12])
        found = chip_control(lines)
        if found is None:
            return None
        reading, box, route = found
        self.audit.append("verification", step_id="chip-located", source=route,
                          box=list(box), reading=reading[:80])
        return reading, box

    def frame_composer_band(self, frame):
        """The composer's band clipped to the message column's own edge.

        Measured 2026-11-29 on the live window: the composer's line reads at 3x
        only when the crop stops at the column edge (1251). Across the full
        width the in-app browser pane's login card takes the OCR engine's
        attention and the composer text is never returned at all, which is the
        same pane that read as 'loginwithbitbuclskills' for the draft.
        """
        left, top, right, bottom = composer_band(frame.size)
        try:
            edge = message_column_right(frame)
        except (AttributeError, TypeError, ValueError):
            edge = right
        # The search runs from the top of the message column, not from the
        # calibrated 0.74 of its height. Measured 2026-12-04 on the live
        # 1808x1136 frame: the composer sits at y 585-729 with its placeholder
        # plainly drawn, while the calibrated band started at 841 and read the
        # sidebar's own rows - so the placeholder was never seen and the read
        # fell all the way through to ``input-unlocated``.
        return (left, 0, min(right, edge), bottom)

    def prompt_hit(self, frame, step="composer-prompt-band"):
        """The composer's own prompt line, or None unless it is exactly one hit.

        Matching is by containment because the app prints variants ("Type a
        message - added to the queue") that no fixed label equals; exactly one
        hit is required, since two would mean the band caught something that is
        not this composer.
        """
        try:
            band = self.frame_composer_band(frame)
            # 3x, not 2x: measured 2026-11-29 on the live window, the composer's
            # own line reads as 'continue in ful(' at 3x and not at all at 2x,
            # and a placeholder that is not read parks the prepare phase.
            lines = self.read_line_boxes(step, frame, band, scale=3)
        except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as error:
            audit = getattr(self, "audit", None)
            if audit is not None:
                audit.append("escalation", step_id="composer-prompt-failed",
                             reason=str(error)[:200])
            return None
        labels = [label for label in (self._norm(known) for known in COMPOSER_PLACEHOLDERS)
                  if label]
        hits = [line for line in lines
                if any(label in self._norm(line.get("text")) for label in labels)]
        self.audit.append("extraction", step_id=step, band=list(band),
                          lines=len(lines), hits=[line["text"][:60] for line in hits][:4])
        if not hits:
            return None
        rect = composer_card_rect(frame)
        if rect is None:
            return None
        left, top, right, bottom = rect
        in_card = [hit for hit in hits if hit.get("box")
                   and left <= hit["box"][0] < hit["box"][2] <= right
                   and top <= hit["box"][1] < hit["box"][3] <= bottom]
        return in_card[0] if len(in_card) == 1 else None

    def control_running(self, frame):
        """Whether the composer's control paints the running turn.

        Measured 2026-11-30 on the two captured mid-turn surfaces: 1231 warm
        pixels in the control region while the turn runs, 219 on an idle send
        arrow. The old rule counted 120, so the arrow read as a running turn -
        and the composer's control is also where the arrow has to be read before
        a send, so the same measurement answers both questions. ``None`` means
        the control row could not be located or the region carries no control at
        all (flat, wrong geometry) and is never "idle": the stored rectangle
        sits inside the in-app browser pane on the layouts measured since
        2026-11-28, so answering "idle" there would aim a click at the pane.
        """
        try:
            located = self.locate_chip(frame)
        except (RuntimeError, OSError, AttributeError, TypeError, ValueError):
            located = None
        if located is None and composer_control_box(frame) is None:
            self.audit.append("escalation", step_id="send-control-unmeasurable",
                              reason="the composer's control row could not be located")
            return None
        state, warm = control_state(frame)
        if state == "running":
            return True
        if state == "arrow":
            return False
        self.audit.append("escalation", step_id="send-control-unreadable", warm=warm,
                          reason="the composer's control region carries neither the "
                                 "running disc nor the send arrow")
        return None

    def _write_deliver_failure(self, probes, wait_seconds, reason, *, boundary=None):
        """Leave the durable per-item record the next claim reads.

        Written beside the frames this phase polls: the claim rotates this
        directory into attempts/ intact, so the evidence survives rotation even
        though the per-claim runner.jsonl does not (measured c49b10d8).
        """
        output = getattr(self, "output", None)
        try:
            if output is not None:
                (output / "failure.json").write_text(
                    json.dumps({"reason": reason, "boundary": boundary,
                                "probes": probes, "wait_seconds": wait_seconds,
                                "at": datetime.now(timezone.utc).isoformat()},
                               indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _surface_record(self, name, payload):
        """Write one surface receipt or fault beside the frames it was read from."""
        output = getattr(self, "output", None)
        if output is None:
            return
        try:
            (output / name).write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _input_located(self, band, source, attributed, card_top):
        """Record and return one located input band."""
        self.audit.append("verification", step_id="composer-input-located",
                          band=list(band), source=source,
                          attributed=attributed, card_top=card_top)
        return band, source, attributed

    def _surface_fault(self, check, reading, probes, budget, detail,
                       refusal_class=""):
        record = {"fault": "UI_UNREADABLE", "check": check,
                  # The refusal taxonomy is the owner's (#295 c.7265897201): a
                  # contaminated sample is AD_SURFACE, a real draft in the input
                  # is FOREIGN_TEXT, and neither is inferred from the other.
                  "refusal_class": refusal_class, "detail": detail,
                  "probes": probes, "budget_seconds": budget,
                  "observed": reading,
                  "at": datetime.now(timezone.utc).isoformat()}
        self._surface_record("failure.json", record)
        self.audit.append("verification", step_id="ui-unreadable", check=check,
                          refusal_class=refusal_class, probes=probes,
                          observed=reading)
        return UIUnreadable(check, detail, reading, budget,
                            refusal_class=refusal_class)

    def locate_input_band(self, frame, step="composer-input-locate"):
        """Locate the composer's input element and return its own band (R1/A14).

        Semantic first: the composer's rendered prompt line is the app saying
        where its input is, and the band derived from it stops at the card's
        edge and never reaches above the line. A draft hides the prompt, so the
        next anchor is the composer's own control row - also drawn by the app,
        also below the Sponsored card. Then the control's own disc, which is
        drawn only while the composer holds text. Last is the composer card's
        own drawn interior (``composer_card_rect``): the one thing the app draws
        in every state, including an empty composer, which paints no disc and
        whose placeholder line and chip caret OCR is measured to miss (A14).

        When no anchor can be read the read is refused by name, and the refusal
        lists each anchor with the reason it failed: the stored rectangle is
        never a substitute, because a rectangle read off one layout - including
        the client's Sponsored card that sits directly above the composer - is
        exactly what sampled the ad (measured 2026-11-29/30; #295 c.7265897201).

        Returns ``(band, source, attributed)``; raises
        ``UIUnreadable('input-unlocated')``. ``attributed`` says whether the band
        provably is the input's own text area. A prompt-line band is, because the
        app drew its prompt inside it. A card-interior band is, because it lies
        inside a card measured on this frame and therefore cannot reach the ad
        slot. A control-row or control-disc band is only when the card's own top
        edge was measured on this frame, so the band starts inside the card
        instead of in the transcript above it - the difference between a real
        draft being named and being refused as unattributable prose.
        """
        edge = composer_card_edge(frame)
        causes = []
        hit = self.prompt_hit(frame, step=f"{step}-prompt")
        if hit is not None:
            band = input_band_from_anchor(hit["box"], frame.size, card_right=edge)
            return self._input_located(band, "prompt-line", True, None)
        causes.append("prompt-line: the composer's prompt line was not readable "
                      "on this frame")
        chip = self.locate_chip(frame)
        if chip is not None:
            anchor, source = chip[1], "control-row"
        else:
            causes.append("control-row: the model chip's chevron pair was not "
                          "returned by OCR")
            # Measured 2026-12-02: the model chip's caret is not returned by
            # OCR when its label is long, so ``chip_control`` sees only the
            # scope selector and refuses a control row that is fully drawn.
            # The control's own disc is the same row, drawn by the app and
            # inside the card, and its box is what the band is anchored on.
            # The disc is read without the card edge, because on a frame
            # where a neighbouring pane's white card wins the edge rows the
            # edge is unmeasurable and ``composer_control_box`` -- which
            # requires it -- refuses a disc the app has plainly drawn. That
            # left the composer with no anchor whenever a draft hid its
            # prompt line (measured 2026-12-03, dyn-7266893401-315608d2:
            # ``ui-unreadable: input-unlocated``). The disc is warm, solid,
            # control-sized and carries the send glyph, so it is an anchor
            # on its own; the calibrated region it is found in ends inside
            # the card on every measured layout.
            disc = composer_control_box(frame) or composer_control_candidate(frame)
            if disc is not None:
                card_top = composer_card_top(frame, disc[1], card_right=edge)
                band = input_row_band(disc, frame.size, card_right=edge,
                                      card_top=card_top)
                return self._input_located(band, "control-disc",
                                           card_top is not None, card_top)
            causes.append("control-disc: no warm control box was drawn in the "
                          "control region (an empty composer paints none)")
            rect = composer_card_rect(frame, card_right=edge)
            band = None
            furniture = None
            if rect is not None:
                furniture = card_furniture_top(frame, rect)
                band = card_interior_band(rect, frame.size, card_right=rect[2],
                                          furniture_top=furniture)
            if band is not None:
                self.audit.append("verification", step_id="composer-card-measured",
                                  rect=list(rect), furniture_top=furniture)
                return self._input_located(band, "card-interior", True, rect[1])
            causes.append("card-interior: the composer card's own interior was "
                          "not measurable on this frame, so no band inside it "
                          "could be proven to exclude the ad slot")
            raise UIUnreadable(
                "input-unlocated",
                "the composer's input element could not be located on this frame "
                "(" + "; ".join(causes) + "); the input was not read and no "
                "stored rectangle was sampled",
                refusal_class="MISREAD")

        card_top = composer_card_top(frame, anchor[1], card_right=edge)
        band = input_row_band(anchor, frame.size, card_right=edge,
                              card_top=card_top)
        return self._input_located(band, source, card_top is not None, card_top)

    def input_text_region(self, frame, step="composer-input"):
        """The input's band on this frame, or a refusal that names its cause.

        There is no stored-rectangle fallback. The old one clipped the stored
        rectangle to the card's right edge only, so it still spanned the rows
        the client's Sponsored card is drawn on - and it was the last thing a
        delivery had to stand on, which is how every refused read became an
        ``input-unlocated`` refusal instead of a located input (A14). A caller
        that cannot get a band gets the named refusal and acts on nothing.
        """
        region, source, _attributed = self.locate_input_band(frame, step=step)
        self.composer_text_region = region
        self.audit.append("verification", step_id=f"{step}-band",
                          band=list(region), source=source)
        return region

    def _resolve_control_row(self, frame, band):
        """The input's own line, when only the control row could be anchored.

        ``input_row_band`` derives the row from the chip's box with a fixed
        height and gap, so a layout where the chip sits high puts the band on
        the transcript's tail; that read was then refused as unattributed and
        the delivery never happened (measured 2026-12-01, duty 918dad1a). The
        app draws an empty input as blank or as its own placeholder, so the row
        that belongs to the input is the candidate that reads empty. Each
        candidate is a distinct offset measured on this frame, and only
        emptiness is decisive: if every candidate reads content, the text sits
        on the input's line and is a draft, which stays a refusal.

        Returns ``(band, text)`` for a resolved row, else ``None``.
        """
        height = band[3] - band[1]
        if height <= 0:
            return None
        width, frame_height = frame.size
        for shift in (-height, -height // 2, height // 2, height):
            top = band[1] + shift
            bottom = band[3] + shift
            if top < 0 or bottom > frame_height:
                continue
            candidate = (band[0], top, band[2], bottom)
            try:
                lines = self.read_line_boxes("deliver-row-resolve", frame, candidate, scale=3)
            except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as error:
                self.audit.append("escalation", step_id="row-resolve-failed",
                                  reason=str(error)[:200])
                continue
            candidate_text = " ".join(line.get("text") or "" for line in lines)
            self.audit.append("verification", step_id="row-resolve-candidate",
                              band=list(candidate), shift=shift,
                              empty=composer_text_is_empty(candidate_text),
                              text=candidate_text[:80])
            if composer_text_is_empty(candidate_text):
                return candidate, candidate_text
        return None

    def measure_surface(self, frame):
        """One surface read: control state, column-clipped composer text, digest.

        The band is clipped to the composer card's own edge. Measured
        2026-11-30: ``message_column_right`` fell back to the full window width
        on both captured frames (no dominant edge), so the unclipped band read
        the adjacent pane's login card as composer text - the "foreign text"
        the clear then refused. The card-right cap makes that read impossible
        even when the column edge cannot be detected.
        """
        # The composer's own row, not the message area above it, and not a
        # stored rectangle: measured 2026-11-30 on the 00:50:41Z capture,
        # composer_band started at y=837 and the tail of the previous message
        # read as composer text; the fixed row then sampled the client's
        # Sponsored card on a layout it had not been measured on (R1, #295
        # c.7265897201). The band is now derived from the input's own anchor.
        locate_error = ""
        attributed = False
        band = None
        band_source = "unlocated"
        text = ""
        digest = ""
        error = ""
        try:
            band, band_source, attributed = self.locate_input_band(frame)
            input_located = True
        except UIUnreadable as error_at:
            # No stored rectangle is sampled here. The old fallback cropped a
            # rectangle that spans the rows the client's Sponsored card is
            # drawn on, so an unlocated read still produced a digest, an OCR
            # pass and a classification from the ad slot's pixels (A14). An
            # unlocated surface is now a surface with no band, no text and the
            # cause named; the preflight refuses it by that name.
            input_located = False
            # The whole cause travels: the refusal names every anchor that was
            # tried and why it failed, which is the diagnosis the next duty
            # reads (A14).
            locate_error = str(error_at)[:700]
            self.audit.append("escalation", step_id="surface-input-unlocated",
                              reason=locate_error)
        if input_located:
            crop = frame.crop(band).convert("RGB")
            digest = hashlib.sha256(crop.tobytes()).hexdigest()
            try:
                lines = self.read_line_boxes("deliver-surface-band", frame, band, scale=3)
                text = " ".join(line.get("text") or "" for line in lines)
            except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as exc:
                text, error = "", str(exc)[:200]
                self.audit.append("escalation", step_id="surface-ocr-failed", reason=error)
        if input_located and band_source == "control-row" and not composer_text_is_empty(text):
            # The control-row band is a fixed strip derived from the chip's box,
            # so on a layout where the chip sits high it lands on the
            # transcript's tail instead of the input's line - and the delivery
            # was refused as unattributed (measured 2026-12-01,
            # dyn-...-918dad1a: it read the previous message's prose). Resolve
            # the row instead of refusing the strip: the input's line is the
            # candidate that reads empty. A row that reads content on EVERY
            # candidate is a draft and stays a refusal.
            resolved = self._resolve_control_row(frame, band)
            if resolved is not None:
                band, text = resolved
                crop = frame.crop(band).convert("RGB")
                digest = hashlib.sha256(crop.tobytes()).hexdigest()
                band_source = "control-row-resolved"
        running = self.control_running(frame)
        control = "absent" if running is None else ("running" if running else "arrow")
        reading = surface_reading(frame, text, digest=digest, control=control)
        reading["band"] = list(band) if band else None
        reading["band_source"] = band_source
        reading["band_attributed"] = bool(attributed)
        reading["input_located"] = input_located
        reading["locate_error"] = locate_error
        reading["ocr_error"] = error
        if not input_located or error:
            reading["composer"] = "unreadable"
        return reading

    def surface_preflight(self, budget=UI_PROBE_BUDGET_SECONDS,
                          poll=UI_PROBE_INTERVAL_SECONDS, await_boundary=False,
                          accept_queue=False, clear_foreign=False):
        """A verified-empty composer, a readable send arrow, bounded in time.

        Accepts only when the composer's own row is empty inside the card's
        column, the control paints the send arrow, and the composer row is
        byte-identical in two reads: a repaint gap changes the row, and the
        app's own "Stop mission"/"Working for" text is refused as running. Any
        failure ends in a terminal UIUnreadable within ``budget`` - the check
        that failed and what the surface showed travel with it. Never a
        minutes-long retry.

        ``await_boundary`` is for a launch duty's deliver channel, which the
        gate receipt on #295 (c.7264792576) authorises to wait for the lane's
        own boundary: a lane in a turn is a surface with a known transition, not
        an unverifiable one, so that single state is waited out until ``budget``
        expires instead of being refused on the first probe. Every other refusal
        stays decisive, and the accept condition is unchanged: the send still
        requires the arrow, an empty row and a row that repeats. Nothing is ever
        sent from an unverified surface, and the wait is still bounded.

        ``accept_queue`` is the queue half of that same receipt. Measured
        2026-11-30 09:33Z on efca1b38: a lane in one long turn refused every
        launch duty (``lane-in-turn``, warm=1231, waited 300 s) and the duty
        re-armed forever, because waiting was the only path implemented. When
        the composer is verifiably empty inside the card's column, the control
        paints the running state, and that row repeats byte for byte, the app
        is in its queue state - text typed now is held for the lane's own
        boundary. That state is accepted as a queue surface (the send is the
        Return key, never a click on the stop disc), and every other running
        surface still waits or refuses exactly as before.
        """
        deadline = time.monotonic() + max(0.5, float(budget))
        probes = 0
        previous = None
        reading = None
        # One relay-and-clear per preflight: the amended doctrine clears the
        # draft this reads, so a second foreign reading after a clear that
        # reported success is a real refusal, not a reason to clear again.
        self._foreign_cleared = False
        while True:
            frame = self.frame("deliver-surface")
            reading = self.measure_surface(frame)
            if reading.get("band"):
                # The repeat test compares the input's own band.
                reading["row_sha256"] = hashlib.sha256(
                    frame.crop(tuple(reading["band"])).convert("RGB").tobytes()).hexdigest()
            probes += 1
            # Every decisive read is terminal: the control paints 1231 warm
            # pixels against the idle arrow's 219, and text in the composer is
            # text. There is nothing to wait for and nothing a retry improves,
            # so each refusal is named now. Only an absent control or a row
            # that will not repeat spends the budget.
            running = reading["control"] == "running" or reading["composer"] == "lane-running"
            if running and not await_boundary:
                raise self._surface_fault(
                    "lane-in-turn", reading, probes, budget,
                    "the lane is still in a turn: the composer's control paints the "
                    f"running state (warm={reading['warm']}) and the app prints a running "
                    "marker; a delivery cannot be verified from this surface",
                    refusal_class="IN_TURN")
            if running and (not accept_queue or reading["composer"] != "empty"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._surface_fault(
                        "lane-in-turn", reading, probes, budget,
                        "the lane was still in a turn when the delivery window expired",
                        refusal_class="IN_TURN")
                previous = None
                time.sleep(min(poll, remaining, 30.0))
                continue
            if reading.get("input_located") is False:
                raise self._surface_fault(
                    "input-unlocated", reading, probes, budget,
                    "the composer's input element could not be located on this "
                    "frame, so the read was refused instead of sampling a stored "
                    "rectangle that includes the client's ad slot",
                    refusal_class="MISREAD")
            if reading.get("ocr_error"):
                raise self._surface_fault(
                    "input-ocr-failed", reading, probes, budget,
                    "the located composer's text could not be read",
                    refusal_class="MISREAD")
            if reading["composer"] == "occupied":
                if (reading.get("band_source") in ("control-row", "control-disc")
                        and not reading.get("band_attributed")):
                    # R19 (#295): the control-row band is a fixed strip, not
                    # the input's own line - it can hold the transcript's tail
                    # (measured 2026-11-30, dyn-7287174198: the lane's own
                    # status prose). Text sampled through it cannot be
                    # attributed to the input, so it files as a MISREAD, the
                    # retry class, never as a foreign draft: parking the
                    # delivery on unattributed prose starved the fleet, and
                    # clearing against it acts on a composer that is empty.
                    # When the card's own top edge was measured, the band starts
                    # inside the card and the text provably is the input's, so
                    # that read is attributed instead: a real draft is named
                    # (composer-not-empty) and preserved, never "unattributed".
                    raise self._surface_fault(
                        "control-row-unattributed", reading, probes, budget,
                        "the control-row strip read text that cannot be "
                        "attributed to the input "
                        f"({reading['text'][:120]!r}); every candidate offset "
                        "for the input's own line read content, so the text is "
                        "on the composer's line and is treated as a draft - "
                        "the composer was not read and nothing was sent",
                        refusal_class="MISREAD")
                if clear_foreign and not self._foreign_cleared:
                    if self.adopt_own_draft():
                        self._foreign_cleared = True
                        previous = None
                        continue
                    self.verify_composer_session()
                    proof, draft = self.composer_write_proof(frame)
                    if not draft:
                        raise RuntimeError("composer-foreign-exact-value-unavailable")
                    draft_sha, comment_id = self.relay_draft_before_clear(draft)
                    self.focus_composer_for_clear("composer-foreign-focus")
                    self._foreign_clear_guard = (proof.binding, draft_sha)
                    try:
                        self.act("composer-foreign-clear", CLEAR,
                                 {"control": f"{self.label} composer"})
                    finally:
                        self._foreign_clear_guard = None
                    self._foreign_cleared = True
                    previous = None
                    self.audit.append(
                        "verification", step_id="composer-foreign-cleared",
                        sha256=draft_sha, comment_id=comment_id,
                        band=reading.get("band"), band_source=reading.get("band_source"),
                        source="same editor verified empty after exact draft relay")
                    continue
                # The clear ran and the composer still holds text: that is a
                # clear that could not empty the editor, named as its own
                # failure with the reading that survived it - never a silent
                # second composer-not-empty, which reads as if nothing was done.
                if self._foreign_cleared:
                    raise self._surface_fault(
                        "composer-clear-refused", reading, probes, budget,
                        "the relay and the clear ran, and the composer still "
                        f"holds text ({reading.get('text', '')[:120]!r}) - "
                        "nothing was typed over it and nothing was sent",
                        refusal_class="FOREIGN_TEXT")
                raise self._surface_fault(
                    "composer-not-empty", reading, probes, budget,
                    "the composer holds text before delivery "
                    f"({reading['text'][:120]!r})",
                    refusal_class="FOREIGN_TEXT")
            if reading["composer"] == "pane-bleed":
                raise self._surface_fault(
                    "pane-bleed", reading, probes, budget,
                    "the composer band read text that only the adjacent browser pane "
                    f"carries ({', '.join(reading['pane'])}); the composer was not read",
                    refusal_class="PANEL_BLEED")
            if reading["composer"] == "ad-surface":
                # A read that captures the client's Sponsored card is a MISREAD
                # of the ad surface, never FOREIGN_TEXT: select-all+delete acts
                # on the real input and can never clear rotating ad copy, so
                # filing it as a draft parked every delivery (R1, #295
                # c.7265897201).
                raise self._surface_fault(
                    "AD_SURFACE", reading, probes, budget,
                    "the composer read captured the client's ad surface "
                    f"({', '.join(reading.get('ad') or [])}); this is a MISREAD of the "
                    "ad slot, not text in the input element",
                    refusal_class="AD_SURFACE")
            if (accept_queue and previous is not None
                    and reading["control"] == "running"
                    and reading["composer"] == "empty"
                    and previous["control"] == "running"
                    and previous["composer"] == "empty"
                    and self.row_repeats(previous, reading)):
                receipt = {"state": "surface-verified-queue", "probes": probes,
                           "budget_seconds": budget, "reading": reading,
                           "at": datetime.now(timezone.utc).isoformat()}
                self._surface_record("surface-receipt.json", receipt)
                self.audit.append("verification", step_id="surface-verified-queue",
                                  probes=probes, warm=reading["warm"],
                                  placeholder=reading.get("placeholder"))
                return receipt
            if (previous is not None
                    and reading["control"] == "absent"
                    and reading["composer"] == "empty"
                    and previous["control"] == "absent"
                    and previous["composer"] == "empty"
                    and self.row_repeats(previous, reading)):
                # item 12 step 3b (#295): the send control is not readable on
                # this renderer - measured 2026-12-01 with warm=0 on two duties
                # at once - and a control that cannot be seen cannot be required
                # before a send. The submission is the Return key on the
                # composer's own keyboard channel, the one queue_submit already
                # proved on this renderer, so an empty composer row that repeats
                # across two reads is the whole preflight. The unreadable arrow
                # is recorded as evidence, never as a condition of the send.
                receipt = {"state": "surface-verified-arrow-free", "probes": probes,
                           "budget_seconds": budget, "reading": reading,
                           "at": datetime.now(timezone.utc).isoformat()}
                self._surface_record("surface-receipt.json", receipt)
                self.audit.append("verification", step_id="surface-verified-arrow-free",
                                  probes=probes, warm=reading["warm"],
                                  placeholder=reading.get("placeholder"),
                                  submit="return-key",
                                  reason="the send control is unreadable; the submit "
                                         "does not depend on it")
                self._arrow_free_submit = True
                return receipt
            if (previous is not None and reading["control"] == "arrow"
                    and reading["composer"] == "empty"
                    and previous["control"] == "arrow"
                    and previous["composer"] == "empty"
                    and self.row_repeats(previous, reading)):
                receipt = {"state": "surface-verified", "probes": probes,
                           "budget_seconds": budget, "reading": reading,
                           "at": datetime.now(timezone.utc).isoformat()}
                self._surface_record("surface-receipt.json", receipt)
                self.audit.append("verification", step_id="surface-verified",
                                  probes=probes, warm=reading["warm"],
                                  placeholder=reading.get("placeholder"))
                return receipt
            previous = reading
            if time.monotonic() >= deadline:
                if reading["control"] == "running" or reading["composer"] == "lane-running":
                    # The authorised boundary wait expired with the lane still
                    # turning: bounded and named, never an accept.
                    raise self._surface_fault(
                        "lane-in-turn", reading, probes, budget,
                        "the lane was still in a turn when the delivery window "
                        f"expired (warm={reading['warm']}, waited {budget:.0f}s); the "
                        "duty stays owed and is re-armed for the boundary",
                        refusal_class="IN_TURN")
                if reading["control"] != "arrow":
                    check = "send-control-unreadable"
                    detail = ("the composer's send control is not a readable arrow "
                              f"(warm={reading['warm']})")
                    refusal_class = "UNREADABLE_CONTROL"
                else:
                    check = "surface-unstable"
                    detail = ("the composer row changed between reads; an empty surface "
                              "did not repeat")
                    refusal_class = "UNSTABLE"
                raise self._surface_fault(check, reading, probes, budget, detail,
                                          refusal_class=refusal_class)
            time.sleep(poll)

    def deliver_when_free(self, wait_seconds=UI_PROBE_BUDGET_SECONDS,
                          poll=UI_PROBE_INTERVAL_SECONDS, queue_when_busy=False):
        """Verify the surface, then prepare and send inside that same process.

        The old phase polled for an idle arrow for up to 780 s and treated two
        frames without the cue as a send window; a repaint satisfied it. The
        window is now a preflight that must pass on its own evidence, and a
        surface it cannot verify ends in a terminal named fault, not a retry.
        """
        budget = min(float(wait_seconds), DELIVER_BOUNDARY_SECONDS)
        receipt = self.surface_preflight(budget=budget, poll=poll,
                                         await_boundary=True,
                                         accept_queue=queue_when_busy,
                                         # Owner ruling c.7323245569 amends
                                         # F-COMPOSER-DRAFT-01 "every time": a
                                         # delivery relays leftover text, clears
                                         # it, and sends - the draft is never what
                                         # ends the pass, standing or not.
                                         clear_foreign=True)
        self.require_empty_surface = True
        # The receipt is this run's own proof that the editor is empty on the
        # band the locator measured; prepare reads it instead of asking a model
        # about a badge on a strip that need not contain the composer.
        self.surface_receipt = receipt
        self.queue_ok = (receipt or {}).get("state") == "surface-verified-queue"
        try:
            self.prepare_draft()
            if self.queue_ok:
                self.queue_submit()
            else:
                self.send_draft()
        except RuntimeError:
            # Leave the lane as it was found: a typed draft that failed its own
            # verification is cleared by name rather than left blocking the next
            # attempt (measured 10:22Z on 80951801: duty -03's draft made duty
            # -04 refuse it as FOREIGN_TEXT).
            try:
                self.clear_own_draft()
            except (RuntimeError, OSError) as error:
                self.audit.append("escalation", step_id="own-draft-cleanup-failed",
                                  reason=str(error)[:200])
            raise
        finally:
            self.require_empty_surface = False
            self.surface_receipt = None
            self.queue_ok = False
            self._arrow_free_submit = False

    def composer_write_proof(self, frame=None, *, focused=False):
        """Bind a write receipt to this duty, lane, payload and live renderer."""
        from .composer_write_receipt import ComposerWriteReceipt, digest
        from driver_core.process import process_identity

        if not all(getattr(self, name, None) for name in ("window", "output", "thread", "text")):
            raise RuntimeError("composer-write-binding-unavailable")
        frame = frame if frame is not None else self.frame("own-draft-check")
        band, _, attributed = self.locate_input_band(frame, step="own-draft-input")
        if not attributed:
            raise RuntimeError("composer-write-input-unattributed")
        point = [round((band[0] + band[2]) / 2), round((band[1] + band[3]) / 2)]
        hit, x, y = self.renderer_point({"point": point, "size": list(frame.size)})
        identity = process_identity(self.window.pid(hit))
        boot = boot_marker()
        if not identity or not boot:
            raise RuntimeError("composer-write-epoch-unavailable")
        value = self.read_app_structure("-ComposerRenderer", str(hit),
                                        "-ScreenX", str(x), "-ScreenY", str(y))
        if (not isinstance(value, dict) or not isinstance(value.get("value"), str)
                or not isinstance(value.get("editor"), str) or not value["editor"]):
            raise RuntimeError("composer-write-exact-value-unavailable")
        if focused and value.get("focused") is not True:
            raise RuntimeError("composer-write-editor-not-focused")
        current_hit, _, _ = self.renderer_point({"point": point, "size": list(frame.size)})
        if current_hit != hit or process_identity(self.window.pid(hit)) != identity:
            raise RuntimeError("composer-write-renderer-changed-during-readback")
        duty = Path(self.output).parent.resolve()
        binding = {"task": str(duty), "lane": str(self.thread),
                   "payload": digest(self.text), "pin": live_pin(),
                   "renderer": str(hit), "editor": value["editor"],
                   "epoch": f"{boot}:{hit}:{identity}"}
        # Watch rotates a finished attempt's whole evidence directory before
        # retrying the same duty. Keep its recovery receipt beside that directory.
        root = (duty.parent / "composer-state" / duty.name
                if duty.name.startswith("dyn-") else duty / "composer-state")
        proof = ComposerWriteReceipt(root, binding)
        return proof, value["value"]

    def own_draft_visible(self, frame=None):
        """Only an observed write receipt authorizes recovery, never a nonce."""
        try:
            proof, reading = self.composer_write_proof(frame)
            return proof.owns(self.text, reading)
        except (RuntimeError, OSError, ValueError):
            return False

    def _observe_composer_write(self, posted, binding):
        try:
            self.verify_composer_session()
            proof, reading = self.composer_write_proof()
            if proof.binding != binding:
                raise RuntimeError("composer-write-binding-changed")
            record = proof.observe(self.text, posted, reading)
            if record.get("write_state") != "observed":
                raise RuntimeError("composer-write-readback-mismatch")
        except (RuntimeError, OSError, ValueError) as error:
            self.audit.append("escalation", step_id="composer-write-unproved",
                              reason=str(error)[:200])

    def _consume_composer_write(self, *, focused=False):
        # Called before submit input. A crash after that point cannot turn an
        # uncertain send into permission to clear or send a second time.
        try:
            self.verify_composer_session()
            proof, reading = self.composer_write_proof(focused=focused)
            record = proof.current()
            if not proof.owns(self.text, reading) or record.get("posted") != len(self.text):
                raise RuntimeError("composer-submit-write-not-proved")
            proof.record("submit-attempted")
        except (RuntimeError, OSError, ValueError) as error:
            raise RuntimeError(f"composer-submit-ownership-unavailable: {error}") from error

    @staticmethod
    def row_repeats(previous, reading):
        """Do two readings describe the same composer row?

        The row is hashed from its pixels, so a caret blinking inside an
        otherwise empty band changes the hash between two reads of the same
        row. Measured 2026-12-04: the SCMessenger duty's draft was cleared (the
        clear's own read-backs and its select-all pass), the empty row then
        failed to repeat byte-for-byte, and the delivery refused
        ``surface-unstable`` on a composer that was in fact empty. Two empty
        readings of the same band whose placeholder reads the same are the same
        row; the pixel hash stays the test whenever either read carries text.
        """
        band = reading.get("band") or []
        other = previous.get("band") or []
        measured = all(len(item) == 4 and item[2] > item[0] and item[3] > item[1]
                       for item in (band, other))
        if not measured:
            return False
        # The locator can anchor the same editor on different rungs of its own
        # ladder between two reads (control-disc, then the card's interior, as
        # measured 2026-12-04 after a clear), so the rectangles differ while the
        # row is identical. Two measured bands that overlap vertically and
        # horizontally are the same row; a band that moved is not.
        overlap = (min(band[2], other[2]) > max(band[0], other[0])
                   and min(band[3], other[3]) > max(band[1], other[1]))
        if (not overlap or previous.get("input_located") is False
                or reading.get("input_located") is False or previous.get("ocr_error")
                or reading.get("ocr_error")):
            return False
        row_hash = reading.get("row_sha256")
        if row_hash and row_hash == previous.get("row_sha256"):
            return True
        return (previous.get("composer") == reading.get("composer") == "empty"
                and previous.get("placeholder") == reading.get("placeholder"))

    def focus_composer_for_clear(self, step="composer-focus"):
        """Click the composer's own measured band so the clear's keys land.

        The verified clear needs the composer's own handle, which the focus
        click records; measured 10:50Z on 5dcce2b7: the clear refused with "no
        verified point was recorded for the composer renderer" because no focus
        had happened yet this attempt. The point is the centre of the band the
        locator measured on this frame, never a calibrated strip.
        """
        frame = self.frame(step)
        band, _, attributed = self.locate_input_band(frame, step=f"{step}-band")
        if not attributed:
            raise RuntimeError("composer-clear-input-unattributed")
        point = [round((band[0] + band[2]) / 2), round((band[1] + band[3]) / 2)]
        # The act keeps its own name for every caller: an existing test pins it
        # (focus-verified-composer), and the frame steps carry the caller's.
        self.act("focus-verified-composer", CLICK,
                 {"control": f"{getattr(self, 'label', 'lane')} composer",
                  "point": point, "size": list(frame.size)})
        time.sleep(0.3)
        return band

    def clear_own_draft(self):
        """Clear a draft this dispatch typed, after verifying it is ours.

        Measured 2026-12-04: the predecessor of this call in the foreign-draft
        branch returned False here without clearing anything, because
        ``own_draft_visible`` asks whether the text is a window of THIS
        dispatch's prompt - and an owner draft is not. The clear therefore never
        ran, wrote no ``composer-cleared`` row, and the surface refused the
        same draft again on the next probe. Foreign text is cleared by the
        amended doctrine through ``clear_composer`` directly, after the focus
        click - never through this guard.
        """
        if not self.own_draft_visible():
            return False
        self.verify_composer_session()
        proof, reading = self.composer_write_proof()
        if not proof.owns(self.text, reading):
            raise RuntimeError("composer-write-changed-before-clear")
        self.audit.append("verification", step_id="own-draft-adopted",
                          source="same-duty same-epoch observed write receipt")
        frame = self.frame("own-draft-focus")
        band, _, attributed = self.locate_input_band(frame, step="own-draft-focus-input")
        if not attributed:
            raise RuntimeError("composer-write-input-unattributed")
        point = [round((band[0] + band[2]) / 2), round((band[1] + band[3]) / 2)]
        self.act("focus-verified-composer", CLICK,
                 {"control": f"{self.label} composer", "point": point, "size": list(frame.size)})
        time.sleep(0.3)
        self._owned_clear_guard = proof.binding
        try:
            self.act("own-draft-clear", CLEAR,
                     {"control": f"{getattr(self, 'label', 'lane')} composer"})
        finally:
            self._owned_clear_guard = None
        return True

    def adopt_own_draft(self):
        """Resume a delivery whose own earlier attempt left its draft behind."""
        return self.clear_own_draft()

    def queue_submit(self, step="queue-submit"):
        """Submit the staged prompt into a running turn with the Return key.

        The authorised queue-until-free channel (#295 c.7264792576) needs a send
        that does not wait for the arrow. The send control at that moment is the
        stop disc, so a click there would end the lane's turn: the submission is
        the Return key, and the composer's own keyboard channel is already the
        one this driver proved on this renderer. Accepted only when the composer
        reads empty again and the control still shows the turn running, so a
        refused submit leaves no draft behind - it is cleared and named instead.
        """
        frame = self.frame(f"{step}-before")
        reading = self.measure_surface(frame)
        if reading.get("composer") != "occupied":
            raise self._surface_fault(
                "queue-draft-missing", reading, 1, 0.0,
                "the staged prompt was not in the composer at queue submit "
                f"(composer={reading.get('composer')!r})",
                refusal_class="MISREAD")
        keyboard = osal._WindowsInputApi()
        self._consume_composer_write(focused=True)
        from .windows_freebuff_watch import guard_control_plane

        guard_control_plane()
        self.emit_local_input(keyboard.type_text, "\n")
        deadline = time.monotonic() + 8.0
        last = reading
        probes = 1
        while time.monotonic() < deadline:
            time.sleep(0.5)
            frame = self.frame(f"{step}-verify")
            last = self.measure_surface(frame)
            probes += 1
            if last.get("composer") == "empty" and last.get("control") == "running":
                self.audit.append("verification", step_id=step, state="queued",
                                  probes=probes, warm=last.get("warm"),
                                  at=datetime.now(timezone.utc).isoformat())
                return {"state": "queued", "probes": probes,
                        "at": datetime.now(timezone.utc).isoformat()}
        # Return may have submitted even when the read-back is inconclusive.
        # Never clear or retry text after that uncertain external side effect.
        raise self._surface_fault(
            "queue-refused", last, probes, 8.0,
            "the app did not accept the queued send: the composer still held "
            f"text after Return (composer={last.get('composer')!r}, "
            f"control={last.get('control')!r}); input preserved; submit uncertain",
            refusal_class="IN_TURN")

    def lane_busy(self, frame, step="composer-prompt-band"):
        """Whether this lane is mid-turn: ``True``, ``False``, or ``None`` unreadable.

        A0 (#295 c.7394485392): in-turn classification rests on POSITIVE
        evidence and nothing else. With an empty composer the app answers in
        words - a running turn renders "Type a message - added to the queue",
        an idle one its ordinary prompt. Once the draft is staged the
        placeholder is gone by design, so the control itself answers: a running
        turn paints the warm stop disc, an idle lane the arrow. When neither
        can be read the surface is UNREADABLE (``None``), never busy: the
        absence of a readable control is not proof of a running turn. Measured
        2026-12-03 (the filing's own evidence): both owed deliveries deferred
        for ~3.5 hours as "lane busy: neither the prompt line nor the send
        control could be read" against an idle app, because unreadable had been
        folded into busy. Unreadable now refuses by name at the caller; it
        never defers as occupancy.
        """
        hit = self.prompt_hit(frame, step)
        if hit is not None:
            if "addedtothequeue" in self._norm(hit.get("text")):
                return True, "the composer offers to queue"
            return False, "the composer shows its ordinary prompt"
        running = self.control_running(frame)
        if running is None:
            return None, LANE_UNREADABLE
        if running:
            return True, "the send control shows the running turn's stop disc"
        return False, "the send control shows its arrow"

    def locate_placeholder(self, frame):
        """Find the composer's own prompt line and the row it sits on.

        Returns ``(point, region)`` or None. The point is the prompt's own
        center, so the click lands in the editor this lane shows instead of at
        the center of a rectangle measured on another layout.
        """
        hit = self.prompt_hit(frame)
        if hit is None:
            return None
        box = hit["box"]
        point = [round((box[0] + box[2]) / 2), round((box[1] + box[3]) / 2)]
        region = composer_text_region(box, frame.size,
                                      card_right=composer_card_edge(frame))
        self.audit.append("verification", step_id="composer-prompt-located",
                          box=list(box), region=list(region))
        return point, region

    def record_chip_calibration(self, box, reading, frame):
        """Record the box a proven reading came from as the install's chip box.

        `_calibrated_chip_box` reads this file, so a layout that moved is cured
        for every later tick by the run that measured it. A write that fails is
        named in the audit and never blocks the reading itself.
        """
        payload = {"region": [int(part) for part in padded_box(box, frame.size)],
                   "reads": reading[:80],
                   "measured": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                   "window": list(frame.size),
                   "source": f"{self.output.name}/tier-chip-locate-band.png"}
        try:
            CHIP_CALIBRATION.parent.mkdir(parents=True, exist_ok=True)
            CHIP_CALIBRATION.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        except OSError as error:
            self.audit.append("escalation", step_id="chip-calibration-write",
                              reason=str(error)[:200])
            return False
        self.audit.append("verification", step_id="chip-calibration",
                          box=list(box), window=list(frame.size))
        return True

    def reveal_lane_row(self, pages=4, step="reveal-lane"):
        """Bring the lane's own row into view so its selection can be read.

        Measured on claim 7124457637: search, query and select all passed and the
        lane was open, then prepare refused with "no route and no highlighted
        sidebar row" because the walk had left the list scrolled away from the
        row. Visibility is not identity - this only scrolls the row into view,
        and verify_session_identity still requires the highlight or the route.
        Refuses by name when the row is not in the bounded reveal, never guesses.
        """
        frame = self.scroll_sidebar_to_top()
        for page in range(1, pages + 1):
            try:
                frame, rows = self.settled_roster(f"{step}-{page}", SIDEBAR, attempts=4)
            except RuntimeError as error:
                self.audit.append("escalation", step_id=f"{step}-{page}", reason=str(error))
                continue
            if (any(self.exact_session_title(row["text"], self.session_name) for row in rows)
                    or (self.thread != SCM_THREAD and any("y" in row for row in rows)
                        and bool(self.session_candidates(rows, self.session_name, self.project)[0]))):
                self.audit.append("verification", step_id=f"{step}-visible",
                                  page=page, label=self.label)
                return frame, rows
            if not self.scroll_by(f"{step}-scroll-{page}", frame, [196, 850], -400):
                break
            time.sleep(0.8)
            frame = self.frame(f"{step}-{page}-after")
        self.audit.append("escalation", step_id=step, label=self.label,
                          reason="the lane row was not visible in the bounded reveal")
        return frame, []

    def verify_session_identity(self):
        """Prove which session is open, from the app itself.

        The route is the strongest proof, but Chromium only publishes a route
        while its accessibility tree is live, and this window's tree is often
        empty (measured 2026-11-22: zero Document elements on a fresh handle).
        A dead tree is not evidence of the wrong session, so the fallback is
        the settled sidebar with the target's own row highlighted; both
        proofs are recorded, and neither is a model confidence.
        """
        sessions = self.routes()
        if sessions:
            matched = [route for route in sessions if self.thread in route]
            if matched:
                self.audit.append("verification", step_id="active-session-id", exact_id=matched[0],
                                  exposed=sessions[:8])
                # The route is the app's own statement of the open session, so
                # it is also the strongest thing to record: the next claim then
                # resolves this lane by registry UUID even if the store cannot
                # be read (item 12 step 1, #295).
                record_session_uuid(self.thread, matched[0], source="dispatch-route")
                return
            self.audit.append("escalation", step_id="active-session-id", exposed=sessions[:8],
                              reason="no exposed route is the pinned thread; trying the selection")
        if self.standing and self.thread == VISION_THREAD:
            self.verify_vision_seat()
            return
        if self.standing and self.thread == SCM_THREAD:
            derived_uuid = PINNED_UUIDS.get(self.thread) or lookup_local_session_uuid(self.thread)
            if self.selected_exact_session():
                self.audit.append("verification", step_id="active-session-id",
                                  route_fallback="exact-scoped-selection",
                                  thread=self.thread, project=self.project,
                                  pinned_uuid=derived_uuid)
                return
            if (getattr(self, "post_send", False)
                    and (getattr(self, "window", None) is not None
                         or "reveal_lane_row" in getattr(self, "__dict__", {}))):
                self.reveal_lane_row(step="post-send-reveal-lane")
                if self.selected_exact_session():
                    self.audit.append("verification", step_id="active-session-id",
                                      route_fallback="post-send-revealed-exact-selection",
                                      thread=self.thread, project=self.project,
                                      pinned_uuid=derived_uuid)
                    return
            if (getattr(self, "phase", None) != "send"
                    and getattr(self, "allow_navigation", False)
                    and (getattr(self, "window", None) is not None
                         or "navigate_by_session_list" in getattr(self, "__dict__", {}))
                    and self.navigate_by_session_list()
                    and self.selected_exact_session()):
                self.audit.append("verification", step_id="active-session-id",
                                  route_fallback="reopened-exact-scoped-selection",
                                  thread=self.thread, project=self.project,
                                  pinned_uuid=derived_uuid)
                return
            if self.identity_by_continuation():
                return
            # Item 12 step 1 (#295): the lane's registry entry IS its address.
            # A dead accessibility tree and an unreadable selection ring are not
            # evidence of the wrong session, and refusing on them left SCM-A held
            # with "the exact pinned session route is required" while its registry
            # entry agreed with the pinned UUID.
            # A4 ratification: the registry may CONFIRM the canon row when the
            # app's route cannot be read; it may never designate a session. The
            # fences live in lane_manifest.registry_may_stand, so the delivery
            # path and its test read one rule instead of an inline comparison
            # that accepted any recorded value for an unpinned lane.
            recorded, fallback_reason = registry_identity(self.thread)
            if recorded:
                self.audit.append("verification", step_id="active-session-id",
                                  route_fallback="registry-session-of-record",
                                  reason=fallback_reason,
                                  thread=self.thread, project=self.project,
                                  pinned_uuid=derived_uuid)
                return
            self.audit.append("escalation", step_id="registry-session-of-record",
                              reason=fallback_reason, thread=self.thread)
            raise RuntimeError("the exact pinned session route is required for this "
                               f"standing dispatch ({fallback_reason})")
        if not sessions and (getattr(self, "post_send", False)
                             or (self.phase != "send" and getattr(self, "allow_navigation", True))):
            # The walk that opened the lane can leave the list scrolled past its
            # row; the selection is still the proof, it just has to be in view.
            step_name = "post-send-reveal-lane" if getattr(self, "post_send", False) else "reveal-lane"
            self.reveal_lane_row(step=step_name)
        # Measured 2026-11-27 across dyn-7227546381 and dyn-7227786555: the select
        # phase confirmed this same selection on this same screen, while prepare's
        # three-second probe reported no highlighted row - this theme paints its
        # band late and faintly, so the probe needs the time the selection itself
        # is given elsewhere. A longer window cannot invent a row: the row still
        # has to match the lane.
        if self.selected_label_matches(wait=10):
            self.audit.append("verification", step_id="active-session-row", label=self.label,
                              source="settled sidebar selection")
            return
        if self.allow_navigation and self.navigate_by_session_list():
            if self.selected_label_matches(wait=10):
                self.audit.append("verification", step_id="active-session-row", label=self.label,
                                  source="re-opened from the project session list")
                return
        row = self.find_highlighted_row()
        if row and self.row_matches(row["text"], self.session_name):
            self.audit.append("verification", step_id="active-session-row", label=self.label,
                              row=row["text"], source="highlight found in the project list")
            return
        # Send must never navigate, and the accessibility tree is intermittent. The
        # draft is the one thing that cannot be stale: it was typed into this
        # session by this run's prepare, and the app keeps drafts per session, so
        # its presence in the composer is the identity of the session it holds.
        if self.identity_by_continuation():
            return
        # Measured 2026-11-27 (dyn-7227296013): the lane was open, its transcript
        # on screen and its row visibly boxed, but this theme does not paint the
        # bright selection fill the band detector looks for, so every sidebar
        # proof failed and prepare refused a session it was looking at. The app
        # names the open session in its tab strip, so that reading is the last
        # proof before a refusal.
        if self.open_tab_matches("pinned-open-tab"):
            return
        if self.selection_handoff():
            return
        raise RuntimeError("no route and no highlighted sidebar row identified the pinned session "
                           f"({self.label})")

    def selection_handoff(self, step="identity-from-select"):
        """Take this run's own select proof, for the same lane and only while fresh.

        Measured 2026-11-27: select verified the selection on screen and prepare,
        seconds later, could not re-derive it from a theme whose selected row is
        a faint outline rather than a fill. The proof exists; re-deriving it is
        what fails. The runner records it once per run, and this reads it back
        only for this lane, only from this run's own directory, and only inside
        a fifteen-minute window - nothing a stale or different run could supply.
        """
        path = Path(self.output).parent / "selection.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            self.audit.append("escalation", step_id=step, reason=str(error)[:160])
            return False
        if str(record.get("thread") or "") != str(self.thread):
            self.audit.append("escalation", step_id=step, thread=record.get("thread"),
                              reason="the recorded selection is another lane")
            return False
        try:
            at = datetime.fromisoformat(str(record.get("at") or "").replace("Z", "+00:00"))
        except ValueError:
            self.audit.append("escalation", step_id=step, reason="the recorded selection has no time")
            return False
        age = (datetime.now(timezone.utc) - at).total_seconds()
        if not 0 <= age <= 900:
            self.audit.append("escalation", step_id=step, age=round(age),
                              reason="the recorded selection is outside its window")
            return False
        self.audit.append("verification", step_id=step, thread=self.thread,
                          source="this run's select phase", age=round(age))
        return True

    def open_tab_matches(self, step="open-tab"):
        """Does the transcript pane's title name this lane?

        The title is small type, and line OCR drops its numeral (measured
        2026-11-27, dyn-7227546381: "Lane 1" came back as "lanelv", which cannot
        be told apart from "Lane 2" by similarity). So the proof is the exact
        locator the driver already trusts for "Search chats": it matches the
        label itself against the title region instead of reading glyphs. The
        line reading is kept in the audit for transparency, never used to decide.
        """
        try:
            frame = self.frame(f"{step}-capture")
        except RuntimeError as error:
            self.audit.append("escalation", step_id=step, reason=str(error))
            return False
        try:
            point = self.locate_exact_text(step, frame, self.label, OPEN_TAB_REGION)
        except RuntimeError as error:
            try:
                lines = self.read_lines(f"{step}-read", frame, OPEN_TAB_REGION)
                reading = self._norm(" ".join(lines))[:80]
            except RuntimeError:
                reading = ""
            self.audit.append("escalation", step_id=step, label=self.label,
                              reading=reading, reason=str(error)[:200])
            return False
        self.audit.append("verification", step_id=step, label=self.label,
                          source="the open session title, matched exactly",
                          point=list(point)[:2])
        return True

    def verify_vision_seat(self):
        if not self.selected_label_matches(wait=3):
            raise RuntimeError("the vision-seat row was not visibly selected")
        self.require_cached_session("verify-vision-seat-cached-id",
                                    PINNED_UUIDS[VISION_THREAD].encode())
        for attempt in range(6):
            frame = self.frame(f"vision-seat-work-{attempt}")
            lines = self.read_lines(f"vision-seat-work-{attempt}", frame, (630, 350, 1550, 750))
            words = self._norm(" ".join(lines))
            if "scmessenger" in words and "obsoleteguard" in words:
                self.yes("verify-vision-seat-work", frame,
                         "Does the text say SCMessenger had an obsolete guard that was being removed?",
                         region=(630, 350, 1550, 750))
                self.audit.append("verification", step_id="vision-seat-identity",
                                  source="selected title, cached UUID, and matching last work")
                return
            draft = self._norm(" ".join(self.read_lines(
                f"vision-seat-draft-{attempt}", frame, (640, 745, 1530, 1048))))
            if "harnessjevvisiondriverfullstandup" in draft and "implementationlane" in draft:
                self.yes("verify-vision-seat-mission", frame,
                         "Does the text describe the harness vision driver full standup mission?",
                         region=(640, 745, 1530, 1048))
                self.audit.append("verification", step_id="vision-seat-identity",
                                  source="selected title, cached UUID, and matching mission draft")
                return
            time.sleep(2)
        raise RuntimeError("the vision-seat selected view did not expose the expected last work")

    def _submit_staged_carrier_arrow(self, frame, started):
        """Submit an already-staged /mission carrier via the verified white up-arrow button."""
        region = SEND_CONTROL
        self.yes("vision-staged-start-arrow", frame,
                 "Does this crop show a white button containing a black upward arrow?", region=region)
        point = _send_arrow_bbox(frame, region=region)
        if point is None:
            raise RuntimeError("the staged mission's arrow outline was not located")
        fresh = self.frame("vision-staged-before-click")
        if not composer_unchanged(frame.crop(COMPOSER), fresh.crop(COMPOSER)):
            raise RuntimeError("the staged mission changed before the start action")
        self.verify_session_identity()
        if time.monotonic() - started > 60:
            raise RuntimeError("the staged mission verification expired before start")
        marker = (self.output.parent
                  / f"harness-freebuff-{self.thread}-staged-start-20261122.json")
        with marker.open("x", encoding="utf-8") as handle:
            json.dump({"thread": self.thread, "step": "vision-submit-staged-mission",
                       "evidence": self.output.name}, handle)
        self.act("vision-submit-staged-mission", CLICK,
                 {"control": f"{self.label} staged mission start arrow",
                  "point": point, "size": list(frame.size)})
        self.post_send = True
        for attempt, delay in enumerate((2.0, 4.0, 6.0, 8.0), start=1):
            time.sleep(delay)
            current = self.frame(f"vision-staged-response-{attempt}")
            if not self.stop_visible(current):
                continue
            if attempt == 1:
                time.sleep(2.0)
                current = self.frame("vision-staged-response-1-confirm")
                if not self.stop_visible(current):
                    continue
            self.verify_session_identity()
            self.audit.append("verification", step_id="vision-running-after-staged-arrow", stop_cue=True)
            return
        raise RuntimeError("the staged mission was submitted once but a sustained Stop cue was not verified")

    def resume_vision_mission(self):
        frame = self.settle_view("vision-before-resume")
        self.verify_session_identity()
        if self.stop_visible(frame):
            raise RuntimeError("the requested session is already running; no restart input")
        started = time.monotonic()
        options = {"resume": "A visible button labeled Resume mission.",
                   "other": "No button labeled Resume mission is visible."}
        route = self.choose("vision-resume-route", frame, "Which button is visible?", options,
                            region=(630, 590, 1550, 960))
        if route == "resume":
            region = (630, 590, 1550, 960)
            point, box = self.locate_exact_text("vision-resume-ocr", frame, "Resume mission", region, with_bounds=True)
            scope = (box[0] - 6, box[1] - 5, box[2] + 6, box[3] + 5)
            self.yes("vision-resume-confirm", frame, "Does the button say Resume mission?", region=scope)
            fresh = self.frame("vision-resume-readback")
            if fresh.crop(scope).tobytes() != frame.crop(scope).tobytes():
                raise RuntimeError("the Resume mission control changed before input")
            self.act("vision-resume", CLICK,
                     {"control": f"{self.label} Resume mission", "point": point, "size": list(frame.size)})
            time.sleep(2)
            frame = self.frame("vision-resume-response")
            self.verify_session_identity()
            if self.stop_visible(frame):
                self.audit.append("verification", step_id="vision-running-after-resume", stop_cue=True)
                return
        region = (500, 180, 1600, 1100)
        try:
            point, box = self.locate_exact_text("vision-start-ocr", frame, "Start mission", region, with_bounds=True)
        except RuntimeError:
            staged_lines = self.read_lines("vision-staged-carrier", frame, (640, 745, 1530, 1048))
            if "/mission" in " ".join(staged_lines).casefold():
                self._submit_staged_carrier_arrow(frame, started)
                return
            if route == "other":
                self.prepare_draft()
                self.send_draft()
                return
            raise RuntimeError(
                "Resume mission was clicked but neither Start mission nor a staged /mission start arrow was verified"
            ) from None
        scope = (box[0] - 6, box[1] - 5, box[2] + 6, box[3] + 5)
        self.yes("vision-start-confirm", frame, "Does the button say Start mission?", region=scope)
        fresh = self.frame("vision-start-readback")
        if fresh.crop(scope).tobytes() != frame.crop(scope).tobytes():
            raise RuntimeError("the Start mission control changed before input")
        self.act("vision-start", CLICK,
                 {"control": f"{self.label} Start mission", "point": point, "size": list(frame.size)})
        self.post_send = True
        time.sleep(3)
        frame = self.frame("vision-start-response")
        self.verify_session_identity()
        if not self.stop_visible(frame):
            raise RuntimeError("Start mission was clicked but a running Stop cue was not verified")
        self.audit.append("verification", step_id="vision-running-after-start", stop_cue=True)

    def start_staged_vision(self, *, focus_cure=False):
        """Complete the staged mission produced by the recorded Resume action."""
        started = time.monotonic()
        frame = self.frame("vision-start-before-focus")
        if self.window.api.foreground() != self.window.handle:
            self.verify_freebuff_logo(frame, "vision-start-window")
            self.act("vision-start-foreground", FOCUS, {"title": self.window.title})
        frame = self.settle_view("vision-staged-before-start")
        self.verify_session_identity()
        if self.stop_visible(frame):
            raise RuntimeError("the requested session is already running; no restart input")
        draft = self._norm(" ".join(self.read_lines("vision-staged-heading", frame, (640, 745, 1530, 1048))))
        if "harnessjevvisiondriverfullstandup" not in draft:
            raise RuntimeError("the resumed vision mission is not visibly staged")
        self.yes("vision-staged-mission", frame,
                 "Does this editor contain the harness vision driver full standup mission?",
                 region=(640, 745, 1530, 1048))
        region = SEND_CONTROL
        self.yes("vision-staged-start-arrow", frame,
                 "Does this crop show a white button containing a black upward arrow?", region=region)
        point = _send_arrow_bbox(frame, region=region)
        if point is None:
            raise RuntimeError("the staged mission's arrow outline was not located")
        fresh = self.frame("vision-staged-before-click")
        if not composer_unchanged(frame.crop(COMPOSER), fresh.crop(COMPOSER)):
            raise RuntimeError("the staged mission changed before the start action")
        self.verify_session_identity()
        if time.monotonic() - started > 60:
            raise RuntimeError("the staged mission verification expired before start")
        suffix = "-focus-cure" if focus_cure else ""
        marker = (Path(os.environ["LOCALAPPDATA"]) / "harness-freebuff-runner" /
                  f"vision-start-7111294374{suffix}.json")
        with marker.open("x", encoding="utf-8") as handle:
            json.dump({"thread": self.thread, "step": "vision-start-staged"}, handle)
        self.act("vision-submit-staged-mission", CLICK,
                 {"control": "Vision Driver staged mission start arrow", "point": point, "size": list(frame.size)})
        for attempt, delay in enumerate((2, 8, 15), start=1):
            time.sleep(delay)
            current = self.frame(f"vision-staged-response-{attempt}")
            running = self.stop_visible(current)
            if running and attempt == 3:
                self.audit.append("verification", step_id="vision-running", stop_cue=True,
                                  observation_seconds=25)
                return
            if not running:
                notice = self._norm(" ".join(self.read_lines(
                    f"vision-staged-notice-{attempt}", current, (630, 350, 1550, 960))))
                draft = self._norm(" ".join(self.read_lines(
                    f"vision-staged-returned-draft-{attempt}", current, (640, 745, 1530, 1048))))
                if ("yourfreesessionhasexpired" in notice
                        and "harnessjevvisiondriverfullstandup" in draft):
                    raise RuntimeError("platform returned the staged mission with: Your free session has expired. "
                                       "Send your message again to start a new one.")
        raise RuntimeError("the staged mission was submitted once but a sustained Stop cue was not verified")

    def identity_by_continuation(self):
        """Prove the session from the approved continuation or preserved foreign draft.

        The app keeps drafts per session, so the continuation typed into this lane
        after it was proved identifies the session it was typed into. Measured
        2026-11-24 on 7126349762: at send time the selection was drawn as an
        outline the fill probe cannot see, while the draft read back exactly.
        Under Standing Rule 7183684276, a verified foreign-staged draft marker
        recorded in prepare similarly identifies the exact session at send-only.
        """
        if self.phase != "send":
            return False
        pinned = PINNED_UUIDS.get(self.thread) or lookup_local_session_uuid(self.thread)
        marker_path = self._foreign_staged_marker()
        if marker_path is not None and marker_path.is_file():
            try:
                foreign_data = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                foreign_data = {}
            excerpt = self._norm(foreign_data.get("excerpt") or "")
            if foreign_data.get("thread") == self.thread and len(excerpt) >= 12:
                if self.saw_text("send-identity-foreign", self.frame("send-identity"),
                                 COMPOSER_TEXT, excerpt):
                    self.require_foreground()
                    self.audit.append("escalation", step_id="send-identity-foreign-present",
                                      thread=self.thread, excerpt=excerpt[:80])
                    # A foreign draft in this session's composer is not this lane's
                    # continuation. Sending the continuation on top of it, or
                    # treating the draft as the lane's identity, is how a send can
                    # carry someone else's text: the honest end here is a named
                    # refusal that leaves the draft untouched.
                    raise RuntimeError(
                        "the pinned session's composer holds a foreign staged draft "
                        f"({excerpt[:60]!r}), not this lane's approved continuation; "
                        "the draft is preserved and nothing was sent")
        if not self.text:
            return False
        identity_frame = self.frame("send-identity")
        if not self.saw_text(
                "send-identity-draft", identity_frame,
                self.input_text_region(identity_frame, "send-identity-input"),
                self.text):
            return False
        self.require_foreground()
        self.audit.append("escalation", step_id="identity-on-draft",
                          reason="no route and no readable selection ring; identity rests on the "
                                 "approved continuation this lane already holds")
        self.audit.append("verification", step_id="active-session-id",
                          route_fallback="staged-continuation", thread=self.thread,
                          project=self.project, pinned_uuid=pinned)
        return True

    def verify_active_session(self):
        """Prove the active document is the pinned thread, by route or selection.

        Measured 2026-11-24 on dispatch 7125887396: prepare proved this lane four
        times over, typed the continuation exactly once, and the send then refused
        with "the active FreeBuff document did not expose the exact pinned thread"
        because the accessibility helper returned [] on this handle - the dead tree
        that routes() already documents, re-measured on the live window the same
        way. A channel that is usually absent cannot be the only identity a send
        may stand on, so the proofs are ordered and each is recorded by source:

        1. the exposed accessibility route, exactly one and naming this thread;
        2. the settled exact-selection for the pinned label in its pinned project;
        3. at send only, the approved continuation this lane already holds, which is
           exact because the app keeps drafts per session (7126349762 measured the
           selection ring drawn as an outline the fill probe cannot see, while the
           draft read back exactly).

        The send's other bounds are untouched: freshness, one send, no navigation,
        and the composer pixels must still match the approved frame.
        """
        sessions = self.routes()
        if len(sessions) == 1 and self.thread in sessions[0]:
            self.require_foreground()
            self.audit.append("verification", step_id="active-session-id", exact_id=sessions[0],
                              source="accessibility-route")
            return
        self.audit.append("escalation", step_id="active-session-id", exposed=sessions[:8],
                          reason="no single exposed route is the pinned thread; trying the selection")
        if not self.standing:
            raise RuntimeError("the active FreeBuff document did not expose the exact pinned thread")
        pinned = PINNED_UUIDS.get(self.thread) or lookup_local_session_uuid(self.thread)
        if self.selected_exact_session():
            if pinned and pinned != self.thread and not pinned.startswith(self.thread):
                raise RuntimeError("the selected lane is not the pinned thread")
            self.require_foreground()
            self.audit.append("verification", step_id="active-session-id",
                              route_fallback="exact-scoped-selection", thread=self.thread,
                              project=self.project, pinned_uuid=pinned)
            return
        # Third proof, and the one this app makes exact: a draft is kept per
        # session, so the continuation typed into this lane after it was proved
        # identifies the session it was typed into. Measured 2026-11-24 on 7126349762,
        # where the selection ring at send time was drawn as an outline the fill probe
        # cannot see; the draft was read back exactly, and the send bounds below still
        # hold (unchanged composer pixels since approval, freshness, one send).
        if self.identity_by_continuation():
            return
        raise RuntimeError("the active FreeBuff document did not expose the exact pinned thread")

    def read_app_structure(self, *options):
        hwnd = self.require_foreground()
        helper = Path(__file__).with_name("windows_freebuff_active_session.ps1")
        result = osal.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                           str(helper), "-Window", str(hwnd), *options], timeout=8)
        if not result.ok:
            raise RuntimeError("the scoped FreeBuff accessibility evidence could not be read")
        self.require_foreground()
        return json.loads(result.stdout)

    def verify_freebuff_logo(self, frame, step):
        hwnd = self.window.require_window()
        box = (87, 73, 218, 107)
        self.locate_exact_text(f"{step}-ocr", frame, "Freebuff", box)
        self.audit.append("verification", step_id=step, hwnd=hwnd, pid=self.window.process,
                          exact_label="Freebuff", source="native-window-and-ocr")

    def require_cached_session(self, step, session_id):
        profile = Path(os.environ["APPDATA"]) / "Freebuff" / "Partitions"
        stores = ("*/Local Storage/leveldb", "*/IndexedDB/https_freebuff.com_0.indexeddb.leveldb")
        for store in stores:
            for root in profile.glob(store):
                for path in root.iterdir():
                    if path.suffix not in (".log", ".ldb"):
                        continue
                    try:
                        with path.open("rb") as handle:
                            tail = b""
                            while block := handle.read(1024 * 1024):
                                data = tail + block
                                if session_id in data:
                                    self.audit.append("extraction", step_id=step,
                                                      exact_id=session_id.decode("ascii"), store=store)
                                    return
                                tail = data[-len(session_id):]
                    except OSError:
                        continue
        raise RuntimeError("the exact UUID was absent from the FreeBuff session stores")

    def read_lines(self, step, frame, region):
        left, top, right, bottom = region
        crop = frame.crop(region)
        crop = crop.resize((crop.width * 3, crop.height * 3))
        path = (self.output / f"{step}-text.png").resolve()
        self.image_ops.invert(self.image_ops.grayscale(crop)).save(path)
        result = osal.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                           str(Path(__file__).with_name("windows_ocr_exact.ps1")),
                           "-Path", str(path), "-ReadLines"], timeout=10)
        if not result.ok:
            return []
        return [(line.get("text") or "").strip()
                for line in json.loads(result.stdout).get("lines") or []]

    def read_line_boxes(self, step, frame, region, scale=2):
        """OCR one crop and keep each line's own box, in frame coordinates.

        `read_lines` answers what a fixed crop says. A search has to answer
        where the text is, so the box must come back with the words instead of
        being guessed from a rectangle stored days earlier.

        The upscale is capped (``ocr_scale``): the control-row band spans the
        whole frame width, and at 1920 wide the 2x crop was 3840 px - the OCR
        engine threw, `locate_chip` returned None as it must, and the input
        read had no anchor left, so a delivery refused as ``input-unlocated``
        (measured 2026-12-02, duty 7272821133 on a 1920x1140 window). The cap
        keeps the region and maps the boxes back at the scale actually used.
        """
        left, top, right, bottom = region
        crop = frame.crop(region)
        scale = ocr_scale(crop.width, scale)
        crop = crop.resize((max(1, round(crop.width * scale)),
                            max(1, round(crop.height * scale))))
        path = (self.output / f"{step}-band.png").resolve()
        self.image_ops.invert(self.image_ops.grayscale(crop)).save(path)
        result = osal.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File",
                           str(Path(__file__).with_name("windows_ocr_exact.ps1")),
                           "-Path", str(path), "-ReadLines"], timeout=10)
        if not result.ok:
            raise RuntimeError(f"{step}: the control row could not be read")
        lines = []
        for line in json.loads(result.stdout).get("lines") or []:
            words = [word for word in (line.get("words") or [])
                     if isinstance(word.get("x"), (int, float))]
            if not words:
                continue
            lines.append({
                "text": (line.get("text") or "").strip(),
                "box": (left + round(min(word["x"] for word in words) / scale),
                        top + round(min(word["y"] for word in words) / scale),
                        left + round(max(word["x"] + word.get("w", 0) for word in words) / scale),
                        top + round(max(word["y"] + word.get("h", 0) for word in words) / scale)),
            })
        return lines

    def saw_text(self, step, frame, region, wanted):
        """Is this text on screen, allowing the slips the OCR engine makes?"""
        lines = self.read_lines(step, frame, region)
        reading = self._norm(" ".join(lines))
        target = self._norm(wanted)
        self.audit.append("extraction", step_id=f"{step}-reading", text=reading[:300])
        if not target or not reading:
            return False
        if target in reading:
            return True
        # A long dispatch scrolls the editor: the visible window is the caret's
        # own tail, not the whole prompt. Measured 10:10Z on 07c3d979: the draft
        # held the approved prompt (the read began mid-sentence at "at least 20
        # seconds apart") and a whole-text ratio refused it, parking a delivered
        # duty. A visible window that sits inside the approved text, or matches
        # its own tail, is the same proof at the size the editor actually shows.
        if len(reading) >= 40 and reading in target:
            self.audit.append("verification", step_id=f"{step}-window",
                              chars=len(reading), source="a window of the approved text")
            return True
        if len(reading) >= 40 and len(target) > len(reading):
            tail = target[-len(reading):]
            if SequenceMatcher(None, tail, reading).ratio() >= 0.9:
                self.audit.append("verification", step_id=f"{step}-tail-window",
                                  chars=len(reading), source="the approved text's own tail")
                return True
        # A window can fail both shapes above at once: OCR garbles a word
        # inside it, so it is not an exact substring, and the band clips its
        # last line, so it is not the target's tail either. Measured 17:36Z
        # on a3069ca0 (DELIVERY-PROOF-12): the retry read
        # '...timerread11436hangenothingelseintherepositoryforthisduty...'
        # - one garble inside a middle window - refused a draft the cleanup
        # path identified as this dispatch's own seconds later by a
        # 50-character run ('own-draft-run'). The run is the codebase's own
        # identity standard, the same one own_draft_visible applies: a
        # window sharing a run of 30+ normalised characters with the wanted
        # text is that text at the fidelity the read actually has.
        if len(reading) >= 40:
            match = SequenceMatcher(None, target, reading).find_longest_match(
                0, len(target), 0, len(reading))
            if match.size >= 30:
                self.audit.append("verification", step_id=f"{step}-run-window",
                                  chars=match.size,
                                  source="a run of the approved text in the visible window")
                return True
        return SequenceMatcher(None, target, reading).ratio() >= 0.9

    def locate_staged_text(self, frame):
        """Find this lane's own draft line, and the row it sits on.

        Returns ``(point, region)`` or None. Send runs in its own child process,
        so the row prepare measured is not in scope there; it is measured again
        from the frame rather than assumed from a stored strip that may be
        reading another pane (measured 2026-11-29: that strip read
        'loginwithbitbuclskills' while the draft sat in the composer).
        """
        wanted = self._norm(self.text)
        if not wanted:
            return None
        try:
            band = self.frame_composer_band(frame)
            # Same measurement as prompt_hit: the draft line is read at 3x in a
            # band that stops at the message column.
            lines = self.read_line_boxes("composer-staged-band", frame, band, scale=3)
        except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as error:
            audit = getattr(self, "audit", None)
            if audit is not None:
                audit.append("escalation", step_id="composer-staged-failed",
                             reason=str(error)[:200])
            return None
        hits = [line for line in lines if wanted in self._norm(line.get("text"))]
        self.audit.append("extraction", step_id="composer-staged-band", band=list(band),
                          hits=[line["text"][:60] for line in hits][:4])
        if len(hits) != 1:
            return None
        box = hits[0]["box"]
        point = [round((box[0] + box[2]) / 2), round((box[1] + box[3]) / 2)]
        region = composer_text_region(box, frame.size,
                                      card_right=composer_card_edge(frame))
        self.audit.append("verification", step_id="composer-staged-located",
                          box=list(box), region=list(region))
        return point, region

    def send_region(self, frame):
        """The Send control's own region: the card's end on this frame.

        The column edge is measured (``message_column_right`` falls back to the
        card's own edge when the pane is closed), so the target can never be
        built outside the card - measured 2026-12-01, the full-width fallback put
        it at 1849 on a 1920 window whose card ends at 1595.
        """
        located = self.locate_chip(frame)
        if located is None:
            # Measured 2026-12-02: the chip's caret is not read when its label is
            # long, but the control's own disc is. Targeting the disc keeps the
            # click on the button this frame draws instead of the stored
            # rectangle, which on this layout sits over the microphone.
            disc = composer_control_box(frame) or composer_control_candidate(frame)
            if disc is not None:
                region = (max(0, disc[0] - 2), max(0, disc[1] - 2),
                          disc[2] + 2, disc[3] + 2)
                self.audit.append("verification", step_id="send-control-region",
                                  region=list(region),
                                  source="the send control's own disc")
                return region
            # No chip to hang the row on: the card's own edge is the only
            # measurement, and a frame that cannot be measured (a stub, a closed
            # window) keeps the stored control instead of guessing one from the
            # frame's width.
            right = composer_card_right(frame)
            if right is None:
                return SEND_CONTROL
            region = send_control_region(right, (0, control_region(frame)[1]))
            self.audit.append("verification", step_id="send-control-region",
                              region=list(region),
                              source="the card edge without a model chip")
            return region
        region = send_control_region(message_column_right(frame), located[1])
        self.audit.append("verification", step_id="send-control-region",
                          region=list(region), source="the composer's control row")
        return region

    def verify_draft(self, frame, *, receipt_backed=None):
        """Read the staged draft back, receipt-backing the send phase.

        Item-12: in the send (and deliver) phase the act's receipt - not this
        read - proves the delivery, so an unreadable band is recorded and the
        send proceeds to write its receipt. Outside the send phase the read is
        still the gate: a draft that cannot be read back before the send it was
        staged for is refused by name, never inferred.
        """
        if receipt_backed is None:
            receipt_backed = getattr(self, "phase", None) in {"send", "deliver"}
        try:
            return self._read_staged_text(frame)
        except (LaneTurnBoundary, Deferred, RendererLost):
            raise
        except (UIUnreadable, RuntimeError) as error:
            if not receipt_backed:
                raise
            self.draft_readback = str(error)[:200]
            self.audit.append("verification", step_id="verify-staged-text-unreadable",
                              receipt_backed=True, target=self.thread,
                              reason=self.draft_readback,
                              source="item-12: the act's receipt proves the send")
            return frame

    def _read_staged_text(self, frame):
        pointer = self.text == DISK_POINTER
        region = (644, 949, 1528, 1039) if pointer else (640, 925, 1540, 1045)
        if not pointer:
            # The row the prompt line was measured on is where this draft lands;
            # the stored rectangle assumes a layout this window may not have.
            region = getattr(self, "composer_text_region", None)
            if region is None:
                located = self.locate_staged_text(frame)
                if located is not None:
                    _, region = located
                    self.composer_text_region = region
            if region is None:
                region = (640, 925, 1540, 1045)
        if pointer:
            self.locate_exact_text("read-exact-draft", frame, self.text, region, whole=True)
        elif not self.saw_text("read-exact-draft", frame, region, self.text):
            time.sleep(0.4)  # A blinking caret can obscure the last OCR glyph.
            frame = self.frame("draft-ocr-retry")
            self.verify_lane(frame)
            if not self.saw_text("read-exact-draft-retry", frame, region, self.text):
                if (getattr(self, "phase", None) != "send"
                        and not getattr(self, "recovering", False)
                        and hasattr(self, "reloaded")
                        and self.reloaded(frame)
                        and self.reestablish_if_reloaded("draft-verify")):
                    return self.frame("draft-verify-recovered")
                raise RuntimeError(f"the draft was not read back as {self.text!r}")
        primary_region = region
        if not pointer:
            # Ask about the draft's own lines, not the strip the overlays sit in:
            # measured 2026-12-03, the band located from the card's geometry
            # carried the ad card's bottom edge and a "Resume mission" toast, so
            # the confirmation answered about those and returned 0.42 against a
            # composer that provably held the staged text (OCR read it exactly).
            try:
                lines = self.read_line_boxes("read-draft-lines", frame, region, scale=3)
            except (RuntimeError, OSError, AttributeError, TypeError, ValueError) as error:
                lines = None
                self.audit.append("escalation", step_id="draft-lines-unread",
                                  reason=str(error)[:200])
            tight = matching_lines_band(lines, self.text)
            if tight is not None:
                width, height = frame.size
                tight = (tight[0], tight[1], min(tight[2], width),
                         min(tight[3], height))
                self.audit.append("verification", step_id="own-draft-lines",
                                  band=list(tight),
                                  lines=len(lines or ()),
                                  source="the staged text's own OCR lines")
                region = tight
        if pointer:
            self.yes("verify-staged-text", frame,
                     "Is this user-entered text a D-007 mission pointer?",
                     region=region)
            return frame
        # A primary read outranks a second opinion. The staged text was already
        # read back off this frame before this point (a read that did not match
        # raises by name), so when the OCR lines carry the whole staged text the
        # question is redundant - and it was also wrong: measured 2026-12-04 on
        # the SCMessenger duty, Jev answered 0.19 about a composer whose text
        # the OCR had just read verbatim (`acontinueinfull`), and a delivery
        # with the message typed stopped there. The exact comparison is
        # the same squash_text the carrying read uses; a partial read still
        # asks the model, and the model's 0.90 is untouched.
        wanted = squash_text(self.text)
        joined = squash_text(" ".join(line.get("text") or "" for line in (lines or ())))
        if wanted and wanted == joined:
            self.audit.append("verification", step_id="verify-staged-text-primary",
                              source="an exact OCR read of the staged text",
                              band=list(primary_region), characters=len(wanted))
            return frame
        self.yes("verify-staged-text", frame,
                 f"Does the visible text read exactly '{self.text}'?",
                 region=region)
        return frame

    def prepare_pointer(self):
        self.text = DISK_POINTER
        self.goal = "Steer the running verified Disk Audit session to the pinned D-007 artifact."
        frame = self.frame("disk-before-steering")
        self.verify_lane(frame)
        region = (645, 944, 1170, 1015)
        self.yes("verify-disk-queue", frame,
                 "Does the empty composer placeholder say 'added to the queue'?",
                 region=region)
        point = self.locate_exact_text("locate-empty-queue", frame,
                                       "Type a message — added to the queue", region)
        self.act("focus-disk-composer", CLICK,
                 {"control": f"{self.label} composer", "point": point, "size": list(frame.size)})
        self.act("type-d007-pointer", TYPE, {"text": self.text})
        time.sleep(3)
        self.verify_draft(self.frame("disk-pointer-staged"))

    _PRE_CLICK_REFUSALS = (
        "FreeBuff is not the foreground window",
        "the standing composer changed after approval",
        "owner desktop activity resumed before input",
        "the verified send window expired before input",
    )

    def prior_send_refused_before_input(self):
        """Did the prior marker's send-once fail before any renderer click?"""
        trace = self.output / "driver.jsonl"
        if not trace.is_file():
            return False
        rows = []
        for line in trace.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        for row in reversed(rows):
            if row.get("kind") == "action" and row.get("step_id") == "send-once" and not row.get("ok"):
                detail = row.get("detail", "")
                return any(reason in detail for reason in self._PRE_CLICK_REFUSALS)
            if row.get("kind") == "action" and row.get("step_id") == "send-once" and row.get("ok"):
                return False
        return False

    def type_literal(self, text):
        """Type a project name into a field this adapter already focused."""
        self.require_foreground()
        keyboard = osal._WindowsInputApi()
        for character in text:
            self.emit_local_input(keyboard.type_text, character)
        self.audit.append("verification", step_id="project-name-typed", text=text)

    def create_project(self, name):
        """R10: create the project and hand back the row that now names it."""
        row = create_project(self, name)
        self.label = name
        self.handoff = row
        return row

    def _foreign_staged_marker(self):
        output = getattr(self, "output", None)
        return (output.parent / "foreign-staged-send-only.json") if output is not None else None

    _CLEAR_BACKSPACES = 320
    _CLEAR_PASSES = 8

    def relay_composer_text(self, written, frame):
        """File unrecognizable composer text VERBATIM before preserving it.

        Relay-before-preserve (#684 c.7125400686, bounded by F-COMPOSER-DRAFT-01):
        if the classification is ever wrong the text is fully recoverable from
        the issue, and oversight can fold anything worthwhile into a later
        steer. The filing is a precondition of the preserve decision, so a
        failed relay raises and the lane parks rather than touching the text.
        """
        # Import the module, not names: 'ISSUE' was imported here for months
        # without existing on the watch, and the first run that reached this
        # relay died with ImportError 36 s after the lane went idle (measured
        # b8601c27, 11:49:11Z). A missing optional constant is not a reason to
        # abandon a run that has already read the owner's text.
        from . import windows_freebuff_watch as watch_module
        issue_comment = watch_module.issue_comment

        reading = " ".join(written)
        excerpt = self._norm(reading)[:400]
        sha = hashlib.sha256(reading.encode("utf-8")).hexdigest()
        issue_comment(
            f"Vision composer relay (A1, ruling 7208601549) / `{self.thread}`: the "
            "composer holds text this dispatch did not write - an owner draft or "
            "unrecognized content. It is being preserved byte-identical: this "
            "dispatch will not clear, overwrite or type over it.\n\n"
            f"Verbatim reading: {excerpt!r}\n\n"
            f"SHA-256 of the reading: `{sha}`. Screenshot: the run's own "
            "`lane1-before-draft` capture in that run's evidence directory.\n\n"
            "If this was the owner's draft, say so here: the text is preserved in "
            "this comment, and A1 parks on anything that reads as a person's writing.")
        self.audit.append("verification", step_id="composer-text-relayed", sha256=sha,
                          excerpt=excerpt[:120],
                          issue=getattr(watch_module, "ISSUE", None),
                          source="relay-before-preserve")
        return excerpt

    def relay_draft_before_clear(self, draft):
        """File the exact editor value and verify the queue stored it intact."""
        from .windows_freebuff_watch import post_queue_comment

        sha = hashlib.sha256(draft.encode("utf-8")).hexdigest()
        body = (
            f"FreeBuff composer backup for {self.thread}. The dispatch will clear "
            "this draft only after verifying it still occupies the same composer.\n\n"
            f"SHA-256 of the exact value: {sha}\n\n"
            f"Exact editor value as a JSON string:\n\n    {json.dumps(draft)}"
        )
        try:
            reply = post_queue_comment(body)
        except (RuntimeError, OSError, ValueError):
            raise RuntimeError("composer-foreign-relay-unconfirmed") from None
        if (not isinstance(reply, dict) or not isinstance(reply.get("id"), int)
                or reply["id"] <= 0 or reply.get("body") != body):
            raise RuntimeError("composer-foreign-relay-unconfirmed")
        return sha, reply["id"]

    def clear_composer(self, action, params):
        """Clear the composer and prove it empty before reporting it (G6).

        Plan #295 c.7231390117, G6: "clear = focus, select-all, delete, then
        READ-BACK verify; on a non-empty read-back, one stronger pass (keyboard
        select-all + delete + re-read); if still non-empty, park NAMED with the
        read-back attached - 'cleared' is never reported unverified."

        Pass 1 uses the channel the type path already proved on this renderer:
        WM_CHAR backspaces, which Chrome consumes as deletions. Pass 2 is the
        stronger pass - Ctrl+A then Delete as key messages. Every pass is
        followed by a read of the composer's own text band, so the audit's
        ``composer-cleared`` row carries the reading that earned it. A composer
        still holding text after both passes refuses by name with that reading
        attached, and no ``composer-cleared`` row is written.
        """
        if params.get("control") != f"{self.label} composer":
            raise RuntimeError("the clear request names another control")
        owned_binding = getattr(self, "_owned_clear_guard", None)
        relayed_draft = getattr(self, "_foreign_clear_guard", None)
        if owned_binding or relayed_draft:
            self.verify_composer_session()
            proof, reading = self.composer_write_proof(focused=True)
            binding = owned_binding or relayed_draft[0]
            if proof.binding != binding:
                raise RuntimeError("composer-write-changed-at-clear")
            if owned_binding:
                if not proof.owns(self.text, reading):
                    raise RuntimeError("composer-write-changed-at-clear")
            elif hashlib.sha256(reading.encode("utf-8")).hexdigest() != relayed_draft[1]:
                raise RuntimeError("composer-foreign-changed-after-relay")
            hit = getattr(self, "composer_renderer", None)
            if str(hit) != proof.binding.get("renderer") or not self.renderer_alive(hit):
                raise RuntimeError("composer-write-renderer-changed-at-clear")
            if self.control_running(self.frame("composer-clear-boundary")) is True:
                raise RuntimeError("composer-clear-lane-running")
            if owned_binding:
                proof.record("clear-attempted")
            self._dismiss_with_keys(hit)
            time.sleep(0.3)
            fresh, remaining = self.composer_write_proof(focused=True)
            if fresh.binding != binding or remaining:
                raise RuntimeError("composer-write-clear-unconfirmed")
            self.audit.append("verification", step_id="composer-cleared", verified=True,
                              source="the same editor's exact empty value after one delete")
            return
        if (not getattr(self, "composer_renderer", None)
                or not self.renderer_alive(self.composer_renderer)):
            self.composer_renderer = self.reacquire_renderer("composer")
        hit = self.composer_renderer
        reacquired = False
        empty = False
        reading = ""
        matched = None
        posted = 0
        # One fixed burst cannot empty an editor holding more than it deletes:
        # measured 11:17Z on 73d281c8, a ~700-character draft kept its tail after
        # 320 backspaces ("-ead 2:12:19\"). Change not...") and the clear refused.
        # Backspace does delete on this editor (probed by hand at 11:41Z: a
        # posted 'X' appeared and ten posted backspaces removed ten characters),
        # so the clear now posts _CLEAR_BACKSPACES per pass and re-reads after
        # each pass until the composer is empty, bounded by _CLEAR_PASSES.
        pass_no = 0
        for pass_no in range(1, self._CLEAR_PASSES + 1):
            for attempt in range(1, self._CLEAR_BACKSPACES + 1):
                if attempt % 16 == 1 and not self.renderer_alive(hit):
                    if reacquired:
                        raise RendererLost(
                            "renderer-reacquire-exhausted: the composer renderer went stale "
                            "again during the clear")
                    hit = self.reacquire_renderer("composer")
                    self.composer_renderer = hit
                    reacquired = True
                # Chrome's editor consumes Backspace from the key channel; a bare
                # WM_CHAR is delivered but does not delete (measured 2026-11-27,
                # dyn-7228544294: 320 characters posted, the text read back intact).
                # Post the key pair and the character, to the same verified renderer.
                if not (self.post_renderer_input(hit, 0x0100, 0x08, 1)
                        and self.post_renderer_input(hit, 0x0101, 0x08, 0xC0000001)
                        and self.post_renderer_input(hit, 0x0102, 0x08, 1)):
                    raise RuntimeError("the verified FreeBuff composer refused the dismiss key")
                posted += 1
                if attempt % 16 == 0:
                    time.sleep(0.05)
            time.sleep(0.3)
            empty, reading, matched = self._clear_readback(
                "composer-clear-readback-1" if pass_no == 1
                else f"composer-clear-readback-{pass_no}")
            if empty:
                break
        if not empty:
            # One stronger pass: keyboard select-all, then delete, on the same
            # verified renderer, then read again.
            self._dismiss_with_keys(hit)
            time.sleep(0.3)
            empty, reading, matched = self._clear_readback("composer-clear-readback-final")
        if not empty:
            raise RuntimeError(
                "composer-clear-refused: the composer still holds text after select-all "
                f"and delete ({reading[:120]!r})")
        self.audit.append("verification", step_id="composer-cleared", verified=True,
                          readback=reading[:120], matched_placeholder=matched,
                          characters=posted, passes=pass_no,
                          source="backspaces then read-back; select-all+delete if needed")

    def _clear_readback(self, step):
        """Read the composer's own text band and classify it as empty or not."""
        frame = self.frame(step)
        # R1: the clear's read-back is the input's own band, never a stored
        # rectangle that can include the client's sponsored card - a read that
        # captured the ad could never be cleared, so "the machine text survived
        # the clear" was unfalsifiable (measured 2026-11-30, #295 c.7265897201).
        region = self.input_text_region(frame, f"{step}-input")
        lines = self.read_lines(f"{step}-text", frame, region)
        empty, reading, matched = composer_empty_reading(lines)
        self.audit.append("extraction", step_id=step, empty=empty,
                          readback=reading[:120], matched_placeholder=matched,
                          band=list(region))
        return empty, reading, matched

    def _dismiss_with_keys(self, hwnd):
        """Ctrl+A then Delete as key messages to the verified renderer."""
        # Ctrl down / A / Ctrl up, then Delete; sent as explicit edges so the
        # sequence is auditable and bounded rather than a repeated storm.
        sequence = (("down", 0x11), ("down", 0x41), ("up", 0x41), ("up", 0x11),
                    ("down", 0x2E), ("up", 0x2E))
        for edge, key in sequence:
            if not self.renderer_alive(hwnd):
                raise RuntimeError("the verified FreeBuff composer changed during select-all")
            message = 0x0100 if edge == "down" else 0x0101
            lparam = 0xC0000001 if edge == "up" else 1
            if not self.post_renderer_input(hwnd, message, key, lparam):
                raise RuntimeError("the verified FreeBuff composer refused the select-all key")

    def guard_lane_released(self, frame, step="send-prompt-band"):
        """Stop a send into a lane that is still in a turn.

        A standing restart defers: the app says the text would be queued behind
        the running turn, and clicking now would inject the continuation into
        that turn and then read its stop cue as this send's own success — a false
        "verified running". A scoped restart refuses outright, as before. An
        ordinary one-shot run keeps its own gates.
        """
        busy, why = self.lane_busy(frame, step)
        if busy is None:
            # A0: an unreadable surface is refused by name, not deferred as
            # occupancy and never sent into. The refusal is bounded (it spends
            # the duty's attempt) instead of recycling as a "deferred" that
            # starves the queue behind it.
            raise RuntimeError(
                f"lane unreadable: {why}; the send waits for a readable control "
                "rather than treating an unknown composer as released")
        if not busy:
            return
        if self.standing:
            self._record_deferred_send(frame, why)
            raise Deferred(f"lane busy: {why}; the restart waits for the lane to be released")
        if self.scoped_input:
            raise RuntimeError(f"the lane is still in a turn ({why}); no restart input")
        self.audit.append("verification", step_id="lane-mid-turn", reason=why)

    def reanchor_composer(self, attempts=3, settle=0.5):
        """Re-anchor a composer that changed after it was verified, then send.

        The pre-send guard is right to refuse a send into a composer it has not
        verified; what was wrong was ending the duty there. Measured
        2026-12-03 (state/hold/dyn-7305558847-918dad1a.json: reason "parked:
        deliver: BLOCKED: composer changed between verification and send",
        attempts 7 against cap 5): a staged draft that re-rendered between the
        read and the send spent the duty's whole cap without ever being sent.

        The re-anchor is the same act the freshness window already performs -
        read the composer again - with the one addition the guard needs: the
        draft is re-verified on the fresh frame before the send is allowed. The
        bound keeps a lane that keeps changing from being typed into: after
        ``attempts`` reads the refusal stands, unchanged.
        """
        for attempt in range(1, attempts + 1):
            time.sleep(settle)
            fresh = self.frame(f"pre-send-reanchor-draft-{attempt}")
            try:
                verified = self.verify_draft(fresh)
            except RuntimeError:
                continue
            self.audit.append(
                "escalation", step_id=f"pre-send-reanchor-draft-{attempt}",
                reason="the composer changed after verification; the staged draft "
                       "re-verified on a fresh frame and the send re-anchored to it")
            return verified
        raise RuntimeError("composer changed between verification and send")

    def _record_deferred_send(self, frame, why):
        """Record a restart that found its lane mid-turn instead of parking.

        The marker is what makes the wait inspectable: the next attempt reads
        that the lane was busy at this minute, with the text that was staged, so
        a deferral is never mistaken for a driver that did nothing.
        """
        payload = {"thread": self.thread, "text": self.text, "reason": why,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "size": list(frame.size)}
        try:
            (self.output / "deferred-send.json").write_text(
                json.dumps(payload, indent=2), encoding="utf-8")
        except OSError as error:
            self.audit.append("escalation", step_id="deferred-marker", reason=str(error)[:200])
        self.audit.append("verification", step_id="deferred-send", target=self.thread,
                          reason=why)

    def send_arrow_point(self, frame, region, *, arrow_free=False):
        """The send arrow's own point, or None when the submit is the Return key.

        The arrow's own pixels answer this, and they answer it exactly: the
        outline is located in the send control's own region. Asking a model
        first parked a staged, identity-verified draft on a 0.31 guess
        (measured 2026-11-27, dyn-7229043019), which is the same defect the
        composer routes already cured. The model is asked only when there is no
        outline to measure at all.

        ``arrow_free`` is item 12 step 3b (#295): the preflight accepted the
        surface with the control unreadable (warm=0 on two duties at once,
        measured 2026-12-01), so the submission is the Return key and the arrow
        is evidence, never a condition. Demanding the outline here made an
        arrow-free receipt unreachable - every send still ended on "the verified
        Send button outline could not be located".
        """
        if arrow_free:
            self.audit.append("verification", step_id="send-arrow-skipped",
                              region=list(region),
                              reason="the arrow-free preflight accepted this surface")
            return None
        point = _send_arrow_bbox(frame, region=region)
        if point is None:
            self.yes("verify-send-arrow", frame,
                     "Does this image show a white button containing a black upward arrow?",
                     region=region)
            point = _send_arrow_bbox(frame, region=region)
            if point is None:
                raise RuntimeError("the verified Send button outline could not be located")
        else:
            self.audit.append("verification", step_id="send-arrow-outline",
                              point=list(point)[:2], source="the send control's own pixels")
        return point

    def send_draft(self):
        pointer = self.text == DISK_POINTER
        operation = "steer" if pointer else "send"
        marker = self.output.parent / f"harness-freebuff-{self.thread}-{operation}-20261122.json"
        if marker.exists():
            if not self.prior_send_refused_before_input():
                raise RuntimeError("the one-send marker already exists; inspect the prior outcome")
            # A refused foreground check dispatched no input, so the marker was
            # never consumed; park it and let the verified retry use the budget.
            marker.replace(marker.with_name(marker.name + ".aborted"))
            self.audit.append("escalation", step_id="send-marker-released",
                              reason="the prior send-once was refused before any input")
        frame = self.frame("lane1-before-send")
        if self.reestablish_if_reloaded("send"):
            frame = self.frame("lane1-before-send-recovered")
        self.verify_lane(frame)
        # Identity may have re-opened the lane from the project list after a
        # reload. Read the draft on a frame captured after that, and start the
        # send window at this read rather than at the stale pre-identity one.
        frame = self.frame("lane1-after-identity")
        observed_at = time.monotonic()
        foreign_marker = self._foreign_staged_marker()
        foreign_data = None
        if not pointer and foreign_marker is not None and foreign_marker.is_file():
            foreign_data = json.loads(foreign_marker.read_text(encoding="utf-8"))
            if foreign_data.get("thread") != self.thread:
                raise RuntimeError("foreign-staged-send-only marker belongs to another thread")
            placeholder = "Ask Freebuff... Use / for commands, @ for files"
            written = self.read_lines(
                "send-foreign-draft", frame,
                self.input_text_region(frame, "send-foreign-input"))
            if self.composer_written_route(written, placeholder) != "foreign":
                raise RuntimeError("the preserved foreign staged draft was not verified at send")
            self.audit.append("verification", step_id="verify-foreign-staged-send-only",
                              excerpt=foreign_data.get("excerpt", "")[:120],
                              source="standing-rule-7183684276")
        else:
            frame = self.verify_draft(frame)
        if not pointer:
            self.guard_lane_released(frame)
        region = (1439, 1040, 1487, 1105) if pointer else self.send_region(frame)
        # The arrow's own pixels answer this, and they answer it exactly: the
        # outline is located in the send control's own region. Asking a model
        # first parked a staged, identity-verified draft on a 0.31 guess
        # (measured 2026-11-27, dyn-7229043019), which is the same defect the
        # composer routes already cured. The model is asked only when there is no
        # outline to measure at all.
        point = self.send_arrow_point(
            frame, region,
            arrow_free=bool(getattr(self, "_arrow_free_submit", False)))
        if pointer:
            control = f"{self.label} queue arrow"
            send_text = self.text
        elif foreign_data is not None:
            control = f"{self.label} Send-only (foreign staged draft preserved)"
            send_text = foreign_data.get("excerpt") or "<foreign-staged-preserved>"
        else:
            control = f"{self.label} Send (up arrow)"
            send_text = self.text
        # The send runs in its own child process, so the preflight's flag does
        # not travel with it: the submit mode is part of the approved parameters
        # instead of instance state, and every send names one.
        params = {"thread": self.thread, "text": send_text, "control": control,
                  "point": point, "size": list(frame.size),
                  "submit": ("return-key" if getattr(self, "_arrow_free_submit", False)
                             else "arrow")}
        self.require_foreground()
        if self.thread in BURN_SESSIONS or self.thread == SCM_THREAD:
            # Identity, not the route alone: a dead accessibility tree must not
            # become a dead-end at the click.
            self.verify_session_identity()
        if self.standing:
            fresh = self.frame("pre-send-readback")
            # Compare the row the draft was verified on, not the whole card: an
            # in-app pane animating inside COMPOSER is not the composer changing.
            box = getattr(self, "composer_text_region", None) or COMPOSER
            if not composer_unchanged(frame.crop(box), fresh.crop(box)):
                # A composer that re-rendered is re-anchored and re-verified, not
                # abandoned: ending the duty here spent a whole cap on a staged,
                # ours-only draft (measured 2026-12-03, see reanchor_composer).
                frame = self.reanchor_composer()
                box = getattr(self, "composer_text_region", None) or COMPOSER
                region = (1439, 1040, 1487, 1105) if pointer else self.send_region(frame)
                params["point"] = self.send_arrow_point(
                    frame, region,
                    arrow_free=bool(getattr(self, "_arrow_free_submit", False)))
                params["size"] = list(frame.size)
            self.guard_lane_released(fresh, "pre-send-prompt-band")
        age = time.monotonic() - observed_at
        if age > 60:
            # Identity re-verification can outlast the observation window by itself
            # (measured 2026-11-27, dyn-7229598525: the arrow verified, then
            # "send-once: the verified send window expired before input"). Time is
            # not the guarantee here - the composer is. Re-read it now, and extend
            # the window only when it is byte-identical to the verified one.
            fresh = self.frame("pre-send-reanchor")
            if not composer_unchanged(frame.crop(COMPOSER), fresh.crop(COMPOSER)):
                raise RuntimeError("the verified session and composer observations expired before send")
            self.audit.append("escalation", step_id="pre-send-reanchor",
                              age_seconds=round(age, 3),
                              reason="identity work outlasted the observation window; the composer re-read unchanged")
            observed_at = time.monotonic()
            age = 0.0
        self.audit.append("verification", step_id="pre-send-freshness", age_seconds=round(age, 3))
        self.send_deadline = observed_at + 60
        # The verified composer is the window's guarantee in both modes: the
        # executor re-reads it before input and after its own identity pass.
        self.send_composer = frame.crop(COMPOSER).tobytes()
        with marker.open("x", encoding="utf-8") as handle:
            json.dump({"thread": self.thread, "step": f"{operation}-once", "text": self.text,
                       "evidence": self.output.name}, handle)
        self.act(f"{operation}-once", SEND, params)
        self.post_send = True
        # Item-12: the act's own receipt is the delivery proof. It is read
        # once, here, beside the act that wrote it - never inferred later from
        # a surface this dispatch may no longer be able to read.
        self.delivery_receipt = delivery_proof(
            self.output, pin=live_pin(), thread=self.thread,
            prompt_sha256=hashlib.sha256(self.text.encode("utf-8")).hexdigest())
        self.audit.append("verification", step_id="delivery-receipt",
                          ok=self.delivery_receipt[0],
                          source=self.delivery_receipt[1], target=self.thread,
                          reason=str(self.delivery_receipt[2])[:200])
        if pointer:
            time.sleep(2)
            response_frame = self.frame("disk-steering-response")
            notice = self.platform_refusal_notice("disk-steering-refusal", response_frame)
            if notice:
                self.audit.append("escalation", step_id="platform-refused", reason=notice)
                print(f"Platform state: refused: {notice}")
                raise RuntimeError(f"platform refused steering: {notice}")
            print("Platform state: running")
            return
        for observation, delay in enumerate((1.2, 2.0, 3.0, 5.0), start=1):
            time.sleep(delay)
            frame = self.frame(f"platform-response-{observation}")
            # The same located prompt line that refused (or deferred) the send
            # answers whether the turn is now running, so the proof and the
            # refusal can never measure two different layouts.
            busy, why = self.lane_busy(frame, f"platform-prompt-{observation}")
            if busy is not True:
                # A0: only positive evidence is a running turn; an unreadable
                # observation is not proof the send landed, so keep observing
                # rather than calling the surface running.
                notice = self.platform_refusal_notice(f"platform-refusal-{observation}", frame)
                if notice:
                    self.audit.append("escalation", step_id="platform-refused", reason=notice)
                    print(f"Platform state: refused: {notice}")
                    raise RuntimeError(f"platform refused restart: {notice}")
                continue
            self.verify_lane(frame)
            working_seconds = self.working_banner("verify-working-seconds", frame)
            self.audit.append("verification", step_id="platform-running",
                              target=self.thread, stop_cue=True, cue=why,
                              working_seconds=working_seconds)
            print("Platform state: running")
            return
        if getattr(self, "delivery_receipt", (False, "", ""))[0]:
            # Item-12: the running-turn cue only corroborates. The receipt
            # proves the act, so a delivered send is never parked on a surface
            # that never happened to show the turn.
            self.audit.append("verification", step_id="delivery-proven-by-receipt",
                              ok=True, source=self.delivery_receipt[1],
                              target=self.thread)
            print(f"Platform state: delivered (receipt {self.delivery_receipt[1]})")
            return
        print("Platform state: refused: the composer never offered to queue a running turn")
        raise RuntimeError(self.delivery_receipt[2] or
                            "one send dispatched; the composer never offered to queue a "
                            "running turn")

    def platform_refusal_notice(self, step, frame):
        """Return a named refusal/expiry string if FreeBuff displayed one after send."""
        lines = self.read_lines(step, frame, (630, 350, 1550, 960))
        joined = " ".join(lines)
        reading = self._norm(joined)
        markers = (
            ("yourfreesessionhasexpired", "free session expired"),
            # Measured 2026-11-25 on the SCMessenger session: the app renders
            # "Today's hours are used up ... Your daily hours refill at 12:00 AM
            # HST" and never uses the phrase "usage limit", so the marker below
            # was the only thing a quota block could hit - and it named a UI
            # failure instead of the exhausted account it actually was.
            ("hoursareusedup", "daily hours exhausted"),
            ("dailyhoursrefill", "daily hours exhausted"),
            ("usagelimit", "usage limit notice"),
            ("ratelimit", "rate limit notice"),
            ("failedtosend", "failed to send message"),
            ("errorsubmitting", "error submitting message"),
        )
        for needle, label in markers:
            if needle in reading:
                return f"{label}: {joined[:160]}".strip()
        return None

    def settle_view(self, step, seconds=12):
        """A session view still rendering its transcript is not a composer state.

        Pixel equality is the wrong test here: a focused composer blinks a
        caret, so the band never repeats byte for byte. Settled means the
        change has fallen to caret-sized noise, not zero.
        """
        from PIL import ImageChops, ImageStat

        deadline = time.monotonic() + seconds
        frame = self.frame(f"{step}-0")
        previous = None
        while True:
            current = frame.crop(COMPOSER).convert("L")
            if previous is not None:
                drift = ImageStat.Stat(ImageChops.difference(previous, current)).mean[0]
                if drift <= 0.8:
                    self.audit.append("verification", step_id=f"{step}-settled", drift=round(drift, 3))
                    return frame
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{step}: the session view did not settle within {seconds}s")
            previous = current
            time.sleep(0.7)
            frame = self.frame(f"{step}-settle")

    def composer_written_route(self, written, placeholder):
        """What the composer's own text says, before any model opinion.

        Measured R18: the SCM lane's composer held a staged mission preamble
        while Jev answered "stop" at 0.67, so typing would have appended to a
        foreign order. The text is not an opinion, and a draft that is not
        this lane's continuation is refused by name.
        """
        reading = self._norm(" ".join(written))
        if not reading or self._norm(placeholder) in reading:
            return None
        if any(self._norm(label) and self._norm(label) in reading
               for label in COMPOSER_PLACEHOLDERS):
            self.audit.append("verification", step_id="composer-placeholder-known",
                              reading=reading[:80], route="empty")
            # Primary evidence, recorded so the empty route does not ask a model
            # or depend on a hint glyph the composer is not drawing.
            self._placeholder_confirmed = True
            return None
        # The read can catch only a window of the placeholder: measured 14:08Z
        # on 42c9214e, duty -10 refused `composer-foreign-text ('rcommandsforfiles')`
        # on the tail of "Ask Freebuff... Use / for commands, @ for files" after
        # a verified-empty preflight. A fragment of the placeholder's own words
        # is an empty composer, exactly as the full line is - the emptiness
        # classifier already owns that rule, so the route asks it instead of
        # wording a second, stricter one here.
        empty, _, matched = composer_empty_reading(written)
        if empty:
            self.audit.append("verification", step_id="composer-placeholder-fragment",
                              reading=reading[:80], matched_placeholder=matched,
                              route="empty")
            self._placeholder_confirmed = True
            return None
        if self._norm(self.text) and self._norm(self.text) in reading:
            return "staged"
        return "foreign"

    def empty_editor_point(self, frame, input_region):
        """Where to click to type, from evidence this run already earned.

        Measured 2026-12-04 (the SCMessenger duty, `0319b9f6`): the delivery
        surface had verified this composer empty - two anchored reads of the
        input's own band, the send control an arrow - and prepare then asked a
        model whether a *Tab badge* was drawn on the calibrated strip
        ``(642, 937, 1195, 1048)``. The editor is not inside that strip on this
        layout, the badge is not drawn in this state, and the model answered
        0.14, then 0.15 on a second run, against the 0.90 the gate requires. The
        duty was refused on a cosmetic guess about a rectangle that need not
        contain the composer at all.

        A primary read outranks a model question here, exactly as it already
        does for a confirmed placeholder and for a queue surface - both cured
        after the same shape parked ready lanes at 0.45 and 0.1. When the
        delivery surface has proved the editor empty on the band the locator
        measured, that proof is the answer and the click goes to the band's own
        centre. With no such proof the model is still consulted, but on the
        measured band, never on a dock-wide strip.
        """
        receipt = getattr(self, "surface_receipt", None)
        if receipt:
            self.audit.append(
                "verification", step_id="composer-empty-primary",
                source="the delivery surface's own anchored reads",
                state=receipt.get("state"), band=list(input_region))
        else:
            self.yes("verify-empty-editor", frame,
                     "Does this crop show the composer's input line with its gray "
                     "placeholder and no typed text?",
                     region=input_region)
        left, top, right, bottom = input_region
        return [round((left + right) / 2), round((top + bottom) / 2)]

    def prepare_draft(self):
        self.foreign_preserved = ""
        if not getattr(self, "recovering", False):
            self.reestablish_if_reloaded("prepare")
        frame = self.settle_view("lane1-before-draft")
        self.verify_lane(frame)
        # A4: the tier is checked on the verified lane, before any input, so a
        # restart can never land on the free pool.
        self.verify_tier(frame)
        if self.scoped_input and not getattr(self, "queue_ok", False):
            # The queue channel is the one case where a running turn is the
            # target rather than the obstacle: the verified queue surface has
            # already established that typed text is held for the boundary.
            # A0: an unreadable surface keeps the refusal and names it; it is
            # never read as a released lane.
            busy = self.turn_running(frame)
            if busy is None:
                raise RuntimeError(
                    f"lane unreadable: {LANE_UNREADABLE}; no restart input")
            if busy:
                raise RuntimeError("the requested session is already running; no restart input")
        # Primary-source cues before the model: a live stop control means the
        # lane is mid-turn (no restart input), and the placeholder's own glyphs
        # mean an empty editor. Jev decides only what these cannot (measured:
        # a 0.53 'stop' guess on a composer the OCR could read outright).
        point = None
        placeholder = "Ask Freebuff... Use / for commands, @ for files"
        located = self.locate_placeholder(frame)
        # R1/A14: the input's own band, anchored on the app's prompt line when it
        # is readable, its control row or disc when a draft hides it, and its
        # card's own drawn interior on an empty composer. There is no stored
        # rectangle: an unlocated read refuses by name instead (A14).
        input_region = None
        if located is not None:
            point, self.composer_text_region = located
            input_region = self.composer_text_region
            self._placeholder_confirmed = True
            route = "placeholder"
            self.audit.append("verification", step_id="composer-placeholder-ocr",
                              source="the composer's own prompt line")
        else:
            input_region = self.input_text_region(frame, "composer-input")
            banner_lines = self.read_lines("composer-expired-banner", frame, EXPIRED_BANNER_REGION)
            staged_lines = self.read_lines("composer-staged-mission", frame,
                                           clip_to_card((640, 745, 1530, 1048),
                                                        composer_card_edge(frame)))
            if expired_with_staged_mission(banner_lines, staged_lines):
                self.audit.append("verification", step_id="composer-expired-staged-mission",
                                  source="exact OCR, not a model choice")
                # R7: resolve the expired state instead of refusing it. The
                # staged mission is the owner's work, so Resume then Start is
                # the only path that does not overwrite it with the continuation
                # - and no continuation is sent afterwards.
                self.resume_outcome = resume_staged_session(self, frame)
                self.audit.append("verification", step_id="restart-path-resumed",
                                  state=self.resume_outcome)
                return
            written = self.read_lines("composer-written", frame, input_region)
            route = self.composer_written_route(written, placeholder)
            if route is None:
                # Nothing in the composer and the composer showing its own
                # placeholder are the same state, and that state is typed into,
                # not asked about. Measured 2026-11-27 (dyn-7228809373): the
                # empty composer fell through every primary cue to a 0.45
                # "stop" guess, which parked a lane that was ready for input.
                route = "empty"
                self.audit.append("verification", step_id="composer-route-empty",
                                  reading=self._norm(" ".join(written))[:80],
                                  source="the composer's own text")
            if route == "foreign" and getattr(self, "require_empty_surface", False):
                # A delivery is not a restart: the surface was verified empty
                # before this phase ran, so text here means the surface moved
                # under the gate. Refuse by name instead of clearing or typing
                # over it (the clear is what read the pane and refused at
                # 00:55:16Z on 0ecaecc5).
                raise UIUnreadable(
                    "composer-foreign-text",
                    "the composer held text after a verified-empty preflight "
                    f"({self._norm(' '.join(written))[:120]!r})",
                    {"written": [line[:120] for line in written][:6]})
            if route == "foreign":
                has_arrow = has_send_arrow_outline(frame)
                if not has_arrow:
                    tab_lines = self.read_lines("composer-tab-hint", frame, (646, 1007, 707, 1051))
                    norm_written = self._norm(" ".join(written))
                    has_tab_badge = any("tab" in self._norm(line) for line in tab_lines)
                    if has_tab_badge or norm_written.endswith("tab"):
                        # Measured on dyn-7179075691-2ae32937: SEND_CONTROL max_luma=187 (<205),
                        # so FreeBuff is showing dim grey autocomplete hint + Tab badge, NOT a draft.
                        self.audit.append(
                            "verification", step_id="composer-empty-autocomplete-ghost",
                            has_arrow=False, has_tab_badge=has_tab_badge,
                            ghost_preview=norm_written[:80],
                        )
                        route = "empty"
                if (route == "foreign"
                        and restart_composer_action(
                            route, getattr(self, "standing", False)) == "preserve"):
                    # F-COMPOSER-DRAFT-01 (#844 c.7318471987, 16:55:50Z): the
                    # pre-cure path relayed this text, focused the composer, ran
                    # select-all/delete and typed the continuation over it. The
                    # clear refused and the restart parked. Text this dispatch
                    # did not write - an owner draft or any unrecognized content
                    # - is never cleared, overwritten or staged over. Relay it
                    # verbatim, leave it byte-identical, and defer: a park is
                    # not a lawful outcome of a foreign-text frame, and the duty
                    # stays owed for the next still tick.
                    relayed = self.relay_composer_text(written, frame)
                    reading = self._norm(" ".join(written))[:120]
                    self.foreign_preserved = reading
                    self.audit.append(
                        "verification", step_id="composer-foreign-preserved",
                        branch="preserve", relayed=str(relayed)[:120],
                        reading=reading, characters=len(reading),
                        source="F-COMPOSER-DRAFT-01: text this dispatch did not "
                               "write is never cleared, overwritten or typed over")
                    raise Deferred(
                        "composer-foreign-preserved: the composer holds text this "
                        f"dispatch did not write ({reading!r}); it was relayed and "
                        "left byte-identical - nothing was cleared or typed")
            if route is None:
                route = self.choose("composer-route", frame,
                                "Read the controls in this composer screenshot. Which is visible?", {
                                "staged": "Solid lowercase text 'continue in full' with"
                                          " an up-arrow send button.",
                                "empty": "Dim suggestion text with a small visible Tab badge"
                                         " below it and a waveform icon at lower right.",
                                "placeholder": "Ask Freebuff... Use / for commands, @ for files"
                                               " is the only text in the editor, with a waveform button.",
                                "resume": "A button labeled Resume mission.",
                                    "stop": "A stop square, an unrelated draft, or no recognizable state.",
                                }, region=COMPOSER)
        if route == "staged":
            self.verify_draft(frame)
            return
        if route == "placeholder":
            if point is None:
                point = self.locate_exact_text("locate-empty-placeholder", frame, placeholder,
                                               (646, 950, 1260, 1014))
        elif route == "empty":
            if getattr(self, "_placeholder_confirmed", False):
                # The composer's own placeholder is primary evidence that the
                # editor is empty. Measured 2026-11-27 (dyn-7228809373): this
                # route asked a model whether a Tab badge was present and the
                # 0.45 answer parked a lane that was ready for input; the badge
                # is not even drawn in this state.
                self.audit.append("verification", step_id="composer-empty-primary",
                                  source="the composer's own placeholder")
                try:
                    point = self.locate_exact_text("locate-empty-placeholder", frame,
                                                   self.text, input_region)
                except RuntimeError:
                    left, top, right, bottom = input_region
                    point = [round((left + right) / 2), round((top + bottom) / 2)]
            elif getattr(self, "queue_ok", False):
                # The queue receipt already proved this editor empty on the
                # anchored band: two byte-identical reads of the input's own
                # row, no text, no ad, no pane bleed. Asking a model about a
                # Tab badge the running state does not draw parked a delivered
                # duty at 0.1 confidence (measured 09:55Z on d91e9cee), the
                # same shape as the 0.45 badge guess that parked a ready lane.
                # A primary read outranks a model question here too.
                self.audit.append("verification", step_id="composer-empty-primary",
                                  source="two identical anchored reads of the input band")
                try:
                    point = self.locate_exact_text("locate-empty-placeholder", frame,
                                                   self.text, input_region)
                except RuntimeError:
                    left, top, right, bottom = input_region
                    point = [round((left + right) / 2), round((top + bottom) / 2)]
            else:
                point = self.empty_editor_point(frame, input_region)
        else:
            raise RuntimeError(f"composer-route: stopped on {route!r} without typing")
        self.act("focus-verified-composer", CLICK,
                 {"control": f"{self.label} composer", "point": point, "size": list(frame.size)})
        self.act("type-continuation", TYPE, {"text": self.text})
        time.sleep(1.5)
        frame = self.frame("lane1-draft-ready")
        self.verify_draft(frame)

    def turn_ended_banner(self, frame):
        """Has the app itself said this turn is over?

        Measured 2026-11-23: the send control flickers the solid stop glyph on
        an ended turn whose banner reads "This turn reached the 120-minute
        limit ... send a message to continue". The banner is the app's own
        statement that the turn has ended, so it outranks the glyph.
        """
        lines = self.read_lines("turn-ended-banner", frame, (640, 650, 1540, 790))
        reading = self._norm(" ".join(lines))
        return any(marker in reading for marker in (
            "120minutelimit", "sendamessagetocontinue", "pausedbecauseitshourended"))

    def working_banner(self, step, frame):
        """Read 'Working for Ns' from the FreeBuff status strip as a second running signal (I-1)."""
        lines = self.read_lines(step, frame, (630, 820, 1550, 960))
        match = re.search(r"\bworking\s+for\s+(\d+)\s*s\b", " ".join(lines), re.I)
        if not match:
            return None
        seconds = int(match.group(1))
        self.audit.append("extraction", step_id=step, working_seconds=seconds)
        return seconds

    def corroborates_running(self, frame, *, github_advanced=False):
        """I-3: a New-chat home frame never corroborates a running lane without GitHub advancement."""
        if github_advanced:
            return True
        if self.reloaded(frame):
            return False
        return bool(self.turn_running(frame) or self.working_banner("corroborate-working", frame) is not None)

    def turn_running(self, frame):
        """The lane's turn state: ``True``, ``False``, or ``None`` unreadable.

        A0: unreadable is its own answer, never ``True`` (busy). A caller that
        must refuse an unknown composer tests ``is None`` explicitly; a caller
        asking whether a turn is running gets positive evidence only.
        """
        return self.lane_busy(frame)[0] is True

    @staticmethod
    def stop_visible(frame):
        """Whether the composer's control paints the running turn's warm square.

        Measured 2026-11-29 22:18Z on the live window (1800x1131): the control
        paints its orange square at (1145,1036)-(1179,1072), while the fixed
        patch this used to read, (1501,1066)-(1513,1078), sits inside the
        in-app browser pane - it was reading a CircleCI login page, so a lane
        that was mid-turn read as idle. That misread is what made the watch
        claim a duty mid-turn (22:14:52Z), fail the deliver window and arm the
        runner every ~10 s. The cue is now read where the composer puts it.
        """
        # Measured 2026-11-30: a running turn paints 1231 warm pixels here and
        # an idle send arrow 219. The old 120 threshold counted the arrow, so
        # an idle lane read as mid-turn; that misread is what STATUS 35/36
        # recorded as "the cue is warm continuously" and why delivery looked
        # impossible while the lane was between sessions.
        return control_state(frame)[0] == "running"

    def observe_running(self):
        if self.thread != THREAD:
            raise RuntimeError("the separate-lane observation is bound to Lane 1")
        frame = self.frame("before-bystander-navigation")
        if self.window.api.foreground() != self.window.handle:
            self.verify_freebuff_logo(frame, "identify-freebuff-for-observation")
            self.act("observation-foreground", FOCUS, {"title": TITLE})
            frame = self.frame("bystander-navigation")
        self.require_foreground()
        frame = self.close_search_if_open(frame)
        # The probe's job is to witness a bystander lane across the input, not to
        # gate the dispatch on it. Measured 2026-11-24: Kalshi (7127830177) and Disk
        # Audit (7127395609) both parked at "locate-bystander-lane: exact OCR label
        # 'Lane 1' was not verified" because Lane 1's row was scrolled out of the
        # sidebar by the previous lane's walk - a disposition about the SIDEBAR's
        # scroll position that had nothing to do with the target lane. The reveal is
        # bounded here, and a bystander that still cannot be seen is recorded as
        # unobserved instead of ending the run before its own first phase.
        try:
            frame = self.scroll_sidebar_to_top()
        except RuntimeError as error:
            self.audit.append("escalation", step_id="bystander-sidebar-top", reason=str(error))
        try:
            point, box = self.locate_exact_text("locate-bystander-lane", frame, "Lane 1",
                                                (128, 300, 300, 850), with_bounds=True)
        except RuntimeError as error:
            self.audit.append("verification", step_id="bystander-unobserved",
                              reason="the separate Lane 1 row is not in view; recording it as "
                                     "unobserved rather than blocking the dispatch",
                              detail=str(error)[:200])
            return
        region = (box[0] - 6, box[1] - 5, box[2] + 6, box[3] + 5)
        self.yes("verify-bystander-navigation", frame, "Does the printed text read 'Lane 1'?", region=region)
        fresh = self.frame("bystander-navigation-readback")
        if frame.crop(region).tobytes() != fresh.crop(region).tobytes():
            raise RuntimeError("the bystander navigation row moved before selection")
        self.act("navigate-to-bystander", CLICK, {
            "control": "Lane 1 sidebar navigation", "point": point, "size": list(frame.size),
        })
        time.sleep(1.5)
        frame = self.frame("observed-stop")
        self.verify_lane(frame)
        if not self.stop_visible(frame):
            raise RuntimeError("the separate Lane 1 Stop square is absent")
        self.locate_exact_text("observe-running-queue", frame, QUEUE_PLACEHOLDER, QUEUE_REGION)
        working_seconds = self.working_banner("bystander-working-seconds", frame)
        sha256 = hashlib.sha256((self.output / "observed-stop.png").read_bytes()).hexdigest()
        self.audit.append("verification", step_id="bystander-stop", stop_cue=True,
                          thread=self.thread, working_seconds=working_seconds, sha256=sha256)


def read_prompt_file(path):
    """Read one registered standing prompt as text, refusing blank bytes.

    G13 delivers the registry's text verbatim, so the reader refuses rather
    than repairing: undecodable bytes raise ``UnicodeDecodeError``, a blank
    file raises ``ValueError``, and an absent file raises ``OSError``. The
    caller turns each into a named refusal instead of typing something else.
    """
    text = Path(path).read_bytes().decode("utf-8")
    if not text.strip():
        raise ValueError("the standing prompt file is empty")
    return text


# G7 (driver fix plan #295 c.7231390117): a fresh-lane launch is allowed only
# under the same identity discipline a restart has -- project, title, full
# thread UUID and model are declared before any input, and the model is read
# back off the chip after the send. Every refusal carries `launch-refused:` and
# its own cause, so a launch park is never read as a prepare failure.
LAUNCH_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LAUNCH_PROJECT = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")


class LaunchRefused(RuntimeError):
    """A launch refused, with its cause in the label."""


def launch_identity(project, title, thread_uuid, model):
    """The declared identity a launch must carry, checked before any input."""
    fields = (("project", project), ("title", title), ("thread", thread_uuid), ("model", model))
    missing = [name for name, value in fields if not str(value or "").strip()]
    if missing:
        raise LaunchRefused("launch-refused: identity-incomplete (" + ", ".join(missing) + ")")
    declared = str(thread_uuid).strip().lower()
    if not LAUNCH_UUID.match(declared):
        raise LaunchRefused(f"launch-refused: thread-uuid-malformed ({thread_uuid!r})")
    slug = str(project).strip().lower()
    if not LAUNCH_PROJECT.match(slug):
        raise LaunchRefused(f"launch-refused: project-malformed ({project!r})")
    short = declared[:8]
    known = str(PINNED_UUIDS.get(short) or "").lower()
    if known and known != declared:
        raise LaunchRefused(
            f"launch-refused: thread-uuid-mismatch (declared {declared}, pinned {known})")
    local = str(lookup_local_session_uuid(short) or "").lower()
    if local and local != declared:
        raise LaunchRefused(
            f"launch-refused: thread-uuid-mismatch (declared {declared}, local store {local})")
    return {"project": slug, "title": str(title).strip(),
            "thread_uuid": declared, "model": str(model).strip()}


def verify_launch_model(surface, frame, model):
    """Read the model chip after the launch and require the declared model."""
    region = model_chip_region()
    if region is None:
        raise LaunchRefused(
            "launch-refused: model-unverified (no model chip region is calibrated)")
    try:
        reading = " ".join(surface.read_lines("launch-tier-chip", frame, region))
    except RuntimeError as error:
        raise LaunchRefused(f"launch-refused: model-unverified ({error})") from error
    verdict = tier_verdict(reading)
    if verdict != "paid":
        raise LaunchRefused(
            f"launch-refused: model-unverified (chip reads {verdict}: {reading[:80]!r})")
    if surface._norm(model) not in surface._norm(reading):
        raise LaunchRefused(
            f"launch-refused: model-mismatch (declared {model!r}, chip reads {reading[:80]!r})")
    return reading


def launch_lane(surface, *, project, title, thread_uuid, model, mission, carrier, observation=25):
    """Launch one fresh lane under the identity discipline, or refuse by label.

    The identity is checked first, so an incomplete or contradictory dispatch
    never reaches the desktop. The carrier the launch types is the registered
    standing prompt, byte for byte; the composer must read that line back before
    the single send, and the model chip must read the declared model after it.
    """
    identity = launch_identity(project, title, thread_uuid, model)
    try:
        attempt = launch_project_session(surface, identity["project"], mission, carrier,
                                         observation=observation)
    except RuntimeError as error:
        raise LaunchRefused(f"launch-refused: {error}") from error
    reading = verify_launch_model(surface, surface.frame("launch-identity"), identity["model"])
    surface.audit.append("verification", step_id="launch-identity",
                         project=identity["project"], title=identity["title"],
                         thread_uuid=identity["thread_uuid"], model=reading[:80],
                         attempt=attempt)
    return dict(identity, attempt=attempt, model_reading=reading[:120])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--phase", choices=("open", "search", "query", "select", "prepare",
                                           "send", "deliver", "lane-liveness",
                                           "probe-surface",
                                           "steer-prepare", "steer-send", "observe-running",
                                           "vision-resume", "vision-start-staged", "vision-start-focus-cure", "launch"),
                        default="open")
    parser.add_argument("--wait-seconds", type=float, default=900.0,
                        help="deliver: how long to watch for the lane's idle send control")
    parser.add_argument("--queue-when-busy", action="store_true",
                        help="deliver: submit into a verified running turn with Return "
                             "(the queue-until-free channel) when the boundary does not come")
    parser.add_argument("--thread", default=THREAD)
    parser.add_argument("--scoped-input", action="store_true")
    parser.add_argument("--standing", action="store_true")
    parser.add_argument("--text-file", default=None,
                        help="UTF-8 file carrying the lane's registered standing prompt (G13)")
    args = parser.parse_args()
    if args.phase != "launch" and args.thread not in SESSIONS:
        parser.error(f"unknown lane {args.thread!r}; choose from {list(SESSIONS)}")
    key = os.environ.pop("TYPESAFE_API_KEY", "")
    if not key:
        parser.error("the trusted child needs the existing TypeSafe key")
    # A phase re-run inside one claim must not park on its own evidence dir
    # (measured b8601c27 11:50:19: FileExistsError on '.../deliver').
    args.evidence.mkdir(parents=True, exist_ok=True)
    dispatch = Dispatch(args.evidence, key, thread=args.thread, scoped_input=args.scoped_input,
                        standing=args.standing)
    if args.text_file:
        # G13: the registered prompt replaces the bare continuation the lane
        # table carries. Every approval check downstream compares to
        # dispatch.text, so a mismatch still refuses.
        try:
            prompt_text = read_prompt_file(args.text_file)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            parser.error(f"the standing prompt file could not be read: {error}")
        dispatch.text = prompt_text
    # Send must not navigate: re-walking the sidebar after select has already
    # proved this lane is how the send drifted into another conversation
    # (measured 2026-11-28, dyn-7238668752: send-identity read a foreign draft
    # after the highlight walk crossed Harness, SCMessenger and Agensi rows).
    dispatch.allow_navigation = args.phase in {"prepare", "vision-resume", "deliver"}
    dispatch.phase = args.phase
    try:
        if args.phase == "launch":
            if not args.text_file:
                raise RuntimeError(
                    "launch requires --text-file carrying the lane's registered standing prompt")
            carrier = next((line.strip() for line in dispatch.text.splitlines() if line.strip()), "")
            record: dict = launch_lane(
                dispatch,
                project=os.environ.get("HARNESS_LAUNCH_PROJECT", ""),
                title=os.environ.get("HARNESS_LAUNCH_TITLE", ""),
                thread_uuid=os.environ.get("HARNESS_LAUNCH_THREAD", ""),
                model=os.environ.get("HARNESS_LAUNCH_MODEL", ""),
                mission=dispatch.text, carrier=carrier)
            print(f"Platform state: launched {record['project']} as "
                  f"{record['thread_uuid']} on {record['model_reading'][:40]}")
        elif args.phase == "open":
            if args.thread != THREAD:
                raise RuntimeError("use verified search for this session")
            dispatch.open_lane()
        elif args.phase == "observe-running":
            dispatch.observe_running()
        elif args.phase == "vision-resume":
            if not args.standing or args.thread not in SESSIONS:
                raise RuntimeError("vision resume requires a standing pinned session")
            dispatch.resume_vision_mission()
        elif args.phase in {"vision-start-staged", "vision-start-focus-cure"}:
            if args.thread != VISION_THREAD or not args.standing:
                raise RuntimeError("vision start requires the standing pinned vision seat")
            dispatch.start_staged_vision(focus_cure=args.phase == "vision-start-focus-cure")
        elif args.phase == "search":
            dispatch.open_search()
        elif args.phase == "query":
            dispatch.search_for_session()
        elif args.phase == "select":
            dispatch.select_search_result()
        elif args.phase == "steer-prepare":
            if args.thread != DISK_THREAD:
                raise RuntimeError("D-007 steering is authorized only for Disk Audit")
            dispatch.prepare_pointer()
        elif args.phase == "steer-send":
            if args.thread != DISK_THREAD:
                raise RuntimeError("D-007 steering is authorized only for Disk Audit")
            dispatch.text = DISK_POINTER
            dispatch.goal = "Steer the running verified Disk Audit session to the pinned D-007 artifact."
            dispatch.send_draft()
        elif args.phase == "deliver":
            dispatch.deliver_when_free(args.wait_seconds,
                                       queue_when_busy=args.queue_when_busy)
        elif args.phase == "lane-liveness":
            print(f"Platform state: lane-liveness {json.dumps(dispatch.probe_liveness())}")
        elif args.phase == "probe-surface":
            # F-HOLD-RELEASE-01: a fresh read of the surface a held sensor
            # fault named. Read-only by construction: the probe clicks and
            # types nothing, and writes its verdict to surface.json.
            dispatch.probe_control_row()
        elif args.phase == "prepare":
            # The old refusal for SCMessenger's composer is gone: prepare now
            # proves the composer route and reads the draft back, and send
            # proves identity and the exact staged text, which is the scoping
            # that guard was standing in for (measured: Lane 1, Lane 2 and
            # Harness Audit all send through this same composer path).
            dispatch.prepare_draft()
            if getattr(dispatch, "resume_outcome", None):
                # The staged mission is already running: stop the phase list
                # here so the runner never sends the continuation over it.
                print(f"Platform state: {RESUMED_WITHOUT_SEND} via {dispatch.resume_outcome}")
        else:
            dispatch.send_draft()
    except Deferred as deferred:
        dispatch.audit.append("escalation", step_id="deferred", reason=str(deferred))
        print(f"DEFERRED: {deferred}")
        return 75
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as error:
        dispatch.audit.append("escalation", step_id="dispatch", reason=str(error))
        print(f"BLOCKED: {error}")
        return 1
    except Exception as error:  # noqa: BLE001 - the named-exit cure (R5)
        # Measured 2026-11-30T01:17:26Z on 43e747e0: the deliver child exited
        # nonzero with empty stdout and stderr, so the class could only be
        # recorded as "driver exited unsuccessfully". Any exception outside the
        # handled tuple used to leave exactly that silence. It is now named on
        # stdout, so the boundary reports a class even when stderr is dropped.
        reason = f"uncaught {type(error).__name__}: {error}"
        dispatch.audit.append("escalation", step_id="dispatch-uncaught",
                              reason=reason[:400])
        traceback.print_exc()
        print(f"BLOCKED: {reason}")
        return 2
    print(json.dumps(dispatch.audit.verify().to_dict()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
