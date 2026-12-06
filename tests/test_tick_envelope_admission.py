"""Claim-path performance (c.7412067857): the envelope is a deadline, not a tripwire.

Measured 2026-12-04T12:44:00Z (Vision watch 7093801996 canary filing,
#295 c.7411848949): the tick failed as ``TickEnvelopeExceeded: step=claim-scan-
7280850416 ran 1049s past the 1020s tick envelope``. The scan step did not spend
those seconds. The envelope is checked at the top of the claim loop, so
everything the previous unit's execution spent was charged to the comment after
it, the tick was abandoned, and every duty filed behind that unit waited for a
tick that never reached it.

These tests pin the cure at that cause:

* a unit is admitted only when the envelope can hold its declared phase budget,
  so no admitted unit can overrun the tick it was started in;
* the scan stops cleanly when the envelope is spent, leaving the rest of the
  queue unclaimed for the next tick instead of abandoning it with a failure;
* the refusal names the step that actually spent the time, so a unit's execution
  can never again be reported as a scan fault.
"""
from datetime import datetime, timezone
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from scripts import windows_freebuff_watch as watch


class TickEnvelopeAdmissionTests(unittest.TestCase):
    def setUp(self):
        watch.TICK_STEP_MARKS.clear()
        self.addCleanup(watch.TICK_STEP_MARKS.clear)

    @staticmethod
    def _started(seconds_ago):
        return patch.object(watch, "TICK_STARTED", time.monotonic() - seconds_ago)

    # Every offset in this file derives from watch.TICK_ENVELOPE_SECONDS.
    # The tests were written against the 1020s default and froze its
    # arithmetic (1100 = past it, 1000 = 20s of it left); when d291241
    # raised the shipped default to 1200 the frozen copies silently
    # crossed the thresholds they were priced against -- the names-the-
    # step test stopped raising, and the clean-stop test fell through
    # to the runtime gate. A test that carries its own copy of the
    # constant it prices against fails exactly this way; derive, never
    # copy. (The floor test below already derived; it never broke.)

    def test_a_unit_is_not_admitted_into_an_envelope_it_cannot_fit(self):
        with self._started(watch.TICK_ENVELOPE_SECONDS - 200):
            refusal = watch.tick_admit("claim:dyn-1", 480)
        self.assertIn("tick-envelope", refusal)
        self.assertIn("waits for the next tick", refusal)

    def test_a_unit_that_fits_is_admitted(self):
        with self._started(100):
            self.assertEqual(watch.tick_admit("claim:dyn-1", 480), "")

    def test_the_floor_admits_nothing_below_one_phase(self):
        # 30s left cannot prove a session; admitting it would spend a claim.
        with self._started(watch.TICK_ENVELOPE_SECONDS - 30):
            self.assertTrue(watch.tick_admit("claim:dyn-1", 0))

    def test_the_envelope_names_the_step_that_spent_it(self):
        with self._started(40):
            watch.tick_envelope("claim:first")
        with patch.object(watch, "TICK_STARTED",
                          time.monotonic() - (watch.TICK_ENVELOPE_SECONDS + 80)):
            with self.assertRaises(watch.TickEnvelopeExceeded) as caught:
                watch.tick_envelope("claim-scan-2")
        message = str(caught.exception)
        self.assertIn("claim-scan-2", message)
        self.assertIn("'claim:first'", message)
        self.assertIn("was spent after it", message)

    def test_the_claim_scan_stops_cleanly_when_the_envelope_is_spent(self):
        comment = {"id": 7280850416, "user": {"id": watch.OWNER_ID},
                   "created_at": "2026-12-04T12:20:00Z", "body": "DISPATCH"}
        parsed = {"kind": "restart", "comment_id": 7280850416, "thread": watch.THREAD,
                  "filed_at": "2026-12-04T12:20:00Z", "digest": "0" * 64}
        execute = Mock()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False), \
                patch.object(watch, "TICK_STARTED",
                             time.monotonic() - (watch.TICK_ENVELOPE_SECONDS - 20)), \
                patch.object(watch, "api", return_value=[comment]), \
                patch.object(watch, "parse_dynamic_dispatch", return_value=parsed), \
                patch.object(watch, "claim_order", lambda comments, parsed_by_id, deferred: list(comments)), \
                patch.object(watch, "advance_cursor", Mock()), \
                patch.object(watch, "heartbeat", Mock()) as beat, \
                patch.object(watch, "checkpoint", Mock()), \
                patch.object(watch, "issue_comment", Mock()), \
                patch.object(watch, "execute", execute):
            result = watch.poll_dynamic_dispatches(set(),
                                                   now=datetime(2026, 12, 4, 12, 44, tzinfo=timezone.utc))
        self.assertEqual(result, "deferred")
        execute.assert_not_called()
        self.assertTrue(beat.called)
        self.assertIn("envelope is spent", beat.call_args.args[1])

    def test_a_standing_restart_is_deferred_when_the_envelope_cannot_hold_it(self):
        captured = Mock()
        now = datetime(2026, 12, 5, 23, 30, tzinfo=timezone.utc)
        lane = watch.THREAD
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"LOCALAPPDATA": tmp}, clear=False), \
                patch.object(watch, "TICK_STARTED",
                             time.monotonic() - (watch.TICK_ENVELOPE_SECONDS + 80)), \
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
                patch.object(watch, "checkpoint", Mock()) as checkpoint, \
                patch.object(watch, "issue_comment", lambda *a, **k: {}), \
                patch.object(watch, "heartbeat", Mock()), \
                patch.object(watch, "_monitor_enabled", return_value=False), \
                patch.object(watch, "execute", captured):
            self.assertTrue(watch.poll_lane_liveness_restarts((), now=now))
        captured.assert_not_called()
        records = {call.args[0]: call.args[1] for call in checkpoint.call_args_list}
        self.assertIn("tick-envelope", str(records))


if __name__ == "__main__":
    unittest.main()
