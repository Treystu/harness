"""Actual specialized lane reservation and continuation receipt regressions."""

import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.errors import HarnessError, ToolCancelled
from harness.ledger import AutonomyLedger
from harness.spend import SpendGovernor
from tests._applyfixture import ApplyFixture, CHANGED, scripted_run
from tests._fake import FakeTransport, comp

M = "openai/gpt-4.1"
ALT = "openai/gpt-4o-mini"


def body(cost=0.003, text="The answer is clear."):
    return {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"cost": cost},
    }


class ActualAnswerLaneTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = load_settings(
            overrides={
                "panel_pool": M,
                "judge": M,
                "convergence_model": M,
                "escalation_pool": M,
                "ledger_path": str(self.root / "ledger.jsonl"),
                "use_free": False,
            }
        )

    def agent(self, fake):
        a = AutonomousAgent(settings=self.settings, root_dir=str(self.root), history_dir=self.root)
        a.transport = fake
        return a

    def call(self, agent, gov, mode, sid="fixture"):
        if mode == "hourglass":
            return agent._hourglass_answer_once(
                "hi", "", governor=gov, api_key="fixture", max_tokens=100, reasoning_effort="auto"
            )
        return agent._handle_conversation(
            "hello",
            sid,
            max_tokens=100,
            reasoning_effort="auto",
            allow_escalation=False,
            persist=False,
        )

    def test_actual_hourglass_and_conversation_concurrent_reservation(self):
        for mode in ("hourglass", "conversation"):
            with self.subTest(mode=mode):
                entered, release = threading.Event(), threading.Event()

                class Block(FakeTransport):
                    def post(self, *a, **kw):
                        entered.set()
                        if not release.wait(3):
                            raise RuntimeError("fixture timeout")
                        return super().post(*a, **kw)

                fake = Block(posts=[body(), body()])
                gov = SpendGovernor(fake, "fixture", max_cost=0.0045)
                a, b = self.agent(fake), self.agent(fake)
                results = []
                errors = []

                def first():
                    try:
                        results.append(self.call(a, gov, mode, "first"))
                    except Exception as exc:
                        errors.append(exc)

                with (
                    patch(
                        "harness.conversation_lifecycle.governor_for", return_value=("fixture", gov)
                    ),
                    patch("harness.availability.failover_models", return_value=[M]),
                ):
                    t = threading.Thread(target=first)
                    t.start()
                    try:
                        self.assertTrue(entered.wait(2), (mode, errors))
                        self.assertGreater(gov.outstanding, 0)
                        with self.assertRaises(HarnessError):
                            self.call(b, gov, mode, "second")
                    finally:
                        release.set()
                        t.join(3)
                self.assertFalse(t.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(len(fake.chat_posts()), 1)
                self.assertAlmostEqual(gov.spent, 0.003)
                self.assertEqual(gov.outstanding, 0)
                self.assertAlmostEqual(results[0]["cost"], 0.003)

    def test_ladder_cumulative_known_and_unknown_actual_receipts(self):
        for mode in ("hourglass", "conversation"):
            with self.subTest(mode=mode):
                fake = FakeTransport(
                    posts=[
                        (502, {"error": {"message": "fixture"}, "usage": {"retry_cost": 0.001}}),
                        body(0.002),
                    ]
                )
                gov = SpendGovernor(fake, "fixture", max_cost=1)
                agent = self.agent(fake)
                ledger = AutonomyLedger(str(self.root / "ledger.jsonl"))
                before = len(ledger.entries())
                with (
                    patch(
                        "harness.conversation_lifecycle.governor_for", return_value=("fixture", gov)
                    ),
                    patch("harness.availability.failover_models", return_value=[M, ALT]),
                ):
                    result = self.call(agent, gov, mode, "aggregate-" + mode)
                self.assertAlmostEqual(result["cost"], 0.003)
                self.assertAlmostEqual(gov.spent, 0.003)
                self.assertTrue(result["usage_unknown"])
                self.assertGreater(gov.outstanding, 0)
                amount = result.get("unknown_liability", result.get("new_unknown_cost_reserve"))
                self.assertAlmostEqual(amount, gov.outstanding, places=7)
                self.assertEqual(len(fake.chat_posts()), 2)
                self.assertEqual(result["model"], ALT)
                rows = [
                    r
                    for r in AutonomyLedger(str(self.root / "ledger.jsonl")).entries()[before:]
                    if r.get("event") == "model_result"
                ]
                self.assertEqual([r["cost"] for r in rows], [0.001, 0.002])
                self.assertAlmostEqual(sum(r["cost"] for r in rows), gov.spent)
                self.assertTrue(rows[0]["usage_unknown"])
                self.assertGreater(rows[0]["reserved_cost"], 0)

    def test_lifecycle_completed_receipt_replay_counts_unknown_once(self):
        fake = FakeTransport(posts=[(502, {"usage": {"retry_cost": 0.001}}), body(0.002)])
        gov = SpendGovernor(fake, "fixture", max_cost=1)
        agent = self.agent(fake)
        lifecycle = agent.lifecycle
        state = lifecycle.begin("chat", "receipt", "hello", stage="answer")
        with patch("harness.availability.failover_models", return_value=[M, ALT]):

            def invoke():
                return agent._answer_attempt_receipt(
                    "hi", "", governor=gov, api_key="fixture", max_tokens=100
                )

            outcome = lifecycle.provider_call(
                state,
                "round1",
                invoke,
                cost=lambda r: r["cost"],
                unknown_cost=lambda r: r.get("unknown_liability", 0),
            )
            replay = lifecycle.provider_call(
                state,
                "round1",
                lambda: self.fail("duplicate dispatch"),
                cost=lambda r: r["cost"],
                unknown_cost=lambda r: r.get("unknown_liability", 0),
            )
        self.assertEqual(outcome, replay)
        self.assertEqual(len(fake.chat_posts()), 2)
        persisted = lifecycle.load("receipt")
        self.assertAlmostEqual(persisted["usage"]["known_cost"], 0.003)
        self.assertAlmostEqual(persisted["usage"]["unknown_liability"], gov.outstanding)
        self.assertAlmostEqual(
            persisted["usage"]["provider_calls"]["round1"]["unknown_liability"], gov.outstanding
        )

    def test_stale_checkpoint_rehydrates_canonical_usage_without_replay_charge(self):
        fake = FakeTransport()
        agent = self.agent(fake)
        state = agent.lifecycle.begin("chat", "stale", "hello", stage="answer")
        prior = agent.lifecycle.provider_call(
            state,
            "round1",
            lambda: {"answer": "cached", "cost": 0.003, "unknown_liability": 0.004},
            cost=lambda r: r["cost"],
            unknown_cost=lambda r: r["unknown_liability"],
        )
        stale = {"known_cost": 0.001, "unknown_liability": 0.002}
        fresh = SpendGovernor(fake, "fixture", max_cost=0.1)
        cursor = agent._restore_continuation_budget(fresh, stale, state)
        self.assertAlmostEqual(cursor, 0.001)
        self.assertAlmostEqual(fresh.spent, 0.003)
        self.assertAlmostEqual(fresh.outstanding, 0.004)
        replay = agent.lifecycle.provider_call(
            state,
            "round1",
            lambda: self.fail("replay dispatched"),
            cost=lambda r: r["cost"],
            unknown_cost=lambda r: r["unknown_liability"],
        )
        self.assertEqual(replay, prior)
        self.assertAlmostEqual(fresh.spent, 0.003)
        self.assertAlmostEqual(fresh.outstanding, 0.004)
        self.assertAlmostEqual(stale["unknown_liability"], 0.004)
        self.assertEqual(fake.chat_posts(), [])

    def test_hourglass_exhausted_ladder_receipt_keeps_known_and_unknown(self):
        fake = FakeTransport(posts=[(502, {"usage": {"retry_cost": 0.001}})])
        gov = SpendGovernor(fake, "fixture", max_cost=1)
        agent = self.agent(fake)
        with patch("harness.availability.failover_models", return_value=[M]):
            result = agent._answer_attempt_receipt(
                "hi", "", governor=gov, api_key="fixture", max_tokens=100
            )
        self.assertTrue(result["exhausted"])
        self.assertAlmostEqual(result["cost"], 0.001)
        self.assertTrue(result["usage_unknown"])
        self.assertAlmostEqual(result["unknown_liability"], gov.outstanding)

    def test_interrupted_answer_ladder_preserves_each_known_and_unknown_once(self):
        class CancelAfterFirst(FakeTransport):
            def post(self, url, api_key, payload, timeout=45):
                if len(self.chat_posts()) == 0:
                    self.calls.append(("POST", url, payload))
                    return 502, {"usage": {"retry_cost": 0.001}}
                self.calls.append(("POST", url, payload))
                raise ToolCancelled(known_cost=0.002, usage_unknown=True)

        fake = CancelAfterFirst()
        gov = SpendGovernor(fake, "fixture", max_cost=1)
        agent = self.agent(fake)
        state = agent.lifecycle.begin("chat", "interrupted", "hello", stage="answer")
        with patch("harness.availability.failover_models", return_value=[M, ALT]):
            with self.assertRaises(ToolCancelled) as cm:
                agent.lifecycle.provider_call(
                    state,
                    "round1",
                    lambda: agent._answer_attempt_receipt(
                        "hi", "", governor=gov, api_key="fixture", max_tokens=100
                    ),
                )
        self.assertAlmostEqual(cm.exception.known_cost, 0.003)
        self.assertAlmostEqual(cm.exception.reserved_cost, gov.outstanding)
        self.assertAlmostEqual(gov.spent, 0.003)
        persisted = agent.lifecycle.load("interrupted")
        usage = persisted["usage"]
        self.assertAlmostEqual(usage["known_cost"], 0.003)
        self.assertAlmostEqual(usage["unknown_liability"], gov.outstanding)
        self.assertAlmostEqual(usage["provider_calls"]["round1"]["actual_cost"], 0.003)
        self.assertAlmostEqual(usage["provider_calls"]["round1"]["reserved_cost"], gov.outstanding)
        agent.lifecycle.interrupt(persisted, cm.exception, call_id="round1")
        updated = agent.lifecycle.load("interrupted")["usage"]
        self.assertEqual(updated, usage)

    def test_conversation_terminal_usage_is_increment_not_rehydrated_prior(self):
        fake = FakeTransport(posts=[body(0.002)])
        gov = SpendGovernor(fake, "fixture", max_cost=1)
        agent = self.agent(fake)
        state = agent.lifecycle.begin("chat", "continue", "hello", stage="answer")
        state["usage"]["known_cost"] = 0.005
        state["usage"]["unknown_liability"] = 0.004
        agent.lifecycle.save(state)
        with (
            patch("harness.conversation_lifecycle.governor_for", return_value=("fixture", gov)),
            patch("harness.availability.failover_models", return_value=[M]),
        ):
            result = agent._run_fallback_conversation(
                "hello", "continue", lifecycle_state=state, max_tokens=100
            )
        self.assertAlmostEqual(result["cost"], 0.002)
        self.assertAlmostEqual(gov.spent, 0.007)
        self.assertAlmostEqual(gov.outstanding, 0.004)
        persisted = agent.lifecycle.load("continue")
        self.assertAlmostEqual(persisted["usage"]["known_cost"], 0.007)
        self.assertAlmostEqual(persisted["usage"]["unknown_liability"], 0.004)


class ApplyReceiptTests(ApplyFixture):
    def test_actual_apply_billed_overrun_keeps_ledger_split(self):
        path = self.make_file()
        fake, gov, ledger, engine = self.make_env(
            posts=[comp(CHANGED, cost=0.02)], run=scripted_run([(0, "")]), default_consent=False
        )
        gov.max_cost = 0.01
        with self.assertRaises(HarnessError):
            engine.apply_edit(
                task_id="t1",
                file_path=path,
                instruction="add +0",
                verify_cmd="python -m py_compile math.py",
                require_consent=False,
                allow_escalation=False,
            )
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.02)
        self.assertEqual(gov.overruns, 1)
        rows = [r for r in ledger.entries() if r.get("event") == "model_result"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "rejected")
        self.assertAlmostEqual(rows[0]["tracked_cost"], 0.02)
        self.assertAlmostEqual(rows[0]["reported_cost"], 0.02)
        self.assertAlmostEqual(rows[0]["cost"], 0.02)


if __name__ == "__main__":
    unittest.main()
