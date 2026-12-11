"""Issue #1118: the web-research loop defects (D1-D7) and the
capability-denial extension (P2/P3).

Each test pins one cured behavior; the defect-side expectations were
verified to fail on the pristine pin tree (3787c2f3) before the cure.
Hermetic throughout: stubbed reviewers, searches and fetches only.
"""
import unittest

from harness.web import apply_result_review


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


from harness.research_plan import ResearchPlan, execute_plan, propose_plan
from tests._researchplan import accepted_plan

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


import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.config import load_settings
from tests._researchplan import AcceptingPlanPolicy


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
    """D3: the capability note is attached only when evidence is."""

    _RESULTS = [{"title": "Bound moved", "url": "https://e.example/a",
                 "snippet": "zero-free region extended"}]

    def test_no_evidence_gets_the_plain_note_not_the_capability_note(self):
        system = _conversation_system_prompt(
            _ExcludingPolicy(), list(self._RESULTS))
        self.assertNotIn("Web tools ARE attached this run", system)
        self.assertIn("no web evidence is attached", system)
        # The D1 marker's disclosure rides along in the evidence block.
        self.assertIn("admitted 0", system)

    def test_admitted_evidence_gets_the_capability_note(self):
        system = _conversation_system_prompt(
            _AdmittingPolicy(), list(self._RESULTS))
        self.assertIn("Web tools ARE attached this run", system)
        self.assertNotIn("no web evidence is attached", system)


import json as _json

from harness.jev_policy import policy_for
from harness.spend import SpendGovernor
from tests._fake import FakeTransport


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


if __name__ == "__main__":
    unittest.main()
