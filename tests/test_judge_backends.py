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
