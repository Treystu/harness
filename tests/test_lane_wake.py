"""A12: a filed ruling wakes a stopped lane, and the read-back proves it was read.

Definition (#295 c.7424578801): a stopped laptop lane had no mechanism that
wakes it on a new ruling - wakefulness depended on a human seat noticing and
steering, which is where the measured 25m56s-to-1h00m11s latencies live. The
dot sidecar pattern (poll the register, relay) is the design; this is the
laptop-side equivalent.

These fixtures pin the mechanism, not a live demonstration: the one live
demonstration on a named lane waits for the owner's re-enable, so A12 stays NOT
MET and the driving seat's steer remains the wake of record until then.
"""
from datetime import datetime, timedelta, timezone
import json
import tempfile
import unittest
from pathlib import Path

from scripts import lane_wake
from scripts.windows_freebuff_runner import OWNER_ID

LANE = "30cf9748"          # Lane 1, the canon session of record (A7 rebind)
OTHER = "9ecc3453"         # Lane 2
ISSUE = 993


def ruling(cid, body, *, owner=True, at="2026-12-05T23:00:00Z"):
    return {"id": cid, "user": {"id": OWNER_ID if owner else 1},
            "created_at": at, "body": body}


class LaneReferenceTests(unittest.TestCase):
    def test_a_thread_id_names_its_lane(self):
        self.assertEqual(lane_wake.lane_reference(f"`{LANE}` please read").thread, LANE)

    def test_a_label_names_its_lane_and_a_prefix_is_not_an_identity(self):
        self.assertEqual(lane_wake.lane_reference("Lane 2: take this up").thread, OTHER)
        # "Lane 1" must not be read from a longer word, and a label needs its
        # own word: "Lane 1x" is not Lane 1.
        self.assertIsNone(lane_wake.lane_reference("Lane 1x is not a lane"))

    def test_a_label_alone_names_no_lane(self):
        # Identity only (the #1001 cross-audit, findings 1-2): the
        # commission lane's label is its longest phrase, and the old
        # longest-phrase rule resolved it. A label is navigation, never
        # identity -- the owner has retitled a session before -- so the
        # label alone now names no lane; the lane resolves by its
        # handles (thread, uuid, stem, alias) below.
        self.assertIsNone(lane_wake.lane_reference(
            "Driver Manager Unification Commission gets this ruling"))
        self.assertEqual(
            lane_wake.lane_reference("`680847c3` gets this ruling").key,
            "driver-manager-unification")
        self.assertEqual(
            lane_wake.lane_reference(
                "driver-manager-unification.md carries this ruling").key,
            "driver-manager-unification")

    def test_a_ruling_naming_two_lanes_is_refused_by_name(self):
        # The exception class is taken from the module lane_wake itself
        # imported: suites that load the manifest under a second path
        # would otherwise hand assertRaises a different class object
        # than the one the raise uses.
        with self.assertRaises(lane_wake.lane_manifest.LaneIdentityError) as caught:
            lane_wake.lane_reference("Lane 1 and BigEnergyCo both proceed")
        self.assertEqual(caught.exception.reason, "ambiguous-lane")

    def test_prose_naming_no_manifest_lane_is_not_directed(self):
        self.assertIsNone(lane_wake.lane_reference("The gate seat read the rail"))


class WakeOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger_file = Path(self.tmp.name) / "lane-wake.json"
        self.woken = []
        self.now = datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc)

    def _run(self, comments, *, states=None, now=None, wake=None):
        def _wake(thread, text, item):
            self.woken.append({"thread": thread, "text": text, "item": item})
            return (wake or "verified running")

        ledger = lane_wake.load_ledger(self.ledger_file)
        summary = lane_wake.run_once(
            comments, lane_probe=lambda thread: (states or {}).get(thread, "idle"),
            wake=_wake, ledger=ledger, issue=ISSUE, now=now or self.now)
        lane_wake.save_ledger(self.ledger_file, ledger)
        return summary

    def test_a_ruling_for_a_stopped_lane_wakes_it_and_requires_the_token(self):
        summary = self._run([ruling(7300000001, f"Ruling: `{LANE}` resumes the cure queue.")])
        self.assertEqual(len(self.woken), 1)
        self.assertEqual(self.woken[0]["thread"], LANE)
        self.assertIn(lane_wake.readback_token(LANE, 7300000001), self.woken[0]["text"])
        self.assertIn("#7300000001", self.woken[0]["text"])
        self.assertEqual(summary["woken"][0]["comment"], 7300000001)

    def test_a_running_lane_is_not_woken_and_the_ruling_is_dispositioned(self):
        summary = self._run(
            [ruling(7300000002, f"`{LANE}`: next step is the rail cure.")],
            states={LANE: "running"})
        self.assertEqual(self.woken, [])
        self.assertEqual(summary["deferred"][0]["reason"],
                         "the lane is not stopped (running)")

    def test_a_dispatch_is_left_to_the_claim_path(self):
        body = ("VISION-DISPATCH\nDISPATCH ID: LAUNCH-X\nINSTRUCTION: launch Lane 1")
        summary = self._run([ruling(7300000003, body)])
        self.assertEqual(self.woken, [])
        self.assertIn("claim path owns it", summary["skipped"][0]["reason"])

    def test_a_non_owner_comment_never_wakes_a_lane(self):
        self._run([ruling(7300000004, f"`{LANE}` read this", owner=False)])
        self.assertEqual(self.woken, [])

    def test_a_ruling_that_names_no_lane_is_skipped(self):
        self._run([ruling(7300000005, "The gate seat read the rail at 12:51Z.")])
        self.assertEqual(self.woken, [])

    def test_no_second_wake_across_polls(self):
        comments = [ruling(7300000006, f"`{LANE}` first ruling")]
        self._run(comments)
        self._run(comments)
        self.assertEqual(len(self.woken), 1)

    def test_a_second_ruling_waits_while_the_first_wake_is_unread(self):
        self._run([ruling(7300000007, f"`{LANE}` first ruling")])
        summary = self._run([ruling(7300000008, f"`{LANE}` second ruling")])
        self.assertEqual(len(self.woken), 1)
        self.assertIn("still unread", summary["deferred"][0]["reason"])

    def test_the_read_back_token_closes_the_wake(self):
        self._run([ruling(7300000009, f"`{LANE}` ruling")])
        summary = self._run([
            ruling(7300000009, f"`{LANE}` ruling"),
            ruling(7300000010, f"Vision wake ack\n{lane_wake.readback_token(LANE, 7300000009)}"),
        ])
        self.assertEqual(summary["read_back"][0]["lane"], LANE)
        ledger = lane_wake.load_ledger(self.ledger_file)
        self.assertEqual(ledger["wakes"][LANE]["read_back_comment"], 7300000010)

    def test_an_unread_wake_is_marked_missed_after_the_bound(self):
        self._run([ruling(7300000011, f"`{LANE}` ruling")])
        summary = self._run([ruling(7300000011, f"`{LANE}` ruling")],
                            now=self.now + timedelta(seconds=lane_wake.READBACK_TIMEOUT_SECONDS + 1))
        self.assertEqual(summary["missed"][0]["lane"], LANE)
        # A missed wake is never re-sent: the ledger keeps the record.
        self.assertEqual(len(self.woken), 1)

    def test_a_deferred_ruling_is_reexamined_once_the_first_wake_is_read(self):
        # The #1001 cross-audit, DEFERRED finding: a ruling deferred
        # behind an unread wake was dispositioned once and never
        # re-read, so it was lost even after the first wake closed.
        self._run([ruling(7300000013, f"`{LANE}` first ruling")])
        self._run([ruling(7300000014, f"`{LANE}` second ruling")])
        self.assertEqual(len(self.woken), 1)
        summary = self._run([
            ruling(7300000014, f"`{LANE}` second ruling"),
            ruling(7300000015,
                   f"Vision wake ack\n{lane_wake.readback_token(LANE, 7300000013)}"),
        ])
        self.assertEqual(len(self.woken), 2)
        self.assertEqual(summary["woken"][0]["comment"], 7300000014)
        ledger = lane_wake.load_ledger(self.ledger_file)
        self.assertEqual(ledger["dispositions"]["7300000014"]["state"],
                         lane_wake.WOKEN)

    def test_an_unreadable_ledger_refuses_before_any_wake(self):
        self.ledger_file.write_text("{not json", encoding="utf-8")
        with self.assertRaises(lane_wake.WakeRefused):
            lane_wake.load_ledger(self.ledger_file)
        self.assertEqual(self.woken, [])

    def test_the_wake_ledger_is_written_atomically_and_read_back(self):
        self._run([ruling(7300000012, f"`{LANE}` ruling")])
        saved = json.loads(self.ledger_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["seen_through"], 7300000012)
        self.assertEqual(saved["wakes"][LANE]["comment"], 7300000012)
        self.assertEqual(saved["dispositions"]["7300000012"]["state"], lane_wake.WOKEN)


class MainBusRefusalTests(unittest.TestCase):
    def test_a_missing_queue_record_refuses_by_name_and_sends_no_wake(self):
        # The #1001 cross-audit, lane_wake.py:338 finding (its own
        # thread): after U1, queue_id() raises the typed refusal when
        # no bus is designated, and this path was untested -- main()
        # was never called by the suite. The exception class is
        # installed here because it lands with PR #1000; the refusal
        # contract is what this branch must already honor.
        from unittest import mock
        from scripts import freebuff_queue

        class QueueStateMissing(RuntimeError):
            pass

        with mock.patch.object(freebuff_queue, "QueueStateMissing",
                               QueueStateMissing, create=True), \
                mock.patch.object(
                    freebuff_queue, "queue_id",
                    side_effect=QueueStateMissing("no queue record")), \
                mock.patch("sys.stderr") as stderr:
            outcome = lane_wake.main(["--once"])
        self.assertEqual(outcome, 2)
        written = "".join(str(call) for call in stderr.write.call_args_list)
        self.assertIn("queue-state-absent", written)


if __name__ == "__main__":
    unittest.main()
