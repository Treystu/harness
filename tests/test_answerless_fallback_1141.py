"""Issue #1141 (from the #1136 verification gate): the answerless
answer seat.

The verification replay's Q1 shape: the answer seat rotated gemma-31b
(429) -> gemma-26b (429) -> nemotron-3.5-lightning (reasoning-only,
~95s), the tree deadline aborted the round, and the run delivered the
bare string "The answer provider did not return a recoverable
response." -- no answer at all.

The cure (T5): an answerless run still delivers, in order --
  1. with budget remaining and an untried ladder model surviving,
     ONE final attempt on that backend with the plain-answer prompt
     shape, its answer delivered labeled unverified;
  2. with no budget (or no survivor), the evidence-state statement
     composed from the run's own record, with NO model call.
A healthy pool is untouched. (A reasoning-only completion is NOT an
answerless shape in this build: the answer walk already returns it
as a labeled degraded answer -- the [NOTE]-prefixed trace plus the
truncation notice. The answerless shapes are the all-errors
exhaustion raise and the in-flight deadline abort, both exercised
here.)

Hermetic throughout: stubbed transports and reviewers only. The
survivor in test 1 is kept out of the primary walk the way production
keeps it out -- the per-run rate circuit's cooldown (compressed here
to 0.2s, expiring during the primary's last, slow attempt).
"""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.errors import ProviderUsageUnknown, ToolCancelled
from harness.hourglass_lifecycle import _answerless_statement
from harness.lifecycle_guards import RateCircuit

_GEMMA31 = "google/gemma-4-31b-it:free"
_GEMMA26 = "google/gemma-4-26b-a4b-it:free"
_NEMOTRON = "nvidia/nemotron-3.5-lightning:free"
_SURVIVOR = "zai/glm-4.7-flash"
_OWNER_QUESTION = (
    "can you help me audit a local program? I want to ensure it's setup "
    "appropriately - please help me find the folder that contains the "
    "logs - it's freebuff for windows, where can I find the log files?")
_SURVIVOR_ANSWER = ("FreeBuff keeps its logs under the .freebuff folder "
                    "in your user profile.")


def _agent(root):
    settings = load_settings()
    settings.allow_escalation = False
    settings.panel_pool = [_GEMMA31, _GEMMA26, _NEMOTRON, _SURVIVOR]
    settings.judge = _GEMMA31
    settings.escalation_pool = []
    return AutonomousAgent(settings=settings, root_dir=root,
                           history_dir=root)


def _ok(text):
    return (200, {"choices": [{"message": {"content": text},
                               "finish_reason": "stop"}],
                  "usage": {"cost": 0.0}})


def _empty():
    # A completion with no content at all: nothing usable, and no
    # degraded body for the walk to keep -- the exhaustion shape.
    return (200, {"choices": [{"message": {"content": ""},
                               "finish_reason": "stop"}],
                  "usage": {"cost": 0.0}})


def _run(agent, routed, **kwargs):
    policy = MagicMock()
    policy.evaluate_answer.return_value = (
        MagicMock(), {"cost": 0.0, "iteration_required": True})
    context = ("context", {}, SimpleNamespace(estimated_tokens=10), [])
    with patch("harness.hourglass_lifecycle.chat_routed",
               side_effect=routed), \
            patch("harness.hourglass_lifecycle.policy_for",
                  return_value=policy), \
            patch("harness.hourglass_lifecycle.ledger_for",
                  return_value=MagicMock()), \
            patch("harness.hourglass_lifecycle.governor_for",
                  return_value=(None, MagicMock())), \
            patch.object(agent, "_research_plan_decision",
                         return_value=(None, object(), {"cost": 0.0})), \
            patch.object(agent, "_hourglass_request_context",
                         return_value=context):
        return agent.run_hourglass_request(
            _OWNER_QUESTION, session_id="t5-sid", web=False,
            max_rounds=3,
            request_preflight={"source": "test", "choice": "direct",
                               "native": False, "cost": 0.0},
            **kwargs)


class FallbackDeliversTests(unittest.TestCase):
    """Pool degradation + a surviving untried backend + budget left."""

    def test_degraded_pool_falls_back_to_the_survivor_labeled(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            # The survivor sits inside its rate-limit cooldown when the
            # primary walk starts (the cross-run shape, compressed):
            # the primary never dispatches to it. The cooldown (0.2s)
            # expires during the primary's slow last attempt.
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)
            calls = []

            def routed(transport, api_key, model, **kwargs):
                calls.append(model)
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    return _ok(_SURVIVOR_ANSWER)
                raise AssertionError(f"unexpected model {model}")

            result = _run(agent, routed)
        # Primary: the three degraded rungs. Fallback: the survivor,
        # exactly once, and only after the primary exhausted.
        self.assertEqual(calls, [_GEMMA31, _GEMMA26, _NEMOTRON, _SURVIVOR])
        self.assertTrue(result["answer_fallback"])
        self.assertEqual(result.get("stop_reason"), "answerless_fallback")
        self.assertIn(_SURVIVOR_ANSWER, result["response"])
        self.assertIn("Unverified:", result["response"])
        self.assertNotIn("recoverable response", result["response"])
        self.assertEqual(result["verification"]["status"], "unverified")
        self.assertEqual(result["model"], _SURVIVOR)


class NoBudgetStatementTests(unittest.TestCase):
    """The Q1 terminal shape itself: deadline abort, no budget left."""

    def test_deadline_abort_delivers_the_statement_without_a_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            calls = []

            def routed(transport, api_key, model, **kwargs):
                calls.append(model)
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    # The in-flight call the tree deadline kills: the
                    # transport surfaces the cancellation after the
                    # budget (0.4s) has passed.
                    time.sleep(0.6)
                    raise ToolCancelled("deadline")
                raise AssertionError(f"unexpected model {model}")

            result = _run(agent, routed, max_wall_seconds=0.4)
        # No fallback call was made -- the statement is composed, not
        # generated. The survivor was never dispatched to.
        self.assertEqual(calls, [_GEMMA31, _GEMMA26, _NEMOTRON])
        self.assertFalse(result["answer_fallback"])
        self.assertTrue(result["response"].startswith(
            "No answer could be delivered for this request"))
        self.assertNotIn("recoverable response", result["response"])
        self.assertIn("aborted in flight", result["response"])
        self.assertEqual(result["verification"]["status"], "unverified")


class HealthyPoolUntouchedTests(unittest.TestCase):
    """A pool that answers on the first rung sees none of this."""

    def test_a_healthy_pool_answers_and_reviews_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            passing = {"native": True, "verdict": "pass",
                       "confidence": {"observed": 0.95, "supported": 0.95,
                                      "passed": True},
                       "supported": 0.95, "is_fallback": False,
                       "reasons": []}
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0})
            context = ("context", {},
                       SimpleNamespace(estimated_tokens=10), [])
            with patch("harness.hourglass_lifecycle.chat_routed",
                       return_value=_ok("the answer")) as routed, \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_jev_answer_envelope",
                                 return_value=passing), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    _OWNER_QUESTION, session_id="t5-healthy", web=False,
                    max_rounds=3,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0})
        self.assertEqual(routed.call_count, 1)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["response"], "the answer")
        self.assertNotIn("answer_fallback", result)


if __name__ == "__main__":
    unittest.main()


class FallbackCompletenessTests(unittest.TestCase):
    """Codex disposition (#1136 c.7759893040), threads 4939226541 /
    4939226546: the T5 fallback call omitted past_turns (the primary
    passes it), and its ToolCancelled handler omitted the
    unknown-usage bookkeeping the adjacent handler performs."""

    def test_the_fallback_receives_the_same_past_turns_as_the_primary(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)
            turns = [{"role": "user", "content": "earlier question"},
                     {"role": "assistant", "content": "earlier answer"}]

            def routed(transport, api_key, model, **kwargs):
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    return _ok(_SURVIVOR_ANSWER)
                raise AssertionError(f"unexpected model {model}")

            original = agent._hourglass_answer_once
            seen_past_turns = []

            def spy(*args, **kwargs):
                seen_past_turns.append(kwargs.get("past_turns"))
                return original(*args, **kwargs)

            with patch("harness.hourglass_lifecycle.assemble_history",
                       return_value=turns), \
                    patch.object(agent, "_hourglass_answer_once",
                                 side_effect=spy):
                result = _run(agent, routed)
        self.assertTrue(result["answer_fallback"])
        # Every answer call -- primary rounds and the fallback alike --
        # was handed the assembled history.
        self.assertGreaterEqual(len(seen_past_turns), 2)
        self.assertTrue(all(seen == turns for seen in seen_past_turns))

    def test_a_cancelled_fallback_records_its_unknown_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)

            def routed(transport, api_key, model, **kwargs):
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    # The fallback's call is killed after dispatch: its
                    # completion (and therefore its usage) is unknown.
                    raise ToolCancelled("killed in flight",
                                        usage_unknown=True)
                raise AssertionError(f"unexpected model {model}")

            result = _run(agent, routed)
        # The run still terminates with the composed statement, and the
        # result carries the unknown-usage bookkeeping.
        self.assertFalse(result["answer_fallback"])
        self.assertTrue(result["response"].startswith(
            "No answer could be delivered for this request"))
        self.assertTrue(result.get("usage_unknown"))
        self.assertIn("unknown_cost_reserve", result)


class FallbackBranchCompletenessTests(unittest.TestCase):
    """D12 cure round (#1143 rail, audit build 34298): the fallback
    branches the first tranche's tests did not reach -- the caller-
    cancel re-raise, the generic-failure bookkeeping, the long-detail
    truncation in the composed statement, and the web-enabled
    labeling of a fallback answer."""

    def test_a_cancelled_fallback_reraises_when_the_caller_cancels(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)
            dispatched = {"survivor": False}

            def routed(transport, api_key, model, **kwargs):
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    # The caller cancels while the fallback call is in
                    # flight: the cancellation is the caller's own, so
                    # it propagates instead of degrading to the
                    # composed statement.
                    dispatched["survivor"] = True
                    raise ToolCancelled("cancelled by user",
                                        usage_unknown=True)
                raise AssertionError(f"unexpected model {model}")

            with self.assertRaises(ToolCancelled):
                _run(agent, routed,
                     cancel_check=lambda: dispatched["survivor"])

    def test_a_fallback_that_fails_on_its_rung_still_delivers(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)

            calls = []

            def routed(transport, api_key, model, **kwargs):
                calls.append(model)
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    # The fallback's only rung refuses with an
                    # unknown-completion error: neither a cancellation
                    # nor a usable answer.
                    raise ProviderUsageUnknown(
                        "usage response lost", reserved_cost=0.001)
                raise AssertionError(f"unexpected model {model}")

            result = _run(agent, routed)
        # The fallback WAS attempted (the survivor was dispatched
        # exactly once, after the primary exhausted), the generic
        # fallback-failure handler ran its bookkeeping, and the run
        # still terminates with the composed statement.
        self.assertEqual(calls, [_GEMMA31, _GEMMA26, _NEMOTRON, _SURVIVOR])
        self.assertFalse(result["answer_fallback"])
        self.assertTrue(result["response"].startswith(
            "No answer could be delivered for this request"))

    def test_the_fallback_answer_is_labeled_with_the_evidence_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._rate_circuit = RateCircuit(cooldown_s=0.2)
            agent._rate_circuit.note_rate_limited(_SURVIVOR)
            sources = [{"kind": "web", "ok": True,
                        "title": "FreeBuff log locations",
                        "url": "https://example.test/freebuff-logs"}]
            context = ("context", {},
                       SimpleNamespace(estimated_tokens=10), sources)

            def routed(transport, api_key, model, **kwargs):
                if model in (_GEMMA31, _GEMMA26):
                    return 429, {"error": {"message": "rate limited"}}
                if model == _NEMOTRON:
                    time.sleep(0.5)
                    return _empty()
                if model == _SURVIVOR:
                    return _ok(_SURVIVOR_ANSWER)
                raise AssertionError(f"unexpected model {model}")

            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0, "iteration_required": True})
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=routed), \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what is the capital of France?",
                    session_id="t5-web-sid", web=True,
                    max_rounds=3,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0})
        # The fallback answer is delivered labeled, and the label
        # carries the run's evidence state ahead of the unverified
        # notice -- the web-enabled form of the T5 delivery.
        self.assertTrue(result["answer_fallback"])
        self.assertIn(_SURVIVOR_ANSWER, result["response"])
        self.assertIn(
            "Web search was enabled and ran for this request; "
            "1 source(s) were admitted as evidence:",
            result["response"])
        self.assertIn("FreeBuff log locations", result["response"])
        self.assertIn("Unverified:", result["response"])
        self.assertLess(
            result["response"].index("Web search was enabled"),
            result["response"].index("Unverified:"))


class AnswerlessStatementTests(unittest.TestCase):
    """The composed statement truncates an over-long failure detail
    at 600 characters instead of echoing the pool's raw output."""

    def test_a_long_failure_detail_is_truncated_at_600_chars(self):
        statement = _answerless_statement(False, [], "x" * 700)
        self.assertTrue(statement.startswith(
            "No answer could be delivered for this request"))
        self.assertIn("x" * 600 + "...", statement)
        self.assertNotIn("x" * 601, statement)

    def test_a_short_failure_detail_is_carried_verbatim(self):
        statement = _answerless_statement(False, [], "pool said no")
        self.assertIn("pool said no", statement)
        self.assertNotIn("...", statement)
