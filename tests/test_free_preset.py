"""Free-optimization preset + free-pool admission baseline.

Hermetic: a recording transport and scripted completers supply every
response; no network, no provider key. The preset tests mirror the
stealth gate tests in test_direct_compat.py; the baseline tests drive
harness.free_baseline with completers that answer from ground truth.
"""
import os
import unittest
from unittest import mock

from harness import config
from harness.chat import chat
from harness.config import (FREE_CATALOG_ONLY, FREE_LADDER_RATIONALE,
                            FREE_OPTIMIZED_POOL,
                            FREE_TIER2_CLOUDFLARE_POOL,
                            FREE_TIER2_GOOGLEAI_POOL, FREE_TIER2_NIM_POOL,
                            FREE_TIER2_TOKENROUTER_POOL, FREE_TIER2_ZAI_POOL,
                            free_ladder, free_qualifies, load_settings)
from harness.errors import HarnessError
from harness.free_baseline import (ACTIVITIES, ladder_admission,
                                   run_baseline)

KILO_ID = "kilo/stealth/glyph-cluster"
MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]


class RecordingTransport:
    def __init__(self, resps):
        self.resps = list(resps)
        self.calls = []

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append((url, api_key, payload))
        status, resp = self.resps[min(len(self.calls) - 1,
                                      len(self.resps) - 1)]
        return status, resp

    def get(self, url, api_key, timeout=15):
        raise AssertionError("free preset tests must not GET")


def _resp(content="ok", **usage):
    return {"choices": [{"message": {"content": content},
                         "finish_reason": "stop"}],
            "usage": dict(usage)}


class _IsolatedHome(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        for name in ("HARNESS_MODEL_PRESET", "OPENROUTER_API_KEY",
                     "GROQ_API_KEY", "CEREBRAS_API_KEY", "KILO_API_KEY",
                     "TOKENROUTER_API_KEY", "HARNESS_TOKENROUTER_KEY",
                     "NVIDIA_API_KEY", "HARNESS_NVIDIA_KEY",
                     "ZAI_API_KEY", "HARNESS_ZAI_KEY",
                     "CLOUDFLARE_API_TOKEN", "HARNESS_CLOUDFLARE_KEY",
                     "CLOUDFLARE_ACCOUNT_ID",
                     "GOOGLE_API_KEY", "HARNESS_GOOGLE_KEY",
                     "FIREWORKS_API_KEY", "META_API_KEY", "MUSE_API_KEY"):
            os.environ.pop(name, None)
        self._tmp = mock.patch.object(
            config, "CONFIG_DIR", "/nonexistent-free-preset-test")
        self._tmp.start()

    def tearDown(self):
        self._tmp.stop()
        os.environ.clear()
        os.environ.update(self._env)
        config._LOADED_MODEL_PRESET = ""


class FreePresetTests(_IsolatedHome):
    def setUp(self):
        super().setUp()
        os.environ["HARNESS_MODEL_PRESET"] = "free"

    def tearDown(self):
        config._LOADED_MODEL_PRESET = ""
        super().tearDown()

    def test_qualifying_predicate(self):
        self.assertTrue(free_qualifies(KILO_ID))
        self.assertTrue(free_qualifies("kilo/kilo-auto/free"))
        self.assertTrue(free_qualifies("google/gemma-4-31b-it:free"))
        self.assertTrue(free_qualifies("openrouter/free"))
        # Nonzero committed offers never qualify.
        self.assertFalse(free_qualifies("groq/openai/gpt-oss-120b"))
        self.assertFalse(free_qualifies("cerebras/gpt-oss-120b"))
        # No committed price fails closed.
        self.assertFalse(free_qualifies("openai/gpt-4o-mini"))
        self.assertFalse(free_qualifies("kilo/no-such-model"))

    def test_ladder_is_fully_qualified_and_rationalized(self):
        for model in FREE_OPTIMIZED_POOL:
            self.assertTrue(free_qualifies(model), model)
            self.assertIn(model, FREE_LADDER_RATIONALE)
        # Tier 1 (stealth, keyless) heads the ladder.
        self.assertEqual(FREE_OPTIMIZED_POOL[0], KILO_ID)
        # Catalog-only models are never ladder rungs.
        for model in FREE_CATALOG_ONLY:
            self.assertNotIn(model, FREE_OPTIMIZED_POOL)

    def test_kilo_tier2_dispatches_under_the_preset(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        status, _ = chat(transport, "or-key", "kilo/kilo-auto/free",
                         MESSAGES, 64)
        self.assertEqual(status, 200)

    def test_paid_model_is_refused_before_http(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with self.assertRaisesRegex(HarnessError, "free preset"):
            chat(transport, "or-key", "openai/gpt-4o-mini", MESSAGES, 64)
        self.assertEqual(transport.calls, [])

    def test_load_settings_under_the_preset(self):
        settings = load_settings(overrides={"model_preset": "free"})
        self.assertEqual(settings.model_preset, "free")
        self.assertEqual(settings.max_cost, 0.0)
        self.assertEqual(settings.task_max_cost, 0.0)
        self.assertFalse(settings.allow_escalation)
        self.assertEqual(settings.apply_pool, FREE_OPTIMIZED_POOL)
        self.assertEqual(settings.local_pool, FREE_OPTIMIZED_POOL)
        self.assertEqual(settings.judge, "google/gemma-4-31b-it:free")

    def test_tokenrouter_rungs_qualify_but_are_key_gated(self):
        for model in FREE_TIER2_TOKENROUTER_POOL:
            self.assertTrue(free_qualifies(model), model)
            self.assertIn(model, FREE_LADDER_RATIONALE)
            # Catalog-only until a key is present: not static rungs.
            self.assertNotIn(model, FREE_OPTIMIZED_POOL)
        # The bare TokenRouter DeepSeek id is catalog paid: promo
        # billing is not a committed $0 price, so it never qualifies.
        self.assertFalse(free_qualifies(
            "tokenrouter/deepseek/deepseek-v4.1-flash-1017"))
        self.assertEqual(free_ladder(""), FREE_OPTIMIZED_POOL)
        ladder = free_ladder("t-key")
        self.assertEqual(ladder[:4], FREE_OPTIMIZED_POOL[:4])
        self.assertEqual(ladder[4:6], FREE_TIER2_TOKENROUTER_POOL)
        self.assertEqual(ladder[6:], FREE_OPTIMIZED_POOL[4:])

    def test_load_settings_with_a_tokenrouter_key_arms_tier2c(self):
        settings = load_settings(overrides={
            "model_preset": "free", "tokenrouter_key": "t-key"})
        self.assertEqual(settings.tokenrouter_key, "t-key")
        self.assertEqual(settings.apply_pool, free_ladder("t-key"))
        for model in FREE_TIER2_TOKENROUTER_POOL:
            self.assertIn(model, settings.apply_pool)
            self.assertIn(model, settings.local_pool)

    def test_tokenrouter_dispatch_under_the_preset(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        status, _ = chat(
            transport, "or-key",
            "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
            MESSAGES, 64, tokenrouter_key="t-key")
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(
            url, "https://api.tokenrouter.com/v1/chat/completions")
        self.assertEqual(key, "t-key")
        # No key: refused before HTTP, never a placeholder post.
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with self.assertRaisesRegex(HarnessError, "TokenRouter key missing"):
            chat(transport, "or-key",
                 "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
                 MESSAGES, 64)
        self.assertEqual(transport.calls, [])
        # The bare paid id is refused by the free gate itself.
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with self.assertRaisesRegex(HarnessError, "free preset"):
            chat(transport, "or-key",
                 "tokenrouter/deepseek/deepseek-v4.1-flash-1017",
                 MESSAGES, 64, tokenrouter_key="t-key")
        self.assertEqual(transport.calls, [])

    def test_nim_zai_rungs_qualify_but_are_key_gated(self):
        for pool in (FREE_TIER2_NIM_POOL, FREE_TIER2_ZAI_POOL):
            for model in pool:
                self.assertTrue(free_qualifies(model), model)
                self.assertIn(model, FREE_LADDER_RATIONALE)
                self.assertNotIn(model, FREE_OPTIMIZED_POOL)
        # Z.ai's paid Flash never qualifies on its name.
        self.assertFalse(free_qualifies("zai/glm-5.3-flash"))
        # No keys: the ladder is exactly the static pool.
        self.assertEqual(free_ladder("", "", ""), FREE_OPTIMIZED_POOL)
        # All keys: keyed tiers stack in order after the keyless tiers.
        ladder = free_ladder("t-key", "nv-key", "z-key")
        head = len(FREE_OPTIMIZED_POOL[:4])
        n_tr = len(FREE_TIER2_TOKENROUTER_POOL)
        n_nim = len(FREE_TIER2_NIM_POOL)
        n_zai = len(FREE_TIER2_ZAI_POOL)
        self.assertEqual(ladder[:head], FREE_OPTIMIZED_POOL[:4])
        self.assertEqual(ladder[head:head + n_tr],
                         FREE_TIER2_TOKENROUTER_POOL)
        self.assertEqual(ladder[head + n_tr:head + n_tr + n_nim],
                         FREE_TIER2_NIM_POOL)
        self.assertEqual(
            ladder[head + n_tr + n_nim:head + n_tr + n_nim + n_zai],
            FREE_TIER2_ZAI_POOL)
        self.assertEqual(ladder[head + n_tr + n_nim + n_zai:],
                         FREE_OPTIMIZED_POOL[4:])
        # One key arms only its own tier.
        ladder = free_ladder("", "nv-key", "")
        self.assertEqual(ladder[head:head + n_nim], FREE_TIER2_NIM_POOL)
        for model in FREE_TIER2_TOKENROUTER_POOL + FREE_TIER2_ZAI_POOL:
            self.assertNotIn(model, ladder)

    def test_load_settings_with_nim_zai_keys_arms_tiers_2d_2e(self):
        settings = load_settings(overrides={
            "model_preset": "free", "nim_key": "nv-key",
            "zai_key": "z-key"})
        self.assertEqual(settings.nim_key, "nv-key")
        self.assertEqual(settings.zai_key, "z-key")
        self.assertEqual(settings.apply_pool,
                         free_ladder("", "nv-key", "z-key"))
        for model in FREE_TIER2_NIM_POOL + FREE_TIER2_ZAI_POOL:
            self.assertIn(model, settings.apply_pool)
            self.assertIn(model, settings.local_pool)

    def test_nim_zai_dispatch_under_the_preset(self):
        for mid, url, kw, msg in (
                ("nim/z-ai/glm-5.3-flash",
                 "https://integrate.api.nvidia.com/v1/chat/completions",
                 {"nim_key": "nv-key"}, "NVIDIA NIM key missing"),
                ("zai/glm-4.7-flash",
                 "https://api.z.ai/api/paas/v4/chat/completions",
                 {"zai_key": "z-key"}, "Z.ai key missing")):
            transport = RecordingTransport([(200, _resp(cost=0.0))])
            status, _ = chat(transport, "or-key", mid, MESSAGES, 64,
                             **kw)
            self.assertEqual(status, 200)
            (got_url, key, _), = transport.calls
            self.assertEqual(got_url, url)
            self.assertEqual(key, list(kw.values())[0])
            transport = RecordingTransport([(200, _resp(cost=0.0))])
            with self.assertRaisesRegex(HarnessError, msg):
                chat(transport, "or-key", mid, MESSAGES, 64)
            self.assertEqual(transport.calls, [])

    def test_cloudflare_google_rungs_qualify_but_are_key_gated(self):
        for pool in (FREE_TIER2_CLOUDFLARE_POOL, FREE_TIER2_GOOGLEAI_POOL):
            for model in pool:
                self.assertTrue(free_qualifies(model), model)
                self.assertIn(model, FREE_LADDER_RATIONALE)
                self.assertNotIn(model, FREE_OPTIMIZED_POOL)
        # Cloudflare needs token AND account id; Google needs its key.
        self.assertEqual(free_ladder("", "", "", "cf-key", ""),
                         FREE_OPTIMIZED_POOL)
        self.assertEqual(free_ladder("", "", "", "", "acct", ""),
                         FREE_OPTIMIZED_POOL)
        ladder = free_ladder("", "", "", "cf-key", "acct", "g-key")
        head = len(FREE_OPTIMIZED_POOL[:4])
        self.assertEqual(ladder[head:head + 8], FREE_TIER2_CLOUDFLARE_POOL)
        self.assertEqual(ladder[head + 8:head + 13],
                         FREE_TIER2_GOOGLEAI_POOL)
        self.assertEqual(ladder[head + 13:], FREE_OPTIMIZED_POOL[4:])

    def test_load_settings_with_cloudflare_google_keys_arms_2f_2g(self):
        settings = load_settings(overrides={
            "model_preset": "free", "cloudflare_key": "cf-key",
            "cloudflare_account_id": "acct", "google_key": "g-key"})
        self.assertEqual(settings.cloudflare_key, "cf-key")
        self.assertEqual(settings.cloudflare_account_id, "acct")
        self.assertEqual(settings.google_key, "g-key")
        for model in (FREE_TIER2_CLOUDFLARE_POOL
                      + FREE_TIER2_GOOGLEAI_POOL):
            self.assertIn(model, settings.apply_pool)
            self.assertIn(model, settings.local_pool)

    def test_cloudflare_google_dispatch_under_the_preset(self):
        with mock.patch.dict(os.environ,
                             {"CLOUDFLARE_ACCOUNT_ID": "acct-123"}):
            transport = RecordingTransport([(200, _resp(cost=0.0))])
            status, _ = chat(
                transport, "or-key",
                "cloudflare/@cf/meta/llama-3.1-8b-instruct",
                MESSAGES, 64, cloudflare_key="cf-key")
            self.assertEqual(status, 200)
            (url, key, _), = transport.calls
            self.assertEqual(
                url, "https://api.cloudflare.com/client/v4/accounts/"
                "acct-123/ai/v1/chat/completions")
            self.assertEqual(key, "cf-key")
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        status, _ = chat(transport, "or-key",
                         "googleai/gemini-flash-lite-latest",
                         MESSAGES, 64, google_key="g-key")
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(
            url, "https://generativelanguage.googleapis.com"
            "/v1beta/openai/chat/completions")
        self.assertEqual(key, "g-key")
        # Missing keys refuse before HTTP on both lanes.
        for mid, msg in (
                ("cloudflare/@cf/meta/llama-3.1-8b-instruct",
                 "Cloudflare key missing"),
                ("googleai/gemini-flash-lite-latest",
                 "Google AI key missing")):
            transport = RecordingTransport([(200, _resp(cost=0.0))])
            with self.assertRaisesRegex(HarnessError, msg):
                chat(transport, "or-key", mid, MESSAGES, 64)
            self.assertEqual(transport.calls, [])

    def test_load_settings_refuses_a_paid_pool_override(self):
        with self.assertRaisesRegex(HarnessError, "free preset"):
            load_settings(overrides={
                "model_preset": "free",
                "apply_pool": "deepseek/deepseek-v4-flash"})

    def test_stealth_preset_still_stricter(self):
        settings = load_settings(overrides={"model_preset": "stealth"})
        self.assertEqual(settings.apply_pool, [KILO_ID])


class _ScriptedCompleter:
    """Answers probes from a prompt-substring -> response table."""

    def __init__(self, table, default=""):
        self.table = table
        self.default = default
        self.prompts = []

    def __call__(self, model, prompt, max_tokens):
        self.prompts.append(prompt)
        for needle, answer in self.table:
            if needle in prompt:
                return answer
        return self.default


class BaselineTests(unittest.TestCase):
    def test_perfect_completer_scores_tier2_everywhere(self):
        table = [
            ("get_weather", '{"name": "get_weather", "arguments": '
             '{"city": "Hilo"}}'),
            ("add_reminder", '{"name": "add_reminder", "arguments": '
             '{"text": "call the supplier", "days": 3}}'),
            ('{"city": "Hilo"', '{"city": "Hilo", "temp_c": 27, '
             '"unit": "celsius"}'),
            ('{"a": {"b": [1, 2, 3]}', '{"a": {"b": [1, 2, 3]}, "ok": true}'),
            ("Order ORD-8412", '{"order": "ORD-8412", "total": "$57.25"}'),
            ("Invoice INV-2091", '{"invoice": "INV-2091", '
             '"due": "2026-12-01", "amount": "1,204.50"}'),
            ("four lanes", "REFUTED"),
            ("changed the public API", "REFUTED"),
            ("input 5?", "24"),
            ("input 'abc'?", "cba3"),
            ("clamp(x, lo, hi)", "```python\ndef clamp(x, lo, hi):\n"
             "    return max(lo, min(hi, x))\n```"),
            ("median3(a, b, c)", "```python\ndef median3(a, b, c):\n"
             "    return sorted([a, b, c])[1]\n```"),
            ("tide tables", "It is a Python CLI that parses tide tables "
             "from CSV files and prints a weekly chart."),
            ("Rust daemon", "A Rust daemon that copies changed files to "
             "a USB drive when they change."),
            ("exactly three lines", "alpha\nbeta\ngamma"),
            ("RESULT=<sum>", "RESULT=42"),
            ("vault code", "KESTREL-419"),
            ("two PINs", "7315,2084"),
            ("good morning", "Buenos días"),
            ("committee approved", "The committee approved the budget "
             "on Friday."),
        ]
        record = run_baseline(_ScriptedCompleter(table), "test/model")
        self.assertEqual(set(record["activities"]), set(ACTIVITIES))
        for activity, result in record["activities"].items():
            self.assertEqual(result["tier"], 2, activity)
        self.assertEqual(ladder_admission(record), ACTIVITIES)
        self.assertTrue(record["probationary"])
        self.assertEqual(record["operational"]["errors"], 0)

    def test_adaptive_layer_skips_hard_after_core_failure(self):
        completer = _ScriptedCompleter([], default="no idea")
        record = run_baseline(completer, "test/weak")
        # One call per activity: the hard probe never runs after a
        # core failure.
        self.assertEqual(len(completer.prompts), len(ACTIVITIES))
        self.assertTrue(all(r["tier"] == 0
                            for r in record["activities"].values()))
        self.assertEqual(ladder_admission(record), [])

    def test_errors_count_as_failures_and_are_recorded(self):
        def boom(model, prompt, max_tokens):
            raise RuntimeError("HTTP 503")
        record = run_baseline(boom, "test/down")
        self.assertEqual(record["operational"]["errors"], len(ACTIVITIES))
        self.assertTrue(all(r["tier"] == 0
                            for r in record["activities"].values()))


if __name__ == "__main__":
    unittest.main()
