"""GAP 2 (#995): the watch's emission path is idempotent.

The #844 census counted 57 exact-duplicate groups (229 of 723 comments
post-2026-12-03): the R6 suppression was a one-hour window over a capped
ledger tail, so an identical filing re-emitted an hour later, after its
record scrolled out, or from a restarted watch. The cure is a claim
ledger with insert-if-absent: a filing holding a terminal record returns
that record and emits NOTHING, at any age.
"""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from scripts import windows_freebuff_watch as watch

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


class ClaimLedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ,
                               {"HARNESS_DRIVER_WATCH_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_first_claim_inserts_and_returns_none(self):
        self.assertIsNone(watch.claim_filing("state A", now=T0))
        records = watch._claim_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["state"], "claimed")

    def test_terminal_record_returns_and_blocks_at_any_age(self):
        watch.claim_filing("state A", now=T0)
        watch.mark_filing_emitted("state A", now=T0)
        later = T0 + timedelta(days=7)
        record = watch.claim_filing("state A", now=later)
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "emitted")

    def test_live_claim_blocks_a_second_cycle(self):
        watch.claim_filing("state A", now=T0)
        record = watch.claim_filing("state A", now=T0 + timedelta(seconds=30))
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "claimed")

    def test_abandoned_claim_can_be_reclaimed_after_the_lease(self):
        watch.claim_filing("state A", now=T0)
        later = T0 + timedelta(seconds=watch.CLAIM_LEASE_SECONDS + 1)
        self.assertIsNone(watch.claim_filing("state A", now=later))

    def test_distinct_filings_claim_independently(self):
        watch.claim_filing("state A", now=T0)
        watch.mark_filing_emitted("state A", now=T0)
        self.assertIsNone(watch.claim_filing("state B", now=T0))

    def test_issue_comment_posts_once_then_suppresses_forever(self):
        posts = []

        def fake_post(message):
            posts.append(message)
            return {"id": len(posts)}

        with patch.object(watch, "post_queue_comment", fake_post), \
                patch.object(watch, "_clear_comments_etag", lambda: None):
            first = watch.issue_comment("heartbeat body")
            self.assertEqual(first, {"id": 1})
            second = watch.issue_comment("heartbeat body")
            self.assertTrue(second["suppressed"])
            self.assertEqual(second["record"]["state"], "emitted")
            third = watch.issue_comment("heartbeat body")
            self.assertTrue(third["suppressed"])
            other = watch.issue_comment("a different body")
            self.assertEqual(other, {"id": 2})
        self.assertEqual(posts, ["heartbeat body", "a different body"])


if __name__ == "__main__":
    unittest.main()
