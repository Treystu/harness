"""Issue #1136, tranche T2 (F2+F3): escalation state-carrying and the
repeat signature.

F2: the hourglass->plan escalation passed only a one-line note, so the
receiving lane re-ran the identical web search (and everything else)
from zero. The escalation now carries the accumulated evidence --
admitted web sources, the evidence state, the prior answer, the
sufficiency feedback -- into _handle_edit, which records it and
carries it in the request tree; a chat-lane re-entry inside the tree
reuses the admitted sources instead of re-searching.

F3: _handoff_suppressed supported a repeat signature, but the plan_lane
escalation call sites never passed one, so the identical escalation
repeated until the total handoff budget was spent. Both call sites now
pass a signature (target + normalized prompt + normalized reason); the
identical second escalation is suppressed on sight and the run
terminates with the escalating lane's honest best answer.

Hermetic throughout: stubbed transports, policies and gathers only.
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.conversation_lifecycle import ConversationLifecycleMixin
from tests._researchplan import accepted_plan


_SOURCES = [{"kind": "search", "ok": True, "url": "https://a.test/0",
             "title": "result 0", "text": "snippet 0"}]
_PROMPT = "what are the newest results in my field?"
_DEFER_ANSWER = ("I cannot settle this yet.\n\n"
                "HARNESS_DEFER: the panel seat for this step is "
                "unavailable")


class RepeatSignatureUnitTests(unittest.TestCase):
    """F3 at the machinery level: an identical handoff is the loop shape."""

    def test_second_identical_escalation_is_suppressed_on_sight(self):
        agent = ConversationLifecycleMixin()
        signature = agent._handoff_signature(
            "plan_lane", "some prompt", "some reason")
        with patch("harness.conversation_lifecycle.emit") as emit_mock:
            self.assertFalse(agent._handoff_suppressed(
                "plan_lane", signature=signature))
            self.assertTrue(agent._handoff_suppressed(
                "plan_lane", signature=signature))
        suppressed = [c for c in emit_mock.call_args_list
                      if c.args and c.args[0] == "handler_handoff_suppressed"]
        self.assertEqual(len(suppressed), 1)
        self.assertEqual(suppressed[0].kwargs.get("reason"),
                         "repeat_signature")
        self.assertEqual(suppressed[0].kwargs.get("target"), "plan_lane")

    def test_a_different_reason_is_a_different_signature(self):
        agent = ConversationLifecycleMixin()
        first = agent._handoff_signature("plan_lane", "p", "reason one")
        second = agent._handoff_signature("plan_lane", "p", "reason two")
        self.assertFalse(agent._handoff_suppressed(
            "plan_lane", signature=first))
        self.assertFalse(agent._handoff_suppressed(
            "plan_lane", signature=second))


class CarriedContextUnitTests(unittest.TestCase):
    """F2 at the machinery level: the carried slot is tree-scoped."""

    _CONTEXT = {"web_sources": list(_SOURCES), "prior_answer": "draft",
                "feedback": "needs sources"}

    def test_carried_context_reads_back_only_inside_its_tree(self):
        agent = ConversationLifecycleMixin()
        with agent._handler_handoff():
            agent._carry_escalation_context("s1", _PROMPT, self._CONTEXT)
            self.assertEqual(
                agent._carried_escalation_context("s1", _PROMPT),
                self._CONTEXT)
            self.assertIsNone(
                agent._carried_escalation_context("s1", "another prompt"))
            self.assertIsNone(
                agent._carried_escalation_context("s2", _PROMPT))
        # The tree is closed: nothing carries into the next request.
        self.assertIsNone(agent._carried_escalation_context("s1", _PROMPT))

    def test_a_non_dict_carry_is_a_no_op(self):
        # The carry seam is typed: a non-dict payload stores nothing and
        # reads back as no carried context, never as a half-set slot.
        agent = ConversationLifecycleMixin()
        with agent._handler_handoff():
            agent._carry_escalation_context("s1", _PROMPT, "not-a-dict")
            self.assertIsNone(
                agent._carried_escalation_context("s1", _PROMPT))

    def test_carried_context_does_not_cross_into_a_later_tree(self):
        # The slot outlives its tree's close as a record, but the read
        # is keyed to the tree that carried it: a later request tree
        # (a new tree id) must not read the earlier request's evidence.
        agent = ConversationLifecycleMixin()
        with agent._handler_handoff():
            agent._carry_escalation_context("s1", _PROMPT, self._CONTEXT)
        with agent._handler_handoff():
            self.assertIsNone(
                agent._carried_escalation_context("s1", _PROMPT))


def _agent(root):
    settings = load_settings()
    settings.allow_escalation = False
    return AutonomousAgent(settings=settings, root_dir=root,
                           history_dir=root)


class CarriedEvidenceReuseTests(unittest.TestCase):
    """F2: a re-entry inside the tree reuses admitted evidence."""

    def test_hourglass_intake_reuses_carried_sources_without_searching(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            plan, approval = accepted_plan(_PROMPT)
            with agent._handler_handoff():
                agent._carry_escalation_context(
                    "t2-sid", _PROMPT,
                    {"web_sources": list(_SOURCES),
                     "prior_answer": "draft", "feedback": "needs sources"})
                with patch("harness.hourglass_lifecycle.ledger_for",
                           return_value=MagicMock()), \
                        patch.object(
                            agent, "_gather_web_context",
                            side_effect=AssertionError(
                                "the carried lane must not re-search")) as g:
                    _ctx, _files, _brief, sources = \
                        agent._hourglass_request_context(
                            _PROMPT, web=True, plan=plan, approval=approval,
                            request_id="req-1", session_id="t2-sid")
            self.assertEqual(g.call_count, 0)
            self.assertEqual([s["url"] for s in sources],
                             ["https://a.test/0"])


def _escalating_run(agent, sid, edit_fake):
    """One hourglass run whose answer defers with the capability marker."""
    resp = {"choices": [{"message": {"content": _DEFER_ANSWER},
                         "finish_reason": "stop"}],
            "usage": {"cost": 0.0}}
    envelope = {"native": True, "verdict": "iteration_required",
                "confidence": {"observed": 0.4, "supported": 0.4,
                               "passed": False},
                "supported": 0.4, "is_fallback": False,
                "reasons": ["sufficiency below threshold"]}
    policy = MagicMock()
    policy.evaluate_answer.return_value = (MagicMock(), {"cost": 0.0})
    context = ("context", {}, SimpleNamespace(estimated_tokens=10),
               list(_SOURCES))
    with patch("harness.hourglass_lifecycle.chat_routed",
               return_value=(200, resp)), \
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
                         return_value=context), \
            patch.object(agent, "_auto_escalation_armed",
                         return_value=True), \
            patch.object(agent, "_handle_edit",
                         side_effect=edit_fake) as edit_mock:
        result = agent.run_hourglass_request(
            _PROMPT, session_id=sid, web=True, max_rounds=1,
            request_preflight={"source": "test", "choice": "direct",
                               "native": False, "cost": 0.0})
    return result, edit_mock


class EscalationCarryingTests(unittest.TestCase):
    """F2+F3 end to end: the first escalation carries the evidence; the
    identical second one, inside the same tree, never fires."""

    def test_first_escalation_carries_and_second_is_suppressed(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            calls = []

            def fake_edit(prompt, session_id, **kwargs):
                calls.append(kwargs)
                return {"status": "ok", "intent": "edit", "prompt": prompt,
                        "response": "plan lane answer", "cost": 0.0}

            with agent._handler_handoff():
                first, _mock = _escalating_run(agent, "t2-a", fake_edit)
                self.assertEqual(first["response"], "plan lane answer")
                self.assertEqual(len(calls), 1)
                carried = calls[0].get("escalation_context")
                self.assertIsInstance(carried, dict)
                self.assertEqual(
                    [s["url"] for s in carried["web_sources"]],
                    ["https://a.test/0"])
                self.assertEqual(carried["evidence_state"]["admitted"], 1)
                self.assertEqual(carried["prior_answer"], _DEFER_ANSWER)
                self.assertIn("sufficiency below threshold",
                              carried["feedback"])
                self.assertEqual(
                    calls[0].get("escalation_note"),
                    "the panel seat for this step is unavailable")
                with patch("harness.conversation_lifecycle.emit") as emit_mock:
                    second, _mock2 = _escalating_run(agent, "t2-b", fake_edit)
            # The identical escalation was suppressed on sight: the plan
            # lane was not re-entered, and the second run kept its own
            # honest result instead of stacking a second pipeline.
            self.assertEqual(len(calls), 1)
            self.assertNotEqual(second["response"], "plan lane answer")
            suppressed = [c for c in emit_mock.call_args_list
                          if c.args
                          and c.args[0] == "handler_handoff_suppressed"]
            self.assertTrue(suppressed)
            self.assertTrue(any(
                c.kwargs.get("reason") == "repeat_signature"
                for c in suppressed))


class ConversationCarriedReuseTests(unittest.TestCase):
    """F2 in the chat lane itself: a conversation re-entry inside the
    tree adopts the carried sources (no gather, no search) and builds
    on the carried prior answer + feedback as retained context."""

    _REPLY = {"choices": [{"message": {"content": "continued answer"}}],
              "usage": {"cost": 0.0}}

    def test_conversation_reuses_carried_sources_and_retained_context(self):
        from tests._researchplan import AcceptingPlanPolicy
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            with agent._handler_handoff():
                agent._carry_escalation_context(
                    "t2-conv", _PROMPT,
                    {"web_sources": list(_SOURCES),
                     "prior_answer": "the prior draft",
                     "feedback": "needs sources"})
                with patch("harness.jev_policy.policy_for",
                           return_value=AcceptingPlanPolicy()), \
                        patch("harness.web.search_web",
                              side_effect=AssertionError(
                                  "the carried lane must not re-search")), \
                        patch("harness.web.fetch_url",
                              return_value={"url": "https://a.test/0",
                                            "title": "result 0",
                                            "text": "snippet 0"}), \
                        patch("harness.conversation_lifecycle.chat_routed",
                              return_value=(200, self._REPLY)) as routed, \
                        patch("harness.conversation_lifecycle.governor_for",
                              return_value=(None, MagicMock())), \
                        patch("harness.conversation_lifecycle.ledger_for",
                              return_value=MagicMock()), \
                        patch.object(
                            agent, "_gather_web_context",
                            side_effect=AssertionError(
                                "carried sources replace the gather")):
                    result = agent._handle_conversation(
                        _PROMPT, "t2-conv", web=True)
            messages = routed.call_args[1]["messages"]
        system = "\n\n".join(m["content"] for m in messages
                             if m["role"] == "system")
        self.assertEqual(result["response"], "continued answer")
        self.assertEqual(
            [s["url"] for s in result["web_sources"] if s.get("ok")],
            ["https://a.test/0"])
        self.assertIn("Retained from the escalating lane", system)
        self.assertIn("the prior draft", system)
        self.assertIn("needs sources", system)


class EditEscalationRecordingTests(unittest.TestCase):
    """F2 at the plan lane's door: _handle_edit records the escalation
    context on the run state and carries it into the tree, so a chat
    re-entry during the handling reuses it."""

    def test_handle_edit_records_and_carries_the_escalation_context(self):
        context = {"web_sources": list(_SOURCES),
                   "prior_answer": "the prior draft",
                   "feedback": "needs sources"}
        state = {"request_id": "req-t2-edit", "status": "complete",
                 "data": {"result": {"status": "ok",
                                     "response": "already terminal"}},
                 "usage": {"known_cost": 0.0}}
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            with agent._handler_handoff():
                with patch("harness.edit_lifecycle.ledger_for",
                           return_value=MagicMock()):
                    result = agent._handle_edit(
                        _PROMPT, "t2-edit", auto_apply=True,
                        lifecycle_state=state, escalation_context=context)
                carried = agent._carried_escalation_context(
                    "t2-edit", _PROMPT)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(state["data"]["escalation_context"], context)
        self.assertEqual(carried, context)


if __name__ == "__main__":
    unittest.main()
