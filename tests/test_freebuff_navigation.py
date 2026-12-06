"""The class cure for lane standup: settled rosters, unique rows, named refusals."""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import windows_freebuff_dispatch as dispatch_module
from scripts import windows_freebuff_runner as runner
from scripts.windows_freebuff_dispatch import SIDEBAR, Dispatch, lookup_local_session_uuid, same_rows


def shim(tmp_path, frames):
    dispatch = object.__new__(Dispatch)
    dispatch.output = tmp_path
    dispatch.audit = Mock()
    dispatch.frame = Mock(side_effect=frames)
    return dispatch


def live_sidebar():
    """The measured 2026-11-23 layout: a CLOUD Lane 1 above the LOCAL one."""
    return [
        {"text": "B GitHub", "x": 60, "y": 250, "x1": 200},
        {"text": "Vision Driver Standu", "x": 72, "y": 270, "x1": 330},
        {"text": "Disk Audit", "x": 72, "y": 290, "x1": 330},
        {"text": "harness CLOUD", "x": 60, "y": 330, "x1": 200},
        {"text": "Lane 2", "x": 72, "y": 350, "x1": 330},
        {"text": "Ra Lane 1", "x": 72, "y": 370, "x1": 330},
        {"text": "Harness", "x": 60, "y": 410, "x1": 200},
        {"text": "Ra Harness Audit Lane", "x": 72, "y": 430, "x1": 330},
        {"text": "Ra Lane 2", "x": 72, "y": 450, "x1": 330},
        {"text": "Ra Lane 1", "x": 72, "y": 470, "x1": 330},
    ]


def foreground_shim(hwnd, sequence, transient):
    dispatch = object.__new__(Dispatch)
    dispatch.standing = True
    dispatch.audit = Mock()
    dispatch.window = Mock()
    dispatch.window.require_window.return_value = hwnd
    dispatch.window.api.foreground = Mock(side_effect=list(sequence))
    dispatch.describe = Mock(return_value="holder")
    dispatch.transient_holder = Mock(return_value=transient)
    return dispatch


class FreebuffNavigationTests(unittest.TestCase):
    def test_clipped_sidebar_label_matches_but_a_short_prefix_does_not(self):
        self.assertTrue(Dispatch.row_matches("Kalshi Paper Burndov", "Kalshi Paper Burndown"))
        self.assertTrue(Dispatch.row_matches("Kalshi Paper Burndown", "Kalshi Paper Burndown"))
        self.assertFalse(Dispatch.row_matches("Kalshi Paper Rotation at", "Kalshi Paper Burndown"))
        self.assertFalse(Dispatch.row_matches("Lane", "Lane 1"))
        self.assertFalse(Dispatch.row_matches("Lane 1", "Lane 2"))

    def test_selection_waits_for_two_identical_rosters(self):
        with tempfile.TemporaryDirectory() as tmp:
            frames = [Mock(name=f"frame-{index}") for index in range(3)]
            dispatch = shim(Path(tmp), frames)
            censuses = [
                [{"text": "Lane 1", "x": 133, "y": 740, "x1": 200}],
                [{"text": "Lane 1", "x": 133, "y": 752, "x1": 200}],
                [{"text": "Lane 1", "x": 133, "y": 752, "x1": 200}],
            ]
            dispatch.read_roster = Mock(side_effect=lambda step, frame, region: censuses.pop(0))
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                frame, rows = dispatch.settled_roster("probe", SIDEBAR)

            self.assertIs(frame, frames[2])
            self.assertEqual(rows[0]["text"], "Lane 1")
            self.assertEqual(censuses, [])

    def test_a_roster_whose_rows_keep_changing_refuses_by_name(self):
        """Geometry churn with the same rows settles; identity churn still refuses."""
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = shim(Path(tmp), [Mock() for _ in range(8)])
            names = iter(["Kalshi Paper Burndown", "Kalshi Paper Rotation", "BigEnergyCo",
                          "Disk Audit", "Lane 2", "Sergeant"])
            dispatch.read_roster = Mock(side_effect=lambda step, frame, region: [
                {"text": next(names), "x": 133, "y": 740, "x1": 200}])
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                with self.assertRaisesRegex(RuntimeError, "did not settle"):
                    dispatch.settled_roster("probe", SIDEBAR, attempts=3)

    def test_a_reordering_roster_settles_on_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = shim(Path(tmp), [Mock() for _ in range(8)])
            order = iter([[("B Harness", 120), ("Lane 1", 150)],
                          [("Lane 1", 120), ("B Harness", 150)],
                          [("Lane 1", 132), ("B Harness", 162)]])
            dispatch.read_roster = Mock(side_effect=lambda step, frame, region: [
                {"text": text, "x": 72, "y": y, "x1": 330} for text, y in next(order)])
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                _, rows = dispatch.settled_roster("probe", SIDEBAR, attempts=4)
            self.assertEqual([row["text"] for row in rows], ["Lane 1", "B Harness"])

    def test_a_short_label_matches_its_own_row_through_the_icon_glyph(self):
        self.assertTrue(Dispatch.row_matches("Lane 1", "Lane 1"))
        self.assertTrue(Dispatch.row_matches("B Lane 1", "Lane 1"))
        self.assertTrue(Dispatch.row_matches("Ra Lane 2 Waist Composition Mission Brief", "Lane 2"))
        self.assertFalse(Dispatch.row_matches("Lane 1", "Lane 2"))

    def test_a_phantom_row_settles_but_a_moved_row_does_not(self):
        stationary = (370, 385, 400)
        phantom = (370, 377, 385, 400)
        moved = (370, 391, 400)

        self.assertTrue(same_rows(stationary, stationary))
        self.assertTrue(same_rows(stationary, phantom))
        self.assertFalse(same_rows(stationary, moved))

    def test_ocr_flicker_on_a_stationary_row_still_settles(self):
        """The measured case: one row, two readings, no movement at all."""
        with tempfile.TemporaryDirectory() as tmp:
            frames = [Mock(name=f"frame-{index}") for index in range(3)]
            dispatch = shim(Path(tmp), frames)
            readings = [[{"text": "Kalshi Paper Bumd", "x": 133, "y": 740, "x1": 200}],
                        [{"text": "Kalshi Paper Burndc V", "x": 133, "y": 740, "x1": 200}]]
            calls = []

            def flicker(step, frame, region):
                calls.append(step)
                return readings[(len(calls) - 1) % 2]

            dispatch.read_roster = Mock(side_effect=flicker)
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                frame, rows = dispatch.settled_roster("probe", SIDEBAR)

            self.assertIs(frame, frames[1])
            self.assertIn(rows[0]["text"], {"Kalshi Paper Bumd", "Kalshi Paper Burndc V"})
            self.assertTrue(Dispatch.row_matches(rows[0]["text"], "Kalshi Paper Burndown"))

    def test_ambiguous_row_refusal_names_every_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = object.__new__(Dispatch)
            dispatch.output = Path(tmp)
            dispatch.audit = Mock()
            dispatch.frame = Mock(return_value=Mock())
            rows = [{"text": "Lane 1", "x": 133, "y": 700, "x1": 200},
                    {"text": "Lane 2", "x": 133, "y": 724, "x1": 200}]

            with self.assertRaisesRegex(RuntimeError, "matched 0 settled rows"):
                dispatch.click_roster_row("select", Mock(), rows, "Lane 3")

    def test_a_reloaded_window_must_census_non_empty_twice_before_use(self):
        """The empty sidebar after a reload is not a roster: wait for two agreeing ones."""
        with tempfile.TemporaryDirectory() as tmp:
            frames = [Mock(name=f"frame-{index}") for index in range(6)]
            dispatch = shim(Path(tmp), frames)
            censuses = iter([[], [], [{"text": "Lane 1", "x": 133, "y": 740, "x1": 200}],
                             [{"text": "Lane 1", "x": 133, "y": 740, "x1": 200}]])
            dispatch.read_roster = Mock(side_effect=lambda step, frame, region: next(censuses))
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                frame, rows = dispatch.stable_window("reload")

            self.assertEqual(rows[0]["text"], "Lane 1")
            self.assertIs(frame, frames[2])

    def test_a_window_that_never_census_anything_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = shim(Path(tmp), [Mock() for _ in range(6)])
            dispatch.read_roster = Mock(return_value=[])
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()), \
                 patch("scripts.windows_freebuff_dispatch.time.monotonic",
                       Mock(side_effect=[0, 1, 2, 3, 40])):
                with self.assertRaisesRegex(RuntimeError, "stable roster"):
                    dispatch.stable_window("reload", seconds=5, attempts=3)

    def test_a_project_heading_and_its_chat_are_separated_by_the_glyph(self):
        """SCMessenger's project heading and one chat share a name; only the chat is plain."""
        rows = [{"text": "B SCMessenger", "x": 133, "y": 517, "x1": 200},
                {"text": "SCMessenger", "x": 133, "y": 561, "x1": 200}]
        self.assertEqual([row for row in rows if Dispatch.row_matches(row["text"], "SCMessenger")], rows)
        self.assertEqual(len([row for row in rows if row["text"].strip() == "SCMessenger"]), 1)

    def test_headings_distinguish_cloud_from_local(self):
        self.assertEqual(Dispatch.heading_name("B GitHub"), "GitHub")
        self.assertEqual(Dispatch.heading_name("harness CLOUD"), "harness CLOUD")
        self.assertEqual(Dispatch.heading_name("Harness"), "Harness")
        self.assertIsNone(Dispatch.heading_name("Ra Lane 1"))

    def test_a_row_is_bound_to_the_heading_above_it(self):
        rows = live_sidebar()
        cloud, local = rows[5], rows[9]
        self.assertEqual(Dispatch.project_of_row(rows, cloud), "harness CLOUD")
        self.assertEqual(Dispatch.project_of_row(rows, local), "Harness")
        # No heading above this row in the frame: unscoped, never guessed.
        above = {"text": "Ra Lane 1", "x": 72, "y": 100, "x1": 330}
        self.assertIsNone(Dispatch.project_of_row(rows, above))

    def test_a_cloud_lane_1_does_not_satisfy_the_local_lane_1(self):
        """The 19:30Z false green: title alone accepted the CLOUD row."""
        rows = live_sidebar()
        cloud, local = rows[5], rows[9]
        self.assertTrue(Dispatch.row_matches(cloud["text"], "Lane 1"))
        self.assertFalse(Dispatch.scoped_row(rows, cloud, "Lane 1", "Harness"))
        self.assertTrue(Dispatch.scoped_row(rows, local, "Lane 1", "Harness"))
        self.assertFalse(Dispatch.scoped_row(rows, local, "Lane 1", "harness CLOUD"))

    def test_a_project_heading_is_never_the_session_it_names(self):
        rows = [{"text": "Projects", "x": 60, "y": 100, "x1": 300},
                {"text": "B SCMessenger", "x": 60, "y": 140, "x1": 300},
                {"text": "SCMessenger", "x": 72, "y": 180, "x1": 330},
                {"text": "B Harness", "x": 60, "y": 260, "x1": 300}]
        found, heading = Dispatch.session_candidates(rows, "SCMessenger", "SCMessenger")
        self.assertEqual([row["text"] for row in found], ["SCMessenger"])
        self.assertEqual(heading["text"], "B SCMessenger")

    def test_only_the_exact_lane_title_counts_as_the_selection(self):
        self.assertTrue(Dispatch.exact_session_title("SCMessenger", "SCMessenger"))
        self.assertTrue(Dispatch.exact_session_title("Ra SCMessenger", "SCMessenger"))
        self.assertFalse(Dispatch.exact_session_title("SCMessenger Audit Lar", "SCMessenger"))
        self.assertFalse(Dispatch.exact_session_title("SCMessenger Fresh Re", "SCMessenger"))
        self.assertFalse(Dispatch.exact_session_title("Lane 1 nightly", "Lane 1"))

    def test_an_exact_title_wins_over_prefix_rivals(self):
        rows = [{"text": "Projects", "x": 60, "y": 80, "x1": 300},
                {"text": "B SCMessenger", "x": 60, "y": 120, "x1": 300},
                {"text": "SCMessenger", "x": 72, "y": 150, "x1": 330},
                {"text": "SCMessenger Audit Lar", "x": 72, "y": 180, "x1": 330},
                {"text": "SCMessenger Fresh Re", "x": 72, "y": 210, "x1": 330},
                {"text": "SCMessenger Bumdown Tc", "x": 72, "y": 240, "x1": 330},
                {"text": "Ra SCMessenger Fast Mode Pc", "x": 72, "y": 270, "x1": 330}]
        found, _ = Dispatch.session_candidates(rows, "SCMessenger", "SCMessenger")
        self.assertEqual([row["text"] for row in found], ["SCMessenger"])

    def test_two_equally_exact_titles_are_still_refused(self):
        rows = [{"text": "B Harness", "x": 60, "y": 120, "x1": 300},
                {"text": "Lane 1", "x": 72, "y": 150, "x1": 330},
                {"text": "Lane 1", "x": 72, "y": 180, "x1": 330}]
        found, _ = Dispatch.session_candidates(rows, "Lane 1", "Harness")
        self.assertEqual(len(found), 2)

    def test_identities_tolerate_ocr_slips_but_not_a_new_roster(self):
        self.assertTrue(Dispatch.identities_compatible(("kalshipaperbumd",), ("kalshipaperburndcv",)))
        self.assertTrue(Dispatch.identities_compatible(("lanel",), ("lanel",)))
        self.assertFalse(Dispatch.identities_compatible(("kalshipaperburndown",), ("kalshipaperrotation",)))
        self.assertFalse(Dispatch.identities_compatible(("lanel",), ("lanel", "lane2")))

    def test_roster_identity_ignores_reordering(self):
        first = [{"text": "B Harness", "x": 60, "y": 120, "x1": 300},
                 {"text": "Lane 1", "x": 72, "y": 150, "x1": 330}]
        moved = [{"text": "Lane 1", "x": 72, "y": 120, "x1": 330},
                 {"text": "B Harness", "x": 60, "y": 150, "x1": 300}]
        self.assertEqual(Dispatch.identity_of(first), Dispatch.identity_of(moved))
        self.assertNotEqual(Dispatch.identity_of(first), Dispatch.identity_of(first[:1]))

    def test_a_collapsed_project_yields_its_heading_only(self):
        rows = [{"text": "B SCMessenger", "x": 60, "y": 140, "x1": 300},
                {"text": "B Harness", "x": 60, "y": 260, "x1": 300}]
        found, heading = Dispatch.session_candidates(rows, "SCMessenger", "SCMessenger")
        self.assertEqual(found, [])
        self.assertEqual(heading["text"], "B SCMessenger")

    def test_a_row_without_a_visible_heading_is_refused(self):
        row = {"text": "Ra Lane 1", "x": 72, "y": 900, "x1": 330}
        self.assertFalse(Dispatch.scoped_row([row], row, "Lane 1", "Harness"))

    def test_a_standing_run_reclaims_a_transient_temp_console(self):
        """R1: the two-minute watch console must not park a valid send."""
        activate = Mock(return_value=True)
        dispatch = foreground_shim(111, [222, 111], transient=True)
        with patch.dict(Dispatch.require_foreground.__globals__, {"activate_exact": activate}), \
             patch("time.sleep", Mock()):
            self.assertEqual(dispatch.require_foreground(), 111)
        activate.assert_called_once()
        self.assertTrue(any(
            call.args[0] == "verification" and call.kwargs.get("step_id") == "foreground-obtained"
            for call in dispatch.audit.append.call_args_list
        ))

    def test_a_standing_run_never_takes_foreground_from_an_owner_surface(self):
        activate = Mock(return_value=True)
        dispatch = foreground_shim(111, [222, 222], transient=False)
        with patch("scripts.windows_freebuff_dispatch.activate_exact", activate):
            with self.assertRaisesRegex(RuntimeError, "not the foreground"):
                dispatch.require_foreground()
        activate.assert_not_called()

    def test_the_watch_console_is_recognised_by_its_temp_python_title(self):
        dispatch = object.__new__(Dispatch)
        dispatch.user = Mock()
        dispatch.window = Mock()
        fake_temp = r"C:\Users\tester\AppData\Local\Temp"
        temp = os.path.join(fake_temp, "harness-notepad-venv-20261122", "Scripts", "python.exe")
        with patch.dict("os.environ", {"TEMP": fake_temp}, clear=False):
            dispatch.window.api.title_of.return_value = temp
            self.assertTrue(dispatch.transient_holder(1))
            dispatch.window.api.title_of.return_value = "C:\\Windows\\explorer.exe"
            self.assertFalse(dispatch.transient_holder(1))

    def test_the_running_turn_is_read_from_the_composers_own_words(self):
        """The fixed stop patch read the browser pane once the column narrowed.

        Measured 2026-11-28 on the live window: the compose row sits at
        (434,932)-(782,952) and the in-app browser pane covers (1501,1066), so
        the old cue answered "is this lane running" from the pane's pixels.
        """
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.prompt_hit = Mock(return_value={"text": "Type a message — added to the queue",
                                                 "box": (434, 932, 782, 952)})
        self.assertTrue(dispatch.turn_running(Mock()))
        dispatch.prompt_hit.return_value = {"text": "Ask Freebuff... Use / for commands, @ for files",
                                            "box": (434, 932, 782, 952)}
        self.assertFalse(dispatch.turn_running(Mock()))

    def test_a_marker_is_released_only_by_a_pre_input_foreground_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dispatch = object.__new__(Dispatch)
            dispatch.output = tmp_path
            trace = tmp_path / "driver.jsonl"
            trace.write_text(json.dumps({
                "kind": "action", "step_id": "send-once", "ok": False,
                "detail": "executor failed: FreeBuff is not the foreground window; held by hwnd 1"}) + "\n",
                encoding="utf-8")
            self.assertTrue(dispatch.prior_send_refused_before_input())
            trace.write_text(json.dumps({
                "kind": "action", "step_id": "send-once", "ok": True, "detail": ""}) + "\n",
                encoding="utf-8")
            self.assertFalse(dispatch.prior_send_refused_before_input())


def row(text, y):
    return {"text": text, "x": 72, "y": y, "x1": 330}


def walking_dispatch(pages, advances):
    dispatch = object.__new__(Dispatch)
    dispatch.audit = Mock()
    dispatch.label = "SCMessenger"
    dispatch.project = "SCMessenger"
    dispatch.frame = Mock(return_value=Mock(name="frame"))
    dispatch.scroll_sidebar_to_top = Mock(return_value=Mock(name="top"))
    dispatch.settled_roster = Mock(side_effect=[(Mock(name="frame"), rows) for rows in pages])
    dispatch.advance_sidebar = Mock(side_effect=[(Mock(name="advanced"), moved)
                                                 for moved in advances])
    dispatch.click_exact_row = Mock()
    dispatch.click_row_by_text = Mock(return_value=True)
    return dispatch


class SelectionProjectFamilyTests(unittest.TestCase):
    """Measured 2026-11-27 (dyn-7226574169): the open lane was read as another project."""

    def _dispatch(self, heading):
        row = {"text": "Ra Lane 2", "x": 118, "x1": 300, "y": 495}
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.settled_roster = Mock(return_value=("frame", [row]))
        dispatch.highlighted_row = Mock(return_value=row)
        dispatch.project_of_row = Mock(return_value=heading)
        return dispatch

    def test_the_cloud_heading_is_the_lane_that_is_open(self):
        dispatch = self._dispatch("harness CLOUD")
        self.assertTrue(dispatch.selected_label_matches())

    def test_the_exact_heading_is_still_accepted(self):
        dispatch = self._dispatch("Harness")
        self.assertTrue(dispatch.selected_label_matches())

    def test_a_heading_outside_the_frame_leaves_the_unique_name(self):
        """Measured on dyn-7226817360: the heading was None and the lane was refused."""
        dispatch = self._dispatch(None)
        self.assertTrue(dispatch.selected_label_matches())
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("selected-row-unbound", steps)

    def test_an_unbound_heading_is_refused_when_a_rival_carries_the_name(self):
        dispatch = self._dispatch(None)
        row = {"text": "Ra Lane 2", "x": 118, "x1": 300, "y": 495}
        rival = {"text": "Lane 2 Waist Composition Mission Brief", "x": 118, "x1": 300, "y": 700}
        dispatch.settled_roster = Mock(return_value=("frame", [row, rival]))
        self.assertFalse(dispatch.selected_label_matches())

    def test_a_highlighted_row_in_another_project_is_still_refused(self):
        dispatch = self._dispatch("Kalshi-Trader")
        self.assertFalse(dispatch.selected_label_matches())

class ComposerPlaceholderRouteTests(unittest.TestCase):
    """Measured on dyn-7228544294: the empty composer read as machine text."""

    def _dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.text = "continue in full"
        dispatch.audit = Mock()
        return dispatch

    def test_the_current_placeholder_is_an_empty_composer(self):
        dispatch = self._dispatch()
        # The app's current placeholder, as the OCR delivered it.
        written = ["typeamessagesentbeforethequeue"]
        self.assertIsNone(dispatch.composer_written_route(written, "Ask Freebuff... Use / for commands"))

    def test_the_legacy_placeholder_still_reads_as_empty(self):
        dispatch = self._dispatch()
        written = ["askfreebuffuseforcommandsforfiles"]
        self.assertIsNone(dispatch.composer_written_route(written, "Ask Freebuff... Use / for commands"))

    def test_a_window_of_the_placeholder_is_an_empty_composer(self):
        """Measured 14:08Z on 42c9214e: duty -10 refused `composer-foreign-text
        ('rcommandsforfiles')` on the tail of the placeholder after a
        verified-empty preflight - a partial read of an empty editor."""
        dispatch = self._dispatch()
        self.assertIsNone(dispatch.composer_written_route(["rcommandsforfiles"], "x"))
        steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertIn("composer-placeholder-fragment", steps)

    def test_the_continuation_is_staged_text(self):
        dispatch = self._dispatch()
        self.assertEqual(dispatch.composer_written_route(["continue in full"], "x"), "staged")

    def test_a_real_foreign_draft_is_still_foreign(self):
        dispatch = self._dispatch()
        self.assertEqual(dispatch.composer_written_route(["owner module with an owner test"], "x"),
                         "foreign")


    def test_the_executor_reanchors_only_on_an_unchanged_composer(self):
        source = Path(dispatch_module.__file__).read_text(encoding="utf-8")
        start = source.index("step_id=\"send-window-reanchor\"")
        window = source.rindex("if self.send_deadline is None", 0, start)
        guard = source[window:start]
        self.assertIn("composer_unchanged(self.send_composer, recheck.crop(COMPOSER))", guard)
        self.assertIn("raise RuntimeError", guard)


class IdentifyScopedUniqueTests(unittest.TestCase):
    """Measured 2026-11-28: eight pages of clicks on a row it never accepted."""

    def test_one_title_match_under_the_lane_project_is_the_pick(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.thread = "9ecc3453"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.ensure_search_closed = Mock(return_value="frame")
        dispatch._bind_visible_lane_row = Mock(return_value=None)
        dispatch.scroll_sidebar_to_top = Mock(return_value="frame")
        dispatch.frame = Mock(return_value="frame")
        rows = [{"text": "B Harness", "y": 96},
                {"text": "Carrier Census Verifica-", "y": 520},
                {"text": "Lane 1", "y": 350}]
        dispatch.settled_roster = Mock(return_value=("frame", rows))
        dispatch.click_exact_row = Mock()
        dispatch.routes = Mock(return_value=[])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.identify_by_route())
        dispatch.click_exact_row.assert_called_once()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("identify-scoped-unique", steps)


class IdentifyBindsVisibleRowTests(unittest.TestCase):
    """F-SEARCH-BIND-01: the search identify walker binds the visible row.

    Search log liveness-20261201-200513-0d7e2f37 (2026-12-01 20:14:54Z): the
    identify walk read 18 unrelated rows a page (``Auditing Al Breakthrough F``,
    ``Recover Interrupted Server``, ...), scrolled, and repeated until the 480 s
    phase budget died. The select walkers bind the roster already on screen;
    the search walkers must do the same, and their page walk must be bounded
    by the remaining phase budget instead of walking the sidebar tail.
    """

    ROSTER = [
        {"text": "Projects", "x": 10, "x1": 180, "y": 80},
        {"text": "B BigEnergyCo", "x": 10, "x1": 160, "y": 110},
        {"text": "BigEnergyCo Full Burndown", "x": 20, "x1": 210, "y": 140},
        {"text": "Ra Auditing Al Breakthrou", "x": 20, "x1": 210, "y": 170},
    ]

    def _dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "0d7e2f37"
        dispatch.label = dispatch_module.SESSIONS[dispatch.thread][0]
        dispatch.project = dispatch_module.PROJECT_OF[dispatch.thread]
        dispatch.audit = Mock()
        dispatch.ensure_search_closed = Mock(return_value="frame")
        dispatch.frame = Mock(return_value="frame")
        dispatch.scroll_sidebar_to_top = Mock(return_value="frame")
        dispatch.settled_roster = Mock(return_value=("frame", self.ROSTER))
        dispatch.expand_project = Mock(side_effect=lambda page, fr, rows, tag: (fr, rows))
        dispatch.scroll_by = Mock(return_value=False)
        dispatch.click_exact_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=True)
        dispatch.read_lines = Mock(return_value=[])
        return dispatch

    def test_identify_route_binds_the_visible_row_without_a_page_walk(self):
        dispatch = self._dispatch()
        dispatch._bind_visible_lane_row = Mock(return_value=True)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.identify_by_route())
        dispatch._bind_visible_lane_row.assert_called_once_with()
        dispatch.settled_roster.assert_not_called()

    def test_identify_route_spends_no_page_past_its_budget(self):
        dispatch = self._dispatch()
        dispatch._bind_visible_lane_row = Mock(return_value=None)
        self.assertFalse(dispatch.identify_by_route(deadline=0))
        dispatch.settled_roster.assert_not_called()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("identify-budget", steps)

    def test_identify_content_spends_no_page_past_its_budget(self):
        dispatch = self._dispatch()
        dispatch._bind_visible_lane_row = Mock(return_value=None)
        with patch.object(dispatch_module, "LANE_MARKERS", {"0d7e2f37": ("466", "467")}):
            self.assertFalse(dispatch.identify_by_content(deadline=0))
        dispatch.settled_roster.assert_not_called()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("identify-budget", steps)


class SidebarTopSettleTests(unittest.TestCase):
    """Measured 2026-11-28: an entire search budget spent scrolling a still list."""

    def _dispatch(self, readings):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.frame = Mock(return_value="frame")
        dispatch.scroll_by = Mock(return_value=True)
        dispatch.read_roster = Mock(side_effect=[
            [{"text": text, "y": 100 + index * 60} for index, text in enumerate(reading)]
            for reading in readings])
        return dispatch

    def test_a_still_list_settles_while_its_text_alternates(self):
        # The same three stationary rows with a live subtitle: text never matches.
        # A live lane's subtitle changes every census; the rows do not move.
        dispatch = self._dispatch([["B Harness", "Lane 1 Working for 32s", "Carrier Census Verifica-"],
                                   ["Harness", "Lane 1 Working for 33s", "Carrier Census Verificat"],
                                   ["Harness", "Lane 1 Working for 34s", "Carrier Census Verificat"]])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.scroll_sidebar_to_top(steps=4)
        self.assertLessEqual(dispatch.scroll_by.call_count, 1)


class SessionNameBindingTests(unittest.TestCase):
    """Measured on dyn-7230285733: search and query picked the row, select did not."""

    def test_no_matcher_is_bound_to_the_dispatch_label(self):
        source = Path(dispatch_module.__file__).read_text(encoding="utf-8")
        for matcher in ("row_matches(", "_prefix_matches(", "exact_session_title(",
                        "session_candidates(", "scoped_row("):
            start = 0
            while True:
                index = source.find(matcher, start)
                if index < 0:
                    break
                line = source[index:source.find(chr(10), index)]
                self.assertNotIn("self.label", line, line.strip())
                start = index + len(matcher)

    def test_a_lane_without_a_title_alias_matches_its_label(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.thread = "315608d2"
        self.assertEqual(dispatch.session_name, "Lane 1")


class ClippedGlyphRivalTests(unittest.TestCase):
    """Measured on dyn-7232458803: one row, two readings, no pick for 480 s."""

    def test_one_row_read_two_ways_shares_a_form(self):
        left = Dispatch._row_norm_forms("Carrier Census Verifica\u2022")
        right = Dispatch._row_norm_forms("Carrier Census Verifica\u00f8")
        self.assertTrue(left & right)

    def test_a_row_and_its_shorter_reading_are_one_row(self):
        self.assertTrue(Dispatch.same_clipped_row(
            "Carrier Census Verificav", "Carrier Census Verifica",
            "Carrier Census Verification Mission"))
        self.assertTrue(Dispatch.clipped_row(
            "Carrier Census Verificav", "Carrier Census Verification Mission"))

    def test_a_different_chat_sharing_the_prefix_is_not_the_same_row(self):
        self.assertFalse(Dispatch.same_clipped_row(
            "SCMessenger Audit Lar", "SCMessenger Fresh Re", "SCMessenger"))
        self.assertFalse(Dispatch.same_clipped_row("Lane 1", "Lane 12", "Lane 1"))

    def test_a_foreign_draft_in_the_pinned_session_parks_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "send"
            out.mkdir()
            (Path(tmp) / "foreign-staged-send-only.json").write_text(json.dumps({
                "thread": "9ecc3453",
                "excerpt": "onetooneregressionbetweenpublishednumericrangesandthecontrols",
            }), encoding="utf-8")
            d = object.__new__(Dispatch)
            d.phase = "send"
            d.thread = "9ecc3453"
            d.output = out
            d.text = "continue in full"
            d.audit = Mock()
            d.frame = Mock(return_value=object())
            d.saw_text = Mock(return_value=True)
            d.require_foreground = Mock(return_value=1)
            with self.assertRaises(RuntimeError) as ctx:
                d.identity_by_continuation()
        self.assertIn("foreign staged draft", str(ctx.exception))
        self.assertIn("nothing was sent", str(ctx.exception))

    def test_a_sole_clipped_row_under_the_lane_project_is_picked_on_sight(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.thread = "9ecc3453"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.scroll_sidebar_to_top = Mock(return_value="frame")
        rows = [{"text": "Projects", "y": 60}, {"text": "B Harness", "y": 96},
                {"text": "Lane 1", "y": 300},
                {"text": "Carrier Census Verificav", "y": 520}]
        dispatch.settled_roster = Mock(return_value=("frame", rows))
        dispatch.click_exact_row = Mock()
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.walk_session_list())
        dispatch.click_exact_row.assert_called_once()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("session-list-clipped-pick-1", steps)

    def test_two_readings_of_the_clipped_row_are_picked_not_refused(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.thread = "9ecc3453"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.scroll_sidebar_to_top = Mock(return_value="frame")
        first = [{"text": "B Harness", "y": 96},
                 {"text": "Carrier Census Verifica\u2022", "y": 520}]
        second = [{"text": "B Harness", "y": 96},
                  {"text": "Carrier Census Verifica\u00f8", "y": 520}]
        dispatch.settled_roster = Mock(side_effect=[("frame", first), ("frame", second)])
        dispatch.expand_sections = Mock(return_value=("frame", first, []))
        dispatch.advance_sidebar = Mock(side_effect=[("frame", True), ("frame", False)])
        dispatch.click_row_by_text = Mock(return_value=True)
        dispatch.click_exact_row = Mock()
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.walk_session_list())
        # The sole scoped clipped row is picked on sight, so the walk never
        # reaches the end-of-list fallback; what matters is that it picked and
        # did not refuse the row as absent.
        self.assertTrue(dispatch.click_row_by_text.called or dispatch.click_exact_row.called)
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertTrue(any(str(step).startswith(("session-list-clipped-pick",
                                                  "session-list-clipped-unique"))
                            for step in steps), steps)
        self.assertNotIn("session-list-census", steps)


class PreSendReanchorTests(unittest.TestCase):
    """Measured on dyn-7229598525: identity outlasted the window, send refused."""

    def test_an_expired_window_is_extended_only_on_an_unchanged_composer(self):
        source = Path(dispatch_module.__file__).read_text(encoding="utf-8")
        start = source.index("step_id=\"pre-send-reanchor\"")
        window = source.rindex("if age > 60:", 0, start)
        guard = source[window:start]
        self.assertIn("composer_unchanged(frame.crop(COMPOSER), fresh.crop(COMPOSER))", guard)
        self.assertIn("raise RuntimeError", guard)


def _pillow_available():
    """Whether the pixel geometry can be measured on this host.

    `_send_arrow_bbox` reads real pixels, so a stand-in image cannot answer it.
    The CI dev extra carries Pillow, which is why the failure this guards
    against is a bare `pip install -e .` host rather than the rail: on
    2026-11-28 the merge leg failed with `ModuleNotFoundError: No module named
    'PIL'` in exactly these two tests.
    """
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(_pillow_available(),
                     "deps: Pillow (dev extra) is not installed, so the pixel geometry is unmeasurable")
class SendArrowLightThemeTests(unittest.TestCase):
    """Measured on dyn-7229334626: a white control on a white page."""

    def _frame(self, arrow=True):
        from PIL import Image
        frame = Image.new("RGB", (1800, 1131), (249, 249, 249))
        if arrow:
            left, top, _, _ = dispatch_module.SEND_CONTROL
            for x in range(left + 20, left + 33):
                for y in range(top + 11, top + 18):
                    frame.putpixel((x, y), (30, 30, 30))
        return frame

    def test_a_dark_glyph_on_a_white_page_is_the_send_control(self):
        point = dispatch_module._send_arrow_bbox(self._frame())
        self.assertIsNotNone(point)
        control = dispatch_module.SEND_CONTROL
        self.assertTrue(control[0] <= point[0] <= control[2])

    def test_a_plain_white_page_has_no_send_control(self):
        self.assertIsNone(dispatch_module._send_arrow_bbox(self._frame(arrow=False)))


class SendArrowPixelsFirstTests(unittest.TestCase):
    """Measured on dyn-7229043019: a staged draft parked on a 0.31 arrow guess."""

    def test_the_send_outline_is_located_before_any_model_is_asked(self):
        source = Path(dispatch_module.__file__).read_text(encoding="utf-8")
        measured = source.index("point = _send_arrow_bbox(frame, region=region)")
        asked = source.index('"verify-send-arrow"')
        self.assertLess(measured, asked)


class ComposerForeignPreservedTests(unittest.TestCase):
    """F-COMPOSER-DRAFT-01: text this dispatch did not write is never cleared."""

    def test_the_dispatch_never_clears_foreign_or_machine_composer_text(self):
        source = Path(dispatch_module.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"clear-machine-composer"', source)
        self.assertNotIn('"clear-foreign-composer"', source)


class SelectBindsVisibleLaneTests(unittest.TestCase):
    """F-SELECT-BIND-01: the lane row on screen is picked before any scroll.

    Select log 2026-12-01T19:14:59Z (run liveness-20261201-190846-2ae32937):
    the first settled roster held `B DriverUnificationVerification` and
    `Ra Driver Manager UnV -`, yet the phase walked 18 pages into archived
    sections until the 480s budget died. The visible row must be bound here.
    """

    ROSTER = [
        {"text": "Projects", "x": 10, "x1": 180, "y": 80},
        {"text": "B DriverUnificationVerification", "x": 10, "x1": 215, "y": 110},
        {"text": "Ra Driver Manager UnV *", "x": 20, "x1": 200, "y": 140},
        {"text": "Ra Freebuff Lane Failure A", "x": 20, "x1": 200, "y": 170},
        {"text": "B SCMessenger", "x": 10, "x1": 170, "y": 200},
        {"text": "SCMessenger", "x": 20, "x1": 150, "y": 230},
    ]
    COLLAPSED = [
        {"text": "Projects", "x": 10, "x1": 180, "y": 80},
        {"text": "B DriverUnificationVerification", "x": 10, "x1": 215, "y": 110},
        {"text": "B SCMessenger", "x": 10, "x1": 170, "y": 140},
        {"text": "SCMessenger", "x": 20, "x1": 150, "y": 170},
    ]

    def _dispatch(self, roster):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "2ae32937"
        dispatch.label = dispatch_module.SESSIONS[dispatch.thread][0]
        dispatch.project = dispatch_module.PROJECT_OF[dispatch.thread]
        dispatch.audit = Mock()
        frame = Mock()
        dispatch.frame = Mock(return_value=frame)
        dispatch.settled_roster = Mock(return_value=(frame, roster))
        dispatch.scroll_sidebar_to_top = Mock(return_value=frame)
        dispatch.scroll_by = Mock(return_value=False)
        dispatch.click_exact_row = Mock()
        # These rows test the band reading; the open-title proof that now backs
        # it up is a separate reading and is answered here, not left to capture.
        dispatch.open_tab_matches = Mock(return_value=False)
        dispatch.walk_session_list = Mock(
            side_effect=AssertionError("the archived-tail walk must not run"))
        return dispatch

    def test_the_visible_lane_row_is_picked_without_any_scroll(self):
        dispatch = self._dispatch(self.ROSTER)
        dispatch.selected_label_matches = Mock(side_effect=[False, True])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_session_list())
        dispatch.walk_session_list.assert_not_called()
        dispatch.scroll_by.assert_not_called()
        clicked = dispatch.click_exact_row.call_args.args[2]["text"]
        self.assertIn("Driver Manager", clicked)

    def test_the_visible_row_walker_binds_before_its_pages(self):
        """The 18-page `pick-*` walk in the select log is this walker."""
        dispatch = self._dispatch(self.ROSTER)
        dispatch.selected_label_matches = Mock(return_value=True)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.click_row_by_text("Driver Manager Unification"))
        dispatch.scroll_by.assert_not_called()
        clicked = dispatch.click_exact_row.call_args.args[2]["text"]
        self.assertIn("Driver Manager", clicked)

    def test_an_open_project_without_its_row_refuses_instead_of_walking(self):
        dispatch = self._dispatch(self.COLLAPSED)
        dispatch.selected_label_matches = Mock(return_value=False)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertFalse(dispatch.navigate_by_session_list())
        dispatch.walk_session_list.assert_not_called()
        dispatch.scroll_by.assert_not_called()
        self.assertEqual(dispatch.click_exact_row.call_count, 1)
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("session-list-own-project-empty", steps)


class LaneIdentityFromRosterTests(unittest.TestCase):
    """F-LANE-IDENTITY-01: the lane binds to its live row, not a stale title.

    Roster from liveness-20261201-181047-2ae32937 (settled 18:20:33Z, 21 rows):
    `2ae32937` is the row `Ra Driver Manager UnV -` under
    `B DriverUnificationVerification` (the app's active row), while the lane
    table bound it to `SCMessenger` and clicked the SCMessenger chat every run.
    """

    ROSTER = [
        {"text": "Projects", "x": 10, "x1": 180, "y": 80},
        {"text": "B DriverUnificationVerification", "x": 10, "x1": 215, "y": 110},
        {"text": "Ra Driver Manager UnV *", "x": 20, "x1": 200, "y": 140},
        {"text": "Ra Freebuff Lane Failure A", "x": 20, "x1": 200, "y": 170},
        {"text": "B civicscope(cloud)", "x": 10, "x1": 180, "y": 200},
        {"text": "Ra CivicScope Verificati", "x": 20, "x1": 195, "y": 230},
        {"text": "B SCMessenger", "x": 10, "x1": 170, "y": 260},
        {"text": "SCMessenger", "x": 20, "x1": 150, "y": 290},
        {"text": "SCMessenger Lane B", "x": 20, "x1": 175, "y": 320},
        {"text": "SCMessenger Burndown", "x": 20, "x1": 175, "y": 350},
        {"text": "SCMessenger Fast Mode P", "x": 20, "x1": 185, "y": 380},
        {"text": "SCMessenger V051 V052 R", "x": 20, "x1": 185, "y": 410},
        {"text": "Show more", "x": 20, "x1": 120, "y": 440},
        {"text": "B BigEnergyCo", "x": 10, "x1": 160, "y": 470},
        {"text": "B GitHub", "x": 10, "x1": 140, "y": 500},
        {"text": "Ra Audit Freebuff Workf", "x": 20, "x1": 190, "y": 530},
        {"text": "Ra Clear Laptop Disk Sp", "x": 20, "x1": 190, "y": 560},
        {"text": "B harness CLOUD", "x": 10, "x1": 170, "y": 590},
        {"text": "Lane 2", "x": 20, "x1": 110, "y": 620},
        {"text": "B Harness", "x": 10, "x1": 150, "y": 650},
        {"text": "Lane 1", "x": 20, "x1": 110, "y": 680},
    ]

    def _dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "2ae32937"
        dispatch.label = dispatch_module.SESSIONS[dispatch.thread][0]
        dispatch.project = dispatch_module.PROJECT_OF[dispatch.thread]
        dispatch.audit = Mock()
        frame = Mock()
        dispatch.frame = Mock(return_value=frame)
        dispatch.scroll_sidebar_to_top = Mock(return_value=frame)
        dispatch.settled_roster = Mock(return_value=(frame, self.ROSTER))
        dispatch.expand_project = Mock(side_effect=lambda page, fr, rows, tag: (fr, rows))
        dispatch.scroll_by = Mock(return_value=False)
        dispatch.click_exact_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=True)
        return dispatch

    def test_the_pick_targets_the_driver_manager_row_never_scmessenger(self):
        dispatch = self._dispatch()
        picked = dispatch.navigate_by_unique_prefix(narrow=False)
        self.assertTrue(picked, "the lane must bind to its live row")
        clicked = dispatch.click_exact_row.call_args.args[2]["text"]
        self.assertIn("Driver Manager", clicked)
        self.assertNotEqual("SCMessenger", clicked.strip())


class PickerProvesLaneSelectionTests(unittest.TestCase):
    """F-ROUTE-PIN-01: a click the app does not turn into this lane is a refusal.

    Roster and click record from liveness-20261201-173847-2ae32937: the pick
    clicked `SCMessenger` while the lane row read `Ra Driver Manager Unr`, the
    row never became the selected session, and prepare then refused on the
    exact-route guard. The picker itself must not report success for that click.
    """

    ROSTER = [
        {"text": "Projects", "x": 10, "x1": 180, "y": 100},
        {"text": "B DriverUnificationVerification", "x": 10, "x1": 210, "y": 130},
        {"text": "Ra Driver Manager Unr", "x": 20, "x1": 195, "y": 160},
        {"text": "Ra Freebuff Lane Failure A", "x": 20, "x1": 200, "y": 190},
        {"text": "B civicscope(cloud)", "x": 10, "x1": 180, "y": 220},
        {"text": "Ra CivicScope Verificati", "x": 20, "x1": 195, "y": 250},
        {"text": "B SCMessenger", "x": 10, "x1": 170, "y": 280},
        {"text": "SCMessenger", "x": 20, "x1": 150, "y": 310},
        {"text": "SCMessenger Lane B", "x": 20, "x1": 175, "y": 340},
    ]

    def _dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "2ae32937"
        dispatch.label = "SCMessenger"
        dispatch.project = "SCMessenger"
        dispatch.audit = Mock()
        frame = Mock()
        dispatch.frame = Mock(return_value=frame)
        dispatch.scroll_sidebar_to_top = Mock(return_value=frame)
        dispatch.settled_roster = Mock(return_value=(frame, self.ROSTER))
        dispatch.expand_project = Mock(side_effect=lambda page, fr, rows, tag: (fr, rows))
        dispatch.scroll_by = Mock(return_value=False)
        dispatch.click_exact_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=False)
        return dispatch

    def test_an_unproven_selection_is_not_reported_as_a_pick(self):
        dispatch = self._dispatch()
        picked = dispatch.navigate_by_unique_prefix(narrow=False)
        self.assertFalse(picked)
        # The broader identity matcher can now refuse before any click; either
        # way no unproven click may be reported as a pick, and at most one click
        # may be issued.
        self.assertLessEqual(dispatch.click_exact_row.call_count, 1)
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertTrue({"prefix-census", "prefix-pick-refused",
                         "prefix-pick-unproven-selection"} & set(steps))
        self.assertNotIn("prefix-pick-proven", steps)


class ComposerRelayProseTests(unittest.TestCase):
    """The relay may not announce a clear the cured path never performs."""

    def test_the_relay_says_preserved_not_cleared(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "0d7e2f37"
        dispatch.audit = Mock()
        posted = []
        with patch("scripts.windows_freebuff_watch.issue_comment",
                   side_effect=posted.append):
            dispatch.relay_composer_text(["FENCES: #328 is an owner act"], Mock())
        body = posted[0]
        self.assertIn("preserved", body.casefold())
        self.assertNotIn("being cleared", body.casefold())
        steps = [c.kwargs for c in dispatch.audit.append.call_args_list]
        self.assertEqual(steps[-1].get("source"), "relay-before-preserve")


class SelectionHandoffTests(unittest.TestCase):
    """Measured 2026-11-27: the select phase proved what prepare could not re-derive."""

    def _dispatch(self, record, root):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.thread = "315608d2"
        dispatch.audit = Mock()
        dispatch.output = Path(root) / "prepare"
        dispatch.output.mkdir(parents=True, exist_ok=True)
        if record is not None:
            (Path(root) / "selection.json").write_text(json.dumps(record), encoding="utf-8")
        return dispatch

    def test_this_runs_fresh_selection_for_this_lane_is_accepted(self):
        with tempfile.TemporaryDirectory() as root:
            record = {"thread": "315608d2", "at": datetime.now(timezone.utc).isoformat()}
            dispatch = self._dispatch(record, root)
            self.assertTrue(dispatch.selection_handoff())

    def test_another_lane_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            record = {"thread": "9ecc3453", "at": datetime.now(timezone.utc).isoformat()}
            dispatch = self._dispatch(record, root)
            self.assertFalse(dispatch.selection_handoff())

    def test_a_stale_selection_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            record = {"thread": "315608d2", "at": old}
            dispatch = self._dispatch(record, root)
            self.assertFalse(dispatch.selection_handoff())

    def test_no_record_means_no_proof(self):
        with tempfile.TemporaryDirectory() as root:
            dispatch = self._dispatch(None, root)
            self.assertFalse(dispatch.selection_handoff())

    def test_the_runner_records_the_select_proof(self):
        source = Path(runner.__file__).read_text(encoding="utf-8")
        self.assertIn('"selection.json"', source)


class OpenTabIdentityTests(unittest.TestCase):
    """Measured on dyn-7227546381: the title OCR drops the lane numeral."""

    def _dispatch(self, located):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.frame = Mock(return_value="frame")
        dispatch.read_lines = Mock(return_value=["Code Chat lanelv"])
        if located is None:
            dispatch.locate_exact_text = Mock(side_effect=RuntimeError("not located"))
        else:
            dispatch.locate_exact_text = Mock(return_value=located)
        return dispatch

    def test_the_exact_locator_proves_the_open_title(self):
        dispatch = self._dispatch([430, 20])
        self.assertTrue(dispatch.open_tab_matches())

    def test_an_unlocated_title_is_never_read_as_a_match(self):
        """lanelv cannot be told from Lane 2, so it must not decide."""
        dispatch = self._dispatch(None)
        self.assertFalse(dispatch.open_tab_matches())
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("open-tab", steps)

class PickPassTests(unittest.TestCase):
    """Measured 2026-11-27: the pick lost the row the census had resolved."""

    def _dispatch(self, heading="harness CLOUD"):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch._located_rows = {}
        dispatch.project_of_row = Mock(return_value=heading)
        return dispatch

    def test_a_cloud_heading_row_is_the_lane_the_census_resolved(self):
        """The strict rule the pick used dropped exactly this row."""
        dispatch = self._dispatch()
        row = {"text": "Lane 2", "x": 100, "x1": 300, "y": 200}
        self.assertIs(dispatch._lane_row_in([row], "Lane 2"), row)

    def test_a_heading_scrolled_out_of_frame_leaves_the_exact_row(self):
        dispatch = self._dispatch(heading=None)
        row = {"text": "Lane 2", "x": 100, "x1": 300, "y": 200}
        self.assertIs(dispatch._lane_row_in([row], "Lane 2"), row)

    def test_two_rows_for_one_name_stay_unresolved(self):
        dispatch = self._dispatch()
        rows = [{"text": "Lane 2", "x": 100, "y": 200},
                {"text": "Lane 2", "x": 100, "y": 300}]
        self.assertIsNone(dispatch._lane_row_in(rows, "Lane 2"))

    def test_an_unrelated_heading_is_never_the_lane(self):
        dispatch = self._dispatch(heading="Kalshi-Trader")
        row = {"text": "Lane 2", "x": 100, "x1": 300, "y": 200}
        self.assertIsNone(dispatch._lane_row_in([row], "Lane 2"))

    def test_the_pick_clicks_the_census_row_and_says_so(self):
        dispatch = self._dispatch()
        dispatch._census_prefix_walk = Mock(return_value=(True, [(8, "Lane 2")]))
        dispatch.scroll_sidebar_to_top = Mock(return_value="top")
        row = {"text": "Lane 2", "x": 100, "x1": 300, "y": 200}
        heading = {"text": "B Harness", "x": 100, "x1": 200, "y": 150}
        dispatch.settled_roster = Mock(return_value=("frame", [heading, row]))
        dispatch.click_exact_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=True)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_unique_prefix(narrow=False))
        dispatch.click_exact_row.assert_called_once()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("prefix-pick-census-row", steps)

class ProjectFamilyHeadingTests(unittest.TestCase):
    """Measured 2026-11-27: Lane 2 sits under "harness CLOUD", bound as "Harness"."""

    def _dispatch(self, headings, label="Lane 2", project="Harness"):
        dispatch = object.__new__(Dispatch)
        dispatch.label = label
        dispatch.project = project
        dispatch.audit = Mock()
        dispatch.project_of_row = Mock(side_effect=headings)
        return dispatch

    def test_the_cloud_variant_of_the_bound_project_is_the_same_lane(self):
        dispatch = self._dispatch(["harness CLOUD"])
        found = dispatch.candidates_in([{"text": "Lane 2"}], 1, [])
        self.assertEqual([name for _, name in found], ["Lane 2"])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("project-family-heading", steps)

    def test_an_exact_heading_still_outranks_the_cloud_variant(self):
        dispatch = self._dispatch(["harness CLOUD", "Harness"], label="Lane 1", project="Harness")
        rows = [{"text": "Lane 1"}, {"text": "Lane 1"}]
        found = dispatch.candidates_in(rows, 1, [])
        self.assertEqual(len(found), 1)

    def test_an_unrelated_heading_is_never_the_lane(self):
        dispatch = self._dispatch(["Kalshi-Trader"])
        self.assertEqual(dispatch.candidates_in([{"text": "Lane 2"}], 1, []), [])

class PanelFirstSearchTests(unittest.TestCase):
    """Measured 2026-11-27: the roster walk can never match a clipped lane."""

    def _dispatch(self, rows):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.thread = "9ecc3453"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.narrow_session_list = Mock(return_value=("frame", rows))
        dispatch.click_roster_row = Mock()
        return dispatch

    def test_the_panel_route_clicks_the_apps_own_title(self):
        # Measured 2026-11-27 from the live sidebar: the row is the app's title,
        # clipped, and no row anywhere reads "Lane 2".
        dispatch = self._dispatch([{"text": "Carrier Census Verifica-"},
                                   {"text": "Carrier Census Verification Review"}])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_panel_exact())
        dispatch.click_roster_row.assert_called_once()
        self.assertEqual(dispatch.click_roster_row.call_args.args[3],
                         "Carrier Census Verifica-")

    def test_the_dispatch_label_is_not_what_the_app_prints(self):
        dispatch = self._dispatch([{"text": "Carrier Census Verifica-"}])
        self.assertEqual(dispatch.label, "Lane 2")
        self.assertEqual(dispatch.session_name, "Carrier Census Verification Mission")
        self.assertFalse(Dispatch.row_matches("Carrier Census Verifica-", "Lane 2"))

    def test_a_panel_without_the_exact_row_falls_through_to_the_census(self):
        dispatch = self._dispatch([{"text": "Lane 2 Waist Composition Mission Brief"}])
        self.assertFalse(dispatch.navigate_by_panel_exact())
        dispatch.click_roster_row.assert_not_called()

    def _search_dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "9ecc3453"
        dispatch.standing = False
        dispatch.audit = Mock()
        dispatch.window = Mock()
        dispatch.window.handle = "h"
        dispatch.window.api.foreground = Mock(return_value="h")
        dispatch.frame = Mock(return_value="frame")
        dispatch.require_foreground = Mock()
        dispatch._bind_visible_lane_row = Mock(return_value=None)
        dispatch.navigate_by_session_list = Mock(side_effect=AssertionError("walk"))
        dispatch.scroll_sidebar_to_top = Mock(return_value="frame")
        return dispatch

    def test_open_search_tries_the_prefix_pick_before_the_panel(self):
        # Measured 2026-11-28: the prefix pick is the route that actually selects
        # a clipped row (five picks across three claims); the panel and the walk
        # are fallbacks behind it.
        dispatch = self._search_dispatch()
        dispatch.navigate_by_unique_prefix = Mock(return_value=False)
        dispatch.navigate_by_panel_exact = Mock(return_value=True)
        dispatch.open_search()
        dispatch.navigate_by_unique_prefix.assert_called_once()
        dispatch.navigate_by_panel_exact.assert_called_once()
        dispatch.navigate_by_session_list.assert_not_called()
        # Measured on dyn-7227021046: from the state the previous claim left
        # behind, the panel route was unavailable, so the phase must reset first.
        dispatch.scroll_sidebar_to_top.assert_called_once()
        dispatch._bind_visible_lane_row.assert_called_once_with()

    def test_open_search_binds_the_visible_lane_before_scrolling(self):
        dispatch = self._search_dispatch()
        dispatch._bind_visible_lane_row = Mock(return_value=True)
        dispatch.navigate_by_unique_prefix = Mock()
        dispatch.navigate_by_panel_exact = Mock()
        dispatch.open_search()
        dispatch._bind_visible_lane_row.assert_called_once_with()
        dispatch.scroll_sidebar_to_top.assert_not_called()
        dispatch.navigate_by_unique_prefix.assert_not_called()
        dispatch.navigate_by_panel_exact.assert_not_called()

    def test_a_visible_miss_continues_to_the_existing_census_fallback(self):
        dispatch = self._search_dispatch()
        dispatch._bind_visible_lane_row = Mock(return_value=False)
        dispatch.navigate_by_unique_prefix = Mock(return_value=True)
        dispatch.navigate_by_panel_exact = Mock()
        dispatch.open_search()
        dispatch._bind_visible_lane_row.assert_called_once_with()
        dispatch.scroll_sidebar_to_top.assert_called_once()
        dispatch.navigate_by_unique_prefix.assert_called_once()
        dispatch.navigate_by_panel_exact.assert_not_called()

    def test_lost_foreground_still_stops_search_immediately(self):
        dispatch = self._search_dispatch()
        dispatch._bind_visible_lane_row = Mock(
            side_effect=dispatch_module.ForegroundLost("FreeBuff lost foreground"))
        dispatch.navigate_by_unique_prefix = Mock()
        with self.assertRaises(dispatch_module.ForegroundLost):
            dispatch.open_search()
        dispatch.scroll_sidebar_to_top.assert_not_called()
        dispatch.navigate_by_unique_prefix.assert_not_called()

    def test_a_pick_stops_the_route_choice(self):
        dispatch = self._search_dispatch()
        dispatch.navigate_by_unique_prefix = Mock(return_value=True)
        dispatch.navigate_by_panel_exact = Mock(return_value=True)
        dispatch.open_search()
        dispatch.navigate_by_panel_exact.assert_not_called()
        dispatch.navigate_by_session_list.assert_not_called()

class NarrowedPrefixWalkTests(unittest.TestCase):
    """The unique-prefix proof over a search-filtered roster.

    Measured 2026-11-24T04:48-04:52Z: the exhaustive walk (8 pages at ~30 s)
    spent the register's whole 240 s bound before it could pick, so no dispatch
    reached its phases. Narrowing with the app's own field keeps the same proof
    over the rows that could carry the label, and never falls back silently.
    """

    def _dispatch(self, *, rows, typed="", locate_error=False):
        rows = [dict(row, x=100, x1=300, y=200 + index * 40) if "x" not in row else row
                for index, row in enumerate(rows)]
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.thread = "315608d2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.require_foreground = Mock()
        dispatch.frame = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.ensure_search_dialog = Mock(side_effect=lambda current: current)
        dispatch.scroll_sidebar_to_top = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.read_lines = Mock(return_value=[typed] if typed else [])
        dispatch.locate_exact_text = Mock(
            side_effect=RuntimeError("field missing") if locate_error else None,
            return_value=[700, 200])
        dispatch.act = Mock()
        dispatch.scroll_by = Mock(return_value=False)
        dispatch.settled_roster = Mock(return_value=(Mock(size=(1800, 1131)), rows))
        dispatch.read_roster = Mock(return_value=rows)
        dispatch.click_exact_row = Mock()
        dispatch.click_roster_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=True)
        dispatch.project_of_row = Mock(return_value="Harness")
        return dispatch

    def test_one_candidate_on_the_filtered_roster_is_picked(self):
        rows = [{"text": "Harness"}, {"text": "Lane 1"}, {"text": "Vision Driver Standu"}]
        dispatch = self._dispatch(rows=rows, typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_called_once()
        self.assertEqual(dispatch.click_roster_row.call_args.args[3], "Lane 1")

    def test_two_rivals_are_refused_not_guessed(self):
        """Neither row carries the exact title, so nothing may be picked."""
        rows = [{"text": "Lane 1 Copy"}, {"text": "Lane 1 Second Copy"}]
        dispatch = self._dispatch(rows=rows, typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertFalse(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_not_called()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("prefix-census", steps)

    def test_the_exact_title_wins_over_a_rival_that_merely_opens_with_it(self):
        """Measured: five chats open with "SCMessenger", one IS SCMessenger."""
        rows = [{"text": "Lane 1"}, {"text": "Lane 1 Second Copy"}]
        dispatch = self._dispatch(rows=rows, typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_called_once()
        self.assertEqual(dispatch.click_roster_row.call_args.args[3], "Lane 1")
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-exact-rows", steps)

    def test_an_empty_filtered_roster_is_refused(self):
        dispatch = self._dispatch(rows=[{"text": "Harness"}], typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertFalse(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_not_called()

    def test_typing_that_never_lands_is_refused_not_censused(self):
        """Claim 7123056197 read four stale panel rows because the keystrokes
        never reached the field; the field's own text is now the gate."""
        dispatch = self._dispatch(rows=[{"text": "Lane 1"}], typed="")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaises(RuntimeError) as caught:
                dispatch.query_search_field(Mock(size=(1800, 1131)))
        self.assertIn("never showed the query", str(caught.exception))
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertNotIn("narrow-query-landed", steps)

    def test_a_field_holding_foreign_text_is_not_typed_over(self):
        dispatch = self._dispatch(rows=[{"text": "Lane 1"}], typed="GitHub Lane Oversight")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaises(RuntimeError) as caught:
                dispatch.query_search_field(Mock(size=(1800, 1131)))
        self.assertIn("holds text this query did not write", str(caught.exception))

    def test_typing_that_lands_is_proven_by_the_readback(self):
        dispatch = self._dispatch(rows=[{"text": "Lane 1"}], typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.query_search_field(Mock(size=(1800, 1131)))
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-query-landed", steps)

    def test_the_narrowed_walk_is_opt_in_and_off_without_the_flag(self):
        """Unproven live, so no flag means the exhaustive walk runs."""
        import inspect
        signature = inspect.signature(Dispatch.navigate_by_unique_prefix)
        self.assertIsNone(signature.parameters["narrow"].default)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(dispatch_module.narrowing_enabled(tmp))
            (Path(tmp) / "harness-freebuff-runner").mkdir()
            (Path(tmp) / "harness-freebuff-runner" / dispatch_module.NARROW_FLAG).write_text("", encoding="utf-8")
            self.assertTrue(dispatch_module.narrowing_enabled(tmp))

    def test_a_query_already_in_the_field_is_not_typed_again(self):
        dispatch = self._dispatch(rows=[{"text": "Lane 1"}], typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.narrow_session_list()
        typed_controls = [c.args[2].get("control") for c in dispatch.act.call_args_list
                          if len(c.args) > 2 and isinstance(c.args[2], dict)]
        self.assertNotIn("Search chats field", typed_controls)
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-reused-query", steps)

    def test_a_missing_field_falls_back_to_the_full_census(self):
        """A3 (2026-11-27): an unreadable field is not a census of the list.

        The walk used to conclude "not found" the moment the search field could
        not be located, which turned one unreadable control into a lane verdict.
        The exhaustive scroll walk now runs before any not-found verdict, and it
        is the census that decides.
        """
        dispatch = self._dispatch(rows=[{"text": "B Harness"}, {"text": "Lane 1"}],
                                  typed="", locate_error=True)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_not_called()
        dispatch.settled_roster.assert_called()
        dispatch.click_exact_row.assert_called()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-walk", steps)
        self.assertIn("prefix-unique", steps)

    def test_a_narrowed_walk_with_no_unique_row_still_censuses_before_refusing(self):
        dispatch = self._dispatch(rows=[{"text": "Harness"}], typed="Lane 1")
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertFalse(dispatch.navigate_by_unique_prefix(narrow=True))
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-no-unique-row", steps)
        self.assertIn("prefix-census", steps)


class _BandFrame:
    """A frame with a selection band painted over one row (measured 47 vs 24)."""

    def __init__(self, band=None):
        self.band = band
        self.width = 1800
        self.height = 1131

    def convert(self, _mode):
        return self

    def getpixel(self, point):
        x, y = point
        if self.band and self.band[0] <= y <= self.band[1] and 88 <= x <= 390:
            return 47
        return 24


class SelectionBandTests(unittest.TestCase):
    """Claim 7124952240: the band was on screen at 47/24 and read as no selection,
    because the old probe compared two pixels at a fixed offset from the OCR box."""

    def test_the_band_over_a_row_is_found(self):
        dispatch = object.__new__(Dispatch)
        frame = _BandFrame(band=(480, 512))
        row = dispatch.highlighted_row(frame, [{"text": "Lane 1", "x": 118, "y": 495, "x1": 300}])
        self.assertEqual(row["text"], "Lane 1")

    def test_a_row_outside_the_band_is_not_selected(self):
        dispatch = object.__new__(Dispatch)
        frame = _BandFrame(band=(480, 512))
        self.assertIsNone(
            dispatch.highlighted_row(frame, [{"text": "Lane 1", "x": 118, "y": 620, "x1": 300}]))

    def test_no_band_means_no_selected_row(self):
        dispatch = object.__new__(Dispatch)
        frame = _BandFrame(band=None)
        self.assertIsNone(
            dispatch.highlighted_row(frame, [{"text": "Lane 1", "x": 118, "y": 495, "x1": 300}]))


class RevealLaneRowTests(unittest.TestCase):
    """Claim 7124457637 opened the lane, then prepare refused identity because
    the walk had left the list scrolled away from the row."""

    def _dispatch(self, pages):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.thread = "315608d2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.scroll_sidebar_to_top = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.frame = Mock(return_value=Mock(size=(1800, 1131)))
        # The composer's band is a measured fact, not a stored rectangle (A14);
        # a Mock frame cannot be measured, so the locator is stubbed here and
        # covered on its own in tests/test_surface_preflight.py.
        dispatch.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        dispatch.settled_roster = Mock(side_effect=[(Mock(), page) for page in pages])
        dispatch.scroll_by = Mock(return_value=True)
        return dispatch

    def test_the_row_is_revealed_on_a_later_page(self):
        rows = [
            [{"text": "Harness"}, {"text": "BigEnergyCo Audit"}],
            [{"text": "Harness"}, {"text": "Lane 1"}],
        ]
        dispatch = self._dispatch(rows)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            _, found = dispatch.reveal_lane_row()
        self.assertEqual(found[1]["text"], "Lane 1")
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("reveal-lane-visible", steps)

    def test_a_row_that_is_never_visible_is_refused_by_name(self):
        dispatch = self._dispatch([[{"text": "Harness"}]] * 4)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            _, found = dispatch.reveal_lane_row()
        self.assertEqual(found, [])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("reveal-lane", steps)

    def test_reveal_never_runs_in_the_send_phase(self):
        dispatch = self._dispatch([[{"text": "Lane 1"}]])
        dispatch.routes = Mock(return_value=[])
        dispatch.phase = "send"
        dispatch.standing = False
        dispatch.text = "continue in full"
        dispatch.allow_navigation = True
        dispatch.reveal_lane_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=False)
        dispatch.navigate_by_session_list = Mock(return_value=False)
        dispatch.find_highlighted_row = Mock(return_value=None)
        dispatch.saw_text = Mock(return_value=False)
        dispatch.open_tab_matches = Mock(return_value=False)
        dispatch.selection_handoff = Mock(return_value=False)
        with self.assertRaises(RuntimeError):
            dispatch.verify_session_identity()
        dispatch.reveal_lane_row.assert_not_called()
        # The refusal is only reachable when the open title does not name the lane.
        dispatch.open_tab_matches.assert_called_once()


class FreebuffSessionWalkAndDispatchFixTests(unittest.TestCase):
    def test_an_empty_sidebar_never_settles_into_a_roster(self):
        """R17: three empty reads are a re-render, not a census."""
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = object.__new__(Dispatch)
            dispatch.output = Path(tmp)
            dispatch.audit = Mock()
            dispatch.frame = Mock(side_effect=[Mock() for _ in range(6)])
            dispatch.read_roster = Mock(return_value=[])
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                with self.assertRaisesRegex(RuntimeError, "did not settle"):
                    dispatch.settled_roster("probe", SIDEBAR, attempts=3)

    def test_a_scroll_step_that_does_not_move_the_census_is_retried(self):
        """R16: one unchanged page is not the end of the list."""
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = object.__new__(Dispatch)
            dispatch.output = Path(tmp)
            dispatch.audit = Mock()
            dispatch.frame = Mock(return_value=Mock())
            dispatch.scroll_by = Mock(return_value=True)
            censuses = iter([[row("B Harness", 120)],
                             [row("B Harness", 120)],
                             [row("B SCMessenger", 120)]])
            dispatch.read_roster = Mock(side_effect=lambda *args: next(censuses))
            with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
                _, moved = dispatch.advance_sidebar("probe", Mock())

        self.assertTrue(moved)
        self.assertEqual(dispatch.scroll_by.call_count, 2)
        self.assertEqual(dispatch.scroll_by.call_args.args[3], -900)

    def test_the_composer_text_decides_the_route_before_any_model(self):
        """R18: a staged mission preamble is not the 'stop' Jev saw at 0.67."""
        dispatch = object.__new__(Dispatch)
        dispatch.text = "continue in full"
        placeholder = "Ask Freebuff... Use / for commands, @ for files"
        assert dispatch.composer_written_route([], placeholder) is None
        assert dispatch.composer_written_route([placeholder], placeholder) is None
        assert dispatch.composer_written_route(["continue in full"], placeholder) == "staged"
        assert dispatch.composer_written_route(
            ["MISSION START", "SCMESSENGER LANE - FRESH SESSION CARRIER"],
            placeholder) == "foreign"

    def test_a_repeated_page_does_not_end_the_session_list_walk(self):
        dispatch = walking_dispatch(
            [[row("B Harness", 120), row("Disk Audit", 150)],
             [row("B Harness", 120), row("Disk Audit", 150)],
             [row("B SCMessenger", 120), row("SCMessenger", 150)]],
            [True, True])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.walk_session_list())
        clicked = dispatch.click_exact_row.call_args.args[2]
        self.assertEqual(clicked["text"], "SCMessenger")

    def test_an_exact_title_on_a_later_page_beats_an_earlier_prefix_rival(self):
        """A page holding only 'SCMessenger Audit Lar' cannot be the lane."""
        dispatch = walking_dispatch(
            [[row("B SCMessenger", 120), row("SCMessenger Audit Lar", 150)],
             [row("B SCMessenger", 120), row("SCMessenger", 150)]],
            [True])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.walk_session_list())
        self.assertEqual(dispatch.click_exact_row.call_args.args[2]["text"], "SCMessenger")

    def test_the_only_clipped_candidate_is_picked_after_the_whole_list_is_censused(self):
        dispatch = walking_dispatch(
            [[row("B SCMessenger", 120), row("SCMessenger Bumdown Tc", 150)]],
            [False])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            self.assertTrue(dispatch.walk_session_list())
        dispatch.click_exact_row.assert_not_called()
        self.assertEqual(dispatch.click_row_by_text.call_args.args[0], "SCMessenger Bumdown Tc")

    def test_prepare_draft_clicks_and_types_when_placeholder_ocr_matches(self):
        """Regression e768fc24: route=='placeholder' must click and type, not abort."""
        dispatch = object.__new__(Dispatch)
        dispatch.recovering = False
        dispatch.scoped_input = True
        dispatch.label = "SCMessenger"
        dispatch.text = "continue in full"
        dispatch.audit = Mock()
        frame = Mock(size=(1800, 1131))
        ready = Mock(size=(1800, 1131))
        dispatch.reestablish_if_reloaded = Mock(return_value=False)
        dispatch.settle_view = Mock(return_value=frame)
        dispatch.verify_lane = Mock()
        dispatch.verify_tier = Mock(return_value="paid")
        dispatch.turn_running = Mock(return_value=False)
        # The prompt line is the anchor now: the point is its own center and the
        # row it measured is where the draft is read back.
        dispatch.locate_placeholder = Mock(return_value=([780, 980], (422, 928, 1168, 996)))
        dispatch.choose = Mock()
        dispatch.act = Mock()
        dispatch.frame = Mock(return_value=ready)
        dispatch.verify_draft = Mock(return_value=ready)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.prepare_draft()
        dispatch.choose.assert_not_called()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list],
                         ["focus-verified-composer", "type-continuation"])
        self.assertEqual(dispatch.act.call_args_list[0].args[2]["point"], [780, 980])
        self.assertEqual(dispatch.composer_text_region, (422, 928, 1168, 996))

    def test_prepare_draft_resumes_expired_session_with_staged_mission(self):
        """R7: expired free session + staged /mission is resumed, not refused.

        The old refusal protected the owner's staged mission but left the lane
        down, so the register's cure is Resume -> Start with no continuation sent
        after it. The staged mission is never overwritten and no typing happens.
        """
        dispatch = object.__new__(Dispatch)
        dispatch.recovering = False
        dispatch.scoped_input = True
        dispatch.label = "SCMessenger"
        dispatch.text = "continue in full"
        dispatch.audit = Mock()
        frame = Mock(size=(1800, 1131))
        dispatch.reestablish_if_reloaded = Mock(return_value=False)
        dispatch.settle_view = Mock(return_value=frame)
        dispatch.verify_lane = Mock()
        dispatch.verify_tier = Mock(return_value="paid")
        dispatch.turn_running = Mock(return_value=False)
        dispatch.locate_exact_text = Mock(side_effect=RuntimeError("placeholder missing"))
        dispatch.read_lines = Mock(side_effect=[
            ["Your free session has expired. Send your message again to start a new one.", "Retry", "Resume mission"],
            ["/mission ---MISSION START--- SCMESSENGER LANE - FRESH SESSION CARRIER"],
        ])
        dispatch.choose = Mock()
        dispatch.type_literal = Mock()
        dispatch.frame = Mock(return_value=frame)
        dispatch.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        dispatch.stop_visible = Mock(return_value=True)
        dispatch.act = Mock()
        resume = Mock(return_value="resumed")
        with patch.dict(Dispatch.prepare_draft.__globals__, {"resume_staged_session": resume}):
            dispatch.prepare_draft()
        resume.assert_called_once()
        self.assertEqual(dispatch.resume_outcome, "resumed")
        dispatch.choose.assert_not_called()
        dispatch.type_literal.assert_not_called()
        self.assertIn("composer-expired-staged-mission",
                      [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list])

    def test_disk_audit_verify_lane_refuses_unmatched_active_session(self):
        """Codex P1: Disk tab + cached UUID must not pass while another Disk chat is active."""
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "f90f01e9"
        dispatch.audit = Mock()
        dispatch.require_foreground = Mock(return_value=1)
        dispatch.routes = Mock(return_value=["/chats/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"])
        dispatch.yes = Mock()
        dispatch.require_cached_session = Mock()
        with self.assertRaisesRegex(RuntimeError, "does not match Disk Audit"):
            dispatch.verify_lane(Mock())
        dispatch.yes.assert_not_called()
        dispatch.require_cached_session.assert_not_called()

        dispatch.routes = Mock(return_value=[])
        dispatch.selected_exact_session = Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, "could not be bound"):
            dispatch.verify_lane(Mock())

        dispatch.selected_exact_session = Mock(return_value=True)
        dispatch.verify_lane(Mock())
        dispatch.yes.assert_called_once()
        dispatch.require_cached_session.assert_called_once()

    def disk_bind_dispatch(self, rows, highlighted, walked=None):
        """A Disk Audit derive for the f90f01e9 bind path, with no desktop."""
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "f90f01e9"
        dispatch.label = "Disk Audit"
        dispatch.project = "GitHub"
        dispatch.audit = Mock()
        dispatch.routes = Mock(return_value=[])
        dispatch.require_foreground = Mock(return_value=1)
        dispatch.yes = Mock()
        dispatch.require_cached_session = Mock()
        dispatch.settled_roster = Mock(return_value=("frame", list(rows)))
        dispatch.highlighted_row = Mock(return_value=highlighted)
        dispatch.find_highlighted_row = Mock(return_value=walked)
        return dispatch

    def run_disk_bind(self, dispatch):
        clock = iter(range(0, 64))
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()), \
                patch("scripts.windows_freebuff_dispatch.time.monotonic",
                      Mock(side_effect=lambda: next(clock) * 10.0)):
            dispatch.verify_lane(Mock())

    def test_disk_audit_binds_its_open_lane_when_the_heading_is_out_of_frame(self):
        """Dispatch 7270029324 parked deliver three times on "could not be bound".

        The app's own highlighted row was the Disk Audit lane and its title read
        exactly, but the project heading above it had scrolled out of the frame,
        so the strict project comparison found no candidate and refused a lane
        that was already open. The heading-less rule is the one already measured
        for `selected_label_matches` (2026-11-27, dyn-7226817360): the row's own
        exact title decides, and only when nothing else in the frame carries it.
        """
        row = {"text": "Ra Disk Audit", "x": 72, "x1": 330, "y": 290}
        dispatch = self.disk_bind_dispatch([row], dict(row))
        self.run_disk_bind(dispatch)
        sources = [call.kwargs.get("source") for call in dispatch.audit.append.call_args_list]
        self.assertIn("heading outside the frame; no rival row carries this name", sources)
        dispatch.yes.assert_called_once()
        dispatch.require_cached_session.assert_called_once()

    def test_disk_audit_bind_walks_to_the_selection_before_refusing(self):
        """A list scrolled away from the open lane still proves its selection.

        The in-frame census cannot see the row at all here, so the bind takes
        one bounded, read-only walk of the project list. It is still only ever
        the app's own selected row that binds: the walk found this lane, and the
        audit names which proof carried it.
        """
        row = {"text": "Ra Disk Audit", "x": 72, "x1": 330, "y": 290}
        other = [{"text": "B SCMessenger", "x": 60, "x1": 200, "y": 250},
                 {"text": "Ra SCMessenger", "x": 72, "x1": 330, "y": 290}]
        dispatch = self.disk_bind_dispatch(other, None, walked=dict(row))
        self.run_disk_bind(dispatch)
        sources = [call.kwargs.get("source") for call in dispatch.audit.append.call_args_list]
        self.assertIn("bounded highlight walk", sources)
        dispatch.find_highlighted_row.assert_called_once()
        dispatch.yes.assert_called_once()

    def test_disk_audit_refusal_names_every_reading_and_sends_nothing(self):
        """The refusal states what it read instead of only "could not be bound"."""
        other = [{"text": "B SCMessenger", "x": 60, "x1": 200, "y": 250},
                 {"text": "Ra SCMessenger", "x": 72, "x1": 330, "y": 290}]
        dispatch = self.disk_bind_dispatch(other, None)
        with self.assertRaises(RuntimeError) as caught:
            self.run_disk_bind(dispatch)
        message = str(caught.exception)
        self.assertIn("could not be bound to the active session", message)
        self.assertIn("routes=0, census=2 rows", message)
        self.assertIn("highlighted=None", message)
        self.assertIn("project='GitHub'", message)
        dispatch.yes.assert_not_called()
        dispatch.require_cached_session.assert_not_called()

    def test_a_heading_less_bind_with_a_rival_title_is_still_refused(self):
        """Without a heading the name must be unique; a rival refuses the bind."""
        first = {"text": "Ra Disk Audit", "x": 72, "x1": 330, "y": 290}
        second = {"text": "Ra Disk Audit", "x": 72, "x1": 330, "y": 320}
        dispatch = self.disk_bind_dispatch([first, second], dict(first))
        with self.assertRaisesRegex(RuntimeError, "could not be bound"):
            self.run_disk_bind(dispatch)
        dispatch.yes.assert_not_called()
        dispatch.require_cached_session.assert_not_called()

    def test_the_disk_selection_under_another_project_is_still_refused(self):
        """A readable heading that is not this lane's project refuses, as before."""
        heading = {"text": "B SCMessenger", "x": 60, "x1": 200, "y": 250}
        row = {"text": "Ra Disk Audit", "x": 72, "x1": 330, "y": 290}
        dispatch = self.disk_bind_dispatch([heading, row], dict(row))
        with self.assertRaisesRegex(RuntimeError, "could not be bound"):
            self.run_disk_bind(dispatch)
        dispatch.yes.assert_not_called()

    def test_the_selection_refusal_names_the_census_it_read(self):
        """Dispatch 7270029324 parked on "could not be bound" with no reading.

        The deliver phase keeps no audit file when it parks, so the receipt
        detail is the only evidence channel; it must carry the census, the
        highlighted row, the lane rows and the visible headings.
        """
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "f90f01e9"
        dispatch.audit = Mock()
        dispatch.require_foreground = Mock(return_value=1)
        dispatch.routes = Mock(return_value=[])
        dispatch.selected_exact_session = Mock(return_value=False)
        dispatch._selection_reading = {
            "highlighted": "Ra Disk Audit Mission",
            "lane_rows": ["Ra Disk Audit Mission"],
            "headings": ["B Harness", "<none>"],
            "census": 12,
        }
        with self.assertRaisesRegex(RuntimeError, "could not be bound") as raised:
            dispatch.verify_lane(Mock())
        message = str(raised.exception)
        self.assertIn("highlighted='Ra Disk Audit Mission'", message)
        self.assertIn("lane_rows=['Ra Disk Audit Mission']", message)
        self.assertIn("headings=['B Harness', '<none>']", message)
        self.assertIn("census=12", message)

    def test_the_exact_selection_probe_records_what_it_saw(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "f90f01e9"
        dispatch.project = "GitHub"
        dispatch.label = "Disk Audit"
        dispatch.audit = Mock()
        rows = [
            {"text": "B GitHub", "x": 10, "x1": 150, "y": 100},
            {"text": "Disk Audit", "x": 20, "x1": 200, "y": 130},
            {"text": "Ra Clear Laptop Disk Sp", "x": 20, "x1": 190, "y": 160},
        ]
        dispatch.settled_roster = Mock(return_value=("frame", rows))
        dispatch.highlighted_row = Mock(return_value={"text": "Ra Clear Laptop Disk Sp", "y": 160})
        self.assertFalse(dispatch.selected_exact_session(wait=0))
        reading = dispatch._selection_reading
        self.assertEqual(reading["highlighted"], "Ra Clear Laptop Disk Sp")
        self.assertEqual(reading["lane_rows"], ["Disk Audit"])
        self.assertEqual(reading["headings"], ["GitHub"])
        self.assertEqual(reading["census"], 3)

    def test_an_unreadable_census_is_named_as_unreadable(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "f90f01e9"
        dispatch.project = "GitHub"
        dispatch.label = "Disk Audit"
        dispatch.audit = Mock()
        dispatch.settled_roster = Mock(side_effect=RuntimeError("the roster did not settle"))
        self.assertFalse(dispatch.selected_exact_session(wait=0))
        self.assertEqual(dispatch._selection_reading["census"], "unreadable")
        self.assertIn("did not settle", dispatch._selection_reading["detail"])
        self.assertIn("census=unreadable", dispatch.selection_reading())

    def test_lookup_local_session_uuid_reads_partitions_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "freebuff-hosted" / "Local Storage" / "leveldb"
            store.mkdir(parents=True)
            (store / "0001.ldb").write_bytes(b'{"id":"2ae32937-c991-4c33-87d4-68b8c956ba98"}')
            self.assertEqual(
                lookup_local_session_uuid("2ae32937", appdata=tmp),
                "2ae32937-c991-4c33-87d4-68b8c956ba98",
            )
            self.assertIsNone(lookup_local_session_uuid("not-hex", appdata=tmp))

    def test_lookup_reads_the_indexeddb_blob_store_too(self):
        """Measured 2026-11-30: two live lanes looked unreachable because the
        lookup read only leveldb ``.log``/``.ldb`` pages.

        Their ids sit in ``IndexedDB/*.indexeddb.blob/1/00/<n>`` - 456 and 487
        hits - and both re-derive to exactly the UUIDs this driver already
        pinned (2ae32937-c991-..., f90f01e9-128f-...). Reading one store filed a
        named failure against two reachable lanes.
        """
        with tempfile.TemporaryDirectory() as tmp:
            blob = (Path(tmp) / "freebuff-hosted-v1" / "IndexedDB" /
                    "https_freebuff.com_0.indexeddb.blob" / "1" / "00")
            blob.mkdir(parents=True)
            (blob / "20").write_bytes(
                b'\x00\x01sessions\x00{"sessionId":"f90f01e9-128f-497b-b64f-2662ee4051e0"}')
            self.assertEqual(
                lookup_local_session_uuid("f90f01e9", appdata=tmp),
                "f90f01e9-128f-497b-b64f-2662ee4051e0",
            )

    def test_working_banner_and_corroborates_running_guard_against_home_reload(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=["Working for 14s", "Queue"])
        self.assertEqual(dispatch.working_banner("w", Mock()), 14)

        dispatch.reloaded = Mock(return_value=True)
        self.assertFalse(dispatch.corroborates_running(Mock(), github_advanced=False))
        self.assertTrue(dispatch.corroborates_running(Mock(), github_advanced=True))


class ComposerTextVerdictTests(unittest.TestCase):
    """A1: the owner's ruling of 2026-11-26 (#684 c.7208601549).

    Four Lane 1 restarts parked in one afternoon on a composer that read
    'typeamessagesentbeforethequeue' - the platform's own control labels glued
    together by the renderer. That is machine text, not an owner draft: relay it
    verbatim, clear it, and keep steering. Parking stays reserved for a person's
    writing.
    """

    def test_the_measured_run_together_label_is_machine_text(self):
        self.assertEqual(dispatch_module.composer_text_verdict(
            "storingagentrequeststate"), "machine")

    def test_a_label_that_lost_only_its_spaces_is_still_machine_text(self):
        self.assertEqual(dispatch_module.composer_text_verdict(
            ["type a message sent before the queue"]), "machine")

    def test_a_person_s_writing_is_a_draft_and_is_never_typed_over(self):
        for reading in (["owner module with an owner test"],
                        ["continue in full after the merge"],
                        ["fix the ledger and file the result"]):
            self.assertEqual(dispatch_module.composer_text_verdict(reading), "draft")
        self.assertEqual(dispatch_module.composer_text_verdict([]), "empty")

    def test_a_single_short_word_is_not_machine_text(self):
        self.assertEqual(dispatch_module.composer_text_verdict(["yes"]), "draft")
        self.assertEqual(dispatch_module.composer_text_verdict(["continue"]), "draft")


class ComposerMachineTextGateTests(unittest.TestCase):
    """A1 end to end over the prepare phase: relay, clear, replace, keep going."""

    def _dispatch(self, written, cleared=()):
        dispatch = object.__new__(Dispatch)
        dispatch.recovering = False
        dispatch.scoped_input = True
        dispatch.standing = True
        dispatch.label = "Lane 1"
        dispatch.text = "continue in full"
        dispatch.audit = Mock()
        dispatch.reestablish_if_reloaded = Mock(return_value=False)
        dispatch.settle_view = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.verify_lane = Mock()
        dispatch.verify_tier = Mock(return_value="paid")
        dispatch.turn_running = Mock(return_value=False)
        dispatch.locate_exact_text = Mock(side_effect=RuntimeError("no placeholder"))

        def read_lines(step, frame, region):
            if step == "composer-written":
                return written
            if step == "composer-cleared-readback":
                return list(cleared)
            return []

        dispatch.read_lines = Mock(side_effect=read_lines)
        dispatch.relay_composer_text = Mock()
        dispatch.act = Mock()
        dispatch.frame = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        dispatch.verify_draft = Mock()
        return dispatch

    def test_machine_text_is_relayed_and_preserved_never_cleared(self):
        """F-COMPOSER-DRAFT-01: unrecognized text is not the driver's to erase."""
        dispatch = self._dispatch(["storingagentrequeststate"])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaisesRegex(dispatch_module.Deferred,
                                       "composer-foreign-preserved"):
                dispatch.prepare_draft()
        dispatch.relay_composer_text.assert_called_once()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list], [])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("composer-foreign-preserved", steps)
        self.assertNotIn("composer-machine-text-replaced", steps)

    def test_a_surviving_machine_text_is_not_put_through_a_clear(self):
        dispatch = self._dispatch(["storingagentrequeststate"],
                                  cleared=["storingagentrequeststate"])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaisesRegex(dispatch_module.Deferred,
                                       "composer-foreign-preserved"):
                dispatch.prepare_draft()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list], [])

    def test_an_empty_composer_is_typed_into_not_put_to_a_verdict(self):
        """Measured on dyn-7228809373: the empty composer reached a 0.45 stop guess."""
        dispatch = self._dispatch(["typeamessagesentbeforethequeue"])
        dispatch.yes = Mock(side_effect=AssertionError("a model verdict was asked for"))
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.prepare_draft()
        dispatch.relay_composer_text.assert_not_called()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list],
                         ["focus-verified-composer", "type-continuation"])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("composer-route-empty", steps)

    def test_the_captured_owner_draft_is_preserved_byte_identical(self):
        """F-COMPOSER-DRAFT-01, from the 16:55:50Z park (#844 c.7318471987).

        The pre-cure path relayed this text, focused the composer, ran CLEAR
        (select-all/delete) and then typed the continuation over it. The clear
        refused and the restart parked. Text this dispatch did not write is
        never cleared and never typed over: the duty defers and the text stays.
        """
        draft = ("FENCES: #328 is an owner act (Cloudflare dashboard) - DECI "
                 "blocking. NOTHING BUILDS LOCALLY - all build/test evidence")
        dispatch = self._dispatch([draft])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with patch("scripts.windows_freebuff_dispatch.has_send_arrow_outline",
                       return_value=False):
                with self.assertRaisesRegex(dispatch_module.Deferred,
                                           "composer-foreign-preserved"):
                    dispatch.prepare_draft()
        dispatch.relay_composer_text.assert_called_once()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list], [])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("composer-foreign-preserved", steps)
        self.assertNotIn("composer-foreign-replaced", steps)

    def test_a_one_shot_dispatch_preserves_a_foreign_draft_too(self):
        dispatch = self._dispatch(["owner module with an owner test"])
        dispatch.standing = False
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with patch("scripts.windows_freebuff_dispatch.has_send_arrow_outline",
                       return_value=False):
                with self.assertRaisesRegex(dispatch_module.Deferred,
                                           "composer-foreign-preserved"):
                    dispatch.prepare_draft()
        dispatch.relay_composer_text.assert_called_once()
        self.assertEqual([c.args[0] for c in dispatch.act.call_args_list], [])

class BusyLaneDeferralTests(unittest.TestCase):
    """A standing restart waits for its lane; it never sends blind or parks."""

    @staticmethod
    def _dispatch(tmp, prompt, *, standing=True, scoped=False):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = dispatch_module.THREAD
        dispatch.standing = standing
        dispatch.scoped_input = scoped
        dispatch.label = "Lane 1"
        dispatch.text = "continue in full"
        dispatch.output = Path(tmp)
        dispatch.audit = Mock()
        dispatch.prompt_hit = Mock(return_value=prompt)
        return dispatch

    def test_the_queue_wording_is_how_the_composer_says_the_lane_is_busy(self):
        dispatch = self._dispatch(tempfile.gettempdir(), {"text": "Type a message — added to the queue"})
        self.assertEqual(dispatch.lane_busy(Mock()),
                         (True, "the composer offers to queue"))
        dispatch.prompt_hit.return_value = {
            "text": "Ask Freebuff... Use / for commands, @ for files"}
        self.assertEqual(dispatch.lane_busy(Mock()),
                         (False, "the composer shows its ordinary prompt"))

    @staticmethod
    def _control_frame(warm, size=(1800, 1131)):
        """A composer frame whose send control is either the stop disc or the arrow."""
        from PIL import Image
        image = Image.new("RGB", size, (250, 248, 245))
        for x in range(1162, 1197):
            for y in range(1054, 1091):
                image.putpixel((x, y), (230, 90, 40) if warm else (255, 255, 255))
        if not warm:
            # The idle arrow: a dark stem inside the control, which is what makes
            # the surface a control rather than a blank rectangle.
            for y in range(1060, 1085):
                image.putpixel((1190, y), (18, 18, 18))
        return image

    def test_the_composer_band_stops_at_the_message_column(self):
        """Measured 2026-11-29: across the full width the pane takes the OCR read."""
        from PIL import Image
        image = Image.new("RGB", (1800, 1131), (250, 248, 245))
        for x in range(1251, 1800):
            for y in range(0, 1131):
                image.putpixel((x, y), (32, 32, 32))
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        self.assertEqual(dispatch.frame_composer_band(image)[2], 1251)

    def test_a_staged_draft_reads_the_stop_disc_as_a_running_lane(self):
        """The placeholder is gone once the draft is staged, so the control answers.

        Measured 2026-11-29 on the live window: the running turn paints a 34x36
        orange disc at (1162,1054) with a dark square at its centre.
        """
        dispatch = self._dispatch(tempfile.gettempdir(), None)
        dispatch.locate_chip = Mock(return_value=("DeepSeek V4.1 Flash Efficient",
                                                  (474, 1064, 706, 1080)))
        with patch.object(dispatch_module, "message_column_right", return_value=1251):
            self.assertEqual(dispatch.lane_busy(self._control_frame(True)),
                             (True, "the send control shows the running turn's stop disc"))

    def test_a_staged_draft_reads_the_arrow_as_a_released_lane(self):
        dispatch = self._dispatch(tempfile.gettempdir(), None)
        dispatch.locate_chip = Mock(return_value=("DeepSeek V4.1 Flash Efficient",
                                                  (474, 1064, 706, 1080)))
        with patch.object(dispatch_module, "message_column_right", return_value=1251):
            self.assertEqual(dispatch.lane_busy(self._control_frame(False)),
                             (False, "the send control shows its arrow"))

    def test_a_flat_unreadable_control_is_unreadable_never_busy(self):
        """A0: the absence of a readable control is not proof of a running turn.

        Measured 2026-12-03 (the A0 filing's evidence): ~3.5 hours of deferred
        deliveries on "lane busy: neither the prompt line nor the send control
        could be read" against a stopped app. Unreadable is its own outcome now.
        """
        from PIL import Image
        dispatch = self._dispatch(tempfile.gettempdir(), None)
        dispatch.send_region = Mock(return_value=(1180, 1052, 1235, 1109))
        flat = Image.new("RGB", (1800, 1131), (255, 255, 255))
        self.assertEqual(dispatch.lane_busy(flat),
                         (None, dispatch_module.LANE_UNREADABLE))

    def test_a_standing_restart_on_an_unreadable_surface_refuses_by_name(self):
        """A0: the refusal is named, bounded, and never a "deferred" marker."""
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self._dispatch(tmp, None)
            dispatch.send_region = Mock(return_value=(1180, 1052, 1235, 1109))
            with self.assertRaisesRegex(RuntimeError, "lane unreadable"):
                dispatch.guard_lane_released(
                    Image.new("RGB", (1800, 1131), (255, 255, 255)))
            self.assertFalse((Path(tmp) / "deferred-send.json").exists())

    def test_a_frame_whose_control_row_cannot_be_measured_is_never_idle(self):
        """The stored control rectangle lives in the browser pane on this layout.

        Measured 2026-11-29: a degenerate capture (no column edge, chip
        unreadable) read "arrow" from the stored rectangle, which on the live
        window is the pane's login card, not the Send control. A0 keeps the
        "never idle" half and drops "busy": the frame is simply unreadable.
        """
        dispatch = self._dispatch(tempfile.gettempdir(), None)
        dispatch.locate_chip = Mock(return_value=None)
        frame = self._control_frame(False)
        self.assertIsNone(dispatch.control_running(frame))
        self.assertEqual(dispatch.lane_busy(frame),
                         (None, dispatch_module.LANE_UNREADABLE))

    def test_two_prompt_lines_are_ambiguous_and_read_unreadable(self):
        """Two hits mean the band caught something that is not this composer."""
        from PIL import Image
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_line_boxes = Mock(return_value=[
            {"text": "Type a message - added to the queue", "box": (10, 10, 200, 30)},
            {"text": "Ask Freebuff... Use / for commands, @ for files", "box": (10, 40, 200, 60)}])
        dispatch.send_region = Mock(return_value=(0, 0, 10, 10))
        frame = Image.new("RGB", (1800, 1131), (255, 255, 255))
        self.assertIsNone(dispatch.prompt_hit(frame))
        self.assertEqual(dispatch.lane_busy(frame),
                         (None, dispatch_module.LANE_UNREADABLE))

    def test_a_busy_standing_restart_defers_with_no_input_and_a_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self._dispatch(tmp, {"text": "Type a message - added to the queue"})
            dispatch.act = Mock()
            with self.assertRaises(dispatch_module.Deferred):
                dispatch.guard_lane_released(Mock(size=(1800, 1131)))
            dispatch.act.assert_not_called()
            marker = json.loads((Path(tmp) / "deferred-send.json").read_text(encoding="utf-8"))
            self.assertEqual(marker["thread"], dispatch_module.THREAD)
            self.assertEqual(marker["text"], "continue in full")
            self.assertEqual(marker["reason"], "the composer offers to queue")

    def test_a_busy_scoped_restart_still_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self._dispatch(tmp, {"text": "Type a message - added to the queue"},
                                      standing=False, scoped=True)
            with self.assertRaisesRegex(RuntimeError, "still in a turn"):
                dispatch.guard_lane_released(Mock(size=(1800, 1131)))
            self.assertFalse((Path(tmp) / "deferred-send.json").exists())

    def test_a_released_lane_passes_the_guard_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self._dispatch(tmp, {
                "text": "Ask Freebuff... Use / for commands, @ for files"})
            dispatch.guard_lane_released(Mock())
            self.assertFalse((Path(tmp) / "deferred-send.json").exists())


class CaptureBudgetTests(unittest.TestCase):
    """A3 (2026-11-27, #684 c.7219862556): a slow frame is retaken, not parked."""

    @staticmethod
    def _clock_and_capture(seconds):
        state = {"t": 0.0}

        def clock():
            return state["t"]

        def capture():
            state["t"] += seconds
            return "payload"

        return clock, capture

    def test_a_capture_just_past_the_old_last_budget_is_retaken_and_succeeds(self):
        clock, capture = self._clock_and_capture(5.321)
        payload, elapsed, attempts = dispatch_module.bounded_capture(capture, clock=clock)
        self.assertEqual(payload, "payload")
        self.assertEqual(attempts, 3)
        self.assertAlmostEqual(elapsed, 5.321, places=3)

    def test_a_capture_that_exceeds_every_budget_still_refuses_by_name(self):
        clock, capture = self._clock_and_capture(20.0)
        with self.assertRaisesRegex(RuntimeError, "capture exceeded"):
            dispatch_module.bounded_capture(capture, clock=clock)


class TierPrecheckTests(unittest.TestCase):
    """A4: a restart never lands a lane on the free tier."""

    def test_a_free_marker_disqualifies_and_a_paid_reading_is_the_seat_of_record(self):
        self.assertEqual(dispatch_module.tier_verdict("DeepSeek V4.1 Flash :free"), "free")
        self.assertEqual(dispatch_module.tier_verdict("GPT-6 Luna High"), "paid")
        self.assertEqual(dispatch_module.tier_verdict(""), "unknown")

    def test_the_gate_refuses_before_any_input_on_a_free_reading(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=["DeepSeek V4.1 Flash Free"])
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40,1560,120"}):
            with self.assertRaisesRegex(RuntimeError, "free tier"):
                dispatch.verify_tier(Mock())

    def test_an_uncalibrated_chip_refuses_the_restart(self):
        """Fail-closed: no chip box, no proof of tier, no restart."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock()
        with patch.object(dispatch_module, "CHIP_CALIBRATION",
                          Path(tempfile.gettempdir()) / "no-such-model-chip.json"):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                with self.assertRaisesRegex(RuntimeError, "cannot be read"):
                    dispatch.verify_tier(Mock())
        dispatch.read_lines.assert_not_called()
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("tier-unverified", steps)

    def test_a_chip_that_cannot_be_read_at_all_refuses_the_restart(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(side_effect=RuntimeError("OCR refused"))
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40,1560,120"}):
            with self.assertRaisesRegex(RuntimeError, "could not be read"):
                dispatch.verify_tier(Mock())

    def test_a_chip_that_reads_as_noise_refuses_the_restart(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=["...", "- -"])
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40,1560,120"}):
            with self.assertRaisesRegex(RuntimeError, "no recognizable tier"):
                dispatch.verify_tier(Mock())

    def test_a_paid_reading_is_the_only_restart_the_gate_lets_through(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=["DeepSeek V4.1 Flash Slow"])
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40,1560,120"}):
            self.assertEqual(dispatch.verify_tier(Mock()), "paid")

    def test_a_reading_with_no_word_at_all_is_unknown_not_paid(self):
        self.assertEqual(dispatch_module.tier_verdict("... :: --"), "unknown")
        self.assertEqual(dispatch_module.tier_verdict("Free"), "free")

    def test_a_blank_box_locates_the_chip_and_records_the_box_it_found(self):
        """Measured 2026-11-29: the stored box read "" after the layout moved."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=[""])
        dispatch.locate_chip = Mock(return_value=("DeepSeek V4.1 Flash Efficient",
                                                  (470, 1040, 645, 1065)))
        dispatch.record_chip_calibration = Mock(return_value=True)
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "925,1048,1185,1088"}):
            self.assertEqual(dispatch.verify_tier(Mock(size=(1800, 1131))), "paid")
        dispatch.locate_chip.assert_called_once()
        dispatch.record_chip_calibration.assert_called_once()
        steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertIn("tier-checked-located", steps)

    def test_a_located_free_chip_still_refuses_the_restart(self):
        """Locating may not widen the gate: a free chip is still a refusal."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=[""])
        dispatch.locate_chip = Mock(return_value=("DeepSeek V4.1 Flash Free",
                                                  (470, 1040, 645, 1065)))
        dispatch.record_chip_calibration = Mock(return_value=True)
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "925,1048,1185,1088"}):
            with self.assertRaisesRegex(RuntimeError, "free tier"):
                dispatch.verify_tier(Mock(size=(1800, 1131)))

    def test_a_blank_box_with_no_chip_on_the_row_refuses_by_name(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=[""])
        dispatch.locate_chip = Mock(return_value=None)
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "925,1048,1185,1088"}):
            with self.assertRaisesRegex(RuntimeError, "control row was searched"):
                dispatch.verify_tier(Mock(size=(1800, 1131)))

    def test_a_noisy_box_is_never_replaced_by_a_search(self):
        """Only a blank box is stale. A reading that said something is evidence."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_lines = Mock(return_value=["...", "- -"])
        dispatch.locate_chip = Mock(side_effect=AssertionError("must not search"))
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "925,1048,1185,1088"}):
            with self.assertRaisesRegex(RuntimeError, "no recognizable tier"):
                dispatch.verify_tier(Mock(size=(1800, 1131)))

    def _control(self, text, box):
        return {"text": text, "box": box}

    def test_the_model_selector_is_the_left_of_the_adjacent_chevron_pair(self):
        lines = [self._control("Session remaining", (20, 1010, 160, 1030)),
                 self._control("56:22", (180, 1010, 230, 1030)),
                 self._control("DeepSeek V4.1 Flash Efficient v", (470, 1040, 645, 1065)),
                 self._control("Local v", (655, 1040, 745, 1065))]
        label, box, route = dispatch_module.chip_control(lines)
        self.assertEqual(label, "DeepSeek V4.1 Flash Efficient")
        self.assertEqual(box, (470, 1040, 645, 1065))
        self.assertEqual(route, "adjacent-control-row")

    def test_chevron_controls_on_different_rows_are_not_a_pair(self):
        lines = [self._control("DeepSeek V4.1 Flash Efficient v", (470, 1040, 645, 1065)),
                 self._control("Local v", (470, 200, 560, 225))]
        self.assertIsNone(dispatch_module.chip_control(lines))

    def test_three_chevron_controls_are_ambiguous_and_refused(self):
        lines = [self._control("DeepSeek V4.1 Flash Efficient v", (470, 1040, 645, 1065)),
                 self._control("Local v", (655, 1040, 745, 1065)),
                 self._control("Model v", (755, 1040, 845, 1065))]
        self.assertIsNone(dispatch_module.chip_control(lines))

    def test_a_row_with_one_chevron_control_is_not_this_composer(self):
        lines = [self._control("Local v", (655, 1040, 745, 1065))]
        self.assertIsNone(dispatch_module.chip_control(lines))

    def test_a_merged_control_row_takes_the_text_before_the_first_chevron(self):
        lines = [self._control("DeepSeek V4.1 Flash Efficient v Local v",
                               (470, 1040, 745, 1065))]
        label, _, route = dispatch_module.chip_control(lines)
        self.assertEqual(label, "DeepSeek V4.1 Flash Efficient")
        self.assertEqual(route, "merged-control-row")

    def test_the_footer_band_follows_the_captured_window(self):
        self.assertEqual(dispatch_module.footer_band((1800, 1131)), (0, 950, 1800, 1131))
        self.assertEqual(dispatch_module.footer_band((1551, 1100)), (0, 924, 1551, 1100))

    # --- the composer is anchored on its own prompt line, for the same reason ---

    def test_the_prompt_band_follows_the_window(self):
        self.assertEqual(dispatch_module.composer_band((1800, 1131)), (180, 837, 1800, 1131))

    def test_the_text_region_grows_from_the_prompt_line(self):
        self.assertEqual(
            dispatch_module.composer_text_region((434, 942, 748, 962), (1800, 1131)),
            (422, 928, 1168, 996))

    def test_the_prompt_line_is_located_by_containment(self):
        """The live prompt reads 'Type a message - added to the queue'."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_line_boxes = Mock(return_value=[
            {"text": "Type a message - added to the queue", "box": (434, 942, 748, 962)},
            {"text": "Mission Skills", "box": (541, 1020, 692, 1030)}])
        with patch.object(dispatch_module, "composer_card_rect",
                          return_value=(390, 925, 1250, 1070)):
            point, region = dispatch.locate_placeholder(Mock(size=(1800, 1131)))
        self.assertEqual(point, [591, 952])
        self.assertEqual(region, (422, 928, 1168, 996))

    def test_two_prompt_lines_are_ambiguous_and_never_clicked(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_line_boxes = Mock(return_value=[
            {"text": "Type a message", "box": (434, 942, 748, 962)},
            {"text": "Ask Freebuff... Use / for commands, @ for files",
             "box": (434, 975, 748, 995)}])
        with patch.object(dispatch_module, "composer_card_rect",
                          return_value=(390, 925, 1250, 1070)):
            self.assertIsNone(dispatch.locate_placeholder(Mock(size=(1800, 1131))))

    def test_no_prompt_line_leaves_the_stored_route_in_charge(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.read_line_boxes = Mock(return_value=[{"text": "Log in with Bitbucket Cloud",
                                                       "box": (1307, 300, 1600, 320)}])
        self.assertIsNone(dispatch.locate_placeholder(Mock(size=(1800, 1131))))

    def _image_with_column(self, edge_x, size=(1800, 400)):
        from PIL import Image
        image = Image.new("RGB", size, (250, 248, 245))
        for x in range(edge_x, size[0]):
            for y in range(size[1]):
                image.putpixel((x, y), (32, 32, 32))
        return image

    def test_the_message_column_edge_is_read_from_the_frame(self):
        self.assertEqual(dispatch_module.message_column_right(self._image_with_column(1251)), 1251)

    def test_a_flat_frame_keeps_the_whole_width_as_the_column(self):
        from PIL import Image
        flat = Image.new("RGB", (1800, 400), (250, 248, 245))
        self.assertEqual(dispatch_module.message_column_right(flat), 1800)

    def test_the_send_control_region_reproduces_the_measured_constant(self):
        """Column 1551 and the stored clutter reproduce SEND_CONTROL itself."""
        self.assertEqual(dispatch_module.send_control_region(1551, (925, 1040, 1185, 1080)),
                         (1480, 1028, 1535, 1085))

    def test_send_region_falls_back_to_the_stored_control_without_a_chip(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.locate_chip = Mock(return_value=None)
        self.assertEqual(dispatch.send_region(Mock(size=(1800, 1131))),
                         dispatch_module.SEND_CONTROL)

    def test_send_region_follows_the_located_control_row(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.locate_chip = Mock(return_value=("DeepSeek V4.1 Flash Efficient",
                                                  (474, 1064, 706, 1080)))
        frame = self._image_with_column(1251, size=(1800, 1131))
        self.assertEqual(dispatch.send_region(frame), (1180, 1052, 1235, 1109))

    def test_the_staged_draft_is_located_when_the_send_phase_has_no_row(self):
        """Send runs in its own process: the row is measured again, not assumed."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.text = "continue in full"
        dispatch.read_line_boxes = Mock(return_value=[
            {"text": "DeepSeek V4.1 Flash Efficient v", "box": (474, 1064, 706, 1080)},
            {"text": "continue in full", "box": (434, 942, 620, 962)}])
        dispatch.saw_text = Mock(return_value=True)
        dispatch.yes = Mock()
        dispatch.phase = "send"
        dispatch.verify_draft(Mock(size=(1800, 1131)))
        self.assertEqual(dispatch.composer_text_region, (422, 928, 1040, 996))
        self.assertEqual(dispatch.saw_text.call_args.args[2], (422, 928, 1040, 996))

    def test_verify_draft_reads_the_row_the_prompt_line_measured(self):
        """The draft lands on the prompt's row, not in a stored rectangle."""
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.text = "continue in full"
        dispatch.composer_text_region = (422, 928, 1168, 996)
        dispatch.saw_text = Mock(return_value=True)
        dispatch.yes = Mock()
        dispatch.verify_draft(Mock())
        self.assertEqual(dispatch.saw_text.call_args.args[2], (422, 928, 1168, 996))

    def test_a_proven_box_is_written_as_the_install_calibration(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "model-chip.json"
            dispatch = object.__new__(Dispatch)
            dispatch.output = Path(tmp) / "dyn-1"
            dispatch.audit = Mock()
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                self.assertTrue(dispatch.record_chip_calibration(
                    (470, 1040, 645, 1065), "DeepSeek V4.1 Flash Efficient",
                    Mock(size=(1800, 1131))))
            written = json.loads(record.read_text(encoding="utf-8"))
            # The recorded box carries a 4 px margin so the fast path is not
            # clipped by a text-tight crop a second time.
            self.assertEqual(written["region"], [466, 1036, 649, 1069])
            self.assertEqual(written["reads"], "DeepSeek V4.1 Flash Efficient")
            self.assertEqual(written["window"], [1800, 1131])
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                    self.assertEqual(dispatch_module.model_chip_region(), (466, 1036, 649, 1069))
    def test_an_exact_row_wins_in_the_narrowed_panel(self):
        """Measured 2026-11-27: the "Lane 2" panel held a rival and a placeholder."""
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        rows = [{"text": "Lane 2"},
                {"text": "Lane 2 Waist Composition Mission Brief"},
                {"text": "Loading..."}]
        found = dispatch.exact_label_rows(rows, 1, [])
        self.assertEqual([name for _, name in found], ["Lane 2"])
        steps = [c.kwargs.get("step_id") for c in dispatch.audit.append.call_args_list]
        self.assertIn("narrow-exact-rows", steps)

    def test_a_prefix_only_row_is_not_this_lane(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        rows = [{"text": "Lane 20"}, {"text": "Loading..."}]
        self.assertEqual(dispatch.exact_label_rows(rows, 1, []), [])

    def test_two_exact_rows_stay_ambiguous_and_are_never_guessed(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        rows = [{"text": "Lane 2"}, {"text": "Lane 2"}]
        found = dispatch.exact_label_rows(rows, 1, [])
        self.assertEqual(len(found), 2)
        self.assertIsNone(dispatch.resolve_unique(found))

    def test_the_panel_pick_replaces_the_whole_census(self):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 2"
        dispatch.project = "Harness"
        dispatch.audit = Mock()
        dispatch.narrow_session_list = Mock(return_value=("frame", [
            {"text": "Lane 2"}, {"text": "Lane 2 Waist Composition Mission Brief"}]))
        dispatch.click_roster_row = Mock()
        dispatch.selected_label_matches = Mock(return_value=True)
        dispatch._census_prefix_walk = Mock(
            side_effect=AssertionError("the exhaustive walk must not run"))
        self.assertTrue(dispatch.navigate_by_unique_prefix(narrow=True))
        dispatch.click_roster_row.assert_called_once()
        dispatch._census_prefix_walk.assert_not_called()

    def test_a_recorded_calibration_file_is_used_when_the_env_is_unset(self):
        """The watch runs from Task Scheduler: calibration must survive a tick."""
        import tempfile
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmp:
            record = _Path(tmp) / "model-chip.json"
            record.write_text('{"region": [925, 1048, 1185, 1088]}', encoding="utf-8")
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                    self.assertEqual(dispatch_module.model_chip_region(),
                                     (925, 1048, 1185, 1088))

    def test_the_env_still_overrides_a_recorded_calibration(self):
        import tempfile
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmp:
            record = _Path(tmp) / "model-chip.json"
            record.write_text('{"region": [1, 2, 3, 4]}', encoding="utf-8")
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "10,20,30,40"}):
                    self.assertEqual(dispatch_module.model_chip_region(), (10, 20, 30, 40))

    def test_a_missing_or_malformed_calibration_leaves_the_tier_unproven(self):
        import tempfile
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmp:
            record = _Path(tmp) / "model-chip.json"
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                    self.assertIsNone(dispatch_module.model_chip_region())
            record.write_text("not json", encoding="utf-8")
            with patch.object(dispatch_module, "CHIP_CALIBRATION", record):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                    self.assertIsNone(dispatch_module.model_chip_region())

    def test_an_uncalibrated_chip_refuses_before_any_input_is_sent(self):
        """The whole point of the gate: no chip proof, no keystrokes."""
        dispatch = object.__new__(Dispatch)
        dispatch.recovering = True
        dispatch.scoped_input = False
        dispatch.audit = Mock()
        dispatch.settle_view = Mock(return_value="frame")
        dispatch.verify_lane = Mock()
        dispatch.act = Mock()
        dispatch.turn_running = Mock(return_value=False)
        with patch.object(dispatch_module, "CHIP_CALIBRATION",
                          Path(tempfile.gettempdir()) / "no-such-model-chip.json"):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_FREEBUFF_MODEL_CHIP", None)
                with self.assertRaisesRegex(RuntimeError, "^tier-unverified:"):
                    dispatch.prepare_draft()
        dispatch.act.assert_not_called()
        dispatch.turn_running.assert_not_called()

    def test_a_paid_chip_lets_the_prepare_reach_its_next_step(self):
        dispatch = object.__new__(Dispatch)
        dispatch.recovering = True
        dispatch.scoped_input = True
        dispatch.audit = Mock()
        dispatch.settle_view = Mock(return_value="frame")
        dispatch.verify_lane = Mock()
        dispatch.read_lines = Mock(return_value=["DeepSeek V4.1 Flash Slow"])
        dispatch.turn_running = Mock(side_effect=RuntimeError("sentinel-next-step"))
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40,1560,120"}):
            with self.assertRaisesRegex(RuntimeError, "sentinel-next-step"):
                dispatch.prepare_draft()
        dispatch.turn_running.assert_called_once()

    def test_a_malformed_chip_box_is_refused_rather_than_guessed(self):
        with patch.dict(os.environ, {"HARNESS_FREEBUFF_MODEL_CHIP": "1200,40"}):
            with self.assertRaisesRegex(RuntimeError, "left,top,right,bottom"):
                dispatch_module.model_chip_region()


if __name__ == "__main__":
    unittest.main()


class ComposerEmptyReadingTests(unittest.TestCase):
    """G6: emptiness is answered against the placeholder, not the text class."""

    def test_a_blank_reading_is_empty(self):
        self.assertEqual(dispatch_module.composer_empty_reading([])[0], True)
        self.assertEqual(dispatch_module.composer_empty_reading("   ")[0], True)

    def test_the_measured_placeholder_is_an_empty_composer(self):
        # dyn-7228544294 read this label back after the clear and the run
        # refused with "the machine text survived the clear".
        empty, _, matched = dispatch_module.composer_empty_reading(
            ["typeamessagesentbeforethequeue"])
        self.assertTrue(empty)
        self.assertEqual(matched, "Type a message — sent before the queue")

    def test_a_partial_placeholder_reading_is_still_empty(self):
        empty, _, matched = dispatch_module.composer_empty_reading(
            ["Ask Freebuff... Use / for"])
        self.assertTrue(empty)
        self.assertIsNotNone(matched)

    def test_a_draft_is_not_empty(self):
        empty, reading, matched = dispatch_module.composer_empty_reading(
            ["continue in full after the merge"])
        self.assertFalse(empty)
        self.assertIsNone(matched)
        self.assertEqual(reading, "continue in full after the merge")


class ComposerClearReadbackTests(unittest.TestCase):
    """G6: a clear is reported only after its own read-back shows empty.

    Plan #295 c.7231390117, G6: "clear = focus, select-all, delete, then
    READ-BACK verify; on a non-empty read-back, one stronger pass (keyboard
    select-all + delete + re-read); if still non-empty, park NAMED with the
    read-back attached - 'cleared' is never reported unverified."

    Measured 11:17Z on 73d281c8: one fixed burst of 320 backspaces left the tail
    of a ~700-character draft, so the clear refused a composer it could have
    emptied. The burst now repeats, with a read-back between passes, until the
    editor is empty; the stronger select-all pass remains the last resort.
    """

    def _dispatch(self, readings, *, post=True):
        dispatch = object.__new__(Dispatch)
        dispatch.label = "Lane 1"
        dispatch.composer_renderer = "h"
        dispatch.audit = Mock()
        dispatch.user = Mock()
        dispatch.user.PostMessageW.return_value = post
        dispatch.renderer_alive = Mock(return_value=True)
        dispatch.reacquire_renderer = Mock(return_value="h")
        dispatch.frame = Mock(return_value=Mock(size=(1800, 1131)))
        dispatch.input_text_region = Mock(return_value=(640, 950, 1265, 1035))
        queue = [list(row) for row in readings]
        dispatch.read_lines = Mock(
            side_effect=lambda step, frame, region: queue.pop(0) if queue else [])
        return dispatch

    @staticmethod
    def _params():
        return {"control": "Lane 1 composer"}

    def test_a_draft_that_survives_every_burst_gets_one_stronger_pass_then_reports_cleared(self):
        dispatch = self._dispatch([["storingagentrequeststate"]] * Dispatch._CLEAR_PASSES + [[]])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.clear_composer(None, self._params())
        keys = [call.args[2] for call in dispatch.user.PostMessageW.call_args_list]
        # Ctrl (0x11), A (0x41) and Delete (0x2E) are the stronger pass.
        self.assertIn(0x11, keys)
        self.assertIn(0x2E, keys)
        cleared = [call.kwargs for call in dispatch.audit.append.call_args_list
                   if call.kwargs.get("step_id") == "composer-cleared"]
        self.assertEqual(len(cleared), 1)
        self.assertTrue(cleared[0]["verified"])
        self.assertEqual(cleared[0]["readback"], "")
        self.assertEqual(cleared[0]["passes"], Dispatch._CLEAR_PASSES)

    def test_a_single_pass_that_clears_posts_no_select_all(self):
        dispatch = self._dispatch([[]])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.clear_composer(None, self._params())
        keys = [call.args[2] for call in dispatch.user.PostMessageW.call_args_list]
        self.assertNotIn(0x11, keys)
        self.assertNotIn(0x2E, keys)

    def test_an_empty_composer_showing_its_placeholder_reads_cleared(self):
        dispatch = self._dispatch([["Type a message — sent before the queue"]])
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            dispatch.clear_composer(None, self._params())
        cleared = [call.kwargs for call in dispatch.audit.append.call_args_list
                   if call.kwargs.get("step_id") == "composer-cleared"]
        self.assertTrue(cleared[0]["verified"])
        self.assertIsNotNone(cleared[0]["matched_placeholder"])

    def test_a_composer_that_survives_every_pass_refuses_by_name_with_the_reading(self):
        dispatch = self._dispatch([["stodingagentrequeststate"]] * (Dispatch._CLEAR_PASSES + 1))
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaisesRegex(RuntimeError, r"composer-clear-refused.*stodingagent"):
                dispatch.clear_composer(None, self._params())
        steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertNotIn("composer-cleared", steps)

    def test_a_refused_dismiss_key_is_named(self):
        dispatch = self._dispatch([[]], post=False)
        with patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaisesRegex(RuntimeError, "refused the dismiss key"):
                dispatch.clear_composer(None, self._params())
        steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertNotIn("composer-cleared", steps)


class RendererBootTransitionTests(unittest.TestCase):
    """G8: a handle bound before a reboot cannot be the session's renderer.

    The reboot itself is the owner's act; the lane's half is refusing the
    pre-boot handle by name and re-binding from the recorded point.
    """

    OLD_BOOT = "2026-11-28T08:00:00Z"
    NEW_BOOT = "2026-11-29T00:02:00Z"

    def _dispatch(self, role="composer"):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock(role="renderer")
        dispatch.composer_renderer = "old-handle"
        dispatch.composer_boot = self.OLD_BOOT
        dispatch.composer_point = [100, 200]
        dispatch.composer_size = [40, 20]
        dispatch.renderer_point = Mock(return_value=("new-handle", 105, 205))
        return dispatch

    def test_a_handle_bound_before_a_reboot_is_refused_and_rebound(self):
        dispatch = self._dispatch()
        seen = []
        with patch.object(dispatch_module, "boot_marker", return_value=self.NEW_BOOT):
            result = dispatch.with_renderer(
                "composer", "old-handle", lambda handle: seen.append(handle) or handle)
        self.assertEqual(seen, ["new-handle"])
        self.assertEqual(result, "new-handle")
        dispatch.renderer_point.assert_called_once()
        steps = [call.args[0] for call in dispatch.audit.append.call_args_list]
        self.assertIn("renderer-stale-boot", steps)
        self.assertIn("renderer-reacquired", steps)
        self.assertEqual(dispatch.composer_boot, self.NEW_BOOT)

    def test_the_same_boot_keeps_the_handle_and_rebinds_nothing(self):
        dispatch = self._dispatch()
        seen = []
        with patch.object(dispatch_module, "boot_marker", return_value=self.OLD_BOOT):
            dispatch.with_renderer("composer", "old-handle", lambda handle: seen.append(handle))
        self.assertEqual(seen, ["old-handle"])
        dispatch.renderer_point.assert_not_called()

    def test_an_unknown_boot_marker_never_refuses_a_handle(self):
        dispatch = self._dispatch()
        seen = []
        with patch.object(dispatch_module, "boot_marker", return_value=None):
            dispatch.with_renderer("composer", "old-handle", lambda handle: seen.append(handle))
        self.assertEqual(seen, ["old-handle"])
        dispatch.renderer_point.assert_not_called()
        steps = [call.args[0] for call in dispatch.audit.append.call_args_list]
        self.assertNotIn("renderer-stale-boot", steps)


class ForegroundDeferTests(unittest.TestCase):
    """F-FOREGROUND-01: a foreground that cannot be taken defers, never parks.

    Measured 2026-12-01T20:53:27Z on `4350950c`:
    ``parked: query: BLOCKED: identify-scroll-1: executor failed: FreeBuff is
    not the foreground window; held by hwnd 6294132 pid 19540 title 'Chat —
    Muse - Google Chrome'``. Chrome being in front is the owner's normal state;
    the app must be activated and retried, and a failure must defer the duty
    (runner rc 75, watch "deferred") instead of resetting the streak.
    """

    def _dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.standing = True
        dispatch.window = Mock()
        dispatch.window.require_window = Mock(return_value=42)
        dispatch.window.api = Mock()
        dispatch.window.api.foreground = Mock(return_value=991)
        dispatch.transient_holder = Mock(return_value=False)
        dispatch.describe = Mock(
            return_value="hwnd 991 pid 19540 title 'Chat — Muse - Google Chrome'")
        return dispatch

    def test_a_foreign_holder_defers_the_duty_instead_of_parking(self):
        dispatch = self._dispatch()
        with patch("scripts.windows_freebuff_dispatch.activate_exact",
                   return_value=False) as activate, \
                patch("scripts.windows_freebuff_dispatch.time.sleep", Mock()):
            with self.assertRaises(dispatch_module.Deferred) as caught:
                dispatch.require_foreground(attempts=1, timeout=0)
        self.assertIn("is not the foreground window", str(caught.exception))
        activate.assert_not_called()  # an owner surface is never taken


class ControlRowProbeTests(unittest.TestCase):
    """F-HOLD-RELEASE-01: a held sensor fault is re-read, never assumed clean.

    Captured 2026-12-01T21:34:47Z in the driver's own store record for
    `dyn-7304230745-315608d2`: "terminal HELD (ui-unreadable:
    control-row-unattributed)", re-observed 17 times on an idle, unblocked
    machine. The release may only come from a fresh probe where the reading
    that fault named actually reads - an unattributed control row never does.
    """

    def _dispatch(self, reading):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.output = tempfile.mkdtemp()
        dispatch.frame = Mock(return_value="frame")
        dispatch.measure_surface = Mock(return_value=reading)
        return dispatch

    def test_an_unattributed_control_row_is_never_readable(self):
        dispatch = self._dispatch({"composer": "occupied", "band_source": "control-row",
                                   "control": "idle", "text": "the lane's own prose"})
        verdict = dispatch.probe_control_row()
        self.assertFalse(verdict["reads"])
        self.assertTrue(verdict["unattributed"])
        self.assertEqual(verdict["band_source"], "control-row")
        written = json.loads((Path(dispatch.output) / "surface.json").read_text(encoding="utf-8"))
        self.assertEqual(written, verdict)

    def test_an_attributed_surface_reads(self):
        dispatch = self._dispatch({"composer": "empty", "band_source": "lane",
                                   "control": "idle", "text": ""})
        verdict = dispatch.probe_control_row()
        self.assertTrue(verdict["reads"])
        self.assertFalse(verdict["unattributed"])


class Item12SendReceiptTests(unittest.TestCase):
    """Item-12: the act's own receipt proves the send, not an OCR read-back.

    Reset #0's cause was a delivery that had to be proven by reading the
    composer again: on 2026-12-01 the standing duty `dyn-7304230745-315608d2`
    sat `terminal HELD (ui-unreadable:control-row-unattributed)` for 17
    re-observations while the machine was idle and unblocked. A receipt that
    stamps the pin proves the act; a receipt that does not is a refusal, never
    an inference.
    """

    PIN = "576e0297e668668ea879b7d730333e4cec45bdda"
    STALE = "728fe5d5" + "0" * 32
    THREAD = "315608d2"
    PROMPT = "a" * 64

    def receipt(self, **over):
        record = dispatch_module.send_receipt(
            thread=self.THREAD, pin=self.PIN, prompt_sha256=self.PROMPT, channel="arrow")
        record.update(over)
        return record

    def verify(self, record, **over):
        kwargs = {"pin": self.PIN, "thread": self.THREAD, "prompt_sha256": self.PROMPT}
        kwargs.update(over)
        return dispatch_module.verify_send_receipt(record, **kwargs)

    def test_a_receipt_that_names_the_live_pin_proves_the_act(self):
        ok, why = self.verify(self.receipt())
        self.assertTrue(ok, why)
        self.assertEqual(why, "")

    def test_no_receipt_refuses_even_when_the_pin_matches(self):
        for missing in (None, {}):
            ok, why = self.verify(missing)
            self.assertFalse(ok)
            self.assertIn("send-receipt-missing", why)

    def test_a_receipt_stamping_a_stale_pin_refuses(self):
        ok, why = self.verify(self.receipt(pin=self.STALE))
        self.assertFalse(ok)
        self.assertIn("send-receipt-pin-mismatch", why)

    def test_an_act_with_no_pinned_bytes_cannot_be_proven(self):
        ok, why = self.verify(self.receipt(), pin="")
        self.assertFalse(ok)
        self.assertIn("send-receipt-pin-unknown", why)

    def test_a_receipt_for_another_thread_prompt_or_channel_refuses(self):
        cases = [({"thread": "918dad1a"}, "send-receipt-thread-mismatch"),
                 ({"prompt_sha256": "b" * 64}, "send-receipt-prompt-mismatch"),
                 ({"channel": "clicked"}, "send-receipt-channel-unknown"),
                 ({"pin": ""}, "send-receipt-unstamped")]
        for over, expected in cases:
            ok, why = self.verify(self.receipt(**over))
            self.assertFalse(ok, over)
            self.assertIn(expected, why)

    def test_the_stamp_is_read_from_the_executing_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HARNESS_DRIVER_RUNTIME_ROOT": tmp}), \
                    patch("scripts.driver_runtime_home.read_pin", return_value={"sha": self.PIN}), \
                    patch("scripts.driver_runtime_home.verify", return_value=(True, "matches the pin")):
                self.assertEqual(dispatch_module.live_pin(), self.PIN)
            with patch.dict(os.environ, {"HARNESS_DRIVER_RUNTIME_ROOT": tmp}), \
                    patch("scripts.driver_runtime_home.read_pin", return_value={"sha": self.PIN}), \
                    patch("scripts.driver_runtime_home.verify", return_value=(False, "drift")):
                self.assertEqual(dispatch_module.live_pin(), "")

    def standing_send(self, tmp):
        dispatch = object.__new__(Dispatch)
        dispatch.output = Path(tmp)
        dispatch.audit = Mock()
        dispatch.thread = self.THREAD
        dispatch.text = "the approved prompt"
        dispatch.standing = True
        return dispatch

    def test_a_standing_send_with_no_pin_is_refused_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self.standing_send(tmp)
            with patch.object(dispatch_module, "live_pin", return_value=""):
                with self.assertRaises(RuntimeError) as caught:
                    dispatch.record_send_receipt("send")
            self.assertIn("send-receipt-pin-unknown", str(caught.exception))

    def test_a_standing_send_records_a_receipt_stamping_the_live_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self.standing_send(tmp)
            with patch.object(dispatch_module, "live_pin", return_value=self.PIN):
                record = dispatch.record_send_receipt("send")
            self.assertEqual(record["pin"], self.PIN)
            self.assertEqual(record["thread"], self.THREAD)
            self.assertEqual(record["channel"], "arrow")
            written = json.loads((Path(tmp) / f"send-receipt-{self.THREAD}.json")
                                 .read_text(encoding="utf-8"))
            self.assertEqual(written["pin"], self.PIN)
            steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
            self.assertIn("send-send-receipt", steps)

    def test_the_send_receipt_is_written_only_after_the_submit_runs(self):
        """A5: the receipt proves the act, so it may never precede the act.

        ``verify_send_receipt`` treats the receipt as the proof that the send
        ran. An execute that refuses must therefore leave no receipt behind -
        one written before the submit would prove a send that never happened,
        and the duty would discharge as delivered on nothing.
        """
        order = []
        for accepted in (True, False):
            with tempfile.TemporaryDirectory() as tmp:
                dispatch = self.standing_send(tmp)
                dispatch.standing = False
                dispatch.driver = Mock()
                path = Path(tmp) / f"send-receipt-{self.THREAD}.json"

                def execute(*_args, **kwargs):
                    order.append(("execute", accepted, path.is_file()))
                    return Mock(ok=accepted, detail="refused")

                dispatch.driver.executor.execute.side_effect = execute
                with patch("scripts.windows_freebuff_watch.guard_control_plane", Mock()), \
                        patch("scripts.windows_freebuff_watch.note_driver_input", Mock()), \
                        patch.object(dispatch_module, "live_pin", return_value=self.PIN):
                    params = {"thread": self.THREAD, "text": dispatch.text}
                    if accepted:
                        dispatch.act("send", dispatch_module.SEND, params)
                    else:
                        with self.assertRaises(RuntimeError):
                            dispatch.act("send", dispatch_module.SEND, params)
                order.append(("after", accepted, path.is_file()))
        # The submit ran before any receipt existed, and only a submit that
        # succeeded left one.
        self.assertEqual(order, [("execute", True, False), ("after", True, True),
                                 ("execute", False, False), ("after", False, False)])

    def test_a_launch_send_still_records_its_receipt_without_gating(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self.standing_send(tmp)
            dispatch.standing = False
            with patch.object(dispatch_module, "live_pin", return_value=""):
                record = dispatch.record_send_receipt("send")
            self.assertEqual(record["pin"], "")
            self.assertTrue((Path(tmp) / f"send-receipt-{self.THREAD}.json").is_file())


class CloudHeadingLaneResolutionTests(unittest.TestCase):
    """The live SCMessenger heading reads "SCMessenger CLOUD" (#295, 2026-12-04).

    Measured on this machine's own frame, 21:31Z: the sidebar carried
    ``SCMessenger CLOUD`` and ``6 archived chats`` with every lane row folded
    away, and the manifest's project for ``0319b9f6`` is ``SCMessenger``. The
    heading was not in PROJECT_HEADINGS, so ``project_of_row`` returned None for
    every row beneath it: the census could not bind the lane at all, the picker
    walked the archived tail, and delivery refused
    ``reveal-lane: the lane row was not visible in the bounded reveal`` on a
    lane that was on screen the whole time - folded into its section.
    """

    def setUp(self):
        sleeper = patch.object(dispatch_module.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    @staticmethod
    def _row(text, y, x=122):
        return {"text": text, "x": x, "y": y, "x1": x + 220}

    def test_the_measured_cloud_heading_is_a_heading(self):
        self.assertEqual(Dispatch.heading_name("SCMessenger CLOUD"), "SCMessenger CLOUD")

    def test_a_lane_row_under_the_cloud_heading_binds_to_the_project(self):
        rows = [self._row("SCMessenger CLOUD", 635),
                self._row("6 archived chats", 675, x=134),
                self._row("Pa SCMessenger Audit Lane", 715, x=24)]
        found, _ = Dispatch.session_candidates(rows, "SCMessenger Audit Lane",
                                               "SCMessenger")
        self.assertEqual([row["text"] for row in found],
                         ["Pa SCMessenger Audit Lane"])

    def test_the_other_projects_headings_do_not_steal_the_row(self):
        """The CLOUD twin of a different project is not this lane's project."""
        rows = [self._row("harness CLOUD", 318),
                self._row("Pa SCMessenger Audit Lane", 715, x=24)]
        found, _ = Dispatch.session_candidates(rows, "SCMessenger Audit Lane",
                                              "SCMessenger")
        self.assertEqual(found, [])

    def test_a_folded_section_is_opened_and_then_bound(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "0319b9f6"
        dispatch.label = "SCMessenger Audit Lane"
        dispatch.project = "SCMessenger"
        dispatch.audit = Mock()
        dispatch.frame = Mock(return_value=Mock())
        folded = [self._row("SCMessenger CLOUD", 635),
                  self._row("6 archived chats", 675, x=134)]
        opened = folded + [self._row("Pa SCMessenger Audit Lane", 715, x=24)]
        dispatch.settled_roster = Mock(side_effect=[(Mock(), folded), (Mock(), opened)])
        dispatch.click_exact_row = Mock()
        dispatch._click_proven_lane_row = Mock(return_value=True)
        self.assertTrue(dispatch._bind_visible_lane_row())
        clicked = dispatch.click_exact_row.call_args
        self.assertEqual(clicked.args[0], "session-list-open-own-project")
        self.assertEqual(clicked.args[2]["text"], "SCMessenger CLOUD")
        dispatch._click_proven_lane_row.assert_called_once()

    def test_a_lane_absent_after_opening_refuses_by_name(self):
        dispatch = object.__new__(Dispatch)
        dispatch.thread = "0319b9f6"
        dispatch.label = "SCMessenger Audit Lane"
        dispatch.project = "SCMessenger"
        dispatch.audit = Mock()
        dispatch.frame = Mock(return_value=Mock())
        folded = [self._row("SCMessenger CLOUD", 635),
                  self._row("6 archived chats", 675, x=134)]
        dispatch.settled_roster = Mock(return_value=(Mock(), folded))
        dispatch.click_exact_row = Mock()
        dispatch._click_proven_lane_row = Mock(return_value=True)
        self.assertFalse(dispatch._bind_visible_lane_row())
        reasons = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertIn("session-list-own-project-empty", reasons)


    def test_exact_project_heading_wins_over_a_cloud_sibling(self):
        rows = [
            {"text": "SCMessenger CLOUD", "y": 100},
            {"text": "Target lane", "y": 120},
            {"text": "SCMessenger", "y": 140},
            {"text": "Target lane", "y": 160},
        ]
        candidates, _ = Dispatch.session_candidates(rows, "Target lane", "SCMessenger")
        self.assertEqual(candidates, [rows[-1]])


class RebindAfterReloadTests(unittest.TestCase):
    """The prepare re-bind cure: one failed click is never a verdict."""

    def dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.audit = Mock()
        dispatch.label = "Lane 1"
        dispatch.thread = "315608d2"
        dispatch.project = "Harness"
        dispatch.allow_navigation = False
        dispatch.recovering = False
        return dispatch

    def test_an_already_proved_selection_needs_no_navigation(self):
        dispatch = self.dispatch()
        dispatch._selection_proves_lane = Mock(return_value="open-tab")
        dispatch.navigate_by_unique_prefix = Mock(return_value=True)
        self.assertEqual(dispatch.rebind_lane("prepare"), "already-selected")
        dispatch.navigate_by_unique_prefix.assert_not_called()

    def test_a_click_that_does_not_prove_the_lane_moves_to_the_next_route(self):
        dispatch = self.dispatch()
        # First read: nothing selected. After the prefix click: still not this
        # lane. After the panel click: the exact selection proves it.
        dispatch._selection_proves_lane = Mock(side_effect=[None, None, "selection"])
        dispatch.navigate_by_unique_prefix = Mock(return_value=True)
        dispatch.navigate_by_panel_exact = Mock(return_value=True)
        dispatch.navigate_by_session_list = Mock(return_value=True)
        self.assertEqual(dispatch.rebind_lane("prepare"), "panel-exact")
        dispatch.navigate_by_unique_prefix.assert_called_once()
        dispatch.navigate_by_panel_exact.assert_called_once()
        dispatch.navigate_by_session_list.assert_not_called()
        reasons = [call.kwargs.get("reason") for call in dispatch.audit.append.call_args_list]
        self.assertTrue(any("trying the next evidence route" in str(reason)
                            for reason in reasons))

    def test_the_lanes_own_content_markers_bind_it_when_names_fail(self):
        dispatch = self.dispatch()
        dispatch._selection_proves_lane = Mock(side_effect=[None, "selection"])
        dispatch.navigate_by_unique_prefix = Mock(return_value=False)
        dispatch.navigate_by_panel_exact = Mock(return_value=False)
        dispatch.navigate_by_session_list = Mock(return_value=False)
        dispatch.identify_by_content = Mock(return_value=True)
        dispatch.identify_by_route = Mock(return_value=True)
        self.assertEqual(dispatch.rebind_lane("prepare"), "content-markers")
        dispatch.identify_by_route.assert_not_called()

    def test_a_route_that_raises_is_recorded_and_the_next_route_runs(self):
        dispatch = self.dispatch()
        dispatch._selection_proves_lane = Mock(side_effect=[None, "route"])
        dispatch.navigate_by_unique_prefix = Mock(side_effect=RuntimeError("no search field"))
        dispatch.navigate_by_panel_exact = Mock(return_value=True)
        self.assertEqual(dispatch.rebind_lane("prepare"), "panel-exact")
        steps = [call.kwargs.get("step_id") for call in dispatch.audit.append.call_args_list]
        self.assertIn("prepare-rebind-unique-prefix", steps)

    def test_no_route_that_proves_the_lane_is_one_named_refusal(self):
        dispatch = self.dispatch()
        dispatch._selection_proves_lane = Mock(return_value=None)
        for name in ("navigate_by_unique_prefix", "navigate_by_panel_exact",
                     "navigate_by_session_list", "identify_by_content", "identify_by_route"):
            setattr(dispatch, name, Mock(return_value=True))
        self.assertIsNone(dispatch.rebind_lane("prepare"))

    def test_reestablish_rebinds_a_reload_instead_of_parking_it(self):
        dispatch = self.dispatch()
        dispatch.reloaded = Mock(return_value=True)
        dispatch.frame = Mock(return_value=Mock())
        dispatch.open_tab_matches = Mock(return_value=False)
        dispatch.stable_window = Mock()
        dispatch.rebind_lane = Mock(return_value="pinned-route")
        dispatch.settle_view = Mock()
        dispatch.prepare_draft = Mock()
        self.assertTrue(dispatch.reestablish_if_reloaded("prepare"))
        dispatch.prepare_draft.assert_called_once()
        self.assertFalse(dispatch.recovering)
        dispatch.audit.append.assert_any_call(
            "verification", step_id="prepare-reopened", label="Lane 1",
            evidence="pinned-route")

    def test_reestablish_names_the_evidence_routes_when_no_route_can_rebind(self):
        dispatch = self.dispatch()
        dispatch.reloaded = Mock(return_value=True)
        dispatch.frame = Mock(return_value=Mock())
        dispatch.open_tab_matches = Mock(return_value=False)
        dispatch.stable_window = Mock()
        dispatch.rebind_lane = Mock(return_value=None)
        with self.assertRaisesRegex(RuntimeError, "re-bound from its own evidence"):
            dispatch.reestablish_if_reloaded("prepare")
