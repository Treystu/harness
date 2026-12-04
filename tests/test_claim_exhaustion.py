"""An exhausted duty stops being claimable; a healthy one is claimed normally.

Measured 2026-12-03 on the pinned driver. The starvation evidence is the claim
record and the attempts it left behind:

* ``~/.harness/driver-watch/state/claim/dyn-7266893401-315608d2.json`` -
  ``state: released``, ``attempts: 38``, ``dispatch: 7266893401``,
  ``expires_at: 2026-12-03T19:33:50Z``.
* attempt dirs ``.../attempts/dyn-7266893401-315608d2-2026-12-03T190906Z``,
  ``T191210Z``, ``T191513Z``, ``T191857Z`` - four more runs of the same retired
  duty, none of the fresh ``LAUNCH-CANARY-2026-12-03-SCMA``.

The store already carried the designed lifecycle (``MAX_ATTEMPTS = 5``,
``failed_attempt`` -> backoff -> terminal hold at the cap, ``retry_ready``), but
neither ``failed_attempt`` nor ``retry_ready`` had a live caller: every park
discharged as ``failed`` and the gate only *released* the lease, so the counter
never reached the cap and the duty was re-claimed on every tick (38 claims of a
5-attempt cap) while the duty behind it starved.

These tests pin the wire-up: a failed park counts, the cap holds the duty
terminally, an exhausted duty is refused by name, and a duty that is not
exhausted still claims and delivers exactly as before.
"""
import tempfile
import unittest
from pathlib import Path

from scripts import driver_state_store as state_store
from scripts import windows_freebuff_watch as watch

ITEM = "dyn-7266893401-315608d2"
DISPATCH = 7266893401
THREAD = "315608d2"
SHA = "a" * 40


def _store(root):
    return state_store.Store(root=root, sha=SHA)


class StarvationEvidenceTests(unittest.TestCase):
    """The real record, then the park that used to restart the loop."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)
        self.store = _store(self.root)
        # The measured record, verbatim in the fields this policy reads.
        self.store.write(state_store.KIND_CLAIM, ITEM, {
            "dispatch": DISPATCH,
            "thread": THREAD,
            "state": "released",
            "claimed_at": "2026-12-03T19:18:50Z",
            "expires_at": "2026-12-03T19:33:50Z",
            "attempts": 38,
        })

    def test_the_measured_record_is_thirty_eight_attempts_released(self):
        record = self.store.read(state_store.KIND_CLAIM, ITEM)
        self.assertEqual(record["attempts"], 38)
        self.assertEqual(record["state"], "released")
        self.assertIsNone(self.store.held(ITEM),
                          "the observed record carries no terminal hold")

    def test_the_next_failed_park_spends_the_cap(self):
        outcome = watch.store_outcome(
            self.store, ITEM, "failed", cid=DISPATCH, thread=THREAD,
            detail="parked: deliver: BLOCKED: prepare: the app reloaded")
        self.assertTrue(outcome["terminal"])
        self.assertEqual(outcome["attempts"], 39)
        hold = self.store.held(ITEM)
        self.assertIsNotNone(hold, "the cap must leave a terminal hold")
        self.assertEqual(hold["cap"], state_store.MAX_ATTEMPTS)
        self.assertEqual(hold["state"], "held")
        self.assertEqual(self.store.read(state_store.KIND_CLAIM, ITEM)["state"],
                         "released")
        self.assertFalse(self.store.retry_ready(ITEM))

    def test_an_exhausted_duty_is_refused_by_name(self):
        watch.store_outcome(self.store, ITEM, "failed", cid=DISPATCH, thread=THREAD,
                            detail="parked: deliver: BLOCKED")
        ok, reason, _first, store = watch.store_claim(ITEM, DISPATCH, THREAD,
                                                      store=self.store)
        self.assertFalse(ok)
        self.assertIn("terminal HELD", reason)
        self.assertIn("39/5", reason)
        self.assertIs(store, self.store)
        # The refusal is the hold's own record, not a local de-dupe file:
        # `_store_refusal` returns False wherever LOCALAPPDATA is absent, so a
        # test that asserted its "first" flag would redden every hermetic leg.
        self.assertEqual(self.store.held(ITEM)["attempts"], 39)

    def test_a_repeat_park_on_a_live_cause_is_one_hold_not_many(self):
        watch.store_outcome(self.store, ITEM, "failed", cid=DISPATCH, thread=THREAD,
                            detail="parked: deliver: BLOCKED")
        watch.store_outcome(self.store, ITEM, "failed", cid=DISPATCH, thread=THREAD,
                            detail="parked: deliver: BLOCKED")
        hold = self.store.held(ITEM)
        self.assertEqual(int(hold.get("observed") or 1), 2)
        self.assertGreaterEqual(int(hold["attempts"]), state_store.MAX_ATTEMPTS)


class HealthyDutyTests(unittest.TestCase):
    """Not exhausted means claimable and deliverable, exactly as before."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)
        self.store = _store(self.root)

    def test_a_fresh_duty_is_claimed(self):
        ok, reason, first, lease = watch.store_claim(ITEM, DISPATCH, THREAD,
                                                     store=self.store)
        self.assertTrue(ok, reason)
        self.assertFalse(first)
        record = self.store.read(state_store.KIND_CLAIM, ITEM)
        self.assertEqual(record["attempts"], 1)
        self.assertEqual(record["state"], "claimed")

    def test_a_delivered_duty_releases_and_can_be_claimed_again(self):
        ok, _, _, lease = watch.store_claim(ITEM, DISPATCH, THREAD, store=self.store)
        self.assertTrue(ok)
        watch.store_outcome(lease, ITEM, "delivered", cid=DISPATCH, thread=THREAD,
                            detail="verified running")
        self.assertIsNone(self.store.held(ITEM))
        again, reason, _, _ = watch.store_claim(ITEM, DISPATCH, THREAD,
                                                store=self.store)
        self.assertTrue(again, reason)

    def test_a_deferred_lease_is_released_without_a_hold(self):
        ok, _, _, lease = watch.store_claim(ITEM, DISPATCH, THREAD, store=self.store)
        self.assertTrue(ok)
        watch.store_outcome(lease, ITEM, "deferred", cid=DISPATCH, thread=THREAD,
                            detail="desktop busy: lease released, no input sent")
        self.assertIsNone(self.store.held(ITEM))
        self.assertTrue(self.store.retry_ready(ITEM))

    def test_one_failed_attempt_backs_off_but_is_not_held(self):
        ok, _, _, lease = watch.store_claim(ITEM, DISPATCH, THREAD, store=self.store)
        self.assertTrue(ok)
        outcome = watch.store_outcome(lease, ITEM, "failed", cid=DISPATCH,
                                      thread=THREAD, detail="parked after claim")
        self.assertFalse(outcome["terminal"])
        self.assertIsNone(self.store.held(ITEM))
        self.assertIn("next_attempt_at", outcome)
        self.assertFalse(self.store.retry_ready(ITEM),
                         "the backoff must gate the next claim")
        ok, reason, _, _ = watch.store_claim(ITEM, DISPATCH, THREAD, store=self.store)
        self.assertFalse(ok)
        self.assertIn("backoff", reason)

    def test_the_store_still_delivers_a_duty_it_has_never_seen(self):
        """The canary duty's shape: no record at all means claimable."""
        canary = "dyn-7388911906-2ae32937"
        self.assertTrue(self.store.retry_ready(canary))
        ok, reason, _, _ = watch.store_claim(canary, 7388911906, "2ae32937",
                                             store=self.store)
        self.assertTrue(ok, reason)


class FingerprintTests(unittest.TestCase):
    def test_one_cause_is_one_fingerprint(self):
        self.assertEqual(watch.store_cause_fingerprint("parked: BLOCKED"),
                         watch.store_cause_fingerprint("parked: BLOCKED"))
        self.assertNotEqual(watch.store_cause_fingerprint("parked: BLOCKED"),
                            watch.store_cause_fingerprint("parked: other"))
        self.assertEqual(len(watch.store_cause_fingerprint("x")), 16)


if __name__ == "__main__":
    unittest.main()
