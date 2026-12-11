"""Issue #1118: the web-research loop defects (D1-D7) and the
capability-denial extension (P2/P3).

Each test pins one cured behavior; the defect-side expectations were
verified to fail on the pristine pin tree (3787c2f3) before the cure.
Hermetic throughout: stubbed reviewers, searches and fetches only.
"""
import unittest
from harness.web import apply_result_review
from harness.research_plan import ResearchPlan, execute_plan, propose_plan
from tests._researchplan import accepted_plan
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch
from harness.agent import AutonomousAgent
from harness.config import load_settings
from tests._researchplan import AcceptingPlanPolicy
import json as _json
from harness.jev_policy import policy_for
from harness.spend import SpendGovernor
from tests._fake import FakeTransport
from types import SimpleNamespace
from harness.conversation_lifecycle import ConversationLifecycleMixin
from harness.research_plan import approval_from_judgment, validate_plan




class _StubReviewer:
    """Duck-typed result reviewer: the admission rule is what is pinned."""

    keyed = True

    def __init__(self, verdicts, *, outage=False):
        self.verdicts = verdicts
        self.outage = outage
        self.calls = 0

    def evaluate_result_relevance(self, prompt, results, *, site, task_id):
        self.calls += 1
        if self.outage:
            return None, {"results": [], "outage": True,
                          "outage_reason": "stub outage", "cost": 0.0}
        return None, {"results": [
            {"verdict": v, "probability": 0.9 if v == "relevant" else 0.1,
             "reason": "stub"} for v in self.verdicts], "cost": 0.0}


def _search_sources(n=3):
    return [{"kind": "search", "ok": True, "evidence": "snippet",
             "url": f"https://a.test/{i}", "title": f"result {i}",
             "text": f"snippet {i}"} for i in range(n)]


class AllExcludedMarkerTests(unittest.TestCase):
    """D1: admission keeping 0 of N is a visible state, not an empty list."""

    def test_all_excluded_returns_a_marker_naming_the_found_set(self):
        policy = _StubReviewer(["rejected", "uncertain", "rejected"])
        out = apply_result_review("prompt", _search_sources(3), policy,
                                  site="web-results", task_id="t")
        self.assertEqual([s for s in out if s.get("ok")], [])
        markers = [s for s in out if s.get("review") == "all_excluded"]
        self.assertEqual(len(markers), 1)
        marker = markers[0]
        self.assertEqual(marker["gathered"], 3)
        self.assertEqual(marker["excluded"], 3)
        self.assertEqual([f["url"] for f in marker["found"]],
                         ["https://a.test/0", "https://a.test/1",
                          "https://a.test/2"])
        self.assertIn("admitted 0", marker["note"])

    def test_one_admission_means_no_marker(self):
        policy = _StubReviewer(["rejected", "relevant", "uncertain"])
        out = apply_result_review("prompt", _search_sources(3), policy,
                                  site="web-results", task_id="t")
        self.assertEqual(len([s for s in out if s.get("ok")]), 1)
        self.assertEqual(
            [s for s in out if s.get("review") == "all_excluded"], [])

    def test_an_outage_keeps_its_own_marker_not_the_all_excluded_one(self):
        policy = _StubReviewer([], outage=True)
        out = apply_result_review("prompt", _search_sources(2), policy,
                                  site="web-results", task_id="t")
        self.assertEqual([s for s in out if s.get("review") == "outage"],
                         [out[-1]])
        self.assertEqual(
            [s for s in out if s.get("review") == "all_excluded"], [])



_RESEARCH_PROMPT = (
    "please research the newest results in my field from the past "
    "six months and list the major ones with their impacts")


class TwoStepPlanTests(unittest.TestCase):
    """D2: URL-less research plans fetch the top result pages."""

    def test_urlless_plan_declares_the_fetch_step(self):
        plan, why = propose_plan(_RESEARCH_PROMPT, request_id="req-d2")
        self.assertIsNotNone(plan, why)
        self.assertEqual(plan.fetch_top, 2)
        self.assertIn("fetch", plan.capabilities)
        clone = ResearchPlan.from_payload(plan.payload())
        self.assertIsNotNone(clone)
        self.assertEqual(clone.fetch_top, 2)
        self.assertEqual(clone.hash(), plan.hash())

    def test_without_fetch_capability_the_plan_stays_search_only(self):
        plan, why = propose_plan(_RESEARCH_PROMPT, request_id="req-d2",
                                 capabilities=("search",))
        self.assertIsNotNone(plan, why)
        self.assertEqual(plan.fetch_top, 0)

    def test_a_named_url_plan_gains_no_derived_fetch_step(self):
        plan, why = propose_plan(
            "please read https://a.test/paper and summarize it",
            request_id="req-d2")
        self.assertIsNotNone(plan, why)
        self.assertEqual(plan.fetch_top, 0)

    def test_execution_fetches_top_pages_inside_the_source_budget(self):
        plan, approval = accepted_plan(_RESEARCH_PROMPT, request_id="req-d2")
        searches = []

        def search_fn(query):
            searches.append(query)
            return [{"url": f"https://a.test/{i}", "title": f"t{i}",
                     "snippet": f"snippet {i}"} for i in range(3)]

        def fetch_fn(url):
            return {"url": url, "title": "page " + url.rsplit("/", 1)[-1],
                    "text": "full page text for " + url}

        execution = execute_plan(
            plan, approval, request_id="req-d2", prompt=_RESEARCH_PROMPT,
            capabilities=("search", "fetch"),
            search_fn=search_fn, fetch_fn=fetch_fn)
        self.assertEqual(execution.state, "executed")
        self.assertEqual(execution.search_calls, 1)
        self.assertEqual(execution.fetch_calls, 2)
        self.assertLessEqual(len(execution.sources), plan.max_sources)
        fetched = [s for s in execution.sources if s.get("kind") == "fetch"]
        self.assertEqual(len(fetched), 2)
        self.assertTrue(all(s["text"].startswith("full page text")
                            for s in fetched))
        # Derived fetches earn admission in review; they are not pinned.
        self.assertTrue(all(not s.get("pinned") for s in fetched))
        snippets = [s for s in execution.sources if s.get("kind") == "search"]
        self.assertEqual(len(snippets), 1)





class _ExcludingPolicy(AcceptingPlanPolicy):
    """Accepts the plan; the result reviewer admits nothing."""

    def evaluate_result_relevance(self, prompt, results, *, site, task_id):
        return None, {"results": [
            {"url": str(item.get("url") or ""), "verdict": "rejected",
             "probability": 0.05, "reason": "stub exclusion"}
            for item in results], "cost": 0.0}


class _AdmittingPolicy(AcceptingPlanPolicy):
    pass


def _conversation_system_prompt(policy, results):
    reply = {"choices": [{"message": {"content": "answer"}}],
             "usage": {"cost": 0.0}}
    with tempfile.TemporaryDirectory() as tmp:
        agent = AutonomousAgent(settings=load_settings(),
                                root_dir=Path(tmp), history_dir=Path(tmp))
        with patch("harness.jev_policy.policy_for", return_value=policy), \
             patch("harness.web.search_web", return_value=results), \
             patch("harness.web.fetch_url",
                   return_value={"url": results[0]["url"], "title": "T",
                                 "text": "page body"}), \
             patch("harness.conversation_lifecycle.chat_routed",
                   return_value=(200, reply)) as routed, \
             patch("harness.conversation_lifecycle.governor_for",
                   return_value=(None, MagicMock())), \
             patch("harness.conversation_lifecycle.ledger_for",
                   return_value=MagicMock()):
            agent._handle_conversation(
                "search for the riemann bound", "d3-sid", web=True,
                lifecycle_state=None)
            messages = routed.call_args[1]["messages"]
    return "\n\n".join(m["content"] for m in messages
                       if m["role"] == "system")


class CapabilityNoteTests(unittest.TestCase):
    """D3: an empty evidence set earns the no-evidence rider, stated in
    the same prompt as the capability note it qualifies."""

    _RESULTS = [{"title": "Bound moved", "url": "https://e.example/a",
                 "snippet": "zero-free region extended"}]

    def test_no_evidence_gets_the_rider_after_the_capability_note(self):
        system = _conversation_system_prompt(
            _ExcludingPolicy(), list(self._RESULTS))
        # The tools WERE attached: the capability note stays (dropping it
        # revived the denial incident TestWebCapabilityDisclosure pins).
        self.assertIn("Web tools ARE attached this run", system)
        # But the prompt must not claim evidence that is not attached:
        # the no-evidence rider states the true outcome in the same prompt.
        self.assertIn("No web evidence is attached", system)
        # The D1 marker's disclosure rides along in the evidence block.
        self.assertIn("admitted 0", system)

    def test_admitted_evidence_gets_the_capability_note_alone(self):
        system = _conversation_system_prompt(
            _AdmittingPolicy(), list(self._RESULTS))
        self.assertIn("Web tools ARE attached this run", system)
        self.assertNotIn("No web evidence is attached", system)





class _AnswerTransport:
    def __init__(self):
        self.calls = []

    def post(self, url, key, payload, timeout=45):
        self.calls.append(payload)
        return 200, {
            "model": "jev-test",
            "answers": {
                "answer_sufficient": {"type": "noul", "noul": 0.9},
                "iteration_required": {"type": "noul", "noul": 0.05},
                "plan_required": {"type": "noul", "noul": 0.05},
            },
            "usage": {"input_tokens": 50, "output_tokens": 3},
        }


class JudgeContextTests(unittest.TestCase):
    """D6: the sufficiency judge reads the full retained context."""

    def test_retained_context_beyond_2400_chars_reaches_the_judge(self):
        transport = _AnswerTransport()
        settings = load_settings({"jev_api_key": "jev-key"})
        governor = SpendGovernor(FakeTransport(), "sk-test", max_cost=0.50)
        policy = policy_for(settings, transport=transport, governor=governor)
        context = ("brief " + "x" * 4400 + " EVIDENCE-TAIL-MARKER "
                   + "y" * 400)
        self.assertGreater(len(context), 2400)
        policy.evaluate_answer("question", "candidate answer", context,
                               site="answer", task_id="d6")
        payload_text = _json.dumps(transport.calls[0])
        self.assertIn("EVIDENCE-TAIL-MARKER", payload_text)


def _policy_fns():
    # Imported lazily so the pristine tree (where these helpers do not
    # exist) fails these tests individually instead of at module import.
    from harness.chat_policy import (evidence_state_statement,
                                     find_retrieval_denial)
    return evidence_state_statement, find_retrieval_denial


_OWNER_DENIAL = ("I have no way to look up or retrieve that information "
                 "in this session.")


class RetrievalDenialUnitTests(unittest.TestCase):
    """P2/P3 primitives: denial detection and the honest state statement."""

    def test_the_owner_sentence_is_a_retrieval_denial(self):
        self.assertEqual(_policy_fns()[1](_OWNER_DENIAL), _OWNER_DENIAL)
        self.assertIsNotNone(_policy_fns()[1](
            "I don't have internet access, so I cannot check."))
        self.assertIsNotNone(_policy_fns()[1](
            "I can't look up current prices."))

    def test_a_substantive_answer_is_not_a_denial(self):
        answer = ("The unproven megatheorems usually listed are the Riemann "
                  "hypothesis, P versus NP, and the Hodge conjecture; each "
                  "has a precise statement and a large partial-results "
                  "literature.")
        self.assertIsNone(_policy_fns()[1](answer))

    def test_statement_names_admitted_sources(self):
        statement = _policy_fns()[0](
            [{"kind": "search", "ok": True, "title": "Paper A",
              "url": "https://e.example/a"}])
        self.assertIn("1 source(s) were admitted", statement)
        self.assertIn("https://e.example/a", statement)

    def test_statement_names_the_all_excluded_state(self):
        statement = _policy_fns()[0]([{
            "kind": "reviewer", "ok": False, "review": "all_excluded",
            "gathered": 3, "excluded": 3,
            "found": [{"title": "R0", "url": "https://a.test/0"}],
            "note": "n"}])
        self.assertIn("gathered 3 result(s)", statement)
        self.assertIn("admitted 0", statement)
        self.assertIn("https://a.test/0", statement)

    def test_statement_names_an_outage_and_an_empty_run(self):
        outage = _policy_fns()[0]([{
            "kind": "reviewer", "ok": False, "review": "outage",
            "note": "reviewer unavailable"}])
        self.assertIn("reviewer unavailable", outage)
        empty = _policy_fns()[0]([])
        self.assertIn("no usable results", empty)


def _conversation_result(policy, results, reply_text):
    reply = {"choices": [{"message": {"content": reply_text}}],
             "usage": {"cost": 0.0}}
    with tempfile.TemporaryDirectory() as tmp:
        agent = AutonomousAgent(settings=load_settings(),
                                root_dir=Path(tmp), history_dir=Path(tmp))
        with patch("harness.jev_policy.policy_for", return_value=policy), \
             patch("harness.web.search_web", return_value=results), \
             patch("harness.web.fetch_url",
                   return_value={"url": results[0]["url"], "title": "T",
                                 "text": "page body"}), \
             patch("harness.conversation_lifecycle.chat_routed",
                   return_value=(200, reply)), \
             patch("harness.conversation_lifecycle.governor_for",
                   return_value=(None, MagicMock())), \
             patch("harness.conversation_lifecycle.ledger_for",
                   return_value=MagicMock()):
            return agent._handle_conversation(
                "search for the riemann bound", "p2-sid", web=True,
                lifecycle_state=None)


class ConversationDenialCatchTests(unittest.TestCase):
    """P2/P3, conversation lane: a denial is not the turn's answer."""

    _RESULTS = [{"title": "Bound moved", "url": "https://e.example/a",
                 "snippet": "zero-free region extended"}]

    def test_a_bare_denial_is_replaced_by_the_retrieval_state(self):
        result = _conversation_result(
            _ExcludingPolicy(), list(self._RESULTS), _OWNER_DENIAL)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("defer_reason", result)
        self.assertNotIn("I have no way to look up", result["response"])
        self.assertIn("admitted 0", result["response"])
        self.assertIn("that claim is incorrect", result["response"])

    def test_a_caveat_inside_a_delivered_answer_is_untouched(self):
        # #543's line: the denial sentence rides inside substantive content.
        answer = ("I can't look up live values, but the standard list is: "
                  + " ".join(
                      f"item{i} concerns a major open problem with a precise "
                      f"statement and decades of partial progress."
                      for i in range(6)))
        result = _conversation_result(
            _AdmittingPolicy(), list(self._RESULTS), answer)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["response"], answer)



_ALL_EXCLUDED = [{
    "kind": "reviewer", "ok": False, "review": "all_excluded",
    "gathered": 2, "excluded": 2,
    "found": [{"title": "R0", "url": "https://a.test/0"},
              {"title": "R1", "url": "https://a.test/1"}],
    "note": "web search gathered 2 result(s); the evidence reviewer "
            "admitted 0"}]


def _hourglass_result(answer_text, web_sources, *, rounds=1):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = load_settings()
        settings.allow_escalation = False
        agent = AutonomousAgent(settings=settings, root_dir=root,
                                history_dir=root)
        resp = {"choices": [{"message": {"content": answer_text},
                             "finish_reason": "stop"}],
                "usage": {"cost": 0.0}}
        envelope = {"native": True, "verdict": "iteration_required",
                    "confidence": {"observed": 0.4, "supported": 0.4,
                                   "passed": False},
                    "supported": 0.4, "is_fallback": False}
        policy = MagicMock()
        policy.evaluate_answer.return_value = (MagicMock(), {"cost": 0.0})
        context = ("context", {}, SimpleNamespace(estimated_tokens=10),
                   list(web_sources))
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
                session_id="d4-sid", web=True, max_rounds=rounds,
                request_preflight={"source": "test", "choice": "direct",
                                    "native": False, "cost": 0.0})
        return result, routed


class HourglassEvidenceDeferTests(unittest.TestCase):
    """D4: an evidence-empty deferral ends the run honestly, no escalation."""

    def test_evidence_empty_deferral_is_terminal_not_a_loop(self):
        answer = ("I cannot settle this yet.\n\n"
                  "HARNESS_DEFER: no web evidence was admitted to verify "
                  "the current results")
        result, _routed = _hourglass_result(answer, _ALL_EXCLUDED)
        self.assertEqual(result.get("stop_reason"),
                         "evidence_empty_deferral")
        self.assertEqual(result["evidence_state"]["admitted"], 0)
        self.assertTrue(result["evidence_state"]["retrieval_ran"])
        self.assertIn("admitted 0", result["response"])
        self.assertNotIn("HARNESS_DEFER", result["response"])

    def test_a_terminal_denial_is_replaced_by_the_retrieval_state(self):
        result, _routed = _hourglass_result(_OWNER_DENIAL, _ALL_EXCLUDED)
        self.assertEqual(result.get("stop_reason"),
                         "capability_denial_caught")
        self.assertNotIn("I have no way to look up", result["response"])
        self.assertIn("that claim is incorrect", result["response"])
        self.assertIn("admitted 0", result["response"])




class HandoffBudgetTests(unittest.TestCase):
    """D5: a request tree has a cumulative handoff budget and signatures."""

    def _agent(self):
        return ConversationLifecycleMixin()

    def test_total_budget_binds_sequential_handoffs_inside_one_tree(self):
        agent = self._agent()
        limit = agent._HANDLER_HANDOFF_TOTAL_LIMIT
        with agent._handler_handoff():
            for _ in range(limit - 1):
                with agent._handler_handoff():
                    pass
                # Depth restored on exit; the tree's total is not.
                self.assertEqual(agent._handler_handoff_depth(), 1)
            self.assertEqual(agent._handler_handoff_total(), limit)
            self.assertFalse(agent._handler_handoff_allowed())
            self.assertTrue(agent._handoff_suppressed("plan_lane"))
        # The tree closed with the outer handoff: a fresh tree re-opens
        # with a fresh budget.
        self.assertTrue(agent._handler_handoff_allowed())
        with agent._handler_handoff():
            self.assertEqual(agent._handler_handoff_total(), 1)

    def test_a_repeat_signature_is_suppressed_inside_the_budget(self):
        agent = self._agent()
        signature = agent._handoff_signature("hourglass", "same prompt",
                                             "same reason")
        other = agent._handoff_signature("hourglass", "same prompt",
                                         "another reason")
        with agent._handler_handoff():
            self.assertFalse(agent._handoff_suppressed(
                "hourglass", signature=signature))
            self.assertTrue(agent._handoff_suppressed(
                "hourglass", signature=signature))
            self.assertFalse(agent._handoff_suppressed(
                "hourglass", signature=other))
        # A new tree forgets the old tree's signatures.
        with agent._handler_handoff():
            self.assertFalse(agent._handoff_suppressed(
                "hourglass", signature=signature))


class DeclinedRouteCycleTests(unittest.TestCase):
    """D5: the fallback lattice's hourglass leg cannot re-enter forever."""

    def test_the_second_identical_declined_route_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=load_settings(),
                                    root_dir=root, history_dir=root)
            hourglass_calls = []

            def hourglass_stub(prompt, **kwargs):
                # The loop shape: the hourglass's own decline routes the
                # request straight back through the declined-request leg.
                hourglass_calls.append(prompt)
                if len(hourglass_calls) < 3:
                    return agent._route_declined_request(
                        prompt, "d5-sid",
                        reason="the declined request names a retrievable "
                               "target")
                return {"status": "hourglass-stub"}

            with patch.object(agent, "_implied_request_workflow",
                              return_value=None), \
                 patch.object(agent, "_live_jev_available",
                              return_value=True), \
                 patch.object(agent, "run_hourglass_request",
                              side_effect=hourglass_stub), \
                 patch.object(agent, "_run_fallback_conversation",
                              return_value={"status": "fallback"}) as fb:
                result = agent._route_declined_request(
                    "list the newest results in my field", "d5-sid",
                    reason="the declined request names a retrievable target")
            # The repeat signature stops the re-entry inside one tree: the
            # hourglass ran once, and the cycle ends in the conversation
            # lane instead of handing off again.
            self.assertEqual(result["status"], "fallback")
            self.assertEqual(len(hourglass_calls), 1)
            self.assertEqual(fb.call_count, 1)


class EvidenceReuseTests(unittest.TestCase):
    """D7: gathered+reviewed evidence is reused inside one request tree."""

    def test_an_identical_intake_reuses_the_first_gather(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=load_settings(),
                                    root_dir=root, history_dir=root)
            plan, approval = accepted_plan("what is new?")
            calls = []

            def gather(prompt, **kwargs):
                calls.append(prompt)
                return [{"kind": "search", "ok": True,
                         "url": "https://e.example/a", "title": "A",
                         "text": "evidence body"}]

            def intake(session_id):
                return agent._hourglass_request_context(
                    "what is new?", web=True, plan=plan, approval=approval,
                    request_id="req-1", session_id=session_id)

            with patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch.object(agent, "_gather_web_context",
                              side_effect=gather):
                first = intake("d7-sid")
                second = intake("d7-sid")
                other_session = intake("d7-other")
            self.assertEqual(len(calls), 2)
            self.assertEqual(first[3], second[3])
            self.assertEqual(len(other_session[3]), 1)
            # A new request scope re-gathers even for an identical intake.
            agent._web_evidence_scope_value = int(
                getattr(agent, "_web_evidence_scope_value", 0) or 0) + 1
            with patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch.object(agent, "_gather_web_context",
                              side_effect=gather):
                intake("d7-sid")
            self.assertEqual(len(calls), 3)

    def test_a_failed_gather_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=load_settings(),
                                    root_dir=root, history_dir=root)
            plan, approval = accepted_plan("what is new?")
            with patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch.object(agent, "_gather_web_context",
                              side_effect=RuntimeError("network down")) as g:
                for _ in range(2):
                    _ctx, _f, _b, sources = agent._hourglass_request_context(
                        "what is new?", web=True, plan=plan,
                        approval=approval, request_id="req-1",
                        session_id="d7-sid")
                    self.assertFalse(sources[0]["ok"])
            self.assertEqual(g.call_count, 2)


class DerivedFetchAttemptBudgetTests(unittest.TestCase):
    """Codex patrol r4884986151 (PR #1122): the derived-fetch loop is
    bounded by attempted distinct URLs, not by successful fetches."""

    def test_blocked_pages_do_not_extend_the_fetch_attempt_budget(self):
        plan, approval = accepted_plan(_RESEARCH_PROMPT, request_id="req-d2")
        self.assertEqual(plan.fetch_top, 2)
        attempts = []

        def search_fn(query):
            return [{"url": f"https://a.test/{i}", "title": f"t{i}",
                     "snippet": f"snippet {i}"} for i in range(4)]

        def fetch_fn(url):
            attempts.append(url)
            return {"url": url, "title": "blocked", "text": ""}

        execution = execute_plan(
            plan, approval, request_id="req-d2", prompt=_RESEARCH_PROMPT,
            capabilities=("search", "fetch"),
            search_fn=search_fn, fetch_fn=fetch_fn)
        # fetch_top approves two fetch ATTEMPTS; empty pages spend them
        # instead of walking the whole result list replacing failures.
        self.assertEqual(len(attempts), 2)
        self.assertEqual(execution.fetch_calls, 2)




class DerivedFetchCapabilityTests(unittest.TestCase):
    """Codex patrol r4884986156 (PR #1122): validate_plan accounts for
    the derived fetch step in both capability checks."""

    def _reapproved(self, plan):
        return approval_from_judgment(plan, {
            "decision": "accept", "native": True, "confidence": 0.9,
            "query_verdicts": [True] * len(plan.queries)})

    def _undeclared_plan(self):
        plan, _approval = accepted_plan(_RESEARCH_PROMPT,
                                        request_id="req-d2")
        payload = plan.payload()
        payload["capabilities"] = ["search"]
        undeclared = ResearchPlan.from_payload(payload)
        self.assertIsNotNone(undeclared)
        return undeclared

    def test_a_plan_that_fetches_must_declare_fetch(self):
        undeclared_plan = self._undeclared_plan()
        check = validate_plan(
            undeclared_plan, request_id="req-d2", prompt=_RESEARCH_PROMPT,
            capabilities=("search", "fetch"),
            approval=self._reapproved(undeclared_plan))
        self.assertFalse(check.ok)
        self.assertEqual(check.code, "capability_undeclared")

    def test_a_search_only_lane_cannot_validate_a_fetching_plan(self):
        plan, approval = accepted_plan(_RESEARCH_PROMPT,
                                       request_id="req-d2")
        check = validate_plan(
            plan, request_id="req-d2", prompt=_RESEARCH_PROMPT,
            capabilities=("search",), approval=approval)
        self.assertFalse(check.ok)
        self.assertEqual(check.code, "capability_missing")

    def test_an_undeclared_plan_never_reaches_fetch_at_execution(self):
        undeclared_plan = self._undeclared_plan()
        fetch_calls = []

        def fetch_fn(url):
            fetch_calls.append(url)
            return {"url": url, "title": "page", "text": "body"}

        execution = execute_plan(
            undeclared_plan, self._reapproved(undeclared_plan),
            request_id="req-d2", prompt=_RESEARCH_PROMPT,
            capabilities=("search", "fetch"),
            search_fn=lambda q: [{"url": "https://a.test/0", "title": "t",
                                  "snippet": "s"}],
            fetch_fn=fetch_fn)
        self.assertNotEqual(execution.state, "executed")
        self.assertEqual(fetch_calls, [])


if __name__ == "__main__":
    unittest.main()
