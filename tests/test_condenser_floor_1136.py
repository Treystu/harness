"""Issue #1136, tranche T4 (F8): the condenser minimum-size floor.

F8: the MicroBrief stage ran over a ~110-token context in the owner's
trace -- the condenser call site had no minimum-size floor, so the
stage cost a pipeline step and could return no possible saving. The
floor now lives at the hourglass intake call site: below
CONDENSE_MIN_TOKENS of gathered context, _hourglass_request_context
skips distill_context (and its brief_built ledger event) and the
answer seat reads the gathered material plainly.

The brief artifact itself is unchanged at every size: briefs carry
signatures, never raw bodies (the decompose-seat invariant pinned by
tests.test_hg_condense_decompose) -- the floor skips the stage, it
does not turn briefs into body carriers.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.agent import AutonomousAgent
from harness.condenser import CONDENSE_MIN_TOKENS, distill_context
from harness.config import load_settings

_SMALL = (
    "def greet(name):\n"
    "    return 'zebra-body-marker for ' + name\n"
)
_LARGE = _SMALL * 40  # well above the floor


class BriefInvariantTests(unittest.TestCase):
    """distill_context condenses at every size; no body ever ships."""

    def test_distill_still_condenses_below_the_floor(self):
        brief = distill_context({"greet.py": _SMALL}, summary="say hi")
        self.assertTrue(brief.condensed)
        self.assertNotIn("zebra-body-marker",
                         brief.file_signatures[0][1])

    def test_the_floor_is_a_sane_small_number(self):
        # Big enough to cover a few small files whole, far below the
        # hourglass context budget (1800 tokens).
        self.assertGreaterEqual(CONDENSE_MIN_TOKENS, 128)
        self.assertLessEqual(CONDENSE_MIN_TOKENS, 1024)


def _agent(root):
    return AutonomousAgent(settings=load_settings(), root_dir=root,
                           history_dir=root)


class HourglassFloorTests(unittest.TestCase):

    def test_a_tiny_context_skips_the_brief_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            with patch("harness.hourglass_lifecycle.distill_context",
                       side_effect=AssertionError(
                           "condenser ran below the floor")):
                context, _files, brief, _sources = \
                    agent._hourglass_request_context(
                        "where can I find the log files?",
                        web=False, workspace=False)
        self.assertFalse(brief.condensed)
        self.assertIn("where can I find the log files?", context)
        self.assertNotIn("CONDENSED FILE INTERFACES", context)
        self.assertGreater(brief.estimated_tokens, 0)

    def test_a_small_workspace_file_is_read_plainly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(_SMALL, encoding="utf-8")
            agent = _agent(root)
            with patch("harness.hourglass_lifecycle.distill_context",
                       side_effect=AssertionError(
                           "condenser ran below the floor")):
                context, files, brief, _sources = \
                    agent._hourglass_request_context(
                        "explain mod.py please", web=False)
        self.assertIn("mod.py", files)
        self.assertFalse(brief.condensed)
        # The answer seat reads the small file whole -- that is the
        # saving the brief stage could never have returned.
        self.assertIn("zebra-body-marker", context)

    def test_a_large_workspace_file_still_condenses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mod.py").write_text(_LARGE, encoding="utf-8")
            agent = _agent(root)
            with patch("harness.hourglass_lifecycle.distill_context",
                       wraps=distill_context) as distill:
                context, files, brief, _sources = \
                    agent._hourglass_request_context(
                        "explain mod.py please", web=False)
        self.assertEqual(distill.call_count, 1)
        self.assertTrue(brief.condensed)
        self.assertIn("CONDENSED FILE INTERFACES", context)
        self.assertNotIn("zebra-body-marker", context)


if __name__ == "__main__":
    unittest.main()
