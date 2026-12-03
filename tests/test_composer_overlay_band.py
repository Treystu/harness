"""The composer survives an overlay: the canary frames, pinned.

Measured 2026-12-03 on the owner's canary. Two runs refused to deliver:

* ``dyn-7266893401-315608d2`` 17:14:36Z - ``ui-unreadable: input-unlocated``.
  The frame is 1800x1131 and the adjacent browser pane's own white card sits on
  the rows ``composer_card_right`` samples (runs ending at 1788 and 1678), so
  the edge is unmeasurable and ``composer_control_box`` -- which requires it --
  refused the send disc the app had plainly drawn. With a draft hiding the
  prompt line, the composer had no anchor at all and the read was refused.
* ``dyn-7270028906-2ae32937`` 17:05:03Z - ``verify-staged-text`` 0.42. The band
  the prompt line derived ran to 1488, past the composer card's own edge, so
  the crop the model was asked about carried the region beside the composer --
  and an advertising card and a "Resume mission" toast sat across it.

The fixtures are crops of those two runs' own ``after-freebuff.png`` frames
(``tests/fixtures/composer-overlay/``), reassembled onto a 1800x1131 canvas with
the neighbouring pane's white card restored to its measured place.
"""
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from scripts import windows_freebuff_dispatch as dispatch

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "composer-overlay"
FRAMES = ("frame-2ae32937.png", "frame-315608d2.png")

FRAME_SIZE = (1800, 1131)
CROP_ORIGIN = (380, 620)
PAGE = (255, 247, 244)      # the measured page inside the app window
PANE = (255, 255, 255)      # the adjacent browser pane's own white card
PANE_LEFT = 1241
PANE_RIGHT = 1790


def canary_frame(name):
    """One run's frame, reassembled with the pane that defeats the edge scan."""
    image = Image.new("RGB", FRAME_SIZE, PAGE)
    crop = Image.open(FIXTURES / name).convert("RGB")
    image.paste(crop, CROP_ORIGIN)
    image.paste(Image.new("RGB", (PANE_RIGHT - PANE_LEFT, FRAME_SIZE[1]), PANE),
                (PANE_LEFT, 0))
    return image


class ControlAnchorTests(unittest.TestCase):
    """The send control is an anchor even when the card edge is unmeasurable."""

    def test_the_pane_still_defeats_the_edge_scan(self):
        """The reason the anchor is needed, pinned rather than assumed."""
        for name in FRAMES:
            with self.subTest(frame=name):
                frame = canary_frame(name)
                self.assertIsNone(dispatch.composer_card_right(frame))
                self.assertIsNone(dispatch.composer_control_box(frame))

    def test_the_drawn_send_control_is_found_without_the_edge(self):
        for name in FRAMES:
            with self.subTest(frame=name):
                frame = canary_frame(name)
                box = dispatch.composer_control_candidate(frame)
                self.assertIsNotNone(box)
                width, height = box[2] - box[0], box[3] - box[1]
                self.assertGreaterEqual(width, dispatch.CONTROL_MIN_SIDE)
                self.assertLessEqual(width, dispatch.CONTROL_MAX_SIDE)
                self.assertGreaterEqual(height, dispatch.CONTROL_MIN_SIDE)
                self.assertLessEqual(height, dispatch.CONTROL_MAX_SIDE)
                self.assertIsNotNone(dispatch.up_arrow_glyph(frame, box))

    def test_the_locator_resolves_the_disc_instead_of_refusing(self):
        for name in FRAMES:
            with self.subTest(frame=name):
                frame = canary_frame(name)
                instance = object.__new__(dispatch.Dispatch)
                instance.audit = Mock()
                instance.prompt_hit = Mock(return_value=None)
                instance.locate_chip = Mock(return_value=None)
                band, source, _attributed = instance.locate_input_band(frame)
                self.assertEqual(source, "control-disc")
                self.assertIn(dispatch.COMPOSER[0], (band[0], dispatch.COMPOSER[0]))
                self.assertLessEqual(band[2], dispatch.composer_card_edge(frame))
                # The band sits on the control's row, not on the transcript above it.
                self.assertLessEqual(band[3], dispatch.composer_control_candidate(frame)[3])

    def test_a_frame_with_no_control_still_refuses_by_name(self):
        frame = Image.new("RGB", FRAME_SIZE, PAGE)
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.prompt_hit = Mock(return_value=None)
        instance.locate_chip = Mock(return_value=None)
        with self.assertRaises(dispatch.UIUnreadable) as caught:
            instance.locate_input_band(frame)
        self.assertIn("input-unlocated", str(caught.exception))


class StagedTextLineTests(unittest.TestCase):
    """The confirmation's band is the staged text's own lines."""

    DRAFT = ("as endpoint (the 13 CircleCI contexts) is the rail of record for "
             "every landing claim. Defects never park: iterate the named cure "
             "or demonstrate a fixed point with evidence. Continue now.")
    LINES = [
        {"text": "Control what your AI agents can do Learn More",
         "box": (280, 30, 790, 60)},
        {"text": "Resume mission", "box": (660, 155, 800, 185)},
        {"text": "as endpoint (the 13 CircleCI contexts) is the rail of record",
         "box": (640, 200, 1180, 226)},
        {"text": "Defects never park: iterate the named cure or demonstrate a",
         "box": (640, 228, 1180, 254)},
        {"text": "fixed point with evidence. Continue now.", "box": (640, 256, 1100, 282)},
    ]

    def test_only_the_staged_lines_are_kept(self):
        band = dispatch.matching_lines_band(self.LINES, self.DRAFT)
        self.assertIsNotNone(band)
        self.assertEqual(band[0], 640 - 6)
        self.assertEqual(band[1], 200 - 4)
        self.assertEqual(band[2], 1180 + 6)
        self.assertEqual(band[3], 282 + 4)

    def test_a_short_or_absent_match_is_not_a_band(self):
        self.assertIsNone(dispatch.matching_lines_band([], self.DRAFT))
        self.assertIsNone(dispatch.matching_lines_band(self.LINES, "continue"))

    def test_the_overlay_alone_never_matches(self):
        overlay = [line for line in self.LINES if line["box"][1] < 190]
        self.assertIsNone(dispatch.matching_lines_band(overlay, self.DRAFT))
