"""Pluggable apply-gate judge backends (owner scope change #1136 c.8136753922).

Pins the contract: a live judge verdict passes through; an unavailable judge
degrades to a configured alternative (OpenRouter or local OpenAI-compatible
endpoint) or to the named deterministic structural rule, and every verdict
names the backend/model that produced it. A heuristic never clears the gate
under Jev's name; the explicit ``jev`` backend keeps the #826 refusal.
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from harness import judge_backends
from harness.errors import HarnessError
from harness.jev import JevEvaluationResult, LOCAL_HEURISTIC_MODEL

ORIGINAL = "def add(a, b):\n    return a + b\n"
CHANGED = "def add(a, b):\n    return a + b + 1\n"


class _Settings:
    min_confidence = 0.70
    judge = "z-ai/glm-5.3-flash"


class _Policy:
    def __init__(self, result):
        self.settings = _Settings()
        self.result = result
        self.keyed = False
        self.calls = 0

    def evaluate_candidate(self, original, candidate, instruction, file_path,
                           task_id=None):
        self.calls += 1
        return self.result, {"site": "apply", "verdict": self.result.verdict}


class _Transport:
    def __init__(self, status, response):
        self.status = status
        self.response = response
        self.calls = []

    def post(self, url, api_key, payload, **kwargs):
        self.calls.append((url, api_key, payload))
        return self.status, self.response


class _Governor:
    spent = 0.0

    def __init__(self):
        self.actual = []

    def record_actual(self, cost, model):
        self.actual.append((cost, model))


class _MechanicalEvaluator:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def check_diff_mechanics(self, diff, instruction="", file_path="",
                             candidate=None):
        self.calls += 1
        return {"diff": diff}, self.result


class _MechanicalPolicy(_Policy):
    """A policy whose code-owned mechanical checks return a fixed verdict."""

    def __init__(self, result, keyed=False):
        super().__init__(result)
        self.keyed = keyed
        self.evaluator = _MechanicalEvaluator(result)
        self.semantic_calls = 0

    def evaluate_candidate(self, original, candidate, instruction, file_path,
                           task_id=None):
        self.semantic_calls += 1
        raise AssertionError("live semantic evaluator was called")


class _ReservingGovernor:
    def __init__(self):
        self.reserved = []
        self.reconciled = []
        self.actual = []

    def reserve(self, amount, label):
        self.reserved.append((amount, label))
        return "tok-1"

    def reconcile(self, token, actual, lane="apply", scope=None):
        self.reconciled.append((token, actual, lane))

    def record_actual(self, cost, model):
        self.actual.append((cost, model))


class _Ledger:
    def __init__(self):
        self.events = []

    def append(self, event, **fields):
        self.events.append((event, fields))


def _fallback_pass():
    return JevEvaluationResult(
        "pass", 0.0, 1.0, {"mechanical_checks": "passed"},
        ["All local code-owned structural checks passed."],
        is_fallback=True, model=LOCAL_HEURISTIC_MODEL,
        fallback_reason="missing_key")


def _chat_response(content):
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30}}


class JudgeBackendTests(unittest.TestCase):
    def _call(self, policy, *, transport=None, api_key=None, env=None,
              config=None, governor=None, ledger=None):
        return judge_backends.evaluate_candidate(
            jev_policy=policy, original=ORIGINAL, candidate=CHANGED,
            instruction="add one", file_path="math.py", task_id="t1",
            transport=transport, api_key=api_key, governor=governor,
            ledger=ledger, env={} if env is None else env,
            config=config)

    def test_auto_degrades_to_named_deterministic_rule_without_a_judge(self):
        result, structural, backend = self._call(_Policy(_fallback_pass()))
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(result.model, "deterministic-structural")
        self.assertFalse(result.is_fallback)
        self.assertTrue(result.is_passing(0.70))
        self.assertIn("deterministic structural rule", " ".join(result.reasons))
        self.assertEqual(structural["verdict"], "pass")

    def test_openrouter_backend_passes_a_live_verdict_and_names_it(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["implements it"]}'))
        policy = _Policy(_fallback_pass())
        governor, ledger = _Governor(), _Ledger()
        with mock.patch.dict(os.environ, {"HARNESS_CONFIG_DIR": tempfile.gettempdir()}):
            result, structural, backend = self._call(
                policy, transport=transport, api_key="or-key",
                env={"HARNESS_JUDGE_BACKEND": "openrouter",
                     "HARNESS_JUDGE_MODEL": "acme/judge-1"},
                governor=governor, ledger=ledger)
        self.assertEqual(backend, "openrouter")
        self.assertEqual(result.model, "acme/judge-1")
        self.assertEqual(result.verdict, "pass")
        self.assertFalse(result.is_fallback)
        self.assertTrue(result.is_passing(0.70))
        self.assertEqual(transport.calls[0][0],
                         "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(transport.calls[0][1], "or-key")
        self.assertEqual(transport.calls[0][2]["model"], "acme/judge-1")
        self.assertEqual(ledger.events[0][0], "judge_eval")
        self.assertEqual(ledger.events[0][1]["judge_backend"], "openrouter")
        self.assertEqual(governor.actual, [(0.0, "acme/judge-1")])
        self.assertEqual(policy.calls, 1)  # structural checks still ran

    def test_local_backend_posts_to_the_configured_endpoint(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "fail", "confidence": 0.8, "reasons": ["wrong result"]}'))
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport,
            env={"HARNESS_JUDGE_BACKEND": "local",
                 "HARNESS_JUDGE_ENDPOINT": "http://127.0.0.1:11434/v1/chat/completions",
                 "HARNESS_JUDGE_MODEL": "local/qwen3-8b"})
        self.assertEqual(backend, "local")
        self.assertEqual(result.model, "local/qwen3-8b")
        self.assertEqual(result.verdict, "fail")
        self.assertFalse(result.is_passing(0.70))
        self.assertEqual(transport.calls[0][0],
                         "http://127.0.0.1:11434/v1/chat/completions")

    def test_a_failed_api_judge_degrades_to_the_named_deterministic_rule(self):
        transport = _Transport(503, {"error": "down"})
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"})
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(result.model, "deterministic-structural")
        self.assertTrue(result.is_passing(0.70))
        self.assertIn("http_503", " ".join(result.reasons))

    def test_malformed_api_judge_output_degrades_and_is_named(self):
        transport = _Transport(200, _chat_response("not json at all"))
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("malformed_response", " ".join(result.reasons))

    def test_auto_prefers_openrouter_when_no_jev_key_and_an_openrouter_key(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.95, "reasons": ["ok"]}'))
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={})
        self.assertEqual(backend, "openrouter")
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(transport.calls[0][0],
                         "https://openrouter.ai/api/v1/chat/completions")

    def test_explicit_jev_backend_returns_the_fallback_unchanged(self):
        fallback = _fallback_pass()
        result, _structural, backend = self._call(
            _Policy(fallback), env={"HARNESS_JUDGE_BACKEND": "jev"})
        self.assertEqual(backend, "jev")
        self.assertTrue(result.is_fallback)
        self.assertEqual(result.model, LOCAL_HEURISTIC_MODEL)

    def test_deterministic_backend_never_calls_a_model(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "fail", "confidence": 0.99, "reasons": ["should not be used"]}'))
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "deterministic"})
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(transport.calls, [])

    def test_unknown_backend_name_falls_back_to_auto(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}'))
        _result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "not-a-backend"})
        self.assertEqual(backend, "openrouter")

    def test_structural_refusal_blocks_an_api_pass_without_calling_judge(self):
        """Codex P1 on PR #1203: mechanical fail hard-fails before an API
        judge verdict is accepted or the API is even called."""
        mechanical_fail = JevEvaluationResult(
            "fail", 0.0, 0.0, {"ast_parse_ok": False},
            ["candidate does not parse as Python"], is_fallback=False,
            model="jev-latest")
        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.99, "reasons": ["ok"]}'))
        for backend_name in ("auto", "openrouter"):
            policy = _MechanicalPolicy(mechanical_fail)
            result, structural, backend = self._call(
                policy, transport=transport, api_key="or-key",
                env={"HARNESS_JUDGE_BACKEND": backend_name})
            self.assertEqual(transport.calls, [])
            self.assertEqual(result.verdict, "fail")
            self.assertEqual(result.model, "structural-mechanics")
            self.assertEqual(structural["judge_backend"], "structural-mechanics")
            self.assertEqual(backend, "structural-mechanics")
            self.assertEqual(policy.semantic_calls, 0)
            self.assertEqual(policy.evaluator.calls, 1)

    def test_deterministic_backend_uses_mechanical_checks_only_when_keyed(self):
        """Codex P1 on PR #1203: even with a Jev key configured, the
        deterministic backend never makes a live semantic (paid) Jev call."""
        policy = _MechanicalPolicy(JevEvaluationResult(
            "pass", 0.0, 1.0, {"mechanical_checks": "passed"},
            ["All local code-owned structural checks passed."],
            is_fallback=False, model="jev-latest"), keyed=True)
        transport = _Transport(500, {})
        result, _structural, backend = self._call(
            policy, transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "deterministic"})
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(result.model, "deterministic-structural")
        self.assertEqual(result.verdict, "pass")
        self.assertFalse(result.is_fallback)
        self.assertEqual(policy.semantic_calls, 0)
        self.assertEqual(policy.evaluator.calls, 1)
        self.assertEqual(transport.calls, [])

    def test_paid_api_judge_reserves_and_settles_actual_cost(self):
        """Codex P1 on PR #1203: API judge spend is reserved and settled."""
        response = _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}')
        response["usage"]["cost"] = 0.0002
        transport = _Transport(200, response)
        governor, ledger = _ReservingGovernor(), _Ledger()
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter",
                 "HARNESS_JUDGE_MODEL": "acme/judge-1"},
            governor=governor, ledger=ledger)
        self.assertEqual(backend, "openrouter")
        self.assertEqual(len(governor.reserved), 1)
        amount, label = governor.reserved[0]
        self.assertGreater(amount, 0.0)
        self.assertEqual(label, "judge:acme/judge-1")
        self.assertEqual(governor.reconciled, [("tok-1", 0.0002, "judge")])
        self.assertEqual(governor.actual, [])
        self.assertAlmostEqual(result.cost, 0.0002)
        self.assertAlmostEqual(ledger.events[0][1]["cost"], 0.0002)

    def test_malformed_billed_judge_response_still_settles_its_cost(self):
        response = _chat_response("not json")
        response["usage"]["cost"] = 0.0001
        transport = _Transport(200, response)
        governor = _ReservingGovernor()
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, governor=governor)
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(governor.reconciled, [("tok-1", 0.0001, "judge")])
        self.assertIn("malformed_response", " ".join(result.reasons))

    def test_judge_reserve_refusal_degrades_without_calling_the_api(self):
        class _RefusingGovernor:
            def __init__(self):
                self.actual = []

            def reserve(self, amount, label):
                raise HarnessError("budget ceiling reached")

            def record_actual(self, cost, model):
                self.actual.append((cost, model))

        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}'))
        governor = _RefusingGovernor()
        result, _structural, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, governor=governor)
        self.assertEqual(transport.calls, [])
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("budget_refused", " ".join(result.reasons))

    def test_parse_json_content_edges_and_fenced_or_prose_wrapped_json(self):
        self.assertIsNone(judge_backends._parse_json_content(""))
        self.assertIsNone(judge_backends._parse_json_content("[]"))
        fenced = '```json\n{"verdict": "pass"}\n```'
        self.assertEqual(judge_backends._parse_json_content(fenced)["verdict"],
                         "pass")
        prose = 'Result: {"verdict": "fail"} thanks'
        self.assertEqual(judge_backends._parse_json_content(prose)["verdict"],
                         "fail")
        self.assertIsNone(judge_backends._parse_json_content("x {not json} y"))

    def test_settle_judge_swallows_governor_failures_and_handles_no_governor(self):
        judge_backends._settle_judge(None, "tok", 0.1, "m")

        class _TypeFallback:
            def reconcile(self, token, cost):
                raise ValueError("still broken")

        judge_backends._settle_judge(_TypeFallback(), "tok", 0.1, "m")

        class _ReconcileRaises:
            def reconcile(self, token, cost, lane="apply"):
                raise RuntimeError("ledger down")

        judge_backends._settle_judge(_ReconcileRaises(), "tok", 0.1, "m")

        class _RecordRaises:
            def record_actual(self, cost, model):
                raise RuntimeError("ledger down")

        judge_backends._settle_judge(_RecordRaises(), None, 0.1, "m")

    def test_missing_jev_policy_is_a_named_refusal(self):
        with self.assertRaises(HarnessError):
            judge_backends.evaluate_candidate(
                jev_policy=None, original=ORIGINAL, candidate=CHANGED,
                instruction="x", file_path="math.py", env={}, config={})

    def test_transport_missing_and_transport_exception_degrade_and_settle(self):
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=None, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("transport_missing", " ".join(result.reasons))

        class _Boom:
            def post(self, *args, **kwargs):
                raise RuntimeError("offline")

        governor = _ReservingGovernor()
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=_Boom(), api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, config={},
            governor=governor)
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("transport_failure", " ".join(result.reasons))
        self.assertEqual(governor.reconciled, [("tok-1", 0.0, "judge")])

    def test_response_shape_verdict_and_confidence_edge_branches(self):
        malformed_verdict = _Transport(200, _chat_response(
            '{"verdict": "maybe", "confidence": 0.4}'))
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=malformed_verdict,
            api_key="or-key", env={"HARNESS_JUDGE_BACKEND": "openrouter"},
            config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("malformed_response", " ".join(result.reasons))

        bad_shape = {"choices": "oops",
                     "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=_Transport(200, bad_shape),
            api_key="or-key", env={"HARNESS_JUDGE_BACKEND": "openrouter"},
            config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("malformed_response", " ".join(result.reasons))

        odd_fields = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": "high", "reasons": "one"}'))
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=odd_fields, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, config={})
        self.assertEqual(backend, "openrouter")
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(result.confidence, 0.5)
        self.assertEqual(result.reasons, ["one"])

    def test_explicit_missing_key_and_missing_local_endpoint_degrade(self):
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), env={"HARNESS_JUDGE_BACKEND": "openrouter"},
            config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("missing_key", " ".join(result.reasons))
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), env={"HARNESS_JUDGE_BACKEND": "local"},
            config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertIn("local_endpoint_missing", " ".join(result.reasons))

    def test_structural_refusal_with_empty_reasons_supplies_a_default(self):
        failing = JevEvaluationResult(
            "fail", 0.0, 0.0, {}, [], is_fallback=False, model="jev-latest")
        result, _s, backend = self._call(
            _MechanicalPolicy(failing), transport=_Transport(200, {}),
            api_key="or-key", env={"HARNESS_JUDGE_BACKEND": "auto"}, config={})
        self.assertEqual(backend, "structural-mechanics")
        self.assertEqual(result.reasons,
                         ["code-owned structural checks refused the candidate"])

    def test_ledger_append_failure_never_breaks_a_live_verdict(self):
        class _BadLedger:
            def append(self, *args, **kwargs):
                raise RuntimeError("disk full")

        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}'))
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=transport, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "openrouter"}, config={},
            ledger=_BadLedger())
        self.assertEqual(backend, "openrouter")
        self.assertEqual(result.verdict, "pass")

    def test_auto_uses_a_configured_local_endpoint_and_reports_both_failures(self):
        transport = _Transport(200, _chat_response(
            '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}'))
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=transport,
            env={"HARNESS_JUDGE_BACKEND": "auto",
                 "HARNESS_JUDGE_ENDPOINT": "http://127.0.0.1:9/v1/chat/completions",
                 "HARNESS_JUDGE_MODEL": "local/m"}, config={})
        self.assertEqual(backend, "local")
        self.assertEqual(transport.calls[0][0],
                         "http://127.0.0.1:9/v1/chat/completions")
        dead = _Transport(503, {})
        result, _s, backend = self._call(
            _Policy(_fallback_pass()), transport=dead, api_key="or-key",
            env={"HARNESS_JUDGE_BACKEND": "auto",
                 "HARNESS_JUDGE_ENDPOINT": "http://127.0.0.1:9/v1/chat/completions",
                 "HARNESS_JUDGE_MODEL": "local/m"}, config={})
        self.assertEqual(backend, "deterministic-structural")
        self.assertEqual(len(dead.calls), 2)
        self.assertIn("local: http_503", " ".join(result.reasons))

    def test_config_json_supplies_the_backend_and_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"judge_backend": "openrouter",
                           "judge_model": "acme/from-config"}, fh)
            transport = _Transport(200, _chat_response(
                '{"verdict": "pass", "confidence": 0.9, "reasons": ["ok"]}'))
            result, _structural, backend = self._call(
                _Policy(_fallback_pass()), transport=transport, api_key="or-key",
                env={"HARNESS_CONFIG_DIR": tmp})
        self.assertEqual(backend, "openrouter")
        self.assertEqual(result.model, "acme/from-config")


if __name__ == "__main__":
    unittest.main()
