"""Tests for the FreeBuff watch, runner, and SCM project census."""

from datetime import datetime, timedelta, timezone
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

try:
    from PIL import Image
except ImportError:
    class _FakeImage:
        def __init__(self, size, color="black"):
            self.size = size
            self.width, self.height = size
            self._color = str(color)

        def crop(self, _region):
            return _FakeImage(self.size, self._color)

        def tobytes(self):
            return self._color.encode("utf-8")

    class Image:  # type: ignore[no-redef]
        @staticmethod
        def new(_mode, size, color="black"):
            return _FakeImage(size, color)

from driver_core.audit import AuditLog
from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_runner as runner
from scripts import windows_freebuff_t4 as census
from scripts import windows_freebuff_watch as watch
from scripts.windows_freebuff_dispatch import Dispatch


def write_phase_send_receipt(command):
    """The phase child writes its own send receipt beside its frames (item-12).

    The runner refuses a send phase that returns success without a stamped
    receipt, so a fake child writes exactly what the real one writes:
    ``send-receipt-<thread>.json`` in its own evidence directory.
    """
    if "-Evidence" not in command or "-Thread" not in command:
        return
    evidence = Path(command[command.index("-Evidence") + 1])
    thread = command[command.index("-Thread") + 1]
    if evidence.name not in {"send", "deliver"}:
        return
    record = dispatch.send_receipt(thread=thread, pin=dispatch.live_pin(),
                                    prompt_sha256="", channel="arrow")
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"send-receipt-{thread}.json").write_text(
        json.dumps(record), encoding="utf-8")

#: The real item-13 verifier, before the module-level stub replaces it for the
#: claim-flow fixtures whose fake ledger carries no pinned receipt.
_REAL_VERIFY = watch.claim_receipt.verify

def setUpModule():
    """The suite never reads the live composer.

    ``lane_in_turn()`` captures the real FreeBuff window. A suite run while the
    lane happened to be mid-turn made ten unrelated tests defer instead of
    claiming, so their result depended on the desktop, not on the code. Tests
    that exercise the gate patch it themselves with True.

    Item 13's verifier is stubbed for this module's claim-flow tests, whose fake
    ledger has no pinned receipt to read back; the cure keeps its own suite in
    ``test_claim_receipt`` (12 cases, including the by-name refusals) and the
    end-to-end refusal is pinned below by
    ``test_an_unstamped_claim_receipt_is_refused_before_input``, which restores
    the real verifier.
    """
    global _LANE_IDLE, _CLAIM_VERIFY
    _LANE_IDLE = patch.object(watch, "lane_in_turn", lambda: False)
    _LANE_IDLE.start()
    _CLAIM_VERIFY = patch.object(watch.claim_receipt, "verify",
                                 lambda record, live: (True, "", ""))
    _CLAIM_VERIFY.start()


def tearDownModule():
    _LANE_IDLE.stop()
    _CLAIM_VERIFY.stop()



def recent_stamp(minutes):
    """A dispatch timestamp inside the claim's own 24-hour bound.

    Fixed stamps date the fixture: the 2026-11-25 literals this file used
    passed the bound on 2026-11-26 and the drain test began failing for the
    clock rather than for the behaviour it pins.
    """
    from datetime import timedelta
    return ((datetime.now(timezone.utc) - timedelta(minutes=minutes))
            .strftime("%Y-%m-%dT%H:%M:%SZ"))


def runtime_present():
    """Stand in the desktop runtime that the claiming paths require.

    ``require_driver_runtime`` refuses when windows_capture/PIL are absent, and
    that refusal is correct in production - it is also true on every hermetic
    CI leg, which is why five tests failed there while passing under the
    interpreter the watch actually runs on. The tests below are about the claim
    path, so they present the runtime explicitly; the refusal keeps its own test
    against a controlled probe.
    """
    return patch.object(watch.importlib.util, "find_spec", lambda name: object())


def pinned_home(tmp_path, *lanes):
    """A pinned runtime home carrying one registered steer per lane (G13).

    The claim path reads a lane's continuation from the pinned home rather than
    improvising one, so a test that expects a claim to execute has to register
    its lane exactly as production does. The text is written as bytes: the
    verdict carries the prompt's sha256 over those bytes.
    """
    home = Path(tmp_path) / "runtime-home"
    prompts = home / "registry" / "standing-prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    for lane in lanes:
        # Production names the file by the manifest's stem, not the slugged
        # label: "Driver Manager Unification" is registered as scm-lane-a.md
        # (#971 review). The fixture follows the runtime it stands in for.
        stem = watch._registry_stem_for(lane) or watch.standing_prompts.lane_slug(lane)
        (prompts / f"{stem}.md").write_bytes(f"STEER {lane}\n".encode("utf-8"))
    return home


class _Surface:
    """Records the primitives a driver surface offers, so a sequence can be read."""

    def __init__(self, *, stops, labels, rows=(), missing=None, reading=None):
        self.stops = list(stops)
        self.labels = labels
        self.rows = list(rows)
        self.missing = missing
        self.reading = reading
        self.acts = []
        self.typed = []
        self.audit = Mock()
        self.size = (1800, 1131)

    class _Frame:
        def __init__(self, size):
            self.size = size

    def frame(self, step):
        return self._Frame(self.size)

    def settle_view(self, step):
        return self._Frame(self.size)

    def locate_exact_text(self, step, frame, label, region, **_kwargs):
        if self.missing and label == self.missing:
            raise RuntimeError(f"{step}: exact OCR label {label!r} was not verified")
        return list(self.labels[label])

    def yes(self, step, frame, question, *, region):
        return True

    def act(self, step, action, params):
        self.acts.append(params["control"])

    def stop_visible(self, frame):
        return self.stops.pop(0) if self.stops else False

    def type_literal(self, text):
        self.typed.append(text)

    def read_lines(self, step, frame, region):
        return [self.reading if self.reading is not None else "My Project"]

    def settled_roster(self, step, region, attempts=6):
        return self.frame(step), self.rows

    @staticmethod
    def _norm(text):
        return " ".join(text.casefold().split())


class ResumeStartCureTests(unittest.TestCase):
    """R7: an expired session holding a staged /mission is resumed, not refused."""

    def test_the_expired_staged_state_is_read_from_exact_ocr(self):
        self.assertTrue(dispatch.expired_with_staged_mission(
            ["Your free session has expired"], ["/mission", "Mission start"]))
        self.assertFalse(dispatch.expired_with_staged_mission(
            ["Your free session has expired"], ["continue in full"]))
        self.assertFalse(dispatch.expired_with_staged_mission(
            ["Ask Freebuff..."], ["/mission"]))

    def test_resume_then_start_leaves_the_lane_starting(self):
        surface = _Surface(stops=[False, False, True],
                           labels={"Resume mission": (900, 700), "Start mission": (900, 600)})
        with patch.object(dispatch.time, "sleep"):
            outcome = dispatch.resume_staged_session(surface, surface.frame("f"))
        self.assertEqual(outcome, "started")
        self.assertEqual(surface.acts, ["Resume mission", "Start mission"])

    def test_a_resume_that_already_runs_sends_nothing_more(self):
        surface = _Surface(stops=[True],
                           labels={"Resume mission": (900, 700), "Start mission": (900, 600)})
        with patch.object(dispatch.time, "sleep"):
            outcome = dispatch.resume_staged_session(surface, surface.frame("f"))
        self.assertEqual(outcome, "resumed")
        self.assertEqual(surface.acts, ["Resume mission"])

    def test_no_running_cue_is_refused_by_name(self):
        surface = _Surface(stops=[False],
                           labels={"Resume mission": (900, 700), "Start mission": (900, 600)})
        with patch.object(dispatch.time, "sleep"):
            with self.assertRaises(RuntimeError) as caught:
                dispatch.resume_staged_session(surface, surface.frame("f"))
        self.assertIn("no running Stop cue appeared", str(caught.exception))


class _SingleUseSurface(_Surface):
    """A surface whose controls can be located exactly once each.

    This is the composition proof's measuring stick: a Resume-then-Start built as
    two independent driver actions locates each control again in its own pass,
    and here the second locate raises. One bounded action locates each once.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.located = []

    def locate_exact_text(self, step, frame, label, region, **_kwargs):
        if label in self.located:
            raise RuntimeError(f"{step}: exact OCR label {label!r} was not verified")
        self.located.append(label)
        return super().locate_exact_text(step, frame, label, region, **_kwargs)


def _bystander_dir():
    """A real folder for observe_bystander, which makes its own phase subfolder."""
    return Path(tempfile.mkdtemp(prefix="t5-"))


class BystanderIdleTests(unittest.TestCase):
    """Dispatch 7125497229: an idle bystander lane was read as a failed one."""

    def _audit(self):
        audit = Mock()
        audit.append = Mock()
        return audit

    def test_an_idle_lane_is_idle_not_a_failure(self):
        audit = self._audit()
        error = RuntimeError("observe-running: the separate Lane 1 Stop square is absent")
        with patch.object(runner, "run_phases", side_effect=error), \
                patch.object(runner.Path, "mkdir"):
            outcome = runner.observe_bystander(_bystander_dir(), audit, "before")
        self.assertEqual(outcome, runner.BYSTANDER_IDLE)
        steps = [c.kwargs.get("step_id") for c in audit.append.call_args_list]
        self.assertIn("t5-before-idle", steps)

    def test_any_other_failure_still_parks(self):
        audit = self._audit()
        with patch.object(runner, "run_phases", side_effect=RuntimeError("capture failed")), \
                patch.object(runner.Path, "mkdir"):
            self.assertFalse(runner.observe_bystander(_bystander_dir(), audit, "before"))

    def test_only_a_live_observation_is_paired(self):
        self.assertTrue(runner.bystander_needs_pair(True))
        self.assertFalse(runner.bystander_needs_pair(runner.BYSTANDER_IDLE))
        self.assertFalse(runner.bystander_needs_pair(False))


class ResumeStartCompositionTests(unittest.TestCase):
    """R7: Resume staging then Start firing is ONE bounded driver action.

    The failure this pins is the one that matters on a live lane: splitting the
    composition into two actions gives the second one its own frame and its own
    consent, so Start can fire against a session that moved on between them.
    """

    def test_one_call_locates_each_control_once_and_fires_both(self):
        surface = _SingleUseSurface(stops=[False, False, True],
                                    labels={"Resume mission": (900, 700),
                                            "Start mission": (900, 600)})
        with patch.object(dispatch.time, "sleep"):
            outcome = dispatch.resume_staged_session(surface, surface.frame("f"))
        self.assertEqual(outcome, "started")
        self.assertEqual(surface.acts, ["Resume mission", "Start mission"])
        self.assertEqual(surface.located, ["Resume mission", "Start mission"])

    def test_a_second_pass_at_the_same_controls_is_refused(self):
        """Split into two actions, the second locate has nothing left to find."""
        surface = _SingleUseSurface(stops=[False, False, True],
                                    labels={"Resume mission": (900, 700),
                                            "Start mission": (900, 600)})
        with patch.object(dispatch.time, "sleep"):
            dispatch.resume_staged_session(surface, surface.frame("f"))
            with self.assertRaises(RuntimeError) as caught:
                dispatch.resume_staged_session(surface, surface.frame("f2"))
        self.assertIn("was not verified", str(caught.exception))

    def test_start_is_located_on_a_frame_taken_after_the_resume_click(self):
        surface = _Surface(stops=[False, False, True],
                           labels={"Resume mission": (900, 700), "Start mission": (900, 600)})
        seen = []
        original = surface.locate_exact_text

        def recording(step, frame, label, region, **kwargs):
            seen.append((label, id(frame)))
            return original(step, frame, label, region, **kwargs)

        surface.locate_exact_text = recording
        with patch.object(dispatch.time, "sleep"):
            dispatch.resume_staged_session(surface, surface.frame("before"))
        self.assertEqual([label for label, _ in seen], ["Resume mission", "Start mission"])
        self.assertNotEqual(seen[0][1], seen[1][1])


class ProjectCreationCureTests(unittest.TestCase):
    """R10: a dispatch can create a project and hand its row on."""

    def test_create_names_the_project_and_hands_back_its_row(self):
        surface = _Surface(stops=[], rows=[{"text": "My Project"}],
                           labels={"New project": (120, 130), "Project name": (700, 400),
                                   "Create project": (900, 900)})
        with patch.object(dispatch.time, "sleep"):
            row = dispatch.create_project(surface, "My Project")
        self.assertEqual(row["text"], "My Project")
        self.assertEqual(surface.typed, ["My Project"])
        self.assertEqual(surface.acts,
                         ["New project", "Project name field", "Create project"])

    def test_a_missing_control_refuses_by_name_and_creates_nothing(self):
        surface = _Surface(stops=[], rows=[{"text": "My Project"}],
                           labels={"New project": (120, 130), "Project name": (700, 400),
                                   "Create project": (900, 900)},
                           missing="Create project")
        with patch.object(dispatch.time, "sleep"):
            with self.assertRaises(RuntimeError) as caught:
                dispatch.create_project(surface, "My Project")
        self.assertIn("the create control 'Create project' was not visible", str(caught.exception))
        self.assertEqual(surface.acts, ["New project"])
        self.assertEqual(surface.typed, [])

    def test_a_name_that_does_not_read_back_is_refused(self):
        surface = _Surface(stops=[], rows=[{"text": "My Project"}], reading="My Proj",
                           labels={"New project": (120, 130), "Project name": (700, 400),
                                   "Create project": (900, 900)})
        with patch.object(dispatch.time, "sleep"):
            with self.assertRaises(RuntimeError) as caught:
                dispatch.create_project(surface, "My Project")
        self.assertIn("the name field reads", str(caught.exception))
        self.assertEqual(surface.acts, ["New project", "Project name field"])


class IsolatedCaptureTests(unittest.TestCase):
    """The capture backend faults natively (0xc0000005 in GraphicsCapture.dll),
    so a frame is taken in a child process and a dead worker is re-taken once."""

    def _screen(self):
        from scripts.windows_notepad_window import WindowsWindowScreen
        window = Mock()
        window.require_window.return_value = 4242
        return WindowsWindowScreen(window, source="windows-freebuff")

    def test_a_crashed_worker_is_replaced_by_one_more(self):
        from driver_core.observation import GUI, Target
        screen = self._screen()
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            if len(calls) == 1:
                return Mock(returncode=-1073741819, stdout=b"", stderr=b"")
            Path(command[command.index("--out") + 1]).write_bytes(b"frame-bytes")
            return Mock(returncode=0, stdout=b"ok", stderr=b"")

        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run", side_effect=run):
            capture = screen.capture_isolated(Target("existing FreeBuff desktop", GUI),
                                              Path(tmp) / "f.png")
        self.assertEqual(capture.payload, b"frame-bytes")
        self.assertEqual(len(calls), 2)
        self.assertIn("--capture-once", calls[0])
        self.assertEqual(calls[0][calls[0].index("--capture-once") + 1], "4242")

    def test_two_dead_workers_are_refused_by_name(self):
        from driver_core.observation import GUI, Target
        screen = self._screen()
        dead = Mock(returncode=-1073741819, stdout=b"", stderr=b"")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("subprocess.run", return_value=dead):
            with self.assertRaises(RuntimeError) as caught:
                screen.capture_isolated(Target("existing FreeBuff desktop", GUI),
                                        Path(tmp) / "f.png")
        self.assertIn("the capture worker died 2 times", str(caught.exception))
        self.assertIn("exit -1073741819", str(caught.exception))


class CaptureBudgetTests(unittest.TestCase):
    def test_one_slow_frame_is_retaken_instead_of_escalated(self):
        """Dispatch 7122154514 escalated at `sidebar-top-3-after: capture exceeded
        2s` with the window healthy; a slow snapshot is re-taken once."""
        ticks = iter([0.0, 2.4, 10.0, 10.3])
        payloads = iter(["slow-frame", "fresh-frame"])
        payload, elapsed, attempts = dispatch.bounded_capture(
            lambda: next(payloads), clock=lambda: next(ticks))
        self.assertEqual(payload, "fresh-frame")
        self.assertEqual(attempts, 2)
        self.assertAlmostEqual(elapsed, 0.3)

    def test_a_fast_frame_is_never_retaken(self):
        calls = []

        def capture():
            calls.append(1)
            return "only"

        ticks = iter([0.0, 0.4])
        payload, elapsed, attempts = dispatch.bounded_capture(capture, clock=lambda: next(ticks))
        self.assertEqual((payload, attempts), ("only", 1))
        self.assertEqual(len(calls), 1)

    def test_every_budget_must_be_exceeded_before_the_capture_refuses(self):
        ticks = iter([0.0, 11.0, 11.0, 23.0, 23.0, 35.0])
        with self.assertRaises(RuntimeError) as caught:
            dispatch.bounded_capture(lambda: "slow", clock=lambda: next(ticks))
        self.assertIn("capture exceeded 10s on 3 attempts", str(caught.exception))


class FreebuffWatchTests(unittest.TestCase):
    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def test_legacy_census_pause_does_not_block_queue(self):
        known = {"paused.json", "armed.json"}
        receipts = {}
        write = Mock()
        run = Mock()
        # This test exercises the tick's own logic, not the identity boundary:
        # the boundary has its own tests in tests/test_act_identity.py.
        with patch.object(watch, "_identity_bound", lambda **_kw: True), \
             patch.object(watch, "local_control_state", lambda: {"enabled": True, "paused": False}), \
             patch.object(watch, "worktree_head", lambda **_kw: "pushed-head"), \
             patch.dict("os.environ", {"HARNESS_VISION_HEAD": "pushed-head"}), \
             patch.object(watch, "checkpoints", lambda: known), \
             patch.object(watch, "boot_self_check", Mock()), \
             patch.object(watch, "read_checkpoint", lambda name: {"state": "adapter-unavailable"}), \
             patch.object(watch, "pause_requested", lambda: None), \
             patch.object(watch, "validate_receipts", lambda: receipts), \
             patch.object(watch, "checkpoint", write), \
             patch.object(watch, "issue_comment", Mock()), \
             patch.object(watch, "run_restoration", lambda r, k: False), \
             patch.object(watch, "run_burn", run):
            watch.main()

        self.assertEqual(write.call_args.args[0], f"parked-{watch.CENSUS}.json")
        # Cancelled lanes and retired dispatches are both read from the control
        # surface once per tick and carried into the burn unchanged.
        run.assert_called_once_with(receipts, known, (), ())

    def test_owner_pause_preempts_any_admission(self):
        write = Mock()
        run = Mock()
        with patch.object(watch, "_identity_bound", lambda **_kw: True), \
             patch.object(watch, "local_control_state", lambda: {"enabled": True, "paused": False}), \
             patch.object(watch, "worktree_head", lambda **_kw: "pushed-head"), \
             patch.object(watch, "checkpoints", lambda: {"armed.json"}), \
             patch.object(watch, "boot_self_check", Mock()), \
             patch.object(watch, "pause_requested", lambda: 123), \
             patch.object(watch, "issue_comment", Mock()), \
             patch.object(watch, "checkpoint", write), \
             patch.object(watch, "run_burn", run):
            watch.main()

        write.assert_called_once_with("owner-paused.json", {"dispatch": 123, "state": "owner-paused"})
        run.assert_not_called()

    def test_github_response_uses_utf8(self):
        result = Mock(returncode=0, stdout='{"body":"RESTART — ready"}')
        run = Mock(return_value=result)
        with patch.object(runner.subprocess, "run", run):
            self.assertEqual(runner.api("example"), {"body": "RESTART — ready"})
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")

    def test_interrupted_items_skip_to_next_unclaimed_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            known = {f"claim-{watch.CENSUS}-2ae32937.json", f"claim-{watch.BURNDOWN}-0d7e2f37.json"}
            receipts = {watch.BURN_QUEUE: {"created_at": datetime.now(timezone.utc).isoformat(), "body": "pinned"}}
            write = Mock()
            execute = Mock(return_value=1)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", Mock(return_value={"queue_issue": 900001})), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                watch.run_burn(receipts, known)

        self.assertEqual(execute.call_args.args[2]["thread"], "7d4a9b14")
        self.assertEqual(
            [args.args[0] for args in write.call_args_list],
            [f"claim-{watch.BURNDOWN}-7d4a9b14.json", f"result-{watch.BURNDOWN}-7d4a9b14.json"],
        )

    def test_project_roster_rejects_unbounded_accessibility_list(self):
        group = {"name": "SCMessenger", "kind": "ControlType.List", "partial": True,
                 "children": [{"name": "SCMessenger", "kind": "ControlType.ListItem"}]}
        with self.assertRaisesRegex(RuntimeError, "partial"):
            census.project_roster({"groups": [group]})

    def test_census_reidentifies_row_on_fresh_stable_frame(self):
        old = Image.new("RGB", (400, 200), "black")
        fresh = Image.new("RGB", (400, 200), "white")
        driver = Mock()
        driver.frame.side_effect = [fresh, fresh]
        driver.read_roster.return_value = [{"text": "SCMessenger"}]
        driver.locate_exact_text.return_value = [150, 100]
        census.visual_select_row(driver, old, "SCMessenger", 100, "candidate")
        self.assertIs(driver.locate_exact_text.call_args.args[1], fresh)
        self.assertEqual(driver.locate_exact_text.call_args.kwargs["scale"], 2)
        driver.yes.assert_called_once()
        driver.act.assert_called_once()

    def test_census_refuses_row_changed_after_verification(self):
        driver = Mock()
        old = Image.new("RGB", (400, 200), "white")
        driver.frame.side_effect = [old, Image.new("RGB", (400, 200), "black")]
        driver.read_roster.return_value = [{"text": "SCMessenger"}]
        with self.assertRaisesRegex(RuntimeError, "changed before selection"):
            census.visual_select_row(driver, old, "SCMessenger", 100, "candidate")
        driver.act.assert_not_called()

    def test_census_tolerates_only_small_ocr_differences_for_navigation(self):
        self.assertTrue(census.similar_census_label("SCMessenger Audit Lar", "SCMessenger Audit Lan"))
        self.assertFalse(census.similar_census_label("SCMessenger Audit Lar", "SCMessenger Cloud Cure"))

    def test_census_inventory_refuses_duplicate_or_visually_ambiguous_titles(self):
        census.validate_census_inventory(["SCMessenger", "SCMessenger Audit Lar"])
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            census.validate_census_inventory(["SCMessenger", "SCMessenger"])
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            census.validate_census_inventory(["SCMessenger Audit Lar", "SCMessenger Audit Lan"])

    def test_census_inventories_before_opening_and_tolerates_reordering(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            frame = Image.new("RGB", (400, 200))
            reads = iter([["SCMessenger", "SCMessenger Audit"], ["SCMessenger Audit", "SCMessenger"],
                          ["SCMessenger Audit", "SCMessenger"]])
            selected = []
            driver = Mock()
            driver.output = tmp_path
            driver.scroll_sidebar_to_top.return_value = frame
            driver.frame.return_value = frame
            with patch.object(census, "visual_project_pages",
                              lambda *args: iter([(frame, 0, [(name, 100) for name in next(reads)])])), \
                 patch.object(census, "visual_select_row",
                              lambda drv, frm, label, y, step: selected.append(label) or label), \
                 patch.object(census, "observe_census_candidate",
                              lambda drv, frm, label, index: {"title": label}), \
                 patch.object(census, "census_signature", lambda fields: False), \
                 patch.object(census.time, "sleep", lambda _: None):
                with self.assertRaisesRegex(RuntimeError, "0 verified matches across 2 rows"):
                    census.visual_census(driver, frame)
            self.assertEqual(selected, ["SCMessenger", "SCMessenger Audit"])
            self.assertTrue((tmp_path / "project-roster.json").is_file())

    def test_census_jev_verifies_visible_prefix_without_guessing_clipped_suffix(self):
        frame = Image.new("RGB", (400, 200), "white")
        driver = Mock()
        driver.frame.side_effect = [frame, frame]
        driver.read_roster.return_value = [{"text": "SCMessenger Audit Lar"}]
        census.visual_select_row(driver, frame, "SCMessenger Audit Lar", 100, "candidate")
        self.assertIn("SCMessenger Audit'", driver.yes.call_args.args[2])
        self.assertNotIn("Lar", driver.yes.call_args.args[2])

    def test_census_scrolls_past_sticky_footer_after_project_heading(self):
        def line(text, x, y):
            return {"text": text, "words": [{"text": text, "x": 2 * (x - 95), "y": 2 * (y - 294)}]}

        pages = iter([{"lines": [line("SCMessenger", 120, 960), line("Invite friends", 115, 1040)]},
                      {"lines": [line("SCMessenger", 132, 800), line("Next project", 120, 900)]}])
        driver = Mock()
        first = Image.new("RGB", (1800, 1131), "white")
        second = Image.new("RGB", (1800, 1131), "black")
        driver.frame.return_value = second
        with patch.object(census, "inspect_crop", lambda *args: next(pages)), \
             patch.object(census.time, "sleep", lambda _: None):
            collected = list(census.visual_project_pages(driver, first))
        self.assertEqual([label for _, _, rows in collected for label, _ in rows], ["SCMessenger"])
        driver.act.assert_called_once()

    def test_census_waits_for_capture_geometry_before_navigation(self):
        driver = Mock()
        driver.frame.side_effect = [Image.new("RGB", (400, 194)), Image.new("RGB", (400, 200))]
        driver.compositor_bounds.return_value = Mock(left=0, top=0, right=400, bottom=200)
        with patch.object(census.time, "sleep", lambda _: None):
            self.assertEqual(census.settled_census_frame(driver).size, (400, 200))
        self.assertEqual(driver.frame.call_count, 2)
        driver.act.assert_not_called()

    def test_sidebar_scroll_recaptures_after_geometry_refusal(self):
        driver = Mock()
        driver.act.side_effect = [RuntimeError("FreeBuff compositor geometry changed after capture"), None]
        driver.frame.return_value = Image.new("RGB", (400, 200))
        census.scroll_project_sidebar(driver, Image.new("RGB", (400, 194)), "scroll", -240)
        self.assertEqual(driver.act.call_count, 2)
        self.assertEqual(driver.act.call_args.args[2]["size"], [400, 200])

    def test_sidebar_scroll_does_not_retry_other_refusals(self):
        driver = Mock()
        driver.act.side_effect = RuntimeError("owner desktop activity resumed before input")
        with self.assertRaisesRegex(RuntimeError, "owner desktop activity"):
            census.scroll_project_sidebar(driver, Image.new("RGB", (400, 200)), "scroll", -240)
        driver.frame.assert_not_called()

    def test_census_never_expands_another_project_above_visible_scm_heading(self):
        def line(text, x, y):
            return {"text": text, "words": [{"text": text, "x": 2 * (x - 95), "y": 2 * (y - 294)}]}

        readings = iter([{"lines": [line("SCMessenger", 120, 400), line("SCMessenger", 132, 450)]},
                         {"lines": [line("Show more", 105, 360), line("SCMessenger", 120, 450),
                                    line("SCMessenger", 132, 500), line("Next project", 120, 600)]}])
        driver = Mock()
        first = Image.new("RGB", (1800, 1131), "white")
        driver.frame.return_value = Image.new("RGB", (1800, 1131), "black")
        with patch.object(census, "inspect_crop", lambda *args: next(readings)), \
             patch.object(census.time, "sleep", lambda _: None):
            list(census.visual_project_pages(driver, first))
        self.assertEqual([call.args[1] for call in driver.act.call_args_list], [census.SCROLL])

    def test_census_reacquires_stale_row_only_beneath_project_heading(self):
        def line(text, x, y):
            return {"text": text, "words": [{"text": text, "x": 2 * (x - 95), "y": 2 * (y - 294)}]}

        driver = Mock()
        frame = Image.new("RGB", (1800, 1131), "white")
        driver.frame.return_value = frame
        with patch.object(census, "inspect_crop", lambda *args: {"lines": [
            line("SCMessenger", 120, 400), line("SCMessenger Audit Lar", 132, 450),
            line("SCMessenger CLOUD", 120, 500), line("SCMessenger Audit Lar", 132, 550)]}):
            self.assertEqual(census.reacquire_project_row(driver, "SCMessenger Audit Lar", "row"), (frame, 450))
        driver.act.assert_not_called()
        driver.yes.assert_called_once()

    def test_census_match_requires_active_uuid_and_both_activity_markers(self):
        fields = {"toolbar": "Local DeepSeek V4.1 Flash Slow", "transcript-upper": "#745",
                  "transcript-lower": "Codex #746", "rail_marks": 22,
                  "document_sessions": ["2ae32937-c991-4c33-87d4-68b8c956ba98"]}
        self.assertTrue(census.census_signature(fields))
        self.assertFalse(census.census_signature(fields | {"document_sessions": []}))
        self.assertFalse(census.census_signature(fields | {"transcript-lower": "Older work"}))

    def test_selected_row_ignores_the_leading_status_glyph(self):
        self.assertTrue(Dispatch.row_matches("Ra Vision Driver Standup al V", "Vision Driver Standup and Audit"))

    def test_cure_never_replays_an_uncertain_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            evidence = tmp_path / "send"
            evidence.mkdir()
            receipt = AuditLog(tmp_path / "runner.jsonl")
            receipt.append("verification", step_id="result", state="parked: identify-foreground refused")
            trace = AuditLog(evidence / "driver.jsonl")
            trace.append("action", step_id="observation-foreground", action="focus_freebuff", ok=False)
            self.assertTrue(watch.cure_eligible(tmp_path, ("identify-",)))
            trace.append("action", step_id="send-once", action="send_freebuff", ok=False)
            self.assertFalse(watch.cure_eligible(tmp_path, ("identify-",)))

    def test_scm_timeout_cure_is_admitted_after_vision_seat(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            item = f"restore-{watch.SCM_RESTART}-2ae32937"
            folder = tmp_path / "harness-freebuff-runner" / item
            phase = folder / "search"
            phase.mkdir(parents=True)
            AuditLog(folder / "runner.jsonl").append(
                "verification", step_id="result", state="parked: search: driver tree termination unverified")
            AuditLog(phase / "driver.jsonl").append(
                "action", step_id="scroll", action="scroll_freebuff", ok=True)
            known = {
                f"claim-restore-{watch.STANDUP}-{watch.VISION_THREAD}.json",
                f"claim-restore-{watch.LANE_RESTART}-{watch.THREAD}.json",
                f"claim-{item}.json", f"result-{item}.json",
            }
            execute = Mock(return_value=1)
            with patch.dict("os.environ", {"LOCALAPPDATA": str(tmp_path)}), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock(return_value={"queue_issue": 900001})), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.run_restoration({watch.SCM_RESTART: {"body": "authorized"}}, known))
            self.assertEqual(execute.call_args.args[1], f"{item}-project-roster-cure")
            self.assertEqual(execute.call_args.args[2]["phases"], ("project-census",))

    def test_runner_propagates_platform_refused_even_on_zero_exit(self):
        """Codex P2: Platform state: refused in child stdout must fail closed."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            audit = AuditLog(tmp_path / "runner.jsonl")
            fake_proc = Mock()
            fake_proc.returncode = 0
            fake_proc.communicate.return_value = ("Platform state: refused: usage limit notice\n", "")
            with patch.object(runner.subprocess, "Popen", return_value=fake_proc) as popen_mock:
                with self.assertRaisesRegex(RuntimeError, "Platform state: refused: usage limit notice"):
                    runner.run_phases(tmp_path, "f90f01e9", audit, phases=("steer-send",), standing=True)
            cmd = popen_mock.call_args.args[0]
            self.assertIn("-WindowStyle", cmd)
            self.assertIn("Hidden", cmd)

    def test_local_control_pause_or_stop_prevents_watch_tick(self):
        """A paused tick does no work - and says what it is holding; a stopped
        tick does nothing at all."""
        import json
        with tempfile.TemporaryDirectory() as tmp:
            ctl = Path(tmp) / "control.json"
            ctl.write_text(json.dumps({"enabled": True, "paused": True}), encoding="utf-8")
            with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(ctl)}), \
                 patch.object(watch, "_identity_bound", lambda **_kw: True), \
                 patch.object(watch, "worktree_head") as head_mock, \
                 patch.object(watch, "report_paused") as paused_mock:
                watch.main()
            head_mock.assert_not_called()
            paused_mock.assert_called_once()
            ctl.write_text(json.dumps({"enabled": False, "paused": False}), encoding="utf-8")
            with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(ctl)}), \
                 patch.object(watch, "_identity_bound", lambda **_kw: True), \
                 patch.object(watch, "worktree_head") as head_mock, \
                 patch.object(watch, "report_paused") as paused_mock:
                watch.main()
            head_mock.assert_not_called()
            paused_mock.assert_not_called()

    def test_a_stale_upstream_ref_is_refreshed_before_the_watch_refuses(self):
        """Cure for the 2026-11-25 silence: a pushed head whose remote-tracking
        ref lagged read as unpushed and every tick returned before its first
        checkpoint. A mismatch now fetches once and re-reads instead."""
        with patch.object(watch, "_pinned_head", return_value=None), \
             patch.object(watch, "_head_reachable_from_origin_main", return_value=True), \
             patch.object(watch, "_head_pair", side_effect=[
                ("ok", "a" * 40, "b" * 40), ("ok", "a" * 40, "a" * 40)]), \
             patch.object(watch, "refresh_upstream", return_value=True) as fetch_mock:
            self.assertEqual(watch.worktree_head(refresh=True), "a" * 40)
        fetch_mock.assert_called_once()
        with patch.object(watch, "_pinned_head", return_value=None), \
             patch.object(watch, "_head_reachable_from_origin_main", return_value=True), \
             patch.object(watch, "_head_pair", return_value=("ok", "a" * 40, "b" * 40)), \
             patch.object(watch, "refresh_upstream", return_value=False):
            self.assertIsNone(watch.worktree_head(refresh=True))

    def test_a_refused_tick_files_the_reason_instead_of_going_silent(self):
        """13:11Z-15:06Z on 2026-11-25: ~55 ticks exited 0 writing no checkpoint
        and no comment, which reads exactly like a tick that did its work.

        The operator's own control.json is pinned open here: measured 2026-12-02,
        the seat's control.json read enabled=false, main() returned at that gate,
        and this test failed on the seat while passing on CI.
        """
        with patch.object(watch, "_identity_bound", lambda **_kw: True), \
             patch.object(watch, "local_control_state",
                          return_value={"enabled": True, "paused": False,
                                        "cancelled_lanes": ()}), \
             patch.object(watch, "worktree_head", return_value=None), \
             patch.object(watch, "head_refusal_detail",
                          return_value="HEAD deadbeef is not published at upstream cafe0000"), \
             patch.object(watch, "report_refusal") as refusal:
            watch.main()
        refusal.assert_called_once()
        self.assertIn("not published", refusal.call_args.args[0])

    def test_a_refusal_is_filed_once_per_bucket_per_reason(self):
        with patch.object(watch, "checkpoints", return_value=set()), \
             patch.object(watch, "checkpoint") as checkpoint_mock, \
             patch.object(watch, "issue_comment") as comment_mock:
            self.assertTrue(watch.report_refusal("HEAD deadbeef is not published at upstream cafe0000"))
            self.assertFalse(watch.report_refusal("HEAD deadbeef is not published at upstream cafe0000"))
        checkpoint_mock.assert_called_once()
        comment_mock.assert_called_once()

    def test_parse_dynamic_dispatch_handles_freebuff_and_antigravity(self):
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        scm_comment = {
            "id": 990001,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:45:00Z",
            "body": (
                "RESTART DISPATCH — episode SCM-STOP-R80\n"
                "Lane: SCMessenger\n"
                'Action for the runner: restart the SCMessenger lane with "continue in full".'
            ),
        }
        parsed = watch.parse_dynamic_dispatch(scm_comment, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.SCM_THREAD)

        agy_comment = {
            "id": 990002,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:50:00Z",
            "body": (
                "RESTART DISPATCH — Antigravity\n"
                "Target: antigravity\n"
                'Action for the runner: restart the antigravity lane with "continue in full".'
            ),
        }
        parsed_agy = watch.parse_dynamic_dispatch(agy_comment, now=now)
        self.assertEqual(parsed_agy["kind"], "antigravity-park")

    def test_parse_dynamic_dispatch_accepts_the_oversight_action_requested_wording(self):
        """The L1-STOP dispatch 7119751841 says "Action requested", not
        "Action for the runner:"; refusing it made the reserved test launch
        unclaimable while the watch kept heartbeating "no unclaimed dispatches"."""
        now = datetime(2026, 11, 24, 4, 20, tzinfo=timezone.utc)
        comment = {
            "id": 7119751841,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T02:05:55Z",
            "body": (
                "RESTART DISPATCH — episode L1-STOP-939 (from harness oversight tick 939)\n"
                "\n"
                "Lane: Lane 1 (combined prepare+gate+land lane, DeepSeek V4.1 Flash Slow, "
                "thread 315608d2).\n"
                "\n"
                "Action requested (runner alone, per the 2026-11-22 cutover): in-place "
                'restart only — exactly "continue in full".'
            ),
        }
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["text"], watch.CONTINUATION)

        prose = dict(comment, body=(
            "RESTART DISPATCH — not an instruction\n"
            "Lane: Lane 1\n"
            'The owner already said action requested "continue in full" elsewhere.'))
        self.assertIsNone(watch.parse_dynamic_dispatch(prose, now=now))

    def test_parse_dynamic_dispatch_accepts_the_lane1_retry_banner(self):
        """Dispatch 7122154514 leads with "DISPATCH - LANE 1 RESTART, RETRY
        UNDER THE CURED BOUND". Requiring the literal RESTART DISPATCH prefix
        left the reserved retry unclaimable; it is a restart in every other
        respect, so it must claim, and a banner that never says restart must
        not."""
        now = datetime(2026, 11, 24, 4, 40, tzinfo=timezone.utc)
        comment = {
            "id": 7122154514,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T04:35:12Z",
            "body": (
                "DISPATCH - LANE 1 RESTART, RETRY UNDER THE CURED BOUND (2026-11-23;\n"
                "gate receipt in this filing).\n"
                "\n"
                "Action requested: execute ONE in-place restart of Lane 1 (thread\n"
                "315608d2, LOCAL Harness, Flash Slow): send its staged \"continue in\n"
                "full\" - no duplicate session, no model/settings change, no other\n"
                "text.\n"
            ),
        }
        # Filed as wrapped: the quoted instruction spans a line break.
        self.assertIn('"continue in\nfull"', comment["body"])
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["text"], watch.CONTINUATION)

        fill = dict(comment, id=7122154599, body=(
            "DISPATCH - FILL STAGES 1-8\n"
            "Action requested: stand every lane up in stage order.\n"
            'Send "continue in full" to each idle lane (thread 2ae32937).\n'))
        self.assertIsNone(watch.parse_dynamic_dispatch(fill, now=now))

    def test_parse_dynamic_dispatch_accepts_the_banner_lane_and_runner_action_wording(self):
        """Episodes L1-STOP-1014 and SCM-STOP-1242 were unclaimed while the watch
        heartbeated "no unclaimed dispatches".

        7145072019 files the instruction as "Runner action requested:" and names
        the lane only in the banner; 7146588401 names only "SCMessenger" in the
        banner and writes no ``Lane:`` line at all. Both are the same bounded
        restart the earlier wording described, so both must claim.
        """
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        lane1 = {
            "id": 7145072019,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:32:47Z",
            "body": (
                "RESTART DISPATCH — Lane 1, episode L1-STOP-1014 (oversight tick 1014, "
                "harness-codex-lane-oversight)\n\n"
                "Lane 1 is PRESUMED STOPPED under Clause 6/7 GitHub-first detection.\n\n"
                'Runner action requested: in-place restart only — exactly "continue in full"; '
                "never a duplicate session, never model/settings changes.\n"
            ),
        }
        parsed = watch.parse_dynamic_dispatch(lane1, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["text"], watch.CONTINUATION)

        scm = {
            "id": 7146588401,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T22:44:26Z",
            "body": (
                "RESTART DISPATCH — SCMessenger, episode SCM-STOP-1242 "
                "(lane-continuation-overnight watch run 123)\n\n"
                "Action for the runner: restart SCMessenger in place with exactly "
                '\"continue in full\"; never a duplicate session.\n'
            ),
        }
        parsed = watch.parse_dynamic_dispatch(scm, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.SCM_THREAD)

    def test_a_lane_named_only_in_body_prose_is_not_an_addressee(self):
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        comment = {
            "id": 990020,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T22:00:00Z",
            "body": (
                "RESTART DISPATCH — fleet sweep\n\n"
                "Context: Lane 1 was restarted earlier and must not move again.\n"
                'Action for the runner: execute "continue in full" where addressed.\n'
            ),
        }
        self.assertIsNone(watch.parse_dynamic_dispatch(comment, now=now))

    def test_parse_dynamic_dispatch_accepts_a_bare_action_line(self):
        """Episodes L1-STOP-980/991/999/1003 file the instruction as "ACTION
        (runner only, ...)" or "Action: ..."; refusing that wording left four
        owner restarts unclaimable while the watch reported nothing to claim."""
        now = datetime(2026, 11, 24, 19, 0, tzinfo=timezone.utc)
        comment = {
            "id": 7140150416,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T18:05:47Z",
            "body": (
                "RESTART DISPATCH — harness-codex-lane-oversight tick 1003, episode L1-STOP-1003\n"
                "Lane: Lane 1 (combined prepare+gate+land lane)\n"
                'Action: in-place restart only — exactly "continue in full"; never a duplicate session.\n'
            ),
        }
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.THREAD)

    def test_parse_dynamic_dispatch_accepts_a_burn_window_inline_action(self):
        """All six 08:51Z burn rows wrote Action: mid-paragraph.

        Measured 2026-11-25: the banner matched and the lane resolved for each,
        and only the line-start rule refused the instruction; every scan listed
        them as not claimable until the 09:29Z restart set superseded them.
        """
        now = datetime(2026, 11, 25, 9, 40, tzinfo=timezone.utc)
        comment = {
            "id": 7157548700,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T08:50:59Z",
            "body": (
                "BURN WINDOW DISPATCH - BigEnergyCo launch. Owner order (Lucas).\n"
                "Lane: BigEnergyCo (LOCAL project - session titled 'BigEnergyCo Full Burndown').\n"
                "State: staged since 12:03 HST with its /mission carrier. Action: re-read "
                "session state before acting; restart in place (Resume -> Start on "
                "the staged carrier).\n"
            ),
        }
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["mode"], "staged-resume")
        self.assertEqual(parsed["thread"], "0d7e2f37")

    def test_inline_action_is_refused_outside_a_burn_window_banner(self):
        now = datetime(2026, 11, 25, 9, 40, tzinfo=timezone.utc)
        comment = {
            "id": 7157548701,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T08:50:59Z",
            "body": (
                "RESTART DISPATCH - BigEnergyCo.\n"
                "Lane: BigEnergyCo\n"
                "State: staged. Action: restart in place (Resume -> Start on the staged carrier).\n"
            ),
        }
        self.assertIsNone(watch.parse_dynamic_dispatch(comment, now=now))

    def test_a_lane_cancelled_at_the_control_surface_is_never_claimed(self):
        """Measured 2026-11-25 01:28Z: the control file carried
        cancelled_lanes=[\"315608d2\"] while Lane 1 restarts stayed claimable."""
        now = datetime(2026, 11, 25, 1, 30, tzinfo=timezone.utc)
        comment = {
            "id": 7145072019, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:32:47Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-1014\n"
                     'Runner action requested: restart with "continue in full".\n'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            execute = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock()), \
                 patch.object(watch, "execute", execute):
                self.assertFalse(watch.poll_dynamic_dispatches(
                    set(), now=now, cancelled=(watch.THREAD,)))
            execute.assert_not_called()
        # The control surface is where the operator writes that list, and the
        # watch reads it once per tick rather than inside the claim scan.
        path = Path(tempfile.mkdtemp()) / "control.json"
        path.write_text(json.dumps({"paused": False,
                                    "cancelled_lanes": [watch.THREAD]}), encoding="utf-8")
        with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(path)}):
            self.assertEqual(watch.local_control_state()["cancelled_lanes"], (watch.THREAD,))

    def test_a_cancelled_episode_is_closed_and_never_claimed(self):
        """The dispatch's own bound is "execute only while episode X is OPEN";
        a later owner CANCELLATION that names X closes it."""
        now = datetime(2026, 11, 24, 21, 50, tzinfo=timezone.utc)
        dispatch = {
            "id": 7143702385, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:10:00Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-1010\n"
                     'Action for the runner: restart with "continue in full".\n'),
        }
        cancellation = {
            "id": 7144433519, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:04:10Z",
            "body": ("CANCELLATION — Lane 1 restart dispatch 7143702385, episode L1-STOP-1010\n"
                     "Do NOT execute the restart against the recovered lane.\n"),
        }
        self.assertTrue(watch.parse_dynamic_dispatch(dispatch, now=now))
        self.assertTrue(watch.episode_closed([dispatch, cancellation], dispatch,
                                             watch.parse_dynamic_dispatch(dispatch, now=now)))
        with tempfile.TemporaryDirectory() as tmp:
            execute = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=[dispatch, cancellation]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock()), \
                 patch.object(watch, "execute", execute):
                self.assertFalse(watch.poll_dynamic_dispatches(set(), now=now))
            execute.assert_not_called()

    def test_a_cancellation_of_another_episode_does_not_close_this_one(self):
        now = datetime(2026, 11, 24, 22, 0, tzinfo=timezone.utc)
        dispatch = {
            "id": 7145072019, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:32:47Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-1014\n"
                     'Runner action requested: restart with "continue in full".\n'),
        }
        other = {
            "id": 7143702385, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:10:00Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-1010\n"
                     'Action for the runner: restart with "continue in full".\n'),
        }
        cancellation = {
            "id": 7144433519, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T21:04:10Z",
            "body": ("CANCELLATION — Lane 1 restart dispatch 7143702385, episode L1-STOP-1010\n"
                     "Do NOT execute the restart.\n"),
        }
        parsed = watch.parse_dynamic_dispatch(dispatch, now=now)
        self.assertFalse(watch.episode_closed([other, cancellation, dispatch], dispatch, parsed))

    def test_a_superseded_restart_is_never_claimed_after_a_newer_one(self):
        """Measured 2026-11-25 01:06Z: with the wording cure live, the oldest
        unclaimed id won and the watch executed 7129310215 (L1-STOP-974, filed
        10:50Z) although episode L1-STOP-1014 was the open one. Supersession is
        the episode check the dispatches themselves state."""
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        older = {
            "id": 7129310215, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T10:50:17Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-974\n"
                     'Action for the runner: restart with "continue in full".\n'),
        }
        newer = dict(older, id=7145072019, created_at="2026-11-24T21:32:47Z",
                     body=("RESTART DISPATCH — Lane 1, episode L1-STOP-1014\n"
                           'Runner action requested: restart with "continue in full".\n'))
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.SESSIONS[watch.THREAD][0])
            write = Mock()
            execute = Mock(return_value=0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=[older, newer]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", Mock(return_value={"queue_issue": 900001})), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
            # The superseded row now gets its own durable verdict instead of
            # being skipped in silence, so the claim is not the first write.
            self.assertEqual([call.args[0] for call in write.call_args_list],
                             ["skip-dyn-7129310215-30cf9748.json",
                              "claim-dyn-7145072019-30cf9748.json",
                              "ack-dyn-7145072019-30cf9748.json",
                              "result-dyn-7145072019-30cf9748.json"])
            self.assertEqual(write.call_args_list[0].args[1]["state"], "superseded")
            self.assertEqual(execute.call_args.args[2]["dispatch"], 7145072019)

    def test_a_deferred_duty_yields_to_a_fresh_one_and_filing_order_holds(self):
        """A13: one recycling deferral cannot starve the queue filed behind it.

        The A13 filing's cycle evidence: two SCMessenger duties deferred every
        cycle and re-took their filing-order priority, and the two Desktop
        duties filed after them sat unclaimed for 34 minutes. A duty that has
        deferred moves behind every duty that has not; the queue's own order is
        untouched inside both classes.
        """
        comments = [{"id": 100}, {"id": 200}, {"id": 300}]
        parsed_by_id = {100: {"comment_id": 100}, 200: {"comment_id": 200},
                        300: {"comment_id": 300}}
        self.assertEqual([c["id"] for c in watch.claim_order(
            comments, parsed_by_id, {"100", "300"})], [200, 100, 300])
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "harness-freebuff-runner"
            state_dir.mkdir()
            watch.record_duty_deferral(state_dir, "dyn-7305558847-918dad1a",
                                       7305558847, "918dad1a", "lane busy")
            self.assertEqual(watch.deferred_duty_dispatches(state_dir),
                             {"7305558847"})
            watch.clear_duty_deferral(state_dir, "dyn-7305558847-918dad1a")
            self.assertEqual(watch.deferred_duty_dispatches(state_dir), set())

    def test_a_deferring_duty_does_not_starve_a_fresh_restart_behind_it(self):
        """A13 acceptance: a deferring duty and a fresh duty in one queue.

        The older launch duty answers "deferred" at its own deliver window
        (its lane is busy) while the newer restart's lane is free. On the next
        sweep the deferring duty yields and the fresh duty is claimed in that
        same cycle. The mid-turn probe is False throughout, so the only thing
        moving the claim to the fresh duty is the fairness rule.
        """
        now = datetime(2026, 12, 3, 23, 40, tzinfo=timezone.utc)
        older = {
            "id": 7305558847, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-12-03T17:51:00Z",
            "body": ("DISPATCH ID: LAUNCH-TEST-A13 (deferring duty)\n"
                     "INSTRUCTION: deliver to Lane 1 (lane-1.md), verbatim and in full:\n"
                     "```\nrun the full burndown pass\n```\n"),
        }
        fresh = {
            "id": 7307000001, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-12-03T22:51:00Z",
            "body": ("RESTART DISPATCH — Lane 2, episode L2-STOP-7\n"
                     'Runner action requested: restart with "continue in full".\n'),
        }
        pin = {"head_sha": "821fef2feb14b2a342aca76c53f84cd8da5d5790",
               "verified": True, "reason": ""}
        calls = []

        def fake_execute(out, item, mission, digest, phases, outcome=None):
            calls.append(mission["dispatch"])
            outcome["state"] = ("deferred: lane busy: the lane is in a turn"
                                if mission["dispatch"] == 7305558847
                                else "verified running")
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.THREAD, "9ecc3453")
            state_dir = Path(tmp) / "harness-freebuff-runner"
            state_dir.mkdir(exist_ok=True)
            execute = Mock(side_effect=fake_execute)
            patches = (
                patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                          "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}),
                patch.object(watch, "api", return_value=[older, fresh]),
                patch.object(watch, "guard_approval", Mock()),
                patch.object(watch, "desktop_idle", lambda: True),
                patch.object(watch, "lane_in_turn", lambda: False),
                patch.object(watch, "foreground_blocker", return_value=None),
                patch.object(watch, "checkpoint", Mock()),
                patch.object(watch, "issue_comment", Mock(return_value=None)),
                patch.object(watch, "advance_cursor", Mock()),
                patch.object(watch, "bind_duty_session", Mock(return_value=("", ""))),
                patch.object(watch, "read_checkpoint",
                             lambda name: {"dispatch": 7305558847, "pin": pin}),
                patch.object(watch.claim_receipt, "receipt",
                             lambda *a, **k: {"dispatch": a[0], "pin": pin}),
                patch.object(watch.claim_receipt, "pin_of", lambda home: pin),
                runtime_present(),
                patch.object(watch, "execute", execute),
            )
            with contextlib.ExitStack() as stack:
                for entry in patches:
                    stack.enter_context(entry)
                # Sweep 1: the older duty runs and answers "deferred".
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
                self.assertEqual(calls, [7305558847])
                self.assertEqual(watch.deferred_duty_dispatches(state_dir),
                                 {"7305558847"})
                # Sweep 2: the fresh restart claims in the same cycle although
                # it is filed later, and the deferring duty keeps its mark.
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
            self.assertEqual(calls, [7305558847, 7307000001])
            self.assertIn("7305558847", watch.deferred_duty_dispatches(state_dir))

    def test_poll_reports_a_dispatch_it_cannot_parse_instead_of_nothing_to_claim(self):
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        comments = [{
            "id": 990021,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T22:30:00Z",
            "body": "RESTART DISPATCH — fleet sweep\nNo instruction line here.\n",
        }]
        unclaimed = {}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock()), \
                 patch.object(watch, "execute", Mock()) as execute:
                self.assertFalse(watch.poll_dynamic_dispatches(set(), now=now, unclaimed=unclaimed))
        self.assertEqual(unclaimed, {990021: "no-instruction"})
        execute.assert_not_called()

    def test_filed_on_issue_skips_a_dispatch_another_channel_already_executed(self):
        comments = [
            {"id": 7117989632, "body": "RESTART DISPATCH — SCMessenger"},
            {"id": 7119856718,
             "body": "Vision restart ack #7117989632: `2ae32937`, receipt dyn-7117989632-2ae32937."},
        ]
        self.assertTrue(watch.filed_on_issue(comments, 7117989632))
        self.assertFalse(watch.filed_on_issue(comments, 7119751841))

    def test_poll_dynamic_dispatches_skips_an_already_acked_restart(self):
        now = datetime(2026, 11, 24, 4, 20, tzinfo=timezone.utc)
        comments = [
            {"id": 990010, "user": {"id": watch.OWNER_ID},
             "created_at": "2026-11-24T02:00:00Z",
             "body": "RESTART DISPATCH\nLane: SCMessenger\nAction requested: \"continue in full\""},
            {"id": 990011, "user": {"id": watch.OWNER_ID},
             "created_at": "2026-11-24T02:10:00Z",
             "body": "Vision restart ack #990010: `2ae32937`, receipt dyn-990010-2ae32937."},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            execute = Mock(return_value=0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock()), \
                 patch.object(watch, "execute", execute):
                self.assertFalse(watch.poll_dynamic_dispatches(set(), now=now))
            execute.assert_not_called()

    def test_poll_dynamic_dispatches_executes_unclaimed_restart_and_parks_antigravity(self):
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        comments = [
            {
                "id": 990002,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-24T00:50:00Z",
                "body": "RESTART DISPATCH\nTarget: antigravity\nAction for the runner: \"continue in full\"",
            },
            {
                "id": 990003,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-24T00:52:00Z",
                "body": "RESTART DISPATCH\nLane: SCMessenger\nAction for the runner: \"continue in full\"",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.SESSIONS[watch.SCM_THREAD][0])
            write = Mock()
            posted = Mock(return_value={"queue_issue": 900001})
            execute = Mock(return_value=0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches({"claim-dyn-990002-antigravity.json"}, now=now))
            mission = execute.call_args.args[2]
            self.assertEqual(mission["thread"], watch.SCM_THREAD)
            self.assertEqual(mission["text"],
                             f"STEER {watch.SESSIONS[watch.SCM_THREAD][0]}\n")
            # The registry binds scm-lane-a.md to this lane (2ae32937) and
            # driver-manager-unification.md to the Commission (680847c3).
            # Slugging the label "Driver Manager Unification" picked the
            # Commission's prompt for this lane, the collision the manifest
            # exists to end (#960, #971 review).
            self.assertEqual(mission["prompt_file"], "scm-lane-a.md")
            self.assertEqual(write.call_args_list[0].args[0], "claim-dyn-990003-2ae32937.json")
            self.assertEqual(write.call_args_list[1].args[0], "ack-dyn-990003-2ae32937.json")
            self.assertEqual(write.call_args_list[2].args[0], "result-dyn-990003-2ae32937.json")
            self.assertEqual(write.call_args_list[2].args[1]["prompt_sha256"],
                             hashlib.sha256(
                                 f"STEER {watch.SESSIONS[watch.SCM_THREAD][0]}\n"
                                 .encode("utf-8")).hexdigest())

    def test_a_dispatch_that_designates_its_own_text_sends_that_text(self):
        """Custom oversight text is the primary claimable shape.

        The registered standing prompt is the timed BACKUP. A dispatch that
        writes text of its own must be executed with that text - substituting
        the carrier is the defect this test pins.
        """
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        custom = "Fix the flaky process-tree test.\nThen re-run the rail."
        comments = [{
            "id": 990010,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:50:00Z",
            "body": ("RESTART DISPATCH - custom text for SCMessenger\n"
                     "Lane: SCMessenger\n"
                     "Action for the runner: send the block below, exactly:\n"
                     "```\n" + custom + "\n```\n"),
        }]
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.SESSIONS[watch.SCM_THREAD][0])
            write = Mock()
            execute = Mock(return_value=0)
            resolve = Mock(side_effect=AssertionError(
                "the standing prompt is the backup, never a replacement for designated text"))
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", Mock(return_value={"queue_issue": 900001})), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 patch.object(watch.standing_prompts, "resolve", resolve), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
        mission = execute.call_args.args[2]
        self.assertEqual(mission["text"], custom)
        # Provenance is not the safety flag: a custom dispatch is still an
        # unattended restart and keeps the standing guards (approval read,
        # desktop-idle hold, foreground reclaim), so owner activity holds rather
        # than being typed over.
        self.assertTrue(mission["standing"])
        self.assertEqual(mission["prompt_source"], "dispatch")
        self.assertEqual(mission["prompt_sha256"], hashlib.sha256(custom.encode("utf-8")).hexdigest())
        resolve.assert_not_called()

    def test_a_quoted_carrier_is_not_a_designation(self):
        """A quote that is only the continuation still resolves the lane's own
        registered prompt - the carrier is never improvised from a dispatch quote."""
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        parsed = watch.parse_dynamic_dispatch({
            "id": 990011,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:50:00Z",
            "body": ("RESTART DISPATCH - SCMessenger\n"
                     "Lane: SCMessenger\n"
                     'Action for the runner: "continue in full"'),
        }, now=now)
        self.assertEqual(parsed["mode"], "continuation")
        self.assertEqual(parsed["text"], watch.CONTINUATION)

    def test_exactly_plus_a_later_evidence_fence_is_never_executed_as_text(self):
        """Codex P1 on #871: `exactly` must not open an unrestricted fence search.

        Reproduced: a continuation dispatch whose action says
        `send exactly "continue in full"` and which later fences its evidence
        (a configuration blob) returned mode custom-text with the JSON as the
        text to type. Only a block the instruction explicitly designates, and
        whose opener is the next non-empty line, can be executable text.
        """
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        parsed = watch.parse_dynamic_dispatch({
            "id": 990013,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:50:00Z",
            "body": ("RESTART DISPATCH - SCMessenger\n"
                     "Lane: SCMessenger\n"
                     'Action for the runner: send exactly "continue in full"\n'
                     "Evidence (configuration, not instructions):\n"
                     '```json\n{"pool": {"headroom": 3}}\n```\n'),
        }, now=now)
        self.assertEqual(parsed["mode"], "continuation")
        self.assertEqual(parsed["text"], watch.CONTINUATION)

    def test_an_evidence_fence_is_never_read_as_designated_text(self):
        """Dispatches fence evidence too; only an announced block is text to send."""
        now = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)
        parsed = watch.parse_dynamic_dispatch({
            "id": 990012,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T00:50:00Z",
            "body": ("RESTART DISPATCH - SCMessenger\n"
                     "Lane: SCMessenger\n"
                     'Action for the runner: "continue in full"\n'
                     "Evidence, for the record:\n"
                     '```json\n{"verdict": "parked"}\n```\n'),
        }, now=now)
        self.assertEqual(parsed["mode"], "continuation")
        self.assertEqual(parsed["text"], watch.CONTINUATION)

    def test_a_refused_dispatch_files_itself_as_a_named_defect_once(self):
        """A shape refusal is a filed defect the same cycle, not only a cause code."""
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        comments = [{
            "id": 990021,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T22:30:00Z",
            "body": "RESTART DISPATCH - fleet sweep\nNo instruction line here.\n",
        }]
        unclaimed = {}
        posted = Mock()
        known = set()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "execute", Mock()):
                watch.poll_dynamic_dispatches(known, now=now, unclaimed=unclaimed)
                watch.poll_dynamic_dispatches(known, now=now, unclaimed=unclaimed)
        self.assertEqual(unclaimed, {990021: "no-instruction"})
        self.assertEqual(posted.call_count, 1)
        self.assertIn("990021", posted.call_args.args[0])
        self.assertIn("no-instruction", posted.call_args.args[0])

    def test_a_claimed_dispatch_is_never_re_run_by_the_watch(self):
        """At-most-once under the cutover: after the Lane 1 claim parked at the
        phase deadline, Product Jev escalated an auto-retry draft, so retry
        authority stays with oversight and the watch keeps the spent claim."""
        now = datetime(2026, 11, 24, 4, 30, tzinfo=timezone.utc)
        comments = [{
            "id": 7119751841, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T02:05:55Z",
            "body": "RESTART DISPATCH\nLane: Lane 1\nAction requested: \"continue in full\"",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            execute = Mock(return_value=0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=comments), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "execute", execute):
                self.assertFalse(watch.poll_dynamic_dispatches(
                    {"claim-dyn-7119751841-30cf9748.json"}, now=now))
            execute.assert_not_called()

    def test_missing_driver_runtime_is_refused_by_name_before_a_claim(self):
        """L17: the %TEMP% proof venv is not durable, so the runtime the watch
        actually runs under is checked before any claim and named when absent.

        Both halves are measured against a controlled probe rather than the
        ambient interpreter: the hermetic CI legs have no windows_capture, so
        asserting that this interpreter has it made the suite red exactly where
        it was supposed to be portable.
        """
        with patch.object(watch.importlib.util, "find_spec", lambda name: object()):
            self.assertIsNone(watch.require_driver_runtime())
        with patch.object(watch.importlib.util, "find_spec",
                          side_effect=lambda name: None if name == "windows_capture" else object()):
            with self.assertRaisesRegex(RuntimeError, "driver runtime missing: windows_capture"):
                watch.require_driver_runtime()

    def test_the_daily_hours_banner_is_named_as_a_quota_refusal(self):
        """Measured 2026-11-25 18:01 HST on the SCMessenger session: the app
        renders "Today's hours are used up ... Your daily hours refill at 12:00
        AM HST" and never says "usage limit". Without this marker the driver
        reported "Stop square and exact queue placeholder were not verified",
        which names a UI failure and hides the exhausted account behind it."""
        surface = dispatch.Dispatch.__new__(dispatch.Dispatch)
        surface.read_lines = lambda step, frame, region: [
            "Today's hours are used up: an hour of DeepSeek V4.1 Flash Slow uses 1 hour,",
            "and you have less than an hour left. Your daily hours refill at 12:00 AM HST.",
        ]
        self.assertIn("daily hours exhausted",
                      surface.platform_refusal_notice("probe", None))

    def test_oversight_and_lane_continuation_banners_parse_as_restarts(self):
        """Gap 3 of audit 7149949800: 7143702385 leads with "OVERSIGHT RESTART
        DISPATCH" and 7124370203 with "LANE CONTINUATION WATCH", and both were
        unreadable while the census claimed zero unclaimed dispatches."""
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        bodies = [
            ("OVERSIGHT RESTART DISPATCH — Lane 1, episode L1-STOP-1010\n"
             'Action for the runner: restart with "continue in full".\n'),
            ("LANE CONTINUATION WATCH RESTART DISPATCH — Lane 1\n"
             'Runner action requested: "continue in full"\n'),
        ]
        for index, body in enumerate(bodies):
            comment = {"id": 991000 + index, "user": {"id": watch.OWNER_ID},
                       "created_at": "2026-11-24T22:30:00Z", "body": body}
            parsed = watch.parse_dynamic_dispatch(comment, now=now)
            self.assertIsNotNone(parsed, body.splitlines()[0])
            self.assertEqual(parsed["kind"], "restart")
            self.assertEqual(parsed["thread"], watch.THREAD)

    def test_the_runner_colon_instruction_line_parses(self):
        """Measured 2026-11-25T04:30Z: 7151203687 writes "Runner: in-place
        restart only - exactly \"continue in full\"", and the dispatch that was
        filed to bring Lane 1 back was unreadable by the watch meant to run it."""
        now = datetime(2026, 11, 25, 3, 0, tzinfo=timezone.utc)
        comment = {
            "id": 7151203687, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T02:48:02Z",
            "body": ("RESTART DISPATCH - Lane 1, episode L1-STOP-1035\n\n"
                     "Lane 1 is PRESUMED STOPPED.\n\n"
                     'Runner: in-place restart only - exactly "continue in full"; never a duplicate session.\n'),
        }
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["thread"], watch.THREAD)

    def test_a_steer_dispatch_is_named_as_unclaimable_not_silently_ignored(self):
        """7149636711 is a STEER: it carries no instruction line, so the watch
        must report it by name rather than let the heartbeat call the queue empty."""
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        comment = {"id": 990031, "user": {"id": watch.OWNER_ID},
                   "created_at": "2026-11-24T22:30:00Z",
                   "body": ("STEER DISPATCH - Lane 1\n"
                            "Text for the runner to send into Lane 1's session, verbatim: fix the driver.\n")}
        with patch.object(watch, "api", return_value=[comment]), \
             patch.object(watch, "advance_cursor", Mock()):
            _, evidence = watch.scan_dispatch_comments(now=now)
        self.assertIn(990031, evidence["unparsed"])
        unclaimed = {}
        with patch.dict("os.environ", {"LOCALAPPDATA": tempfile.gettempdir()}), \
             patch.object(watch, "api", return_value=[comment]), \
             patch.object(watch, "advance_cursor", Mock()), \
             patch.object(watch, "checkpoint", Mock()), \
             patch.object(watch, "issue_comment", Mock()), \
             patch.object(watch, "execute", Mock()) as execute:
            self.assertFalse(watch.poll_dynamic_dispatches(set(), now=now, unclaimed=unclaimed))
        execute.assert_not_called()
        self.assertEqual(unclaimed, {990031: "banner-names-no-restart"})

    def test_the_cursor_watermark_is_create_only_and_only_moves_forward(self):
        """The ledger refuses a rewrite of an existing path (HTTP 422 "sha
        wasn't supplied", measured 2026-11-25T04:27Z on the first live paused
        tick), so the watermark is a new file per position, written once."""
        written = Mock()
        evidence = {"scanned_through": 7152505813, "scanned": 120}
        with patch.object(watch, "checkpoint", written):
            watch.advance_cursor(evidence, known={"cursor-7152000000.json"})
        self.assertTrue(evidence["cursor_advanced"])
        self.assertEqual(written.call_args.args[0], "cursor-7152505813.json")
        written.reset_mock()
        again = {"scanned_through": 7152505813, "scanned": 120}
        with patch.object(watch, "checkpoint", written):
            watch.advance_cursor(again, known={"cursor-7152505813.json"})
        self.assertFalse(again["cursor_advanced"])
        written.assert_not_called()

    def test_the_canary_names_a_blind_scan_instead_of_reporting_an_empty_queue(self):
        self.assertEqual(watch.canary({"owner": 0, "scanned_through": 0}),
                         ["the scan returned no owner comments at all",
                          "the scan advanced no cursor"])
        self.assertEqual(watch.canary({"owner": 3, "scanned_through": 7152505813}), [])

    def test_a_paused_watch_escalates_what_is_waiting_without_touching_a_desktop(self):
        """Pause permanence: three dispatches sat unclaimed from 01:28Z with no
        filing. A paused tick must say what it is holding, and run no input."""
        body = ("RESTART DISPATCH — SCMessenger, episode SCM-STOP-1542\n"
                'Action for the runner: "continue in full"\n')
        comment = {"id": 7149910847, "user": {"id": watch.OWNER_ID},
                   "created_at": datetime.now(timezone.utc).isoformat(), "body": body}
        posted = Mock()
        with patch.object(watch, "api", return_value=[comment]), \
             patch.object(watch, "advance_cursor", Mock()), \
             patch.object(watch, "checkpoints", return_value=set()), \
             patch.object(watch, "checkpoint", Mock()) as written, \
             patch.object(watch, "issue_comment", posted), \
             patch.object(watch, "execute", Mock()) as execute:
            self.assertTrue(watch.report_paused({"enabled": True, "paused": True,
                                                 "cancelled_lanes": ()}))
        execute.assert_not_called()
        self.assertEqual(written.call_args.args[0][:19], "paused-escalation-2")
        self.assertIn("PAUSED at the control surface", posted.call_args.args[0])
        self.assertIn("#7149910847", posted.call_args.args[0])

    def test_a_second_paused_tick_in_the_same_hour_does_not_repeat_the_escalation(self):
        body = ("RESTART DISPATCH — SCMessenger, episode SCM-STOP-1542\n"
                'Action for the runner: "continue in full"\n')
        comment = {"id": 7149910847, "user": {"id": watch.OWNER_ID},
                   "created_at": datetime.now(timezone.utc).isoformat(), "body": body}
        bucket = watch.datetime.now(timezone.utc).strftime("%Y%m%d-%H")
        digest = watch.hashlib.sha256(b"7149910847").hexdigest()[:8]
        posted = Mock()
        with patch.object(watch, "api", return_value=[comment]), \
             patch.object(watch, "advance_cursor", Mock()), \
             patch.object(watch, "checkpoints",
                          return_value={f"paused-escalation-{bucket}-{digest}.json"}), \
             patch.object(watch, "checkpoint", Mock()), \
             patch.object(watch, "issue_comment", posted):
            self.assertFalse(watch.report_paused({"enabled": True, "paused": True,
                                                  "cancelled_lanes": ()}))
        posted.assert_not_called()

    def test_local_control_state_accepts_utf8_bom_control_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctl = Path(tmp) / "control.json"
            ctl.write_bytes(b'\xef\xbb\xbf{"enabled": true, "paused": false}\n')
            with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(ctl)}):
                state = watch.local_control_state()
            self.assertTrue(state["enabled"])
            self.assertFalse(state["paused"])


class SelfRelianceAndComposerCureTests(unittest.TestCase):
    """#684 7151843755 + 7153690483 + 7154645137 cures."""

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    @staticmethod
    def _rgb_crop(rects, width=920, height=192):
        buf = bytearray(width * height * 3)
        for x0, y0, x1, y1, val in rects:
            for y in range(y0, y1):
                row = y * width * 3
                for x in range(x0, x1):
                    off = row + x * 3
                    buf[off] = val
                    buf[off + 1] = val
                    buf[off + 2] = val
        return bytes(buf)

    def test_composer_unchanged_tolerates_only_1x25_caret_not_glyphs_or_toolbar(self):
        base = self._rgb_crop([])
        caret_1x25 = self._rgb_crop([(157, 55, 158, 80, 240)])
        caret_2x25 = self._rgb_crop([(157, 55, 159, 80, 240)])
        glyph_16px = self._rgb_crop([(157, 59, 159, 75, 240)])  # 'l'/'i' 16px height
        dot_3x3 = self._rgb_crop([(157, 70, 160, 73, 240)])
        suggestion_wide = self._rgb_crop([(157, 55, 240, 80, 140)])
        toolbar_delta = self._rgb_crop([(157, 150, 158, 175, 240)])
        self.assertTrue(dispatch.composer_unchanged(base, base))
        self.assertTrue(dispatch.composer_unchanged(base, caret_1x25))
        self.assertTrue(dispatch.composer_unchanged(caret_1x25, base))
        self.assertTrue(dispatch.composer_unchanged(base, caret_2x25))
        self.assertFalse(dispatch.composer_unchanged(base, glyph_16px))
        self.assertFalse(dispatch.composer_unchanged(base, dot_3x3))
        self.assertFalse(dispatch.composer_unchanged(base, suggestion_wide))
        self.assertFalse(dispatch.composer_unchanged(base, toolbar_delta))

    def test_prior_send_refused_before_input_releases_pre_click_refusals_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = object.__new__(Dispatch)
            d.output = Path(tmp)
            trace = d.output / "driver.jsonl"
            trace.write_text(
                json.dumps({"kind": "action", "step_id": "send-once", "ok": False,
                            "detail": "send-once: executor failed: the standing composer changed after approval"})
                + "\n",
                encoding="utf-8",
            )
            self.assertTrue(d.prior_send_refused_before_input())
            trace.write_text(
                json.dumps({"kind": "action", "step_id": "send-once", "ok": True, "detail": "ok"}) + "\n",
                encoding="utf-8",
            )
            self.assertFalse(d.prior_send_refused_before_input())

    def test_parse_dynamic_dispatch_handles_7154645137_markdown_reroute(self):
        now = datetime(2026, 11, 25, 6, 30, tzinfo=timezone.utc)
        body = (
            "## RESTART DISPATCH — Lane 1 — Episode L1-STOP-1045 — Clause 7(c) FIRST RE-ROUTE\n\n"
            "**From:** harness-codex-lane-oversight tick 1049\n"
            "**Lane:** Lane 1 (combined prepare+gate+land lane).\n"
            "**Episode:** L1-STOP-1045 (OPEN).\n"
            '**Action requested:** in-place restart only — exactly "continue in full".\n'
        )
        comment = {"id": 7154645137, "user": {"id": watch.OWNER_ID},
                   "created_at": "2026-11-25T06:17:50Z", "body": body}
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertTrue(watch.episode_closed(
            [comment, {"id": 7154699999, "user": {"id": watch.OWNER_ID},
                        "body": "CANCELLATION — episode L1-STOP-1045"}],
            comment, parsed,
        ))
        self.assertTrue(watch.episode_closed(
            [comment, {
                "id": 7154907371,
                "user": {"id": watch.OWNER_ID},
                "body": (
                    "OVERSIGHT CANCELLATION — episode L1-STOP-1045, "
                    "Lane 1 restart dispatch 7154645137 (re-route 1, routed tick 1049) "
                    "is CANCELLED before any runner verdict."
                ),
            }],
            comment, parsed,
        ))

    def test_mode_e_reopens_scm_session_in_prepare_but_never_in_send(self):
        d = object.__new__(Dispatch)
        d.standing = True
        d.thread = dispatch.SCM_THREAD
        d.project = "SCMessenger"
        d.label = "SCMessenger"
        d.allow_navigation = True
        d.routes = Mock(return_value=[])
        d.selected_exact_session = Mock(side_effect=[False, True])
        d.navigate_by_session_list = Mock(return_value=True)
        d.identity_by_continuation = Mock(return_value=False)
        d.audit = Mock()
        d.phase = "prepare"
        d.verify_session_identity()
        d.navigate_by_session_list.assert_called_once()

        d2 = object.__new__(Dispatch)
        d2.standing = True
        d2.thread = dispatch.SCM_THREAD
        d2.project = "SCMessenger"
        d2.label = "SCMessenger"
        d2.allow_navigation = True
        d2.routes = Mock(return_value=[])
        d2.selected_exact_session = Mock(return_value=False)
        d2.navigate_by_session_list = Mock(return_value=True)
        d2.identity_by_continuation = Mock(return_value=False)
        d2.audit = Mock()
        d2.phase = "send"
        # Item 12 step 1 (#295): the send phase never re-opens the lane, but the
        # lane's registry entry can resolve it. A registry that names a different
        # session is not evidence, so the named refusal still stands.
        with tempfile.TemporaryDirectory() as folder:
            registry = Path(folder) / "session-registry.json"
            registry.write_text(json.dumps({
                dispatch.SCM_THREAD: {
                    "lane": dispatch.SCM_THREAD,
                    "uuid": dispatch.PINNED_UUIDS[dispatch.SCM_THREAD]}}),
                encoding="utf-8")
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(registry)}):
                d2.verify_session_identity()
            d2.navigate_by_session_list.assert_not_called()
            registry.write_text(json.dumps({
                dispatch.SCM_THREAD: {"lane": dispatch.SCM_THREAD,
                                     "uuid": "deadbeef-0000-4000-8000-000000000000"}}),
                encoding="utf-8")
            d2.selected_exact_session = Mock(return_value=False)
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(registry)}):
                with self.assertRaisesRegex(RuntimeError, "exact pinned session route"):
                    d2.verify_session_identity()

        d3 = object.__new__(Dispatch)
        d3.text = "continue in full"
        d3.phase = "prepare"
        d3.recovering = False
        d3.saw_text = Mock(return_value=False)
        d3.frame = Mock(side_effect=["retry_frame", "recovered_frame"])
        d3.verify_lane = Mock()
        d3.verify_tier = Mock(return_value="paid")
        d3.reloaded = Mock(return_value=True)
        d3.reestablish_if_reloaded = Mock(return_value=True)
        self.assertEqual(d3.verify_draft("initial_frame"), "recovered_frame")
        d3.reestablish_if_reloaded.assert_called_once_with("draft-verify")

    def test_mode_c_and_r20_claim_fault_leaves_cursor_unadvanced_and_alerts_once(self):
        receipts = {watch.BURN_QUEUE: {"created_at": "2026-11-24T00:00:00+00:00", "body": "b"}}
        posted = Mock()
        write = Mock()
        known = {"cursor-100.json"}

        def flaky_api(url, **_kwargs):
            if "page=2" in url:
                raise RuntimeError("HTTP 403 rate limit exceeded")
            return [{"id": 200 + i, "user": {"id": watch.OWNER_ID}, "body": "ok"} for i in range(100)]

        with patch.object(watch, "api", side_effect=flaky_api), \
             patch.object(watch, "checkpoint", write), \
             patch.object(watch, "issue_comment", posted):
            watch.run_burn(receipts, known)
        written_names = [call.args[0] for call in write.call_args_list]
        self.assertFalse(any(name.startswith("cursor-") for name in written_names))
        self.assertEqual(len(written_names), 1)
        self.assertTrue(written_names[0].startswith("canary-fault-"))
        self.assertIn("canary FAILED: claim-loop fault", posted.call_args.args[0])
        # Rate-limited: a second failure with the same signature in the same hour does not repost.
        with patch.object(watch, "api", side_effect=flaky_api), \
             patch.object(watch, "checkpoint", Mock()), \
             patch.object(watch, "issue_comment", posted):
            watch.run_burn(receipts, known)
        self.assertEqual(posted.call_count, 1)

    def test_mode_d_foreground_blocker_keeps_claim_unspent_and_retries_when_clear(self):
        now = datetime(2026, 11, 25, 6, 30, tzinfo=timezone.utc)
        comment = {
            "id": 995501,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T06:20:00Z",
            "body": "RESTART DISPATCH\nLane: Lane 1\nAction for the runner: \"continue in full\"",
        }
        known = set()
        write = Mock(side_effect=lambda name, _data: known.add(name))
        posted = Mock(return_value={"queue_issue": 900001})
        execute = Mock(return_value=0)
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.SESSIONS[watch.THREAD][0])
            runtime_env = {"LOCALAPPDATA": tmp, "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}
            with patch.dict("os.environ", runtime_env), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=(1049510, 12304, "Windows Security")), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(known, now=now))
            execute.assert_not_called()
            self.assertFalse(any(n.startswith("claim-dyn-") for n in known))
            self.assertTrue(any(n.startswith("foreground-blocked-") for n in known))
            self.assertIn("Windows Security", posted.call_args.args[0])
            with patch.dict("os.environ", runtime_env), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(known, now=now))
            execute.assert_called_once()
            self.assertIn("claim-dyn-995501-30cf9748.json", known)

    def test_foreground_blocker_and_edge_paths_hermetic(self):
        self.assertTrue(dispatch.composer_unchanged(None, None))
        self.assertFalse(dispatch.composer_unchanged(b"short", b"other"))
        with patch.object(watch.os, "name", "posix"):
            self.assertIsNone(watch.foreground_blocker())
        known = set()
        with patch.object(watch, "checkpoint", Mock()) as cp, patch.object(watch, "issue_comment", Mock()) as ic:
            self.assertTrue(watch.report_foreground_blocked(known, 1, "t", (10, 20, "Windows Security")))
            self.assertFalse(watch.report_foreground_blocked(known, 1, "t", (10, 20, "Windows Security")))
            self.assertEqual(cp.call_count, 1)
            self.assertEqual(ic.call_count, 1)

        # Also prove real SendExecutor.send() + send_draft()-style caret-only frame change succeeds on object.__new__(Dispatch)
        base_img = Image.new("RGB", (920, 192))
        if hasattr(base_img, "paste") and hasattr(base_img, "resize"):
            # PIL present (Py3.14): verify Image objects directly as well
            caret_img = base_img.copy()
            for y in range(55, 80):
                caret_img.putpixel((157, y), (240, 240, 240))
            self.assertTrue(dispatch.composer_unchanged(base_img, caret_img))

        d = object.__new__(dispatch.Dispatch)
        d.standing = True
        d.thread = dispatch.SCM_THREAD
        d.text = dispatch.CONTINUATION
        d.send_deadline = float("inf")
        d.send_composer = self._rgb_crop([])
        d.verify_active_session = Mock()
        d.turn_running = Mock(return_value=False)
        d.click = Mock()
        caret_frame = Mock()
        caret_frame.crop = Mock(return_value=self._rgb_crop([(157, 55, 158, 80, 240)]))
        d.frame = Mock(return_value=caret_frame)
        d._consume_composer_write = Mock()
        d.send(dispatch.SEND, {"thread": dispatch.SCM_THREAD, "text": dispatch.CONTINUATION})
        d.click.assert_called_once()

    def test_utf8_bom_prefixed_dispatch_cancellation_and_pause_are_parsed(self):
        now = datetime(2026, 11, 25, 7, 0, tzinfo=timezone.utc)
        comment = {
            "id": 7155240387,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T06:52:00Z",
            "body": (
                "\ufeff## RESTART DISPATCH — SCMessenger — Episode SCM-STOP-1912 — Clause 7(c) FIRST RE-ROUTE\n\n"
                "**Lane:** SCMessenger (`2ae32937`).\n"
                "**Episode:** SCM-STOP-1912 (RE-ROUTE 1).\n"
                '**Action requested:** in-place restart only — exactly "continue in full".\n'
            ),
        }
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], dispatch.SCM_THREAD)
        self.assertEqual(parsed["text"], dispatch.CONTINUATION)

        cancel_bom = {
            "id": 7155240999,
            "user": {"id": watch.OWNER_ID},
            "body": "\ufeffOVERSIGHT CANCELLATION — episode SCM-STOP-1912 cancelled.",
        }
        self.assertTrue(watch.episode_closed([comment, cancel_bom], comment, parsed))

        with patch.object(watch, "api", return_value=[{"id": 7155999000, "user": {"id": watch.OWNER_ID}, "body": "\ufeffPAUSE"}]):
            self.assertEqual(watch.pause_requested(), 7155999000)

        with patch.object(runner, "api", side_effect=RuntimeError("unexpected blob read")):
            self.assertIsNone(runner.approved({"id": 1, "user": {"id": watch.OWNER_ID}, "body": "\ufeffother"}, now))
            with self.assertRaisesRegex(RuntimeError, "unexpected blob read"):
                runner.approved({
                    "id": 2,
                    "user": {"id": watch.OWNER_ID},
                    "body": "\ufeffVISION-DISPATCH dispatch/laptop-driver/inbox/a.json " + ("a" * 40),
                }, now)


class _ArrowCrop:
    def __init__(self, size, pixels_bytes=b"same"):
        self.size = size
        self._bytes = pixels_bytes

    def convert(self, _mode):
        return self

    def point(self, _fn):
        return self

    def getbbox(self):
        return (10, 10, 42, 42)

    def tobytes(self):
        return self._bytes


class _ArrowFrame:
    def __init__(self, size=(1800, 1131)):
        self.size = size

    def crop(self, _region):
        return _ArrowCrop(self.size)


class ParkedDispatchIsTerminalTests(unittest.TestCase):
    """Measured 2026-11-28 10:26 on #843: one dispatch parked six times in 32 s."""

    def test_a_claimed_dispatch_is_settled(self):
        self.assertTrue(watch.claim_settled({"claim-dyn-1-a.json"}, "dyn-1-a"))

    def test_a_parked_dispatch_is_settled(self):
        known = {"parked-dyn-1-a-no-prompt-registered.json"}
        self.assertTrue(watch.claim_settled(known, "dyn-1-a"))

    def test_a_dispatch_with_nothing_recorded_is_still_claimable(self):
        self.assertFalse(watch.claim_settled({"claim-dyn-2-b.json"}, "dyn-1-a"))
        self.assertFalse(watch.claim_settled(None, "dyn-1-a"))


class MonitorDrainAndStagedCarrierTests(unittest.TestCase):
    """Ask 2 incremental ETag 304 polling, back-to-back drain, 3-timestamp SLA, and staged carriers."""

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def test_monitor_state_maps_ignore_corrupt_non_dictionary_values(self):
        for value in ("not-a-map", ["also-not-a-map"], 1):
            with self.subTest(value=value):
                state = {"comments_by_id": value,
                         "standing_restarts": value,
                         "liveness_restarts": value}
                for key in state:
                    self.assertEqual(watch._monitor_state_map(state, key), {})

    def test_sync_issue_comments_uses_since_watermark_and_etag_304_zero_quota(self):
        comments_payload = [
            {
                "id": 7158410813,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-25T09:29:53Z",
                "updated_at": "2026-11-25T09:29:53Z",
                "body": "later",
            },
            {
                "id": 7158410915,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-25T09:29:53Z",
                "updated_at": "2026-11-25T09:29:53Z",
                "body": "PAUSE",
            },
        ]
        seen = []

        def fake_conditional(endpoint, etag=None):
            seen.append((endpoint, etag))
            if len(seen) == 1:
                return comments_payload, None
            if len(seen) == 2:
                return comments_payload, '"etag-1"'
            return watch._NOT_MODIFIED, etag

        with tempfile.TemporaryDirectory() as tmp:
            # U1: a tick has no bus until one is designated. This test isolates
            # the record, so it also designates the queue it reads; a missing
            # record is the fail-closed case pinned in test_freebuff_queue.
            (Path(tmp) / "queue.json").write_text(
                json.dumps({"current": 993, "history": [844]}), encoding="utf-8")
            state_path = Path(tmp) / "monitor.json"
            old_stats = dict(watch._POLL_STATS)
            watch._POLL_STATS["requests"] = 0
            watch._POLL_STATS["conditional_304s"] = 0
            try:
                with patch.dict("os.environ", {
                        # Isolate the R6 filing ledger too: under the coverage
                        # battery sys.argv is not unittest, so an unisolated
                        # test shares the live ledger and a prior run's id
                        # suppresses this post.
                        "HARNESS_DRIVER_WATCH_DIR": tmp,
                        "HARNESS_DRIVER_MONITOR_STATE": str(state_path),
                        # A unit test must never rotate or post on the real queue.
                        "HARNESS_FREEBUFF_QUEUE_STATE": str(Path(tmp) / "queue.json")}), \
                        patch.object(watch, "_http_get_conditional", side_effect=fake_conditional):
                    first = watch._sync_issue_comments(since_floor="2026-11-24T00:20:00Z")
                    self.assertEqual([item["id"] for item in first], [7158410813, 7158410915])
                    # Same-second watermark keeps 09:29:53Z and sets ETag on the next poll.
                    second = watch._sync_issue_comments(since_floor="2026-11-24T00:20:00Z")
                    self.assertEqual(len(second), 2)
                    self.assertIn("since=2026-11-25T09:29:53Z", seen[1][0])
                    # Third poll hits HTTP 304 Not Modified without changing cache.
                    third = watch._sync_issue_comments(since_floor="2026-11-24T00:20:00Z")
                    self.assertEqual(len(third), 2)
                    self.assertEqual(seen[2][1], '"etag-1"')
                    self.assertEqual(watch._POLL_STATS["requests"], 3)
                    self.assertEqual(watch._POLL_STATS["conditional_304s"], 1)
                    # pause_requested reuses the 304 cache without issuing non-conditional calls.
                    self.assertEqual(watch.pause_requested(), 7158410915)
                    self.assertEqual(watch._POLL_STATS["conditional_304s"], 2)
                    with patch.object(watch, "post_queue_comment",
                                      return_value={"id": 999}) as posted:
                        watch.issue_comment("test invalidates etag")
                    posted.assert_called_once()
                    saved = json.loads(state_path.read_text(encoding="utf-8"))
                    self.assertIsNone(saved["comments_etag"])
                    self.assertEqual(saved["comments_watermark"], "2026-11-25T09:29:53Z")
            finally:
                watch._POLL_STATS.clear()
                watch._POLL_STATS.update(old_stats)

    def test_validate_receipts_uses_monitor_state_cache_after_cold_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "monitor.json"
            api_calls = []

            def fake_api(endpoint):
                api_calls.append(endpoint)
                num = int(endpoint.rsplit("/", 1)[1])
                return {
                    "id": num,
                    "user": {"id": watch.OWNER_ID},
                    "created_at": "2026-11-23T06:55:00Z",
                    "body": watch.RECEIPTS[num],
                    "issue_url": "https://api.github.com/repos/Treystu/harness/issues/684",
                }

            with patch.dict("os.environ", {"HARNESS_DRIVER_MONITOR_STATE": str(state_path)}), \
                    patch.object(watch, "api", side_effect=fake_api):
                first = watch.validate_receipts()
                self.assertEqual(len(first), len(watch.RECEIPTS))
                self.assertEqual(len(api_calls), len(watch.RECEIPTS))
                second = watch.validate_receipts()
                self.assertEqual(set(second), set(watch.RECEIPTS))
                self.assertEqual(len(api_calls), len(watch.RECEIPTS))

    def test_parse_live_dispatches_bigenergyco_agensi_lane1_and_burn_window(self):
        now = datetime(2026, 11, 25, 11, 30, tzinfo=timezone.utc)
        bec = {
            "id": 7158410813,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T09:29:53Z",
            "body": (
                "## RESTART DISPATCH \u2014 BigEnergyCo, episode BURN-20261124-BEC\n\n"
                "Runner action requested: in-place restart of BigEnergyCo only. "
                "The lane sits staged with its /mission carrier + Start showing after turn 15. "
                "Resume -> Start on the staged carrier.\n"
            ),
        }
        agensi = {
            "id": 7158410915,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T09:29:53Z",
            "body": (
                "## RESTART DISPATCH \u2014 Agensi, episode BURN-20261124-AGENSI\n\n"
                "Runner action requested: in-place restart of Agensi only "
                "(Agensi Skills Local, session 26646448, 'Agensi Lane Queue Executi'). "
                "Resume -> Start on the staged carrier.\n"
            ),
        }
        lane1 = {
            "id": 7159142905,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T10:02:32Z",
            "body": (
                "OVERSIGHT RESTART DISPATCH \u2014 Lane 1 \u2014 Episode L1-STOP-1064\n\n"
                "Action for the runner alone: in-place restart only \u2014 "
                'exactly "continue in full"; never a duplicate session.\n'
            ),
        }
        burn = {
            "id": 7159999001,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T10:15:00Z",
            "body": (
                "BURN WINDOW DISPATCH \u2014 SCMessenger Audit\n"
                'Action for the runner: "continue in full"\n'
            ),
        }
        p_bec = watch.parse_dynamic_dispatch(bec, now=now)
        p_ag = watch.parse_dynamic_dispatch(agensi, now=now)
        p_l1 = watch.parse_dynamic_dispatch(lane1, now=now)
        p_burn = watch.parse_dynamic_dispatch(burn, now=now)
        self.assertEqual((p_bec["thread"], p_bec["mode"]), ("0d7e2f37", "staged-resume"))
        self.assertEqual((p_ag["thread"], p_ag["mode"]), ("26646448", "staged-resume"))
        self.assertEqual((p_l1["thread"], p_l1["mode"]), (watch.THREAD, "continuation"))
        self.assertEqual((p_burn["thread"], p_burn["mode"]), ("0319b9f6", "continuation"))

    def test_run_burn_drains_multiple_dispatches_back_to_back_without_idle_gap(self):
        comments = [
            {
                "id": 7158410813,
                "user": {"id": watch.OWNER_ID},
                "created_at": recent_stamp(20),
                "body": "## RESTART DISPATCH \u2014 BigEnergyCo\nRunner action requested: Resume -> Start on the staged carrier.",
            },
            {
                "id": 7159142905,
                "user": {"id": watch.OWNER_ID},
                "created_at": recent_stamp(5),
                "body": 'OVERSIGHT RESTART DISPATCH \u2014 Lane 1\nAction for the runner alone: "continue in full"',
            },
        ]
        executed = []

        def fake_execute(out, item, mission, digest, bystanders, outcome=None):
            executed.append((item, mission["thread"], mission.get("phases"), mission["phase_timeout"], mission["filed_at"]))
            if outcome is not None:
                outcome["state"] = "verified running"
            return 0

        receipts = {watch.BURN_QUEUE: {"created_at": "2026-11-24T00:00:00+00:00", "body": "queue"}}
        known = set()
        posted = []
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, *(watch.SESSIONS[t][0] for t in ("0d7e2f37", watch.THREAD)))
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                    patch.object(watch, "api", return_value=comments), \
                    patch.object(watch, "guard_approval", Mock()), \
                    patch.object(watch, "desktop_idle", lambda: True), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "issue_comment", side_effect=posted.append), \
                    patch.object(watch, "advance_cursor", Mock()), \
                    runtime_present(), \
                    patch.object(watch, "execute", side_effect=fake_execute):
                watch.run_burn(receipts, known)
        self.assertEqual(len(executed), 2)
        self.assertEqual(executed[0][1], "0d7e2f37")
        self.assertEqual(executed[0][2], ("search", "query", "select", "vision-resume"))
        self.assertEqual(executed[0][3], 480)
        self.assertEqual(executed[1][1], watch.THREAD)
        self.assertIsNone(executed[1][2])
        # Each claim acks before its input and files its result, and the two
        # dispatches drain with nothing between them (pickup discipline: ack on
        # claim, no idle gap, three stamps per verdict).
        self.assertEqual(len(posted), 4)
        self.assertIn("ack #7158410813", posted[0])
        self.assertIn("result #7158410813", posted[1])
        self.assertIn("ack #7159142905", posted[2])
        self.assertIn("result #7159142905", posted[3])
        for verdict in (posted[1], posted[3]):
            self.assertIn(", claimed ", verdict)
            self.assertIn(", completed ", verdict)

    def test_a_raising_burn_attempt_still_discharges_and_counts(self):
        """A5: an attempt that ran the driver and raised is still an attempt.

        Measured 2026-12-05: the burn path called ``store_outcome`` only on the
        branch that returned normally, so an interlock or a parked claim left
        the lease held until its TTL and never reached ``failed_attempt`` - the
        counter that makes the designed cap real. The discharge now happens for
        every outcome, including the two raise paths.
        """
        comments = [
            {
                "id": 7158410813,
                "user": {"id": watch.OWNER_ID},
                "created_at": recent_stamp(20),
                "body": "## RESTART DISPATCH \u2014 BigEnergyCo\nRunner action requested: Resume -> Start on the staged carrier.",
            },
            {
                "id": 7159142905,
                "user": {"id": watch.OWNER_ID},
                "created_at": recent_stamp(5),
                "body": 'OVERSIGHT RESTART DISPATCH \u2014 Lane 1\nAction for the runner alone: "continue in full"',
            },
        ]
        # A live window (inside the queue's three hours) so the burn loop - not
        # the end-of-window drain - is the path under test.
        receipts = {watch.BURN_QUEUE: {"created_at": datetime.now(timezone.utc).isoformat(),
                                      "body": "queue"}}
        known = set()
        lease = Mock(name="lease")
        discharged = []
        claims = []

        def claim(item, dispatch_id, thread):
            claims.append(item)
            return True, "", False, lease

        def raising_execute(out, item, mission, digest, bystanders, outcome=None):
            raise RuntimeError("the driver could not be reached")

        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, *(watch.SESSIONS[t][0] for t in ("0d7e2f37", watch.THREAD)))
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                    patch.object(watch, "api", return_value=comments), \
                    patch.object(watch, "guard_approval", Mock()), \
                    patch.object(watch, "require_driver_runtime", Mock()), \
                    patch.object(watch, "desktop_idle", lambda: True), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "issue_comment", Mock()), \
                    patch.object(watch, "advance_cursor", Mock()), \
                    patch.object(watch, "store_claim", side_effect=claim), \
                    patch.object(watch, "store_outcome",
                                 side_effect=lambda *args, **kwargs: discharged.append((args, kwargs))), \
                    runtime_present(), \
                    patch.object(watch, "execute", side_effect=raising_execute):
                watch.run_burn(receipts, known)
        self.assertTrue(claims, "the burn loop claimed a duty")
        self.assertEqual(len(discharged), 1, "the raised attempt must discharge")
        args, kwargs = discharged[0]
        self.assertIs(args[0], lease, "the claim's own lease is discharged")
        self.assertIn(args[1], claims, "the discharged item is the claimed duty")
        self.assertEqual(args[2], "failed")
        self.assertIn("parked after claim", kwargs.get("detail", ""))

    def test_claimable_excludes_claimed_and_alerts_stale_pickup_over_300s(self):
        now = datetime(2026, 11, 25, 11, 30, tzinfo=timezone.utc)
        comments = [
            {
                "id": 7158000001,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-25T09:00:00Z",
                "body": 'RESTART DISPATCH - SCMessenger\nAction for the runner: "continue in full"',
            },
            {
                "id": 7159142905,
                "user": {"id": watch.OWNER_ID},
                "created_at": "2026-11-25T10:02:32Z",
                "body": 'OVERSIGHT RESTART DISPATCH \u2014 Lane 1\nAction for the runner alone: "continue in full"',
            },
        ]
        known = {"claim-dyn-7158000001-2ae32937.json"}
        posted = []
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, *(watch.SESSIONS[t][0] for t in ("2ae32937", watch.THREAD)))
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                    patch.object(watch, "api", return_value=comments), \
                    patch.object(watch, "guard_approval", Mock()), \
                    patch.object(watch, "desktop_idle", lambda: False), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "issue_comment", side_effect=posted.append), \
                    patch.object(watch, "advance_cursor", Mock()), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    runtime_present():
                result = watch.poll_dynamic_dispatches(known, now=now)
                self.assertEqual(result, "deferred")
                self.assertEqual(watch.LAST_SCAN["claimable"], 1)
                self.assertTrue(any("pickup SLA ALERT on #7159142905" in msg for msg in posted))
                before_count = sum(1 for msg in posted if "pickup SLA ALERT" in msg)
                watch.report_stale_pickup(known, 7159142905, watch.THREAD, 600, "waiting for owner desktop idle")
                after_count = sum(1 for msg in posted if "pickup SLA ALERT" in msg)
                self.assertEqual(before_count, after_count)

    def test_runner_execute_posts_three_timestamps_and_pickup_latency(self):
        comments_posted = []

        def fake_api(_endpoint, method="GET", body=None):
            if method == "POST":
                comments_posted.append(body["body"])
                return {"id": len(comments_posted), "html_url": "https://example.test/c"}
            return {"id": 7158410813, "user": {"id": runner.OWNER_ID}, "body": "## RESTART DISPATCH"}

        fake_win = Mock()
        fake_win.handle = 123
        fake_win.api.foreground.return_value = 999
        fake_win.api.title_of.return_value = "Editor"
        fake_win.pid.return_value = 456
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dyn-7158410813-0d7e2f37"
            out.mkdir()
            with patch.object(runner, "api", side_effect=fake_api), \
                    patch.object(runner, "FreeBuffWindow", return_value=fake_win), \
                    patch.object(runner, "capture_set", return_value={}), \
                    patch.object(runner, "observe_bystander", return_value=runner.BYSTANDER_IDLE), \
                    patch.object(runner, "run_phases", return_value=True), \
                    patch.object(runner, "activate_exact", return_value=True), \
                    patch.object(runner, "publish", return_value=["https://example.test/e"]), \
                    patch.object(runner.claim_receipt, "gate",
                                 lambda pin, home=None: (True, "", "")):
                rc = runner.execute(out, "dyn-7158410813-0d7e2f37", {
                    "thread": "0d7e2f37",
                    "dispatch": 7158410813,
                    "standing": True,
                    "filed_at": "2026-11-25T09:29:53Z",
                }, "abc", ())
        self.assertEqual(rc, 0)
        self.assertIn("filed 2026-11-25T09:29:53Z, claimed ", comments_posted[0])
        self.assertIn("Timestamps: filed 2026-11-25T09:29:53Z, claimed ", comments_posted[1])
        self.assertIn(", completed ", comments_posted[1])
        self.assertIn("pickup ", comments_posted[1])

    def test_resume_vision_mission_staged_arrow_and_post_send_reveal_cure(self):
        with tempfile.TemporaryDirectory() as tmp:
            phase_dir = Path(tmp) / "vision-resume"
            phase_dir.mkdir()
            surface = _Surface(
                stops=[False, False, True, True],
                labels={"Resume mission": (900, 700)},
                missing="Start mission",
                reading="/mission Burn Queue",
            )
            surface.output = phase_dir
            surface.thread = "0d7e2f37"
            surface.label = "BigEnergyCo"
            surface.allow_navigation = True
            surface.post_send = False
            surface.frame = lambda _step: _ArrowFrame()
            surface.settle_view = lambda _step: _ArrowFrame()
            surface.choose = lambda *_args, **_kwargs: "resume"
            def _locate(step, _frame, label, _region, **kwargs):
                if label == "Start mission":
                    raise RuntimeError(f"{step}: exact OCR label {label!r} was not verified")
                pt = [900, 700]
                return (pt, (840, 685, 960, 715)) if kwargs.get("with_bounds") else pt
            surface.locate_exact_text = _locate
            surface._submit_staged_carrier_arrow = lambda f, s: Dispatch._submit_staged_carrier_arrow(surface, f, s)
            identity_calls = []
            surface.verify_session_identity = lambda: identity_calls.append(surface.post_send)
            with patch.object(dispatch.time, "sleep"), \
                    patch.object(dispatch, "composer_unchanged", return_value=True):
                Dispatch.resume_vision_mission(surface)
            self.assertEqual(surface.acts, ["BigEnergyCo Resume mission", "BigEnergyCo staged mission start arrow"])
            self.assertEqual(identity_calls, [False, False, False, True])
            self.assertTrue((phase_dir.parent / "harness-freebuff-0d7e2f37-staged-start-20261122.json").is_file())

            # Post-send SCM_THREAD identity check runs scroll-only reveal_lane_row(step="post-send-reveal-lane").
            scm = object.__new__(Dispatch)
            scm.thread = dispatch.SCM_THREAD
            scm.project = "SCMessenger"
            scm.label = "SCMessenger"
            scm.standing = True
            scm.phase = "send"
            scm.post_send = True
            scm.routes = lambda: []
            scm.audit = Mock()
            scm.reveal_lane_row = Mock()
            scm.selected_exact_session = Mock(side_effect=[False, True])
            with patch.dict(dispatch.PINNED_UUIDS, {dispatch.SCM_THREAD: "2ae32937-uuid"}):
                scm.verify_session_identity()
            scm.reveal_lane_row.assert_called_once_with(step="post-send-reveal-lane")
            self.assertEqual(scm.selected_exact_session.call_count, 2)

            # Non-SCM reveal_lane_row accepts session_candidates under project heading (BigEnergyCo).
            bec = object.__new__(Dispatch)
            bec.thread = "0d7e2f37"
            bec.label = "BigEnergyCo"
            bec.project = "BigEnergyCo"
            bec.audit = Mock()
            bec.scroll_sidebar_to_top = lambda: _ArrowFrame()
            bec.settled_roster = Mock(return_value=(
                _ArrowFrame(),
                [{"text": "B BigEnergyCo", "y": 200}, {"text": "BigEnergyCo Full Burne", "y": 230}],
            ))
            _, rows = bec.reveal_lane_row()
            self.assertEqual(rows[1]["text"], "BigEnergyCo Full Burne")


class LiveNavigationCureTests(unittest.TestCase):
    """Step 2.5 cures for BigEnergyCo/Agensi sidebar navigation, glyph dedup, modal order, and clipped query readback."""

    def test_bigenergyco_full_title_disambiguates_six_sidebar_rows(self):
        self.assertEqual(dispatch.SESSIONS["0d7e2f37"][0], "BigEnergyCo Full Burndown")
        rows = [
            {"text": "B BigEnergyCo", "y": 100},
            {"text": "BigEnergyCo Full BU", "y": 130},
            {"text": "BigEnergyCo Audit Lant V", "y": 160},
            {"text": "BigEnergyCo Overnight BU", "y": 190},
            {"text": "BigEnergyCo Laptop Workt", "y": 220},
            {"text": "BigEnergyCo Github Bloat", "y": 250},
            {"text": "BigEnergyCo Burndown Str", "y": 280},
        ]
        scoped, heading = Dispatch.session_candidates(rows, dispatch.SESSIONS["0d7e2f37"][0], "BigEnergyCo")
        self.assertEqual([r["text"] for r in scoped], ["BigEnergyCo Full BU"])
        self.assertEqual(heading["text"], "B BigEnergyCo")

    def test_walk_session_list_deduplicates_icon_glyph_rivals_and_click_row_matches(self):
        d = object.__new__(Dispatch)
        d.thread = "26646448"
        d.label = "Agensi Lane Queue Executi"
        d.project = "Agensi Skills Local"
        d.audit = Mock()
        d.scroll_sidebar_to_top = Mock(return_value=_ArrowFrame())
        page9 = [{"text": "B Agensi Skills Local", "y": 100}, {"text": "Ra Agensi Lane Queue E", "y": 130}]
        page10 = [{"text": "B Agensi Skills Local", "y": 100}, {"text": "Agensi Lane Queue E", "y": 130}]
        d.settled_roster = Mock(side_effect=[
            (_ArrowFrame(), page9),
            (_ArrowFrame(), page10),
            (_ArrowFrame(), page9),
        ])
        d.expand_sections = Mock(side_effect=lambda _p, frame, rows, _prefix: (frame, rows, False))
        d.advance_sidebar = Mock(side_effect=[(_ArrowFrame(), True), (_ArrowFrame(), False)])
        d.click_exact_row = Mock()
        with patch.object(dispatch.time, "sleep"):
            ok = d.walk_session_list(pages=5)
        self.assertTrue(ok)
        d.click_exact_row.assert_called_once()
        # A sole clipped row is now picked on sight, so page 9's reading (which
        # carries the status glyph) is as valid a pick as page 10's; what must
        # hold is that the pick is THIS lane and nothing else.
        picked = d.click_exact_row.call_args.args[2]["text"]
        self.assertTrue(Dispatch.row_matches(picked, d.label), picked)
        self.assertIn(picked, {"Ra Agensi Lane Queue E", "Agensi Lane Queue E"})

    def test_identify_by_route_closes_search_before_scrolling_to_top(self):
        order = []
        d = object.__new__(Dispatch)
        d.thread = "26646448"
        d.label = "Agensi Lane Queue Executi"
        d.project = "Agensi Skills Local"
        d.audit = Mock()
        d.frame = lambda step: _ArrowFrame()
        d.ensure_search_closed = lambda frame: order.append("close") or frame
        d.scroll_sidebar_to_top = lambda steps=25: order.append(("top", steps)) or _ArrowFrame()
        d.settled_roster = Mock(return_value=(_ArrowFrame(), []))
        d.scroll_by = Mock(return_value=False)
        self.assertFalse(d.identify_by_route())
        self.assertEqual(order[0], "close")
        self.assertEqual(order[1], ("top", 25))

    def test_query_search_field_accepts_clipped_agensi_readback_but_rejects_foreign(self):
        d = object.__new__(Dispatch)
        d.thread = "26646448"
        d.label = "Agensi Lane Queue Executi"
        d.audit = Mock()
        d.locate_exact_text = Mock(return_value=[700, 200])
        d.act = Mock()
        d.frame = lambda _step: _ArrowFrame()
        d.read_lines = Mock(return_value=["Agensi Lane Queue E)"])
        with patch.object(dispatch.time, "sleep"):
            res = d.query_search_field(_ArrowFrame())
        self.assertIsNotNone(res)

        d.read_lines = Mock(return_value=["Continue the SCMessenger queue please"])
        with patch.object(dispatch.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "not typing over it"):
                d.query_search_field(_ArrowFrame(), attempts=1)


class Step3OvernightAndStandingTests(unittest.TestCase):
    """Step 3 fixes: 7176494509 L1-STOP routing, ghost Tab vs foreign Send-only, HTTP backoff, standing rule, #703."""

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def test_7176494509_l1_stop_header_and_subject_routes_to_lane1(self):
        comment = {
            "id": 7176494509,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-25T22:32:40Z",
            "body": (
                "RESTART DISPATCH — episode L1-STOP-1112 (oversight tick 1112, 2026-11-25T22:31:22Z)\n\n"
                "Lane 1 is PRESUMED STOPPED (Clause 6 GitHub-first detection).\n"
                'Runner action requested: in-place restart only — exactly "continue in full".\n'
            ),
        }
        now = datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc)
        parsed = watch.parse_dynamic_dispatch(comment, now=now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "restart")
        self.assertEqual(parsed["thread"], dispatch.THREAD)

        # Even without an episode tag in the banner, the opening "<Lane> is PRESUMED STOPPED" line resolves.
        no_ep = {
            "id": 7176494599,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-26T05:00:00Z",
            "body": (
                "RESTART DISPATCH — oversight check\n\n"
                "SCMessenger is PRESUMED STOPPED.\n"
                'Runner action requested: "continue in full".\n'
            ),
        }
        self.assertEqual(watch.parse_dynamic_dispatch(no_ep, now=now)["thread"], dispatch.SCM_THREAD)

    def test_runner_api_and_watch_http_retry_transient_github_outage(self):
        fail_eof = Mock(returncode=1, stdout="", stderr="unexpected end of JSON input\n")
        ok_resp = Mock(returncode=0, stdout='{"ok": true}', stderr="")
        with patch.object(runner.subprocess, "run", side_effect=[fail_eof, ok_resp]) as run_mock, \
             patch.object(runner.time, "sleep"):
            self.assertEqual(runner.api("repos/Treystu/harness/issues/295/comments"), {"ok": True})
        self.assertEqual(run_mock.call_count, 2)

        # Non-transient error (e.g. HTTP 422) does not spin retries.
        fail_422 = Mock(returncode=1, stdout="", stderr="gh: Invalid request (HTTP 422)")
        with patch.object(runner.subprocess, "run", return_value=fail_422) as run_mock, \
             patch.object(runner.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "HTTP 422"):
                runner.api("repos/Treystu/slow-lane-ledger/contents/x", method="PUT", body={"a": 1})
        self.assertEqual(run_mock.call_count, 1)

        # report_claim_fault tolerates secondary write failure during outage and frees fault name.
        known = set()
        with patch.object(watch, "checkpoint", side_effect=RuntimeError("unexpected end of JSON input")):
            self.assertFalse(watch.report_claim_fault(known, RuntimeError("boom")))
        self.assertEqual(known, set())

    def test_empty_autocomplete_tab_ghost_vs_real_foreign_draft_replaced(self):
        dim_img = Image.new("RGB", (1800, 1131), (40, 40, 40)) if hasattr(Image.new("RGB", (10, 10)), "paste") else None
        if dim_img is not None:
            self.assertFalse(dispatch.has_send_arrow_outline(dim_img))
            # Draw bright white 34x34 Send button in SEND_CONTROL (1480, 1043, 1535, 1100).
            bright_img = dim_img.copy()
            for x in range(1490, 1524):
                for y in range(1055, 1089):
                    bright_img.putpixel((x, y), (245, 245, 245))
            self.assertTrue(dispatch.has_send_arrow_outline(bright_img))

        # 1. Empty autocomplete ghost (no bright Send circle + '...tab' OCR) routes as 'empty' -> types continuation.
        d = object.__new__(Dispatch)
        d.recovering = False
        d.scoped_input = True
        d.standing = True
        d.thread = dispatch.SCM_THREAD
        d.label = "SCMessenger"
        d.text = dispatch.CONTINUATION
        d.audit = Mock()
        d.reestablish_if_reloaded = Mock(return_value=False)
        d.verify_lane = Mock()
        d.verify_tier = Mock(return_value="paid")
        d.turn_running = Mock(return_value=False)
        # The release cue is the composer's own words now: this lane's prompt
        # line is the ordinary one, so the send proceeds.
        d.lane_busy = Mock(return_value=(False, "the composer shows its ordinary prompt"))
        d.locate_placeholder = Mock(return_value=None)
        d.locate_exact_text = Mock(return_value=[670, 1020])
        d.read_lines = Mock(side_effect=[
            [],  # composer-expired-banner
            [],  # composer-staged-mission
            ["packetsfortheheldandgateditems...tab"],  # composer-written
            ["Tab"],  # composer-tab-hint
        ])
        d.yes = Mock()
        d.act = Mock()
        d.verify_draft = Mock()
        no_arrow_frame = Mock(size=(1800, 1131))
        no_arrow_frame.crop = Mock(return_value=_ArrowCrop((55, 57)))
        # Ensure getbbox() returns None when simulating no white circle:
        no_arrow_crop = Mock()
        no_arrow_crop.convert.return_value = no_arrow_crop
        no_arrow_crop.point.return_value = no_arrow_crop
        no_arrow_crop.getbbox.return_value = None
        no_arrow_frame.crop = Mock(return_value=no_arrow_crop)
        d.settle_view = Mock(return_value=no_arrow_frame)
        d.frame = Mock(return_value=no_arrow_frame)
        # A Mock frame cannot be measured, so the input locator (A14) is stubbed.
        d.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        with patch.object(dispatch.time, "sleep"):
            d.prepare_draft()
        self.assertEqual([c.args[0] for c in d.act.call_args_list], ["focus-verified-composer", "type-continuation"])

        # 2. Genuine foreign draft (F-COMPOSER-DRAFT-01): relay verbatim and
        # preserve byte-identical. No clear, no typing over it; the duty defers
        # instead of parking. The old Branch B replace path is gone.
        d2 = object.__new__(Dispatch)
        d2.recovering = False
        d2.scoped_input = True
        d2.standing = True
        d2.thread = dispatch.THREAD
        d2.label = "Lane 1"
        d2.project = "Harness"
        d2.text = dispatch.CONTINUATION
        d2.audit = Mock()
        d2.reestablish_if_reloaded = Mock(return_value=False)
        d2.verify_lane = Mock()
        d2.verify_tier = Mock(return_value="paid")
        d2.turn_running = Mock(return_value=False)
        d2.locate_placeholder = Mock(return_value=None)
        d2.locate_exact_text = Mock(side_effect=RuntimeError("no placeholder"))
        d2.read_lines = Mock(side_effect=[[], [], ["Investigate P1 calibration draft in detail"]])
        d2.relay_composer_text = Mock(return_value="investigatep1calibrationdraftindetail")
        d2.act = Mock()
        d2.verify_draft = Mock()
        arrow_frame = _ArrowFrame()
        d2.settle_view = Mock(return_value=arrow_frame)
        d2.frame = Mock(return_value=arrow_frame)
        d2.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        with patch.object(dispatch.time, "sleep"):
            with self.assertRaisesRegex(dispatch.Deferred, "composer-foreign-preserved"):
                d2.prepare_draft()
        d2.relay_composer_text.assert_called_once()
        self.assertEqual([c.args[0] for c in d2.act.call_args_list], [])
        preserved = [c.kwargs for c in d2.audit.append.call_args_list
                     if c.kwargs.get("step_id") == "composer-foreign-preserved"]
        self.assertEqual(len(preserved), 1)
        d2.verify_draft.assert_not_called()

    def test_poll_dynamic_dispatches_routes_antigravity_when_calibrated(self):
        now = datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)
        comment = {
            "id": 996001,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-26T07:55:00Z",
            "body": 'RESTART DISPATCH\nTarget: antigravity\nAction for the runner: "continue in full"\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            write = Mock()
            posted = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "antigravity_adapter_ready", return_value=True), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "_execute_antigravity", return_value="verified running (typed continuation)") as exec_ag:
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
            exec_ag.assert_called_once()
            self.assertIn("antigravity", posted.call_args.args[0])
            self.assertEqual([c.args[0] for c in write.call_args_list],
                             ["claim-dyn-996001-antigravity.json", "result-dyn-996001-antigravity.json"])

    def test_poll_standing_burndown_restarts_respects_stillness_stop_and_logs_after(self):
        now = datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "monitor.json"
            execute = Mock(return_value=0)
            cp = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp, "HARNESS_DRIVER_MONITOR_STATE": str(state_path)}), \
                 patch.object(watch, "pause_requested", return_value=None), \
                 patch.object(watch, "_sync_issue_comments", return_value=[]), \
                 patch.object(watch, "_standing_lane_still", return_value=True), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", cp), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                res = watch.poll_standing_burndown_restarts(
                    set(), control={"continuous_burndown": True, "watched_lanes": (dispatch.THREAD,), "from_file": True}, now=now,
                )
            self.assertTrue(res)
            self.assertTrue(execute.call_args.args[2]["skip_pre_ack"])
            # Cooldown recorded so an immediate follow-up tick does not re-fire.
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp, "HARNESS_DRIVER_MONITOR_STATE": str(state_path)}), \
                 patch.object(watch, "pause_requested", return_value=None), \
                 patch.object(watch, "_sync_issue_comments", return_value=[]), \
                 patch.object(watch, "execute", execute):
                res2 = watch.poll_standing_burndown_restarts(
                    set(), control={"continuous_burndown": True, "watched_lanes": (dispatch.THREAD,), "from_file": True},
                    now=now + watch.timedelta(minutes=5),
                )
            self.assertFalse(res2)
            self.assertEqual(execute.call_count, 1)

    def test_a_deferred_standing_attempt_is_retried_in_five_minutes_not_twenty(self):
        """A deferral is a wait: the lane released at +5 minutes is restarted then.

        Measured 2026-11-29 (standing-20261129-041835-315608d2): the send leg
        refused a lane that was mid-turn, which read as a park and cost the full
        twenty-minute cooldown even though the lane was released seconds later.
        """
        now = datetime(2026, 11, 29, 5, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "monitor.json"
            calls = []

            def execute(out, item, mission, digest, bystanders, outcome=None):
                calls.append(item)
                if outcome is not None:
                    outcome["state"] = "deferred: lane busy: the composer offers to queue"
                return 75

            control = {"continuous_burndown": True, "watched_lanes": (dispatch.THREAD,),
                       "from_file": True}
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_MONITOR_STATE": str(state_path)}), \
                 patch.object(watch, "pause_requested", return_value=None), \
                 patch.object(watch, "_sync_issue_comments", return_value=[]), \
                 patch.object(watch, "_standing_lane_still", return_value=True), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_standing_burndown_restarts(
                    set(), control=control, now=now))
                self.assertTrue(watch.poll_standing_burndown_restarts(
                    set(), control=control, now=now + watch.timedelta(minutes=5)))
            self.assertEqual(len(calls), 2)


NL = chr(10)
Q = chr(34)
S = chr(39)


class DispatchRefusalTests(unittest.TestCase):
    """A2: "present but not claimable" names its cause and stops repeating itself.

    Measured 2026-11-27: 85 ids filled every heartbeat's refusal list for three
    days - nearly all past the 24-hour claim bound - so the list could no longer
    be read as a queue. Among the four dispatches filed on 2026-11-26,
    7174526907 carries its instruction as "Requested runner action:", a shape the
    parser did not read at all.
    """

    def _comment(self, body, *, cid=7174526907, created="2026-11-25T21:02:24Z"):
        return {"id": cid, "user": {"id": watch.OWNER_ID}, "body": body,
                "created_at": created}

    def test_the_requested_runner_action_wording_is_read(self):
        comment = self._comment(
            "OVERSIGHT RESTART DISPATCH - Episode L1-STOP-1106" + NL + NL +
            "Lane 1 is PRESUMED STOPPED." + NL + NL +
            'Requested runner action: in-place restart only - exactly ' + Q +
            'continue in full' + Q + '; never a duplicate session, never ' +
            'model/settings changes.' + NL)
        parsed = watch.parse_dynamic_dispatch(
            comment, now=datetime(2026, 11, 25, 21, 30, tzinfo=timezone.utc))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["mode"], "continuation")

    def test_a_dispatch_with_no_instruction_line_is_named_no_instruction(self):
        comment = self._comment(
            "DISPATCH - scale to two tandem working lanes" + NL + NL +
            'Lane 1' + S + 's continuation rides the L1-STOP-1112 restart '
            "already routed." + NL,
            cid=7183653129, created="2026-11-26T05:37:18Z")
        self.assertEqual(
            watch.refusal_reason(comment,
                                 now=datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc)),
            "no-instruction")

    def test_a_dispatch_past_the_claim_bound_is_named_stale(self):
        comment = self._comment(
            "RESTART DISPATCH - Lane 1, episode L1-STOP-1106" + NL + NL +
            'Requested runner action: in-place restart only - exactly ' + Q +
            'continue in full' + Q + '.' + NL)
        self.assertEqual(
            watch.refusal_reason(comment,
                                 now=datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)),
            "stale-beyond-24h")

    def test_a_final_refusal_is_recorded_once_and_not_reported_twice(self):
        now = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
        comment = self._comment(
            "RESTART DISPATCH - Lane 1, episode L1-STOP-1106" + NL + NL +
            'Requested runner action: in-place restart only - exactly ' + Q +
            'continue in full' + Q + '.' + NL)
        known = set()
        with patch.dict("os.environ", {"LOCALAPPDATA": tempfile.gettempdir()}):
            with patch.object(watch, "api", return_value=[comment]):
                with patch.object(watch, "advance_cursor", Mock()):
                    with patch.object(watch, "execute", Mock()):
                        with patch.object(watch, "checkpoint", Mock()) as checkpoint, \
                             patch.object(watch, "issue_comment", Mock()):
                            unclaimed = {}
                            watch.poll_dynamic_dispatches(known, now=now, unclaimed=unclaimed)
                            self.assertEqual(unclaimed, {})
                            self.assertIn("refuse-dyn-7174526907.json",
                                          [c.args[0] for c in checkpoint.call_args_list])
                            checkpoint.reset_mock()
                            unclaimed = {}
                            watch.poll_dynamic_dispatches(known, now=now, unclaimed=unclaimed)
                            self.assertEqual(unclaimed, {})
                            self.assertNotIn("refuse-dyn-7174526907.json",
                                             [c.args[0] for c in checkpoint.call_args_list])

    def test_a_fresh_shape_refusal_is_still_named_by_reason(self):
        now = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
        comment = self._comment(
            "STEER DISPATCH - Lane 1" + NL +
            'Text for the runner to send into Lane 1' + S + 's session, '
            "verbatim: fix the driver." + NL,
            cid=7224000000, created="2026-11-27T09:50:00Z")
        with patch.dict("os.environ", {"LOCALAPPDATA": tempfile.gettempdir()}):
            with patch.object(watch, "api", return_value=[comment]):
                with patch.object(watch, "advance_cursor", Mock()):
                    with patch.object(watch, "checkpoint", Mock()), \
                         patch.object(watch, "issue_comment", Mock()):
                        unclaimed = {}
                        watch.poll_dynamic_dispatches(set(), now=now, unclaimed=unclaimed)
        self.assertEqual(unclaimed, {7224000000: "banner-names-no-restart"})


if __name__ == "__main__":
    unittest.main()

class CheckpointIdempotenceTests(unittest.TestCase):
    """Measured 2026-11-27: an existing marker 422d every tick and stopped claims."""

    def test_an_existing_checkpoint_is_updated_with_its_own_sha(self):
        calls = []

        def fake_api(path, method=None, body=None):
            calls.append((path, method, body))
            if method == "PUT" and "sha" not in (body or {}):
                raise RuntimeError("GitHub PUT failed for " + path
                                   + ': gh: Invalid request.' + chr(10) + chr(10)
                                   + '"sha" wasn' + "'t supplied. (HTTP 422)'")
            if method is None:
                return {"sha": "abc123"}
            return {"content": {"sha": "abc123"}}

        with patch.object(watch, "api", Mock(side_effect=fake_api)), \
                patch.object(watch, "_monitor_enabled", Mock(return_value=False)):
            watch.checkpoint("skip-dyn-1-lane.json", {"dispatch": 1})
        puts = [call for call in calls if call[1] == "PUT"]
        self.assertEqual(len(puts), 2)
        self.assertEqual(puts[-1][2]["sha"], "abc123")

    def test_an_unrelated_failure_is_still_raised(self):
        def fake_api(path, method=None, body=None):
            raise RuntimeError("GitHub PUT failed: gh: Bad credentials (HTTP 401)")

        with patch.object(watch, "api", Mock(side_effect=fake_api)), \
                patch.object(watch, "_monitor_enabled", Mock(return_value=False)):
            with self.assertRaises(RuntimeError):
                watch.checkpoint("skip-dyn-2-lane.json", {"dispatch": 2})


class CheckpointListingPaginationTests(unittest.TestCase):
    """Measured 2026-11-28: a truncated listing re-parked a settled dispatch."""

    def test_the_whole_ledger_is_read_from_the_tree_not_the_capped_listing(self):
        names = [f"f-{n}.json" for n in range(1500)]
        names.append("parked-dyn-7233867741-315608d2-no-prompt-registered.json")
        calls = []

        def fake_api(path, method=None, body=None):
            calls.append(path)
            if "/contents/" in path:
                leaf = watch.ROOT.rsplit("/", 1)[-1]
                return [{"name": "other", "type": "dir", "sha": "x"},
                        {"name": leaf, "type": "dir", "sha": "tree1"}]
            return {"tree": [{"path": name, "type": "blob"} for name in names]
                            + [{"path": "nested", "type": "tree"}]}

        with patch.object(watch, "api", Mock(side_effect=fake_api)), \
                patch.object(watch, "_monitor_enabled", Mock(return_value=False)):
            got = watch.checkpoints()
        self.assertEqual(len(got), 1501)
        self.assertIn("f-1499.json", got)
        self.assertIn("parked-dyn-7233867741-315608d2-no-prompt-registered.json", got)
        self.assertNotIn("nested", got)
        self.assertTrue(any("/git/trees/tree1" in call for call in calls))

    def test_the_monitor_path_keeps_every_tree_entry(self):
        state = {}
        names = [f"f-{n}.json" for n in range(1200)]

        def fake_api(path, method=None, body=None):
            if "/contents/" in path:
                leaf = watch.ROOT.rsplit("/", 1)[-1]
                return [{"name": leaf, "type": "dir", "sha": "tree1"}]
            return {"tree": [{"path": name, "type": "blob"} for name in names]}

        with patch.object(watch, "api", Mock(side_effect=fake_api)), \
                patch.object(watch, "_monitor_enabled", Mock(return_value=True)), \
                patch.object(watch, "_load_monitor_state", Mock(return_value=state)), \
                patch.object(watch, "_save_monitor_state", Mock()):
            got = watch.checkpoints()
        self.assertEqual(len(got), 1200)
        self.assertEqual(len(state["known_checkpoints"]), 1200)


class PinnedRuntimeHomeTests(unittest.TestCase):
    """G4: the watch executes a pinned home, so dev-tree dirtiness is not input.

    Twelve ticks refused on 2026-11-27 with "uncommitted changes under scripts/
    in the driver worktree" - each one a lane editing the cure it was about to
    test in the tree the watch runs from. The gate now reads the executing
    tree's own pin instead of the dev checkout's git state.
    """

    def _home(self, tmp_path, *, sha="a" * 40):
        from scripts import driver_runtime_home as home_mod
        root = Path(tmp_path) / "runtime"
        (root / "scripts").mkdir(parents=True)
        (root / "driver_core").mkdir(parents=True)
        (root / "scripts" / "windows_freebuff_watch.py").write_text("# watch\n", encoding="utf-8")
        (root / "driver_core" / "__init__.py").write_text("# core\n", encoding="utf-8")
        home_mod.write_pin(root, sha, source="test")
        return root

    def test_a_pinned_home_runs_without_reading_the_dev_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._home(tmp)
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(root)}), \
                 patch.object(watch, "_head_pair") as head_pair:
                self.assertEqual(watch.worktree_head(refresh=True), "a" * 40)
            head_pair.assert_not_called()

    def test_a_byte_drifting_from_the_pin_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._home(tmp)
            (root / "scripts" / "windows_freebuff_watch.py").write_text("# edited\n", encoding="utf-8")
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(root)}):
                self.assertIsNone(watch.worktree_head(refresh=True))
                detail = watch.head_refusal_detail()
            self.assertIn("does not match its pin", detail)
            self.assertIn("scripts/windows_freebuff_watch.py", detail)

    def test_install_pins_committed_bytes_and_ignores_a_dirty_source(self):
        import shutil
        import subprocess

        if shutil.which("git") is None:
            self.skipTest("deps: git is required to materialize a runtime home")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "dev"
            (source / "scripts").mkdir(parents=True)
            (source / "driver_core").mkdir(parents=True)
            (source / "scripts" / "windows_freebuff_watch.py").write_text("# committed\n", encoding="utf-8")
            (source / "driver_core" / "__init__.py").write_text("# committed\n", encoding="utf-8")
            for args in (("init", "-q"), ("add", "-A"), ("-c", "user.email=ci@example.invalid",
                                                          "-c", "user.name=ci", "commit", "-qm", "base")):
                subprocess.run(["git", "-C", str(source), *args], check=True,
                               capture_output=True, text=True)
            sha = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
            # The dev tree is dirty in exactly the way that used to refuse every tick.
            (source / "scripts" / "windows_freebuff_watch.py").write_text("# uncommitted\n", encoding="utf-8")

            from scripts import driver_runtime_home as home_mod
            pinned = home_mod.install(source, Path(tmp) / "home")

            self.assertEqual(pinned["sha"], sha)
            installed = (Path(tmp) / "home" / "scripts" / "windows_freebuff_watch.py").read_text(encoding="utf-8")
            self.assertEqual(installed, "# committed\n")
            self.assertEqual(home_mod.verify(Path(tmp) / "home"), (True, "matches the pin"))
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(Path(tmp) / "home")}):
                self.assertEqual(watch.worktree_head(), sha)


class StandingPromptRegistryClaimTests(unittest.TestCase):
    """G13's two claim-path obligations, at the seam that decides them."""

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def test_an_unregistered_lane_parks_named_and_no_input_is_sent(self):
        now = datetime(2026, 11, 28, 5, 0, tzinfo=timezone.utc)
        comment = {
            "id": 995801,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T04:55:00Z",
            "body": "RESTART DISPATCH\nLane: Lane 1\nAction for the runner: \"continue in full\"",
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp)  # a pinned home with no prompt registered
            write = Mock()
            posted = Mock()
            execute = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
        execute.assert_not_called()
        names = [call.args[0] for call in write.call_args_list]
        self.assertEqual(names, ["parked-dyn-995801-30cf9748-no-prompt-registered.json"])
        self.assertEqual(write.call_args.args[1]["state"], "parked: no-prompt-registered")
        self.assertIn("no-prompt-registered", posted.call_args.args[0])
        self.assertIn("No input was sent", posted.call_args.args[0])

    def test_the_prompt_file_reaches_the_child_and_the_verdict_carries_its_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            audit = AuditLog(output / "runner.jsonl")
            prompt = output / "prompt.txt"
            prompt.write_bytes(b"registered steer\n")
            fake = Mock(returncode=0)
            fake.communicate.return_value = ("", "")

            def popen(command, **kwargs):
                write_phase_send_receipt(command)
                return fake

            with patch.object(runner.subprocess, "Popen", side_effect=popen) as popen_mock:
                self.assertTrue(runner.run_phases(output, watch.THREAD, audit, ("send",),
                                                  standing=True, text_file=prompt))
            popen = popen_mock
            command = popen.call_args.args[0]
            self.assertIn("-TextFile", command)
            self.assertEqual(command[command.index("-TextFile") + 1], str(prompt))

    def test_claim_is_acked_immediately_and_the_verdict_carries_three_stamps(self):
        """Pickup discipline (7157864331): ack on claim, then filed/claimed/completed."""
        now = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
        comment = {
            "id": 996001,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T05:58:00Z",
            "body": "RESTART DISPATCH\nLane: Lane 1\nAction for the runner: \"continue in full\"",
        }
        order = []
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, "Lane 1")
            write = Mock()
            posted = Mock(side_effect=lambda text: order.append(("comment", text)))
            execute = Mock(side_effect=lambda *a, **k: order.append(("execute", "")) or 0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
        # The ack is the first word on the issue and it precedes any input.
        self.assertEqual(order[0][0], "comment")
        self.assertIn("ack #996001", order[0][1])
        # The claim stamp is wall-clock at claim (it is deliberately not the
        # injected `now`), so only its shape is pinned - a literal date here
        # failed the suite by turning over at midnight.
        stamp = r"claimed \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
        self.assertRegex(order[0][1], stamp)
        self.assertIn("filed 2026-11-28T05:58:00Z", order[0][1])
        self.assertEqual(order[1][0], "execute")
        verdict = [text for kind, text in order if kind == "comment" and "result #996001" in text]
        self.assertEqual(len(verdict), 1)
        for stamp in ("filed 2026-11-28T05:58:00Z", "pickup ", "execution "):
            self.assertIn(stamp, verdict[0])
        self.assertRegex(verdict[0], r", claimed \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
        self.assertRegex(verdict[0], r", completed \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
        saved = {call.args[0]: call.args[1] for call in write.call_args_list}
        self.assertIn("ack-dyn-996001-30cf9748.json", saved)

        result = saved["result-dyn-996001-30cf9748.json"]
        self.assertEqual(result["filed_at"], "2026-11-28T05:58:00Z")
        iso_stamp = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
        self.assertRegex(result["completed_at"], iso_stamp)
        # The stamps are wall-clock at claim; only the shape is asserted here.
        self.assertIsInstance(result["pickup_seconds"], int)
        self.assertGreaterEqual(result["pickup_seconds"], 0)
        # Wall-clock seconds, so sub-second work can cross a second boundary
        # (this assertion was exact and flaked 2 runs in 3 on 2026-12-01). The
        # shape is the contract: seconds, not a stall.
        self.assertIn(result["execution_seconds"], (0, 1))
        self.assertRegex(result["claimed_at"], iso_stamp)

    def test_an_unstamped_claim_receipt_is_refused_before_input(self):
        """Item 13: a claim that cannot prove its pin is refused by name, never run.

        Measured 2026-12-02 on ``dyn-7270029324-f90f01e9``: the claim executed
        with a receipt of ``{dispatch, thread, sha256, at}`` and no pin, so it
        could not be proven against the live pin. The refusal lands before any
        input exists, and the receipt is read back from the ledger - not trusted
        from memory - so a park or a false-idle surface read cannot launder it.
        """
        now = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
        comment = {
            "id": 996002,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T05:58:00Z",
            "body": "RESTART DISPATCH\nLane: Lane 1\nAction for the runner: \"continue in full\"",
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, "Lane 1")
            write = Mock()
            posted = Mock()
            execute = Mock(return_value=0)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", write), \
                 patch.object(watch, "issue_comment", posted), \
                 patch.object(watch, "advance_cursor", Mock()), \
                 patch.object(watch, "read_checkpoint",
                              lambda name: {"dispatch": 996002, "thread": "30cf9748"}), \
                 patch.object(watch.claim_receipt, "verify", _REAL_VERIFY), \
                 patch.object(watch, "_claim_store",
                              lambda: watch.driver_state_store.Store(
                                  root=Path(tmp) / "claim-state", sha="0" * 40)), \
                 runtime_present(), \
                 patch.object(watch, "execute", execute):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
        execute.assert_not_called()
        refusals = [call.args[0] for call in posted.call_args_list
                    if call.args and "refused before input" in call.args[0]]
        self.assertEqual(len(refusals), 1)
        self.assertIn("claim-receipt-unstamped", refusals[0])
        self.assertIn("No input was sent", refusals[0])
        saved = {call.args[0]: call.args[1] for call in write.call_args_list}
        self.assertIn("parked-dyn-996002-30cf9748-claim-receipt-unstamped.json", saved)


class ActivityGuardAttributionTests(unittest.TestCase):
    """G1: the driver's own input is not owner activity, and hold is not park."""

    def setUp(self):
        watch.reset_driver_input()
        self.addCleanup(watch.reset_driver_input)

    def test_the_drivers_own_input_is_never_owner_activity(self):
        watch.note_driver_input(1_000)
        self.assertTrue(watch.input_is_the_drivers(1_000))
        # SendInput can land a few ms after the stamp the driver took.
        self.assertTrue(watch.input_is_the_drivers(1_900))
        # A genuinely later owner event is not ours.
        self.assertFalse(watch.input_is_the_drivers(4_000))

    def test_without_any_driver_input_nothing_is_attributed(self):
        self.assertFalse(watch.input_is_the_drivers(1_000))

    def test_a_held_episode_resumes_after_the_quiet_window(self):
        states = iter([False, False, True])
        sleeps, now = [], [0.0]

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        self.assertTrue(watch.wait_for_quiet_window(
            idle=lambda: next(states), sleep=sleep, clock=lambda: now[0]))
        self.assertEqual(len(sleeps), 2)

    def test_a_wait_past_the_limit_parks_with_the_named_label(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        self.assertFalse(watch.wait_for_quiet_window(
            limit_seconds=11, idle=lambda: False, sleep=sleep, clock=lambda: now[0]))

    def _owner(self):
        class _Audit:
            def __init__(self):
                self.records = []

            def append(self, kind, **fields):
                self.records.append(dict(kind=kind, **fields))

        return type("Owner", (), {"audit": _Audit()})()

    def test_the_dispatch_holds_before_input_instead_of_parking_at_once(self):
        owner = self._owner()
        with patch.object(watch, "wait_for_quiet_window", return_value=True) as hold:
            Dispatch.hold_for_owner(owner, "send", "before input")
        hold.assert_called_once_with()
        self.assertEqual(owner.audit.records[0]["kind"], "hold")
        self.assertEqual(owner.audit.records[0]["step_id"], "send")

    def test_a_timed_out_hold_parks_naming_the_reason(self):
        owner = self._owner()
        with patch.object(watch, "wait_for_quiet_window", return_value=False):
            with self.assertRaises(RuntimeError) as raised:
                Dispatch.hold_for_owner(owner, "send", "before input")
        self.assertIn("held for owner activity, timed out", str(raised.exception))


class _RendererUser:
    """The two user32 entry points the renderer helpers read."""

    def __init__(self, live):
        self.live = set(live)
        self.posts = []

    def GetAncestor(self, handle, kind):
        return 999 if handle in self.live else 0

    def PostMessageW(self, handle, message, wparam, lparam):
        self.posts.append((handle, message, wparam))
        return True


class _RendererAudit:
    def __init__(self):
        self.records = []

    def append(self, kind, **fields):
        self.records.append(dict(kind=kind, **fields))


class RendererReacquisitionTests(unittest.TestCase):
    """G3: a stale handle is re-acquired once and the operation resumes."""

    def _owner(self, user, renderer_point=None):
        owner = object.__new__(Dispatch)
        owner.user = user
        owner.audit = _RendererAudit()
        owner.label = "FreeBuff"
        owner.text = "hi"
        owner.thread = "lane"
        owner.scoped_input = False
        owner.standing = True
        owner.composer_renderer = None
        owner.composer_point = (10, 20)
        owner.composer_size = (100, 40)
        owner.search_renderer = None
        owner.search_point = (5, 5)
        owner.search_size = (100, 20)
        owner.require_foreground = lambda: 999
        owner.renderer_point = renderer_point or (lambda params: (222, 0, 0))
        return owner

    def test_stale_composer_renderer_posts_nothing(self):
        user = _RendererUser({222})
        owner = self._owner(user)
        owner.composer_renderer = 111
        with self.assertRaisesRegex(RuntimeError, "renderer is no longer available"):
            owner._type_text_impl(None, {"text": owner.text})
        self.assertEqual(user.posts, [])
        self.assertEqual(owner.composer_renderer, 111)

    def test_live_composer_renderer_posts_each_character(self):
        user = _RendererUser({111})
        owner = self._owner(user, renderer_point=lambda params: self.fail("reacquired a live handle"))
        owner.composer_renderer = 111
        owner._type_text_impl(None, {"text": owner.text})
        self.assertEqual([post[0] for post in user.posts], [111, 111])
        self.assertEqual(owner._composer_posted, len(owner.text))

    def test_starting_on_another_renderer_never_posts_the_rest(self):
        user = _RendererUser({111})
        owner = self._owner(user)

        def post(handle, message, wparam, lparam):
            user.posts.append((handle, message, wparam))
            user.live = {222}
            return True

        user.PostMessageW = post
        owner.composer_renderer = 111
        with self.assertRaisesRegex(RuntimeError, "renderer is no longer available"):
            owner._type_text_impl(None, {"text": owner.text})
        self.assertEqual([(post[0], post[2]) for post in user.posts], [(111, ord("h"))])
        self.assertEqual(owner._composer_posted, 1)

    def test_a_stale_search_handle_is_reacquired_too(self):
        user = _RendererUser({222})
        owner = self._owner(user)
        owner.search_renderer = 111
        with patch.object(Dispatch, "session_name", property(lambda self: "Lane")):
            Dispatch.query(owner, "query", {"thread": "lane", "text": "Lane",
                                            "control": "Search chats field"})
        self.assertEqual(owner.search_renderer, 222)
        self.assertEqual([post[2] for post in user.posts],
                         [ord("L"), ord("a"), ord("n"), ord("e")])


class LaunchDispatchTests(unittest.TestCase):
    """G7: a launch dispatch declares project, title, thread UUID, model and lane."""

    NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    UUID = "0319b9f6-d5da-4327-9632-296f7ab42adf"

    def _comment(self, body, created="2026-11-28T11:30:00Z", cid=991000):
        return {"id": cid, "user": {"id": watch.OWNER_ID}, "created_at": created, "body": body}

    def _body(self, **overrides):
        fields = {"Project": "lane-seven", "Title": "Lane Seven", "Thread": self.UUID,
                  "Model": "Muse Spark 1.3 High", "Lane": "Lane 7"}
        fields.update(overrides)
        lines = [f"{key}: {value}" for key, value in fields.items() if value is not None]
        return "## LAUNCH DISPATCH - Lane 7\n\n" + "\n".join(lines) + "\n"

    def test_a_complete_launch_carries_every_declared_field(self):
        parsed = watch.parse_dynamic_dispatch(self._comment(self._body()), now=self.NOW)
        self.assertEqual(parsed["kind"], "launch")
        self.assertEqual(parsed["thread"], self.UUID)
        self.assertEqual(parsed["project"], "lane-seven")
        self.assertEqual(parsed["missing"], [])

    def test_a_partial_launch_names_what_it_is_missing(self):
        parsed = watch.parse_dynamic_dispatch(
            self._comment(self._body(Thread=None)), now=self.NOW)
        self.assertEqual(parsed["kind"], "launch")
        self.assertEqual(parsed["missing"], ["Thread"])

    def test_a_non_owner_launch_is_never_claimed(self):
        comment = self._comment(self._body())
        comment["user"] = {"id": 1}
        self.assertIsNone(watch.parse_dynamic_dispatch(comment, now=self.NOW))

    def test_a_launch_past_its_claim_window_is_not_claimable(self):
        comment = self._comment(self._body(), created="2026-11-26T11:30:00Z")
        self.assertIsNone(watch.parse_dynamic_dispatch(comment, now=self.NOW))


class LaunchClaimTests(unittest.TestCase):
    """The claim path resolves the registered prompt, or parks by name."""

    UUID = "0319b9f6-d5da-4327-9632-296f7ab42adf"

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()
        self.state_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.state_dir, ignore_errors=True))

    def _parsed(self, **overrides):
        parsed = {"kind": "launch", "comment_id": 991001, "filed_at": "2026-11-28T11:30:00Z",
                  "digest": "digest", "project": "lane-seven", "title": "Lane Seven",
                  "thread": self.UUID, "model": "Muse Spark 1.3 High", "lane": "Lane 7",
                  "missing": []}
        parsed.update(overrides)
        return parsed

    def test_an_unregistered_lane_parks_named_and_sends_nothing(self):
        with patch.object(watch, "runtime_root", return_value=Path("/pinned")), \
                patch.object(watch.standing_prompts, "resolve",
                             side_effect=watch.standing_prompts.PromptMissing(
                                 "Lane 7", "no-prompt-registered", "no lane-7.md")), \
                patch.object(watch, "checkpoint") as checkpoint, \
                patch.object(watch, "issue_comment") as comment, \
                patch.object(watch, "execute") as execute:
            ran = watch._claim_launch(self._parsed(), set(), self.state_dir)
        self.assertTrue(ran)
        execute.assert_not_called()
        self.assertIn("no-prompt-registered", checkpoint.call_args.args[0])
        self.assertIn("no-prompt-registered", comment.call_args.args[0])

    def test_a_partial_launch_parks_under_the_shape_label(self):
        with patch.object(watch, "checkpoint") as checkpoint, \
                patch.object(watch, "issue_comment") as comment, \
                patch.object(watch, "execute") as execute:
            ran = watch._claim_launch(self._parsed(missing=["Thread"]), set(), self.state_dir)
        self.assertTrue(ran)
        execute.assert_not_called()
        self.assertIn("launch-shape-refused", checkpoint.call_args.args[0])
        self.assertIn("Thread", comment.call_args.args[0])

    def test_a_complete_launch_claims_and_delivers_the_registered_prompt(self):
        prompt = {"lane": "Lane 7", "slug": "lane-7", "file": "lane-7.md",
                  "text": "continue in full", "sha256": "deadbeef"}
        with patch.object(watch, "runtime_root", return_value=Path("/pinned")), \
                patch.object(watch.standing_prompts, "resolve", return_value=prompt), \
                patch.object(watch, "require_driver_runtime"), \
                patch.object(watch, "desktop_idle", return_value=True), \
                patch.object(watch, "guard_approval"), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment"), \
                patch.object(watch, "execute", return_value=False) as execute:
            ran = watch._claim_launch(self._parsed(), set(), self.state_dir)
        self.assertTrue(ran)
        mission = execute.call_args.args[2]
        self.assertEqual(mission["thread"], "lane-seven")
        self.assertEqual(mission["phases"], ("launch",))
        self.assertEqual(mission["text"], "continue in full")
        self.assertEqual(mission["launch"]["thread_uuid"], self.UUID)
        self.assertEqual(mission["launch"]["model"], "Muse Spark 1.3 High")
        self.assertEqual(mission["prompt_sha256"], "deadbeef")

    def test_a_complete_launch_mission_carries_the_claim_pin(self):
        # A11 (measured 2026-12-04): the claim receipt stamped the pin but the
        # mission omitted it, so the runner refused its own launch as
        # ``claim-receipt-unstamped``. One pin now flows claim -> mission.
        prompt = {"lane": "Lane 7", "slug": "lane-7", "file": "lane-7.md",
                  "text": "continue in full", "sha256": "deadbeef"}
        pin = {"head_sha": "a" * 40, "runtime_home": "/pinned", "verified": True,
               "reason": ""}
        stamped = {"dispatch": 991001, "thread": self.UUID, "sha256": "digest",
                   "pin": pin, "at": "2026-12-04T00:00:00Z"}
        with patch.object(watch, "runtime_root", return_value=Path("/pinned")), \
                patch.object(watch.standing_prompts, "resolve", return_value=prompt), \
                patch.object(watch.claim_receipt, "receipt", return_value=stamped), \
                patch.object(watch, "require_driver_runtime"), \
                patch.object(watch, "desktop_idle", return_value=True), \
                patch.object(watch, "guard_approval"), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment"), \
                patch.object(watch, "execute", return_value=False) as execute:
            ran = watch._claim_launch(self._parsed(comment_id=991002), set(), self.state_dir)
        self.assertTrue(ran)
        mission = execute.call_args.args[2]
        self.assertEqual(mission["pin"], pin)
        # The runner's gate accepts exactly what the claim stamped.
        ok, reason, _ = watch.claim_receipt.verify(
            {"pin": mission["pin"]}, {"head_sha": "a" * 40, "verified": True})
        self.assertTrue(ok, reason)

    def test_a_launch_whose_receipt_is_unstamped_hands_the_runner_no_pin(self):
        # The omission must not be "fixed" by inventing a stamp: an unproven
        # receipt reaches the runner as an unstamped mission and is refused there.
        prompt = {"lane": "Lane 7", "slug": "lane-7", "file": "lane-7.md",
                  "text": "continue in full", "sha256": "deadbeef"}
        with patch.object(watch, "runtime_root", return_value=Path("/pinned")), \
                patch.object(watch.standing_prompts, "resolve", return_value=prompt), \
                patch.object(watch.claim_receipt, "receipt",
                             return_value={"dispatch": 991001, "thread": self.UUID,
                                           "sha256": "digest"}), \
                patch.object(watch, "require_driver_runtime"), \
                patch.object(watch, "desktop_idle", return_value=True), \
                patch.object(watch, "guard_approval"), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment"), \
                patch.object(watch, "execute", return_value=False) as execute:
            ran = watch._claim_launch(self._parsed(comment_id=991003), set(), self.state_dir)
        self.assertTrue(ran)
        mission = execute.call_args.args[2]
        self.assertEqual(mission["pin"], {})
        ok, reason, _ = watch.claim_receipt.gate(mission["pin"])
        self.assertFalse(ok)
        self.assertEqual(reason, watch.claim_receipt.UNSTAMPED)


class SupersessionSweepTests(unittest.TestCase):
    """G5: the sweep dispositions in one filing per tick, not one per dispatch.

    Measured on #844 at 2026-11-28T11:16Z: the drain of a superseded backlog
    filed one "superseded, no input sent" comment per dispatch, twenty of them
    inside one minute; the plan counted 214 in its window. The dispositions
    were right and unreadable.
    """

    def setUp(self):
        watch.SUPERSESSION_BATCH.clear()
        self.addCleanup(watch.SUPERSESSION_BATCH.clear)

    @staticmethod
    def _parsed(cid, lane="315608d2"):
        return {"comment_id": cid, "thread": lane, "kind": "restart",
                "filed_at": "2026-11-24T10:50:17Z"}

    def test_a_sweep_files_one_comment_naming_every_superseded_dispatch(self):
        reason = "a newer restart for this lane supersedes this episode"
        with patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment") as comment:
            for cid in range(7240000001, 7240000021):
                self.assertTrue(watch.skipped_verdict(known=set(), parsed=self._parsed(cid),
                                                      reason=reason))
            body = watch.file_supersession_batch()
        comment.assert_called_once()
        self.assertIn("20 dispatch(es) dispositioned without input", body)
        for cid in range(7240000001, 7240000021):
            self.assertIn(f"#{cid}", body)
        self.assertNotIn("supersession-batch-truncated", body)
        self.assertEqual(watch.SUPERSESSION_BATCH, [])

    def test_an_empty_sweep_files_nothing(self):
        with patch.object(watch, "issue_comment") as comment:
            self.assertEqual(watch.file_supersession_batch(), "")
        comment.assert_not_called()

    def test_a_second_tick_does_not_refile_the_same_disposition(self):
        reason = "the oversight cancelled this episode by name"
        known = set()
        with patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment") as comment:
            self.assertTrue(watch.skipped_verdict(known, self._parsed(7240000001), reason))
            self.assertFalse(watch.skipped_verdict(known, self._parsed(7240000001), reason))
            body = watch.file_supersession_batch()
        comment.assert_called_once()
        self.assertIn("1 dispatch(es)", body)
        self.assertEqual(body.count("#7240000001"), 1)

    def test_a_sweep_past_the_cap_is_labelled_and_counts_the_remainder(self):
        rows = [{"dispatch": cid, "lane": "315608d2", "reason": "superseded",
                 "filed_at": "2026-11-24T10:50:17Z",
                 "skipped_at": "2026-11-28T13:30:00Z"}
                for cid in range(7240000001, 7240000046)]
        with patch.object(watch, "issue_comment") as comment:
            body = watch.file_supersession_batch(rows)
        comment.assert_called_once()
        self.assertIn("45 dispatch(es)", body)
        self.assertIn("supersession-batch-truncated: 5 further", body)
        self.assertEqual(body.count("- #"), watch.SUPERSESSION_ROW_CAP)

    def test_one_poll_with_a_superseded_row_files_the_sweep_not_a_row(self):
        now = datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc)
        older = {
            "id": 7129310215, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-24T10:50:17Z",
            "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-974\n"
                     'Action for the runner: restart with "continue in full".\n'),
        }
        newer = dict(older, id=7145072019, created_at="2026-11-24T21:32:47Z",
                     body=("RESTART DISPATCH — Lane 1, episode L1-STOP-1014\n"
                           'Runner action requested: restart with "continue in full".\n'))
        with tempfile.TemporaryDirectory() as tmp:
            home = pinned_home(tmp, watch.SESSIONS[watch.THREAD][0])
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}), \
                 patch.object(watch, "api", return_value=[older, newer]), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "desktop_idle", lambda: True), \
                 patch.object(watch, "foreground_blocker", return_value=None), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment") as comment, \
                 patch.object(watch, "advance_cursor", Mock()), \
                 runtime_present(), \
                 patch.object(watch, "execute", Mock(return_value=0)):
                self.assertTrue(watch.poll_dynamic_dispatches(set(), now=now))
        sweeps = [call.args[0] for call in comment.call_args_list
                  if call.args and str(call.args[0]).startswith("Vision watch supersession sweep")]
        self.assertEqual(len(sweeps), 1)
        self.assertIn("#7129310215", sweeps[0])
        self.assertFalse(any(str(call.args[0]).startswith("Vision watch #7129310215 /")
                             for call in comment.call_args_list if call.args))


class BootResidencyTests(unittest.TestCase):
    """G8: the post-boot self-check names residency, and only a changed boot
    marker files the resume heartbeat. The reboot is the owner's act; these
    tests simulate the one thing it produces - a new boot identity."""

    NOW = datetime(2026, 11, 29, 0, 5, tzinfo=timezone.utc)
    OLD_BOOT = "2026-11-28T08:00:00Z"
    NEW_BOOT = "2026-11-29T00:02:00Z"

    def _run(self, store, *, marker, registration="present", known=None):
        known = set(store) if known is None else known
        writes, comments = [], []

        def write(name, event):
            writes.append(name)
            store[name] = dict(event)

        def read(name):
            if name not in store:
                raise RuntimeError(f"checkpoint {name} is not readable")
            return store[name]

        with patch.object(watch, "registration_state", lambda: registration), \
                patch.object(watch, "checkpoint", write), \
                patch.object(watch, "read_checkpoint", read), \
                patch.object(watch, "issue_comment", comments.append):
            state = watch.record_boot_residency(known, now=self.NOW, marker=marker)
        return state, writes, comments

    def test_a_first_boot_is_recorded_and_named(self):
        store = {}
        state, writes, comments = self._run(store, marker=self.OLD_BOOT)
        self.assertEqual(state, "boot-first-seen")
        self.assertEqual(writes, ["boot.json"])
        self.assertEqual(store["boot.json"]["boot"], self.OLD_BOOT)
        self.assertEqual(len(comments), 1)
        self.assertIn(self.OLD_BOOT, comments[0])

    def test_a_simulated_reboot_files_the_resume_heartbeat_with_both_boots(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        state, writes, comments = self._run(store, marker=self.NEW_BOOT)
        self.assertEqual(state, "boot-resumed")
        self.assertEqual(writes, ["boot.json"])
        self.assertEqual(store["boot.json"]["boot"], self.NEW_BOOT)
        self.assertEqual(store["boot.json"]["previous"], self.OLD_BOOT)
        self.assertEqual(len(comments), 1)
        self.assertIn("resumed unattended", comments[0])
        self.assertIn(self.NEW_BOOT, comments[0])
        self.assertIn(self.OLD_BOOT, comments[0])

    def test_the_same_boot_is_already_resident_and_files_nothing(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.NEW_BOOT}}
        state, writes, comments = self._run(store, marker=self.NEW_BOOT)
        self.assertEqual(state, "already-resident")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_a_missing_scheduled_task_is_registration_lost_and_claims_no_residency(self):
        store = {}
        state, writes, comments = self._run(store, marker=self.NEW_BOOT,
                                            registration="missing")
        self.assertEqual(state, "registration-lost")
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("boot-registration-lost-"))
        self.assertNotIn("boot.json", store)
        self.assertIn(watch.BOOT_TASK_NAME, comments[0])
        self.assertIn("will not resume", comments[0])

    def test_an_unknown_boot_marker_is_named_and_files_nothing(self):
        store = {}
        state, writes, comments = self._run(store, marker=None)
        self.assertEqual(state, "boot-unknown")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_a_ledger_read_failure_does_not_break_the_tick(self):
        with patch.object(watch, "record_boot_residency",
                          Mock(side_effect=RuntimeError("api down"))):
            self.assertEqual(watch.boot_self_check(set()), "boot-unknown")

    def test_an_unreadable_ledger_is_unknown_not_a_first_boot(self):
        """A transport failure must not be read as "no record exists": that
        would file a first boot nobody observed (CI has no ledger access)."""
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        writes, comments = [], []
        with patch.object(watch, "registration_state", lambda: "present"), \
                patch.object(watch, "checkpoint",
                             lambda name, event: writes.append(name)), \
                patch.object(watch, "read_checkpoint",
                             Mock(side_effect=OSError("no route to host"))), \
                patch.object(watch, "issue_comment", comments.append):
            state = watch.record_boot_residency(set(store), now=self.NOW, marker=self.NEW_BOOT)
        self.assertEqual(state, "boot-unknown")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_a_one_second_marker_wobble_is_the_same_boot(self):
        """Measured 2026-11-28: one boot's Windows marker flipped
        22:22:51 -> 22:22:50 -> 22:22:51 across four ticks and each flip filed a
        false resume (queue comments 7243071455, 7243122580). The boot instant
        is now - uptime truncated to the second, so the two clocks beating
        against each other move it by a second; that is not a reboot."""
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        state, writes, comments = self._run(
            store, marker="2026-11-28T08:00:01Z")
        self.assertEqual(state, "already-resident")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_a_backward_marker_step_is_not_a_new_boot(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        state, writes, comments = self._run(
            store, marker="2026-11-28T07:59:59Z")
        self.assertEqual(state, "already-resident")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_a_boot_that_moved_forward_past_the_shift_files_the_resume(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        state, writes, comments = self._run(
            store, marker="2026-11-28T08:02:00Z")
        self.assertEqual(state, "boot-resumed")
        self.assertEqual(writes, ["boot.json"])
        self.assertEqual(len(comments), 1)
        self.assertIn("resumed unattended", comments[0])

    def test_an_unparseable_record_is_unknown_not_a_resume(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": "not-a-clock"}}
        state, writes, comments = self._run(store, marker=self.NEW_BOOT)
        self.assertEqual(state, "boot-unknown")
        self.assertEqual(writes, [])
        self.assertEqual(comments, [])

    def test_absence_is_answered_by_the_listing_not_by_a_read(self):
        """Measured 2026-11-28: three live ticks at dadfa608 wrote no boot.json
        and filed nothing, because a missing record answers the contents API
        with "GitHub GET failed ... Not Found (HTTP 404)" and that was read as
        unreadable. The tick's own listing already knows the file is absent."""
        with patch.object(watch, "registration_state", lambda: "present"), \
                patch.object(watch, "checkpoint") as checkpoint_mock, \
                patch.object(watch, "read_checkpoint") as read_mock, \
                patch.object(watch, "issue_comment") as comment_mock:
            state = watch.record_boot_residency(set(), now=self.NOW, marker=self.NEW_BOOT)
        self.assertEqual(state, "boot-first-seen")
        read_mock.assert_not_called()
        checkpoint_mock.assert_called_once()
        self.assertEqual(checkpoint_mock.call_args.args[0], "boot.json")
        comment_mock.assert_called_once()

    def test_a_404_on_a_listed_record_is_absence_not_unknown(self):
        store = {"boot.json": {"state": "boot-first-seen", "boot": self.OLD_BOOT}}
        with patch.object(watch, "registration_state", lambda: "present"), \
                patch.object(watch, "checkpoint") as checkpoint_mock, \
                patch.object(watch, "read_checkpoint") as read_mock, \
                patch.object(watch, "issue_comment") as comment_mock:
            read_mock.side_effect = RuntimeError(
                "GitHub GET failed for repos/Treystu/slow-lane-ledger/contents/"
                "dispatch/laptop-driver/watch/7093801996/boot.json?ref=lane: "
                "gh: Not Found (HTTP 404)")
            state = watch.record_boot_residency(set(store), now=self.NOW,
                                                marker=self.NEW_BOOT)
        self.assertEqual(state, "boot-first-seen")
        checkpoint_mock.assert_called_once()
        comment_mock.assert_called_once()


class ClaimSourceIsPostTargetTests(unittest.TestCase):
    """Measured 2026-11-28: heartbeats posted on #844 while the census read #684.

    A heartbeat that watches a different issue than it reports on cannot be
    evidence of anything, so the invariant pinned here is not the number: the
    claim scan reads the queue the heartbeat posts on, and says so.
    """

    def _queue(self, tmp, current=844, history=(843, 684)):
        path = Path(tmp) / "queue.json"
        path.write_text(json.dumps({"current": current, "history": list(history)}),
                        encoding="utf-8")
        return path

    def test_the_claim_scan_reads_the_live_queue_and_never_a_retired_one(self):
        live = {
            "id": 7300000001,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T21:00:00Z",
            "body": "oversight note on the live queue",
            "issue_url": "https://api.github.com/repos/Treystu/harness/issues/844",
        }
        retired = {
            "id": 7300000002,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T21:00:01Z",
            "body": "a dispatch nobody may claim from a retired queue",
            "issue_url": "https://api.github.com/repos/Treystu/harness/issues/684",
        }
        endpoints = []

        def fake_conditional(endpoint, etag=None):
            endpoints.append(endpoint)
            return [live, retired], None

        with tempfile.TemporaryDirectory() as tmp:
            queue_path = self._queue(tmp)
            with patch.dict("os.environ", {
                    "HARNESS_DRIVER_MONITOR_STATE": str(Path(tmp) / "monitor.json"),
                    "HARNESS_FREEBUFF_QUEUE_STATE": str(queue_path)}), \
                    patch.object(watch, "api_conditional", side_effect=fake_conditional), \
                    patch.object(watch, "api", return_value=[]):
                comments = watch._sync_issue_comments(since_floor="2026-11-24T00:20:00Z")
        self.assertTrue(endpoints)
        self.assertEqual({item["id"] for item in comments}, {live["id"]})
        self.assertTrue(all("/issues/844/" in endpoint for endpoint in endpoints),
                        f"a retired queue was read: {endpoints}")

    def test_the_census_names_the_issue_it_scanned_and_the_one_it_posts_on(self):
        live = [{
            "id": 7300000003,
            "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-28T21:01:00Z",
            "body": "oversight note",
            "issue_url": "https://api.github.com/repos/Treystu/harness/issues/844",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            queue_path = self._queue(tmp)
            with patch.dict("os.environ", {
                    "HARNESS_DRIVER_MONITOR_STATE": str(Path(tmp) / "monitor.json"),
                    "HARNESS_FREEBUFF_QUEUE_STATE": str(queue_path)}), \
                    patch.object(watch, "_sync_issue_comments", return_value=live), \
                    patch.object(watch, "advance_cursor", side_effect=lambda evidence, known=(): evidence):
                _comments, evidence = watch.scan_dispatch_comments(now=datetime(2026, 11, 28, 21, 5, tzinfo=timezone.utc))
                self.assertEqual(evidence["scan_issue"], 844)
                self.assertEqual(evidence["post_issue"], evidence["scan_issue"])
                self.assertIn(843, evidence["history_issues"])
                rendered = watch.describe_scan(evidence)
                self.assertIn("scan=#844 post=#844", rendered)
                with patch.object(watch, "checkpoint"), \
                        patch.object(watch, "issue_comment",
                                     return_value={"queue_issue": 844}) as posted:
                    watch.heartbeat(set(), "dynamic oversight dispatch active", evidence)
                self.assertIn("scan=#844 post=#844", posted.call_args[0][0])

    def test_a_heartbeat_that_lands_elsewhere_names_the_mismatch(self):
        with patch.object(watch, "checkpoint"), \
                patch.object(watch, "issue_comment",
                             side_effect=[{"queue_issue": 843}, {"queue_issue": 843}]) as posted:
            watch.heartbeat({"heartbeat-mismatch"}, "dynamic oversight dispatch active",
                            {"scan_issue": 844, "post_issue": 844, "owner": 1,
                             "scanned_through": 7300000003, "dispatches": 0, "claimable": 0})
        self.assertEqual(posted.call_count, 2)
        self.assertIn("POST TARGET MISMATCH", posted.call_args[0][0])


class RunnerPhaseCommandTests(unittest.TestCase):
    """A custom dispatch keeps the standing guards and sends its own text.

    Codex P1 on #871: the first cut set standing=False for custom text, which
    disabled Dispatch.act()'s approval and desktop-idle checks and
    require_foreground() for the whole multi-phase run - the opposite of D2's
    hold semantics. Provenance is now separate from the safety flag, so the
    designated text travels in --text-file while -Standing keeps the guards on.
    """

    def test_custom_text_travels_with_the_standing_guard_flag(self):
        from scripts import windows_freebuff_runner as runner
        with tempfile.TemporaryDirectory() as tmp:
            text = Path(tmp) / "prompt.txt"
            text.write_bytes("fix the flaky test".encode("utf-8"))
            process = Mock(returncode=0)
            process.communicate.return_value = ("", "")

            def popen_child(command, **kwargs):
                write_phase_send_receipt(command)
                return process

            with patch.object(runner.subprocess, "Popen",
                              side_effect=popen_child) as popen:
                runner.run_phases(Path(tmp), "2ae32937", Mock(), ("send",),
                                  standing=True, text_file=text)
        command = popen.call_args.args[0]
        self.assertIn("-Standing", command)
        self.assertEqual(command[command.index("-TextFile") + 1], str(text))


class TurnHoldBoundaryTests(unittest.TestCase):
    """R2's live instance (#844 c.7267614626): a held duty discharges at a boundary.

    Measured 2026-11-30: `dyn-7266893401` was claimed at 02:20:58Z, held
    lane-in-turn, and the lane stopped at 02:29:11Z with the duty undelivered.
    A held duty was skipped by every later claim scan and releasable only by a
    liveness poll that ran after the claim drain, for `watched_lanes` only, on a
    probe that had to catch an idle surface in a seconds-long inter-turn gap.
    """

    TURN_HOLD = {
        "dispatch": 7266893401, "thread": "315608d2", "state": "held",
        "delivery_pending": True, "fingerprint": "ui-unreadable:lane-in-turn",
        "attempts": 1, "cap": 5,
    }

    def _state(self, folder, records):
        state_dir = Path(folder)
        for item, record in records.items():
            (state_dir / f"hold-{item}.json").write_text(
                json.dumps(record), encoding="utf-8")
        return state_dir

    def test_a_turn_hold_is_released_when_the_lane_stopped(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp:
            item = "dyn-7266893401-315608d2"
            state_dir = self._state(tmp, {item: self.TURN_HOLD})
            released = watch.release_turn_holds(state_dir, lane_state=False)
            self.assertEqual(released, [item])
            self.assertFalse((state_dir / f"hold-{item}.json").exists())
            marker = json.loads((state_dir / f"released-{item}.json").read_text(
                encoding="utf-8"))
            self.assertEqual(marker["rule"], "turn-boundary")
            self.assertEqual(marker["fingerprint"], "ui-unreadable:lane-in-turn")

    def test_a_turn_hold_stands_while_the_lane_turns_or_is_unreadable(self):
        from scripts import windows_freebuff_watch as watch
        for probe in (True, None):
            with tempfile.TemporaryDirectory() as tmp:
                item = "dyn-7266893401-315608d2"
                state_dir = self._state(tmp, {item: self.TURN_HOLD})
                self.assertEqual(watch.release_turn_holds(state_dir, lane_state=probe), [])
                self.assertTrue((state_dir / f"hold-{item}.json").exists())

    def test_an_unverifiable_surface_hold_survives_a_boundary(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp:
            item = "dyn-7266941551-2ae32937"
            record = dict(self.TURN_HOLD, thread="2ae32937", dispatch=7266941551,
                          fingerprint="bind:no session of record")
            state_dir = self._state(tmp, {item: record})
            self.assertEqual(watch.release_turn_holds(state_dir, lane_state=False), [])
            self.assertTrue((state_dir / f"hold-{item}.json").exists())

    def test_the_two_cause_classes_are_told_apart(self):
        from scripts import windows_freebuff_watch as watch
        self.assertTrue(watch.hold_is_turn_class(self.TURN_HOLD))
        self.assertTrue(watch.hold_is_turn_class(
            {"fingerprint": "turn:deliver: the window closed"}))
        self.assertFalse(watch.hold_is_turn_class({"fingerprint": "unspecified"}))
        self.assertFalse(watch.hold_is_turn_class({}))


class TurnHoldExpiryTests(unittest.TestCase):
    """A turn-class hold cannot outlive its bound in silence (#295 STATUS 42).

    Measured 2026-11-30 04:22Z-08:08Z: `dyn-7268601318`, `dyn-7270028906` and
    `dyn-7270029324` sat held with ``attempts: 0`` while every tick read
    ``state: active`` and the heartbeat reported zero claimable. The lane never
    stopped painting a turn (warm=1231), so the boundary probe never answered
    False and the hold was eternal.
    """

    def _held(self, folder, item, *, age_seconds=3600, dispatch=7270028906,
              thread="2ae32937"):
        now = datetime.now(timezone.utc)
        held_at = (now - timedelta(seconds=age_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = {"dispatch": dispatch, "thread": thread, "state": "held",
                  "delivery_pending": True,
                  "fingerprint": "ui-unreadable:lane-in-turn",
                  "attempts": 0, "cap": 5, "held_at": held_at,
                  "observed": 2, "at": held_at}
        state_dir = Path(folder)
        (state_dir / f"hold-{item}.json").write_text(json.dumps(record), encoding="utf-8")
        return state_dir, record

    def test_an_old_turn_hold_is_released_while_the_lane_paints_a_turn(self):
        from scripts import windows_freebuff_watch as watch
        item = "dyn-7270028906-2ae32937"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir, _ = self._held(tmp, item)
            with patch.object(watch, "checkpoints", return_value=set()), \
                    patch.object(watch, "issue_comment") as posted, \
                    patch.object(watch, "checkpoint"):
                released = watch.release_turn_holds(state_dir, lane_state=True)
            self.assertEqual(released, [item])
            self.assertFalse((state_dir / f"hold-{item}.json").exists())
            marker = json.loads((state_dir / f"released-{item}.json").read_text(
                encoding="utf-8"))
            self.assertEqual(marker["rule"], "turn-hold-expired")
            self.assertTrue((state_dir / f"hold-expired-{item}-1.json").exists())
            self.assertTrue((state_dir / f"rearm-{item}.json").exists())
            self.assertEqual(posted.call_count, 1)

    def test_a_young_turn_hold_still_stands_while_the_lane_turns(self):
        from scripts import windows_freebuff_watch as watch
        item = "dyn-7270028906-2ae32937"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir, _ = self._held(tmp, item, age_seconds=60)
            self.assertEqual(watch.release_turn_holds(state_dir, lane_state=True), [])
            self.assertTrue((state_dir / f"hold-{item}.json").exists())

    def test_an_unreadable_stamp_is_never_treated_as_expired(self):
        from scripts import windows_freebuff_watch as watch
        self.assertIsNone(watch.turn_hold_age_seconds({}))
        self.assertIsNone(watch.turn_hold_age_seconds({"held_at": "not-a-stamp"}))

    def test_the_last_allowed_expiry_spends_the_duty_as_a_named_failure(self):
        from scripts import windows_freebuff_watch as watch
        item = "dyn-7270028906-2ae32937"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir, _ = self._held(tmp, item)
            for n in range(1, watch.HOLD_EXPIRY_REARMS + 1):
                (state_dir / f"hold-expired-{item}-{n}.json").write_text(
                    json.dumps({"attempt": n}), encoding="utf-8")
            with patch.object(watch, "checkpoints", return_value=set()), \
                    patch.object(watch, "issue_comment") as posted, \
                    patch.object(watch, "checkpoint") as recorded:
                released = watch.release_turn_holds(state_dir, lane_state=True)
            self.assertEqual(released, [item])
            self.assertFalse((state_dir / f"rearm-{item}.json").exists())
            names = [call.args[0] for call in recorded.call_args_list]
            self.assertIn(f"parked-{item}-hold-expired.json", names)
            self.assertIn("NAMED FAILURE", posted.call_args.args[0])


class StoreClaimGateWiringTests(unittest.TestCase):
    """R3 on the live path: the scan asks the C1 store before it claims.

    Measured before this: no live path imported the store, so a duty filed
    terminally could be re-claimed by the next tick and two channels could take
    the same duty. These tests drive the watch's own helpers, not the store's.
    """

    ITEM = "dyn-7263199512-315608d2"

    def _env(self, tmp):
        return {"HARNESS_DRIVER_STATE_DIR": str(Path(tmp) / "state"),
                "HARNESS_DRIVER_SHA": "a" * 40,
                "LOCALAPPDATA": tmp}

    def test_a_terminal_hold_in_the_store_blocks_the_live_claim(self):
        from scripts import driver_state_store as state_store
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", self._env(tmp)):
            lease = state_store.Store()
            state_store.ClaimGate(lease).hold(
                self.ITEM, "the lane is in a turn",
                fingerprint="ui-unreadable:lane-in-turn",
                dispatch=7263199512, thread="315608d2")
            ok, why, first, store = watch.store_claim(self.ITEM, 7263199512, "315608d2")
            self.assertFalse(ok)
            self.assertIn("terminal HELD", why)
            self.assertTrue(first)

    def test_a_duplicate_claimant_is_refused_by_the_store(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", self._env(tmp)):
            ok, _, _, lease = watch.store_claim(self.ITEM, 7263199512, "315608d2")
            self.assertTrue(ok)
            duplicate, why, _, _ = watch.store_claim(self.ITEM, 7266893401, "315608d2")
            self.assertFalse(duplicate)
            self.assertIn("live claim", why)
            self.assertIsNotNone(lease)

    def test_the_live_path_writes_a_lease_and_a_receipt(self):
        from scripts import driver_state_store as state_store
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", self._env(tmp)):
            ok, _, _, lease = watch.store_claim(self.ITEM, 7263199512, "315608d2")
            self.assertTrue(ok)
            written = lease.read(state_store.KIND_CLAIM, self.ITEM)
            self.assertEqual(written["state"], "claimed")
            self.assertEqual(written["dispatch"], 7263199512)
            self.assertEqual(written["sha"], "a" * 40)
            watch.store_outcome(lease, self.ITEM, "delivered",
                                cid=7263199512, thread="315608d2", detail="verified running")
            receipt = lease.read(state_store.KIND_RECEIPT, self.ITEM)
            self.assertEqual(receipt["state"], "delivered")
            self.assertEqual(receipt["detail"], "verified running")
            released = lease.read(state_store.KIND_CLAIM, self.ITEM)
            self.assertEqual(released["state"], "released")

    def test_a_held_outcome_names_the_same_cause_as_the_marker(self):
        from scripts import driver_state_store as state_store
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", self._env(tmp)):
            state_dir = Path(tmp) / "runner"
            state_dir.mkdir()
            (state_dir / f"hold-{self.ITEM}.json").write_text(json.dumps({
                "dispatch": 7263199512, "thread": "315608d2", "state": "held",
                "fingerprint": "ui-unreadable:lane-in-turn"}), encoding="utf-8")
            ok, _, _, lease = watch.store_claim(self.ITEM, 7263199512, "315608d2")
            self.assertTrue(ok)
            watch.store_outcome(lease, self.ITEM, "held", cid=7263199512,
                                thread="315608d2", detail="held: lane-in-turn",
                                state_dir=state_dir)
            hold = lease.read(state_store.KIND_HOLD, self.ITEM)
            self.assertEqual(hold["fingerprint"], "ui-unreadable:lane-in-turn")
            self.assertEqual(hold["state"], "held")
            # And the held duty is not claimable again while the hold stands.
            again, why, _, _ = watch.store_claim(self.ITEM, 7266893401, "315608d2")
            self.assertFalse(again)
            self.assertIn("terminal HELD", why)

    def test_an_unstampable_store_refuses_rather_than_allowing_two_claimants(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                "os.environ", {"HARNESS_DRIVER_STATE_DIR": str(Path(tmp) / "state"),
                               "LOCALAPPDATA": tmp}, clear=False):
            import os as _os
            _os.environ.pop("HARNESS_DRIVER_SHA", None)
            _os.environ["HARNESS_DRIVER_STATE_DIR"] = str(Path(tmp) / "state")
            ok, why, _, store = watch.store_claim(self.ITEM, 7263199512, "315608d2")
            self.assertFalse(ok)
            self.assertTrue("store-unavailable" in why or "StateStampMissing" in why, why)
            self.assertIsNone(store)

    def test_an_unisolated_test_run_never_writes_the_live_store(self):
        """Measured 2026-11-30: the suite's own scans wrote fixture duties
        (`dyn-990003-2ae32937`, `dyn-2-xyz`) into the live C1 store because
        those tests isolated neither STATE_DIR nor WATCH_DIR. A test run must
        never leave a record that governs live claims."""
        import os
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                "os.environ", {"LOCALAPPDATA": tmp}, clear=False):
            os.environ.pop("HARNESS_DRIVER_STATE_DIR", None)
            os.environ.pop("HARNESS_DRIVER_WATCH_DIR", None)
            with patch.object(watch, "sys", Mock(argv=["python", "-m", "unittest"])):
                store = watch._claim_store()
                self.assertIsNotNone(store)
                self.assertNotIn("driver-watch", str(store.root))
                self.assertIn("harness-test-store-", str(store.root))
                ok, _why, _first, lease = watch.store_claim("dyn-1-lane", 1, "lane")
                self.assertTrue(ok)
                self.assertEqual(lease.sha, "0" * 40)


class BindBeforeClaimableTests(unittest.TestCase):
    """F-BIND-SESSION-01: an unbound lane is never announced claimable.

    Measured 2026-12-01: at 20:02:33Z the standing restart yielded `9ecc3453`
    ("its turn ended and 1 held duty(ies) are claimable again"), and the claim
    at 20:05:07Z refused with "bind:no session of record could be verified for
    this lane" -- `bind_duty_session` had neither a live nor a recorded UUID.
    A lane that cannot bind must surface the duty as blocked-by-bind, never a
    claimable that dies at the claim gate.
    """

    def _run(self):
        from scripts import windows_freebuff_watch as watch
        comments, holds = [], []
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "runner"
            state_dir.mkdir()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False), \
                    patch.object(watch, "local_control_state",
                                 return_value={"enabled": True, "watched_lanes": ("9ecc3453",)}), \
                    patch.object(watch, "pause_requested", return_value=False), \
                    patch.object(watch, "duty_lanes_pending", return_value={"9ecc3453": 1}), \
                    patch.object(watch, "lane_liveness", return_value={"state": "idle"}), \
                    patch.object(watch, "clear_lane_holds",
                                 return_value=["dyn-7304665092"]), \
                    patch.object(watch, "bind_duty_session",
                                 return_value=("", "no session of record could be verified for this lane")) as bind, \
                    patch.object(watch, "hold_duty",
                                 side_effect=lambda *a, **k: holds.append(a[1])), \
                    patch.object(watch, "issue_comment",
                                 side_effect=lambda text: comments.append(text)), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "_monitor_enabled", return_value=False):
                result = watch.poll_lane_liveness_restarts((), now=datetime.now(timezone.utc))
        return result, comments, holds, bind

    def test_an_unbindable_lane_is_held_by_bind_not_announced(self):
        result, comments, holds, bind = self._run()
        self.assertEqual(result, "blocked-unbound")
        self.assertTrue(bind.called)
        self.assertEqual(holds, ["dyn-7304665092"])
        joined = " ".join(comments)
        self.assertNotIn("claimable again", joined)
        self.assertIn("blocked-by-bind", joined)
        self.assertIn("9ecc3453", joined)


class StandingRestartPinTests(unittest.TestCase):
    """A16: a standing restart carries the pin of record at construction.

    Measured live 2026-12-05T22:59:12Z in the runner journal
    (``liveness-20261205-225849-0d7e2f37``): ``claim-pin-refused
    claim-receipt-unstamped - the mission carries no claim pin (item 13); no
    desktop action taken``. The standing path files no dispatch and takes no
    claim receipt, so nothing stamped a pin and every stopped lane with a duty
    owed parked on that fence, cycle after cycle.

    The cure is one home, not a new one: the mission is stamped at construction
    with ``claim_receipt.pin_of(runtime_root())`` - the same reader and the same
    executing home A11's claim path stamps from. Fail-closed stays: an
    unreadable home reaches the runner unverified and is refused by name.

    The file-level ``setUpModule`` neutralises ``verify`` for the suites that
    predate item 13, so each test here restores the real verifier: a pin test
    read through a stub that always passes would prove nothing.
    """

    SHA = "a" * 40

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def _pinned_home(self, folder):
        from scripts import driver_runtime_home
        home = Path(folder) / "runtime" / self.SHA[:12]
        (home / "scripts").mkdir(parents=True)
        (home / "scripts" / "windows_freebuff_watch.py").write_text(
            "# pinned bytes\n", encoding="utf-8")
        driver_runtime_home.write_pin(home, self.SHA, source="test")
        return home

    def _liveness(self, tmp, home, execute):
        now = datetime(2026, 12, 5, 22, 59, tzinfo=timezone.utc)
        lane = watch.THREAD
        with patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False), \
                patch.object(watch.claim_receipt, "verify", _REAL_VERIFY), \
                patch.object(watch, "local_control_state",
                             return_value={"enabled": True, "watched_lanes": (lane,)}), \
                patch.object(watch, "pause_requested", return_value=False), \
                patch.object(watch, "duty_lanes_pending", return_value={lane: 2}), \
                patch.object(watch, "lane_liveness", return_value={"state": "idle"}), \
                patch.object(watch, "clear_lane_holds", return_value=()), \
                patch.object(watch, "require_driver_runtime"), \
                patch.object(watch, "desktop_idle", return_value=True), \
                patch.object(watch, "foreground_blocker", return_value=None), \
                patch.object(watch, "guard_approval"), \
                patch.object(watch, "checkpoint", Mock()), \
                patch.object(watch, "issue_comment", lambda *a, **k: {}), \
                patch.object(watch, "_monitor_enabled", return_value=False), \
                patch.object(watch, "runtime_root", return_value=home), \
                patch.object(watch, "execute", execute):
            return watch.poll_lane_liveness_restarts((), now=now)

    def test_a_stopped_lane_with_a_duty_owed_delivers_on_the_pin_of_record(self):
        from scripts import claim_receipt
        with tempfile.TemporaryDirectory() as tmp:
            home = self._pinned_home(tmp)
            captured = {}

            def _execute(out, item, mission, digest, bystanders, outcome=None):
                captured.update(mission)
                return True

            with patch.object(watch.claim_receipt, "verify", _REAL_VERIFY):
                self.assertTrue(self._liveness(tmp, home, _execute))
                ok, reason, detail = claim_receipt.gate(captured.get("pin"), home=home)
            self.assertTrue(ok, f"{reason}: {detail}")
            self.assertEqual(captured["pin"]["head_sha"], self.SHA)
            self.assertTrue(captured["pin"]["verified"])
            self.assertEqual(captured["dispatch"], "standing-liveness")
            self.assertTrue(captured["standing"])

    def test_an_unreadable_home_reaches_the_runner_unverified_and_is_refused(self):
        # Fail-closed is preserved: nothing is invented to make a restart pass.
        from scripts import claim_receipt
        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / "runtime" / "no-home-here"
            captured = {}

            def _execute(out, item, mission, digest, bystanders, outcome=None):
                captured.update(mission)
                return True

            with patch.object(watch.claim_receipt, "verify", _REAL_VERIFY):
                self.assertTrue(self._liveness(tmp, absent, _execute))
                self.assertFalse(captured["pin"]["verified"])
                ok, reason, _ = claim_receipt.gate(captured.get("pin"), home=absent)
            self.assertFalse(ok)
            self.assertIn(reason, {claim_receipt.PIN_UNKNOWN, claim_receipt.UNSTAMPED})

    def test_every_mission_literal_the_watch_constructs_carries_a_pin(self):
        """#961: the obligation is on every admitted path, not the one cured.

        The runner refuses a mission with no stamp before any input, so a path
        that builds its own mission literal and forgets the pin is a path that
        parks every time it is admitted. Measured 2026-12-05: the standing
        restart path had this defect (A16); the legacy burn and restoration
        paths built the same unstamped literal and were found in the same read.

        The census covers every construction shape, not only a dict literal
        (the #1001 cross-audit, invariant finding): a ``dict(...)`` call, a
        spread over a prepared mapping, an assignment of a prepared mapping,
        and a pin stamped by subscript after construction are all missions
        this watch constructs. A shape the census cannot resolve is an
        offender -- an invariant that cannot see a construction cannot vouch
        for it.
        """
        import ast
        tree = ast.parse(Path(watch.__file__).read_text(encoding="utf-8"))

        def dict_keys(node):
            """The literal key names a Dict/dict(...) node carries, or None
            when the node is neither shape. Spreads contribute no names."""
            if isinstance(node, ast.Dict):
                return [key.value for key in node.keys
                        if isinstance(key, ast.Constant)]
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "dict"):
                return [kw.arg for kw in node.keywords if kw.arg]
            return None

        def spreads(node):
            if isinstance(node, ast.Dict):
                return [value for key, value in zip(node.keys, node.values)
                        if key is None]
            return []

        # Functions defined in this file whose returns build missions:
        # a `mission = standing_restart_mission(...)` construction is
        # censused at the constructor's own returns, which is where its
        # pin obligation lives.
        constructors = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                returns = [child.value for child in ast.walk(node)
                           if isinstance(child, ast.Return) and child.value is not None]
                if returns:
                    constructors[node.name] = returns

        offenders = []

        def own_nodes(scope):
            """The scope's own nodes, without descending into nested scopes."""
            stack = list(ast.iter_child_nodes(scope))
            while stack:
                node = stack.pop()
                yield node
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                    ast.ClassDef, ast.Lambda)):
                    continue
                stack.extend(ast.iter_child_nodes(node))

        def census_scope(scope):
            assigned = {}
            for node in own_nodes(scope):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            assigned.setdefault(target.id, []).append(
                                (node.lineno, node.value))
            stamped = set()
            for node in own_nodes(scope):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (isinstance(target, ast.Subscript)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "mission"
                                and isinstance(target.slice, ast.Constant)
                                and target.slice.value == "pin"):
                            stamped.add("mission")

            def carries_pin(value, seen=frozenset()):
                keys = dict_keys(value)
                if keys is not None:
                    if "pin" in keys:
                        return True
                    return any(carries_pin(spread, seen)
                               for spread in spreads(value))
                if isinstance(value, ast.Name) and value.id not in seen:
                    return any(carries_pin(v, seen | {value.id})
                               for _line, v in assigned.get(value.id, []))
                if (isinstance(value, ast.Call)
                        and isinstance(value.func, ast.Name)
                        and value.func.id in constructors
                        and value.func.id not in seen):
                    return all(carries_pin(ret, seen | {value.func.id})
                               for ret in constructors[value.func.id])
                return False

            for lineno, value in assigned.get("mission", []):
                if not carries_pin(value) and "mission" not in stamped:
                    offenders.append(lineno)

        census_scope(tree)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                census_scope(node)
        self.assertEqual(offenders, [],
                         f"mission constructions without a pin at lines "
                         f"{offenders}")

    def test_the_burndown_restart_carries_the_same_single_pin(self):
        from scripts import claim_receipt
        with tempfile.TemporaryDirectory() as tmp:
            home = self._pinned_home(tmp)
            state_path = Path(tmp) / "monitor.json"
            captured = {}

            def _execute(out, item, mission, digest, bystanders, outcome=None):
                captured.update(mission)
                return 0

            now = datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc)
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp,
                                           "HARNESS_DRIVER_MONITOR_STATE": str(state_path)}), \
                    patch.object(watch.claim_receipt, "verify", _REAL_VERIFY), \
                    patch.object(watch, "pause_requested", return_value=None), \
                    patch.object(watch, "_sync_issue_comments", return_value=[]), \
                    patch.object(watch, "_standing_lane_still", return_value=True), \
                    patch.object(watch, "guard_approval", Mock()), \
                    patch.object(watch, "desktop_idle", lambda: True), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "issue_comment", lambda *a, **k: {}), \
                    patch.object(watch, "require_driver_runtime"), \
                    patch.object(watch, "runtime_root", return_value=home), \
                    patch.object(watch, "execute", _execute), \
                    patch.object(watch.claim_receipt, "verify", _REAL_VERIFY):
                self.assertTrue(watch.poll_standing_burndown_restarts(
                    set(), control={"continuous_burndown": True,
                                    "watched_lanes": (watch.THREAD,), "from_file": True},
                    now=now))
                ok, reason, detail = claim_receipt.gate(captured.get("pin"), home=home)
            self.assertTrue(ok, f"{reason}: {detail}")
            self.assertEqual(captured["dispatch"], "standing-7183684276")


class ClaimBeforeDesktopIdleTests(unittest.TestCase):
    """F-DESKTOP-IDLE-01: a claim never waits for the owner's desktop.

    Measured 2026-12-01T21:04:38Z: "Vision watch 7093801996 pickup SLA ALERT on
    #7263199512 / `315608d2`: unclaimed after 170017s (>300s) while waiting for
    owner desktop idle." A claim is a GitHub ack plus a lease stamp and types
    nothing, so a busy desktop must hold only the input phase.
    """

    DISPATCH = {
        "id": 7263199512, "user": {"id": None},
        "created_at": "2026-12-01T20:40:00Z",
        "body": ("RESTART DISPATCH — Lane 1, episode L1-STOP-1099\n"
                 'Runner action requested: restart with "continue in full".\n'),
    }

    def test_the_lease_is_taken_before_the_desktop_is_asked_anything(self):
        from scripts import windows_freebuff_watch as watch
        now = datetime(2026, 12, 1, 21, 4, tzinfo=timezone.utc)
        dispatch = dict(self.DISPATCH)
        dispatch["user"] = {"id": watch.OWNER_ID}
        claimed, comments = [], []

        def _claim(*args, **kwargs):
            claimed.append(args)
            return True, "", False, object()

        # The probe now refuses to activate while stopped/isolated, so a test that
        # wants a clear foreground says so instead of relying on the probe taking
        # the owner's focus (measured 2026-12-02 20:28:55Z: that reliance stole
        # focus during this suite).
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False), \
                    patch.object(watch, "api", return_value=[dispatch]), \
                    patch.object(watch, "guard_approval", Mock()), \
                    patch.object(watch, "checkpoint", Mock()), \
                    patch.object(watch, "issue_comment",
                                 side_effect=lambda text: comments.append(text)), \
                    patch.object(watch, "execute", Mock()) as execute, \
                    patch.object(watch, "desktop_idle", return_value=False), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    patch.object(watch, "require_driver_runtime", Mock()), \
                    patch.object(watch, "lane_prompt", return_value=(
                        {"text": "continue in full", "sha256": "x", "file": "f",
                         "lane": "315608d2", "source": "registry"}, False)), \
                    patch.object(watch, "lane_in_turn", return_value=False), \
                    patch.object(watch, "heartbeat", Mock()), \
                    patch.object(watch, "report_stale_pickup", Mock()), \
                    patch.object(watch, "store_outcome", Mock()), \
                    patch.object(watch, "store_claim", side_effect=_claim):
                result = watch.poll_dynamic_dispatches(set(), now=now)
        self.assertTrue(claimed, "the lease must be taken before desktop_idle is consulted")
        self.assertEqual(result, "deferred")
        execute.assert_not_called()
        self.assertFalse(any("executing now" in text for text in comments),
                         "a deferred duty never acks as executing")


class SensorHoldReleaseTests(unittest.TestCase):
    """F-HOLD-RELEASE-01: a sensor-class hold moves when its reading reads.

    Captured records (2026-12-01): "terminal HELD (ui-unreadable:
    control-row-unattributed)" observed 17x for `dyn-7304230745-315608d2` and
    "terminal HELD (bind:no session of record could be verified for this lane)"
    22x for `dyn-7304665092-9ecc3453`, while the machine was idle and unblocked
    and the same duty had been "unclaimed for 170017 s while waiting for owner
    desktop idle". Release requires a fresh probe that reads; an unattributed
    control row holds, and a bind-class hold is never touched here.
    """

    ITEM = "dyn-7304230745-315608d2"

    def _run(self, reading, fingerprint="ui-unreadable:control-row-unattributed"):
        from scripts import windows_freebuff_watch as watch
        item = self.ITEM
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "runner"
            state_dir.mkdir()
            (state_dir / f"hold-{item}.json").write_text(json.dumps({
                "dispatch": 7304230745, "thread": "315608d2", "state": "held",
                "fingerprint": fingerprint}), encoding="utf-8")

            def _probe(out, thread, audit, phases, **kwargs):
                target = Path(out) / "probe-surface"
                target.mkdir(parents=True, exist_ok=True)
                (target / "surface.json").write_text(json.dumps(reading), encoding="utf-8")
                return True

            with patch.object(watch, "run_phases", side_effect=_probe) as probe, \
                    patch.object(watch, "AuditLog", Mock()), \
                    patch.object(watch, "clear_duty_hold") as clear, \
                    patch.object(watch, "issue_comment", Mock()), \
                    patch.object(watch, "checkpoint", Mock()):
                released = watch.release_sensor_hold_if_reads(
                    state_dir, item, "315608d2", {"fingerprint": fingerprint})
            stored = list(state_dir.glob(f"hold-probe-{item}-*.json"))
            recorded = json.loads(stored[0].read_text(encoding="utf-8")) if stored else None
        return released, clear, probe, recorded

    def test_a_fresh_probe_that_reads_releases_the_hold(self):
        released, clear, probe, recorded = self._run(
            {"reads": True, "composer": "empty", "band_source": "lane"})
        self.assertTrue(released)
        self.assertTrue(probe.called)
        clear.assert_called_once()
        self.assertTrue(recorded["reading"]["reads"])

    def test_an_unattributed_row_keeps_the_hold(self):
        released, clear, _probe, recorded = self._run(
            {"reads": False, "composer": "occupied", "band_source": "control-row"})
        self.assertFalse(released)
        clear.assert_not_called()
        self.assertFalse(recorded["reading"]["reads"])

    def test_a_reading_that_still_calls_the_row_attributed_is_not_readable(self):
        released, clear, _probe, _recorded = self._run(
            {"reads": True, "composer": "occupied", "band_source": "control-row"})
        self.assertFalse(released)
        clear.assert_not_called()

    def test_a_bind_class_hold_is_never_probed(self):
        released, clear, probe, recorded = self._run(
            {"reads": True}, fingerprint="bind:no session of record could be verified for this lane")
        self.assertFalse(released)
        probe.assert_not_called()
        clear.assert_not_called()
        self.assertIsNone(recorded)

    def test_one_probe_per_stability_window_and_no_lost_record(self):
        """A9: a standing hold is not re-probed on every call.

        Measured 2026-12-05: the release ran on every tick - and twice inside
        one tick, from the marker path and the store-only refusal path - so a
        hold whose reading had not changed launched a capture-plus-OCR phase
        child each time. The probe records are named to the second, so the
        second probe overwrote the first verdict. One recorded probe now stands
        for the window, and the hold is still only released from a fresh read.
        """
        from scripts import windows_freebuff_watch as watch
        item = self.ITEM
        fingerprint = "ui-unreadable:control-row-unattributed"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "runner"
            state_dir.mkdir()
            (state_dir / f"hold-{item}.json").write_text(json.dumps({
                "dispatch": 7304230745, "thread": "315608d2", "state": "held",
                "fingerprint": fingerprint}), encoding="utf-8")

            def _probe(out, thread, audit, phases, **kwargs):
                target = Path(out) / "probe-surface"
                target.mkdir(parents=True, exist_ok=True)
                (target / "surface.json").write_text(json.dumps(
                    {"reads": False, "band_source": "control-row"}), encoding="utf-8")
                return True

            with patch.object(watch, "run_phases", side_effect=_probe) as probe, \
                    patch.object(watch, "AuditLog", Mock()), \
                    patch.object(watch, "clear_duty_hold") as clear, \
                    patch.object(watch, "issue_comment", Mock()), \
                    patch.object(watch, "checkpoint", Mock()):
                hold = {"fingerprint": fingerprint}
                first = watch.release_sensor_hold_if_reads(state_dir, item, "315608d2", hold)
                second = watch.release_sensor_hold_if_reads(state_dir, item, "315608d2", hold)
            records = list(state_dir.glob(f"hold-probe-{item}-*.json"))
        self.assertFalse(first)
        self.assertFalse(second)
        self.assertEqual(probe.call_count, 1, "one probe per stability window")
        self.assertEqual(len(records), 1, "no verdict is overwritten")
        clear.assert_not_called()

    def test_a_store_only_sensor_hold_is_named_and_probed(self):
        from scripts import windows_freebuff_watch as watch
        # R3 keeps a terminal hold in the store too, so the refusal is the only
        # record when no hold-*.json marker exists (measured 22:01:10Z, 29x).
        hold = watch.sensor_hold_from_refusal(
            "terminal HELD (ui-unreadable:control-row-unattributed)")
        self.assertEqual(hold.get("fingerprint"), "ui-unreadable:control-row-unattributed")
        self.assertEqual(watch.sensor_hold_from_refusal("terminal HELD (bind:no session of record)"), {})
        self.assertEqual(watch.sensor_hold_from_refusal("a live claim held by another claimant"), {})


class InterlockReleaseTests(unittest.TestCase):
    """Measured 2026-12-02: ``interlock-dyn-7270029324-f90f01e9.json`` was written
    at 12:57:56Z by the observe-running path (its body: "observe-running: driver
    tree termination unverified") and never released, so every tick from 13:10:36Z
    through 18:46:40Z refused with a message that named no file, and no verb
    existed to write the release. The refusal has to name the stuck checkpoint and
    the release that clears it, or the ledger only grows.
    """

    STUCK = "interlock-dyn-7270029324-f90f01e9.json"
    STUCK_RELEASE = "interlock-released-dyn-7270029324-f90f01e9.json"

    def test_the_stuck_interlock_is_named_with_its_release(self):
        known = {self.STUCK, "desktop-interlock.json", "interlock-released-7111294374.json"}
        self.assertEqual(watch.unreleased_interlocks(known), [self.STUCK])
        detail = watch.interlock_refusal_detail(watch.unreleased_interlocks(known))
        self.assertIn(self.STUCK, detail)
        self.assertIn(self.STUCK_RELEASE, detail)

    def test_a_released_pair_is_not_an_offender(self):
        known = {"interlock-liveness-20261202-090152-0d7e2f37.json",
                 "interlock-released-liveness-20261202-090152-0d7e2f37.json"}
        self.assertEqual(watch.unreleased_interlocks(known), [])

    def test_the_desktop_interlock_answers_to_its_one_release_name(self):
        # 2026-12-04: the tick checked the literal interlock-released-7111294374
        # while the release verb derived interlock-released-desktop, so a release
        # written once was invisible to the reader - two homes for one record.
        # The reader now judges it by the same single mapping the verb writes.
        self.assertEqual(watch.unreleased_interlocks({"desktop-interlock.json"}),
                         ["desktop-interlock.json"])
        self.assertEqual(watch.unreleased_interlocks(
            {"desktop-interlock.json", "interlock-released-7111294374.json"}), [])

    def test_the_release_verb_writes_what_every_consumer_reads(self):
        # Fixture for the single home: a release written once by the verb clears
        # the record for the reader, the refusal detail and the tick's gate.
        written = []
        known = {"desktop-interlock.json"}
        detail = watch.interlock_refusal_detail(watch.unreleased_interlocks(known))
        self.assertIn("interlock-released-7111294374.json", detail)
        with patch.object(watch, "_ledger_names", lambda: sorted(known)), \
                patch.object(watch, "checkpoint",
                             lambda name, event: (written.append(name), known.add(name))):
            release = watch.release_interlock("desktop-interlock.json", "termination verified")
        self.assertEqual(release, "interlock-released-7111294374.json")
        self.assertEqual(written, ["interlock-released-7111294374.json"])
        self.assertEqual(watch.unreleased_interlocks(known), [])

    def test_a_driver_watch_release_is_a_pointer_not_a_release(self):
        # The external release tool wrote its record outside the ledger, where no
        # consumer reads it. It is named as a pointer, never counted as a release.
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        (directory / "interlock-released-dyn-7388911906-2ae32937.json").write_text("{}")
        self.assertEqual(watch.local_interlock_releases(directory),
                         ["interlock-released-dyn-7388911906-2ae32937.json"])
        self.assertEqual(watch.unreleased_interlocks({"desktop-interlock.json"}),
                         ["desktop-interlock.json"])

    def test_release_writes_the_matching_checkpoint(self):
        written = []
        with patch.object(watch, "_ledger_names", lambda: [self.STUCK]), \
                patch.object(watch, "checkpoint",
                             lambda name, event: written.append((name, event))):
            release = watch.release_interlock(self.STUCK, "the action is over")
        self.assertEqual(release, self.STUCK_RELEASE)
        self.assertEqual(written[0][0], self.STUCK_RELEASE)
        self.assertEqual(written[0][1]["interlock"], self.STUCK)
        self.assertEqual(written[0][1]["state"], "released")

    def test_release_refuses_a_checkpoint_that_is_not_in_the_ledger(self):
        # A typo must not write a release that later reads as evidence. The read
        # is the live ledger (_ledger_names), not the monitor cache: a lock
        # written since the last cached read must still be releasable.
        written = []
        with patch.object(watch, "_ledger_names", lambda: [self.STUCK]), \
                patch.object(watch, "checkpoint",
                             lambda name, event: written.append(name)):
            with self.assertRaises(ValueError):
                watch.release_interlock("interlock-dyn-7270029324-f90f01e0.json")
        self.assertEqual(written, [])

    def test_release_refuses_a_release_checkpoint(self):
        with self.assertRaises(ValueError):
            watch.release_interlock(self.STUCK_RELEASE)
        with self.assertRaises(ValueError):
            watch.release_interlock("hold-some-hold.json")

    def test_cli_lists_and_releases_against_the_ledger(self):
        with patch.object(watch, "checkpoints", lambda: {self.STUCK}), \
                patch("builtins.print") as printed:
            self.assertEqual(watch._cli(["--list-interlocks"]), 0)
        printed.assert_called_once_with(self.STUCK)

    def test_cli_release_writes_the_pair_and_prints_it(self):
        written = []
        with patch.object(watch, "_ledger_names", lambda: [self.STUCK]), \
                patch.object(watch, "checkpoint",
                             lambda name, event: written.append(name)), \
                patch("builtins.print") as printed:
            self.assertEqual(watch._cli(
                ["--release-interlock", self.STUCK, "--reason", "action is over"]), 0)
        self.assertEqual(written, [self.STUCK_RELEASE])
        printed.assert_called_once_with(self.STUCK_RELEASE)

    def test_cli_names_an_unreachable_ledger_instead_of_raising(self):
        def boom():
            raise RuntimeError("ledger unreachable")
        with patch.object(watch, "_ledger_names", boom), \
                patch("builtins.print") as printed:
            self.assertEqual(watch._cli(["--release-interlock", self.STUCK]), 2)
        self.assertIn("refused", printed.call_args.args[0])
        self.assertIn("ledger unreachable", printed.call_args.args[0])


class PinLandsOnMainTests(unittest.TestCase):
    """Measured 2026-12-02: cutting a cure branch made HEAD its own upstream, so
    ``worktree_head`` returned an unmerged commit (daefde35) and every claim would
    have stamped a wrong pin. The R13 guard lived only on the adoption path.
    """

    HEAD = "a" * 40

    def test_a_pushed_but_unmerged_head_is_refused(self):
        with patch.object(watch, "_pinned_head", return_value=None), \
                patch.object(watch, "_head_pair", return_value=("ok", self.HEAD, self.HEAD)), \
                patch.object(watch, "_head_reachable_from_origin_main", return_value=False):
            self.assertIsNone(watch.worktree_head())

    def test_a_landed_head_is_returned(self):
        with patch.object(watch, "_pinned_head", return_value=None), \
                patch.object(watch, "_head_pair", return_value=("ok", self.HEAD, self.HEAD)), \
                patch.object(watch, "_head_reachable_from_origin_main", return_value=True):
            self.assertEqual(watch.worktree_head(), self.HEAD)

    def test_the_refusal_names_origin_main(self):
        with patch.object(watch, "_runtime_pin", return_value=None), \
                patch.object(watch, "_head_pair", return_value=("ok", self.HEAD, self.HEAD)), \
                patch.object(watch, "_head_reachable_from_origin_main", return_value=False):
            detail = watch.head_refusal_detail()
        self.assertIn("origin/main", detail)
        self.assertIn(self.HEAD[:8], detail)


class HeadReachabilityPredicateTests(unittest.TestCase):
    """The predicate itself, against a real repository - not a patched answer.

    Every PinLandsOnMainTests case patches the predicate, so this class is what
    proves the subprocess test and the stale-ref fallback actually decide.
    """

    def _repo(self, tmp):
        root = Path(tmp)

        def git(*args):
            return subprocess.run(["git", *args], cwd=root, check=True,
                                  capture_output=True, text=True)

        git("init", "-q")
        git("config", "user.email", "pin@example.com")
        git("config", "user.name", "pin")
        (root / "landed.txt").write_text("landed", encoding="utf-8")
        git("add", "landed.txt")
        git("commit", "-q", "-m", "landed")
        landed = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "-b", "cure")
        (root / "cure.txt").write_text("cure", encoding="utf-8")
        git("add", "cure.txt")
        git("commit", "-q", "-m", "cure")
        unmerged = git("rev-parse", "HEAD").stdout.strip()
        git("update-ref", "refs/remotes/origin/main", landed)
        return root, landed, unmerged

    def test_a_landed_commit_is_reachable_and_a_branch_head_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, landed, unmerged = self._repo(tmp)
            self.assertTrue(watch._head_reachable_from_origin_main(root, landed))
            self.assertFalse(watch._head_reachable_from_origin_main(root, unmerged))
