"""Surface integrity before any send: the two captured failures, and the accept path.

Fixtures are the readings measured on the pinned parser's own OCR path against
the two frames the deliver phase captured while it reached
``clear-foreign-composer``:

* 2026-11-30T00:55:16Z  attempts/dyn-7263199512-315608d2-2026-11-30T005412Z
* 2026-11-30T01:00:42Z  attempts/dyn-7263199512-315608d2-2026-11-30T010042Z

Both are running turns (warm=1231). The "foreign text" the clear refused
("Log in with Bitbucket Cloud", "Protected by reCAPTCHA") is the adjacent
in-app browser pane, read because the composer band was never clipped: the
column-edge detector fell back to the full 1800 px width. The idle send arrow
paints 219 warm pixels, and the old running rule counted 120, so an idle lane
read as mid-turn too.
"""
import itertools
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageOps

from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_dispatch as dispatch_module

PANE_TEXT = (
    "Mission pass 1 O Stop mission ning 48:31 Plan Mission Skills Build "
    "DeepSeek V4.1 Flash Efficient Local O Log in with GitHub "
    "Log in with Bitbucket Cloud By logging in or signing up, you are "
    "our SaaS Agreement and Privacy Policy Protected by reCAPTCHA."
)
IDLE_TEXT = ""  # the composer's own row on both captures read blank


def frame_with_warm(count):
    image = Image.new("RGB", (1800, 1131), (252, 250, 248))
    left, top, right, bottom = dispatch.SURFACE_CONTROL_REGION
    if count:
        draw = ImageDraw.Draw(image)
        # A block of exactly `count` warm pixels at the control position.
        side = int(count ** 0.5)
        draw.rectangle([left + 40, top + 20, left + 40 + side, top + 20 + side],
                       fill=(226, 98, 40))
    return image


class CapturedSurfaceTests(unittest.TestCase):
    def test_a_running_turn_is_refused_by_name(self):
        reading = dispatch.surface_reading(frame_with_warm(1231), PANE_TEXT,
                                           digest="d" * 64)
        self.assertEqual(reading["control"], "running")
        self.assertEqual(reading["composer"], "pane-bleed")
        self.assertIn("bitbucket", reading["pane"])

    def test_the_idle_arrow_is_not_a_running_turn(self):
        # 219 warm pixels is the send arrow; the old 120 threshold counted it.
        arrow = frame_with_warm(219)
        self.assertFalse(dispatch.Dispatch.stop_visible(arrow))
        state, warm = dispatch.control_state(arrow)
        self.assertEqual(state, "arrow")
        self.assertGreaterEqual(warm, 200)
        square = frame_with_warm(1231)
        self.assertTrue(dispatch.Dispatch.stop_visible(square))
        state, warm = dispatch.control_state(square)
        self.assertEqual(state, "running")
        self.assertGreaterEqual(warm, 1000)

    def test_pane_text_never_reads_as_composer_text(self):
        reading = dispatch.surface_reading(frame_with_warm(219), PANE_TEXT)
        self.assertEqual(reading["composer"], "pane-bleed")
        self.assertNotEqual(reading["composer"], "occupied")

    def test_an_empty_row_with_a_placeholder_is_empty(self):
        reading = dispatch.surface_reading(
            frame_with_warm(219), "Ask Freebuff... Use / for commands, @ for files")
        self.assertEqual(reading["composer"], "empty")
        self.assertIsNotNone(reading["placeholder"])

    def test_an_app_running_marker_is_a_running_lane(self):
        reading = dispatch.surface_reading(frame_with_warm(219), "O Stop mission")
        self.assertEqual(reading["composer"], "lane-running")

    def test_real_composer_text_is_occupied(self):
        reading = dispatch.surface_reading(frame_with_warm(219), "continue in full")
        self.assertEqual(reading["composer"], "occupied")


class ComposerClearPassTests(unittest.TestCase):
    """The clear must empty the editor it actually faces, not a fixed burst."""

    def _instance(self):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.label = "lane"
        instance.composer_renderer = 11
        instance.renderer_alive = lambda handle: True
        instance.user = Mock()
        instance.user.PostMessageW.return_value = True
        return instance

    def test_a_draft_longer_than_one_burst_is_cleared_in_passes(self):
        """Measured 11:17Z on 73d281c8: 320 backspaces left a 700-char draft's
        tail, and the clear refused a composer it could have emptied."""
        instance = self._instance()
        instance._CLEAR_BACKSPACES = 4
        instance._clear_readback = Mock(side_effect=[
            (False, "-ead 2:12:19\"). Change not", None),
            (True, "", "Ask Freebuff... Use / for commands, @ for files")])
        instance.clear_composer("own-draft-clear", {"control": "lane composer"})
        cleared = [c.kwargs for c in instance.audit.append.call_args_list
                   if c.kwargs.get("step_id") == "composer-cleared"]
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["passes"], 2)
        self.assertEqual(cleared[0]["characters"], 8)
        self.assertEqual(instance.user.PostMessageW.call_count, 24)

    def test_a_draft_that_survives_every_pass_still_refuses_by_name(self):
        instance = self._instance()
        instance._CLEAR_BACKSPACES = 4
        instance._CLEAR_PASSES = 3
        instance._clear_readback = Mock(return_value=(False, "still there", None))
        instance._dismiss_with_keys = Mock()
        with self.assertRaises(RuntimeError) as caught:
            instance.clear_composer("own-draft-clear", {"control": "lane composer"})
        self.assertIn("composer-clear-refused", str(caught.exception))
        steps = [c.kwargs.get("step_id") for c in instance.audit.append.call_args_list]
        self.assertNotIn("composer-cleared", steps)


class PreflightRefusalTests(unittest.TestCase):
    def _instance(self, folder, readings):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: frame_with_warm(1231)
        queue = list(readings)
        instance.measure_surface = lambda frame: {"band": dispatch.SURFACE_COMPOSER_ROW,
                                                  **(queue.pop(0) if queue else readings[-1])}
        instance.prepare_draft = Mock(side_effect=AssertionError("prepared on a bad surface"))
        instance.send_draft = Mock(side_effect=AssertionError("sent on a bad surface"))
        # No leftover draft on these surfaces: the own-draft probe reads an
        # empty input band and finds nothing of its own to adopt.
        instance.input_text_region = lambda frame, step="composer-input": (630, 900, 1265, 1010)
        instance.read_lines = Mock(return_value=[])
        return instance

    def _running(self):
        reading = dispatch.surface_reading(frame_with_warm(1231), PANE_TEXT)
        reading["row_sha256"] = "row"
        return reading

    def _arrow(self, row="row", text=""):
        reading = dispatch.surface_reading(frame_with_warm(219), text)
        reading["row_sha256"] = row
        return reading

    def test_each_captured_timestamp_refuses_within_two_probes(self):
        for stamp in ("2026-11-30T00:55:16Z", "2026-11-30T01:00:42Z"):
            with tempfile.TemporaryDirectory() as folder:
                instance = self._instance(folder, [self._running()])
                with self.assertRaises(dispatch.UIUnreadable) as caught:
                    instance.surface_preflight(budget=20.0, poll=0)
                error = caught.exception
                self.assertEqual(error.check, "lane-in-turn", stamp)
                receipt = json.loads((Path(folder) / "failure.json").read_text(encoding="utf-8"))
                self.assertEqual(receipt["fault"], "UI_UNREADABLE")
                self.assertEqual(receipt["check"], "lane-in-turn")
                self.assertLessEqual(receipt["probes"], 2, stamp)
                self.assertLessEqual(receipt["budget_seconds"], 20.0)
                self.assertGreaterEqual(receipt["observed"]["warm"], 1000, stamp)
                instance.prepare_draft.assert_not_called()

    def test_a_verified_empty_surface_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [self._arrow(), self._arrow()])
            instance.prepare_draft = Mock()
            instance.send_draft = Mock()
            instance.deliver_when_free(wait_seconds=5, poll=0)
            instance.prepare_draft.assert_called_once()
            instance.send_draft.assert_called_once()
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["state"], "surface-verified")
            self.assertEqual(receipt["reading"]["control"], "arrow")

    def _turn(self):
        """A running turn with the composer row blank (no pane text in the band)."""
        reading = dispatch.surface_reading(frame_with_warm(1231), "")
        reading["row_sha256"] = "row"
        return reading

    def test_a_launch_duty_waits_the_turn_out_and_sends_at_the_boundary(self):
        """The gate receipt on #295 (c.7264792576) authorises this wait.

        `deliver_when_free` used to clamp its window to the 20 s probe budget and
        refuse the first `running` read, so the duty never reached the boundary
        (every attempt: probes 1, 3 s). Waiting is not accepting: the send still
        needs the arrow, an empty row and a row that repeats.
        """
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(
                folder, [self._turn(), self._turn(),
                         self._arrow(), self._arrow()])
            instance.prepare_draft = Mock()
            instance.send_draft = Mock()
            instance.deliver_when_free(wait_seconds=5, poll=0)
            instance.prepare_draft.assert_called_once()
            instance.send_draft.assert_called_once()
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(
                encoding="utf-8"))
            self.assertEqual(receipt["state"], "surface-verified")
            self.assertEqual(receipt["probes"], 4)
            self.assertEqual(receipt["reading"]["control"], "arrow")

    def test_the_boundary_wait_is_bounded_and_never_accepts(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [self._turn()])
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.5, poll=0, await_boundary=True)
            self.assertEqual(caught.exception.check, "lane-in-turn")
            instance.prepare_draft.assert_not_called()
            record = json.loads((Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["fault"], "UI_UNREADABLE")
            self.assertEqual(record["check"], "lane-in-turn")
            # It waited the turn out rather than refusing the first read.
            self.assertGreater(record["probes"], 1)

    def test_a_launch_duty_still_refuses_an_occupied_composer_at_once(self):
        """Only the turn is waited out; every other refusal stays decisive."""
        with tempfile.TemporaryDirectory() as folder:
            reading = dispatch.surface_reading(frame_with_warm(219), "continue in full")
            reading["row_sha256"] = "row"
            instance = self._instance(folder, [reading])
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=5.0, poll=0, await_boundary=True)
            self.assertEqual(caught.exception.check, "composer-not-empty")
            record = json.loads((Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["probes"], 1)

    def test_a_launch_duty_queues_when_the_turn_outlasts_the_window(self):
        """The queue half of #295 c.7264792576: a long turn is not a wall.

        Measured 09:33Z on efca1b38: lane 1 in one long turn refused every
        launch duty (``lane-in-turn``, warm=1231, waited 300 s) and the duty
        re-armed forever. A verified-empty composer inside the card's column,
        with the control painting the running state and the row repeating, is
        the app's queue state; the send is the Return key, not the stop disc.
        """
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [self._turn(), self._turn()])
            instance.prepare_draft = Mock()
            instance.queue_submit = Mock(return_value={"state": "queued"})
            instance.send_draft = Mock(side_effect=AssertionError("clicked the stop disc"))
            instance.deliver_when_free(wait_seconds=5, poll=0, queue_when_busy=True)
            instance.prepare_draft.assert_called_once()
            instance.queue_submit.assert_called_once()
            instance.send_draft.assert_not_called()
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(
                encoding="utf-8"))
            self.assertEqual(receipt["state"], "surface-verified-queue")
            self.assertEqual(receipt["reading"]["control"], "running")
            self.assertEqual(receipt["reading"]["composer"], "empty")

    def test_a_queue_submit_is_accepted_only_when_the_composer_empties(self):
        with tempfile.TemporaryDirectory() as folder:
            occupied = dispatch.surface_reading(frame_with_warm(1231), "DELIVERY-PROOF x")
            occupied["row_sha256"] = "row"
            queued = self._turn()
            instance = self._instance(folder, [occupied, queued])
            instance.clear_composer = Mock()
            instance._consume_composer_write = Mock()
            with patch.object(dispatch.osal, "_WindowsInputApi", return_value=Mock()):
                outcome = instance.queue_submit()
            self.assertEqual(outcome["state"], "queued")
            instance._consume_composer_write.assert_called_once_with(focused=True)
            instance.clear_composer.assert_not_called()

    def test_an_uncertain_queue_submit_preserves_the_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            first = dispatch.surface_reading(frame_with_warm(1231), "DELIVERY-PROOF x")
            first["row_sha256"] = "row"
            kept = dispatch.surface_reading(frame_with_warm(1231), "DELIVERY-PROOF x")
            kept["row_sha256"] = "row"
            instance = self._instance(folder, [first, kept])
            instance.clear_composer = Mock()
            instance._consume_composer_write = Mock()
            with patch.object(dispatch.osal, "_WindowsInputApi", return_value=Mock()), \
                    patch.object(dispatch.time, "sleep", return_value=None), \
                    patch.object(dispatch.time, "monotonic", side_effect=[0, 0, 99]):
                with self.assertRaises(dispatch.UIUnreadable) as caught:
                    instance.queue_submit()
            self.assertEqual(caught.exception.check, "queue-refused")
            instance.clear_composer.assert_not_called()

    def test_the_queue_receipt_outranks_a_model_guess_about_the_editor(self):
        """Measured 09:55Z on d91e9cee: the badge question answered 0.1 and parked
        the duty after the anchored band had already read the editor empty twice."""
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.queue_ok = True
        instance.scoped_input = True
        instance.standing = False
        instance.text = "DELIVERY-PROOF x"
        instance.label = "Lane 1"
        instance.recovering = True
        instance.reestablish_if_reloaded = Mock()
        class _Frame:
            size = (1800, 1131)

        instance.settle_view = Mock(return_value=_Frame())
        instance.frame = Mock(return_value=_Frame())
        instance.verify_lane = Mock()
        instance.verify_tier = Mock()
        instance.turn_running = Mock(return_value=True)
        instance.locate_placeholder = Mock(return_value=None)
        instance.input_text_region = Mock(return_value=(630, 900, 1265, 1010))
        instance.read_lines = Mock(return_value=[])
        instance.expired_with_staged_mission = Mock(return_value=False)
        instance.composer_written_route = Mock(return_value=None)
        instance.yes = Mock(side_effect=AssertionError("asked the model about a badge"))
        instance.locate_exact_text = Mock(return_value=[700, 950])
        instance.act = Mock()
        instance.verify_draft = Mock()
        with patch.object(dispatch.time, "sleep", return_value=None):
            instance.prepare_draft()
        instance.yes.assert_not_called()
        steps = [call.kwargs.get("step_id") for call in instance.audit.append.call_args_list]
        self.assertIn("composer-empty-primary", steps)
        focus = [call for call in instance.act.call_args_list
                 if call.args and call.args[0] == "focus-verified-composer"]
        self.assertEqual(focus[0].args[2]["point"], [700, 950])

    def test_a_scrolled_draft_is_read_by_its_visible_window(self):
        """Measured 10:10Z on 07c3d979: the editor held the prompt and showed its
        tail; the whole-text ratio refused it and parked a delivered duty."""
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        text = ("DELIVERY-PROOF 4a8f2c61 - post exactly one comment on issue 295 "
                "in Treystu/harness and put two timer reads taken at least 20 "
                "seconds apart each quoting the session remaining value")
        visible = "at least 20 seconds apart each quoting the session remaining value"
        instance.read_lines = Mock(return_value=[visible])
        self.assertTrue(instance.saw_text("read-exact-draft", None, (0, 0, 1, 1), text))
        instance.read_lines = Mock(return_value=["Log in with Bitbucket Cloud and sign up"])
        self.assertFalse(instance.saw_text("read-exact-draft", None, (0, 0, 1, 1), text))

    def test_a_garbled_middle_window_is_read_as_the_draft(self):
        """Measured 17:36Z on a3069ca0 (DELIVERY-PROOF-12, deliver.jsonl):
        the typed draft's retry read was a middle window with one OCR
        garble inside it ('timerread11436hangenothingelse' for
        'timer read 1: 14:36', 'timer read 2: 14:14'). Change') and its
        last line clipped by the band, so it was neither an exact window
        nor the target's tail, and verify_draft refused a draft the
        cleanup path then identified as this dispatch's own by a
        50-character run. A shared run of 30+ normalised characters is
        the same proof at the fidelity the read actually has."""
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        text = ("DELIVERY-PROOF 7c4d2e91-dd6b76bb\n"
                "Post exactly one comment on issue #295 in Treystu/harness "
                "(gh issue comment 295 --repo Treystu/harness --body-file "
                "<file>). Its first line must be exactly:\n"
                "DELIVERY-PROOF 7c4d2e91-dd6b76bb\n"
                "Below that line put two timer reads taken at least 20 "
                "seconds apart, each quoting the \"Session remaining\" value "
                "your session shows (for example: \"timer read 1: 14:36\", "
                "\"timer read 2: 14:14\"). Change nothing else in the "
                "repository for this duty and do not open a PR.")
        instance.read_lines = Mock(return_value=[
            "your session shows (for example: \"timer read 1: 14:36hange "
            "nothing else in the repository for this duty and do not"])
        self.assertTrue(instance.saw_text("read-exact-draft-retry", None, (0, 0, 1, 1), text))
        steps = [call.kwargs.get("step_id") for call in instance.audit.append.call_args_list]
        self.assertIn("read-exact-draft-retry-run-window", steps)

    def test_a_short_run_does_not_verify_a_draft(self):
        """The run floor is the gate: a reading that shares only a short
        generic run with the wanted text is not the draft."""
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        text = ("DELIVERY-PROOF 7c4d2e91-dd6b76bb\n"
                "Post exactly one comment on issue #295 in Treystu/harness. "
                "Change nothing else in the repository for this duty and "
                "do not open a PR.")
        instance.read_lines = Mock(return_value=[
            "a note to post exactly one comment when ready, nothing more"])
        self.assertFalse(instance.saw_text("read-exact-draft", None, (0, 0, 1, 1), text))

    def test_visual_prompt_similarity_cannot_authorize_clear(self):
        prior_readings = [
            "post exactly one comment on issue 295 in Treystu/harness and put two",
            'at least 20 seconds apart, each quoting the "Session session shows',
            '8f2c61-07c3d979Post exactly one 1: 12:41", "timer read ling else',
            "is duty and do not o",
            "decision packets recorded before execution; a pass executes without asking",
            "from the next unfinished item and file STATUS",
        ]
        with tempfile.TemporaryDirectory() as folder:
            runner = Path(folder)
            prior = runner / "dyn-7276756070-315608d2"
            prior.mkdir()
            (prior / "prompt.txt").write_text(" ".join(prior_readings), encoding="utf-8")
            deliver = runner / "dyn-7281553559-315608d2" / "deliver"
            deliver.mkdir(parents=True)
            instance = self._instance(str(deliver), [self._turn()])
            instance.text = "DELIVERY-PROOF b33f1d42-974af7de"
            instance.act = Mock()
            instance.composer_write_proof = Mock(side_effect=RuntimeError("value unavailable"))
            for reading in [*prior_readings, instance.text]:
                with self.subTest(reading=reading):
                    instance.read_lines.return_value = [reading]
                    self.assertFalse(instance.own_draft_visible())
                    self.assertFalse(instance.clear_own_draft())
            instance.act.assert_not_called()

    def test_a_short_shared_phrase_does_not_identify_a_draft_as_ours(self):
        """The run floor is the gate: prose that merely shares a short
        generic phrase with an earlier duty's prompt is still foreign text
        and is never cleared on that evidence."""
        with tempfile.TemporaryDirectory() as folder:
            runner = Path(folder)
            old = runner / "dyn-7276756070-315608d2"
            old.mkdir()
            (old / "prompt.txt").write_text(
                "Post exactly one comment on issue #295 in Treystu/harness. "
                "Change nothing else in the repository for this duty.",
                encoding="utf-8")
            deliver = runner / "dyn-7281553559-315608d2" / "deliver"
            deliver.mkdir(parents=True)
            instance = self._instance(str(deliver), [self._turn()])
            instance.text = "DELIVERY-PROOF b33f1d42-974af7de short"
            instance.clear_composer = Mock()
            instance.act = Mock()
            instance.standing = ""
            instance.read_lines = Mock(return_value=[
                "please post exactly one comment when you can, thanks so much"])
            self.assertFalse(instance.own_draft_visible())
            instance.clear_own_draft()
            instance.clear_composer.assert_not_called()




    def test_one_empty_frame_is_not_a_surface(self):
        with tempfile.TemporaryDirectory() as folder:
            first = frame_with_warm(219)
            second = frame_with_warm(219).copy()
            second.putpixel((700, 1000), (0, 0, 0))
            frames = itertools.cycle([first, second])
            instance = self._instance(folder, [self._arrow("row")])
            instance.frame = lambda step: next(frames)
            proofs = itertools.cycle([
                {"band": dispatch.SURFACE_COMPOSER_ROW, **self._arrow("first row")},
                {"band": (400, 800, 800, 850), **self._arrow("second row")},
            ])
            instance.measure_surface = lambda frame: dict(next(proofs))
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "surface-unstable")
            instance.prepare_draft.assert_not_called()

    def test_an_absent_control_on_an_empty_row_is_the_arrow_free_surface(self):
        """item 12 step 3b (#295): an arrow that is not painted cannot be required.

        Measured 2026-12-01 on the live 1920x1140 window: an empty composer with
        the control reading `absent` (warm=0) is exactly the frame two duties
        died on. The send is the Return key, so an empty row that repeats is the
        whole preflight - but a single read is still not a verified surface, and
        an absent control over an occupied row still refuses, and a running
        control is never admitted here (it stays `lane-in-turn`).
        """
        reading = dispatch.surface_reading(frame_with_warm(0), "")
        reading["row_sha256"] = "row"
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [reading, dict(reading)])
            receipt = instance.surface_preflight(budget=5.0, poll=0)
            self.assertEqual(receipt["state"], "surface-verified-arrow-free")
            self.assertEqual(receipt["probes"], 2)
            instance.prepare_draft.assert_not_called()

    def test_occupied_text_is_named(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [self._arrow(text="continue in full")])
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "composer-not-empty")
            record = json.loads((Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertIn("continue in full", record["observed"]["text"])
            # Text in the composer is decisive: no second probe, no budget spent.
            self.assertEqual(record["probes"], 1)



AD_ROW = (700, 870, 1180, 900)
PROMPT_ROW = (650, 962, 1000, 998)
AD_COPY = "Log in with Bitbl Skills Sponsored"


def ad_frame():
    """A frame carrying a Sponsored card directly above the composer."""
    image = Image.new("RGB", (1800, 1131), (252, 250, 248))
    draw = ImageDraw.Draw(image)
    draw.rectangle([AD_ROW[0], AD_ROW[1], AD_ROW[2], AD_ROW[3]],
                   outline=(214, 214, 214))
    draw.rounded_rectangle((628, 940, 1250, 1105), radius=16, fill=(255, 255, 255))
    return image


class AdSurfaceIsolationTests(unittest.TestCase):
    """R1 (#295 c.7265897201): the input read is anchored, never a pixel region.

    The owner identified the delivery blocker as the client's Sponsored card -
    "Log in with Bitbl Skills..." - rendered directly above the composer. The
    old read was a stored rectangle, so rotating ad copy came back as composer
    text and select-all+delete could never clear it. These tests pin the
    replacement behaviour: the band is derived from an anchor the app itself
    draws and never starts above it, ad copy is its own refusal class, and a
    frame with no anchor is refused by name instead of sampled.
    """

    def _dispatch(self, folder, lines):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: ad_frame()
        instance.read_line_boxes = lines
        return instance

    @staticmethod
    def _lines(seen):
        def read(step, frame, region, scale=2):
            seen.append((step, tuple(region)))
            left, top, right, bottom = region
            out = []
            if top <= AD_ROW[1] and bottom >= AD_ROW[3]:
                out.append({"text": AD_COPY, "box": AD_ROW})
            if top <= PROMPT_ROW[1] and bottom >= PROMPT_ROW[3]:
                out.append({"text": "Ask Freebuff... Use / for commands, @ for files",
                            "box": PROMPT_ROW})
            return out
        return read

    def test_the_band_never_starts_above_its_anchor(self):
        band = dispatch.input_band_from_anchor(PROMPT_ROW, (1800, 1131))
        self.assertLess(band[1], PROMPT_ROW[1])
        self.assertGreater(band[1], AD_ROW[3])  # the ad row is outside the read
        self.assertLessEqual(band[2], dispatch.COMPOSER_CARD_RIGHT)

    def test_the_control_row_anchor_also_sits_below_the_ad(self):
        # Live geometry on 0d89c20c: the chip sits at y=1064 under a toolbar at
        # 1020-1030, so the band stops above the toolbar and below the ad.
        band = dispatch.input_row_band((660, 1064, 820, 1078), (1800, 1131))
        self.assertEqual(band[1], 900)
        self.assertEqual(band[3], 1010)
        # The band starts at the ad row's bottom edge: no ad pixel is inside it.
        self.assertGreaterEqual(band[1], AD_ROW[3])
        self.assertLessEqual(band[2], dispatch.COMPOSER_CARD_RIGHT)
        self.assertLess(band[0], 660)

    def test_a_stored_rectangle_cannot_cross_the_card_edge(self):
        clipped = dispatch.clip_to_card(dispatch.COMPOSER_TEXT)
        self.assertLessEqual(clipped[2], dispatch.COMPOSER_CARD_RIGHT)
        grown = dispatch.composer_text_region(PROMPT_ROW, (1800, 1131))
        self.assertLessEqual(grown[2], dispatch.COMPOSER_CARD_RIGHT)

    def test_ad_copy_is_its_own_class_not_composer_text(self):
        reading = dispatch.surface_reading(frame_with_warm(219), AD_COPY)
        self.assertEqual(reading["composer"], "ad-surface")
        self.assertIn("bitbl", reading["ad"])
        self.assertNotEqual(reading["composer"], "occupied")

    def test_the_real_read_isolates_the_input_and_never_sees_the_ad(self):
        with tempfile.TemporaryDirectory() as folder:
            seen = []
            instance = self._dispatch(folder, self._lines(seen))
            reading = instance.measure_surface(ad_frame())
            self.assertTrue(reading["input_located"])
            self.assertEqual(reading["band_source"], "prompt-line")
            self.assertEqual(reading["composer"], "empty")
            self.assertEqual(reading["ad"], [])
            self.assertNotIn("bitbl", reading["text"].casefold())
            # The band the input text was read through starts below the ad row.
            input_bands = [region for step, region in seen
                           if not step.endswith("-prompt")]
            self.assertTrue(input_bands)
            for region in input_bands:
                self.assertGreater(region[1], AD_ROW[3])

    def test_a_frame_without_an_anchor_is_refused_not_sampled(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._dispatch(
                folder, lambda step, frame, region, scale=2: [])
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.locate_input_band(ad_frame())
            self.assertEqual(caught.exception.check, "input-unlocated")
            self.assertEqual(caught.exception.refusal_class, "MISREAD")
            reading = instance.measure_surface(ad_frame())
            self.assertFalse(reading["input_located"])
            # A14: no stored rectangle is substituted. There is no band to
            # report, no text read through the ad slot's rows and no digest
            # taken from them; the cause travels instead.
            self.assertIsNone(reading["band"])
            self.assertEqual(reading["text"], "")
            self.assertEqual(reading["sha256"], "")
            self.assertIn("no stored rectangle was sampled", reading["locate_error"])


class RefusalTaxonomyTests(unittest.TestCase):
    """AD_SURFACE and FOREIGN_TEXT are distinct classes (#295 c.7265897201)."""

    def _instance(self, folder, reading):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: frame_with_warm(219)
        instance.measure_surface = lambda frame: dict(reading)
        instance.prepare_draft = Mock()
        instance.send_draft = Mock()
        return instance

    def test_ad_surface_files_as_ad_surface(self):
        reading = dispatch.surface_reading(frame_with_warm(219), AD_COPY)
        reading["row_sha256"] = "row"
        reading["input_located"] = True
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, reading)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "AD_SURFACE")
            self.assertEqual(caught.exception.refusal_class, "AD_SURFACE")
            record = json.loads(
                (Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["refusal_class"], "AD_SURFACE")
            self.assertEqual(record["observed"]["composer"], "ad-surface")
            instance.prepare_draft.assert_not_called()

    def test_real_input_text_still_files_as_foreign_text(self):
        reading = dispatch.surface_reading(frame_with_warm(219), "continue in full")
        reading["row_sha256"] = "row"
        reading["input_located"] = True
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, reading)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "composer-not-empty")
            self.assertEqual(caught.exception.refusal_class, "FOREIGN_TEXT")
            record = json.loads(
                (Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["refusal_class"], "FOREIGN_TEXT")

    # R19 (#295): the measured 2026-11-30 re-pin read (run dyn-7287174198):
    # the control-row band [630,900,1265,1010] read Lane 1's own conversation
    # prose - a status sentence about a promotion gate - and the single word
    # "promoted" filed the delivery as AD_SURFACE. The Sponsored card's
    # measured copy is "Log in with Bitbl Skills Sponsored"; "promoted" is
    # ordinary prose in this fleet's work product, not ad evidence.
    MEASURED_PROSE = (
        "vision PASS on rendered surfaces + scope flush items closed or "
        "promote when met, verify live on production, keep the readines "
        "on the promoted state.")

    def test_promoted_prose_is_not_an_ad_surface(self):
        reading = dispatch.surface_reading(frame_with_warm(219), self.MEASURED_PROSE)
        self.assertEqual(reading["ad"], [])
        self.assertEqual(reading["composer"], "occupied")

    def test_control_row_prose_files_as_misread_not_foreign_text(self):
        # An unmeasured control-row strip is a fixed band, not the input's own
        # line: text sampled through it cannot be attributed to the input, so it
        # files as a MISREAD (the retry class), never as a foreign draft.
        reading = dispatch.surface_reading(frame_with_warm(219), self.MEASURED_PROSE)
        reading["row_sha256"] = "row"
        reading["input_located"] = True
        reading["band_source"] = "control-row"
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, reading)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "control-row-unattributed")
            self.assertEqual(caught.exception.refusal_class, "MISREAD")
            record = json.loads(
                (Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["refusal_class"], "MISREAD")

    def test_an_attributed_control_row_names_the_real_draft(self):
        # When the card's own top edge was measured, the band starts inside the
        # card and the text provably is the input's. dyn-7305558847 held exactly
        # this: an owner draft in the composer of a paused lane, refused as
        # "unattributed", which re-armed the duty instead of preserving the draft.
        reading = dispatch.surface_reading(frame_with_warm(0), self.MEASURED_PROSE)
        reading["row_sha256"] = "row"
        reading["input_located"] = True
        reading["band_source"] = "control-row"
        reading["band_attributed"] = True
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, reading)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "composer-not-empty")
            self.assertEqual(caught.exception.refusal_class, "FOREIGN_TEXT")
            record = json.loads(
                (Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["refusal_class"], "FOREIGN_TEXT")

    def test_prompt_line_occupied_still_files_as_foreign_text(self):
        # The prompt-line band IS the input's own line: text read through it
        # is attributable, and the FOREIGN_TEXT protection is unchanged.
        reading = dispatch.surface_reading(frame_with_warm(219), "continue in full")
        reading["row_sha256"] = "row"
        reading["input_located"] = True
        reading["band_source"] = "prompt-line"
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, reading)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "composer-not-empty")
            self.assertEqual(caught.exception.refusal_class, "FOREIGN_TEXT")


class ArrowFreeSubmitTests(unittest.TestCase):
    """item 12 step 3b (#295): an invisible arrow is not a condition of a send.

    Measured 2026-12-01 on the live 1920x1140 window: the composer is empty and
    the send control reads `absent` (warm=0) on two duties in the same hour, so
    the old preflight refused every one of them by name. The submission is the
    Return key - the channel queue_submit already proved on this renderer - and
    the arrow is recorded as evidence, never required.
    """

    def _instance(self, folder, readings):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: frame_with_warm(0)
        queue = list(readings)
        instance.measure_surface = lambda frame: {"band": dispatch.SURFACE_COMPOSER_ROW,
                                                  **(queue.pop(0) if queue else readings[-1])}
        instance.input_text_region = lambda frame, step="composer-input": (630, 900, 1265, 1010)
        instance.read_lines = Mock(return_value=[])
        return instance

    def _empty(self, row="row"):
        reading = dispatch.surface_reading(frame_with_warm(0), "")
        reading["row_sha256"] = row
        return reading

    def test_an_empty_row_with_an_unreadable_control_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder, [self._empty(), self._empty()])
            instance.prepare_draft = Mock()
            seen = {}
            instance.send_draft = Mock(side_effect=lambda: seen.update(
                arrow_free=getattr(instance, "_arrow_free_submit", False)))
            instance.deliver_when_free(wait_seconds=5, poll=0)
            instance.prepare_draft.assert_called_once()
            instance.send_draft.assert_called_once()
            self.assertTrue(seen.get("arrow_free"))
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(
                encoding="utf-8"))
            self.assertEqual(receipt["state"], "surface-verified-arrow-free")
            self.assertEqual(receipt["reading"]["control"], "absent")
            # The mode is per delivery: the next one must prove its own surface.
            self.assertFalse(instance._arrow_free_submit)

    def test_an_arrow_free_send_does_not_demand_the_outline(self):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.yes = Mock()
        blank = frame_with_warm(0)
        self.assertIsNone(instance.send_arrow_point(blank, (0, 0, 10, 10), arrow_free=True))
        instance.yes.assert_not_called()
        with self.assertRaises(RuntimeError):
            instance.send_arrow_point(blank, (0, 0, 10, 10), arrow_free=False)

    def test_the_sender_submits_with_return_when_the_parameters_say_so(self):
        instance = object.__new__(dispatch.Dispatch)
        instance.thread = "thread"
        instance.text = "mission"
        instance.standing = False
        instance.audit = Mock()
        instance.click = Mock()
        instance._consume_composer_write = Mock()
        instance.send_deadline = time.monotonic() + 60
        blank = frame_with_warm(0)
        instance.frame = lambda step: blank
        occupied = dispatch.surface_reading(blank, "continue in full")
        empty = dispatch.surface_reading(blank, "")
        readings = [occupied, empty]
        instance.measure_surface = lambda frame: dict(readings.pop(0) if readings else empty)
        with patch.object(dispatch.osal, "_WindowsInputApi") as api:
            api.return_value.type_text = Mock()
            instance.send("send", {"thread": "thread", "text": "mission",
                                   "submit": "return-key", "point": [1, 1],
                                   "size": [1800, 1131]})
            api.return_value.type_text.assert_called_once_with("\n")
        instance._consume_composer_write.assert_called_once_with(focused=True)
        instance.click.assert_not_called()


class OcrCropBoundTests(unittest.TestCase):
    """A band wider than the engine limit is capped, never dropped (item 14).

    Measured 2026-12-02, duty 7272821133 on a 1920x1140 window: the control-row
    band spans the full frame width, the 2x crop was 3840 px, the OCR engine
    threw, ``locate_chip`` returned None as it must, and - the composer holding
    a draft, so its prompt line was hidden - the delivery refused as
    ``input-unlocated``. The window had grown past the calibrated 1800x1131 and
    the composer's last anchor died of the crop's size, not of the layout.
    """

    def _instance(self, folder):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.image_ops = ImageOps
        return instance

    def test_the_upscale_is_capped_at_the_engine_width(self):
        self.assertEqual(dispatch.ocr_scale(1920, 2),
                         dispatch.OCR_MAX_WIDTH / 1920)
        self.assertEqual(dispatch.ocr_scale(1800, 2), 2.0)
        self.assertEqual(dispatch.ocr_scale(1920, 1), 1.0)
        self.assertEqual(dispatch.ocr_scale(4000, 2), 1.0)
        self.assertEqual(dispatch.ocr_scale(0, 2), 2.0)

    def test_a_full_width_band_is_read_and_its_boxes_map_back(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder)
            frame = Image.new("RGB", (1920, 1140), (252, 250, 248))
            region = (0, 958, 1920, 1140)
            seen = []

            def run(command, timeout=None):
                seen.append(Path(command[command.index("-Path") + 1]))
                return Mock(ok=True, stdout=json.dumps({"lines": [
                    {"text": "DeepSeek V4.1 Flash Efficient",
                     "words": [{"x": 100.0, "y": 10.0, "w": 200.0, "h": 20.0}]}]}))

            with patch.object(dispatch.osal, "run", side_effect=run):
                lines = instance.read_line_boxes("tier-chip-locate", frame, region)
            self.assertEqual(len(seen), 1)
            with Image.open(seen[0]) as crop:
                self.assertLessEqual(crop.width, dispatch.OCR_MAX_WIDTH)
            scale = dispatch.ocr_scale(1920, 2)
            self.assertEqual(lines[0]["box"], (round(100.0 / scale),
                                              958 + round(10.0 / scale),
                                              round(300.0 / scale),
                                              958 + round(30.0 / scale)))
            self.assertEqual(lines[0]["text"], "DeepSeek V4.1 Flash Efficient")


#: The pinned 1920x1140 window as captured at 11:34Z on 2026-12-02
#: (dyn-7270029324-f90f01e9/deliver/deliver-surface.png): a tinted page, the
#: composer card at (630,937)-(1595,1102), a draft "a" on the card's first text
#: line, and the control row with the mic at 1516 and the send control as a warm
#: rounded square 37x27 at 1548,1062 holding a black 15x15 up-arrow. The model
#: chip read "DeepSeek V4.1 Flash Efficient" with no chevron token, so the chip
#: pair the row locator requires was not there while the row was fully drawn.
LIVE_SIZE = (1920, 1140)
LIVE_CARD = (630, 963, 1595, 1102)
LIVE_DISC = (1548, 1062, 1585, 1089)
LIVE_ARROW = (1559, 1072, 1574, 1087)
LIVE_DRAFT = (717, 990, 725, 1000)
LIVE_ARROW_ROWS = (
    ".......##......",
    "......####.....",
    ".....######....",
    "....########...",
    "...##########..",
    "..###.###.####.",
    ".###..###..####",
    "###...###...###",
    ".#....###....#.",
    "......###......",
    "......###......",
    "......###......",
    "......###......",
    "......###......",
    ".......##......",
)


def live_frame(*, disc=True, arrow=True, card=True):
    image = Image.new("RGB", LIVE_SIZE, (250, 236, 231))
    draw = ImageDraw.Draw(image)
    if card:
        draw.rounded_rectangle(LIVE_CARD, radius=16, fill=(255, 255, 255))
    # The microphone and spinner sit left of the send control on this row; they
    # are dark, never warm, and are exactly what the stored rectangle aimed at.
    draw.rounded_rectangle((1516, 1046, 1530, 1074), radius=6, fill=(90, 84, 82))
    if disc:
        draw.rounded_rectangle((LIVE_DISC[0], LIVE_DISC[1],
                                LIVE_DISC[2] - 1, LIVE_DISC[3] - 1),
                               radius=8, fill=(210, 96, 74))
        if arrow:
            for y, row in enumerate(LIVE_ARROW_ROWS):
                for x, mark in enumerate(row):
                    if mark == "#":
                        draw.point((LIVE_ARROW[0] + x, LIVE_ARROW[1] + y),
                                   fill=(24, 26, 25))
    return image


class LiveComposerAnchorTests(unittest.TestCase):
    """Measured 2026-12-02: a legible composer the driver called unlocatable."""

    def _instance(self, frame):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(tempfile.mkdtemp())
        instance.label = "Lane 2"
        instance.frame = lambda step: frame
        instance.locate_chip = Mock(return_value=None)
        draft = {"text": "a", "box": LIVE_DRAFT}

        def covers(region):
            return region[1] <= draft["box"][1] and region[3] >= draft["box"][3]

        instance.read_line_boxes = Mock(
            side_effect=lambda step, frame, region, scale=2:
                [dict(draft)] if covers(region) else [])
        instance.read_lines = Mock(
            side_effect=lambda step, frame, region, scale=2:
                [draft["text"]] if covers(region) else [])
        return instance

    def test_the_measured_disc_is_the_send_arrow_not_a_running_turn(self):
        frame = live_frame()
        self.assertEqual(dispatch.composer_card_right(frame), 1595)
        disc = dispatch.composer_control_box(frame)
        self.assertEqual(disc, (1548, 1062, 1585, 1089))
        self.assertEqual(dispatch.up_arrow_glyph(frame, disc),
                         (1559, 1072, 1574, 1087))
        state, warm = dispatch.control_state(frame)
        # The count alone is above the running threshold (the live frame read
        # 912 there); the arrow's own glyph is what settles the state.
        self.assertEqual(state, "arrow")
        self.assertGreaterEqual(warm, dispatch.SURFACE_RUNNING_WARM)
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))

    def test_a_filled_square_in_the_same_disc_is_never_an_up_arrow(self):
        frame = live_frame(arrow=False)
        ImageDraw.Draw(frame).rectangle((1561, 1074, 1573, 1086),
                                        fill=(24, 26, 25))
        disc = dispatch.composer_control_box(frame)
        self.assertIsNotNone(disc)
        self.assertIsNone(dispatch.up_arrow_glyph(frame, disc))
        self.assertEqual(dispatch.control_state(frame)[0], "running")
        self.assertTrue(dispatch.Dispatch.stop_visible(frame))

    def test_an_empty_composer_paints_no_control_at_all(self):
        frame = live_frame(disc=False)
        self.assertIsNone(dispatch.composer_control_box(frame))
        self.assertEqual(dispatch.control_state(frame), ("absent", 0))
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))

    def test_the_band_is_anchored_on_the_disc_when_the_chip_caret_is_unreadable(self):
        frame = live_frame()
        instance = self._instance(frame)
        band, source, attributed = instance.locate_input_band(frame)
        self.assertEqual(source, "control-disc")
        self.assertTrue(attributed)
        self.assertEqual(band[1], 963)  # the card's measured top, above the draft
        self.assertLess(band[1], LIVE_DRAFT[1])
        self.assertLessEqual(band[2], 1595)
        reading = instance.measure_surface(frame)
        self.assertTrue(reading["input_located"])
        self.assertEqual(reading["composer"], "occupied")
        self.assertEqual(reading["text"].strip(), "a")
        self.assertEqual(reading["control"], "arrow")
        self.assertEqual(reading["band_source"], "control-disc")

    def test_a_short_draft_is_named_not_refused_as_an_unlocatable_input(self):
        frame = live_frame()
        instance = self._instance(frame)
        instance.prepare_draft = Mock(side_effect=AssertionError("typed over a draft"))
        instance.send_draft = Mock(side_effect=AssertionError("sent a draft"))
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.surface_preflight(budget=5.0, poll=0)
        self.assertEqual(caught.exception.check, "composer-not-empty")
        self.assertEqual(caught.exception.refusal_class, "FOREIGN_TEXT")
        self.assertIn("'a'", str(caught.exception))
        record = json.loads(
            (instance.output / "failure.json").read_text(encoding="utf-8"))
        self.assertEqual(record["observed"]["band_source"], "control-disc")
        self.assertTrue(record["observed"]["band_attributed"])
        self.assertEqual(record["observed"]["text"].strip(), "a")
        self.assertEqual(record["probes"], 1)
        instance.prepare_draft.assert_not_called()
        instance.send_draft.assert_not_called()

    def test_no_measurable_card_still_refuses_the_input_by_name(self):
        # A disc is not an anchor on its own: without the card's own edge the
        # region it was found in cannot be shown to be the composer's, and the
        # stored rectangle it would otherwise fall back on is the pane.
        frame = live_frame(card=False)
        instance = self._instance(frame)
        self.assertIsNone(dispatch.composer_card_right(frame))
        self.assertIsNone(dispatch.composer_control_box(frame))
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.locate_input_band(frame)
        self.assertEqual(caught.exception.check, "input-unlocated")
        self.assertEqual(caught.exception.refusal_class, "MISREAD")

    def _empty_instance(self, frame):
        """An empty composer: no draft, so no OCR line and no warm disc."""
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(tempfile.mkdtemp())
        instance.label = "Lane 2"
        instance.frame = lambda step: frame
        instance.locate_chip = Mock(return_value=None)
        instance.read_line_boxes = Mock(return_value=[])
        instance.read_lines = Mock(return_value=[])
        return instance

    def test_an_empty_composer_is_located_by_its_cards_own_interior(self):
        """A14: the surface a delivery is aimed at had no anchor at all.

        An empty composer paints no control disc, and on a window that is not
        the calibrated size its placeholder line and the model chip's caret are
        exactly what OCR misses - so all three old anchors failed and every
        delivery on the live probe reads refused as ``input-unlocated`` (#844,
        composer='empty', band_source='unlocated'). The composer card's own
        drawn interior is measured on the frame instead, and it is the one
        anchor that is drawn in every state.
        """
        frame = live_frame(disc=False)
        ad = (700, 880, 1180, 940)
        draw = ImageDraw.Draw(frame)
        draw.rectangle(list(ad), outline=(214, 214, 214))
        draw.rectangle((665, 1005, 755, 1015), fill=(60, 60, 60))
        instance = self._empty_instance(frame)
        band, source, attributed = instance.locate_input_band(frame)
        self.assertEqual(source, "card-interior")
        self.assertTrue(attributed)
        # Inside the card this frame drew, above its furniture row, and never
        # touching the Sponsored card above it.
        self.assertGreaterEqual(band[1], LIVE_CARD[1])
        self.assertLess(band[1], band[3])
        self.assertLess(band[3], round(LIVE_SIZE[1] * dispatch.CARD_FURNITURE_RATIO))
        self.assertLessEqual(band[2], LIVE_CARD[2])
        self.assertFalse(dispatch.boxes_overlap(band, ad))
        reading = instance.measure_surface(frame)
        self.assertTrue(reading["input_located"])
        self.assertEqual(reading["composer"], "empty")
        self.assertEqual(reading["band_source"], "card-interior")
        self.assertEqual(reading["locate_error"], "")

    def test_the_card_interior_holds_on_the_calibrated_layout(self):
        """The layout the stored rectangles were measured on, with the ad drawn.

        1800x1131: the card at 640-1251 with its own top at 937, and the
        Sponsored card on the page above it. The band must be inside the card
        and outside the ad, which is the property the stored rectangle could
        not hold on a layout it was not measured on.
        """
        image = Image.new("RGB", (1800, 1131), (250, 236, 231))
        draw = ImageDraw.Draw(image)
        draw.rectangle((700, 870, 1180, 900), outline=(214, 214, 214))
        draw.rectangle((640, 937, 1251, 1110), fill=(255, 255, 255))
        draw.rectangle((660, 1004, 760, 1014), fill=(60, 60, 60))
        instance = self._empty_instance(image)
        band, source, attributed = instance.locate_input_band(image)
        self.assertEqual(source, "card-interior")
        self.assertTrue(attributed)
        self.assertGreaterEqual(band[1], 937)
        self.assertGreater(band[1], AD_ROW[3])
        self.assertLessEqual(band[2], 1251)
        self.assertLess(band[3], round(1131 * dispatch.CARD_FURNITURE_RATIO))
        self.assertFalse(dispatch.boxes_overlap(band, (700, 870, 1180, 900)))

    def test_the_mid_window_composer_layout_is_located(self):
        """Measured 2026-12-04 on the live 1808x1136 window.

        The chat was new, so the composer sat at y 585-729 - mid-window - while
        every anchor was calibrated to the bottom of the window (the prompt
        search started at 0.74 of the height, the card scan at the frame's
        bottom). The live probe read ``band_source: unlocated`` with the
        placeholder plainly drawn on screen. The card scan now covers the whole
        frame and the furniture row is measured from the card's own ink.
        """
        image = Image.new("RGB", (1808, 1136), (253, 234, 226))
        draw = ImageDraw.Draw(image)
        draw.rectangle((650, 585, 1550, 729), fill=(255, 247, 244))
        draw.rectangle((668, 700, 720, 716), fill=(210, 96, 74))
        draw.rectangle((730, 702, 900, 714), fill=(60, 60, 60))
        instance = self._empty_instance(image)
        band, source, attributed = instance.locate_input_band(image)
        self.assertEqual(source, "card-interior")
        self.assertTrue(attributed)
        self.assertGreaterEqual(band[1], 585)
        self.assertLess(band[3], 700)  # above the app's own furniture row
        self.assertGreater(band[3] - band[1], 20)
        self.assertLessEqual(band[2], 1550)

    def test_dark_interior_glyph_does_not_clip_a_left_side_draft(self):
        frame = live_frame(disc=False)
        draw = ImageDraw.Draw(frame)
        draw.line((700, 1032, 800, 1032), fill=(28, 28, 28))
        draw.rectangle((660, 976, 695, 987), fill=(36, 36, 36))
        draw.rectangle((665, 1040, 755, 1050), fill=(60, 60, 60))
        instance = self._empty_instance(frame)
        draft = {"text": "Draft starts on the left", "box": (660, 976, 695, 987)}
        instance.read_line_boxes.side_effect = (
            lambda step, image, band, scale: [draft] if band[0] <= 660 else [])
        reading = instance.measure_surface(frame)
        self.assertLessEqual(reading["band"][0], draft["box"][0])
        self.assertEqual(reading["composer"], "occupied")

    def test_a_transcript_placeholder_cannot_anchor_the_input(self):
        frame = live_frame(disc=False)
        instance = self._empty_instance(frame)
        instance.read_line_boxes.return_value = [
            {"text": "Type a message", "box": (650, 600, 800, 625)},
        ]
        self.assertIsNone(instance.prompt_hit(frame))

    def test_frame_bottom_is_not_a_measured_card_edge(self):
        frame = Image.new("RGB", (1808, 1136), (242, 240, 239))
        draw = ImageDraw.Draw(frame)
        draw.rectangle((650, 920, 1545, 1135), fill=(255, 255, 255))
        self.assertIsNone(dispatch.composer_card_rect(frame))

    def test_card_without_furniture_cannot_prove_an_input_band(self):
        frame = Image.new("RGB", (1808, 1136), (242, 240, 239))
        draw = ImageDraw.Draw(frame)
        draw.rectangle((650, 585, 1545, 729), fill=(255, 247, 244))
        rect = dispatch.composer_card_rect(frame)
        self.assertIsNotNone(rect)
        self.assertIsNone(dispatch.card_interior_band(rect, frame.size))

    def test_the_refusal_names_each_anchor_that_failed(self):
        frame = Image.new("RGB", LIVE_SIZE, (250, 236, 231))
        instance = self._empty_instance(frame)
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.locate_input_band(frame)
        message = str(caught.exception)
        for anchor in ("prompt-line", "control-row", "control-disc",
                       "card-interior"):
            self.assertIn(anchor, message)
        self.assertIn("no stored rectangle was sampled", message)

    def test_a_card_that_reaches_the_frames_top_is_not_an_anchor(self):
        # Card-white to the frame's own top means no page separates the card
        # from the advertisement above it, so the rectangle cannot be shown to
        # exclude the ad slot and is refused rather than assumed.
        frame = Image.new("RGB", LIVE_SIZE, (255, 255, 255))
        self.assertIsNone(dispatch.composer_card_rect(frame))
        instance = self._empty_instance(frame)
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.locate_input_band(frame)
        self.assertEqual(caught.exception.check, "input-unlocated")
        self.assertIn("card-interior", str(caught.exception))

    def test_an_unlocated_input_is_never_sampled_through_a_stored_rectangle(self):
        frame = Image.new("RGB", LIVE_SIZE, (250, 236, 231))
        instance = self._empty_instance(frame)
        reading = instance.measure_surface(frame)
        self.assertFalse(reading["input_located"])
        self.assertIsNone(reading["band"])
        self.assertEqual(reading["text"], "")
        self.assertEqual(reading["composer"], "unreadable")
        self.assertEqual(reading["sha256"], "")
        self.assertIn("prompt-line", reading["locate_error"])
        instance.read_line_boxes.assert_called_once_with(
            "composer-input-locate-prompt", frame, instance.frame_composer_band(frame),
            scale=3)

    def test_ocr_failure_never_counts_as_an_empty_composer(self):
        frame = live_frame(disc=False)
        instance = self._empty_instance(frame)
        instance.locate_input_band = Mock(return_value=(LIVE_CARD, "card-interior", True))
        instance.read_line_boxes.side_effect = RuntimeError("OCR unavailable")
        reading = instance.measure_surface(frame)
        self.assertEqual(reading["composer"], "unreadable")
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.surface_preflight(budget=0.5, poll=0)
        self.assertEqual(caught.exception.check, "input-ocr-failed")

    def test_the_input_region_refuses_instead_of_returning_a_stored_rectangle(self):
        frame = Image.new("RGB", LIVE_SIZE, (250, 236, 231))
        instance = self._empty_instance(frame)
        with self.assertRaises(dispatch.UIUnreadable):
            instance.input_text_region(frame)

    def test_the_preflight_files_the_unlocated_cause(self):
        frame = Image.new("RGB", LIVE_SIZE, (250, 236, 231))
        instance = self._empty_instance(frame)
        instance.prepare_draft = Mock()
        instance.send_draft = Mock()
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.surface_preflight(budget=0.01, poll=0)
        self.assertEqual(caught.exception.check, "input-unlocated")
        record = json.loads(
            (instance.output / "failure.json").read_text(encoding="utf-8"))
        self.assertIn("card-interior", record["observed"]["locate_error"])
        instance.prepare_draft.assert_not_called()
        instance.send_draft.assert_not_called()

    def test_the_send_target_is_the_disc_not_the_microphone(self):
        frame = live_frame()
        instance = self._instance(frame)
        region = instance.send_region(frame)
        self.assertTrue(dispatch.boxes_overlap(region, LIVE_DISC))
        point = dispatch._send_arrow_bbox(frame, region=region)
        self.assertIsNotNone(point)
        self.assertGreaterEqual(point[0], LIVE_DISC[0])
        self.assertLessEqual(point[0], LIVE_DISC[2])
        self.assertGreaterEqual(point[1], LIVE_DISC[1])
        self.assertLessEqual(point[1], LIVE_DISC[3])


class ForeignDraftClearedOnStandingDeliveryTests(unittest.TestCase):
    """Owner ruling c.7323245569 (2026-12-01T19:41:38Z) amends F-COMPOSER-DRAFT-01.

    Foreign or leftover composer text is relayed verbatim with its SHA, then
    cleared, then the steering prompt typed and sent. Measured 2026-12-04: a
    standing delivery on the SCMessenger duty (`0319b9f6`) found the owner's
    draft in the composer and refused `composer-not-empty` at the surface, so
    the duty stayed owed; the ruling is what makes the lane proceed.
    """

    def _dispatch(self, readings, clear_effect=None):
        dispatch = object.__new__(dispatch_module.Dispatch)
        dispatch.label = "SCMessenger Audit Lane"
        dispatch.standing = True
        dispatch.audit = Mock()
        dispatch.thread = "0319b9f6"
        dispatch.frame = Mock(return_value=Image.new("RGB", (1808, 1136)))
        dispatch.measure_surface = Mock(side_effect=readings)
        dispatch.verify_composer_session = Mock()
        dispatch.adopt_own_draft = Mock(return_value=False)
        dispatch.control_running = Mock(return_value=False)
        dispatch.composer_write_proof = Mock(return_value=(
            Mock(binding={"renderer": "42"}), "Owner's exact draft"))
        dispatch.relay_draft_before_clear = Mock(return_value=("a" * 64, 123))
        dispatch.focus_composer_for_clear = Mock(return_value=[630, 932, 1539, 1012])
        dispatch.act = Mock(side_effect=clear_effect)
        dispatch._surface_record = Mock()
        dispatch._surface_fault = lambda *a, **k: RuntimeError(a[0])
        return dispatch

    @staticmethod
    def _reading(composer, text="", source="prompt-line", attributed=True):
        return {"composer": composer, "control": "arrow", "warm": 0,
                "band": [649, 601, 1265, 648], "band_source": source,
                "band_attributed": attributed, "input_located": True,
                "text": text, "row_sha256": "a" * 64, "placeholder": "",
                "pane": [], "ad": [], "size": [1808, 1136]}

    def test_the_owner_draft_is_relayed_then_cleared_then_the_surface_accepted(self):
        occupied = self._reading("occupied", "Continue the burndown with two more")
        empty = self._reading("empty")
        dispatch = self._dispatch([occupied, empty, empty])
        receipt = dispatch.surface_preflight(budget=0.5, poll=0.0,
                                            clear_foreign=True)
        self.assertEqual(receipt["state"], "surface-verified")
        dispatch.relay_draft_before_clear.assert_called_once_with("Owner's exact draft")
        self.assertIsNone(dispatch._foreign_clear_guard)
        dispatch.act.assert_called_once()
        # The focus click is what makes the clear's keys land, and it is taken
        # from the band measured on this frame, never a calibrated strip.
        dispatch.focus_composer_for_clear.assert_called_once()
        cleared = [call.kwargs for call in dispatch.audit.append.call_args_list
                   if call.kwargs.get("step_id") == "composer-foreign-cleared"]
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["band"], [649, 601, 1265, 648])
        self.assertEqual(cleared[0]["band_source"], "prompt-line")

    def test_a_draft_that_survives_the_clear_is_still_refused(self):
        occupied = self._reading("occupied", "Continue the burndown with two more")
        dispatch = self._dispatch([occupied, occupied, occupied])
        with self.assertRaises(RuntimeError) as caught:
            dispatch.surface_preflight(budget=0.5, poll=0.0, clear_foreign=True)
        # Named as a clear that could not empty the editor, not as a second
        # composer-not-empty: measured 2026-12-04, the live run relayed and
        # cleared (seq 17-18) and the composer still held the draft at seq 36.
        self.assertIn("composer-clear-refused", str(caught.exception))
        dispatch.act.assert_called_once()

    def test_a_non_standing_dispatch_never_clears_a_draft(self):
        occupied = self._reading("occupied", "Continue the burndown with two more")
        dispatch = self._dispatch([occupied, occupied])
        dispatch.standing = False
        with self.assertRaises(RuntimeError) as caught:
            dispatch.surface_preflight(budget=0.5, poll=0.0)
        self.assertIn("composer-not-empty", str(caught.exception))
        dispatch.act.assert_not_called()
        dispatch.relay_draft_before_clear.assert_not_called()


    def test_relay_failure_prevents_focus_clear_and_clear_verification(self):
        occupied = self._reading("occupied", "Draft preview")
        dispatch = self._dispatch([occupied])
        dispatch.relay_draft_before_clear.side_effect = RuntimeError(
            "composer-foreign-relay-unconfirmed")
        with self.assertRaisesRegex(RuntimeError, "composer-foreign-relay-unconfirmed"):
            dispatch.surface_preflight(budget=0.5, poll=0.0, clear_foreign=True)
        dispatch.focus_composer_for_clear.assert_not_called()
        dispatch.act.assert_not_called()
        self.assertNotIn("composer-foreign-cleared", [
            call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list])

    def test_failed_clear_is_not_logged_as_success(self):
        occupied = self._reading("occupied", "Draft preview")
        dispatch = self._dispatch([occupied], RuntimeError("changed after relay"))
        with self.assertRaisesRegex(RuntimeError, "changed after relay"):
            dispatch.surface_preflight(budget=0.5, poll=0.0, clear_foreign=True)
        self.assertIsNone(dispatch._foreign_clear_guard)
        self.assertNotIn("composer-foreign-cleared", [
            call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list])

    def test_relay_stores_full_exact_editor_value(self):
        import hashlib
        import json

        draft = " \n" + ("sample " * 90) + " \u2603\t"
        expected_sha = hashlib.sha256(draft.encode("utf-8")).hexdigest()
        dispatch = self._dispatch([])
        with patch("scripts.windows_freebuff_watch.post_queue_comment",
                   side_effect=lambda body: {"id": 123, "body": body}) as post:
            sha, comment_id = dispatch_module.Dispatch.relay_draft_before_clear(dispatch, draft)
        body = post.call_args.args[0]
        self.assertEqual(json.loads(body.rsplit("\n    ", 1)[1]), draft)
        self.assertEqual((sha, comment_id), (expected_sha, 123))
        self.assertIn(expected_sha, body)

    def test_relay_refuses_a_truncated_backend_echo(self):
        dispatch = self._dispatch([])
        with patch("scripts.windows_freebuff_watch.post_queue_comment",
                   return_value={"id": 123, "body": "truncated"}):
            with self.assertRaisesRegex(RuntimeError, "composer-foreign-relay-unconfirmed"):
                dispatch_module.Dispatch.relay_draft_before_clear(dispatch, "Exact editor value")


    def test_a_value_changed_after_relay_cannot_be_deleted(self):
        import hashlib

        instance = self._dispatch([])
        binding = {"renderer": "42"}
        instance._foreign_clear_guard = (
            binding, hashlib.sha256(b"relayed value").hexdigest())
        instance.composer_write_proof = Mock(return_value=(Mock(binding=binding), "new value"))
        instance._dismiss_with_keys = Mock()
        with self.assertRaisesRegex(RuntimeError, "composer-foreign-changed-after-relay"):
            instance.clear_composer("composer-foreign-clear", {"control": f"{instance.label} composer"})
        instance._dismiss_with_keys.assert_not_called()

    def test_a_relayed_value_still_requires_empty_readback_after_delete(self):
        import hashlib

        instance = self._dispatch([])
        binding = {"renderer": "42"}
        draft = "relayed value"
        instance._foreign_clear_guard = (
            binding, hashlib.sha256(draft.encode()).hexdigest())
        instance.composer_write_proof = Mock(return_value=(Mock(binding=binding), draft))
        instance.composer_renderer = 42
        instance.renderer_alive = Mock(return_value=True)
        instance._dismiss_with_keys = Mock()
        with patch.object(dispatch_module.time, "sleep"), self.assertRaisesRegex(
                RuntimeError, "composer-write-clear-unconfirmed"):
            instance.clear_composer("composer-foreign-clear", {"control": f"{instance.label} composer"})
        instance._dismiss_with_keys.assert_called_once_with(42)
        self.assertNotIn("composer-cleared", [
            call.kwargs.get("step_id") for call in instance.audit.append.call_args_list])


    def test_foreign_and_own_drafts_remain_untouched_until_a_turn_boundary(self):
        occupied = self._reading("occupied", "Draft preview")
        busy = {**occupied, "control": "running"}
        empty = self._reading("empty")
        instance = self._dispatch([busy, occupied, empty, empty])
        read = instance.measure_surface

        def traced_read(frame):
            if read.call_count == 1:
                instance.adopt_own_draft.assert_not_called()
                instance.relay_draft_before_clear.assert_not_called()
                instance.act.assert_not_called()
            return read(frame)

        instance.measure_surface = traced_read
        receipt = instance.surface_preflight(budget=0.5, poll=0, await_boundary=True,
                                             clear_foreign=True)
        self.assertEqual(receipt["state"], "surface-verified")
        instance.adopt_own_draft.assert_called_once()
        instance.relay_draft_before_clear.assert_called_once()
        instance.act.assert_called_once()

    def test_a_turn_starting_after_relay_prevents_delete(self):
        import hashlib

        instance = self._dispatch([])
        binding = {"renderer": "42"}
        draft = "relayed value"
        instance._foreign_clear_guard = (
            binding, hashlib.sha256(draft.encode()).hexdigest())
        instance.composer_write_proof = Mock(return_value=(Mock(binding=binding), draft))
        instance.composer_renderer = 42
        instance.renderer_alive = Mock(return_value=True)
        instance.control_running = Mock(return_value=True)
        instance._dismiss_with_keys = Mock()
        with self.assertRaisesRegex(RuntimeError, "composer-clear-lane-running"):
            instance.clear_composer("composer-foreign-clear", {"control": f"{instance.label} composer"})
        instance._dismiss_with_keys.assert_not_called()


class ComposerRowRepeatTests(unittest.TestCase):
    """An empty row that a blinking caret repaints is still the same row.

    Measured 2026-12-04: after the SCMessenger duty's draft was cleared, the
    empty composer failed the byte-for-byte repeat and the delivery refused
    surface-unstable; the caret inside the band is what changed the pixels.
    """

    @staticmethod
    def _reading(composer="empty", sha="a" * 64, band=(630, 932, 1539, 1012),
                 placeholder="Ask Freebuff... Use / for commands, @ for files"):
        return {"composer": composer, "row_sha256": sha, "band": list(band),
                "placeholder": placeholder}

    def test_a_caret_repaint_of_the_same_empty_row_repeats(self):
        first = self._reading(sha="a" * 64)
        second = self._reading(sha="b" * 64)
        self.assertTrue(dispatch.Dispatch.row_repeats(first, second))

    def test_an_occupied_row_is_still_judged_on_its_pixels(self):
        first = self._reading(composer="occupied", sha="a" * 64)
        second = self._reading(composer="occupied", sha="b" * 64)
        self.assertFalse(dispatch.Dispatch.row_repeats(first, second))

    def test_two_anchors_of_one_row_are_one_row(self):
        # control-disc, then the card's own interior: different rectangles,
        # same editor - measured after a live clear.
        disc = self._reading(sha="a" * 64, band=(630, 900, 1539, 1000))
        interior = self._reading(sha="b" * 64, band=(630, 958, 1539, 1012))
        self.assertTrue(dispatch.Dispatch.row_repeats(disc, interior))

    def test_a_row_that_moved_is_not_the_same_row(self):
        first = self._reading(sha="a" * 64)
        second = self._reading(sha="b" * 64, band=(630, 700, 1539, 780))
        self.assertFalse(dispatch.Dispatch.row_repeats(first, second))

    def test_a_reading_without_a_band_is_never_accepted_as_a_repeat(self):
        first = self._reading(sha="a" * 64, band=(0, 0, 0, 0))
        second = self._reading(sha="b" * 64, band=(0, 0, 0, 0))
        self.assertFalse(dispatch.Dispatch.row_repeats(first, second))


    def test_identical_hashes_do_not_prove_an_unmeasured_band(self):
        previous = self._reading()
        for band in ((630, 932, 630, 1012), (1, 1, 5, 5), ()):
            with self.subTest(band=band):
                self.assertFalse(dispatch.Dispatch.row_repeats(
                    previous, self._reading(band=band)))


class EmptyEditorPointTests(unittest.TestCase):
    """The typing point comes from the band the locator measured.

    Measured 2026-12-04 on the SCMessenger duty: the surface had verified the
    composer empty on its anchored band, then prepare asked a model about a Tab
    badge on the calibrated strip (642, 937, 1195, 1048) and refused at 0.14 and
    0.15 against 0.90. The badge is not drawn in that state and the editor need
    not be inside that strip.
    """

    BAND = (630, 958, 1539, 1012)

    def _dispatch(self, receipt):
        dispatch = object.__new__(dispatch_module.Dispatch)
        dispatch.label = "SCMessenger Audit Lane"
        dispatch.audit = Mock()
        dispatch.yes = Mock()
        dispatch.surface_receipt = receipt
        return dispatch

    def test_the_delivery_surfaces_own_proof_is_the_answer(self):
        dispatch = self._dispatch({"state": "surface-verified",
                                   "reading": {"band": list(self.BAND)}})
        point = dispatch.empty_editor_point(Mock(), self.BAND)
        dispatch.yes.assert_not_called()
        self.assertEqual(point, [1084, 985])
        row = [call.kwargs for call in dispatch.audit.append.call_args_list
               if call.kwargs.get("step_id") == "composer-empty-primary"][-1]
        self.assertEqual(row["band"], list(self.BAND))
        self.assertEqual(row["source"], "the delivery surface's own anchored reads")

    def test_without_a_receipt_the_model_is_asked_on_the_measured_band(self):
        dispatch = self._dispatch(None)
        dispatch.empty_editor_point(Mock(), self.BAND)
        dispatch.yes.assert_called_once()
        region = dispatch.yes.call_args.kwargs["region"]
        self.assertEqual(region, self.BAND)
        self.assertNotEqual(region, (642, 937, 1195, 1048))

    def test_the_click_is_the_centre_of_that_band(self):
        dispatch = self._dispatch({"state": "surface-verified-arrow-free"})
        point = dispatch.empty_editor_point(Mock(), (640, 900, 1200, 1000))
        self.assertEqual(point, [920, 950])


class StagedTextPrimaryReadTests(unittest.TestCase):
    """An exact OCR read of the staged text is proof, not a prompt for a guess.

    Measured 2026-12-04 on the SCMessenger duty: the draft was typed and read
    back verbatim (`acontinueinfull`), then Jev answered 0.19 to "does the
    visible text read exactly ..." and the delivery stopped with the message in
    the composer. The 0.90 threshold is untouched; a partial read still asks.
    """

    BAND = (630, 958, 1539, 1012)
    TEXT = "continue in full"

    def _dispatch(self, lines):
        dispatch = object.__new__(dispatch_module.Dispatch)
        dispatch.text = self.TEXT
        dispatch.thread = "0319b9f6"
        dispatch.phase = "deliver"
        dispatch.composer_text_region = self.BAND
        dispatch.audit = Mock()
        dispatch.yes = Mock()
        dispatch.saw_text = Mock(return_value=True)
        dispatch.read_line_boxes = Mock(return_value=lines)
        return dispatch

    def test_an_exact_read_back_is_the_proof(self):
        dispatch = self._dispatch([{"text": "continue in full"}])
        dispatch._read_staged_text(Mock())
        dispatch.yes.assert_not_called()
        row = [call.kwargs for call in dispatch.audit.append.call_args_list
               if call.kwargs.get("step_id") == "verify-staged-text-primary"][-1]
        self.assertEqual(row["band"], list(self.BAND))

    def test_the_read_is_tolerant_of_how_the_editor_wraps_it(self):
        dispatch = self._dispatch([{"text": "continue in"}, {"text": "full"}])
        dispatch._read_staged_text(Mock())
        dispatch.yes.assert_not_called()

    def test_a_partial_read_still_asks_the_model(self):
        dispatch = self._dispatch([{"text": "continue in fu"}])
        dispatch._read_staged_text(Mock())
        dispatch.yes.assert_called_once()
        self.assertEqual(dispatch.yes.call_args.args[0], "verify-staged-text")


    def test_staged_exactness_reads_full_band_before_model_crop(self):
        instance = self._dispatch([
            {"text": "continue in full", "box": (650, 970, 750, 985)},
            {"text": "unrelated words", "box": (650, 989, 760, 1001)},
        ])
        instance._read_staged_text(Image.new("RGB", (1808, 1136)))
        instance.yes.assert_called_once()
        self.assertEqual(instance.read_line_boxes.call_args.args[2], self.BAND)

    def test_surface_proof_is_reset_after_failed_or_completed_delivery(self):
        for abort in (False, True):
            with self.subTest(abort=abort):
                instance = self._dispatch([])
                instance.adopt_own_draft = Mock()
                instance.surface_preflight = Mock(return_value={"state": "surface-verified"})
                instance.prepare_draft = Mock()
                instance.send_draft = Mock()
                if abort:
                    instance.send_draft.side_effect = RuntimeError("send failed")
                    instance.clear_own_draft = Mock()
                    with self.assertRaisesRegex(RuntimeError, "send failed"):
                        instance.deliver_when_free()
                else:
                    instance.deliver_when_free()
                self.assertIsNone(instance.surface_receipt)

    def test_extra_words_do_not_pass_as_an_exact_primary_read(self):
        instance = self._dispatch([{"text": "continue in full and send more"}])
        instance._read_staged_text(Mock())
        instance.yes.assert_called_once()


if __name__ == "__main__":
    unittest.main()
