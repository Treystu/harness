"""Issue #1136, tranche T3 (F4+F7): the unreachable-evidence exit.

F7: a question whose target is the product's own local layout (where
the log files live, the install folder) cannot be settled by web
search. The route no longer turns web on for it, however the route
was proposed; the lane answers from product knowledge.

F4: when the sufficiency reviewer's named gap is evidence the lane
cannot obtain, more rounds cannot help -- the evidence set is fixed
at intake. The loop now terminates with the run's answer labeled
unverified (the evidence-state statement form when retrieval ran),
with no further rounds and no plan-lane escalation. The #1118/#1122
protections are untouched: a retrieval denial in the current answer
is never this exit (the in-loop correction owns it), and an improving
sufficiency keeps iterating.

Hermetic throughout: stubbed transports and reviewers only.
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.chat_policy import is_product_local_request
from harness.config import load_settings


_SOURCES = [{"kind": "search", "ok": True, "url": "https://a.test/0",
             "title": "result 0", "text": "snippet 0"}]
_OWNER_QUESTION = (
    "can you help me audit a local program? I want to ensure it's setup "
    "appropriately - please help me find the folder that contains the "
    "logs - it's freebuff for windows, where can I find the log files?")
_EVIDENCE_REASONS = ["the local filesystem evidence is not available "
                     "to verify this"]


class ProductLocalClassifierTests(unittest.TestCase):
    """F7: both signals (host + layout) are required."""

    def test_the_owner_question_is_product_local(self):
        self.assertTrue(is_product_local_request(_OWNER_QUESTION))

    def test_layout_questions_about_the_product_are_product_local(self):
        self.assertTrue(is_product_local_request(
            "where is the harness config file on windows?"))
        self.assertTrue(is_product_local_request(
            "how do I find the freebuff install folder?"))

    def test_one_signal_alone_is_not_enough(self):
        self.assertFalse(is_product_local_request(
            "what are the newest results in my field?"))
        self.assertFalse(is_product_local_request(
            "research the latest harness release notes"))
        self.assertFalse(is_product_local_request(
            "make a script that runs in windows to generate the image"))
        self.assertFalse(is_product_local_request(
            "what is the capital of France?"))
        self.assertFalse(is_product_local_request(""))


def _agent(root):
    settings = load_settings()
    settings.allow_escalation = False
    return AutonomousAgent(settings=settings, root_dir=root,
                           history_dir=root)


def _envelope(observed, reasons):
    return {"native": True, "verdict": "iteration_required",
            "confidence": {"observed": observed, "supported": observed,
                           "passed": False},
            "supported": observed, "is_fallback": False,
            "reasons": list(reasons)}


def _run(agent, prompt, *, answers, envelopes, rounds=3, web=True,
         preflight=None, edit_fake=None):
    """One hourglass run on the #1118 hermetic harness shape."""
    resps = [{"choices": [{"message": {"content": text},
                           "finish_reason": "stop"}],
              "usage": {"cost": 0.0}} for text in answers]
    policy = MagicMock()
    policy.evaluate_answer.return_value = (
        MagicMock(), {"cost": 0.0, "iteration_required": True})
    context = ("context", {}, SimpleNamespace(estimated_tokens=10),
               list(_SOURCES))
    patches = [
        patch("harness.hourglass_lifecycle.chat_routed",
              side_effect=[(200, r) for r in resps]),
        patch("harness.hourglass_lifecycle.policy_for",
              return_value=policy),
        patch("harness.hourglass_lifecycle.ledger_for",
              return_value=MagicMock()),
        patch("harness.hourglass_lifecycle.governor_for",
              return_value=(None, MagicMock())),
        patch.object(agent, "_jev_answer_envelope",
                     side_effect=list(envelopes)),
        patch.object(agent, "_research_plan_decision",
                     return_value=(None, object(), {"cost": 0.0})),
        patch.object(agent, "_hourglass_request_context",
                     return_value=context),
    ]
    if edit_fake is not None:
        patches.append(patch.object(agent, "_handle_edit",
                                    side_effect=edit_fake))
        patches.append(patch.object(agent, "_auto_escalation_armed",
                                    return_value=True))
    started = []
    for p in patches:
        started.append(p.start())
    try:
        result = agent.run_hourglass_request(
            prompt, session_id="t3-sid", web=web, max_rounds=rounds,
            request_preflight=preflight or {
                "source": "test", "choice": "direct",
                "native": False, "cost": 0.0})
    finally:
        for p in patches:
            p.stop()
    return result, started[0]


class ProductLocalRunTests(unittest.TestCase):
    """F7+F4: the owner's shape -- no search, one round, labeled answer."""

    def test_product_local_question_skips_search_and_exits_labeled(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            edits = []

            def fake_edit(*args, **kwargs):
                edits.append(kwargs)
                return {"status": "ok", "response": "plan lane"}

            captured = {}

            def capturing_context(prompt, **kwargs):
                captured.update(kwargs)
                return ("context", {},
                        SimpleNamespace(estimated_tokens=10), [])

            resp = {"choices": [{"message": {
                "content": "FreeBuff keeps its logs under the .freebuff "
                           "folder in your user profile."},
                "finish_reason": "stop"}], "usage": {"cost": 0.0}}
            envelope = _envelope(0.22, _EVIDENCE_REASONS)
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0, "iteration_required": True})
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
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 side_effect=capturing_context), \
                    patch.object(agent, "_handle_edit",
                                 side_effect=fake_edit), \
                    patch.object(agent, "_auto_escalation_armed",
                                 return_value=True):
                result = agent.run_hourglass_request(
                    _OWNER_QUESTION, session_id="t3-owner", web=True,
                    max_rounds=3,
                    request_preflight={"source": "test",
                                       "choice": "web-research",
                                       "native": True, "cost": 0.0})
        # F7: the web-research route was proposed and still not taken.
        self.assertFalse(captured.get("web"))
        # F4: one round only, no escalation, the answer delivered labeled.
        self.assertEqual(routed.call_count, 1)
        self.assertEqual(edits, [])
        self.assertEqual(result.get("stop_reason"), "unreachable_evidence")
        self.assertIn(".freebuff", result["response"])
        self.assertIn("Unverified:", result["response"])
        self.assertEqual(result["verification"]["status"], "unverified")

    def test_a_marked_answer_with_a_substantive_head_exits_labeled(self):
        # The answer carries a HARNESS_DEFER marker AFTER a substantive
        # head (>= 40 words): the exit keeps the head as the run's
        # answer and strips the marker tail -- the labeled answer the
        # owner reads never carries the defer marker itself.
        head = ("FreeBuff for Windows keeps its data and log files under "
                "the .freebuff folder inside your user profile, so on "
                "this machine that is the folder under your home "
                "directory, and the logs subfolder there holds the "
                "desktop app's session logs, update logs, and error "
                "reports from the local client.")
        self.assertGreaterEqual(len(head.split()), 40)
        answer = (head + "\n\nHARNESS_DEFER: the local filesystem "
                  "cannot be read from this lane to confirm the path.")
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            resp = {"choices": [{"message": {"content": answer},
                                 "finish_reason": "stop"}],
                    "usage": {"cost": 0.0}}
            envelope = _envelope(0.22, _EVIDENCE_REASONS)
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0, "iteration_required": True})
            context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                       [])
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
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    _OWNER_QUESTION, session_id="t3-marked", web=True,
                    max_rounds=3,
                    request_preflight={"source": "test",
                                       "choice": "web-research",
                                       "native": True, "cost": 0.0})
        self.assertEqual(routed.call_count, 1)
        self.assertEqual(result.get("stop_reason"), "unreachable_evidence")
        self.assertIn(".freebuff", result["response"])
        self.assertNotIn("HARNESS_DEFER:", result["response"])
        self.assertIn("Unverified:", result["response"])


class StalledEvidenceGapTests(unittest.TestCase):
    """F4: sufficiency that cannot move terminates the loop early."""

    def test_a_stalled_evidence_gap_exits_after_the_second_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            result, routed = _run(
                agent, "what are the newest results in my field?",
                answers=["first candidate", "second candidate"],
                envelopes=[_envelope(0.25, _EVIDENCE_REASONS),
                           _envelope(0.25, _EVIDENCE_REASONS)],
                rounds=3)
        self.assertEqual(routed.call_count, 2)
        self.assertEqual(result.get("stop_reason"), "unreachable_evidence")
        self.assertIn("second candidate", result["response"])
        self.assertIn("Unverified:", result["response"])
        self.assertIn("1 source(s) were admitted", result["response"])

    def test_an_improving_sufficiency_keeps_iterating_to_a_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(Path(tmp))
            passing = {"native": True, "verdict": "pass",
                       "confidence": {"observed": 0.95, "supported": 0.95,
                                      "passed": True},
                       "supported": 0.95, "is_fallback": False,
                       "reasons": []}
            resps = [{"choices": [{"message": {"content": text},
                                   "finish_reason": "stop"}],
                      "usage": {"cost": 0.0}}
                     for text in ("first", "second", "third")]
            policy = MagicMock()
            policy.evaluate_answer.side_effect = [
                (MagicMock(), {"cost": 0.0, "iteration_required": True}),
                (MagicMock(), {"cost": 0.0, "iteration_required": True}),
                (MagicMock(), {"cost": 0.0})]
            context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                       list(_SOURCES))
            with patch("harness.hourglass_lifecycle.chat_routed",
                       side_effect=[(200, r) for r in resps]) as routed, \
                    patch("harness.hourglass_lifecycle.policy_for",
                          return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, MagicMock())), \
                    patch.object(agent, "_jev_answer_envelope",
                                 side_effect=[
                                     _envelope(0.2, _EVIDENCE_REASONS),
                                     _envelope(0.5, _EVIDENCE_REASONS),
                                     passing]), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what are the newest results in my field?",
                    session_id="t3-improve", web=True, max_rounds=3,
                    request_preflight={"source": "test", "choice": "direct",
                                       "native": False, "cost": 0.0})
        self.assertEqual(routed.call_count, 3)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["response"], "third")
        self.assertNotEqual(result.get("stop_reason"),
                            "unreachable_evidence")


if __name__ == "__main__":
    unittest.main()


class ProductLocalResearchOverrideTests(unittest.TestCase):
    """Codex disposition (#1136 c.7759893040), threads 4936624510 /
    4936670342: the two-signal substring classifier marked explicitly
    requested public research as product-local and forced web=False.
    An explicit external-research instruction now defeats the
    classification; the owner's local-layout question is unchanged."""

    def test_codex_examples_are_not_product_local(self):
        self.assertFalse(is_product_local_request(
            "Find current Codebuff release notes for macOS"))
        self.assertFalse(is_product_local_request(
            "Search the web for the latest Harness installation "
            "instructions for Windows"))

    def test_owner_q1_stays_product_local(self):
        self.assertTrue(is_product_local_request(
            "can you help me audit a local program? I want to ensure "
            "it's setup appropriately - please help me find the folder "
            "that contains the logs - it's freebuff for windows, where "
            "can I find the log files?"))

    def test_currency_term_without_a_research_verb_stays_local(self):
        self.assertTrue(is_product_local_request(
            "where are the latest harness logs on my machine?"))

    def test_lookup_phrasing_defeats_locality(self):
        self.assertFalse(is_product_local_request(
            "look up the current harness version for windows"))
