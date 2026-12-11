"""Item-12: the composer row must be resolved, not refused as unattributed.

Both reads below are the real captures that produced
``ui-unreadable: control-row-unattributed``:

* the app's own placeholder, OCR'd with ``Ask`` read as ``Bsk``
  (#844 c.7304284328), and
* the control-row strip landing on the transcript's tail for duty 918dad1a
  (#295 c.7306309475).

Click-then-blind-type is untouched by this module: nothing here sends, and no
composer read is used to substitute for a send.
"""

from __future__ import annotations

import unittest

from scripts import windows_freebuff_dispatch as d

PLACEHOLDER = "send a message to continue. Bsk Freebuff... Use / for commands, @ for files"
TRANSCRIPT = ("On the #413 branch, map the credential refusal to 401 driver _ route, "
              "not just /api/driver/step, keep real outages at 50")


class Audit:
    def __init__(self):
        self.rows = []

    def append(self, kind, **kw):
        self.rows.append((kind, kw))


class Frame:
    size = (1800, 1131)

    def crop(self, box):
        return self


class Probe:
    """Stands in for the dispatcher's OCR: one text answer per band top."""

    def __init__(self, by_top):
        self.by_top = by_top
        self.audit = Audit()

    def read_line_boxes(self, step, frame, band, scale=3):
        return [{"text": self.by_top.get(band[1], "")}]


BAND = (0, 900, 1200, 1010)          # control-row band; height == INPUT_ROW_HEIGHT
ROW = BAND[3] - BAND[1]


class ComposerRowResolutionTests(unittest.TestCase):
    """These cases were module-level functions, which `unittest discover`
    never loads: CI reported a green suite that never ran them. As methods of
    a TestCase both runners load the same eight cases, and no assertion
    changed."""

    def test_captured_placeholder_reads_as_an_empty_composer(self):
        """The captured hint is the app saying 'nothing typed here'."""
        self.assertIs(d.composer_text_is_empty(PLACEHOLDER), True)

    def test_blank_reads_as_empty(self):
        self.assertIs(d.composer_text_is_empty(""), True)

    def test_captured_transcript_is_not_empty(self):
        self.assertIs(d.composer_text_is_empty(TRANSCRIPT), False)

    def test_an_owner_draft_is_never_empty(self):
        self.assertIs(d.composer_text_is_empty("Fix the 401 mapping please"), False)

    def test_control_row_band_is_resolved_to_the_input_row(self):
        """Strip on the transcript, input's own line empty -> that row, not a refusal."""
        probe = Probe({900: TRANSCRIPT, 900 - ROW: ""})
        resolved = d.Dispatch._resolve_control_row(probe, Frame(), BAND)
        self.assertIsNotNone(resolved)
        band, text = resolved
        self.assertEqual(band[1], 900 - ROW)
        self.assertEqual(text, "")

    def test_content_on_every_candidate_row_stays_a_refusal(self):
        """A draft sits on the input's line: no candidate is empty, so nothing is sent."""
        probe = Probe({t: TRANSCRIPT for t in (900, 900 - ROW, 900 + ROW,
                                               900 - ROW // 2, 900 + ROW // 2)})
        self.assertIsNone(d.Dispatch._resolve_control_row(probe, Frame(), BAND))

    def test_a_placeholder_on_the_resolved_row_also_resolves(self):
        probe = Probe({900: TRANSCRIPT, 900 - ROW: PLACEHOLDER})
        self.assertIsNotNone(d.Dispatch._resolve_control_row(probe, Frame(), BAND))
