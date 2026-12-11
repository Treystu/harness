"""The launch duty is readable above its DISPATCH ID, and refusals name the real rule.

Measured 2026-11-30 (#844 c.7264806878): oversight's continuity fallback R2 led
with "DISPATCH BANNER: LAUNCH FRESH SESSION - Lane 1" and put the ID on line 2.
``LAUNCH_DUTY_BANNER`` was applied with ``.match()``, so it never saw the ID, and
``refusal_reason`` — which only ever tested the restart grammar — reported
"no-instruction" for a body that carried an INSTRUCTION line and failed on the
designation rule.
"""
import unittest
from datetime import datetime, timezone

from scripts import windows_freebuff_watch as watch

NOW = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)
FILED = "2026-11-30T00:30:00Z"


def comment(body, cid=990001):
    return {"id": cid, "body": body, "user": {"id": watch.OWNER_ID}, "created_at": FILED}


BANNER_THEN_ID = """DISPATCH BANNER: LAUNCH FRESH SESSION - Lane 1 (continuity fallback)
DISPATCH ID: LAUNCH-FRESH-LANE1-TEST
INSTRUCTION: deliver to Lane 1 (lane-1.md), verbatim and in full, the text in the fenced block below:
```
STEERING-FRESH-LANE1
continue the mission
```
"""

R2_SHAPE = """DISPATCH BANNER: LAUNCH FRESH SESSION - Lane 1 (continuity fallback, second filing)
DISPATCH ID: LAUNCH-FRESH-LANE1-2026-11-29-R2
REVOCATION: oversight revokes this dispatch by naming this ID.
INSTRUCTION: launch a fresh Lane 1 session and deliver to it, verbatim and in full, the text in the fenced block designated STEERING-FRESH-LANE1 below; no other block is executable.
```
STEERING-FRESH-LANE1
continue the mission
```
"""


class LaunchDutyAnchorTests(unittest.TestCase):
    def test_an_id_below_the_banner_line_is_a_duty(self):
        parsed = watch.launch_duty(comment(BANNER_THEN_ID), now=NOW)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "launch-duty")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["dispatch_id"], "LAUNCH-FRESH-LANE1-TEST")
        self.assertIn("continue the mission", parsed["text"])

    def test_a_title_above_the_id_does_not_hide_the_duty(self):
        body = "## Continuity fallback\n" + BANNER_THEN_ID.split("\n", 1)[1]
        parsed = watch.launch_duty(comment(body), now=NOW)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["dispatch_id"], "LAUNCH-FRESH-LANE1-TEST")

    def test_an_inline_quote_is_a_designation(self):
        body = """DISPATCH ID: LAUNCH-INLINE-1
INSTRUCTION: deliver to Lane 1 (lane-1.md), verbatim: "run the cold start drill"
"""
        parsed = watch.launch_duty(comment(body), now=NOW)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["text"], "run the cold start drill")

    def test_the_id_is_read_from_any_line(self):
        self.assertEqual(watch._dispatch_id(BANNER_THEN_ID), "LAUNCH-FRESH-LANE1-TEST")
        self.assertEqual(watch._dispatch_id("no id here"), "")


class RefusalCauseTests(unittest.TestCase):
    def test_the_exact_refused_filing_parses_once_the_anchor_is_widened(self):
        # R2 verbatim. Its INSTRUCTION line already designated its block: the
        # bare "fenced block" alternative in BLOCK_DESIGNATION matches. The only
        # defect was that the banner was applied with .match(), so this is the
        # regression test for the refusal itself.
        parsed = watch.launch_duty(comment(R2_SHAPE), now=NOW)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["dispatch_id"], "LAUNCH-FRESH-LANE1-2026-11-29-R2")
        self.assertIn("continue the mission", parsed["text"])

    def test_a_designation_defect_is_not_reported_as_no_instruction(self):
        # An instruction line that neither ends with ":" nor names a block
        # designates nothing; the cause must be the designation rule.
        body = """DISPATCH ID: LAUNCH-NO-DESIGNATION
INSTRUCTION: deliver to Lane 1 (lane-1.md) whatever the lane needs next.
"""
        self.assertIsNone(watch.launch_duty(comment(body), now=NOW))
        self.assertEqual(watch.refusal_reason(comment(body), now=NOW), "no-designation")

    def test_a_duty_without_an_instruction_line_is_named_no_instruction(self):
        body = """DISPATCH ID: LAUNCH-NO-INSTRUCTION
```
STEERING
text
```
"""
        self.assertEqual(watch.refusal_reason(comment(body), now=NOW), "no-instruction")

    def test_a_discussion_comment_is_still_a_banner_refusal(self):
        body = "Just a note about the lane and what it owes next."
        self.assertIsNone(watch.parse_dynamic_dispatch(comment(body), now=NOW))
        self.assertEqual(watch.refusal_reason(comment(body), now=NOW),
                         "banner-names-no-restart")

    def test_a_claimable_duty_is_never_called_a_refusal(self):
        self.assertEqual(watch.refusal_reason(comment(BANNER_THEN_ID), now=NOW),
                         "unclassified")


if __name__ == "__main__":
    unittest.main()
