"""W0.5 (#510): generic direct backends (Groq/Cerebras) -- namespace, keys,
dispatch, accounting, and pool assembly.

Hermetic. A recording transport supplies every response. Settings and key
lookup run against a temp HOME and CONFIG_DIR, so the operator's real config
and key files are never read, and a socket guard proves nothing here opens a
connection. No test touches the network or needs a provider key.
"""
import io
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from harness import config
from harness.chat import (chat, chat_for_route, chat_routed,
                            governed_completion)
from harness.direct_compat import (CEREBRAS_BASE_URL_ENV,
                                   CLOUDFLARE_BASE_URL_ENV,
                                   GOOGLEAI_BASE_URL_ENV, GROQ_BASE_URL_ENV,
                                   KILO_BASE_URL_ENV, NIM_BASE_URL_ENV,
                                   TOKENROUTER_BASE_URL_ENV,
                                   ZAI_BASE_URL_ENV, base_url_for,
                                   chat_url_for, provider_for, resolve_offer,
                                   wire_model)
from harness.config import (CEREBRAS_PROVIDER, CLOUDFLARE_PROVIDER,
                            DEFAULT_CEREBRAS_POOL, DEFAULT_CLOUDFLARE_POOL,
                            DEFAULT_GOOGLEAI_POOL, DEFAULT_GROQ_POOL,
                            DEFAULT_KILO_POOL,
                            DEFAULT_NIM_POOL, DEFAULT_TOKENROUTER_POOL,
                            DEFAULT_ZAI_POOL, FREE_APPLY_POOL,
                            FREE_TIER2_TOKENROUTER_POOL,
                            GOOGLEAI_PROVIDER,
                            GROQ_PROVIDER, KILO_PROVIDER,
                            KILO_NO_KEY_SENTINEL, NIM_PROVIDER,
                            TOKENROUTER_PROVIDER, ZAI_PROVIDER,
                            direct_backend_pool, is_cerebras_model_id,
                            is_cloudflare_model_id,
                            is_direct_compat_id, is_googleai_model_id,
                            is_groq_model_id,
                            is_kilo_model_id, is_nim_model_id,
                            is_stealth_alpha_id,
                            is_tokenrouter_model_id, is_zai_model_id,
                            laptop_local_pool,
                            resolve_cerebras_key, resolve_cloudflare_key,
                            resolve_google_key, resolve_groq_key,
                            resolve_kilo_key, resolve_nim_key,
                            resolve_tokenrouter_key, resolve_zai_key,
                            shipped_model_ids, stealth_qualifies)
from harness.errors import HarnessError
from harness.results import _http_error
from harness.routing_table import (backend_for_model, backend_registry,
                                   route_for_model)

GROQ_ID = "groq/openai/gpt-oss-120b"
GROQ_WIRE = "openai/gpt-oss-120b"
CEREBRAS_ID = "cerebras/gpt-oss-120b"
KILO_ID = "kilo/stealth/glyph-cluster"
KILO_WIRE = "stealth/glyph-cluster"
KILO_URL = "https://ai-gateway.kilo.ai/api/v1/chat/completions"
TR_ID = "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free"
TR_WIRE = "deepseek/deepseek-v4.1-flash-1017-free"
TR_ID2 = "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
TR_URL = "https://api.tokenrouter.com/v1/chat/completions"
TR_BARE_PAID = "tokenrouter/deepseek/deepseek-v4.1-flash-1017"
NIM_ID = "nim/z-ai/glm-5.3-flash"
NIM_WIRE = "z-ai/glm-5.3-flash"
NIM_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
ZAI_ID = "zai/glm-4.7-flash"
ZAI_WIRE = "glm-4.7-flash"
ZAI_URL = "https://api.z.ai/api/paas/v4/chat/completions"
MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]
_DIRECT_ENV = ("GROQ_API_KEY", "HARNESS_GROQ_KEY", "CEREBRAS_API_KEY",
               "HARNESS_CEREBRAS_KEY", "HARNESS_GROQ_BASE_URL",
               "HARNESS_CEREBRAS_BASE_URL", "KILO_API_KEY",
               "HARNESS_KILO_KEY", "HARNESS_KILO_BASE_URL",
               "TOKENROUTER_API_KEY", "HARNESS_TOKENROUTER_KEY",
               "HARNESS_TOKENROUTER_BASE_URL",
               "NVIDIA_API_KEY", "HARNESS_NVIDIA_KEY",
               "HARNESS_NIM_BASE_URL", "ZAI_API_KEY",
               "HARNESS_ZAI_KEY", "HARNESS_ZAI_BASE_URL",
               "CLOUDFLARE_API_TOKEN", "HARNESS_CLOUDFLARE_KEY",
               "HARNESS_CLOUDFLARE_BASE_URL", "CLOUDFLARE_ACCOUNT_ID",
               "GOOGLE_API_KEY", "HARNESS_GOOGLE_KEY",
               "HARNESS_GOOGLEAI_BASE_URL",
               "HARNESS_MODEL_PRESET")
_OTHER_KEYS = ("OPENROUTER_API_KEY", "FIREWORKS_API_KEY",
               "HARNESS_FIREWORKS_KEY", "META_API_KEY", "MUSE_API_KEY")


class RecordingTransport:
    """Returns canned responses in order and records every POST."""

    def __init__(self, resps):
        self.resps = list(resps)
        self.calls = []

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append((url, api_key, payload))
        status, resp = self.resps[min(len(self.calls) - 1, len(self.resps) - 1)]
        return status, resp

    def get(self, url, api_key, timeout=15):
        raise AssertionError(f"direct-compat tests must not GET {url}")


def _resp(content="ok", **usage):
    return {"choices": [{"message": {"content": content},
                         "finish_reason": "stop"}],
            "usage": dict(usage)}


class _StubGovernor:
    """Only the governor surface _chat_direct touches."""

    def __init__(self, remaining=1.0):
        self._remaining = remaining

    def check_byok(self, model_id):
        return None

    def assert_no_tools(self, payload, label):
        return None

    def remaining(self):
        return self._remaining


class _GovernedStub(_StubGovernor):
    """The extra governor surface governed_completion touches."""

    def preflight(self, prompt, calls):
        return None

    def record_actual(self, cost, model, lane=None):
        return None


class _IsolatedHome(unittest.TestCase):
    """Point HOME, USERPROFILE and CONFIG_DIR at a temp dir for each test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.config_dir = self.home / ".config" / "harness"
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        for name in _DIRECT_ENV + _OTHER_KEYS:
            os.environ.pop(name, None)
        self._cfg = mock.patch.object(config, "CONFIG_DIR", str(self.config_dir))
        self._cfg.start()

    def tearDown(self):
        self._cfg.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _write(self, rel, text):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class _DefaultUrlTests(unittest.TestCase):
    """Isolate default-URL assertions from HARNESS_*_BASE_URL overrides.

    base_url_for honors an env override per backend, so a developer or
    CI environment carrying one flips the namespace classes' default-URL
    assertions. Tests here run with every override cleared; the
    override-honored cases patch theirs back explicitly.
    """

    _BASE_URL_ENV = (GROQ_BASE_URL_ENV, CEREBRAS_BASE_URL_ENV,
                     KILO_BASE_URL_ENV, TOKENROUTER_BASE_URL_ENV,
                     NIM_BASE_URL_ENV, ZAI_BASE_URL_ENV,
                     CLOUDFLARE_BASE_URL_ENV, GOOGLEAI_BASE_URL_ENV)

    def setUp(self):
        self._saved_env = dict(os.environ)
        for name in self._BASE_URL_ENV:
            os.environ.pop(name, None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)


class NamespaceTests(_DefaultUrlTests):
    def test_prefix_predicates(self):
        self.assertTrue(is_groq_model_id(GROQ_ID))
        self.assertTrue(is_cerebras_model_id(CEREBRAS_ID))
        self.assertTrue(is_direct_compat_id(GROQ_ID))
        self.assertTrue(is_direct_compat_id(CEREBRAS_ID))
        self.assertFalse(is_groq_model_id(CEREBRAS_ID))
        self.assertFalse(is_cerebras_model_id(GROQ_ID))

    def test_openrouter_ids_are_never_direct(self):
        for mid in ("deepseek/deepseek-v4-flash", "openai/gpt-oss-120b",
                    "qwen/qwen3-32b", "groq", "cerebras", "", None):
            self.assertFalse(is_direct_compat_id(mid), mid)

    def test_namespace_cannot_collide_with_shipped_openrouter_ids(self):
        for mid in shipped_model_ids():
            self.assertFalse(is_direct_compat_id(mid), mid)

    def test_provider_and_wire_mapping(self):
        self.assertEqual(provider_for(GROQ_ID), GROQ_PROVIDER)
        self.assertEqual(provider_for(CEREBRAS_ID), CEREBRAS_PROVIDER)
        self.assertEqual(wire_model(GROQ_ID), GROQ_WIRE)
        self.assertEqual(wire_model(CEREBRAS_ID), "gpt-oss-120b")
        with self.assertRaises(HarnessError):
            provider_for("deepseek/deepseek-v4-flash")

    def test_unknown_wire_ids_fail_closed(self):
        for mid in ("groq/llama-3.3-70b-versatile",
                    "groq/no-such-model",
                    "cerebras/no-such-model",
                    "deepseek/deepseek-v4-flash"):
            with self.assertRaises(HarnessError, msg=mid):
                resolve_offer(mid)

    def test_committed_pools_are_cheapest_first(self):
        self.assertEqual(DEFAULT_GROQ_POOL, [
            "groq/openai/gpt-oss-20b",
            "groq/openai/gpt-oss-120b",
        ])
        self.assertEqual(DEFAULT_CEREBRAS_POOL, [
            "cerebras/gpt-oss-120b",
            "cerebras/qwen-3-32b",
        ])
        for pool in (DEFAULT_GROQ_POOL, DEFAULT_CEREBRAS_POOL):
            for mid in pool:
                resolve_offer(mid)

    def test_removed_groq_rung_fails_closed(self):
        # groq/qwen/qwen3-32b left the account's live model list (#523):
        # no offer, no wire id, no pricing -- it must refuse, not misbill.
        with self.assertRaises(HarnessError):
            resolve_offer("groq/qwen/qwen3-32b")

    def test_backend_registry_names_the_key_surfaces(self):
        registry = backend_registry()
        self.assertIn(GROQ_PROVIDER, registry)
        self.assertIn(CEREBRAS_PROVIDER, registry)
        self.assertEqual(backend_for_model(GROQ_ID), GROQ_PROVIDER)
        self.assertEqual(backend_for_model(CEREBRAS_ID), CEREBRAS_PROVIDER)
        self.assertEqual(backend_for_model("deepseek/deepseek-v4-flash"),
                         "openrouter")

    def test_route_for_model_resolves_identity_and_refuses_unknown(self):
        route = route_for_model(GROQ_ID)
        self.assertEqual(route.provider, GROQ_PROVIDER)
        self.assertEqual(route.wire_model, GROQ_ID)
        self.assertEqual(route.offer.model, GROQ_ID)
        route = route_for_model(CEREBRAS_ID)
        self.assertEqual(route.provider, CEREBRAS_PROVIDER)
        with self.assertRaises(HarnessError):
            route_for_model("groq/no-such-model")


class KeyTests(_IsolatedHome):
    def test_scmorc_file_wins_over_harness_file_and_env(self):
        self._write(".config/scmorc/groq.env", "GROQ_API_KEY=scmorc-key\n")
        self._write(".config/harness/groq.env", "GROQ_API_KEY=harness-key\n")
        os.environ["GROQ_API_KEY"] = "env-key"
        self.assertEqual(resolve_groq_key(), "scmorc-key")

    def test_harness_file_is_the_second_source(self):
        self._write(".config/harness/cerebras.env",
                    "CEREBRAS_API_KEY=harness-key\n")
        os.environ["CEREBRAS_API_KEY"] = "env-key"
        self.assertEqual(resolve_cerebras_key(), "harness-key")

    def test_env_is_used_last_and_its_value_is_never_logged(self):
        os.environ["GROQ_API_KEY"] = "gsk-super-secret-value"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(resolve_groq_key(), "gsk-super-secret-value")
        self.assertNotIn("gsk-super-secret-value", buf.getvalue())

    def test_openrouter_key_in_the_file_is_not_read_as_direct(self):
        self._write(".config/harness/groq.env",
                    "OPENROUTER_API_KEY=or-key\n")
        self.assertIsNone(resolve_groq_key())

    def test_no_key_anywhere_resolves_to_none(self):
        self.assertIsNone(resolve_groq_key())
        self.assertIsNone(resolve_cerebras_key())

    def test_missing_key_refuses_before_dispatch(self):
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        with self.assertRaisesRegex(HarnessError, "Groq key missing"):
            chat(transport, "or-key", GROQ_ID, MESSAGES, 64)
        self.assertEqual(transport.calls, [])
        with self.assertRaisesRegex(HarnessError, "Cerebras key missing"):
            chat(transport, "or-key", CEREBRAS_ID, MESSAGES, 64)
        self.assertEqual(transport.calls, [])


class DispatchTests(_IsolatedHome):
    def _ok(self, **usage):
        return RecordingTransport([(200, _resp(**usage))])

    def test_groq_posts_the_openai_shape_to_the_groq_url(self):
        transport = self._ok(cost=0.001)
        status, _ = chat(transport, "or-key", GROQ_ID, MESSAGES, 64,
                         groq_key="g-key")
        self.assertEqual(status, 200)
        (url, key, payload), = transport.calls
        self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(key, "g-key")
        self.assertEqual(payload, {"model": GROQ_WIRE, "messages": MESSAGES,
                                  "max_tokens": 64})

    def test_cerebras_posts_the_openai_shape_to_the_cerebras_url(self):
        transport = self._ok(cost=0.001)
        status, _ = chat(transport, "or-key", CEREBRAS_ID, MESSAGES, 64,
                         cerebras_key="c-key")
        self.assertEqual(status, 200)
        (url, key, payload), = transport.calls
        self.assertEqual(url, "https://api.cerebras.ai/v1/chat/completions")
        self.assertEqual(key, "c-key")
        self.assertEqual(payload["model"], "gpt-oss-120b")

    def test_base_url_override_is_honored(self):
        os.environ["HARNESS_GROQ_BASE_URL"] = "https://groq.local/v1"
        transport = self._ok(cost=0.001)
        chat(transport, "or-key", GROQ_ID, MESSAGES, 64, groq_key="g-key")
        (url, _, _), = transport.calls
        self.assertEqual(url, "https://groq.local/v1/chat/completions")

    def test_the_openrouter_key_is_never_posted_to_a_direct_backend(self):
        transport = self._ok(cost=0.001)
        chat(transport, "or-key", GROQ_ID, MESSAGES, 64, groq_key="g-key")
        for _, key, _ in transport.calls:
            self.assertNotEqual(key, "or-key")

    def test_routed_dispatch_uses_the_settings_key_surface(self):
        from harness.config import load_settings
        settings = load_settings(
            overrides={"groq_key": "g-settings-key",
                       "cerebras_key": "c-settings-key"})
        transport = self._ok(cost=0.001)
        status, _ = chat_routed(transport, "or-key", GROQ_ID, MESSAGES, 64,
                                settings=settings)
        self.assertEqual(status, 200)
        (_, key, _), = transport.calls
        self.assertEqual(key, "g-settings-key")
        transport = self._ok(cost=0.001)
        route = route_for_model(CEREBRAS_ID)
        status, _ = chat_for_route(route, transport, "or-key", None,
                                   MESSAGES, 64, cerebras_key="c-key")
        self.assertEqual(status, 200)
        (_, key, _), = transport.calls
        self.assertEqual(key, "c-key")

    def test_error_statuses_surface_with_the_provider_message(self):
        for status, message in ((402, "spend limit exhausted"),
                                (429, "rate limit exceeded"),
                                (500, "upstream error")):
            body = {"error": {"message": message, "type": "provider_error",
                              "code": "upstream"}}
            transport = RecordingTransport([(status, body)])
            got_status, got_resp = chat(transport, "or-key", GROQ_ID,
                                        MESSAGES, 64, groq_key="g-key")
            self.assertEqual(got_status, status)
            self.assertEqual(got_resp, body)
            self.assertEqual(_http_error(got_status, got_resp),
                             f"HTTP {status}: {message}")


class GovernedKeyThreadingTests(_IsolatedHome):
    """W0.5 wiring: governed_completion threads the settings direct keys.

    Hermetic: the recording transport stands in for Groq/Cerebras, and the
    isolated home means no real key file or environment key can leak in."""

    def test_settings_keyed_groq_id_posts_settings_key_to_groq_url(self):
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        completion = governed_completion(
            transport, "or-key", _GovernedStub(), GROQ_ID, "hi", 64,
            label="simple-answer", groq_key="g-settings-key",
            cerebras_key="c-settings-key")
        self.assertEqual(completion["model"], GROQ_ID)
        (url, key, _), = transport.calls
        self.assertEqual(url,
                         "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(key, "g-settings-key")
        self.assertNotEqual(key, "or-key")

    def test_settings_keyed_cerebras_id_posts_settings_key(self):
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        completion = governed_completion(
            transport, "or-key", _GovernedStub(), CEREBRAS_ID, "hi", 64,
            label="simple-answer", groq_key="g-settings-key",
            cerebras_key="c-settings-key")
        self.assertEqual(completion["model"], CEREBRAS_ID)
        (url, key, _), = transport.calls
        self.assertEqual(url, "https://api.cerebras.ai/v1/chat/completions")
        self.assertEqual(key, "c-settings-key")
        self.assertNotEqual(key, "or-key")

    def test_missing_keys_refuse_before_dispatch(self):
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        with self.assertRaisesRegex(HarnessError, "Groq key missing"):
            governed_completion(transport, "or-key", _GovernedStub(),
                                GROQ_ID, "hi", 64)
        self.assertEqual(transport.calls, [])
        with self.assertRaisesRegex(HarnessError, "Cerebras key missing"):
            governed_completion(transport, "or-key", _GovernedStub(),
                                CEREBRAS_ID, "hi", 64)
        self.assertEqual(transport.calls, [])


class AccountingTests(unittest.TestCase):
    def test_provider_reported_cost_is_kept_as_is(self):
        transport = RecordingTransport([(200, _resp(cost=0.0042))])
        status, resp = chat(transport, "or-key", GROQ_ID, MESSAGES, 64,
                            groq_key="g-key",
                            governor=_StubGovernor())
        self.assertEqual(status, 200)
        self.assertEqual(resp["usage"]["cost"], 0.0042)
        self.assertNotIn("cost_estimated", resp["usage"])

    def test_missing_cost_is_estimated_from_committed_rates(self):
        # groq/openai/gpt-oss-20b: $0.075/$0.30 per 1M tokens.
        transport = RecordingTransport(
            [(200, _resp(prompt_tokens=1000, completion_tokens=500))])
        status, resp = chat(transport, "or-key",
                            "groq/openai/gpt-oss-20b", MESSAGES, 64,
                            groq_key="g-key", governor=_StubGovernor())
        self.assertEqual(status, 200)
        self.assertAlmostEqual(resp["usage"]["cost"], 0.000225)
        self.assertTrue(resp["usage"]["cost_estimated"])

    def test_missing_cost_and_counts_is_refused(self):
        transport = RecordingTransport([(200, _resp())])
        with self.assertRaisesRegex(HarnessError, "refusing to bill blind"):
            chat(transport, "or-key", GROQ_ID, MESSAGES, 64,
                 groq_key="g-key", governor=_StubGovernor())
        self.assertEqual(len(transport.calls), 1)

    def test_worst_case_over_remaining_is_refused_before_dispatch(self):
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        with self.assertRaisesRegex(HarnessError, "remaining budget"):
            chat(transport, "or-key", GROQ_ID, MESSAGES, 64,
                 groq_key="g-key", governor=_StubGovernor(remaining=0.0))
        self.assertEqual(transport.calls, [])


class SpendPricingTests(unittest.TestCase):
    """W0.5 pricing cure (#510): the governor prices keyed direct ids from
    the committed offers without consulting the OpenRouter catalog.

    Hermetic. The recording transport refuses every GET, and fetch_models
    is additionally mocked to raise, so a passing committed-id test proves
    no catalog consult. No test touches the network or needs a provider key.
    """

    def _governor(self):
        from harness.spend import SpendGovernor
        transport = RecordingTransport([(200, _resp(cost=0.001))])
        return SpendGovernor(transport, "or-key")

    def _no_catalog(self, gov):
        return mock.patch.object(
            gov, "fetch_models",
            side_effect=AssertionError("must not consult OpenRouter catalog"))

    def test_committed_ids_price_from_committed_offers(self):
        gov = self._governor()
        with self._no_catalog(gov):
            pricing = gov.fetch_pricing([GROQ_ID, CEREBRAS_ID])
        for mid in (GROQ_ID, CEREBRAS_ID):
            offer = resolve_offer(mid)
            self.assertEqual(pricing[mid], (offer.prompt, offer.completion))

    def test_committed_groq_rates_match_published_list(self):
        # groq/openai/gpt-oss-20b: $0.075/$0.30 per 1M tokens.
        gov = self._governor()
        with self._no_catalog(gov):
            pricing = gov.fetch_pricing(["groq/openai/gpt-oss-20b"])
        prompt, completion = pricing["groq/openai/gpt-oss-20b"]
        self.assertAlmostEqual(prompt, 0.075 / 1_000_000)
        self.assertAlmostEqual(completion, 0.30 / 1_000_000)

    def test_uncommitted_direct_ids_fail_closed(self):
        for mid in ("groq/no-such-model", "cerebras/no-such-model"):
            gov = self._governor()
            with self._no_catalog(gov):
                with self.assertRaises(HarnessError, msg=mid):
                    gov.fetch_pricing([mid])


class PoolTests(_IsolatedHome):
    def test_no_keys_means_only_the_keyless_kilo_id(self):
        # Kilo is keyless (resolve_kilo_key's sentinel), so its id is in
        # the pool by default; every keyed backend is absent without a key.
        self.assertEqual(direct_backend_pool(), list(DEFAULT_KILO_POOL))
        self.assertEqual(laptop_local_pool(),
                         list(DEFAULT_KILO_POOL) + list(FREE_APPLY_POOL))

    def test_missing_keys_exclude_their_ids(self):
        pool = direct_backend_pool(groq_key="g-key", kilo_key="")
        self.assertTrue(all(mid.startswith("groq/") for mid in pool))
        self.assertEqual(pool, list(DEFAULT_GROQ_POOL))

    def test_full_pool_is_cheapest_capable_first_with_committed_offers(self):
        pool = direct_backend_pool(groq_key="g", cerebras_key="c",
                                   fireworks_key="f", meta_key="m")
        rates = config._direct_offer_rates()
        for mid in pool:
            self.assertIn(mid, rates, mid)
        blended = {mid: 4000 * rates[mid][0] + 1500 * rates[mid][1]
                   for mid in pool}
        self.assertEqual(pool, sorted(pool, key=lambda m: (blended[m], m)))
        self.assertEqual(len(pool), len(set(pool)))

    def test_local_pool_appends_free_rungs_untouched(self):
        pool = laptop_local_pool(groq_key="g", cerebras_key="c")
        direct = [m for m in pool if is_direct_compat_id(m)]
        self.assertEqual(pool[len(direct):], list(FREE_APPLY_POOL))
        self.assertEqual(direct, direct_backend_pool(groq_key="g",
                                                    cerebras_key="c"))

    def test_shipped_fireworks_pools_resolve_against_the_committed_pack(self):
        # #512: an id the pack does not carry (no dispatch path, no committed
        # rate) is dropped from the pool, so a stale shipped list makes the
        # whole Fireworks half inert without any error. The two must agree.
        from harness.endpoint_pricing import load_fireworks_endpoints

        endpoints = load_fireworks_endpoints()["endpoints"]
        shipped = (list(config.DEFAULT_FIREWORKS_APPLY_POOL)
                   + list(config.DEFAULT_FIREWORKS_PANEL_POOL)
                   + [config.DEFAULT_FIREWORKS_JUDGE_MODEL])
        for mid in shipped:
            self.assertIn(mid, endpoints, mid)

    def test_a_fireworks_key_assembles_a_non_inert_pool(self):
        pool = direct_backend_pool(fireworks_key="f")
        self.assertTrue(
            [mid for mid in pool if mid.startswith("accounts/fireworks/")],
            pool)

    def test_unroutable_fireworks_ids_never_leak_into_the_pool(self):
        pool = direct_backend_pool(fireworks_key="f", meta_key="m")
        from harness.fireworks import resolve_offer as _fw_offer
        for mid in pool:
            if mid.startswith("accounts/"):
                _fw_offer(mid)


class NoNetworkTests(unittest.TestCase):
    def test_route_dispatch_pool_and_pricing_open_no_socket(self):
        def refuse(*_a, **_k):
            raise AssertionError("direct-compat must not touch the network")

        transport = RecordingTransport([(200, _resp(cost=0.001))])
        with mock.patch.object(socket, "socket", side_effect=refuse), \
                mock.patch.object(socket, "create_connection",
                                  side_effect=refuse), \
                mock.patch.object(socket, "getaddrinfo", side_effect=refuse):
            route = route_for_model(GROQ_ID)
            chat_for_route(route, transport, "or-key", None, MESSAGES, 8,
                           groq_key="g-key")
            direct_backend_pool(groq_key="g", cerebras_key="c")
            laptop_local_pool(groq_key="g")


class KiloNamespaceTests(_DefaultUrlTests):
    def test_prefix_predicates(self):
        self.assertTrue(is_kilo_model_id(KILO_ID))
        self.assertTrue(is_direct_compat_id(KILO_ID))
        self.assertFalse(is_kilo_model_id(GROQ_ID))
        self.assertFalse(is_kilo_model_id(CEREBRAS_ID))

    def test_provider_wire_and_urls(self):
        self.assertEqual(provider_for(KILO_ID), KILO_PROVIDER)
        self.assertEqual(wire_model(KILO_ID), KILO_WIRE)
        self.assertEqual(base_url_for(KILO_ID),
                         "https://ai-gateway.kilo.ai/api/v1")
        self.assertEqual(chat_url_for(KILO_ID), KILO_URL)

    def test_base_url_override_is_honored(self):
        with mock.patch.dict(os.environ,
                             {"HARNESS_KILO_BASE_URL": "https://kilo.local/v1"}):
            self.assertEqual(base_url_for(KILO_ID), "https://kilo.local/v1")
            self.assertEqual(chat_url_for(KILO_ID),
                             "https://kilo.local/v1/chat/completions")

    def test_committed_offer_is_exactly_free(self):
        offer = resolve_offer(KILO_ID)
        self.assertEqual(offer.wire, KILO_WIRE)
        self.assertEqual(offer.provider, KILO_PROVIDER)
        self.assertEqual(offer.prompt, 0.0)
        self.assertEqual(offer.completion, 0.0)
        self.assertEqual(DEFAULT_KILO_POOL, [KILO_ID])
        for mid in DEFAULT_KILO_POOL:
            resolve_offer(mid)

    def test_unknown_kilo_ids_fail_closed(self):
        for mid in ("kilo/no-such-model", "kilo/stealth/no-such-model"):
            with self.assertRaises(HarnessError, msg=mid):
                resolve_offer(mid)
            with self.assertRaises(HarnessError, msg=mid):
                route_for_model(mid)

    def test_backend_registry_names_kilo(self):
        registry = backend_registry()
        self.assertIn(KILO_PROVIDER, registry)
        self.assertEqual(backend_for_model(KILO_ID), KILO_PROVIDER)
        route = route_for_model(KILO_ID)
        self.assertEqual(route.provider, KILO_PROVIDER)
        self.assertEqual(route.offer.model, KILO_ID)


class KiloKeyTests(_IsolatedHome):
    def test_no_key_anywhere_resolves_to_the_sentinel(self):
        # Kilo's free gateway needs no key: the resolver returns the
        # sentinel, never None, so key-gated surfaces admit kilo ids.
        self.assertEqual(resolve_kilo_key(), KILO_NO_KEY_SENTINEL)

    def test_configured_file_key_wins_over_the_sentinel(self):
        self._write(".config/harness/kilo.env", "KILO_API_KEY=file-key\n")
        self.assertEqual(resolve_kilo_key(), "file-key")

    def test_scmorc_file_wins_over_harness_file_and_env(self):
        self._write(".config/scmorc/kilo.env", "KILO_API_KEY=scmorc-key\n")
        self._write(".config/harness/kilo.env", "KILO_API_KEY=harness-key\n")
        os.environ["KILO_API_KEY"] = "env-key"
        self.assertEqual(resolve_kilo_key(), "scmorc-key")

    def test_env_key_wins_over_the_sentinel_and_is_never_logged(self):
        os.environ["KILO_API_KEY"] = "kilo-super-secret-value"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(resolve_kilo_key(), "kilo-super-secret-value")
        self.assertNotIn("kilo-super-secret-value", buf.getvalue())


class KiloDispatchTests(_IsolatedHome):
    def _ok(self, **usage):
        return RecordingTransport([(200, _resp(**usage))])

    def test_kilo_posts_the_openai_shape_to_the_kilo_url_keyless(self):
        transport = self._ok(cost=0.0)
        status, _ = chat(transport, "or-key", KILO_ID, MESSAGES, 64)
        self.assertEqual(status, 200)
        (url, key, payload), = transport.calls
        self.assertEqual(url, KILO_URL)
        # No configured key: the resolver's sentinel is translated to an
        # empty posted key (Kilo rejects bearer tokens it did not issue),
        # and the threaded OpenRouter key is never posted to Kilo.
        self.assertEqual(key, "")
        self.assertNotEqual(key, "or-key")
        self.assertEqual(payload, {"model": KILO_WIRE, "messages": MESSAGES,
                                   "max_tokens": 64})

    def test_kilo_explicit_key_wins(self):
        transport = self._ok(cost=0.0)
        chat(transport, "or-key", KILO_ID, MESSAGES, 64, kilo_key="k-key")
        (_, key, _), = transport.calls
        self.assertEqual(key, "k-key")

    def test_kilo_routed_dispatch_posts_an_empty_key(self):
        transport = self._ok(cost=0.0)
        route = route_for_model(KILO_ID)
        status, _ = chat_for_route(route, transport, "or-key", None,
                                   MESSAGES, 64)
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(url, KILO_URL)
        self.assertEqual(key, "")

    def test_kilo_missing_cost_is_estimated_at_zero_from_committed_rates(self):
        transport = RecordingTransport(
            [(200, _resp(prompt_tokens=1000, completion_tokens=500))])
        status, resp = chat(transport, "or-key", KILO_ID, MESSAGES, 64,
                            governor=_StubGovernor())
        self.assertEqual(status, 200)
        self.assertEqual(resp["usage"]["cost"], 0.0)
        self.assertTrue(resp["usage"]["cost_estimated"])

    def test_kilo_priced_from_committed_offer_without_catalog(self):
        from harness.spend import SpendGovernor
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        gov = SpendGovernor(transport, "or-key")
        with mock.patch.object(
                gov, "fetch_models",
                side_effect=AssertionError("must not consult catalog")):
            pricing = gov.fetch_pricing([KILO_ID])
        self.assertEqual(pricing[KILO_ID], (0.0, 0.0))
        with mock.patch.object(
                gov, "fetch_models",
                side_effect=AssertionError("must not consult catalog")):
            with self.assertRaises(HarnessError):
                gov.fetch_pricing(["kilo/no-such-model"])


class TokenRouterNamespaceTests(_DefaultUrlTests):
    def test_prefix_predicates(self):
        self.assertTrue(is_tokenrouter_model_id(TR_ID))
        self.assertTrue(is_direct_compat_id(TR_ID))
        self.assertFalse(is_tokenrouter_model_id(GROQ_ID))
        self.assertFalse(is_tokenrouter_model_id(KILO_ID))
        self.assertFalse(is_tokenrouter_model_id(
            "deepseek/deepseek-v4.1-flash-1017-free"))

    def test_provider_wire_and_urls(self):
        self.assertEqual(provider_for(TR_ID), TOKENROUTER_PROVIDER)
        self.assertEqual(wire_model(TR_ID), TR_WIRE)
        self.assertEqual(base_url_for(TR_ID), "https://api.tokenrouter.com/v1")
        self.assertEqual(chat_url_for(TR_ID), TR_URL)
        self.assertEqual(wire_model(TR_ID2),
                         "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")

    def test_base_url_override_is_honored(self):
        with mock.patch.dict(
                os.environ,
                {"HARNESS_TOKENROUTER_BASE_URL": "https://tr.local/v1"}):
            self.assertEqual(chat_url_for(TR_ID),
                             "https://tr.local/v1/chat/completions")

    def test_committed_offers_are_exactly_free(self):
        for mid in DEFAULT_TOKENROUTER_POOL:
            offer = resolve_offer(mid)
            self.assertEqual(offer.provider, TOKENROUTER_PROVIDER)
            self.assertEqual(offer.prompt, 0.0)
            self.assertEqual(offer.completion, 0.0)
        self.assertEqual(DEFAULT_TOKENROUTER_POOL, [
            "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
            "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
            "tokenrouter/z-ai/glm-5.3-flash-free",
            "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        ])

    def test_2026_12_15_free_expansion_offers_are_committed(self):
        # TokenRouter's 2026-12-15 free-tier announcement added two
        # -free catalog ids billing at $0 for every account; both are
        # committed at exactly $0/$0 in the 1017 -free shape, with the
        # wire id equal to the announced id.
        for mid, wire in (
                ("tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
                 "deepseek/deepseek-v4.1-flash-1214-free"),
                ("tokenrouter/z-ai/glm-5.3-flash-free",
                 "z-ai/glm-5.3-flash-free")):
            self.assertTrue(is_tokenrouter_model_id(mid), mid)
            self.assertEqual(wire_model(mid), wire)
            self.assertEqual(chat_url_for(mid), TR_URL)
            offer = resolve_offer(mid)
            self.assertEqual(offer.provider, TOKENROUTER_PROVIDER)
            self.assertEqual(offer.prompt, 0.0)
            self.assertEqual(offer.completion, 0.0)
            self.assertIn(mid, FREE_TIER2_TOKENROUTER_POOL)

    def test_bare_paid_id_and_unknown_ids_fail_closed(self):
        # The bare deepseek-v4.1-flash-1017 id is catalog PAID on
        # TokenRouter ($0.075/$0.30 per 1M): promo billing is not a
        # committed price, so it has no offer and must refuse.
        for mid in (TR_BARE_PAID, "tokenrouter/no-such-model",
                    "tokenrouter/deepseek/deepseek-v4.1-flash-1017"):
            with self.assertRaises(HarnessError, msg=mid):
                resolve_offer(mid)
            with self.assertRaises(HarnessError, msg=mid):
                route_for_model(mid)

    def test_backend_registry_names_tokenrouter(self):
        registry = backend_registry()
        self.assertIn(TOKENROUTER_PROVIDER, registry)
        self.assertEqual(backend_for_model(TR_ID), TOKENROUTER_PROVIDER)
        route = route_for_model(TR_ID)
        self.assertEqual(route.provider, TOKENROUTER_PROVIDER)
        self.assertEqual(route.offer.model, TR_ID)


class TokenRouterKeyTests(_IsolatedHome):
    def test_no_key_anywhere_resolves_to_none(self):
        # Unlike Kilo there is no keyless lane: no key, no dispatch.
        self.assertIsNone(resolve_tokenrouter_key())

    def test_scmorc_file_wins_over_harness_file_and_env(self):
        self._write(".config/scmorc/tokenrouter.env",
                    "TOKENROUTER_API_KEY=scmorc-key\n")
        self._write(".config/harness/tokenrouter.env",
                    "TOKENROUTER_API_KEY=harness-key\n")
        os.environ["TOKENROUTER_API_KEY"] = "env-key"
        self.assertEqual(resolve_tokenrouter_key(), "scmorc-key")

    def test_env_is_used_last_and_its_value_is_never_logged(self):
        os.environ["TOKENROUTER_API_KEY"] = "tr-super-secret-value"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(resolve_tokenrouter_key(),
                             "tr-super-secret-value")
        self.assertNotIn("tr-super-secret-value", buf.getvalue())

    def test_openrouter_key_in_the_file_is_not_read_as_tokenrouter(self):
        self._write(".config/harness/tokenrouter.env",
                    "OPENROUTER_API_KEY=or-key\n")
        self.assertIsNone(resolve_tokenrouter_key())


class TokenRouterDispatchTests(_IsolatedHome):
    def _ok(self, **usage):
        return RecordingTransport([(200, _resp(**usage))])

    def test_missing_key_refuses_before_dispatch(self):
        transport = self._ok(cost=0.0)
        with self.assertRaisesRegex(HarnessError, "TokenRouter key missing"):
            chat(transport, "or-key", TR_ID, MESSAGES, 64)
        self.assertEqual(transport.calls, [])

    def test_posts_the_openai_shape_to_the_tokenrouter_url(self):
        transport = self._ok(cost=0.0)
        status, _ = chat(transport, "or-key", TR_ID, MESSAGES, 64,
                         tokenrouter_key="t-key")
        self.assertEqual(status, 200)
        (url, key, payload), = transport.calls
        self.assertEqual(url, TR_URL)
        self.assertEqual(key, "t-key")
        self.assertNotEqual(key, "or-key")
        self.assertEqual(payload, {"model": TR_WIRE, "messages": MESSAGES,
                                   "max_tokens": 64})

    def test_routed_dispatch_uses_the_settings_key_surface(self):
        from harness.config import load_settings
        settings = load_settings(overrides={"tokenrouter_key": "t-settings"})
        transport = self._ok(cost=0.0)
        status, _ = chat_routed(transport, "or-key", TR_ID, MESSAGES, 64,
                                settings=settings)
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(url, TR_URL)
        self.assertEqual(key, "t-settings")

    def test_missing_cost_is_estimated_at_zero_from_committed_rates(self):
        transport = RecordingTransport(
            [(200, _resp(prompt_tokens=1000, completion_tokens=500))])
        status, resp = chat(transport, "or-key", TR_ID, MESSAGES, 64,
                            tokenrouter_key="t-key",
                            governor=_StubGovernor())
        self.assertEqual(status, 200)
        self.assertEqual(resp["usage"]["cost"], 0.0)
        self.assertTrue(resp["usage"]["cost_estimated"])

    def test_priced_from_committed_offer_without_catalog(self):
        from harness.spend import SpendGovernor
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        gov = SpendGovernor(transport, "or-key")
        with mock.patch.object(
                gov, "fetch_models",
                side_effect=AssertionError("must not consult catalog")):
            pricing = gov.fetch_pricing([TR_ID])
        self.assertEqual(pricing[TR_ID], (0.0, 0.0))

    def test_keyed_pool_includes_tokenrouter_and_no_key_excludes_it(self):
        pool = direct_backend_pool(tokenrouter_key="t-key")
        for mid in DEFAULT_TOKENROUTER_POOL:
            self.assertIn(mid, pool)
        pool = direct_backend_pool()
        for mid in DEFAULT_TOKENROUTER_POOL:
            self.assertNotIn(mid, pool)


class NimZaiNamespaceTests(_DefaultUrlTests):
    """NVIDIA NIM + Z.ai: the two endpoint/model-priced $0 backends
    added by the 2026-12-04 free census refresh."""

    def test_prefix_predicates(self):
        self.assertTrue(is_nim_model_id(NIM_ID))
        self.assertTrue(is_zai_model_id(ZAI_ID))
        self.assertTrue(is_direct_compat_id(NIM_ID))
        self.assertTrue(is_direct_compat_id(ZAI_ID))
        # The OpenRouter author slug is NOT the NIM namespace: an
        # OpenRouter nvidia/* id must never resolve to the direct lane.
        self.assertFalse(is_nim_model_id(
            "nvidia/nemotron-3-ultra-550b-a55b:free"))
        self.assertFalse(is_zai_model_id("z-ai/glm-4.7-flash"))
        self.assertEqual(backend_for_model(
            "nvidia/nemotron-3-ultra-550b-a55b:free"), "openrouter")

    def test_provider_wire_and_urls(self):
        self.assertEqual(provider_for(NIM_ID), NIM_PROVIDER)
        self.assertEqual(wire_model(NIM_ID), NIM_WIRE)
        self.assertEqual(chat_url_for(NIM_ID), NIM_URL)
        self.assertEqual(provider_for(ZAI_ID), ZAI_PROVIDER)
        self.assertEqual(wire_model(ZAI_ID), ZAI_WIRE)
        self.assertEqual(chat_url_for(ZAI_ID), ZAI_URL)

    def test_committed_offers_are_exactly_free(self):
        for pool, provider in ((DEFAULT_NIM_POOL, NIM_PROVIDER),
                               (DEFAULT_ZAI_POOL, ZAI_PROVIDER)):
            for mid in pool:
                offer = resolve_offer(mid)
                self.assertEqual(offer.provider, provider)
                self.assertEqual(offer.prompt, 0.0)
                self.assertEqual(offer.completion, 0.0)
        self.assertEqual(DEFAULT_NIM_POOL, [
            "nim/moonshotai/kimi-k3.1-pro",
            "nim/nvidia/nemotron-3-ultra-550b-a55b",
            "nim/mistralai/mistral-large-4-1t-a52b",
            "nim/z-ai/glm-5.3-flash",
            "nim/minimaxai/minimax-m3.1-flash",
            "nim/poolside/laguna-xs-2.1",
            "nim/nvidia/nemotron-3.5-lightning-30b-a3b",
        ])
        self.assertEqual(DEFAULT_ZAI_POOL, [
            "zai/glm-4.7-flash",
            "zai/glm-4.5-flash",
            "zai/glm-4.6v-flash",
        ])

    def test_paid_and_unknown_ids_fail_closed(self):
        # GLM-5.3-Flash is PAID on Z.ai ($0.15/$0.50): the -Flash name
        # no longer means free, so it has no offer and must refuse.
        for mid in ("zai/glm-5.3-flash", "zai/glm-4.7", "nim/no-such",
                    "nim/deepseek-ai/deepseek-v4-pro"):
            with self.assertRaises(HarnessError, msg=mid):
                resolve_offer(mid)
            with self.assertRaises(HarnessError, msg=mid):
                route_for_model(mid)

    def test_backend_registry_names_both(self):
        registry = backend_registry()
        self.assertIn(NIM_PROVIDER, registry)
        self.assertIn(ZAI_PROVIDER, registry)
        self.assertEqual(backend_for_model(NIM_ID), NIM_PROVIDER)
        self.assertEqual(backend_for_model(ZAI_ID), ZAI_PROVIDER)


class NimZaiKeyTests(_IsolatedHome):
    def test_no_key_anywhere_resolves_to_none(self):
        self.assertIsNone(resolve_nim_key())
        self.assertIsNone(resolve_zai_key())

    def test_scmorc_file_wins_and_env_value_is_never_logged(self):
        self._write(".config/scmorc/nvidia.env",
                    "NVIDIA_API_KEY=scmorc-nv-key\n")
        os.environ["NVIDIA_API_KEY"] = "env-nv-key"
        self.assertEqual(resolve_nim_key(), "scmorc-nv-key")
        os.environ["ZAI_API_KEY"] = "zai-super-secret-value"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(resolve_zai_key(), "zai-super-secret-value")
        self.assertNotIn("zai-super-secret-value", buf.getvalue())


class NimZaiDispatchTests(_IsolatedHome):
    def _ok(self, **usage):
        return RecordingTransport([(200, _resp(**usage))])

    def test_missing_key_refuses_before_dispatch(self):
        for mid, msg in ((NIM_ID, "NVIDIA NIM key missing"),
                         (ZAI_ID, "Z.ai key missing")):
            transport = self._ok(cost=0.0)
            with self.assertRaisesRegex(HarnessError, msg):
                chat(transport, "or-key", mid, MESSAGES, 64)
            self.assertEqual(transport.calls, [])

    def test_posts_the_openai_shape_to_each_backend_url(self):
        for mid, wire, url, kw in (
                (NIM_ID, NIM_WIRE, NIM_URL, {"nim_key": "nv-key"}),
                (ZAI_ID, ZAI_WIRE, ZAI_URL, {"zai_key": "z-key"})):
            transport = self._ok(cost=0.0)
            status, _ = chat(transport, "or-key", mid, MESSAGES, 64, **kw)
            self.assertEqual(status, 200)
            (got_url, key, payload), = transport.calls
            self.assertEqual(got_url, url)
            self.assertEqual(key, list(kw.values())[0])
            self.assertNotEqual(key, "or-key")
            self.assertEqual(payload, {"model": wire,
                                       "messages": MESSAGES,
                                       "max_tokens": 64})

    def test_routed_dispatch_uses_the_settings_key_surface(self):
        from harness.config import load_settings
        settings = load_settings(overrides={"nim_key": "nv-settings",
                                            "zai_key": "z-settings"})
        for mid, url, want in ((NIM_ID, NIM_URL, "nv-settings"),
                               (ZAI_ID, ZAI_URL, "z-settings")):
            transport = self._ok(cost=0.0)
            status, _ = chat_routed(transport, "or-key", mid, MESSAGES,
                                    64, settings=settings)
            self.assertEqual(status, 200)
            (got_url, key, _), = transport.calls
            self.assertEqual(got_url, url)
            self.assertEqual(key, want)

    def test_keyed_pool_includes_and_no_key_excludes(self):
        pool = direct_backend_pool(nim_key="nv-key", zai_key="z-key")
        for mid in DEFAULT_NIM_POOL + DEFAULT_ZAI_POOL:
            self.assertIn(mid, pool)
        pool = direct_backend_pool()
        for mid in DEFAULT_NIM_POOL + DEFAULT_ZAI_POOL:
            self.assertNotIn(mid, pool)


CF_ID = "cloudflare/@cf/meta/llama-3.1-8b-instruct"
CF_WIRE = "@cf/meta/llama-3.1-8b-instruct"
CF_URL = ("https://api.cloudflare.com/client/v4/accounts/acct-123"
          "/ai/v1/chat/completions")
GAI_ID = "googleai/gemini-flash-lite-latest"
GAI_WIRE = "gemini-flash-lite-latest"
GAI_URL = ("https://generativelanguage.googleapis.com"
           "/v1beta/openai/chat/completions")


class CloudflareGoogleNamespaceTests(_DefaultUrlTests):
    """Workers AI (Tier 2f) + Google AI Studio (Tier 2g), 2026-12-04."""

    def test_prefix_predicates(self):
        self.assertTrue(is_cloudflare_model_id(CF_ID))
        self.assertTrue(is_googleai_model_id(GAI_ID))
        self.assertTrue(is_direct_compat_id(CF_ID))
        self.assertTrue(is_direct_compat_id(GAI_ID))
        # OpenRouter's google/ author slug is NOT the Google AI lane.
        self.assertFalse(is_googleai_model_id("google/gemma-4-31b-it:free"))
        self.assertEqual(backend_for_model("google/gemma-4-31b-it:free"),
                         "openrouter")

    def test_provider_wire_and_urls(self):
        self.assertEqual(provider_for(CF_ID), CLOUDFLARE_PROVIDER)
        self.assertEqual(wire_model(CF_ID), CF_WIRE)
        with mock.patch.dict(os.environ,
                             {"CLOUDFLARE_ACCOUNT_ID": "acct-123"}):
            self.assertEqual(chat_url_for(CF_ID), CF_URL)
        self.assertEqual(provider_for(GAI_ID), GOOGLEAI_PROVIDER)
        self.assertEqual(wire_model(GAI_ID), GAI_WIRE)
        self.assertEqual(chat_url_for(GAI_ID), GAI_URL)

    def test_cloudflare_url_refuses_without_an_account_id(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLOUDFLARE_ACCOUNT_ID", None)
            with mock.patch(
                    "harness.direct_compat.resolve_cloudflare_account_id",
                    return_value=None):
                with self.assertRaisesRegex(HarnessError, "account id"):
                    chat_url_for(CF_ID)

    def test_committed_offers_are_exactly_free(self):
        for pool, provider in ((DEFAULT_CLOUDFLARE_POOL,
                                CLOUDFLARE_PROVIDER),
                               (DEFAULT_GOOGLEAI_POOL, GOOGLEAI_PROVIDER)):
            for mid in pool:
                offer = resolve_offer(mid)
                self.assertEqual(offer.provider, provider)
                self.assertEqual(offer.prompt, 0.0)
                self.assertEqual(offer.completion, 0.0)
        # The Workers AI flagship is excluded on allocation burn.
        with self.assertRaises(HarnessError):
            resolve_offer("cloudflare/@cf/zai-org/glm-5.3")
        # A paid Gemini (Pro) is not committed on the free tier lane.
        with self.assertRaises(HarnessError):
            resolve_offer("googleai/gemini-2.5-pro")

    def test_backend_registry_names_both(self):
        registry = backend_registry()
        self.assertIn(CLOUDFLARE_PROVIDER, registry)
        self.assertIn(GOOGLEAI_PROVIDER, registry)
        self.assertEqual(backend_for_model(CF_ID), CLOUDFLARE_PROVIDER)
        self.assertEqual(backend_for_model(GAI_ID), GOOGLEAI_PROVIDER)


class CloudflareGoogleKeyTests(_IsolatedHome):
    def test_no_key_anywhere_resolves_to_none(self):
        self.assertIsNone(resolve_cloudflare_key())
        self.assertIsNone(resolve_google_key())

    def test_file_and_env_resolution(self):
        self._write(".config/harness/cloudflare.env",
                    "CLOUDFLARE_API_TOKEN=cf-file-key\n"
                    "CLOUDFLARE_ACCOUNT_ID=acct-123\n")
        self.assertEqual(resolve_cloudflare_key(), "cf-file-key")
        from harness.config import resolve_cloudflare_account_id
        self.assertEqual(resolve_cloudflare_account_id(), "acct-123")
        os.environ["GOOGLE_API_KEY"] = "g-super-secret-value"
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(resolve_google_key(), "g-super-secret-value")
        self.assertNotIn("g-super-secret-value", buf.getvalue())


class CloudflareGoogleDispatchTests(_IsolatedHome):
    def _ok(self, **usage):
        return RecordingTransport([(200, _resp(**usage))])

    def test_missing_key_refuses_before_dispatch(self):
        for mid, msg in ((CF_ID, "Cloudflare key missing"),
                         (GAI_ID, "Google AI key missing")):
            transport = self._ok(cost=0.0)
            with self.assertRaisesRegex(HarnessError, msg):
                chat(transport, "or-key", mid, MESSAGES, 64)
            self.assertEqual(transport.calls, [])

    def test_posts_to_each_backend_url_with_its_own_key(self):
        with mock.patch.dict(os.environ,
                             {"CLOUDFLARE_ACCOUNT_ID": "acct-123"}):
            transport = self._ok(cost=0.0)
            status, _ = chat(transport, "or-key", CF_ID, MESSAGES, 64,
                             cloudflare_key="cf-key")
            self.assertEqual(status, 200)
            (url, key, payload), = transport.calls
            self.assertEqual(url, CF_URL)
            self.assertEqual(key, "cf-key")
            self.assertEqual(payload, {"model": CF_WIRE,
                                       "messages": MESSAGES,
                                       "max_tokens": 64})
        transport = self._ok(cost=0.0)
        status, _ = chat(transport, "or-key", GAI_ID, MESSAGES, 64,
                         google_key="g-key")
        self.assertEqual(status, 200)
        (url, key, payload), = transport.calls
        self.assertEqual(url, GAI_URL)
        self.assertEqual(key, "g-key")
        self.assertNotEqual(key, "or-key")
        self.assertEqual(payload, {"model": GAI_WIRE,
                                   "messages": MESSAGES,
                                   "max_tokens": 64})

    def test_keyed_pool_includes_and_no_key_excludes(self):
        pool = direct_backend_pool(cloudflare_key="cf",
                                   cloudflare_account_id="acct",
                                   google_key="g")
        for mid in DEFAULT_CLOUDFLARE_POOL + DEFAULT_GOOGLEAI_POOL:
            self.assertIn(mid, pool)
        # Token without the account id assembles nothing.
        pool = direct_backend_pool(cloudflare_key="cf")
        for mid in DEFAULT_CLOUDFLARE_POOL:
            self.assertNotIn(mid, pool)
        pool = direct_backend_pool()
        for mid in DEFAULT_CLOUDFLARE_POOL + DEFAULT_GOOGLEAI_POOL:
            self.assertNotIn(mid, pool)


class StealthGateTests(_IsolatedHome):
    """HARNESS_MODEL_PRESET=stealth: stealth/alpha only, $0 only, fail closed."""

    def setUp(self):
        super().setUp()
        os.environ["HARNESS_MODEL_PRESET"] = "stealth"

    def tearDown(self):
        # load_settings records the resolved preset in a module global;
        # clear it so the gate cannot leak into later tests.
        config._LOADED_MODEL_PRESET = ""
        super().tearDown()

    def test_qualifying_predicate(self):
        self.assertTrue(is_stealth_alpha_id(KILO_ID))
        self.assertTrue(is_stealth_alpha_id("big-pickle"))
        self.assertTrue(is_stealth_alpha_id("openrouter/owl-alpha"))
        self.assertFalse(is_stealth_alpha_id("google/gemma-4-31b-it:free"))
        self.assertTrue(stealth_qualifies(KILO_ID))
        # Identity without a committed $0 price does not qualify.
        self.assertFalse(stealth_qualifies("openrouter/owl-alpha"))
        self.assertFalse(stealth_qualifies("stealth/crouton-alpha"))
        # Free without stealth identity does not qualify.
        self.assertFalse(stealth_qualifies("google/gemma-4-31b-it:free"))
        # Paid committed offers do not qualify.
        self.assertFalse(stealth_qualifies(GROQ_ID))
        self.assertFalse(stealth_qualifies(CEREBRAS_ID))

    def test_kilo_dispatches_under_the_preset(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        status, _ = chat(transport, "or-key", KILO_ID, MESSAGES, 64)
        self.assertEqual(status, 200)
        (url, key, _), = transport.calls
        self.assertEqual(url, KILO_URL)
        self.assertEqual(key, "")

    def test_free_but_non_stealth_openrouter_id_is_refused(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with self.assertRaisesRegex(HarnessError, "stealth preset"):
            chat(transport, "or-key", "google/gemma-4-31b-it:free",
                 MESSAGES, 64)
        self.assertEqual(transport.calls, [])

    def test_paid_stealth_shaped_id_is_refused(self):
        # A stealth-named direct offer at a nonzero price fails gate 2.
        from harness import direct_compat as _dc
        paid = _dc._offer("kilo/stealth/paid-model", "stealth/paid-model",
                          KILO_PROVIDER, 1.0, 2.0)
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with mock.patch.dict(_dc.KILO_OFFERS,
                             {"kilo/stealth/paid-model": paid}):
            self.assertFalse(stealth_qualifies("kilo/stealth/paid-model"))
            with self.assertRaisesRegex(HarnessError, "stealth preset"):
                chat(transport, "or-key", "kilo/stealth/paid-model",
                     MESSAGES, 64)
        self.assertEqual(transport.calls, [])
        # An OpenRouter stealth id with no committed $0 price is refused.
        with self.assertRaisesRegex(HarnessError, "stealth preset"):
            chat(transport, "or-key", "stealth/crouton-alpha", MESSAGES, 64)
        self.assertEqual(transport.calls, [])

    def test_unknown_kilo_id_is_refused_under_the_preset(self):
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        with self.assertRaisesRegex(HarnessError, "stealth preset"):
            chat(transport, "or-key", "kilo/no-such-model", MESSAGES, 64)
        self.assertEqual(transport.calls, [])

    def test_governor_preflight_refuses_non_qualifying_and_priced(self):
        from harness.spend import SpendGovernor
        transport = RecordingTransport([(200, _resp(cost=0.0))])
        gov = SpendGovernor(transport, "or-key")
        total, _ = gov.preflight("hi", [("apply", KILO_ID, 64, 0)])
        self.assertEqual(total, 0.0)
        with self.assertRaisesRegex(HarnessError, "stealth preset"):
            gov.preflight("hi", [("apply", "google/gemma-4-31b-it:free",
                                  64, 0)])
        self.assertEqual(transport.calls, [])

    def test_load_settings_under_the_preset(self):
        from harness.config import load_settings, stealth_qualifying_pool
        settings = load_settings(overrides={"model_preset": "stealth"})
        self.assertEqual(settings.model_preset, "stealth")
        self.assertEqual(settings.max_cost, 0.0)
        self.assertEqual(settings.task_max_cost, 0.0)
        self.assertFalse(settings.allow_escalation)
        # General form (Patch 3 rework): every surface is exactly the
        # committed qualifying set -- Kilo pool UNION qualifying OpenRouter
        # ids. Was [KILO_ID] before the rework.
        self.assertEqual(settings.apply_pool, stealth_qualifying_pool())
        self.assertEqual(settings.panel_pool, stealth_qualifying_pool())
        self.assertEqual(settings.local_pool, stealth_qualifying_pool())
        self.assertIn(KILO_ID, settings.apply_pool)

    def test_load_settings_refuses_a_non_qualifying_pool_override(self):
        from harness.config import load_settings
        with self.assertRaisesRegex(HarnessError, "stealth preset"):
            load_settings(overrides={
                "model_preset": "stealth",
                "apply_pool": "google/gemma-4-31b-it:free"})

    def test_preset_off_leaves_the_gate_open(self):
        os.environ.pop("HARNESS_MODEL_PRESET", None)
        config._LOADED_MODEL_PRESET = ""
        config.assert_stealth_gate("google/gemma-4-31b-it:free")
        config.assert_stealth_gate(GROQ_ID)


if __name__ == "__main__":
    unittest.main()
