"""A retirement filed on the ledger reaches the claim path (item: retirement scope).

Measured 2026-12-03: dispatch #7270028906 was retired as superseded at 17:26Z by
the gate's ruling on the ledger (#295). The claim path reads the dispatch issue
(#844) for revocations, so the retirement never reached it: the watch re-attempted
the retired duty every tick (18:14Z, 18:30Z, 18:37Z), and its live lease held R4
against the pin that carried the item-12 cure - the cure could not be pinned while
a dispatch the ledger had already retired kept running.

The control surface now names the retirement where the claim path reads it, by
dispatch id or by comment id, and the same cycle clears the duty's hold.
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from harness import laptop_driver_ctl
from scripts import windows_freebuff_watch as watch


class RetirementTranscriptionWriterTests(unittest.TestCase):
    """A8: the retirement act writes the record the skip reads, in the same act.

    Canary defect (i), #295 c.7424578801: a retirement, once ruled, was never
    transcribed by any code path - a census found no writer at all. The skip can
    only honor what the control file carries, and it did not carry #7266893401
    (retired by ruling, quiet only because its claim had settled).
    """

    def _control(self, tmp, data):
        path = Path(tmp) / "driver-watch" / "control.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_a_retirement_lands_in_the_control_file_in_one_act(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._control(tmp, {"enabled": False, "paused": True,
                                       "retired_dispatches": ["7270028906"]})
            with patch.dict("os.environ", {"HARNESS_DRIVER_WATCH_DIR": str(path.parent)}):
                result = laptop_driver_ctl.retire_dispatch(
                    "7266893401", ruling="c.7411180582", reason="retired by ruling",
                    by="gate-seat")
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["retired_dispatches"], ["7270028906", "7266893401"])
        self.assertEqual(result["dispatch"], "7266893401")
        transcript = saved["retirement_transcripts"][-1]
        self.assertEqual(transcript["dispatch"], "7266893401")
        self.assertEqual(transcript["ruling"], "c.7411180582")
        self.assertEqual(transcript["by"], "gate-seat")
        self.assertTrue(transcript["at"])
        # The act transcribes; it does not touch the watch's run state.
        self.assertFalse(saved["enabled"])
        self.assertTrue(saved["paused"])

    def test_a_repeat_retirement_is_the_same_record_not_a_second_act(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._control(tmp, {"retired_dispatches": []})
            with patch.dict("os.environ", {"HARNESS_DRIVER_WATCH_DIR": str(path.parent)}):
                laptop_driver_ctl.retire_dispatch("7266893401", ruling="c.1")
                laptop_driver_ctl.retire_dispatch("7266893401", ruling="c.2")
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["retired_dispatches"], ["7266893401"])
        self.assertEqual(len(saved["retirement_transcripts"]), 1)
        self.assertEqual(saved["retirement_transcripts"][0]["ruling"], "c.2")

    def test_an_empty_retirement_is_refused_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._control(tmp, {"retired_dispatches": ["7270028906"]})
            before = path.read_text(encoding="utf-8")
            with patch.dict("os.environ", {"HARNESS_DRIVER_WATCH_DIR": str(path.parent)}):
                for name in ("", "   ", None):
                    with self.assertRaises(laptop_driver_ctl.HarnessError):
                        laptop_driver_ctl.retire_dispatch(name)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_the_written_record_reaches_the_claim_path_and_is_named_in_the_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._control(tmp, {"retired_dispatches": ["7270028906"]})
            with patch.dict("os.environ", {"HARNESS_DRIVER_WATCH_DIR": str(path.parent)}):
                laptop_driver_ctl.retire_dispatch("7266893401", ruling="c.7411180582")
            with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(path),
                                           "HARNESS_DRIVER_WATCH_DIR": ""}):
                state = watch.local_control_state()
        self.assertIn("7266893401", state["retired_dispatches"])
        self.assertEqual(state["retirement_transcripts"][0]["ruling"], "c.7411180582")
        parsed = {"dispatch_id": "LAUNCH-ALL-2026-11-29-LANE1", "comment_id": 7266893401}
        self.assertEqual(watch.retired_name(parsed, state["retired_dispatches"]), "7266893401")


class DispatchRetiredTests(unittest.TestCase):
    def test_a_dispatch_named_by_id_is_retired(self):
        parsed = {"dispatch_id": "LAUNCH-ITEM2-2026-11-29-SCMA", "comment_id": 7270028906}
        self.assertTrue(watch.dispatch_retired(parsed, ("7270028906",)))
        self.assertTrue(watch.dispatch_retired(parsed, ("LAUNCH-ITEM2-2026-11-29-SCMA",)))

    def test_naming_is_case_and_space_insensitive(self):
        parsed = {"dispatch_id": "LAUNCH-ITEM2-2026-11-29-SCMA"}
        self.assertTrue(watch.dispatch_retired(parsed, (" launch-item2-2026-11-29-scma ",)))

    def test_a_different_dispatch_is_not_retired(self):
        parsed = {"dispatch_id": "LAUNCH-CANARY-2026-12-03-SCMA", "comment_id": 7280000001}
        self.assertFalse(watch.dispatch_retired(parsed, ("7270028906",)))
        self.assertFalse(watch.dispatch_retired(parsed, ()))
        self.assertFalse(watch.dispatch_retired(parsed, None))

    def test_the_control_file_carries_the_retired_list(self):
        path = Path(tempfile.mkdtemp()) / "control.json"
        path.write_text(json.dumps({"paused": False,
                                    "retired_dispatches": ["7270028906", " ", ""]}),
                        encoding="utf-8")
        with patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(path)}):
            state = watch.local_control_state()
        self.assertEqual(state["retired_dispatches"], ("7270028906",))

    def test_a_retired_duty_is_never_claimed_and_its_hold_is_cleared(self):
        """The retired duty is skipped by name, and its lease ends in this cycle."""
        now = datetime(2026, 12, 3, 18, 45, tzinfo=timezone.utc)
        comment = {
            "id": 7270028906, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-12-03T16:40:00Z",
            "body": "DISPATCH ID: LAUNCH-ITEM2-2026-11-29-SCMA\nINSTRUCTION: deliver.\n",
        }
        parsed = {"kind": "launch-duty", "mode": "custom-text", "comment_id": 7270028906,
                  "thread": watch.THREAD,
                  "dispatch_id": "LAUNCH-ITEM2-2026-11-29-SCMA",
                  "filed_at": "2026-12-03T16:40:00Z", "text": "status receipt",
                  "digest": "0" * 64}
        with tempfile.TemporaryDirectory() as tmp:
            execute = Mock()
            hold = Mock()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp}), \
                 patch.object(watch, "api", return_value=[comment]), \
                 patch.object(watch, "parse_dynamic_dispatch", return_value=parsed), \
                 patch.object(watch, "guard_approval", Mock()), \
                 patch.object(watch, "checkpoint", Mock()), \
                 patch.object(watch, "issue_comment", Mock()), \
                 patch.object(watch, "skipped_verdict", Mock()) as skipped, \
                 patch.object(watch, "clear_duty_hold", hold), \
                 patch.object(watch, "execute", execute):
                self.assertFalse(watch.poll_dynamic_dispatches(
                    set(), now=now,
                    retired=("LAUNCH-ITEM2-2026-11-29-SCMA",)))
            execute.assert_not_called()
            hold.assert_called_once_with(
                Path(tmp) / "harness-freebuff-runner",
                f"dyn-7270028906-{watch.THREAD}")
            self.assertTrue(skipped.called)
            self.assertIn("retired this dispatch", skipped.call_args[0][2])
            # A8: the skip is evidence, so the filing names the record it read.
            self.assertIn("LAUNCH-ITEM2-2026-11-29-SCMA", skipped.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
