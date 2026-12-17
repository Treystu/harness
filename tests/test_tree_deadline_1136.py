"""Issue #1136, tranche T1 (F1+F5): the request-tree wall clock.

F1: the hourglass wall budget was per lane RUN, so a plan-lane escalation
re-entered with a fresh 120s and the handoff budget (depth 3, total 6)
permitted ~6 stacked pipelines for one question. The tree now owns ONE
deadline, created at tree entry and inherited as REMAINING budget by
every re-entry.

F5: the deadline was checked only between rounds, so one 75.1s provider
call was uninterruptible by it. The deadline now also binds INSIDE the
answer (and review) provider call, through the transport's cancellation
context; an in-flight abort ends the round with the honest stop_reason
instead of hanging or raising.

Hermetic throughout: stubbed transports and reviewers only.
"""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.conversation_lifecycle import ConversationLifecycleMixin
from harness.errors import ToolCancelled
from harness.events import current_cancel_check


class TreeDeadlineUnitTests(unittest.TestCase):
    """The tree deadline record: born with the tree, dies with it."""

    def _mixin(self):
        return ConversationLifecycleMixin()

    def test_no_tree_no_tree_deadline(self):
        agent = self._mixin()
        self.assertIsNone(agent._request_tree_deadline())
        before = time.monotonic()
        deadline = agent._tree_bounded_deadline(120.0)
        self.assertGreaterEqual(deadline, before + 119.0)
        self.assertLessEqual(deadline, time.monotonic() + 120.0)

    def test_tree_inherits_the_published_deadline(self):
        agent = self._mixin()
        published = time.monotonic() + 30.0
        agent._publish_run_deadline(published)
        with agent._handler_handoff():
            self.assertAlmostEqual(
                agent._request_tree_deadline(), published, delta=0.5)
            # A re-entry asking for a fresh 120s gets the tree's remainder.
            inherited = agent._tree_bounded_deadline(120.0)
            self.assertLessEqual(inherited, published + 0.001)
        # The deadline dies with the tree.
        self.assertIsNone(agent._request_tree_deadline())

    def test_tree_open_without_a_publish_uses_the_default_budget(self):
        agent = self._mixin()
        before = time.monotonic()
        with agent._handler_handoff():
            deadline = agent._request_tree_deadline()
            self.assertIsNotNone(deadline)
            self.assertGreaterEqual(deadline, before + 110.0)
            self.assertLessEqual(deadline, time.monotonic() + 120.0)

    def test_a_spent_tree_deadline_is_never_refreshed_by_reentry(self):
        agent = self._mixin()
        agent._publish_run_deadline(time.monotonic() - 1.0)
        with agent._handler_handoff():
            inherited = agent._tree_bounded_deadline(120.0)
            self.assertLessEqual(inherited, time.monotonic())
            inherited_again = agent._tree_bounded_deadline(120.0)
            self.assertLessEqual(inherited_again, time.monotonic())

    def test_tree_close_without_a_deadline_record_does_not_raise(self):
        # A tree can close after its deadline record is already gone
        # (consumed by an earlier close in the same tree). The close
        # must still complete: the missing record is the guarded case,
        # not an error, and the tree ends inactive either way.
        agent = self._mixin()
        agent._handoff_tree_active = True
        with agent._handler_handoff():
            self.assertIsNone(agent._request_tree_deadline())
        self.assertFalse(agent._handoff_tree_active)
        self.assertIsNone(agent._request_tree_deadline())


def _hourglass_run(agent, *, web=True, rounds=1, max_wall_seconds=None,
                   cancel_check=None):
    """One hourglass run on the #1118 hermetic harness shape."""
    resp = {"choices": [{"message": {"content": "a settled answer"},
                         "finish_reason": "stop"}],
            "usage": {"cost": 0.0}}
    envelope = {"native": True, "verdict": "iteration_required",
                "confidence": {"observed": 0.4, "supported": 0.4,
                               "passed": False},
                "supported": 0.4, "is_fallback": False, "reasons": []}
    policy = MagicMock()
    policy.evaluate_answer.return_value = (MagicMock(), {"cost": 0.0})
    context = ("context", {}, SimpleNamespace(estimated_tokens=10), [])
    with patch("harness.hourglass_lifecycle.chat_routed",
               return_value=(200, resp)) as routed, \
            patch("harness.hourglass_lifecycle.policy_for",
                  return_value=policy), \
            patch("harness.hourglass_lifecycle.ledger_for",
                  return_value=MagicMock()), \
            patch("harness.hourglass_lifecycle.governor_for",
                  return_value=(None, MagicMock())), \
            patch.object(agent, "_jev_answer_envelope",
                         return_value=envelope), \
            patch.object(agent, "_research_plan_decision",
                         return_value=(None, object(), {"cost": 0.0})), \
            patch.object(agent, "_hourglass_request_context",
                         return_value=context):
        result = agent.run_hourglass_request(
            "what are the newest results in my field?",
            session_id="t1-sid", web=web, max_rounds=rounds,
            max_wall_seconds=max_wall_seconds, cancel_check=cancel_check,
            request_preflight={"source": "test", "choice": "direct",
                               "native": False, "cost": 0.0})
    return result, routed


def _agent(root):
    settings = load_settings()
    settings.allow_escalation = False
    return AutonomousAgent(settings=settings, root_dir=root,
                           history_dir=root)


class HourglassTreeBudgetTests(unittest.TestCase):
    """A lane run inside a tree inherits the tree's remaining budget."""

    def test_nested_run_inherits_a_spent_tree_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            # The enclosing run's budget is already spent when the tree
            # opens; the re-entry must not buy a fresh 120s.
            agent._publish_run_deadline(time.monotonic() - 1.0)
            with agent._handler_handoff():
                result, routed = _hourglass_run(agent)
        self.assertEqual(routed.call_count, 0)
        self.assertEqual(result["status"], "needs_iteration")
        self.assertIn("wall-clock budget", result.get("stop_reason") or "")

    def test_top_level_run_answers_normally(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            result, routed = _hourglass_run(agent)
        self.assertEqual(routed.call_count, 1)
        self.assertEqual(result["response"], "a settled answer")


class AnswerCallTimeoutTests(unittest.TestCase):
    """F5: the deadline binds inside a provider call, not only between
    rounds. The slow transport double honors the cancellation context
    exactly as the real cancellable transport does: it polls the bound
    check and raises ToolCancelled(usage_unknown=True) when it fires."""

    def _run_with_routed(self, routed, **run_kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            envelope = {"native": True, "verdict": "iteration_required",
                        "confidence": {"observed": 0.4, "supported": 0.4,
                                       "passed": False},
                        "supported": 0.4, "is_fallback": False, "reasons": []}
            policy = MagicMock()
            policy.evaluate_answer.return_value = (MagicMock(), {"cost": 0.0})
            context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                       [])
            started = time.monotonic()
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=routed), \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_jev_answer_envelope",
                                 return_value=envelope), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(), {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what are the newest results in my field?",
                    session_id="t1-slow", web=True, max_rounds=1,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0},
                    **run_kwargs)
            return result, time.monotonic() - started

    def test_a_slow_answer_call_is_aborted_in_flight_by_the_deadline(self):
        def slow_routed(*args, **kwargs):
            check = current_cancel_check()
            end = time.monotonic() + 10.0
            while time.monotonic() < end:
                if check and check():
                    raise ToolCancelled(
                        "Prompt execution was cancelled by user",
                        usage_unknown=True)
                time.sleep(0.01)
            return (200, {"choices": [{"message": {"content": "late"},
                                       "finish_reason": "stop"}],
                          "usage": {"cost": 0.0}})

        result, elapsed = self._run_with_routed(
            slow_routed, max_wall_seconds=0.3)
        self.assertLess(elapsed, 5.0)
        self.assertEqual(result["status"], "needs_iteration")
        self.assertIn("aborted in flight", result.get("stop_reason") or "")
        self.assertTrue(result.get("usage_unknown"))

    def test_a_slow_review_call_is_aborted_in_flight_by_the_deadline(self):
        # The answer lands quickly; the Jev REVIEW call is the slow one.
        # Its in-flight abort must end the round with the review-specific
        # honest reason and the killed call's liability marked unknown --
        # the same conversion as the answer path, at the review site.
        def fast_routed(*args, **kwargs):
            return (200, {"choices": [{"message": {"content": "an answer"},
                                       "finish_reason": "stop"}],
                          "usage": {"cost": 0.0}})

        def slow_evaluate(*args, **kwargs):
            check = current_cancel_check()
            end = time.monotonic() + 10.0
            while time.monotonic() < end:
                if check and check():
                    raise ToolCancelled(
                        "Prompt execution was cancelled by user",
                        usage_unknown=True)
                time.sleep(0.01)
            return (MagicMock(), {"cost": 0.0})

        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            envelope = {"native": True, "verdict": "iteration_required",
                        "confidence": {"observed": 0.4, "supported": 0.4,
                                       "passed": False},
                        "supported": 0.4, "is_fallback": False, "reasons": []}
            policy = MagicMock()
            policy.evaluate_answer.side_effect = slow_evaluate
            context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                       [])
            started = time.monotonic()
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=fast_routed), \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_jev_answer_envelope",
                                 return_value=envelope), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(), {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what are the newest results in my field?",
                    session_id="t1-slow-review", web=True, max_rounds=1,
                    max_wall_seconds=0.3,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0})
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertEqual(result["status"], "needs_iteration")
        self.assertIn("answer review in round 1 aborted in flight",
                      result.get("stop_reason") or "")
        self.assertTrue(result.get("usage_unknown"))

    def test_a_user_cancel_still_raises_instead_of_being_converted(self):
        def unused_routed(*args, **kwargs):  # pragma: no cover - not reached
            raise AssertionError("the answer call must not be reached")

        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=unused_routed), \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=(
                                     "context", {},
                                     SimpleNamespace(estimated_tokens=10),
                                     [])):
                with self.assertRaises(ToolCancelled):
                    agent.run_hourglass_request(
                        "what are the newest results in my field?",
                        session_id="t1-cancel", web=True, max_rounds=1,
                        cancel_check=lambda: True,
                        request_preflight={"source": "test",
                                           "choice": "direct",
                                           "native": False, "cost": 0.0})


class StalledProviderReplayTests(unittest.TestCase):
    """Commission 1 (#1136 c.7802138057): the stalled-provider replay.

    The sharpest form of the T1 acceptance shape: the provider double
    in round 2 NEVER returns within the test window (a 30s stall
    against a 1s tree budget) -- it is not a fast fake and it does not
    finish early. It honors the transport cancellation context exactly
    as the real cancellable transport does; absent cancellation it
    would return a late answer after the full stall, which the
    assertions below would catch (wrong response text, blown elapsed).

    Round 1 lands the best available answer and Jev asks for another
    round, so all three commissioned assertions bind in one run:
    (a) the stalled in-flight call is cancelled when the deadline
        fires;
    (b) the run returns round 1's answer -- the best available --
        inside the tree budget;
    (c) no fresh budget is granted after the deadline: rounds 3-5 are
        available and are never bought (the F1 defect shape).
    """

    def test_stalled_round_two_call_is_cancelled_best_answer_returned(self):
        calls = []
        cancelled = []

        def routed(*args, **kwargs):
            calls.append(time.monotonic())
            if len(calls) == 1:
                return (200, {"choices": [{"message": {
                    "content": "the round-one answer"},
                    "finish_reason": "stop"}], "usage": {"cost": 0.0}})
            check = current_cancel_check()
            end = time.monotonic() + 30.0
            while time.monotonic() < end:
                if check and check():
                    cancelled.append(True)
                    raise ToolCancelled(
                        "Prompt execution was cancelled by user",
                        usage_unknown=True)
                time.sleep(0.005)
            return (200, {"choices": [{"message": {
                "content": "the late round-two answer"},
                "finish_reason": "stop"}], "usage": {"cost": 0.0}})

        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            envelope = {"native": True, "verdict": "iteration_required",
                        "confidence": {"observed": 0.4, "supported": 0.4,
                                       "passed": False},
                        "supported": 0.4, "is_fallback": False,
                        "reasons": []}
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0, "iteration_required": True})
            context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                       [])
            started = time.monotonic()
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=routed), \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_jev_answer_envelope",
                                 return_value=envelope), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what are the newest results in my field?",
                    session_id="c1-stall", web=True, max_rounds=5,
                    max_wall_seconds=1.0,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0})
            elapsed = time.monotonic() - started

        # (a) The stalled call was cancelled in flight by the deadline:
        # the double observed the cancellation context fire and raised,
        # the run converted it to the honest abort reason, and the
        # killed call's cost is marked unknown -- all long before the
        # 30s stall could have returned on its own.
        self.assertEqual(cancelled, [True])
        self.assertLess(elapsed, 10.0)
        self.assertIn("answer call in round 2 aborted in flight",
                      result.get("stop_reason") or "")
        self.assertTrue(result.get("usage_unknown"))
        # (b) The best available answer -- round 1's -- is what the run
        # returns, inside the tree budget (elapsed above), not the
        # late round-2 answer and not a bare dead end.
        self.assertEqual(result["status"], "needs_iteration")
        self.assertEqual(result["response"], "the round-one answer")
        # (c) No fresh budget after the deadline: with rounds 3-5 still
        # available, exactly two provider calls were ever made and the
        # whole run ended at the one deadline.
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()


class RequestScopingRegressionTests(unittest.TestCase):
    """Codex disposition pass (#1136 c.7759893040): the published
    deadline was never request-scoped -- a later request could inherit
    a previous request's spent budget. The publish is now consumed at
    tree open, cleared at tree close, and every run_hourglass_request
    republishes its own deadline before any branch can open a tree."""

    def test_publish_is_consumed_at_tree_open_and_cleared_at_close(self):
        agent = ConversationLifecycleMixin()
        agent._publish_run_deadline(time.monotonic() - 1.0)  # spent
        with agent._handler_handoff():
            self.assertLessEqual(agent._request_tree_deadline(),
                                 time.monotonic())
            # Consumed: the spent publish is gone while the tree lives.
            self.assertFalse(hasattr(agent, "_active_run_deadline"))
        # And it does not leak past the close either.
        self.assertFalse(hasattr(agent, "_active_run_deadline"))
        # A later request's tree, opened before any fresh publish, gets
        # the default budget -- never the earlier request's spent one.
        before = time.monotonic()
        with agent._handler_handoff():
            deadline = agent._request_tree_deadline()
            self.assertGreaterEqual(deadline, before + 110.0)

    def test_edit_branch_tree_inherits_the_current_requests_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            # A previous request's spent publish is sitting on the agent.
            agent._publish_run_deadline(time.monotonic() - 5.0)
            seen = {}

            def fake_edit(prompt, sid, auto_apply, cancel_check, **kw):
                seen["tree_deadline"] = agent._request_tree_deadline()
                return {"status": "ok", "response": "edited"}

            with patch.object(agent, "_classify_prompt_intent",
                              return_value="edit"), \
                    patch.object(agent, "_handle_edit",
                                 side_effect=fake_edit):
                result = agent.run_hourglass_request(
                    "please edit the file", session_id="t1-edit")
        self.assertEqual(result["status"], "ok")
        # The tree the edit branch opened carries THIS request's fresh
        # budget (~120s), not the previous request's spent one.
        self.assertGreater(seen["tree_deadline"],
                            time.monotonic() + 100.0)
        # Nothing leaks into the next request.
        self.assertFalse(hasattr(agent, "_active_run_deadline"))

    def test_simple_lane_inside_a_tree_is_bounded_by_the_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._publish_run_deadline(time.monotonic() - 1.0)  # spent
            with agent._handler_handoff():
                started = time.monotonic()
                result = agent.run_simple_request(
                    "what is two plus two?", session_id="t1-simple",
                    max_wall_seconds=60.0)
                elapsed = time.monotonic() - started
        # The tree's spent deadline governs: the lane defers at its
        # first stage check instead of spending a fresh 60s.
        self.assertEqual(result["status"], "deferred")
        self.assertIn("deadline exhausted", result.get("defer_reason") or "")
        self.assertEqual(result["simple_request"]["generation_calls"], 0)
        self.assertLess(elapsed, 10.0)

    def test_conversation_lane_retains_its_bounded_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            agent._publish_run_deadline(time.monotonic() - 1.0)  # spent
            with agent._handler_handoff():
                with patch("harness.conversation_lifecycle.governor_for",
                           return_value=(None, MagicMock())), \
                        patch("harness.conversation_lifecycle"
                              ".decide_research_plan") as plan:
                    with self.assertRaises(ToolCancelled):
                        agent._handle_conversation(
                            "search the web for release notes",
                            "t1-conv", cancel_check=None, web=True)
        # The retained deadline fired the lane's own cancel check
        # before any research plan was decided.
        plan.assert_not_called()
