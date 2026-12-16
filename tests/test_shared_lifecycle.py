"""Behavior checks for the typed lifecycle across each task lane."""
import tempfile
import time
import json
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.errors import HarnessError, ProviderUsageUnknown, ToolCancelled
from harness.history import (
    CHAT_CHECKPOINT_SCHEMA,
    load_chat_checkpoint,
    save_chat_checkpoint,
)
from harness.lifecycle import (
    LifecycleCoordinator,
    adapter_for,
    validate_lifecycle_state,
)
from harness import provision as pv
from harness import provision_approval as ppa
from harness.jev_policy import JevPolicy
from harness.ledger import AutonomyLedger
from harness.server import run_driver_task
from tests.test_provision import FakeRunner, fake_which


def _settings():
    settings = load_settings()
    settings.jev_api_key = None
    settings.jev_disabled = True
    settings.allow_escalation = False
    settings.hourglass_confirm = False
    settings.hourglass_isolate = False
    settings.hourglass_parallel = False
    return settings


class TypedLifecycleContractTests(unittest.TestCase):
    def test_parallel_effect_receipts_are_serialized_and_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = coordinator.begin("auto_edit", "parallel-edit", "edit files")
            worker_count = 12

            def record_effect(index):
                effect_id = f"edit:{index}"
                action, _ = coordinator.begin_effect(
                    state, effect_id, "edit.apply",
                    approval_state={"required": True})
                if action != "run":
                    return action
                coordinator.complete_effect(
                    state, effect_id, {"node": index, "status": "ok"})
                return "completed"

            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                results = list(pool.map(record_effect, range(worker_count)))

            reloaded = coordinator.load("parallel-edit")
            self.assertEqual(results, ["completed"] * worker_count)
            self.assertEqual(
                set(reloaded["execution"]["effects"]),
                {f"edit:{index}" for index in range(worker_count)})
            self.assertTrue(all(
                effect["status"] == "completed"
                for effect in reloaded["execution"]["effects"].values()))

    def test_terminal_transition_settles_unknown_provider_usage_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "chat").begin(
                "usage-terminal", "answer the question")
            coordinator.provider_started(state, "answer-call", 0.025)
            coordinator.finish(state, "complete", candidate="answer")
            saved = coordinator.load("usage-terminal")
            self.assertEqual(saved["usage"]["provider_calls"][
                "answer-call"]["status"], "unknown")
            self.assertEqual(saved["usage"]["unknown_liability"], 0.025)

            bad = dict(saved)
            bad["usage"] = dict(saved["usage"])
            bad["usage"]["provider_calls"] = {
                "answer-call": dict(saved["usage"]["provider_calls"]["answer-call"])}
            bad["usage"]["provider_calls"]["answer-call"]["status"] = "dispatched"
            with self.assertRaises(HarnessError):
                validate_lifecycle_state(bad)

    def test_unknown_provider_liability_is_not_charged_again_at_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "audit").begin(
                "usage-unknown", "audit the ledger")
            coordinator.provider_started(state, "review-call", 0.01)
            coordinator.interrupt(
                state, ProviderUsageUnknown("usage response lost",
                                            reserved_cost=0.01),
                call_id="review-call")
            coordinator.finish(state, "complete", result={"status": "ok"})
            saved = coordinator.load("usage-unknown")
            self.assertEqual(saved["usage"]["unknown_liability"], 0.01)
            self.assertEqual(saved["usage"]["provider_calls"][
                "review-call"]["status"], "unknown")

    def test_provider_call_reuses_receipts_and_retries_unknown_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "chat").begin(
                "provider-receipt", "answer the question")
            calls = []
            result = coordinator.provider_call(
                state, "jev-review", lambda: calls.append("first") or
                {"verdict": "pass"}, cost=lambda _value: 0.002)
            replay = coordinator.provider_call(
                state, "jev-review",
                lambda: calls.append("replayed") or {"verdict": "fail"})
            self.assertEqual(result, replay)
            self.assertEqual(calls, ["first"])

            self.assertTrue(coordinator.provider_started(
                state, "answer", 0.004))
            coordinator.interrupt(
                state, ProviderUsageUnknown(
                    "usage response lost", reserved_cost=0.004),
                call_id="answer")
            resumed = coordinator.resume("provider-receipt")
            retry_calls = []
            retried = coordinator.provider_call(
                resumed, "answer", lambda: retry_calls.append("retry") or
                {"answer": "recovered"}, cost=lambda _value: 0.003,
                retry_unknown=True)
            saved_retry = coordinator.provider_call(
                resumed, "answer",
                lambda: retry_calls.append("replayed") or {},
                retry_unknown=True)
            saved = coordinator.load("provider-receipt")
            self.assertEqual(retried, saved_retry)
            self.assertEqual(retry_calls, ["retry"])
            self.assertEqual(saved["usage"]["unknown_liability"], 0.004)
            self.assertEqual(saved["usage"]["known_cost"], 0.005)
            self.assertEqual(saved["usage"]["provider_calls"][
                "answer"]["status"], "unknown")
            self.assertEqual(saved["usage"]["provider_calls"][
                "answer:retry:1"]["status"], "completed")

    def test_malformed_provider_probabilities_abstain_without_invalid_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "audit").begin(
                "malformed-jev", "review the result")
            transition = coordinator.review(state, "bad-probability", {
                "verdict": "pass", "native": True,
                "supported": True, "confidence": float("nan"),
            })
            saved = coordinator.load("malformed-jev")
            self.assertEqual(transition.decision, "abstain")
            self.assertIsNone(saved["review"]["history"][0]["supported"])
            self.assertIsNone(saved["review"]["history"][0]["confidence"])

    def test_legacy_chat_reviews_are_reconstructed_as_typed_judgments(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = coordinator.adopt_chat_payload("legacy-chat", {
                "prompt": "Explain photosynthesis",
                "route": "hourglass",
                "status": "interrupted",
                "stage": "answer_review",
                "max_review_rounds": 3,
                # A legacy boolean threshold is invalid; adoption uses the
                # conservative default instead of treating True as numeric 1.
                "confidence_threshold": True,
                "rounds": [
                    "missing old review envelope",
                    {
                        "round": 2,
                        "jev": {
                            "native": True,
                            "verdict": "fail",
                            "confidence": {"observed": 0.82},
                            "supported": 0.81,
                            "answers": {
                                "iteration_required": False,
                                "plan_required": False,
                            },
                            "cost": 0.001,
                        },
                    },
                    {
                        "round": 3,
                        "native": False,
                        "confidence": True,
                        "supported": True,
                        "iteration_required": True,
                    },
                ],
            })

            self.assertEqual(state["review"]["max_rounds"], 3)
            self.assertEqual(state["review"]["rounds"], 2)
            self.assertEqual(
                [item["decision"] for item in state["review"]["history"]],
                ["pass", "revise"],
            )
            self.assertEqual(state["review"]["history"][0]["supported"], 0.82)
            self.assertIsNone(state["review"]["history"][1]["confidence"])
            self.assertIsNone(state["review"]["history"][1]["supported"])

    def test_lane_adapter_rejects_invalid_reviews_and_refuses_provider_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            adapter = adapter_for(coordinator, "chat")
            state = adapter.begin("provider-boundary", "answer safely")
            with self.assertRaisesRegex(HarnessError, "threshold"):
                adapter.review(
                    state, "bad-threshold", {"native": True},
                    confidence_threshold=True)

            invoked = []
            coordinator.provider_started(state, "in-flight")
            with self.assertRaisesRegex(HarnessError, "not replayed"):
                adapter.provider_call(
                    state, "in-flight", lambda: invoked.append("dispatch"),
                    retry_unknown=True)
            self.assertEqual(invoked, [])

            coordinator.interrupt(
                state, ProviderUsageUnknown("provider reply lost",
                                            reserved_cost=0.004),
                call_id="in-flight")
            resumed = adapter.resume("provider-boundary")
            with self.assertRaisesRegex(HarnessError, "not replayed"):
                adapter.provider_call(
                    resumed, "in-flight", lambda: invoked.append("retry"),
                    retry_unknown=False)
            self.assertEqual(invoked, [])

            race_state = adapter.begin("provider-race", "answer once")

            def concurrent_completion(_state, call_id):
                _state["usage"]["provider_calls"][call_id] = {
                    "status": "completed", "reserved_cost": 0.0,
                    "actual_cost": 0.001, "result": {"answer": "saved"},
                }
                return False

            with patch.object(coordinator, "provider_started",
                              side_effect=concurrent_completion):
                raced = adapter.provider_call(
                    race_state, "same-call", lambda: invoked.append("race"))
            self.assertEqual(raced, {"answer": "saved"})
            with patch.object(coordinator, "provider_started", return_value=False):
                with self.assertRaisesRegex(HarnessError, "not replayed"):
                    adapter.provider_call(
                        race_state, "unreserved", lambda: invoked.append("unreserved"))
            self.assertEqual(invoked, [])

    def test_lifecycle_rejects_non_boolean_resumable_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = coordinator.begin("chat", "bad-resume-marker", "answer")
            state["data"]["resumable"] = "yes"
            with self.assertRaisesRegex(HarnessError, "resumable state"):
                validate_lifecycle_state(state)

class SharedLaneBehaviorTests(unittest.TestCase):
    def test_chat_helpers_return_existing_terminal_and_recognize_only_bare_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), history_dir=Path(tmp))
            self.assertIsNone(agent._finish_chat_request(
                "missing-chat", {"status": "ok", "response": "done"}))
            self.assertTrue(agent._is_continue_command("Continue!"))
            self.assertFalse(agent._is_continue_command("continue with the tests"))

            state = agent.lifecycle.begin("chat", "terminal-chat", "say hello")
            agent.lifecycle.finish(state, "complete", candidate="Hello.")
            terminal = agent._finish_chat_request(
                "terminal-chat", {"status": "ok", "response": "Hello."})
            self.assertEqual(terminal["status"], "complete")
            self.assertEqual(terminal["candidate"], "Hello.")

    def test_chat_finalizer_does_not_finish_new_same_lane_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), history_dir=Path(tmp))
            original = agent.lifecycle.begin(
                "chat", "reused-session", "first request")
            replacement = agent.lifecycle.begin(
                "chat", "reused-session", "replacement request")

            result = agent._finish_chat_request(
                "reused-session", {"status": "ok", "response": "stale"},
                expected_request_id=original["request_id"])

            self.assertIsNone(result)
            saved = agent.lifecycle.load("reused-session")
            self.assertEqual(saved["request_id"], replacement["request_id"])
            self.assertEqual(saved["status"], "running")
            self.assertIsNone(saved["candidate"])

    def test_continuation_router_restores_legacy_chat_driver_and_provision_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=_settings(), history_dir=root)

            legacy_path = agent.lifecycle._path("legacy-hourglass", create=True)
            legacy_path.write_text(json.dumps({
                "schema": CHAT_CHECKPOINT_SCHEMA,
                "session_id": "legacy-hourglass",
                "route": "hourglass", "status": "interrupted",
                "stage": "answer_review", "prompt": "Summarize this project",
                "answer": "A saved partial answer.",
            }), encoding="utf-8")
            with patch.object(agent, "run_hourglass_request",
                              return_value={"status": "ok"}) as hourglass:
                result = agent.run_prompt(
                    "continue", session_id="legacy-hourglass")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(
                hourglass.call_args.kwargs["resume_state"]["route"],
                "hourglass")

            for lane, handler_name in (
                    ("provisioning", "_handle_provision"),
                    ("driver", "_handle_driver_task")):
                session_id = f"resume-{lane}"
                state = adapter_for(agent.lifecycle, lane).begin(
                    session_id, f"continue {lane}")
                agent.lifecycle.interrupt(state, ToolCancelled("interrupted"))
                with patch.object(agent, handler_name,
                                  return_value={"status": "ok", "intent": lane}) as handler:
                    resumed_result = agent.run_prompt(
                        "continue", session_id=session_id)
                self.assertEqual(resumed_result["intent"], lane)
                self.assertEqual(
                    handler.call_args.kwargs["lifecycle_state"]["lane"], lane)

    def test_hourglass_review_continuation_reuses_answer_and_saved_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=_settings(), history_dir=root)
            prompt = "What is 2 + 2?"
            agent.lifecycle.begin(
                "chat", "hourglass-resume", prompt, stage="strategy",
                data={"route": "simple-answer"})
            policy = MagicMock()
            policy.evaluate_request_workflow.return_value = (
                SimpleNamespace(
                    answers={"workflow_tier": {"choice": "answer"}},
                    is_fallback=False),
                {"cost": 0.0},
            )
            review_calls = []

            def review_once(*_args, **_kwargs):
                review_calls.append("review")
                if len(review_calls) == 1:
                    raise ToolCancelled("review interrupted after dispatch")
                return (
                    SimpleNamespace(verdict="pass", is_fallback=False,
                                     confidence=0.95),
                    {"cost": 0.001, "answer_sufficient": 0.95,
                     "iteration_required": False, "plan_required": False},
                )

            policy.evaluate_answer.side_effect = review_once
            brief = SimpleNamespace(estimated_tokens=5)
            answer_calls = []
            envelope = {
                "native": True, "is_fallback": False, "verdict": "pass",
                "confidence": {"observed": 0.95}, "supported": 0.95,
                "reasons": [],
            }
            preflight = {
                "source": "simple_strategy", "choice": "direct_answer",
                "native": False, "cost": 0.0,
            }
            with patch("harness.hourglass_lifecycle.governor_for",
                       return_value=("key", MagicMock())), \
                 patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch("harness.hourglass_lifecycle.policy_for",
                       return_value=policy), \
                 patch.object(agent, "_hourglass_request_context",
                              return_value=("retained context", {}, brief, [])) as context, \
                 patch.object(agent, "_hourglass_answer_once",
                              side_effect=lambda *_a, **_k: (
                                  answer_calls.append("answer") or {
                                      "answer": "2 + 2 = 4", "model": "cheap",
                                      "cost": 0.002,
                                  })), \
                 patch.object(agent, "_jev_answer_envelope",
                              return_value=envelope):
                with self.assertRaises(ToolCancelled):
                    agent.run_hourglass_request(
                        prompt, session_id="hourglass-resume", max_rounds=1,
                        request_preflight=preflight)

                interrupted = agent.lifecycle.load("hourglass-resume")
                self.assertEqual(interrupted["status"], "interrupted")
                self.assertEqual(interrupted["lane"], "chat")
                self.assertEqual(interrupted["candidate"], "2 + 2 = 4")
                self.assertEqual(interrupted["execution"]["effects"], {})

                result = agent.run_prompt(
                    "continue", session_id="hourglass-resume")

            saved = agent.lifecycle.load("hourglass-resume")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["response"], "2 + 2 = 4")
            self.assertEqual(answer_calls, ["answer"])
            self.assertEqual(context.call_count, 1)
            self.assertEqual(review_calls, ["review", "review"])
            self.assertEqual(saved["status"], "complete")
            self.assertEqual(saved["candidate"], "2 + 2 = 4")
            self.assertTrue(any(key.endswith(":retry:1") for key in
                                saved["usage"]["provider_calls"]))

    def test_hourglass_restores_legacy_checkpoint_after_corrupt_typed_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=_settings(), history_dir=root)
            session_id = "legacy-hourglass-restore"
            prompt = "What is 2 + 2?"
            agent.lifecycle._path(session_id, create=True).write_text(
                "{not a lifecycle", encoding="utf-8")
            checkpoint = {
                "route": "hourglass", "status": "interrupted",
                "stage": "jev_review", "prompt": prompt,
                "context": "saved context", "context_files": [],
                "context_tokens": 5, "file_hashes": {},
                "workspace_root": "", "context_updated_at": time.time(),
                "route_preflight": {
                    "source": "simple_strategy", "choice": "direct_answer",
                    "native": False, "cost": 0.0,
                },
                "answer": "2 + 2 = 4", "answer_model": "cheap",
                "answer_cost": 0.001, "known_cost": 0.001,
                "unknown_liability": 0.0, "usage_unknown": False,
                "next_round": 1, "rounds": [],
            }
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                SimpleNamespace(verdict="pass", is_fallback=False,
                                 confidence=0.95),
                {"cost": 0.001, "answer_sufficient": 0.95,
                 "iteration_required": False, "plan_required": False},
            )
            envelope = {
                "native": True, "is_fallback": False, "verdict": "pass",
                "confidence": {"observed": 0.95}, "supported": 0.95,
                "reasons": [],
            }
            with patch("harness.hourglass_lifecycle.governor_for",
                       return_value=("key", MagicMock())), \
                 patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch("harness.hourglass_lifecycle.policy_for",
                       return_value=policy), \
                 patch.object(agent, "_hourglass_request_context",
                              side_effect=AssertionError("saved context was lost")), \
                 patch.object(agent, "_hourglass_answer_once",
                              side_effect=AssertionError("saved answer was replayed")), \
                 patch.object(agent, "_jev_answer_envelope",
                              return_value=envelope):
                result = agent.run_hourglass_request(
                    prompt, session_id=session_id, max_rounds=1,
                    resume_state=checkpoint)

            saved = agent.lifecycle.load(session_id)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["response"], "2 + 2 = 4")
            self.assertEqual(saved["lane"], "chat")
            self.assertEqual(saved["status"], "complete")
            self.assertEqual(saved["candidate"], "2 + 2 = 4")
            self.assertFalse(agent.lifecycle._path(session_id).read_text(
                encoding="utf-8").startswith("{not a lifecycle"))

    def test_new_hourglass_request_replaces_corrupt_stale_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=_settings(), history_dir=root)
            session_id = "fresh-hourglass-after-corrupt"
            prompt = "What is 2 + 2?"
            agent.lifecycle._path(session_id, create=True).write_text(
                "{stale typed state", encoding="utf-8")
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                SimpleNamespace(verdict="pass", is_fallback=False,
                                 confidence=0.95),
                {"cost": 0.001, "answer_sufficient": 0.95,
                 "iteration_required": False, "plan_required": False},
            )
            envelope = {
                "native": True, "is_fallback": False, "verdict": "pass",
                "confidence": {"observed": 0.95}, "supported": 0.95,
                "reasons": [],
            }
            brief = SimpleNamespace(estimated_tokens=5)
            with patch("harness.hourglass_lifecycle.governor_for",
                       return_value=("key", MagicMock())), \
                 patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch("harness.hourglass_lifecycle.policy_for",
                       return_value=policy), \
                 patch.object(agent, "_hourglass_request_context",
                              return_value=("fresh context", {}, brief, [])), \
                 patch.object(agent, "_hourglass_answer_once", return_value={
                     "answer": "2 + 2 = 4", "model": "cheap", "cost": 0.002}), \
                 patch.object(agent, "_jev_answer_envelope",
                              return_value=envelope):
                result = agent.run_hourglass_request(
                    prompt, session_id=session_id, max_rounds=1,
                    request_preflight={
                        "source": "simple_strategy", "choice": "direct_answer",
                        "native": False, "cost": 0.0,
                    })

            saved = agent.lifecycle.load(session_id)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(saved["status"], "complete")
            self.assertEqual(saved["original_request"], prompt)
            self.assertFalse(agent.lifecycle._path(session_id).read_text(
                encoding="utf-8").startswith("{stale typed state"))

    def test_hourglass_unknown_route_receipt_does_not_replay_route_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = AutonomousAgent(settings=_settings(), history_dir=root)
            session_id = "unknown-route-review"
            prompt = "What is 2 + 2?"
            state = agent.lifecycle.begin("chat", session_id, prompt,
                                          stage="route")
            route_call_id = state["request_id"] + ":chat-route-review"
            agent.lifecycle.provider_started(state, route_call_id, 0.004)
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                SimpleNamespace(verdict="pass", is_fallback=False,
                                 confidence=0.95),
                {"cost": 0.001, "answer_sufficient": 0.95,
                 "iteration_required": False, "plan_required": False},
            )
            envelope = {
                "native": True, "is_fallback": False, "verdict": "pass",
                "confidence": {"observed": 0.95}, "supported": 0.95,
                "reasons": [],
            }
            checkpoint = {
                "route": "hourglass", "status": "interrupted",
                "stage": "route", "prompt": prompt,
                "context": "saved context", "context_files": [],
                "context_tokens": 5, "file_hashes": {},
                "workspace_root": "", "context_updated_at": time.time(),
                "known_cost": 0.0, "unknown_liability": 0.004,
                "usage_unknown": True, "next_round": 1, "rounds": [],
            }
            answer_calls = []
            with patch("harness.hourglass_lifecycle.governor_for",
                       return_value=("key", MagicMock())), \
                 patch("harness.hourglass_lifecycle.ledger_for",
                       return_value=MagicMock()), \
                 patch("harness.hourglass_lifecycle.policy_for",
                       return_value=policy), \
                 patch.object(agent, "_hourglass_request_context",
                              side_effect=AssertionError("saved context was lost")), \
                 patch.object(agent, "_hourglass_answer_once",
                              side_effect=lambda *_a, **_k: (
                                  answer_calls.append("answer") or {
                                      "answer": "2 + 2 = 4", "model": "cheap",
                                      "cost": 0.002,
                                  })), \
                 patch.object(agent, "_jev_answer_envelope",
                              return_value=envelope):
                result = agent.run_hourglass_request(
                    prompt, session_id=session_id, max_rounds=1,
                    resume_state=checkpoint)

            saved = agent.lifecycle.load(session_id)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["response"], "2 + 2 = 4")
            self.assertEqual(answer_calls, ["answer"])
            policy.evaluate_request_workflow.assert_not_called()
            self.assertEqual(
                saved["usage"]["provider_calls"][route_call_id]["status"],
                "unknown")
            self.assertEqual(saved["usage"]["unknown_liability"], 0.004)

    def test_forced_workspace_review_cancels_before_context_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), root_dir=Path(tmp),
                                    history_dir=Path(tmp))
            prompt = "Can you audit this repo and find the biggest remaining issues?"
            with self.assertRaises(ToolCancelled):
                agent.run_prompt(prompt, session_id="workspace-cancel",
                                 force_conversation=True,
                                 cancel_check=lambda: True)

            with patch.object(agent, "run_hourglass_request",
                              return_value={"status": "ok"}) as hourglass:
                result = agent.run_prompt(
                    prompt, session_id="workspace-review",
                    force_conversation=True, cancel_check=lambda: False)
            self.assertEqual(result["status"], "ok")
            hourglass.assert_called_once()
            self.assertEqual(hourglass.call_args.args[0], prompt)

    def test_scope_triage_uses_local_fallback_when_jev_selection_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), root_dir=Path(tmp),
                                    history_dir=Path(tmp))
            with patch("harness.request_router.discover_target_files",
                       return_value=[]), \
                 patch("harness.request_router.enumerate_repo_files",
                       return_value=["app.py"]), \
                 patch("harness.request_router.governor_for",
                       return_value=(None, None)), \
                 patch.object(agent, "_orchestrator_chat_fn", return_value=MagicMock()), \
                 patch("harness.request_router.triage_files",
                       side_effect=HarnessError("review unavailable")), \
                 patch("harness.request_router.keyword_fallback",
                       return_value=["app.py"]) as fallback:
                self.assertEqual(agent._triage_scope("update app.py"), ["app.py"])
            fallback.assert_called_once_with("update app.py", ["app.py"])

    def test_audit_review_outage_preserves_local_result_and_cancellation_interrupts(self):
        for failure in (
                ProviderUsageUnknown("review receipt lost", reserved_cost=0.006),
                RuntimeError("review unavailable")):
            with self.subTest(error=type(failure).__name__), \
                 tempfile.TemporaryDirectory() as tmp:
                agent = AutonomousAgent(settings=_settings(), history_dir=Path(tmp))
                ledger = MagicMock()
                ledger.verify.return_value = (True, None)
                ledger.chain_status.return_value = {"latest_seq": 1, "quarantined": 0}
                policy = MagicMock()
                policy.evaluate_answer.side_effect = failure
                with patch.object(agent, "_live_jev_available", return_value=True), \
                     patch("harness.task_lifecycle.jev_face_governor",
                           return_value=MagicMock()), \
                     patch("harness.task_lifecycle.ledger_for",
                           return_value=ledger), \
                     patch("harness.task_lifecycle.policy_for", return_value=policy):
                    result = agent._handle_audit("audit the ledger", "audit-outage")
                saved = agent.lifecycle.load("audit-outage")
                self.assertEqual(result["status"], "ok")
                self.assertEqual(saved["status"], "complete")
                self.assertEqual(policy.evaluate_answer.call_count, 1)
                call = saved["usage"]["provider_calls"][
                    saved["request_id"] + ":audit-review"]
                self.assertEqual(call["status"], "unknown")

        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), history_dir=Path(tmp))
            ledger = MagicMock()
            ledger.verify.return_value = (True, None)
            ledger.chain_status.return_value = {"latest_seq": 1, "quarantined": 0}
            policy = MagicMock()
            policy.evaluate_answer.side_effect = ToolCancelled("review cancelled")
            with patch.object(agent, "_live_jev_available", return_value=True), \
                 patch("harness.task_lifecycle.jev_face_governor",
                       return_value=MagicMock()), \
                 patch("harness.task_lifecycle.ledger_for", return_value=ledger), \
                 patch("harness.task_lifecycle.policy_for", return_value=policy):
                with self.assertRaises(ToolCancelled):
                    agent._handle_audit("audit the ledger", "audit-cancelled")
            self.assertEqual(
                agent.lifecycle.load("audit-cancelled")["status"], "interrupted")

    def test_chat_checkpoint_merges_partial_updates_and_followup_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_chat_checkpoint("chat", {
                "route": "simple-answer", "status": "interrupted",
                "stage": "answer_review", "prompt": "Explain photosynthesis",
                "answer": "Keep this candidate.", "known_cost": 0.002,
                "unknown_liability": 0.004, "usage_unknown": True,
            }, root)
            # Incremental legacy writers may omit the original request.
            save_chat_checkpoint("chat", {
                "status": "interrupted", "stage": "answer_review",
                "post_skipped": "deadline exhausted",
            }, root)
            payload = load_chat_checkpoint("chat", root)
            self.assertEqual(payload["prompt"], "Explain photosynthesis")
            self.assertEqual(payload["answer"], "Keep this candidate.")
            self.assertEqual(payload["unknown_liability"], 0.004)

            coordinator = LifecycleCoordinator(history_dir=root)
            resumed = coordinator.resume("chat", followup="include the limits")
            self.assertEqual(resumed["lane"], "chat")
            self.assertEqual(resumed["usage"]["unknown_liability"], 0.004)
            self.assertEqual(
                coordinator.active_request(resumed),
                "Explain photosynthesis\n\nFollow-up instruction: include the limits")

    def test_audit_is_local_and_persists_a_terminal_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), history_dir=Path(tmp))
            ledger = MagicMock()
            ledger.verify.return_value = (True, None)
            ledger.chain_status.return_value = {"latest_seq": 4, "quarantined": 0}
            with patch("harness.task_lifecycle.ledger_for", return_value=ledger), \
                 patch("harness.web.gather_web_context",
                       side_effect=AssertionError("audit must stay local")):
                result = agent._handle_audit("audit this ledger", "audit-1")
            state = agent.lifecycle.load("audit-1")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(state["lane"], "audit")
            self.assertEqual(state["status"], "complete")
            self.assertEqual(state["data"]["result"], result)
            ledger.verify.assert_called_once_with()

    def test_audit_continuation_reuses_completed_jev_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings()
            settings.jev_disabled = False
            settings.jev_api_key = "jev-test-key"
            agent = AutonomousAgent(settings=settings, history_dir=root)
            ledger = MagicMock()
            ledger.verify.return_value = (True, None)
            ledger.chain_status.return_value = {"latest_seq": 2, "quarantined": 0}
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                SimpleNamespace(verdict="pass", is_fallback=False,
                                 confidence=0.94),
                {"answer_sufficient": 0.94, "cost": 0.001,
                 "iteration_required": False, "plan_required": False},
            )
            with patch.object(agent, "_live_jev_available", return_value=True), \
                 patch("harness.task_lifecycle.ledger_for", return_value=ledger), \
                 patch("harness.task_lifecycle.policy_for", return_value=policy), \
                 patch("harness.task_lifecycle.save_chat_turn",
                       side_effect=RuntimeError("simulated process stop")), \
                 patch.object(agent.lifecycle, "finish",
                              side_effect=RuntimeError("simulated process stop")):
                with self.assertRaises(RuntimeError):
                    agent._handle_audit("audit this ledger", "audit-resume")

            interrupted_window = agent.lifecycle.load("audit-resume")
            self.assertEqual(interrupted_window["status"], "running")
            self.assertEqual(interrupted_window["review"]["decision"], "pass")
            with patch.object(agent, "_live_jev_available", return_value=True), \
                 patch("harness.task_lifecycle.ledger_for", return_value=ledger), \
                 patch("harness.task_lifecycle.policy_for", return_value=policy), \
                 patch("harness.task_lifecycle.save_chat_turn"):
                result = agent.run_prompt("continue", session_id="audit-resume")
            saved = agent.lifecycle.load("audit-resume")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(policy.evaluate_answer.call_count, 1)
            self.assertEqual(saved["status"], "complete")
            self.assertEqual(saved["review"]["rounds"], 1)
            self.assertEqual(saved["review"]["decision"], "pass")
            self.assertEqual(saved["usage"]["provider_calls"][
                saved["request_id"] + ":audit-review"]["status"], "completed")

    def test_auto_edit_continue_restores_the_preview_without_replanning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("value = 1\n", encoding="utf-8")
            agent = AutonomousAgent(settings=_settings(), root_dir=root,
                                    history_dir=root)
            plan = {
                "status": "ok", "total_nodes": 1, "total_cost_ceiling": 0.01,
                "target_files": ["app.py"],
                "dag": {"nodes": [{"node_id": "edit-1"}]},
                "nodes": [{"node_id": "edit-1", "instruction": "review app.py",
                           "target_files": ["app.py"]}],
                "composition": {"stages": [{"stage": "execution"}]},
                "planning": {}, "stage_judgments": {},
            }
            policy = SimpleNamespace(evaluate_plan=lambda *a, **k: (
                SimpleNamespace(answers={"requires_iteration": False},
                                verdict="pass", is_fallback=False,
                                supported=0.95, confidence=0.92),
                {"cost": 0.0}))
            with patch.object(agent, "_triage_scope", return_value=["app.py"]), \
                 patch.object(agent, "_plan_round", return_value=plan) as planning, \
                 patch("harness.edit_lifecycle.governor_for", return_value=(None, MagicMock())), \
                 patch("harness.edit_lifecycle.ledger_for", return_value=MagicMock()), \
                 patch("harness.edit_lifecycle.policy_for", return_value=policy), \
                 patch("harness.edit_lifecycle.discover_verification_gate", return_value=None):
                preview = agent._handle_edit("review app.py", "edit-1", False)
                state = agent.lifecycle.load("edit-1")
                self.assertEqual(preview["status"], "preview_ready")
                self.assertEqual(state["lane"], "auto_edit")
                self.assertEqual(state["status"], "deferred")
                self.assertEqual(state["review"]["rounds"], 1)
                self.assertEqual(state["review"]["decision"], "pass")
                self.assertTrue(state["data"]["resumable"])
                continued = agent.run_prompt("continue", session_id="edit-1")
            self.assertEqual(continued, preview)
            planning.assert_called_once()

    def test_auto_edit_continue_reuses_completed_apply_and_consent_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("value = 1\n", encoding="utf-8")
            agent = AutonomousAgent(settings=_settings(), root_dir=root,
                                    history_dir=root)
            plan = {
                "status": "ok", "total_nodes": 1, "total_cost_ceiling": 0.01,
                "dag": {"nodes": [{
                    "node_id": "edit-1", "instruction": "set value to 2",
                    "target_files": ["app.py"], "dependencies": [],
                    "complexity_tier": 1,
                }]},
                "nodes": [{"node_id": "edit-1", "instruction": "set value to 2",
                           "target_files": ["app.py"], "local_gate": None}],
                "composition": {"stages": [{"stage": "execution",
                                               "max_input_tokens": None,
                                               "max_output_tokens": None}]},
                "planning": {}, "stage_judgments": {},
            }
            policy = SimpleNamespace(evaluate_plan=lambda *a, **k: (
                SimpleNamespace(answers={}), {"cost": 0.0}))
            engine = SimpleNamespace()
            engine.default_task_max_cost = 0.01
            engine.router = SimpleNamespace(apply_pool=["test-model"])
            engine.governor = SimpleNamespace(snapshot=lambda: {})
            engine.jev_policy = JevPolicy(_settings())
            calls = []

            def apply_edit(**kwargs):
                calls.append(kwargs)
                Path(kwargs["file_path"]).write_text("value = 2\n", encoding="utf-8")
                return {"status": "ok", "diff": "-value = 1\n+value = 2\n",
                        "content": "value = 2\n", "cost": 0.001,
                        "model_requested": "test-model",
                        "model_observed": ["test-model"]}

            engine.apply_edit = apply_edit
            budget = MagicMock()
            budget.stage.return_value = None
            budget.snapshot.return_value = {}
            drive_calls = {"count": 0}

            class FakePlanExecutor:
                def __init__(self, _engine, routes, *, apply, **kwargs):
                    self.routes, self.apply = routes, apply

                def execute(self, dag):
                    node = next(iter(dag.nodes.values()))
                    result = self.apply(
                        node.target_files[0], node, {}, None)
                    return {node.node_id: result}

            def fake_drive(**kwargs):
                drive_calls["count"] += 1
                applied = kwargs["execute_plan"](plan)
                if drive_calls["count"] == 1:
                    raise ToolCancelled("interrupted after the saved edit receipt")
                return {
                    "status": "ok", "all_results": applied,
                    "total_cost": 0.001, "rounds_history": [],
                    "final_all_ok": True, "remaining_scope": "",
                    "handoff": None, "plan": plan,
                }

            with patch.object(agent, "_triage_scope", return_value=["app.py"]), \
                 patch.object(agent, "_plan_round", return_value=plan), \
                 patch("harness.edit_lifecycle.governor_for", return_value=(None, MagicMock())), \
                 patch("harness.edit_lifecycle.ledger_for", return_value=MagicMock()), \
                 patch("harness.edit_lifecycle.policy_for", return_value=policy), \
                 patch("harness.edit_lifecycle.budget_from_settings", return_value=budget), \
                 patch("harness.edit_lifecycle.apply_session", return_value=engine), \
                 patch("harness.edit_lifecycle.PlanExecutor", FakePlanExecutor), \
                 patch("harness.edit_lifecycle.drive", side_effect=fake_drive), \
                 patch("harness.edit_lifecycle.discover_verification_gate", return_value=None):
                with self.assertRaises(ToolCancelled):
                    agent._handle_edit("update app.py", "edit-apply-1", True)
                state = agent.lifecycle.load("edit-apply-1")
                self.assertEqual(state["status"], "interrupted")
                self.assertEqual(state["execution"]["effects"][
                    "edit:" + state["request_id"] + ":edit-1:1"]["status"],
                    "completed")
                result = agent.run_prompt("continue", session_id="edit-apply-1")

            self.assertEqual(result["status"], "ok")
            self.assertEqual(target.read_text(encoding="utf-8"), "value = 2\n")
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["require_consent"])

    def test_driver_reuses_completed_step_and_does_not_expand_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "driver").begin("driver-1", "inspect")
            driver = MagicMock()
            driver.step.return_value = {
                "step_id": "stable", "ok": True, "stopped_at": "execute",
                "reason": None, "cost_usd": 0.001,
                "decision": {"usable": True, "native": True,
                             "confidence": 0.95, "cost": 0.0},
            }
            driver.verify.return_value = {"ok": True}
            args = {"goal": "inspect", "max_steps": 3,
                    "request_id": state["request_id"]}
            with patch("harness.server._driver_adapter", return_value=driver):
                first = run_driver_task("driver-1", args, None,
                                        lifecycle=coordinator,
                                        lifecycle_state=state)
                coordinator.interrupt(state, ToolCancelled("resume after receipt"))
                resumed = coordinator.resume("driver-1")
                second = run_driver_task("driver-1", args, None,
                                         lifecycle=coordinator,
                                         lifecycle_state=resumed)
            self.assertEqual(first["status"], "done")
            self.assertEqual(second["steps"], first["steps"])
            self.assertEqual(driver.step.call_count, 1)
            self.assertIsNone(driver.step.call_args.kwargs["consent"])
            self.assertEqual(state["review"]["rounds"], 1)
            self.assertEqual(state["review"]["decision"], "pass")

    def test_unknown_edit_effect_stops_continue_for_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=_settings(), root_dir=Path(tmp),
                                    history_dir=Path(tmp))
            state = adapter_for(agent.lifecycle, "auto_edit").begin(
                "edit-unknown", "update app.py")
            effect_id = "edit:" + state["request_id"] + ":edit-1:1"
            agent.lifecycle.begin_effect(
                state, effect_id, "auto_edit.apply",
                approval_state={"required": True})
            agent.lifecycle.unknown_effect(state, effect_id)
            agent.lifecycle.interrupt(
                state, ToolCancelled("provider disconnected after dispatch"))
            with patch.object(agent, "_handle_edit",
                              side_effect=AssertionError("must reconcile before replay")):
                result = agent.run_prompt("continue", session_id="edit-unknown")
            self.assertEqual(result["status"], "deferred")
            self.assertIn(effect_id, result["lifecycle"]["requires_reconciliation"])

    def test_provisioning_keeps_approval_and_verified_done_receipts(self):
        # Provisioning path validation rejects Windows 8.3 aliases. Keep the
        # approved project root under the checkout so it uses a canonical path.
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp) / "approved"
            root.mkdir()
            probe = pv.HostProbe(
                "Linux", "x86_64", "3.12.1", "python", False, (), 10**9,
                (pv.PackageManager("pip", "/usr/bin/pip", "24.0", True),),
                str(root))
            policy = pv.policy_for_probe(probe, [str(root)])
            plan = pv.plan_provision("provision ruff==0.6.1", probe,
                                     policy=policy)
            gate = ppa.ApprovalGate()
            gate.approve_plan(plan, "operator-test")
            ledger = AutonomyLedger(str(Path(tmp) / "provision-ledger.jsonl"))
            runner = FakeRunner()
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = adapter_for(coordinator, "provisioning").begin(
                "provision-1", plan.goal, stage="approval",
                data={"plan": plan.to_dict(), "plan_digest": plan.digest})
            report = pv.execute_plan(
                plan, gate, policy=policy, ledger=ledger, dry_run=False,
                runner=runner, which=fake_which, lifecycle=coordinator,
                lifecycle_state=state)
            call_count = len(runner.calls)
            replay = pv.execute_plan(
                plan, gate, policy=policy, ledger=ledger, dry_run=False,
                runner=runner, which=fake_which, lifecycle=coordinator,
                lifecycle_state=state)
            self.assertEqual(report.outcome, pv.COMPLETED)
            self.assertEqual(replay.outcome, pv.COMPLETED)
            self.assertEqual(len(runner.calls), call_count)
            self.assertTrue(state["execution"]["approval_state"])
            self.assertTrue(all(
                item["status"] == "completed"
                for item in state["execution"]["effects"].values()))

    def test_provision_lane_records_jev_plan_review_without_auto_execute(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "approved"
            root.mkdir()
            settings = _settings()
            settings.jev_disabled = False
            settings.jev_api_key = "jev-test-key"
            agent = AutonomousAgent(settings=settings, root_dir=root,
                                    history_dir=root)
            probe = pv.HostProbe(
                "Linux", "x86_64", "3.12.1", "python", False, (), 10**9,
                (pv.PackageManager("pip", "/usr/bin/pip", "24.0", True),),
                str(root))
            policy = SimpleNamespace(evaluate_provision=lambda *a, **k: (
                SimpleNamespace(
                    answers={
                        "satisfies_goal": {"noul": 0.95},
                        "exceeds_goal": {"noul": 0.10},
                    },
                    is_fallback=False,
                ), {"cost": 0.002}))
            with patch.object(agent, "_live_jev_available", return_value=True), \
                 patch("harness.provision.probe_host", return_value=probe), \
                 patch("harness.task_lifecycle.policy_for", return_value=policy), \
                 patch("harness.task_lifecycle.ledger_for", return_value=MagicMock()), \
                 patch("harness.task_lifecycle.save_chat_turn"):
                result = agent._handle_provision(
                    "provision ruff==0.6.1", "provision-jev")

            state = agent.lifecycle.load("provision-jev")
            self.assertEqual(result["status"], "planned")
            self.assertEqual(state["status"], "complete")
            self.assertEqual(state["review"]["rounds"], 1)
            self.assertEqual(state["review"]["decision"], "pass")
            self.assertAlmostEqual(state["review"]["confidence"], 0.90)
            self.assertEqual(state["execution"]["effects"], {})


class EffectReconciliationTests(unittest.TestCase):
    """#1129: an unknown-completion effect is settled from observed
    truth by reconcile_effect -- it leaves requires_reconciliation and
    takes a terminal status -- instead of blocking every later attempt
    for the life of the request. What cannot be proven is never
    reconciled: only an unknown effect can settle this way."""

    def _unknown_effect(self, tmp):
        coordinator = LifecycleCoordinator(history_dir=Path(tmp))
        state = coordinator.begin("auto_edit", "recon-1", "edit files")
        action, _ = coordinator.begin_effect(
            state, "edit:recon-1:task_1:1", "auto_edit.apply",
            approval_state={"required": True})
        self.assertEqual(action, "run")
        coordinator.unknown_effect(state, "edit:recon-1:task_1:1")
        return coordinator, state

    def test_an_unknown_effect_settles_failed_and_unblocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator, state = self._unknown_effect(tmp)
            self.assertIn("edit:recon-1:task_1:1",
                          state["execution"]["requires_reconciliation"])
            coordinator.reconcile_effect(
                state, "edit:recon-1:task_1:1", applied=False,
                result={"status": "failed", "reconciled": "target unchanged"})
            saved = coordinator.load("recon-1")
            effect = saved["execution"]["effects"]["edit:recon-1:task_1:1"]
            self.assertEqual(effect["status"], "failed")
            self.assertTrue(effect["reconciled"])
            self.assertNotIn("edit:recon-1:task_1:1",
                             saved["execution"]["requires_reconciliation"])
            # And the request can finish on its own terms again.
            finished = coordinator.finish(saved, "complete")
            self.assertEqual(finished["status"], "complete")

    def test_an_unknown_effect_settles_completed_with_its_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator, state = self._unknown_effect(tmp)
            coordinator.reconcile_effect(
                state, "edit:recon-1:task_1:1", applied=True,
                result={"status": "ok", "reconciled": "write observed"})
            action, saved = coordinator.begin_effect(
                state, "edit:recon-1:task_1:1", "auto_edit.apply")
            self.assertEqual(action, "completed")
            self.assertEqual(saved["status"], "ok")

    def test_a_started_effect_cannot_be_reconciled(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = LifecycleCoordinator(history_dir=Path(tmp))
            state = coordinator.begin("auto_edit", "recon-2", "edit files")
            coordinator.begin_effect(state, "edit:recon-2:task_1:1",
                                     "auto_edit.apply")
            with self.assertRaises(HarnessError):
                coordinator.reconcile_effect(
                    state, "edit:recon-2:task_1:1", applied=False)


class TargetFingerprintTests(unittest.TestCase):
    """#1130 D-A: an unreadable read cannot prove a target is unchanged, and
    a deleted target is not the same state as an unchanged one."""

    def test_an_unreadable_target_has_no_digest_and_never_matches(self):
        from harness.edit_lifecycle import (
            fingerprints_prove_unchanged, target_fingerprint)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app.py"
            target.write_text("value = 1\n", encoding="utf-8")
            readable = target_fingerprint(str(target))
            self.assertRegex(readable["sha256"], r"^[0-9a-f]{64}$")
            with patch("harness.edit_lifecycle.Path.read_bytes",
                       side_effect=OSError("permission denied")):
                unreadable = target_fingerprint(str(target))
            self.assertTrue(unreadable["exists"])
            self.assertIsNone(unreadable["sha256"])
            self.assertEqual(unreadable["unreadable"], "OSError")
            # Nothing about the disk was observed, so nothing is proven --
            # not even by comparing the unreadable read with itself.
            self.assertFalse(fingerprints_prove_unchanged(
                unreadable, unreadable))
            # An older receipt's sentinel is not a digest either.
            self.assertFalse(fingerprints_prove_unchanged(
                dict(unreadable, sha256="unreadable"), unreadable))
            # Readable empty content has a real digest, not the sentinel.
            empty = Path(tmp) / "empty.py"
            empty.write_text("", encoding="utf-8")
            empty_fp = target_fingerprint(str(empty))
            self.assertEqual(len(empty_fp["sha256"]), 64)
            self.assertIsNone(empty_fp["unreadable"])
            self.assertFalse(fingerprints_prove_unchanged(
                unreadable, empty_fp))

    def test_a_deleted_target_is_not_unchanged(self):
        from harness.edit_lifecycle import (
            fingerprints_prove_unchanged, target_fingerprint)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app.py"
            target.write_text("value = 1\n", encoding="utf-8")
            base = target_fingerprint(str(target))
            target.unlink()
            now = target_fingerprint(str(target))
            self.assertFalse(fingerprints_prove_unchanged(base, now))
            # Absent at both reads: a greenfield create provably did not
            # land, and that is still provable.
            self.assertTrue(fingerprints_prove_unchanged(now, now))
            # A readable, unchanged target proves it.
            self.assertTrue(fingerprints_prove_unchanged(base, base))


class _VerifierRefusalEngine:
    """A test engine: the first ``failures`` calls refuse before the write."""

    def __init__(self, failures):
        self.failures = failures
        self.calls = []
        self.default_task_max_cost = 0.01
        self.router = SimpleNamespace(apply_pool=["test-model"])
        self.governor = SimpleNamespace(snapshot=lambda: {})
        self.jev_policy = JevPolicy(_settings())

    def apply_edit(self, **kwargs):
        self.calls.append(kwargs)
        if self.failures:
            self.failures -= 1
            raise HarnessError("diff verifier refused: unusable verdict")
        Path(kwargs["file_path"]).write_text("value = 2\n", encoding="utf-8")
        return {"status": "ok", "diff": "-value = 1\n+value = 2\n",
                "content": "value = 2\n", "cost": 0.001,
                "model_requested": "test-model",
                "model_observed": ["test-model"]}


class VerifierReconcileSeamTests(unittest.TestCase):
    """#1130 D-A seam: `_reconcile_blocked` is the ONLY path out of the
    blocked set. These tests drive the edit lane, so the fingerprint
    comparison, the settlement and the deferral run where the block is
    actually escaped."""

    def _plan(self):
        return {
            "status": "ok", "total_nodes": 1, "total_cost_ceiling": 0.01,
            "target_files": ["app.py"],
            "dag": {"nodes": [{
                "node_id": "edit-1", "instruction": "set value to 2",
                "target_files": ["app.py"], "dependencies": [],
                "complexity_tier": 1,
            }]},
            "nodes": [{"node_id": "edit-1", "instruction": "set value to 2",
                       "target_files": ["app.py"], "local_gate": None}],
            "composition": {"stages": [{"stage": "execution",
                                           "max_input_tokens": None,
                                           "max_output_tokens": None}]},
            "planning": {}, "stage_judgments": {},
        }

    def _run_lane(self, tmp, engine, *, session_id, rounds,
                  before_round=None, read_bytes=None,
                  reconcile_error=None, seed_state=None):
        from contextlib import ExitStack
        root = Path(tmp)
        (root / "app.py").write_text("value = 1\n", encoding="utf-8")
        agent = AutonomousAgent(settings=_settings(), root_dir=root,
                                history_dir=root)
        plan = self._plan()
        policy = SimpleNamespace(evaluate_plan=lambda *a, **k: (
            SimpleNamespace(answers={}), {"cost": 0.0}))

        class FakePlanExecutor:
            def __init__(self, _engine, routes, *, apply, **kwargs):
                self.apply = apply

            def execute(self, dag):
                node = next(iter(dag.nodes.values()))
                return {node.node_id: self.apply(
                    node.target_files[0], node, {}, None)}

        def fake_drive(**kwargs):
            results, last_error = None, None
            for index in range(rounds):
                if before_round is not None:
                    before_round(index)
                try:
                    results = kwargs["execute_plan"](plan)
                except Exception as exc:  # the lane raised; next round
                    last_error = exc
                    continue
                break
            if results is None:
                raise last_error
            ok = all(isinstance(item, dict) and item.get("status") == "ok"
                     for item in results.values())
            return {"status": "ok", "all_results": results,
                    "total_cost": 0.001, "rounds_history": [],
                    "final_all_ok": ok,
                    "remaining_scope": "" if ok else "one node deferred",
                    "handoff": None, "plan": plan}

        budget = MagicMock()
        budget.stage.return_value = None
        budget.snapshot.return_value = {}
        patches = [
            patch.object(agent, "_triage_scope", return_value=["app.py"]),
            patch.object(agent, "_plan_round", return_value=plan),
            patch("harness.edit_lifecycle.governor_for",
                  return_value=(None, MagicMock())),
            patch("harness.edit_lifecycle.ledger_for",
                  return_value=MagicMock()),
            patch("harness.edit_lifecycle.policy_for", return_value=policy),
            patch("harness.edit_lifecycle.budget_from_settings",
                  return_value=budget),
            patch("harness.edit_lifecycle.apply_session", return_value=engine),
            patch("harness.edit_lifecycle.PlanExecutor", FakePlanExecutor),
            patch("harness.edit_lifecycle.drive", side_effect=fake_drive),
            patch("harness.edit_lifecycle.discover_verification_gate",
                  return_value=None),
        ]
        if read_bytes is not None:
            patches.append(patch("harness.edit_lifecycle.Path.read_bytes",
                                 read_bytes))
        if reconcile_error is not None:
            patches.append(patch.object(
                agent.lifecycle, "reconcile_effect",
                side_effect=reconcile_error))
        seeded = None
        if seed_state is not None:
            from harness.lifecycle import adapter_for
            seeded = adapter_for(agent.lifecycle, "auto_edit").begin(
                session_id, "update app.py")
            seed_state(agent, seeded)
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            result = agent._handle_edit("update app.py", session_id, True,
                                        lifecycle_state=seeded)
        return agent, result

    def _node_effect(self, state):
        prefix = "edit:" + state["request_id"] + ":edit-1:"
        return prefix, state["execution"]["effects"][prefix + "1"]

    def test_an_unchanged_target_reconciles_and_retries_under_a_new_id(self):
        engine = _VerifierRefusalEngine(1)
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, engine, session_id="seam-retry", rounds=2)
            state = agent.lifecycle.load("seam-retry")
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(result["status"], "ok")
        prefix, first = self._node_effect(state)
        self.assertEqual(first["status"], "failed")
        self.assertTrue(first["reconciled"])
        proof = first["result"]["proof"]
        self.assertRegex(proof["base"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(proof["observed"]["sha256"],
                         proof["base"]["sha256"])
        self.assertEqual(
            state["execution"]["effects"][prefix + "2"]["status"],
            "completed")
        self.assertEqual(state["execution"]["requires_reconciliation"], [])

    def test_an_unreadable_target_does_not_reconcile_as_unchanged(self):
        engine = _VerifierRefusalEngine(1)

        def unreadable(_self):
            raise OSError("permission denied")

        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, engine, session_id="seam-unreadable", rounds=2,
                read_bytes=unreadable)
            state = agent.lifecycle.load("seam-unreadable")
        self.assertEqual(len(engine.calls), 1)
        node = result["results"][0]
        self.assertEqual(node["status"], "deferred")
        self.assertIn("unknown completion", node["error"])
        prefix, effect = self._node_effect(state)
        self.assertEqual(effect["status"], "unknown")
        self.assertIn(prefix + "1",
                      state["execution"]["requires_reconciliation"])

    def test_a_deleted_target_does_not_reconcile_as_unchanged(self):
        engine = _VerifierRefusalEngine(1)
        target = {"path": ""}

        def delete_before_the_retry(index):
            if index == 1:
                Path(target["path"]).unlink()

        with tempfile.TemporaryDirectory() as tmp:
            target["path"] = str(Path(tmp) / "app.py")
            agent, result = self._run_lane(
                tmp, engine, session_id="seam-deleted", rounds=2,
                before_round=delete_before_the_retry)
            state = agent.lifecycle.load("seam-deleted")
        self.assertEqual(len(engine.calls), 1)
        node = result["results"][0]
        self.assertEqual(node["status"], "deferred")
        prefix, effect = self._node_effect(state)
        self.assertEqual(effect["status"], "unknown")
        self.assertIn(prefix + "1",
                      state["execution"]["requires_reconciliation"])

    def test_a_refused_settlement_keeps_the_effect_blocked(self):
        engine = _VerifierRefusalEngine(1)
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, engine, session_id="seam-settle-refused", rounds=2,
                reconcile_error=HarnessError(
                    "effect reconciliation has no matching unknown effect"))
            state = agent.lifecycle.load("seam-settle-refused")
        self.assertEqual(len(engine.calls), 1)
        node = result["results"][0]
        self.assertEqual(node["status"], "deferred")
        self.assertIn("reconciliation refused", node["error"])
        self.assertIn("no matching unknown effect", node["error"])
        prefix, effect = self._node_effect(state)
        self.assertEqual(effect["status"], "unknown")
        self.assertIn(prefix + "1",
                      state["execution"]["requires_reconciliation"])

    def test_the_repeated_flake_sequence_reaches_the_unknown_attempt(self):
        """Dot's keying gap, at the recomposed seam: attempt 1 already
        reconciled-failed and attempt 2 still unknown when a fresh
        entry begins. The entry must step aside at the settled id,
        reconcile the outstanding unknown from disk truth, and run the
        node under the next attempt id -- not defer on attempt 1."""
        from harness.edit_lifecycle import target_fingerprint
        engine = _VerifierRefusalEngine(0)

        def seed(agent, state):
            target = str(Path(agent.root_dir) / "app.py")
            approval = {"required": True,
                        "target": target_fingerprint(target)}
            prefix = "edit:" + state["request_id"] + ":edit-1:"
            agent.lifecycle.begin_effect(
                state, prefix + "1", "auto_edit.apply",
                approval_state=dict(approval))
            agent.lifecycle.unknown_effect(state, prefix + "1")
            agent.lifecycle.reconcile_effect(
                state, prefix + "1", applied=False,
                result={"status": "failed", "reconciled": "seeded"})
            agent.lifecycle.begin_effect(
                state, prefix + "2", "auto_edit.apply",
                approval_state=dict(approval))
            agent.lifecycle.unknown_effect(state, prefix + "2")

        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, engine, session_id="seam-repeated-flake", rounds=1,
                seed_state=seed)
            state = agent.lifecycle.load("seam-repeated-flake")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(engine.calls), 1)
        prefix = "edit:" + state["request_id"] + ":edit-1:"
        effects = state["execution"]["effects"]
        self.assertEqual(effects[prefix + "1"]["status"], "failed")
        self.assertEqual(effects[prefix + "2"]["status"], "failed")
        self.assertTrue(effects[prefix + "2"]["reconciled"])
        self.assertEqual(effects[prefix + "3"]["status"], "completed")
        self.assertEqual(state["execution"]["requires_reconciliation"], [])


class ReconciledRetryBudgetTests(unittest.TestCase):
    """#1129 budget cure: a reconciled retry draws on a fresh
    execution-stage child of the run budget, so spend from the failed
    round cannot starve the retry the lifecycle permits -- while the
    run budget still accounts every token and the stage caps still
    bind the retry."""

    def test_a_starved_stage_retries_on_a_fresh_child(self):
        from harness.edit_lifecycle import reconciled_retry_kwargs
        from harness.token_budget import TokenBudget
        from harness.errors import HarnessError
        run = TokenBudget("edit", max_input_tokens=200_000,
                          max_output_tokens=64_000)
        stage = run.stage("execution", max_input_tokens=1_280,
                          max_output_tokens=1_024)
        # Spend the stage down to a remainder below one retry call.
        allowance = stage.allowance(1_110, max_output_tokens=128)
        stage.settle(allowance, input_tokens=1_110, output_tokens=128)
        self.assertEqual(stage.remaining_input(), 170)
        with self.assertRaises(HarnessError):
            stage.allowance(401, max_output_tokens=128)
        kwargs = reconciled_retry_kwargs(
            {"token_budget": stage, "create": True},
            run_token_budget=run, execution_budget=stage)
        fresh = kwargs["token_budget"]
        self.assertIsNot(fresh, stage)
        self.assertEqual(fresh.max_input_tokens, 1_280)
        self.assertEqual(fresh.remaining_input(), 1_280)
        retry = fresh.allowance(401, max_output_tokens=128)
        fresh.settle(retry, input_tokens=401, output_tokens=128)
        # The run budget accounted both spends; nothing was forgiven.
        self.assertEqual(run.remaining_input(), 200_000 - 1_110 - 401)
        self.assertEqual(kwargs["create"], True)

    def test_without_an_execution_budget_the_kwargs_pass_through(self):
        from harness.edit_lifecycle import reconciled_retry_kwargs
        from harness.token_budget import TokenBudget
        original = {"token_budget": None}
        run = TokenBudget("edit", max_input_tokens=1_000,
                          max_output_tokens=500)
        self.assertIs(reconciled_retry_kwargs(
            original, run_token_budget=run, execution_budget=None),
            original)


class _RetrySpendEngine:
    """A test engine for the reconciled-retry receipts.

    Each dispatch spends the given input/output through the real budget it
    was handed, then fails the attempt, takes a refusal, or lands the edit.
    The spend is measured by the TokenBudget, so the receipts under test are
    not faked.
    """

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []
        self.default_task_max_cost = 0.01
        self.router = SimpleNamespace(apply_pool=["test-model"])
        self.governor = SimpleNamespace(snapshot=lambda: {})
        self.jev_policy = JevPolicy(_settings())

    def apply_edit(self, **kwargs):
        self.calls.append(kwargs)
        spend_in, spend_out, outcome = self.steps.pop(0)
        budget = kwargs.get("token_budget")
        allowance = budget.allowance(spend_in, max_output_tokens=spend_out)
        budget.settle(allowance, input_tokens=spend_in,
                      output_tokens=spend_out)
        if outcome == "fail":
            # The measured #1129 shape: the verifier refused BEFORE the
            # write, so the attempt spent tokens and left the target alone.
            raise HarnessError("diff verifier refused: unusable verdict")
        if outcome == "refuse":
            raise AssertionError(
                "the run budget admitted a call it should have refused")
        if outcome == "refuse_after_spend":
            # A later reservation in the SAME attempt refuses after this
            # spend already settled: the refusal is mid-flight, not
            # pre-dispatch (Dot's BudgetRefusal staged case).
            from harness.token_budget import BudgetRefusal
            raise BudgetRefusal(
                "call input exceeds the execution remaining allowance")
        Path(kwargs["file_path"]).write_text("value = 2\n", encoding="utf-8")
        return {"status": "ok", "diff": "-value = 1\n+value = 2\n",
                "content": "value = 2\n", "cost": 0.001,
                "model_requested": "test-model",
                "model_observed": ["test-model"]}


class ReconciledRetryReceiptTests(unittest.TestCase):
    """#1129 budget receipt: every dispatched attempt on the
    reconciled-retry path is serialized in the node result with its own
    usage and the run delta it caused, so a reader can check who spent
    what without arithmetic of their own."""

    def _plan(self):
        return {
            "status": "ok", "total_nodes": 1, "total_cost_ceiling": 0.01,
            "target_files": ["app.py"],
            "dag": {"nodes": [{
                "node_id": "edit-1", "instruction": "set value to 2",
                "target_files": ["app.py"], "dependencies": [],
                "complexity_tier": 1,
            }]},
            "nodes": [{"node_id": "edit-1", "instruction": "set value to 2",
                       "target_files": ["app.py"], "local_gate": None}],
            "composition": {"stages": [{"stage": "execution",
                                           "max_input_tokens": 1_280,
                                           "max_output_tokens": 1_024}]},
            "planning": {}, "stage_judgments": {},
        }

    def _run_lane(self, tmp, budget, engine, *, session_id, rounds,
                  final_all_ok):
        root = Path(tmp)
        (root / "app.py").write_text("value = 1\n", encoding="utf-8")
        agent = AutonomousAgent(settings=_settings(), root_dir=root,
                                history_dir=root)
        plan = self._plan()
        policy = SimpleNamespace(evaluate_plan=lambda *a, **k: (
            SimpleNamespace(answers={}), {"cost": 0.0}))

        class FakePlanExecutor:
            def __init__(self, _engine, routes, *, apply, **kwargs):
                self.apply = apply

            def execute(self, dag):
                node = next(iter(dag.nodes.values()))
                return {node.node_id: self.apply(
                    node.target_files[0], node, {}, None)}

        def fake_drive(**kwargs):
            results, last_error = None, None
            for _ in range(rounds):
                try:
                    results = kwargs["execute_plan"](plan)
                except Exception as exc:  # the lane raised; next round
                    last_error = exc
                    continue
                break
            if results is None:
                raise last_error
            return {"status": "ok", "all_results": results,
                    "total_cost": 0.001, "rounds_history": [],
                    "final_all_ok": final_all_ok,
                    "remaining_scope": "" if final_all_ok else "one node failed",
                    "handoff": None, "plan": plan}

        with patch.object(agent, "_triage_scope", return_value=["app.py"]), \
             patch.object(agent, "_plan_round", return_value=plan), \
             patch("harness.edit_lifecycle.governor_for",
                   return_value=(None, MagicMock())), \
             patch("harness.edit_lifecycle.ledger_for",
                   return_value=MagicMock()), \
             patch("harness.edit_lifecycle.policy_for",
                   return_value=policy), \
             patch("harness.edit_lifecycle.budget_from_settings",
                   return_value=budget), \
             patch("harness.edit_lifecycle.apply_session",
                   return_value=engine), \
             patch("harness.edit_lifecycle.PlanExecutor", FakePlanExecutor), \
             patch("harness.edit_lifecycle.drive", side_effect=fake_drive), \
             patch("harness.edit_lifecycle.discover_verification_gate",
                   return_value=None):
            result = agent._handle_edit("update app.py", session_id, True)
        return agent, result

    def test_a_reconciled_retry_carries_its_own_record_and_run_delta(self):
        from harness.token_budget import TokenBudget
        run = TokenBudget("edit", max_input_tokens=4_000,
                          max_output_tokens=1_024)
        engine = _RetrySpendEngine([(500, 64, "fail"), (300, 64, "ok")])
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, run, engine, session_id="retry-one",
                rounds=2, final_all_ok=True)
            state = agent.lifecycle.load("retry-one")
        res = result["results"][0]
        records = res["execution_attempts"]
        self.assertEqual([r["attempt"] for r in records], [1, 2])
        self.assertEqual([r["reconciled_retry"] for r in records],
                         [False, True])
        self.assertEqual(records[0]["effect_id"],
                         "edit:" + state["request_id"] + ":edit-1:1")
        self.assertEqual(records[1]["effect_id"],
                         "edit:" + state["request_id"] + ":edit-1:2")
        failed, retried = records[0]["token_usage"], records[1]["token_usage"]
        self.assertEqual(failed["used_input_tokens"], 500)
        self.assertEqual(retried["used_input_tokens"], 300)
        summary = res["execution_attempt_run_delta"]
        self.assertEqual(
            failed["used_input_tokens"] + retried["used_input_tokens"],
            summary["run_delta"]["used_input_tokens"])
        self.assertEqual(summary["run_delta"]["used_input_tokens"], 800)
        self.assertEqual(summary["run_used_before"]["used_input_tokens"], 0)
        self.assertEqual(summary["run_used_after"]["used_input_tokens"], 800)
        self.assertTrue(summary["run_delta_matches_movement"])
        self.assertEqual(run.used_input(), 800)
        # The per-request field reports the request's cost now; the failed
        # stage keeps a name that cannot be read as a total.
        self.assertEqual(res["token_usage"]["label"], "edit")
        self.assertEqual(res["token_usage"]["used_input_tokens"], 800)
        self.assertEqual(res["original_execution_stage_token_usage"]["label"],
                         "execution")
        self.assertEqual(
            res["original_execution_stage_token_usage"]["used_input_tokens"], 500)

    def test_a_retry_refused_by_run_headroom_spends_nothing(self):
        from harness.token_budget import TokenBudget
        run = TokenBudget("edit", max_input_tokens=1_500,
                          max_output_tokens=1_024)
        engine = _RetrySpendEngine([(1_100, 64, "fail"),
                                    (401, 64, "refuse")])
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, run, engine, session_id="retry-refused",
                rounds=2, final_all_ok=False)
            state = agent.lifecycle.load("retry-refused")
        res = result["results"][0]
        self.assertEqual(result["status"], "failed")
        self.assertTrue(res["budget_refused"])
        self.assertIn("remaining input allowance 400", res["error"])
        records = res["execution_attempts"]
        self.assertEqual([r["status"] for r in records],
                         ["failed", "refused"])
        refused = records[1]["token_usage"]
        self.assertEqual(refused["used_input_tokens"], 0)
        self.assertEqual(refused["used_output_tokens"], 0)
        self.assertEqual(refused["calls"], 0)
        summary = res["execution_attempt_run_delta"]
        self.assertEqual(summary["run_delta"]["used_input_tokens"], 1_100)
        self.assertEqual(run.used_input(), 1_100)
        self.assertEqual(run.remaining_input(), 400)
        self.assertEqual(state["execution"]["requires_reconciliation"], [])
        effects = state["execution"]["effects"]
        self.assertEqual(effects[records[0]["effect_id"]]["status"], "failed")
        self.assertEqual(effects[records[1]["effect_id"]]["status"], "failed")

    def test_two_reconciled_retries_do_not_nest(self):
        from harness.token_budget import TokenBudget
        run = TokenBudget("edit", max_input_tokens=4_000,
                          max_output_tokens=1_024)
        engine = _RetrySpendEngine([(500, 64, "fail"),
                                    (1_280, 64, "fail"),
                                    (300, 64, "ok")])
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, run, engine, session_id="retry-two",
                rounds=3, final_all_ok=True)
        res = result["results"][0]
        records = res["execution_attempts"]
        self.assertEqual([r["attempt"] for r in records], [1, 2, 3])
        self.assertEqual([r["reconciled_retry"] for r in records],
                         [False, True, True])
        self.assertEqual([r["effect_id"].rsplit(":", 1)[-1]
                          for r in records], ["1", "2", "3"])
        self.assertEqual([r["token_usage"]["used_input_tokens"]
                          for r in records], [500, 1_280, 300])
        summary = res["execution_attempt_run_delta"]
        self.assertEqual(summary["reconciled_retries"], 2)
        self.assertEqual(summary["run_delta"]["used_input_tokens"], 2_080)
        self.assertEqual(summary["run_used_after"]["used_input_tokens"], 2_080)
        self.assertTrue(summary["run_delta_matches_movement"])
        self.assertEqual(run.used_input(), 2_080)
        self.assertEqual(run.remaining_input(), 1_920)
        # Each retry drew a fresh stage child of the run, not a child of the
        # previous retry. The second attempt filled its own stage cap; the
        # third then spent 300 that a nested child could not have admitted.
        self.assertEqual(records[1]["token_usage"]["remaining_input_tokens"], 0)
        self.assertEqual(records[2]["token_usage"]["remaining_input_tokens"],
                         980)
        for record in records[1:]:
            self.assertEqual(record["token_usage"]["parent"], "execution")
            self.assertEqual(record["token_usage"]["max_input_tokens"], 1_280)


    def test_a_refusal_after_spend_is_not_a_pre_dispatch_settlement(self):
        """Dot's BudgetRefusal precondition, staged: the reconciled
        retry settles nonzero usage and THEN a reservation refuses.
        The effect must go unknown -- never terminally failed without
        fingerprint proof -- and only reconciliation may settle it."""
        from harness.token_budget import TokenBudget
        run = TokenBudget("edit", max_input_tokens=4_000,
                          max_output_tokens=1_024)
        engine = _RetrySpendEngine([(500, 64, "fail"),
                                    (300, 64, "refuse_after_spend"),
                                    (200, 64, "ok")])
        with tempfile.TemporaryDirectory() as tmp:
            agent, result = self._run_lane(
                tmp, run, engine, session_id="retry-staged-refusal",
                rounds=3, final_all_ok=True)
            state = agent.lifecycle.load("retry-staged-refusal")
        self.assertEqual(result["status"], "ok")
        prefix = "edit:" + state["request_id"] + ":edit-1:"
        effects = state["execution"]["effects"]
        # Attempt 2 was settled by reconciliation (fingerprint proof),
        # not by the refusal handler: its record is a proof-carrying
        # reconciliation, and attempt 3 completed the node.
        self.assertEqual(effects[prefix + "2"]["status"], "failed")
        self.assertTrue(effects[prefix + "2"]["reconciled"])
        self.assertIn("proof", effects[prefix + "2"]["result"])
        self.assertEqual(effects[prefix + "3"]["status"], "completed")
        records = result["results"][0]["execution_attempts"]
        by_attempt = {r["attempt"]: r for r in records}
        self.assertEqual(by_attempt[2]["status"], "failed")
        self.assertEqual(
            by_attempt[2]["token_usage"]["used_input_tokens"], 300)


if __name__ == "__main__":
    unittest.main()
