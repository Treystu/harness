"""Free-optimization preset + free-pool admission baseline.

Hermetic: a recording transport and scripted completers supply every
response; no network, no provider key. The preset tests mirror the
stealth gate tests in test_direct_compat.py; the baseline tests drive
harness.free_baseline with completers that answer from ground truth.
"""
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from harness import config, free_baseline
from harness.chat import chat, chat_routed
from harness.config import (FREE_CATALOG_ONLY, FREE_LADDER_RATIONALE,
                            FREE_OPTIMIZED_POOL,
                            FREE_TIER2_CLOUDFLARE_POOL,
                            FREE_TIER2_GOOGLEAI_POOL, FREE_TIER2_NIM_POOL,
                            FREE_TIER2_TOKENROUTER_POOL, FREE_TIER2_ZAI_POOL,
                            free_ladder, free_qualifies, load_settings)
from harness.errors import HarnessError
from harness.free_baseline import (ACTIVITIES, GENERATED_CODE_TIMEOUT_S,
                                   NO_CONTENT_PREFIX, _run_generated_code,
                                   ladder_admission, run_baseline)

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
                     "GROQ_API_KEY", "HARNESS_GROQ_KEY",
                     "CEREBRAS_API_KEY", "HARNESS_CEREBRAS_KEY",
                     "KILO_API_KEY", "HARNESS_KILO_KEY",
                     "TOKENROUTER_API_KEY", "HARNESS_TOKENROUTER_KEY",
                     "NVIDIA_API_KEY", "HARNESS_NVIDIA_KEY",
                     "ZAI_API_KEY", "HARNESS_ZAI_KEY",
                     "CLOUDFLARE_API_TOKEN", "HARNESS_CLOUDFLARE_KEY",
                     "CLOUDFLARE_ACCOUNT_ID",
                     "GOOGLE_API_KEY", "HARNESS_GOOGLE_KEY",
                     "FIREWORKS_API_KEY", "HARNESS_FIREWORKS_KEY",
                     "META_API_KEY", "HARNESS_META_KEY",
                     "MUSE_API_KEY"):
            os.environ.pop(name, None)
        # The key resolvers also read ~/.config/scmorc via expanduser,
        # which the CONFIG_DIR patch below does not cover: point HOME
        # (and USERPROFILE, its Windows counterpart) at an empty temp
        # home so a developer machine's real key files cannot leak
        # keyed rungs into these tests.
        self._home = tempfile.mkdtemp(prefix="harness-test-home-")
        os.environ["HOME"] = self._home
        os.environ["USERPROFILE"] = self._home
        self._tmp = mock.patch.object(
            config, "CONFIG_DIR", "/nonexistent-free-preset-test")
        self._tmp.start()

    def tearDown(self):
        self._tmp.stop()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self._home, ignore_errors=True)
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
        self.assertEqual(ladder[4:8], FREE_TIER2_TOKENROUTER_POOL)
        self.assertEqual(ladder[8:], FREE_OPTIMIZED_POOL[4:])

    def test_tokenrouter_2026_12_15_expansion_rungs(self):
        # The two -free ids TokenRouter's 2026-12-15 free-tier
        # announcement added ($0 for every account, $0/M in and out)
        # qualify at a committed $0 and join the ladder only when a
        # TokenRouter key is present, in the 1017 -free shape.
        for model in (
                "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
                "tokenrouter/z-ai/glm-5.3-flash-free"):
            self.assertTrue(free_qualifies(model), model)
            self.assertIn(model, FREE_LADDER_RATIONALE)
            self.assertIn(model, FREE_TIER2_TOKENROUTER_POOL)
            self.assertNotIn(model, free_ladder(""))
            self.assertIn(model, free_ladder("t-key"))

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

    def test_scmorc_key_in_an_unisolated_home_would_leak(self):
        # Control: pointed at a home carrying a scmorc key, the
        # resolver finds it -- that is the leak the fixture exists to
        # close, and the reason HOME is isolated in setUp.
        fake_home = tempfile.mkdtemp(prefix="harness-fake-home-")
        try:
            scmorc = os.path.join(fake_home, ".config", "scmorc")
            os.makedirs(scmorc)
            key_path = os.path.join(scmorc, "tokenrouter.env")
            with open(key_path, "w") as f:
                f.write("TOKENROUTER_API_KEY=" "fixture-leak-key-123\n")
            os.chmod(key_path, 0o600)
            with mock.patch.dict(os.environ, {"HOME": fake_home,
                                               "USERPROFILE": fake_home}):
                self.assertEqual(config.resolve_tokenrouter_key(),
                                 "fixture-leak-key-123")
        finally:
            shutil.rmtree(fake_home, ignore_errors=True)
        # Under the fixture's isolated HOME, the same load resolves no
        # key and arms no keyed tier.
        settings = load_settings(overrides={"model_preset": "free"})
        self.assertFalse(settings.tokenrouter_key)
        self.assertEqual(settings.apply_pool, FREE_OPTIMIZED_POOL)

    def test_cloudflare_account_id_from_settings_threads_to_url(self):
        # No CLOUDFLARE_ACCOUNT_ID in the environment (the fixture pops
        # it) and no key files (isolated HOME): the account id can only
        # arrive via Settings, threaded through chat_routed to the URL.
        settings = load_settings(overrides={
            "model_preset": "free", "cloudflare_key": "cf-key",
            "cloudflare_account_id": "acct-from-settings"})
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        status, _ = chat_routed(
            transport, "or-key",
            "cloudflare/@cf/meta/llama-3.1-8b-instruct",
            MESSAGES, 64, settings=settings)
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(
            url, "https://api.cloudflare.com/client/v4/accounts/"
            "acct-from-settings/ai/v1/chat/completions")
        self.assertEqual(key, "cf-key")

    def test_stealth_preset_still_stricter(self):
        settings = load_settings(overrides={"model_preset": "stealth"})
        # General form (Patch 3 rework): every surface is exactly the
        # committed qualifying set -- Kilo pool UNION qualifying OpenRouter
        # ids -- still stricter than the free preset (qualifying-only,
        # $0-only, no paid saturation). Was [KILO_ID] before the rework.
        self.assertEqual(settings.apply_pool,
                         config.stealth_qualifying_pool())
        self.assertIn(KILO_ID, settings.apply_pool)


class StealthCompositionTests(_IsolatedHome):
    """Patch 3 pinning tests: the stealth surfaces compose the UNION of
    the Kilo pool qualifiers and the qualifying OpenRouter ids from the
    committed catalog snapshot -- never one side alone.

    Snapshot-derived, not live-derived: the expected OpenRouter ids are
    computed from the committed snapshot (the same source the code
    reads), so the test passes whether or not any drop is still live.
    The snapshot's only qualifying OpenRouter id today is
    ``stealth/tinsel-alpha`` (expiration 2026-12-08); if a later
    re-capture drops it, the Kilo half still pins the union and the
    OpenRouter half follows the snapshot.
    """

    def _expected_openrouter_ids(self):
        return [mid for mid in
                sorted(config._load_openrouter_catalog_snapshot())
                if config.stealth_qualifies(mid)
                and mid not in config.DEFAULT_KILO_POOL]

    def test_qualifying_pool_is_kilo_union_openrouter(self):
        pool = config.stealth_qualifying_pool()
        self.assertIn(KILO_ID, pool)
        expected_or = self._expected_openrouter_ids()
        self.assertTrue(
            expected_or,
            "snapshot has no qualifying OpenRouter id to pin")
        for mid in expected_or:
            self.assertIn(mid, pool)
        # Order is load-bearing too: Kilo first, then sorted OpenRouter.
        self.assertEqual(pool, [KILO_ID] + expected_or)

    def test_stealth_preset_surfaces_contain_both_sides(self):
        settings = load_settings(overrides={"model_preset": "stealth"})
        expected_or = self._expected_openrouter_ids()
        self.assertTrue(
            expected_or,
            "snapshot has no qualifying OpenRouter id to pin")
        for surface in (settings.panel, settings.panel_pool,
                        settings.apply_pool, settings.specialist_pool,
                        settings.escalation_pool, settings.local_pool):
            self.assertIn(KILO_ID, surface)
            for mid in expected_or:
                self.assertIn(mid, surface)
        self.assertEqual(settings.judge, KILO_ID)
        self.assertEqual(settings.judge_top, KILO_ID)


class LoadedPresetRecordTests(_IsolatedHome):
    """_LOADED_MODEL_PRESET is recorded only by a load that succeeds."""

    def test_refused_load_does_not_record_the_preset(self):
        self.assertEqual(config._LOADED_MODEL_PRESET, "")
        with self.assertRaisesRegex(HarnessError, "free preset"):
            load_settings(overrides={
                "model_preset": "free",
                "apply_pool": "deepseek/deepseek-v4-flash"})
        # The refused load must not poison later settings-less
        # dispatches with a preset that never validated.
        self.assertEqual(config._LOADED_MODEL_PRESET, "")
        self.assertFalse(config.free_preset_active())

    def test_successful_load_records_the_preset(self):
        load_settings(overrides={"model_preset": "free"})
        self.assertEqual(config._LOADED_MODEL_PRESET, "free")
        self.assertTrue(config.free_preset_active())


class ScriptRouteLabelTests(unittest.TestCase):
    """The baseline runner derives each record's route from the backend.

    The committed records carry 'groq-key', 'cloudflare-connector',
    'googleai-connector', 'kilo-keyless'; a hardcoded 'openrouter-key'
    for every non-Kilo model mislabels the new backends' records.
    """

    def test_route_labels_follow_the_backend(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..",
                            "scripts", "run_free_baseline.py")
        spec = importlib.util.spec_from_file_location(
            "run_free_baseline", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        label = module._route_label
        self.assertEqual(label("kilo/stealth/glyph-cluster"),
                         "kilo-keyless")
        self.assertEqual(label("groq/openai/gpt-oss-120b"), "groq-key")
        self.assertEqual(
            label("cloudflare/@cf/meta/llama-3.1-8b-instruct"),
            "cloudflare-connector")
        self.assertEqual(label("googleai/gemini-flash-lite-latest"),
                         "googleai-connector")
        self.assertEqual(
            label("tokenrouter/deepseek/deepseek-v4.1-flash-1017-free"),
            "tokenrouter-key")
        self.assertEqual(label("google/gemma-4-31b-it:free"),
                         "openrouter-key")


class OrderedPoolDirectPathTests(unittest.TestCase):
    """Catalog absence must not drop a direct-backend rung (#492 class)."""

    def test_kilo_rung_survives_a_catalog_that_lacks_it(self):
        from harness.capability import CapabilityProfile, ordered_pool

        class _Governor:
            def fetch_models(self):
                return []

        profiles = {"vendor/catalog-model": CapabilityProfile(
            "vendor/catalog-model", context_length=131072,
            supports_structured_json=True)}
        ordered, _ = ordered_pool(
            [KILO_ID, "vendor/catalog-model"], governor=_Governor(),
            ledger=None, task="default", free_tier=True,
            profiles=profiles)
        self.assertIn("vendor/catalog-model", ordered)
        self.assertIn(KILO_ID, ordered)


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
            ("shipped with a new parser", "SUPPORTED"),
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

    def test_constant_refuted_cannot_earn_claims_tier2(self):
        # The claim probes split REFUTED (core) / SUPPORTED (hard): a
        # one-word model passes the core and fails the hard probe.
        record = run_baseline(_ScriptedCompleter([], default="REFUTED"),
                              "test/reflexive",
                              activities=["claims_verification"])
        result = record["activities"]["claims_verification"]
        self.assertTrue(result["core"])
        self.assertEqual(result["tier"], 1)

    def test_constant_supported_fails_the_claims_core(self):
        record = run_baseline(_ScriptedCompleter([], default="SUPPORTED"),
                              "test/credulous",
                              activities=["claims_verification"])
        self.assertEqual(
            record["activities"]["claims_verification"]["tier"], 0)

    def test_reasoning_fallback_marker_counts_as_empty(self):
        marker = (NO_CONTENT_PREFIX
                  + "; showing reasoning trace instead.\n\ntrace")
        record = run_baseline(_ScriptedCompleter([], default=marker),
                              "test/marker")
        self.assertEqual(record["operational"]["empty_responses"],
                         len(ACTIVITIES))
        self.assertTrue(all(r["tier"] == 0
                            for r in record["activities"].values()))

    def test_no_content_prefix_matches_the_chat_constant(self):
        from harness.chat import REASONING_FALLBACK_PREFIX
        self.assertEqual(NO_CONTENT_PREFIX, REASONING_FALLBACK_PREFIX)

    def test_fidelity_forbidden_terms_match_whole_words(self):
        # "guide" contains the forbidden term "gui" as a substring; the
        # fidelity check must match whole words, so this summary passes.
        table = [
            ("tide tables", "It is a Python CLI that parses tide tables "
             "from CSV files and prints a weekly chart."),
            ("Rust daemon", "A Rust daemon guide: it copies changed "
             "files to a USB drive when they change."),
        ]
        record = run_baseline(_ScriptedCompleter(table), "test/fidelity",
                              activities=["repo_summary_fidelity"])
        self.assertEqual(
            record["activities"]["repo_summary_fidelity"]["tier"], 2)


_CLAMP_CASES = [((5, 0, 10), 5), ((-1, 0, 10), 0), ((99, 0, 10), 10)]


class GeneratedCodeProbeTests(unittest.TestCase):
    """Generated code runs in a child interpreter, never in-process."""

    def test_plain_and_helper_using_code_pass(self):
        plain = ("```python\ndef clamp(x, lo, hi):\n"
                 "    return max(lo, min(hi, x))\n```")
        self.assertTrue(_run_generated_code(plain, "clamp", _CLAMP_CASES))
        # A helper defined beside the target resolves (one namespace).
        helper = ("```python\ndef _cap(v, hi):\n"
                  "    return hi if v > hi else v\n"
                  "def clamp(x, lo, hi):\n"
                  "    return max(lo, _cap(x, hi))\n```")
        self.assertTrue(_run_generated_code(helper, "clamp", _CLAMP_CASES))

    def test_generated_code_cannot_touch_this_process(self):
        hostile = (
            "```python\ndef clamp(x, lo, hi):\n"
            "    subs = ().__class__.__base__.__subclasses__()\n"
            "    wc = [c for c in subs if c.__name__ == '_wrap_close'][0]\n"
            "    sys = wc.__init__.__globals__['sys']\n"
            "    sys.modules['harness.free_baseline']"
            ".GENERATED_CODE_PWNED = True\n"
            "    return x\n```")
        try:
            _run_generated_code(hostile, "clamp", _CLAMP_CASES)
            self.assertFalse(
                hasattr(free_baseline, "GENERATED_CODE_PWNED"))
        finally:
            if hasattr(free_baseline, "GENERATED_CODE_PWNED"):
                delattr(free_baseline, "GENERATED_CODE_PWNED")

    def test_nonterminating_code_fails_instead_of_hanging(self):
        loop = ("```python\ndef clamp(x, lo, hi):\n"
                "    while True:\n        pass\n```")
        started = time.monotonic()
        self.assertFalse(_run_generated_code(loop, "clamp", _CLAMP_CASES))
        self.assertLess(time.monotonic() - started,
                        GENERATED_CODE_TIMEOUT_S + 10)


class CatalogSnapshotPriceTests(_IsolatedHome):
    """The committed OpenRouter catalog snapshot as a price source.

    Hermetic: each test points OPENROUTER_CATALOG_SNAPSHOT_PATH at a
    fixture file in a temp dir and resets the loader cache, so the
    shipped snapshot is consulted only by the one test that names it.
    """

    ZERO_ID = "acme/alpha-zero"      # stealth identity, snapshot $0/$0
    PAID_ID = "acme/alpha-paid"      # stealth identity, snapshot nonzero
    DYNAMIC_ID = "acme/alpha-dynamic"  # stealth identity, snapshot -1
    BROKEN_ID = "acme/alpha-broken"  # stealth identity, malformed price

    def _point_at(self, payload):
        """Patch the snapshot path at a fixture; payload None = no file,
        a str payload is written raw (malformed-JSON cases)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "snapshot.json")
        if payload is not None:
            with open(path, "w", encoding="utf-8") as fh:
                if isinstance(payload, str):
                    fh.write(payload)
                else:
                    json.dump(payload, fh)
        patcher = mock.patch.object(
            config, "OPENROUTER_CATALOG_SNAPSHOT_PATH", path)
        patcher.start()
        self.addCleanup(patcher.stop)
        config._openrouter_catalog_snapshot = None
        self.addCleanup(setattr, config,
                        "_openrouter_catalog_snapshot", None)

    def test_snapshot_zero_price_admits(self):
        self._point_at({"models": {
            self.ZERO_ID: {"prompt_per_token": 0,
                           "completion_per_token": 0}}})
        self.assertEqual(
            config._stealth_committed_price(self.ZERO_ID), (0.0, 0.0))
        self.assertTrue(config.stealth_qualifies(self.ZERO_ID))
        self.assertTrue(free_qualifies(self.ZERO_ID))

    def test_snapshot_absent_id_refuses(self):
        self._point_at({"models": {
            "acme/other": {"prompt_per_token": 0,
                           "completion_per_token": 0}}})
        self.assertIsNone(config._stealth_committed_price(self.ZERO_ID))
        self.assertFalse(config.stealth_qualifies(self.ZERO_ID))
        self.assertFalse(free_qualifies(self.ZERO_ID))

    def test_snapshot_nonzero_price_refuses(self):
        self._point_at({"models": {
            self.PAID_ID: {"prompt_per_token": 0,
                           "completion_per_token": 0.000001},
            self.DYNAMIC_ID: {"prompt_per_token": -1,
                              "completion_per_token": -1}}})
        for model in (self.PAID_ID, self.DYNAMIC_ID):
            self.assertFalse(config.stealth_qualifies(model), model)
            self.assertFalse(free_qualifies(model), model)

    def test_snapshot_malformed_pricing_refuses(self):
        self._point_at({"models": {
            self.BROKEN_ID: {"prompt_per_token": "free",
                             "completion_per_token": 0},
            "acme/alpha-missing": {"prompt_per_token": 0},
            "acme/alpha-null": {"prompt_per_token": None,
                                "completion_per_token": 0},
            "acme/alpha-string-entry": "zero"}})
        for model in (self.BROKEN_ID, "acme/alpha-missing",
                      "acme/alpha-null", "acme/alpha-string-entry"):
            self.assertIsNone(
                config._stealth_committed_price(model), model)
            self.assertFalse(free_qualifies(model), model)

    def test_snapshot_file_missing_or_malformed_refuses(self):
        self._point_at(None)
        self.assertIsNone(config._stealth_committed_price(self.ZERO_ID))
        self._point_at("{not json")
        self.assertIsNone(config._stealth_committed_price(self.ZERO_ID))
        self._point_at({"models": ["not", "a", "table"]})
        self.assertIsNone(config._stealth_committed_price(self.ZERO_ID))
        self.assertFalse(config.stealth_qualifies(self.ZERO_ID))

    def test_shipped_snapshot_prices_tinsel_alpha(self):
        # The committed snapshot itself: the suffix-less stealth drop it
        # was captured for prices at exactly $0/$0 and admits under both
        # presets; a paid catalog id still refuses.
        self.assertEqual(
            config._stealth_committed_price("stealth/tinsel-alpha"),
            (0.0, 0.0))
        self.assertTrue(config.stealth_qualifies("stealth/tinsel-alpha"))
        self.assertTrue(free_qualifies("stealth/tinsel-alpha"))
        self.assertFalse(free_qualifies("openai/gpt-4o-mini"))


if __name__ == "__main__":
    unittest.main()
