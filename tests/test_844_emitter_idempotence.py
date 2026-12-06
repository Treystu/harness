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


KEYED_V1 = "harness-event: disp-1|result|pass\nverdict body filed at 12:00"
KEYED_V1_RERENDER = "harness-event: disp-1|result|pass\nverdict body filed at 12:05"
KEYED_V2 = "harness-event: disp-1|result|fail\nverdict body filed at 12:10"


class AmendedDesignTests(unittest.TestCase):
    """The ruling c.7450326897 amendments: semantic keying, search-back,
    supersedes, and the reduced single-emitter role."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ,
                               {"HARNESS_DRIVER_WATCH_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(watch.set_event_searcher, None)
        self.posts = []

    def _post(self, message):
        self.posts.append(message)
        return {"id": 100 + len(self.posts)}

    def _issue(self, message):
        with patch.object(watch, "post_queue_comment", self._post), \
                patch.object(watch, "_clear_comments_etag", lambda: None):
            return watch.issue_comment(message)

    def test_semantic_key_suppresses_a_rerendered_same_verdict(self):
        self.assertEqual(self._issue(KEYED_V1), {"id": 101})
        self.assertTrue(self._issue(KEYED_V1_RERENDER)["suppressed"])
        self.assertTrue(self._issue(KEYED_V1)["suppressed"])
        self.assertEqual(len(self.posts), 1)

    def test_changed_verdict_files_once_as_an_explicit_supersede(self):
        self._issue(KEYED_V1)
        self._issue(KEYED_V2)
        self.assertEqual(len(self.posts), 2)
        self.assertIn("supersedes: 101", self.posts[1])
        latest = watch._latest_claim("disp-1|result")
        self.assertEqual(latest["state"], "emitted")
        self.assertEqual(latest["supersedes"], 101)
        self.assertEqual(latest["comment_id"], 102)
        # and the corrected verdict is now the terminal one
        self.assertTrue(self._issue(KEYED_V2)["suppressed"])
        self.assertEqual(len(self.posts), 2)

    def test_crash_recovery_completes_the_row_by_search_back(self):
        # claim taken, post landed, mark lost (the crash window)
        self.assertIsNone(watch.claim_filing(KEYED_V1, now=T0))
        later = T0 + timedelta(seconds=watch.CLAIM_LEASE_SECONDS + 60)
        watch.set_event_searcher(lambda key, since: 4242)
        record = watch.claim_filing(KEYED_V1, now=later)
        self.assertIsNotNone(record)
        self.assertEqual(record["state"], "emitted")
        self.assertEqual(record["comment_id"], 4242)
        # and the emission path now suppresses without posting
        self.assertTrue(self._issue(KEYED_V1)["suppressed"])
        self.assertEqual(self.posts, [])

    def test_search_back_miss_retakes_the_claim_and_posts(self):
        self.assertIsNone(watch.claim_filing(KEYED_V1, now=T0))
        later = T0 + timedelta(seconds=watch.CLAIM_LEASE_SECONDS + 60)
        watch.set_event_searcher(lambda key, since: None)
        self.assertIsNone(watch.claim_filing(KEYED_V1, now=later))

    def test_emitter_role_refuses_a_second_live_owner(self):
        self.assertTrue(watch.claim_emitter_role("watch-a", now=T0))
        self.assertFalse(watch.claim_emitter_role("watch-b", now=T0))
        self.assertTrue(watch.claim_emitter_role("watch-a", now=T0))
        after = T0 + timedelta(seconds=watch.EMITTER_ROLE_LEASE_SECONDS + 1)
        self.assertTrue(watch.claim_emitter_role("watch-b", now=after))

    def test_issue_comment_files_nothing_while_another_emitter_holds(self):
        watch.claim_emitter_role("watch-a")  # fresh at wall-clock now
        with patch.object(watch, "EMITTER_OWNER", "watch-b"):
            result = self._issue("some filing")
        self.assertTrue(result["suppressed"])
        self.assertEqual(result["reason"], "not-emitter")
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
