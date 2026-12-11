"""The reload detector: the greeting page is a reload, an empty composer is not.

Measured 2026-12-03 on ``dyn-7266893401-315608d2`` (attempt 18:43:17Z). That
attempt's own ``deliver/prepare-reload-detect.png`` is the fixture: 1800x1131,
the chat tab strip reads ``Lane 1``, the sidebar row ``Lane 1`` is the selected
one, and the lane's whole conversation is on screen. Its composer is empty
because prepare had not staged the draft yet, so the composer probe read the
placeholder inside (640, 930)-(1300, 1000) -- and on this geometry the prompt
line is drawn at y 971-1018, so that crop reaches it.

``driver.jsonl`` for the same attempt records the consequence:

* seq 15 ``capture prepare-reload-detect`` (the frame pinned here),
* seq 17 ``escalation prepare-reload`` -- "the renderer reloaded onto a new
  chat; re-establishing the lane",
* seq 45 and seq 145 ``unproven-selection`` -- the lane row ``Lane 1`` was
  clicked twice and this theme paints no selection band the probe can read,
* seq 150 the refusal: "prepare: the app reloaded and 'Lane 1' could not be
  re-opened from the project session list".

So the reload was a misread of a healthy window, and the reopen that followed
could not prove a lane that was already open. Both halves are pinned here: only
the greeting is reload evidence, and a reload whose lane is already the open one
re-anchors instead of clicking.
"""
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from scripts import windows_freebuff_dispatch as dispatch
from scripts.windows_freebuff_dispatch import Dispatch

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reload" / "prepare-reload-detect.png"

#: The composer probe the cure removed, quoted so the reason stays visible.
RETIRED_COMPOSER_REGION = (640, 930, 1300, 1000)
PLACEHOLDER = "Ask Freebuff... Use / for commands, @ for files"
#: The prompt line band this attempt's own audit measured (seq 2, 3, 148).
MEASURED_PROMPT_BAND = (645, 971, 1488, 1018)


def _dispatch(readings):
    instance = object.__new__(Dispatch)
    instance.label = "Lane 1"
    instance.project = "Harness"
    instance.audit = Mock()
    instance.read_lines = Mock(side_effect=lambda step, frame, region: readings(region))
    return instance


class ReloadDetectionTests(unittest.TestCase):
    """Only the app's new-chat greeting is a reload."""

    def setUp(self):
        self.frame = Image.open(FIXTURE).convert("RGB")

    def test_the_fixture_is_the_canary_geometry(self):
        """The regions below are measured on this window, not on a guess."""
        self.assertEqual(self.frame.size, dispatch.CALIBRATED_FRAME)

    def test_the_retired_composer_probe_reaches_the_prompt_line(self):
        """Why the probe was wrong: its crop covers the composer's own band."""
        left, top, right, bottom = RETIRED_COMPOSER_REGION
        band_left, band_top, band_right, band_bottom = MEASURED_PROMPT_BAND
        self.assertLess(top, band_bottom)
        self.assertGreater(bottom, band_top)
        self.assertGreater(min(right, band_right), max(left, band_left))

    def test_the_canary_window_is_not_a_reload(self):
        """The frame that raised: greeting silent, composer holding its placeholder."""
        def readings(region):
            if region == RETIRED_COMPOSER_REGION:
                return [PLACEHOLDER]
            return []

        instance = _dispatch(readings)
        self.assertFalse(instance.reloaded(self.frame))
        # The placeholder the old probe read is still the run's own reading; what
        # changed is that it is no longer asked about at all.
        self.assertEqual(instance.read_lines.call_count, 1)
        self.assertEqual(instance.read_lines.call_args.args[2],
                         dispatch.RELOAD_GREETING_REGION)

    def test_the_placeholder_composer_alone_never_reads_as_a_reload(self):
        """A window that answers every region with the placeholder is healthy."""
        instance = _dispatch(lambda region: [PLACEHOLDER])
        self.assertFalse(instance.reloaded(self.frame))

    def test_the_greeting_page_is_a_reload(self):
        instance = _dispatch(
            lambda region: [dispatch.RELOAD_GREETING] if region == dispatch.RELOAD_GREETING_REGION else [])
        self.assertTrue(instance.reloaded(self.frame))
        steps = [call.kwargs.get("step_id") for call in instance.audit.append.call_args_list]
        self.assertIn("reload-greeting-reading", steps)


class ReloadReopenTests(unittest.TestCase):
    """A reload whose lane is already open is re-anchored, never re-clicked."""

    def _dispatch(self, open_tab, session_list=None, prefix=None):
        instance = object.__new__(Dispatch)
        instance.label = "Lane 1"
        instance.project = "Harness"
        instance.audit = Mock()
        instance.allow_navigation = False
        instance.recovering = False
        instance.frame = Mock(return_value=Mock(name="frame"))
        instance.reloaded = Mock(return_value=True)
        instance.stable_window = Mock()
        instance.open_tab_matches = Mock(return_value=open_tab)
        instance.settle_view = Mock()
        instance.prepare_draft = Mock()
        instance.navigate_by_session_list = Mock(return_value=session_list)
        instance.navigate_by_unique_prefix = Mock(return_value=prefix)
        instance.navigate_by_panel_exact = Mock(return_value=False)
        instance.identify_by_content = Mock(return_value=False)
        instance.identify_by_route = Mock(return_value=False)
        # The rebind reads the running app for proof; the tests drive that read
        # directly. Default: nothing is proved by looking, so the route mocks
        # above decide what happens.
        instance._selection_proves_lane = Mock(return_value=None)
        return instance

    def test_an_open_lane_is_re_anchored_without_a_click(self):
        instance = self._dispatch(open_tab=True)
        self.assertTrue(instance.reestablish_if_reloaded("prepare"))
        instance.prepare_draft.assert_called_once()
        instance.navigate_by_session_list.assert_not_called()
        instance.navigate_by_unique_prefix.assert_not_called()
        steps = [call.kwargs.get("step_id") for call in instance.audit.append.call_args_list]
        self.assertIn("prepare-reload-already-open", steps)

    def test_a_lane_that_is_not_open_is_rebound_from_a_proving_route(self):
        instance = self._dispatch(open_tab=False, session_list=True)
        instance._selection_proves_lane = Mock(side_effect=[None, "selection"])
        self.assertTrue(instance.reestablish_if_reloaded("prepare"))
        instance.navigate_by_session_list.assert_called_once()
        steps = [call.kwargs.get("step_id") for call in instance.audit.append.call_args_list]
        self.assertIn("prepare-rebind-session-list", steps)

    def test_a_lane_that_cannot_be_re_opened_still_refuses_by_name(self):
        """No bypass: the raise survives for the case it was written for."""
        instance = self._dispatch(open_tab=False, session_list=False, prefix=False)
        with self.assertRaises(RuntimeError) as raised:
            instance.reestablish_if_reloaded("prepare")
        self.assertEqual(
            str(raised.exception),
            "prepare: the app reloaded and 'Lane 1' could not be re-bound from its own "
            "evidence (unique prefix, search panel, session list, lane markers, pinned route)")


if __name__ == "__main__":
    unittest.main()
