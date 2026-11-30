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
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image, ImageDraw

from scripts import windows_freebuff_dispatch as dispatch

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


class PreflightRefusalTests(unittest.TestCase):
    def _instance(self, folder, readings):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: frame_with_warm(1231)
        queue = list(readings)
        instance.measure_surface = lambda frame: dict(queue.pop(0) if queue else readings[-1])
        instance.prepare_draft = Mock(side_effect=AssertionError("prepared on a bad surface"))
        instance.send_draft = Mock(side_effect=AssertionError("sent on a bad surface"))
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

    def test_one_empty_frame_is_not_a_surface(self):
        with tempfile.TemporaryDirectory() as folder:
            first = frame_with_warm(219)
            second = frame_with_warm(219).copy()
            second.putpixel((700, 1000), (0, 0, 0))
            frames = itertools.cycle([first, second])
            instance = self._instance(folder, [self._arrow("row")])
            instance.frame = lambda step: next(frames)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "surface-unstable")
            instance.prepare_draft.assert_not_called()

    def test_an_absent_control_is_named(self):
        with tempfile.TemporaryDirectory() as folder:
            reading = dispatch.surface_reading(frame_with_warm(0), "")
            reading["row_sha256"] = "row"
            instance = self._instance(folder, [reading])
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.surface_preflight(budget=0.01, poll=0)
            self.assertEqual(caught.exception.check, "send-control-unreadable")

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


if __name__ == "__main__":
    unittest.main()
