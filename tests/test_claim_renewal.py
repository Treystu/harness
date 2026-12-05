"""A claimed duty is not silently dropped by an expired claim.

Measured 2026-12-03 on the pinned driver, from the claim record itself
``~/.harness/driver-watch/state/claim/dyn-7387170261-2ae32937.json``:

    state: claimed   attempts: 1   dispatch: 7387170261   thread: 2ae32937
    claimed_at: 2026-12-03T20:42:51Z
    expires_at: 2026-12-03T20:57:51Z
    sha: 702a8fd8...

The claim lapsed with no ``attempts/dyn-7387170261-2ae32937-*`` directory, no
receipt and no verdict: the 900 s lease measured the ack and receipt writes in
front of the run instead of the run. ``Store.renew`` extends a live lease from
the moment the run starts, and the launch path renews there.

A lapsed claim is not resurrected: renewal is refused once the TTL has run out,
so the at-most-once claim is never quietly re-issued by a late renewal.
"""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import driver_state_store as state_store
from scripts import windows_freebuff_watch as watch

ITEM = "dyn-7387170261-2ae32937"
DISPATCH = 7387170261
THREAD = "2ae32937"
SHA = "7" * 40
CLAIMED_AT = datetime(2026, 12, 3, 20, 42, 51, tzinfo=timezone.utc)


def _store(root):
    return state_store.Store(root=root, sha=SHA)


class ClaimRenewalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = _store(self.root)

    def claim(self, now=CLAIMED_AT):
        return self.store.claim(ITEM, dispatch=DISPATCH, thread=THREAD, now=now)

    def test_renewal_keeps_a_claim_live_past_the_original_ttl(self):
        self.claim()
        # 800 s of ack and receipt work: still inside the 900 s lease.
        self.store.renew(ITEM, now=CLAIMED_AT + timedelta(seconds=800))
        # The run itself now has its own full window from the renewal.
        self.assertIsNotNone(self.store.claim_live(ITEM, now=CLAIMED_AT + timedelta(seconds=1500)),
                             "a renewed claim serves the whole run it protects")

    def test_without_renewal_the_same_claim_lapses(self):
        self.claim()
        self.assertIsNone(self.store.claim_live(ITEM, now=CLAIMED_AT + timedelta(seconds=1500)),
                          "the measured lapse: 20:42:51Z claimed, 20:57:51Z expired, never run")

    def test_a_lapsed_claim_is_not_resurrected_by_a_late_renewal(self):
        self.claim()
        self.assertIsNone(self.store.renew(ITEM, now=CLAIMED_AT + timedelta(seconds=1500)))
        self.assertIsNone(self.store.claim_live(ITEM, now=CLAIMED_AT + timedelta(seconds=1501)))

    def test_renewal_keeps_the_duty_claimed_by_its_holder(self):
        self.claim()
        self.store.renew(ITEM, now=CLAIMED_AT + timedelta(seconds=800))
        with self.assertRaises(state_store.StateConflict):
            self.store.claim(ITEM, dispatch=DISPATCH, thread=THREAD,
                             now=CLAIMED_AT + timedelta(seconds=1500))

    def test_store_renew_is_a_refusal_shaped_no_op_when_the_store_is_absent(self):
        self.assertIsNone(watch.store_renew(None, ITEM))

    def test_store_renew_extends_the_lease_through_the_watch_helper(self):
        # The helper runs against the live clock, the way the launch path calls it.
        self.store.claim(ITEM, dispatch=DISPATCH, thread=THREAD)
        renewed = watch.store_renew(self.store, ITEM)
        self.assertIsNotNone(renewed)
        self.assertEqual(renewed["state"], "claimed")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
