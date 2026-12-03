"""One tick attempts a duty once; a park is not a re-claim in the same tick.

Measured 2026-12-03 (dyn-7305558847-918dad1a, pin 89424d25): the duty parked,
the park released its claim, and the same tick claimed it again — claims at
19:49:01 and 20:01:33 — then died on its own envelope:

    TickEnvelopeExceeded: step=burn-drain-1 ran 1028s past the 1020s tick envelope

The duty filed after it (the canary) was never reached, tick after tick, while
a lane that could not be found kept consuming the whole window. The at-most-once
rule that the store enforces across ticks now also holds inside one tick.
"""

import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from scripts import windows_freebuff_watch as watch
from scripts import standing_prompts

THREAD = watch.THREAD
DUTY = {
    "kind": "launch-duty", "mode": "custom-text", "comment_id": 7305558847,
    "thread": THREAD, "dispatch_id": "LAUNCH-ITEM2-2026-11-29-LANE1",
    "filed_at": "2026-11-29T20:00:00Z", "text": "status receipt",
    "digest": "0" * 64,
}
ITEM = f"dyn-7305558847-{THREAD}"


def comment(cid=7305558847):
    return {"id": cid, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-29T20:00:00Z",
            "body": "DISPATCH ID: LAUNCH-ITEM2-2026-11-29-LANE1\nINSTRUCTION: deliver.\n"}


class NoReclaimInsideATickTests(unittest.TestCase):
    def _poll(self, attempted, tmp):
        with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
             patch.object(watch, "api", return_value=[comment()]), \
             patch.object(watch, "parse_dynamic_dispatch", return_value=DUTY), \
             patch.object(watch, "guard_approval", Mock()), \
             patch.object(watch, "checkpoint", Mock()), \
             patch.object(watch, "issue_comment", Mock()), \
             patch.object(watch, "require_driver_runtime", Mock()), \
             patch.object(watch, "desktop_idle", Mock(return_value=True)), \
             patch.object(watch, "foreground_blocker", Mock(return_value=None)), \
             patch.object(watch, "lane_prompt",
                          side_effect=standing_prompts.PromptMissing("lane-1", "no prompt", "")), \
             patch.object(watch, "execute", Mock()) as execute:
            ran = watch.poll_dynamic_dispatches(set(), attempted=attempted)
        return ran, execute

    def test_a_duty_already_attempted_this_tick_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran, execute = self._poll({ITEM}, tmp)
        self.assertFalse(ran)
        execute.assert_not_called()

    def test_the_first_attempt_records_the_duty_for_the_rest_of_the_tick(self):
        attempted = set()
        with tempfile.TemporaryDirectory() as tmp:
            ran, execute = self._poll(attempted, tmp)
        self.assertTrue(ran)
        self.assertIn(ITEM, attempted)
        execute.assert_not_called()

    def test_without_the_tick_set_the_behaviour_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran, _execute = self._poll(None, tmp)
        self.assertTrue(ran)

    def test_the_burn_loop_keeps_one_set_for_the_whole_tick(self):
        """The set is a local of the tick, created before the drain loop."""
        self.assertIn("attempted", watch.run_burn.__code__.co_varnames)


if __name__ == "__main__":
    unittest.main()
