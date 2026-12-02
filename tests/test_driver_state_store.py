"""C1 store: typed records, SHA stamping, lease claims, terminal holds, backoff."""
import json
import os
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import driver_state_store as store

SHA = "0ecaecc52901aa67ebe3ee5ca98f0ee419074f5d"
NOW = datetime(2026, 11, 30, 1, 0, 0, tzinfo=timezone.utc)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(store.STAMP_ENV, None)
        self.root = Path(self._tmp.name) / "state"
        self.store = store.Store(root=self.root, sha=SHA)


class StampTests(StoreCase):
    def test_every_record_carries_the_deployed_sha(self):
        record = self.store.write(store.KIND_DISPATCH, "dyn-1", {
            "dispatch": 1, "lane": "lane-1", "text_sha256": "a" * 64, "state": "armed"})
        self.assertEqual(record["sha"], SHA)
        self.assertEqual(self.store.read(store.KIND_DISPATCH, "dyn-1")["sha"], SHA)

    def test_an_unresolvable_pin_refuses_the_write(self):
        bare = store.Store(root=self.root)
        status = self.root.parent / "status.json"
        with self.assertRaises(store.StateStampMissing):
            bare.write(store.KIND_DISPATCH, "dyn-1", {
                "dispatch": 1, "lane": "lane-1", "text_sha256": "a" * 64, "state": "armed"})
        self.assertFalse((self.root / "dispatch" / "dyn-1.json").exists())
        status.write_text(json.dumps({"head_sha": "not-a-sha"}), encoding="utf-8")
        with self.assertRaises(store.StateStampMissing):
            bare.write(store.KIND_DISPATCH, "dyn-1", {
                "dispatch": 1, "lane": "lane-1", "text_sha256": "a" * 64, "state": "armed"})

    def test_a_torn_status_read_is_retried_before_the_pin_is_called_missing(self):
        # 2026-11-30 03:51:46Z-03:52:12Z on f93b10a2: ten claims in two bursts
        # of five were refused "store-unavailable: the deployed pin could not be
        # stamped" and the burst stopped without a deploy. One re-read
        # separates a torn write from a missing pin.
        (self.root.parent).mkdir(parents=True, exist_ok=True)
        status = self.root.parent / "status.json"
        status.write_text(json.dumps({"head_sha": SHA}), encoding="utf-8")
        real_read = Path.read_text
        calls = {"n": 0}

        def torn_then_whole(path, *args, **kwargs):
            if path == status and calls["n"] == 0:
                calls["n"] += 1
                return '{"head_sha": "0ecaecc5'
            return real_read(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", torn_then_whole):
            self.assertEqual(store.Store(root=self.root).sha, SHA)
        self.assertEqual(calls["n"], 1)

    def test_the_watch_status_is_the_pin_when_no_sha_is_given(self):
        (self.root.parent).mkdir(parents=True, exist_ok=True)
        (self.root.parent / "status.json").write_text(
            json.dumps({"head_sha": SHA}), encoding="utf-8")
        self.assertEqual(store.Store(root=self.root).sha, SHA)

    def test_an_invalid_record_is_refused_before_it_touches_disk(self):
        with self.assertRaises(store.StateRecordInvalid):
            self.store.write(store.KIND_CLAIM, "dyn-1", {"state": "claimed"})
        with self.assertRaises(store.StateRecordInvalid):
            self.store.write(store.KIND_CLAIM, "../escape", {"state": "claimed"})
        with self.assertRaises(store.StateRecordInvalid):
            self.store.write("bogus", "dyn-1", {"state": "x"})


class ClaimTests(StoreCase):
    def test_a_live_claim_conflicts_and_an_expired_one_is_reclaimable(self):
        first = self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW)
        self.assertEqual(first["sha"], SHA)
        self.assertEqual(first["attempts"], 1)
        with self.assertRaises(store.StateConflict):
            self.store.claim("dyn-1", dispatch=1, thread="315608d2",
                             now=NOW + timedelta(minutes=5))
        later = NOW + timedelta(minutes=20)
        second = self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=later)
        self.assertEqual(second["attempts"], 2)

    def test_claim_live_answers_by_the_lease_not_by_file_presence(self):
        self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW, ttl=60)
        self.assertIsNotNone(self.store.claim_live("dyn-1", now=NOW + timedelta(seconds=30)))
        self.assertIsNone(self.store.claim_live("dyn-1", now=NOW + timedelta(seconds=61)))

    def test_release_ends_the_lease(self):
        self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW)
        self.assertEqual(self.store.release("dyn-1")["state"], "released")
        self.assertIsNone(self.store.claim_live("dyn-1", now=NOW))
        self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW)


class HoldTests(StoreCase):
    def test_a_hold_is_terminal_and_the_same_cause_files_once(self):
        record, first = self.store.hold("dyn-1", "mid-turn", fingerprint="lane-busy")
        self.assertTrue(first)
        again, first_again = self.store.hold("dyn-1", "mid-turn", fingerprint="lane-busy")
        self.assertFalse(first_again)
        self.assertEqual(again["observed"], 2)
        self.assertEqual(record["state"], "held")
        self.assertFalse(self.store.retry_ready("dyn-1"))
        self.store.release_hold("dyn-1")
        self.assertTrue(self.store.retry_ready("dyn-1"))

    def test_a_new_cause_is_a_new_hold(self):
        self.store.hold("dyn-1", "mid-turn", fingerprint="lane-busy")
        record, first = self.store.hold("dyn-1", "control unreadable", fingerprint="ui-unreadable")
        self.assertTrue(first)
        self.assertEqual(record["fingerprint"], "ui-unreadable")

    def test_backoff_grows_to_the_cap(self):
        self.assertEqual(store.backoff_seconds(0), 0)
        self.assertEqual(store.backoff_seconds(1), store.BACKOFF_BASE_SECONDS)
        self.assertEqual(store.backoff_seconds(3), store.BACKOFF_BASE_SECONDS * 4)
        self.assertEqual(store.backoff_seconds(99), store.BACKOFF_CAP_SECONDS)

    def test_attempts_back_off_then_hold_at_the_cap(self):
        self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW)
        first = self.store.failed_attempt("dyn-1", "mid-turn", fingerprint="lane-busy",
                                          cap=3, now=NOW)
        self.assertFalse(first["terminal"])
        self.assertEqual(first["attempts"], 2)
        self.assertEqual(first["next_attempt_at"], "2026-11-30T01:01:00Z")
        self.assertFalse(self.store.retry_ready("dyn-1", now=NOW + timedelta(seconds=30)))
        self.assertTrue(self.store.retry_ready("dyn-1", now=NOW + timedelta(seconds=61)))
        second = self.store.failed_attempt("dyn-1", "mid-turn", fingerprint="lane-busy",
                                           cap=3, now=NOW + timedelta(seconds=61))
        self.assertTrue(second["terminal"])
        self.assertEqual(second["state"], "held")
        self.assertFalse(self.store.retry_ready("dyn-1", now=NOW + timedelta(hours=2)))


class MirrorTests(StoreCase):
    def test_receipts_are_typed_and_queue_for_the_mirror(self):
        receipt = self.store.receipt("dyn-1", "delivered", dispatch=1, thread="315608d2")
        self.assertEqual(receipt["state"], "delivered")
        self.assertEqual([row["item"] for row in self.store.pending_mirror()], ["dyn-1"])
        self.store.mark_mirrored(store.KIND_RECEIPT, "dyn-1", comment_id=123)
        self.assertEqual(self.store.pending_mirror(), [])
        with self.assertRaises(store.StateRecordInvalid):
            self.store.receipt("dyn-2", "probably")

    def test_summary_reads_the_same_records_the_ticks_write(self):
        self.store.claim("dyn-1", dispatch=1, thread="315608d2", now=NOW)
        self.store.hold("dyn-2", "mid-turn", fingerprint="lane-busy")
        summary = self.store.summary()
        self.assertEqual(summary["claim"], 1)
        self.assertEqual(summary["hold"], 1)
        self.assertEqual(summary["sha"], SHA)


if __name__ == "__main__":
    unittest.main()


class ClaimGateTests(StoreCase):
    """R3 (#295 c.7267829759): the store is the one claim authority.

    Before this gate no live path imported the store, so a duty filed
    terminally could be claimed again by the next tick and two channels could
    take the same duty at once.
    """

    ITEM = "dyn-7263199512-315608d2"

    def gate(self):
        return store.ClaimGate(self.store)

    def test_a_terminal_hold_blocks_the_claim(self):
        self.gate().hold(self.ITEM, "lane is still in a turn",
                         fingerprint="ui-unreadable:lane-in-turn",
                         dispatch=7263199512, thread="315608d2")
        with self.assertRaises(store.ClaimRefused) as caught:
            self.gate().acquire(self.ITEM, dispatch=7263199512, thread="315608d2")
        self.assertIn("terminal HELD", str(caught.exception))
        self.assertIsNone(self.store.read(store.KIND_CLAIM, self.ITEM))

    def test_a_live_lease_blocks_a_second_claimant(self):
        self.gate().acquire(self.ITEM, dispatch=7263199512, thread="315608d2", now=NOW)
        with self.assertRaises(store.ClaimRefused) as caught:
            self.gate().acquire(self.ITEM, dispatch=7266893401, thread="315608d2", now=NOW)
        self.assertIn("live claim", str(caught.exception))
        live = self.store.read(store.KIND_CLAIM, self.ITEM)
        self.assertEqual(live["dispatch"], 7263199512)
        self.assertEqual(live["state"], "claimed")

    def test_an_expired_lease_is_reclaimable(self):
        self.gate().acquire(self.ITEM, dispatch=1, thread="315608d2", now=NOW)
        later = NOW + timedelta(seconds=store.CLAIM_TTL_SECONDS + 1)
        lease = self.gate().acquire(self.ITEM, dispatch=2, thread="315608d2", now=later)
        self.assertEqual(lease["dispatch"], 2)
        self.assertEqual(lease["attempts"], 2)

    def test_a_discharged_claim_is_reclaimable(self):
        gate = self.gate()
        gate.acquire(self.ITEM, dispatch=1, thread="315608d2", now=NOW)
        receipt = gate.discharge(self.ITEM, "delivered", dispatch=1, thread="315608d2")
        self.assertEqual(receipt["state"], "delivered")
        self.assertIsNone(self.store.claim_live(self.ITEM))
        gate.acquire(self.ITEM, dispatch=2, thread="315608d2", now=NOW)
        self.assertEqual(self.store.read(store.KIND_CLAIM, self.ITEM)["dispatch"], 2)

    def test_releasing_the_hold_makes_the_duty_claimable_again(self):
        gate = self.gate()
        gate.hold(self.ITEM, "the lane is in a turn",
                  fingerprint="ui-unreadable:lane-in-turn", dispatch=1, thread="315608d2")
        self.store.release_hold(self.ITEM)
        lease = gate.acquire(self.ITEM, dispatch=2, thread="315608d2", now=NOW)
        self.assertEqual(lease["dispatch"], 2)

    def test_the_lease_survives_a_restart_of_the_store_handle(self):
        self.gate().acquire(self.ITEM, dispatch=1, thread="315608d2", now=NOW)
        fresh = store.ClaimGate(store.Store(root=self.root, sha=SHA))
        with self.assertRaises(store.ClaimRefused):
            fresh.acquire(self.ITEM, dispatch=2, thread="315608d2", now=NOW)
