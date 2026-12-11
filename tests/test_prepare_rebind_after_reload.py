"""A prepare that survives a renderer reload re-binds the lane row.

Measured 2026-12-03 (dyn-7266893401-315608d2, deliver on the pinned runtime):
the renderer reloaded onto a new chat, the picker walked the project session
list, clicked `Lane 1`, and then refused every retry with

    the clicked row did not become this lane's selected session; no further click

on a session the app had in fact opened — this theme paints no selection band
the probe can read. The dialog fallback then raised ``the verified Search icon
outline could not be located``, so the lane could never be re-established and
every tick parked on ``prepare: the app reloaded and 'Lane 1' could not be
re-opened from the project session list``.

The transcript pane's own title is the app stating which session it is showing,
and the reload branch already trusted it. A click is now proven by the band or by
that title; a refusal is raised only when both readings fail, and it names the
row.
"""

import unittest
from unittest.mock import Mock, patch

from scripts import windows_freebuff_dispatch as dispatch_module
from scripts.windows_freebuff_dispatch import Dispatch


ROW = {"text": "Lane 1", "x": 72, "y": 370, "x1": 330}


def shim(*, band=False, title=False, titles=None):
    dispatch = object.__new__(Dispatch)
    dispatch.audit = Mock()
    dispatch.label = "Lane 1"
    dispatch.thread = dispatch_module.THREAD
    dispatch.project = "Harness"
    dispatch.recovering = False
    dispatch.allow_navigation = True
    dispatch.selected_label_matches = Mock(return_value=band)
    # Reload rebind now proves a pick from the app's live routes/selection
    # before falling back to the session list. These doubles keep this unit
    # test at the proof/ladder boundary without constructing a real window.
    dispatch.routes = Mock(return_value=[])
    dispatch.selected_exact_session = Mock(return_value=False)
    dispatch.navigate_by_unique_prefix = Mock(return_value=False)
    dispatch.navigate_by_panel_exact = Mock(return_value=False)
    dispatch.identify_by_content = Mock(return_value=False)
    dispatch.identify_by_route = Mock(return_value=False)
    if titles is not None:
        answers = iter(titles)
        dispatch.open_tab_matches = Mock(
            side_effect=lambda *_args, **_kwargs: next(answers, False))
    else:
        dispatch.open_tab_matches = Mock(return_value=title)
    dispatch.click_exact_row = Mock()
    dispatch.session_candidates = Mock(return_value=([ROW], None))
    return dispatch


def steps(dispatch):
    return [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]


class LaneSelectedTests(unittest.TestCase):
    def test_the_band_proves_the_selection_without_asking_the_title(self):
        dispatch = shim(band=True)
        self.assertTrue(dispatch.lane_selected("probe"))
        dispatch.open_tab_matches.assert_not_called()

    def test_no_band_is_proven_by_the_open_session_title(self):
        """The cured behaviour: this theme paints no band, the title still decides."""
        dispatch = shim(band=False, title=True)
        self.assertTrue(dispatch.lane_selected("probe"))
        self.assertIn("probe-selected-by-title", steps(dispatch))

    def test_neither_reading_proves_nothing(self):
        dispatch = shim(band=False, title=False)
        self.assertFalse(dispatch.lane_selected("probe"))


class ClickProofTests(unittest.TestCase):
    def test_a_click_no_band_shows_is_proven_by_the_open_title(self):
        dispatch = shim(band=False, title=True)
        with patch.object(dispatch_module.time, "sleep", Mock()):
            self.assertTrue(dispatch._click_proven_lane_row("picker", Mock(), [ROW], "Lane 1"))
        dispatch.click_exact_row.assert_called_once()
        self.assertIn("picker-proven", steps(dispatch))

    def test_a_row_that_never_becomes_the_session_escalates_by_name(self):
        """Not silently proceeding: the refusal names the row and the reason."""
        dispatch = shim(band=False, title=False)
        with patch.object(dispatch_module.time, "sleep", Mock()):
            self.assertFalse(dispatch._click_proven_lane_row("picker", Mock(), [ROW], "Lane 1"))
        escalations = [c for c in dispatch.audit.append.call_args_list
                       if c.args and c.args[0] == "escalation"]
        self.assertTrue(escalations)
        self.assertIn("did not become this lane's selected session",
                      escalations[-1].kwargs.get("reason", ""))
        self.assertEqual(escalations[-1].kwargs.get("row"), "Lane 1")


class ReloadRebindTests(unittest.TestCase):
    def _reload_shim(self, titles):
        dispatch = shim(titles=titles)
        dispatch.frame = Mock(return_value=Mock())
        dispatch.reloaded = Mock(return_value=True)
        dispatch.stable_window = Mock()
        dispatch.navigate_by_session_list = Mock(return_value=True)
        dispatch.navigate_by_unique_prefix = Mock(return_value=False)
        dispatch.prepare_draft = Mock()
        dispatch.settle_view = Mock()
        return dispatch

    def test_a_reload_whose_click_cannot_be_proven_still_reaches_a_staged_draft(self):
        """The lane is open by its title; re-establishing it is done, not refused."""
        dispatch = self._reload_shim(titles=[False, True])
        self.assertTrue(dispatch.reestablish_if_reloaded("prepare"))
        dispatch.prepare_draft.assert_called_once()
        self.assertIn("prepare-reopened", steps(dispatch))
        self.assertFalse(dispatch.recovering)

    def test_a_reload_with_no_lane_anywhere_still_refuses_by_name(self):
        dispatch = self._reload_shim(titles=[False, False])
        with self.assertRaises(RuntimeError) as raised:
            dispatch.reestablish_if_reloaded("prepare")
        self.assertIn("could not be re-bound from its own evidence",
                      str(raised.exception))
        dispatch.prepare_draft.assert_not_called()

    def test_a_proven_pick_reaches_the_draft_without_the_title_fallback(self):
        dispatch = self._reload_shim(titles=[False, False])
        dispatch.navigate_by_session_list = Mock(return_value=True)
        dispatch.routes = Mock(side_effect=[[], [dispatch_module.PINNED_UUIDS[dispatch_module.THREAD]]])
        self.assertTrue(dispatch.reestablish_if_reloaded("prepare"))
        dispatch.prepare_draft.assert_called_once()
        dispatch.navigate_by_session_list.assert_called_once()
        self.assertTrue(any(
            call.kwargs.get("step_id") == "prepare-rebind-session-list"
            and call.kwargs.get("source") == "session-list"
            for call in dispatch.audit.append.call_args_list))


if __name__ == "__main__":
    unittest.main()
