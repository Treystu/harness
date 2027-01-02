"""Focused regressions for sequence-ordered ledger reads and status truth.

Two reds cured here:
1. A later event stamped with an earlier wall-clock time must stay in real
   append order, and readers that summarize runs must choose by sequence,
   never by timestamp strings.
2. Runs and events must report the truth: a running turn is not finished, a
   refusal before dispatch is never done, and an early stop says why.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import events as event_bus
from harness import render
from harness.chat_lifecycle import ChatLifecycleMixin
from harness.ledger import AutonomyLedger, clock_reversals, ordered_entries
from harness.lifecycle import LifecycleCoordinator
from harness.server import RUNNERS, UiState, _run_stop_reason
from harness.site_export import build_runs


class ClockReversalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / "ledger.jsonl"

    def test_later_seq_with_earlier_ts_stays_after_in_order(self):
        ledger = AutonomyLedger(self.path)
        ledger.ensure_offered_task_id("task/rev", source="test")
        ledger.append("complete", task_id="task/rev", status="ok",
                      ts="2027-01-02T10:10:00+00:00")
        ledger.append("complete", task_id="task/rev", status="failed",
                      ts="2027-01-02T10:05:00+00:00")
        entries = [e for e in ledger.entries() if e["event"] == "complete"]
        self.assertEqual([e["seq"] for e in entries], [2, 3])
        self.assertEqual([e["ts"] for e in entries],
                         ["2027-01-02T10:10:00+00:00",
                          "2027-01-02T10:05:00+00:00"])
        reversals = clock_reversals(entries)
        self.assertEqual(len(reversals), 1)
        self.assertEqual(reversals[0]["seq"], 3)
        self.assertEqual(reversals[0]["previous_seq"], 2)

    def test_reloaded_tail_reads_sequence_order_and_reports_clock_disagreement(self):
        ledger = AutonomyLedger(self.path)
        ledger.ensure_offered_task_id("task/rev", source="test")
        ledger.append("complete", task_id="task/rev", status="ok",
                      ts="2027-01-02T10:10:00+00:00")
        ledger.append("complete", task_id="task/rev", status="failed",
                      ts="2027-01-02T10:05:00+00:00")
        fresh = AutonomyLedger(self.path)
        completions = [e for e in fresh.tail(10) if e["event"] == "complete"]
        self.assertEqual([e["seq"] for e in completions], [2, 3])
        printed = []
        with mock.patch("harness.render._emit",
                        side_effect=lambda text: printed.append(text)):
            render._render_ledger_tail({
                "entries": list(reversed(completions)),  # hostile reader order
                "tail_count": 2,
                "ledger_total_entries": 3,
                "clock_reversals": reversals_clean(completions),
            })
        output = "\n".join(printed)
        self.assertLess(output.index("   2  "), output.index("   3  "))
        self.assertIn("order: seq", output)
        self.assertIn("clock reversal at seq 3", output)

    def test_site_export_chooses_latest_complete_by_sequence_not_timestamp(self):
        ledger = AutonomyLedger(self.path)
        ledger.ensure_offered_task_id("task/rev", source="test")
        ledger.append("dispatch_start", task_id="task/rev", model="m")
        ledger.append("complete", task_id="task/rev", model="m", status="ok",
                      ts="2027-01-02T10:10:00+00:00")
        ledger.append("complete", task_id="task/rev", model="m", status="failed",
                      ts="2027-01-02T10:05:00+00:00")
        runs = build_runs(ledger.entries())
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["outcome"], "fail")

    def test_ordered_entries_ignores_input_order_for_sequenced_rows(self):
        rows = [{"seq": 3, "ts": "10:01"}, {"seq": 1, "ts": "10:09"},
                {"seq": 2, "ts": "10:05"}]
        self.assertEqual([e["seq"] for e in ordered_entries(rows)], [1, 2, 3])


def reversals_clean(entries):
    # Imported lazily so this helper stays readable at the call site.
    from harness.ledger import clock_reversals as _clock
    return _clock(entries)


def _fake_runner(result):
    def runner(task_id, args, cancel_check):
        if callable(result):
            return result(task_id, args, cancel_check)
        return result
    return runner


class StatusTruthTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.history = self.root / "history"
        self.history.mkdir()

    def _run(self, kind, runner):
        ui = UiState(history_dir=self.history)
        with mock.patch.dict(RUNNERS, {kind: runner}):
            record = ui.create_run(kind, {})
            record["thread"].join(timeout=5)
        return ui.run_public(record, with_result=True)

    def test_running_turn_reads_running_while_thread_is_live(self):
        gate = threading.Event()
        entered = threading.Event()

        def runner(task_id, args, cancel_check):
            entered.set()
            gate.wait(5)
            return {"status": "ok", "task_id": task_id}

        ui = UiState(history_dir=self.history)
        with mock.patch.dict(RUNNERS, {"verify": runner}):
            record = ui.create_run("verify", {})
            try:
                self.assertTrue(entered.wait(5))
                live = ui.run_public(record, with_result=True)
                self.assertEqual(live["status"], "running")
                self.assertIsNone(live["finished_at"])
                self.assertNotIn(live["status"], ("ok", "done", "error",
                                                  "cancelled", "deferred"))
            finally:
                gate.set()
                record["thread"].join(timeout=5)
        self.assertEqual(ui.run_public(record, with_result=True)["status"], "ok")

    def test_missing_result_status_is_error_not_done(self):
        public = self._run("verify", _fake_runner({}))
        self.assertEqual(public["status"], "error")
        self.assertNotEqual(public["status"], "done")
        self.assertIn("no terminal status", public["error"])
        self.assertIn("no terminal status", public["stop_reason"])

    def test_refused_before_dispatch_never_reads_done_even_if_lane_said_ok(self):
        public = self._run("verify", _fake_runner({
            "status": "ok", "refused_before_dispatch": True,
            "cost_label": "0 (harness refused before dispatch)",
            "defer_reason": "budget cap refused before dispatch",
        }))
        self.assertEqual(public["status"], "refused")
        self.assertTrue(public["refused_before_dispatch"])
        self.assertIn("refused before dispatch", public["stop_reason"])
        self.assertNotEqual(public["result"]["status"], "ok")

    def test_early_stop_carries_reason_and_run_finished_event(self):
        seen = []
        event_bus.add_sink(seen.append)
        try:
            public = self._run("verify", _fake_runner({
                "status": "needs_iteration",
                "stop_reason": "wall-clock budget of 12s exhausted after round 1",
            }))
        finally:
            event_bus.remove_sink(seen.append)
        self.assertEqual(public["status"], "needs_iteration")
        self.assertIn("wall-clock", public["stop_reason"])
        finished = [e for e in seen if e.get("type") == "run_finished"]
        self.assertTrue(finished)
        self.assertEqual(finished[-1]["status"], "needs_iteration")
        self.assertIn("wall-clock", finished[-1]["stop_reason"])

    def test_early_stop_without_reason_gets_truthful_fallback(self):
        public = self._run("verify", _fake_runner({"status": "max_steps_reached"}))
        self.assertEqual(public["status"], "max_steps_reached")
        self.assertIn("max_steps_reached", public["stop_reason"])
        self.assertTrue(public["stop_reason"])

    def test_recovered_running_request_reports_interrupted_status_not_missing(self):
        run_dir = self.history / "ui_runs"
        run_dir.mkdir()
        (run_dir / "oldrun.json").write_text(json.dumps({
            "id": "oldrun", "kind": "chat", "task_id": "ui/oldrun",
            "status": "running", "created_at": time.time(),
            "updated_at": time.time(),
        }), encoding="utf-8")
        recovered = UiState(history_dir=self.history).recovered_ui_runs()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["state"], "interrupted")
        self.assertEqual(recovered[0]["status"], "interrupted")
        self.assertIn("no live owner", recovered[0]["stop_reason"])

    def test_lifecycle_early_stop_and_refusal_are_not_complete(self):
        coordinator = LifecycleCoordinator(history_dir=self.history)

        class Agent(ChatLifecycleMixin):
            def __init__(self):
                self.lifecycle = coordinator

        agent = Agent()
        coordinator.begin("chat", "early-stop", "prompt", stage="answer")
        agent._finish_chat_request(
            "early-stop", {"status": "needs_iteration",
                           "stop_reason": "wall-clock budget exhausted"})
        self.assertEqual(coordinator.load("early-stop")["status"], "deferred")

        coordinator.begin("chat", "refused", "prompt", stage="route")
        agent._finish_chat_request(
            "refused", {"status": "ok", "refused_before_dispatch": True,
                        "defer_reason": "cap refused before dispatch"})
        self.assertEqual(coordinator.load("refused")["status"], "deferred")

    def test_stop_reason_reads_summary_and_post_skipped(self):
        self.assertIn("cost cap", _run_stop_reason({
            "status": "max_steps_reached",
            "summary": "Driver stopped at the $0.05 cost cap"}))
        self.assertIn("deadline", _run_stop_reason({
            "status": "ok",
            "simple_request": {"post_skipped": "deadline exhausted"}}))
