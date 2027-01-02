"""Focused offline accounting and fallback proof (H-01 gap).

Covers three behaviours with hermetic seams only:
1. An unreachable provider still produces a bounded, plain refusal (no fake
   progress/completion), and the provider probe/tray snapshot reports the live
   degraded state without spending.
2. Accounting stays honest: a dispatched call with a lost response is labelled
   UNKNOWN with a reserve; a harness refusal before dispatch is labelled 0 and
   recorded as refused, never ok/completed/green.
3. The fallback ladder makes at most one bounded attempt per configured rung
   and never retries a money-spending call in a loop.
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness import service_control as sc
from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.errors import HarnessError
from harness._http import HttpTransport
from harness.provider_errors import ProviderSpendLimitError
from harness.server import make_server
from harness.spend import SpendGovernor
from harness.state_report import probe_provider_endpoint
from tests._fake import FakeTransport, m

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


def _free_closed_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pre():
    return SimpleNamespace(is_fallback=False), {
        "native": True, "strategy": "direct_answer",
        "probabilities": {"direct_answer": 1.0}, "concentration": 1.0,
        "cost": 0.0,
    }


def _post():
    return SimpleNamespace(is_fallback=False), {
        "native": True, "verdict": "pass", "answer_sufficient": 0.95,
        "iteration_required": False, "plan_required": False,
        "cost": 0.0,
    }


def _settings(root: Path, *, max_cost=0.01):
    return load_settings({
        "panel_pool": "cheap-test-model",
        "ledger_path": str(root / "ledger.jsonl"),
        "jev_api_key": "jev-test",
        "max_cost": max_cost,
        "use_free": False,
    })


class OfflineAccountingFallbackTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.agent = AutonomousAgent(
            settings=_settings(self.root), root_dir=self.root,
            history_dir=self.root,
            transport=HttpTransport(cancel_check=lambda: False))
        self.gov = SpendGovernor(
            FakeTransport(models=[m("cheap-test-model",
                                    prompt="0.000001",
                                    completion="0.000002")]),
            "sk-test", max_cost=0.01)
        self.ledger = MagicMock()

    def test_unreachable_provider_defers_plainly_and_never_marks_success(self):
        port = _free_closed_port()
        dead_url = "http://127.0.0.1:{}/api/v1/chat/completions".format(port)
        policy = MagicMock()
        policy.evaluate_simple_strategy.return_value = _pre()
        policy.evaluate_answer.return_value = _post()
        calls = []
        original = self.agent.transport._request_once_cancellable

        def counted(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        with (
            patch("harness.chat.OPENROUTER_CHAT_URL", dead_url),
            patch.object(self.agent.transport, "_request_once_cancellable",
                         side_effect=counted),
            patch("harness.simple_answer_lifecycle.governor_for",
                  return_value=("key", self.gov)),
            patch("harness.simple_answer_lifecycle.policy_for",
                  return_value=policy),
            patch("harness.simple_answer_lifecycle.ledger_for",
                  return_value=self.ledger),
            patch("harness.simple_answer_lifecycle.load_chat_history",
                  return_value=[]),
        ):
            result = self.agent.run_simple_request(
                "How do I make a peanut butter and jelly sandwich?",
                session_id="dead-provider")

        # One dispatched attempt, no retry loop against the dead endpoint.
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], "deferred")
        self.assertNotEqual(result["status"], "ok")
        self.assertIsNone(result["model"])
        self.assertEqual(result["simple_request"]["generation_calls"], 1)
        self.assertIn("could not be reached", result["response"])
        self.assertIn("UNKNOWN", result["response"])
        self.assertTrue(result["defer_reason"])
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["cost_status"], "unknown")
        self.assertTrue(result["cost_label"].startswith("UNKNOWN"))
        self.assertTrue(result["usage_unknown"])
        self.assertGreater(result["unknown_cost_reserve"], 0.0)

        args, kwargs = self.ledger.append.call_args
        self.assertEqual(args[0], "simple_request_result")
        self.assertEqual(kwargs["status"], "deferred")
        self.assertNotEqual(kwargs["status"], "ok")
        self.assertEqual(kwargs["cost_status"], "unknown")
        self.assertTrue(kwargs["usage_unknown"])
        self.assertTrue(kwargs["reason"])
        self.assertFalse(any(
            call.kwargs.get("status") == "ok"
            for call in self.ledger.append.call_args_list))
        state = self.agent.lifecycle.load("dead-provider")
        self.assertNotEqual(state["status"], "complete")
        self.assertEqual(state["status"], "deferred")
        provider_calls = state["usage"]["provider_calls"]
        answer_calls = [call for key, call in provider_calls.items()
                        if ":simple-answer:rung" in key]
        self.assertFalse(any(
            call["status"] == "completed" for call in answer_calls))
        self.assertEqual(len(answer_calls), 1)
        self.assertEqual(answer_calls[0]["status"], "unknown")
        self.assertGreater(state["usage"]["unknown_liability"], 0.0)

    def test_harness_refusal_before_dispatch_is_zero_labelled_and_never_green(self):
        policy = MagicMock()
        policy.evaluate_simple_strategy.return_value = _pre()
        policy.evaluate_answer.return_value = _post()
        # The harness ceiling refuses before any provider dispatch.
        refusal = HarnessError(
            "worst-case estimate $0.001 exceeds remaining ceiling "
            "$0.000010. Refusing.")
        self.gov = MagicMock()
        self.gov.preflight.side_effect = refusal
        calls = []
        original = self.agent.transport._request_once_cancellable

        def counted(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        with (
            patch.object(self.agent.transport, "_request_once_cancellable",
                         side_effect=counted),
            patch("harness.simple_answer_lifecycle.governor_for",
                  return_value=("key", self.gov)),
            patch("harness.simple_answer_lifecycle.policy_for",
                  return_value=policy),
            patch("harness.simple_answer_lifecycle.ledger_for",
                  return_value=self.ledger),
            patch("harness.simple_answer_lifecycle.load_chat_history",
                  return_value=[]),
        ):
            result = self.agent.run_simple_request(
                "Explain why ice floats in a few sentences.",
                session_id="harness-refusal")

        self.assertEqual(calls, [], "a preflight refusal must dispatch nothing")
        self.assertEqual(result["status"], "deferred")
        self.assertNotEqual(result["status"], "ok")
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["cost_status"], "zero")
        self.assertIn("harness refused before dispatch", result["cost_label"])
        self.assertTrue(result["refused_before_dispatch"])
        self.assertFalse(result.get("usage_unknown", False))
        self.assertIn("Refusing", result["defer_reason"])

        args, kwargs = self.ledger.append.call_args
        self.assertEqual(args[0], "simple_request_result")
        self.assertEqual(kwargs["status"], "deferred")
        self.assertEqual(kwargs["cost_status"], "zero")
        self.assertIn("harness refused", kwargs["cost_label"])
        self.assertTrue(kwargs["refused_before_dispatch"])
        self.assertEqual(kwargs["known_cost"], 0.0)
        state = self.agent.lifecycle.load("harness-refusal")
        self.assertEqual(state["status"], "deferred")
        answer_calls = [call for key, call in
                        state["usage"]["provider_calls"].items()
                        if ":simple-answer:rung" in key]
        self.assertEqual(len(answer_calls), 1)
        self.assertEqual(answer_calls[0]["status"], "refused")
        self.assertEqual(answer_calls[0]["actual_cost"], 0.0)
        self.assertFalse(any(
            call["status"] == "completed" for call in answer_calls))
        self.assertEqual(state["usage"]["unknown_liability"], 0.0)
        self.gov.record_actual.assert_not_called()
        self.gov.record_overrun.assert_not_called()

    def test_zero_token_budget_refusal_is_zero_labelled_before_dispatch(self):
        policy = MagicMock()
        policy.evaluate_simple_strategy.return_value = _pre()
        with (
            patch("harness.simple_answer_lifecycle.governor_for",
                  return_value=("key", self.gov)),
            patch("harness.simple_answer_lifecycle.policy_for",
                  return_value=policy),
            patch("harness.simple_answer_lifecycle.ledger_for",
                  return_value=self.ledger),
            patch("harness.simple_answer_lifecycle._resolve_lane_max_tokens",
                  return_value=0),
            patch("harness.simple_answer_lifecycle.load_chat_history",
                  return_value=[]),
            patch.object(self.agent.transport, "_request_once_cancellable") as post,
        ):
            result = self.agent.run_simple_request(
                "Explain why ice floats in a few sentences.",
                session_id="zero-budget")
        post.assert_not_called()
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["cost_status"], "zero")
        self.assertIn("harness refused before dispatch", result["cost_label"])
        self.assertTrue(result["refused_before_dispatch"])
        self.assertFalse(result.get("usage_unknown", False))
        self.assertIn("no answer tokens", result["defer_reason"])
        _, kwargs = self.ledger.append.call_args
        self.assertEqual(kwargs["status"], "deferred")
        self.assertEqual(kwargs["cost_status"], "zero")
        state = self.agent.lifecycle.load("zero-budget")
        self.assertEqual(state["status"], "deferred")
        answer_calls = [call for key, call in
                        state["usage"]["provider_calls"].items()
                        if ":simple-answer:rung" in key]
        self.assertFalse(answer_calls)

    def _run_ladder(self, ladder, effects, session_id):
        self.agent.settings.panel_pool = list(ladder)
        policy = MagicMock()
        policy.evaluate_simple_strategy.return_value = _pre()
        policy.evaluate_answer.return_value = _post()
        with (
            patch("harness.simple_answer_lifecycle.governor_for",
                  return_value=("key", self.gov)),
            patch("harness.simple_answer_lifecycle.policy_for",
                  return_value=policy),
            patch("harness.simple_answer_lifecycle.ledger_for",
                  return_value=self.ledger),
            patch("harness.simple_answer_lifecycle.governed_completion",
                  side_effect=list(effects)) as generate,
            patch("harness.simple_answer_lifecycle.load_chat_history",
                  return_value=[]),
        ):
            result = self.agent.run_simple_request(
                "How do I make a peanut butter and jelly sandwich?",
                session_id=session_id)
        return result, generate, policy

    def test_primary_refusal_rotates_once_to_fallback_without_a_spend_loop(self):
        second = {
            "content": "Second rung answer.", "model": "rung-b",
            "cost": 0.000003, "input_tokens": 21, "output_tokens": 9,
            "cost_estimated": False,
        }
        result, generate, _ = self._run_ladder(
            ["rung-a", "rung-b"],
            [ProviderSpendLimitError("upstream refused this model",
                                     http_status=402), second],
            "fallback-works")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["response"], "Second rung answer.")
        self.assertEqual(result["model"], "rung-b")
        self.assertEqual(generate.call_count, 2)
        self.assertEqual([c.args[3] for c in generate.call_args_list],
                         ["rung-a", "rung-b"])
        state = self.agent.lifecycle.load("fallback-works")
        answer_calls = [(key, call) for key, call in
                        state["usage"]["provider_calls"].items()
                        if ":simple-answer:rung" in key]
        self.assertEqual(len(answer_calls), 2)
        self.assertEqual(answer_calls[0][1]["status"], "refused")
        self.assertEqual(answer_calls[1][1]["status"], "completed")

    def test_all_rungs_refused_makes_one_attempt_each_and_defers(self):
        result, generate, _ = self._run_ladder(
            ["rung-a", "rung-b"],
            [ProviderSpendLimitError("upstream refused this model",
                                     http_status=402),
             ProviderSpendLimitError("upstream refused this model",
                                     http_status=402)],
            "fallback-exhausted")
        self.assertEqual(result["status"], "deferred")
        self.assertNotEqual(result["status"], "ok")
        self.assertEqual(generate.call_count, 2,
                         "must make one attempt per rung, never a retry loop")
        self.assertEqual([c.args[3] for c in generate.call_args_list],
                         ["rung-a", "rung-b"])
        self.assertIn("could not complete", result["response"])
        self.assertTrue(result["defer_reason"])
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["cost_status"], "zero")
        _, kwargs = self.ledger.append.call_args
        self.assertEqual(kwargs["status"], "deferred")
        self.assertFalse(any(
            call.kwargs.get("status") == "ok"
            for call in self.ledger.append.call_args_list))
        state = self.agent.lifecycle.load("fallback-exhausted")
        self.assertEqual(state["status"], "deferred")
        answer_calls = [call for key, call in
                        state["usage"]["provider_calls"].items()
                        if ":simple-answer:rung" in key]
        self.assertEqual(len(answer_calls), 2)
        self.assertTrue(all(call["status"] == "refused"
                            for call in answer_calls))


class ProviderTruthTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_probe_reports_closed_endpoint_unreachable(self):
        port = _free_closed_port()
        probe = probe_provider_endpoint(
            "http://127.0.0.1:{}/api/v1/chat/completions".format(port))
        self.assertEqual(probe["status"], "UNREACHABLE")
        self.assertIn("cannot reach", probe["detail"])

    def test_status_provider_block_reflects_live_probe(self):
        token = "provider-truth-token"
        calls = {"n": 0}

        def failing_probe():
            calls["n"] += 1
            raise OSError("connection refused")

        httpd = make_server(
            "127.0.0.1", 0, auth_token=token,
            history_dir=self.root / "history",
            backend_probe=lambda: {"status": "OK", "detail": "ok", "next": ""},
            provider_probe=failing_probe, provider_probe_ttl=0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(2)
            httpd.ui.uninstall_event_sink()

        self.addCleanup(stop)
        conn = http.client.HTTPConnection(
            "127.0.0.1", httpd.server_address[1], timeout=5)
        try:
            conn.request("GET", "/api/status",
                         headers={"Host": "127.0.0.1",
                                  "X-Harness-Auth": token})
            resp = conn.getresponse()
            payload = json.loads(resp.read() or b"{}")
        finally:
            conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(payload["provider"]["state"], "unreachable")
        self.assertIn("connection refused", payload["provider"]["error"])
        self.assertTrue(payload["provider"]["endpoint"])
        self.assertEqual(calls["n"], 1)

    def test_service_snapshot_exposes_provider_degraded_from_fresh_state(self):
        state_path = self.root / "state.json"
        state = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "mcp_ok": True, "mcp_tools": 12,
            "served_commit": "deadbeef",
            "provider_state": "unreachable",
            "provider_ok": False,
            "provider_error": "cannot reach http://127.0.0.1:9: refused",
        }
        state_path.write_text(json.dumps(state), encoding="utf-8")
        snap = sc.snapshot("127.0.0.1", 8767, state_file=state_path,
                           probe=lambda port, host: True, cli=True)
        self.assertTrue(snap["running"])
        self.assertTrue(snap["mcp"])
        self.assertEqual(snap["provider_state"], "unreachable")
        self.assertFalse(snap["provider_ok"])
        self.assertTrue(snap["degraded"])
        self.assertIn("cannot reach", snap["provider_error"])

        # A stale marker cannot advertise a live provider state either.
        state["updated_at"] = "2020-01-01T00:00:00+00:00"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        stale = sc.snapshot("127.0.0.1", 8767, state_file=state_path,
                            probe=lambda port, host: True, cli=True)
        self.assertEqual(stale["provider_state"], "unknown")
        self.assertFalse(stale["provider_ok"])
        self.assertFalse(stale["degraded"])

    @unittest.skipUnless(os.name == "nt" and POWERSHELL,
                         "Windows PowerShell required")
    def test_windows_tray_snapshot_reports_provider_offline(self):
        config = self.root / "config"
        supervisor = self.root / "supervisor"
        repo = self.root / "repo"
        for path in (config, supervisor, repo):
            path.mkdir()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        state = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "mcp_ok": True, "mcp_tools": 33,
            "served_commit": "deadbeef",
            "provider_state": "unreachable",
            "provider_ok": False,
            "provider_error": "cannot reach provider endpoint: connection refused",
        }
        (supervisor / "state.json").write_text(
            json.dumps(state), encoding="utf-8")
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT), "-SnapshotJson",
             "-ConfigDir", str(config), "-SupervisorDir", str(supervisor),
             "-Repo", str(repo), "-Port", str(port)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertTrue(snapshot["running"])
        self.assertTrue(snapshot["mcp"])
        self.assertEqual(snapshot["provider_state"], "unreachable")
        self.assertFalse(snapshot["provider_ok"])
        self.assertTrue(snapshot["degraded"])
        self.assertIn("connection refused", snapshot["provider_error"])
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("$itemProvider.Text = 'Provider: off (red)'", text)
        self.assertIn(
            "$tray.Icon = New-Icon $snapshot.gui $snapshot.mcp "
            "$snapshot.cli $snapshot.provider_ok", text)
        self.assertIn("provider={8} degraded={9}", text)
        self.assertIn("$trayText.Length -gt 63", text)
        self.assertIn("Prov {5}", text)


if __name__ == "__main__":
    unittest.main()
