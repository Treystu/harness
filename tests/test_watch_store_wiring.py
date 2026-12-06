"""Store-native dispatch wiring in the watch's tick (LEG 1, #995).

The store lifecycle itself is pinned against the real C1 store in
``tests/test_driver_core/test_store_dispatch.py``; these tests pin the
watch's half of it. A pending store dispatch is discovered by the tick's
sweep, claimed through the real claim gate, executed against a fake
hand, and discharged -- with the store records asserted at each
transition, including the one a failed execution must produce.

Readiness gates the path (gate ruling #995 c.7463824245): the sweep runs
the watch's readiness evaluation before discovery, and the
readiness-refused case asserts the negative directly -- no claim record
and no discharge for a pending dispatch on a refused tick.

Everything is hermetic: the store is a temp-rooted real store, the hand
is the gui_dispatch suite's fake, and no desktop, network or live store
is touched.
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from driver_core import store_dispatch
from scripts import driver_state_store as state_store
from scripts import windows_freebuff_watch as watch

from tests.test_driver_core.test_gui_dispatch import FakeHand

SHA = "9f073d69a8f2059f4c14f75d8b52dbdc483e1fac"
PAYLOAD = {"app": "notepad", "text": "hello world", "save_as": None,
           "close_app": True}


class StoreWiringCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "state"
        self.store = state_store.Store(root=self.root, sha=SHA)
        self.gate = state_store.ClaimGate(self.store)
        # The sweep marks its step on the tick envelope; a test starts
        # its own envelope rather than inheriting the import-time one.
        self._started = watch.TICK_STARTED
        watch.TICK_STARTED = time.monotonic()
        self.addCleanup(setattr, watch, "TICK_STARTED", self._started)
        self.hand = FakeHand(self._tmp.name)
        self.readiness_calls = []
        self.hand_factory_calls = []
        self.mid_execution = None

    # -- fixtures ------------------------------------------------------

    def readiness_ok(self):
        self.readiness_calls.append("ok")

    def hand_factory(self):
        """The production seam, instrumented: snapshot the store mid-run.

        The factory is called after the claim and before the run, so the
        snapshot it takes is the claimed-but-not-yet-discharged state --
        the middle transition the lifecycle has to show.
        """
        self.hand_factory_calls.append("hand")
        self.mid_execution = {
            "claim": self.store.read(store_dispatch.RECORD_CLAIM, "gui-1"),
            "dispatch_state": (self.store.read(
                store_dispatch.RECORD_DISPATCH, "gui-1") or {}).get("state"),
            "receipt": self.store.read(store_dispatch.RECORD_RECEIPT, "gui-1"),
            "pending": [record["dispatch"] for record in
                        store_dispatch.pending_dispatches(self.store)],
        }
        return self.hand

    def file(self, dispatch_id="gui-1", **overrides):
        kwargs = {"kind": "gui_task", "payload": dict(PAYLOAD),
                  "lane": "lane-1"}
        kwargs.update(overrides)
        return store_dispatch.file_dispatch(self.store, dispatch_id, **kwargs)

    def sweep(self, **overrides):
        kwargs = {"store": self.store, "gate": self.gate,
                  "hand_factory": self.hand_factory,
                  "readiness": self.readiness_ok}
        kwargs.update(overrides)
        return watch.poll_store_dispatches(**kwargs)

    def dispatch_record(self, dispatch_id="gui-1"):
        return self.store.read(store_dispatch.RECORD_DISPATCH, dispatch_id)

    def claim_record(self, dispatch_id="gui-1"):
        return self.store.read(store_dispatch.RECORD_CLAIM, dispatch_id)

    def receipt_record(self, dispatch_id="gui-1"):
        return self.store.read(store_dispatch.RECORD_RECEIPT, dispatch_id)


class SweepLifecycleTests(StoreWiringCase):
    def test_a_pending_dispatch_is_discovered_claimed_executed_discharged(self):
        self.file()
        self.assertEqual(
            [record["dispatch"] for record in
             store_dispatch.pending_dispatches(self.store)], ["gui-1"])

        self.assertTrue(self.sweep())

        # The middle transition, observed while the run executed: the
        # claim stood under this lane's thread, the dispatch was still
        # armed and pending, and no receipt existed yet.
        self.assertEqual(self.mid_execution["claim"]["state"], "claimed")
        self.assertEqual(self.mid_execution["claim"]["thread"], "30cf9748")
        self.assertEqual(self.mid_execution["dispatch_state"], "armed")
        self.assertIsNone(self.mid_execution["receipt"])
        self.assertEqual(self.mid_execution["pending"], ["gui-1"])
        # The fake hand really was driven: the task's input was sent.
        self.assertIn(("type_text", "hello world"), self.hand.calls)
        self.assertIn(("close_app",), self.hand.calls)

        # The settled transition: delivered receipt, claim released,
        # dispatch consumed, nothing pending.
        receipt = self.receipt_record()
        self.assertEqual(receipt["state"], "delivered")
        self.assertEqual(receipt["detail"], "gui task completed and verified")
        self.assertEqual(self.claim_record()["state"], "released")
        self.assertEqual(self.dispatch_record()["state"], "consumed")
        self.assertEqual(store_dispatch.pending_dispatches(self.store), [])
        phase, _record = store_dispatch.resume_dispatch(self.store, "gui-1")
        self.assertEqual(phase, "discharged")

    def test_a_failed_execution_discharges_as_failed_and_stays_armed(self):
        self.hand = FakeHand(self._tmp.name, located=False)
        self.file()

        self.assertTrue(self.sweep())

        receipt = self.receipt_record()
        self.assertEqual(receipt["state"], "failed")
        self.assertTrue(receipt["detail"].startswith("gui_app_not_located"),
                        receipt["detail"])
        # A failed attempt is not a delivery: the dispatch stays armed
        # under the released claim, pending for the attempt policy.
        self.assertEqual(self.claim_record()["state"], "released")
        self.assertEqual(self.dispatch_record()["state"], "armed")
        self.assertEqual(
            [record["dispatch"] for record in
             store_dispatch.pending_dispatches(self.store)], ["gui-1"])
        # The failure was fail-closed: no input reached the fake hand.
        self.assertEqual(self.hand.input_calls, [])

    def test_an_unparsable_payload_discharges_as_failed(self):
        self.file(payload={"app": "notepad"})  # missing required params

        self.assertTrue(self.sweep())

        receipt = self.receipt_record()
        self.assertEqual(receipt["state"], "failed")
        self.assertIn("payload was refused", receipt["detail"])
        self.assertEqual(self.dispatch_record()["state"], "armed")
        self.assertEqual(self.hand_factory_calls, [])

    def test_a_kind_this_watch_does_not_execute_discharges_as_failed(self):
        self.file(kind="lane_restart", payload={})

        self.assertTrue(self.sweep())

        receipt = self.receipt_record()
        self.assertEqual(receipt["state"], "failed")
        self.assertIn("lane_restart", receipt["detail"])
        self.assertEqual(self.dispatch_record()["state"], "armed")
        self.assertEqual(self.hand_factory_calls, [])

    def test_a_dispatch_for_an_unregistered_lane_is_not_claimed(self):
        self.file(lane="no-such-lane")

        self.assertFalse(self.sweep())

        self.assertIsNone(self.claim_record())
        self.assertIsNone(self.receipt_record())
        self.assertEqual(self.dispatch_record()["state"], "armed")

    def test_an_empty_store_is_a_quiet_false(self):
        self.assertFalse(self.sweep())
        self.assertEqual(self.readiness_calls, ["ok"])


class ReadinessGateTests(StoreWiringCase):
    def test_a_readiness_refused_tick_claims_nothing(self):
        """The c.7463824245 assertion: on a refused tick, no claim, no discharge."""
        def refused():
            raise RuntimeError("oversight PAUSE revoked pending desktop actions")

        self.file()

        self.assertFalse(self.sweep(readiness=refused))

        self.assertIsNone(self.claim_record())
        self.assertIsNone(self.receipt_record())
        self.assertEqual(self.dispatch_record()["state"], "armed")
        self.assertEqual(
            [record["dispatch"] for record in
             store_dispatch.pending_dispatches(self.store)], ["gui-1"])
        self.assertEqual(self.hand_factory_calls, [])
        self.assertEqual(self.hand.calls, [])


class TickPollWiringTests(StoreWiringCase):
    def test_the_tick_poll_sweeps_the_store_after_the_comment_scan(self):
        """poll_dynamic_dispatches runs the sweep: a store-only tick does work."""
        self.file()
        with patch.dict(os.environ,
                        {"LOCALAPPDATA": str(Path(self._tmp.name))}), \
                patch.object(watch, "scan_dispatch_comments",
                             lambda now=None, known=(): ([], {"parsed": {}})), \
                patch.object(watch, "_claim_store", lambda: self.store), \
                patch.object(watch, "guard_approval", self.readiness_ok), \
                patch.object(watch, "_store_gui_hand", lambda: self.hand):
            self.assertTrue(watch.poll_dynamic_dispatches(set(), now=None))

        self.assertEqual(self.receipt_record()["state"], "delivered")
        self.assertEqual(self.dispatch_record()["state"], "consumed")


if __name__ == "__main__":
    unittest.main()
