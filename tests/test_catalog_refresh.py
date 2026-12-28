"""Automatic direct-backend catalog refresh (catalog_refresh).

Hermetic. Every feed is an injected fixture in the provider's documented
shape; no test touches the network or a real key. HOME and CONFIG_DIR
point at a temp dir, so the operator's real config, key files and any
real refresh cache are never read or written.

The acceptance case is TokenRouter's 2026-12-15 free-tier announcement:
on this tree neither deepseek-v4.1-flash-1214-free nor
z-ai/glm-5.3-flash-free has a committed offer or a committed ladder
rung, so both can only arrive via the refresh.
"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from harness import catalog_refresh, cli, config
from harness.cli_parser import build_parser
from harness.catalog_refresh import (CATALOG_REFRESH_TTL, refresh_catalogs,
                                     refreshed_free_models, refreshed_models,
                                     refreshed_offer)
from harness.direct_compat import TOKENROUTER_OFFERS, resolve_offer
from harness.errors import HarnessError

TR_1214 = "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free"
TR_GLM_FREE = "tokenrouter/z-ai/glm-5.3-flash-free"
TR_PAID = "tokenrouter/deepseek/deepseek-v4.1-flash-1017"

# TokenRouter's documented gateway shape (OpenRouter-style /v1/models):
# per-token string pricing; the -free ids price "0"/"0"; the bare 1017 id
# is PAID ($0.075/$0.30 per 1M == 7.5e-8/3e-7 per token); a "-1" price is
# the dynamic-pricing marker, not a price.
TOKENROUTER_FEED = {"data": [
    {"id": "deepseek/deepseek-v4.1-flash-1214-free",
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "z-ai/glm-5.3-flash-free",
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "deepseek/deepseek-v4.1-flash-1017",
     "pricing": {"prompt": "0.000000075", "completion": "0.0000003"}},
    {"id": "acme/dynamic-1",
     "pricing": {"prompt": "-1", "completion": "-1"}},
]}

CEREBRAS_FEED = {"data": [
    {"id": "acme/cerebras-free-1",
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "acme/cerebras-paid-1",
     "pricing": {"prompt": "0.0000001", "completion": "0.0000001"}},
]}

KILO_FEED = {"data": [
    {"id": "kilo-auto/free", "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "upstage/solar-mini-4-5-free",
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "acme/paid-1", "pricing": {"prompt": "0.000001",
                                      "completion": "0.000002"}},
]}

GROQ_FEED = {"data": [
    # A committed id the fixture tries to reprice: committed must win.
    {"id": "openai/gpt-oss-120b",
     "pricing": {"prompt": "0.000009", "completion": "0.000009"}},
    {"id": "acme/new-paid-1",
     "pricing": {"prompt": "0.0000002", "completion": "0.0000008"}},
    {"id": "whisper-large-v3-turbo"},  # no pricing block at all
    # A per-million figure sitting in a per-token field: implausible as a
    # per-token rate, so not a price.
    {"id": "acme/unit-trap-1",
     "pricing": {"prompt": "0.075", "completion": "0.30"}},
]}

NIM_FEED = {"data": [
    {"id": "acme/presence-only-1", "object": "model"},
    {"id": "z-ai/glm-5.3-flash", "object": "model"},
]}

GOOGLE_FEED = {"models": [
    {"name": "models/gemini-new-1",
     "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/embedding-1",
     "supportedGenerationMethods": ["embedContent"]},
]}

CLOUDFLARE_FEED = {"result": [
    {"id": "uuid-1", "name": "@cf/acme/new-1", "task": {"name": "Text Generation"}},
]}

ZAI_FEED = {"data": [
    {"id": "glm-z1", "object": "model"},
    {"id": "glm-z2", "object": "model"},
]}

FEEDS = {
    "tokenrouter": TOKENROUTER_FEED,
    "cerebras": CEREBRAS_FEED,
    "kilo": KILO_FEED,
    "groq": GROQ_FEED,
    "nim": NIM_FEED,
    "zai": ZAI_FEED,
    "googleai": GOOGLE_FEED,
    "cloudflare": CLOUDFLARE_FEED,
}

_ALL_KEYS = {p: None for p in
             ("tokenrouter", "groq", "cerebras", "kilo", "nim", "zai",
              "cloudflare", "googleai")}


def _fetch_for(feeds, calls=None):
    """A fetch(url, key, auth=...) that serves fixtures by URL host/path."""
    def fetch(url, api_key, auth="bearer"):
        if calls is not None:
            calls.append(url)
        for provider, payload in feeds.items():
            if provider == "tokenrouter" and "tokenrouter" in url:
                return payload
            if provider == "cerebras" and "cerebras" in url:
                return payload
            if provider == "kilo" and "kilo" in url:
                return payload
            if provider == "groq" and "groq" in url:
                return payload
            if provider == "nim" and "nvidia" in url:
                return payload
            if provider == "zai" and "z.ai" in url:
                return payload
            if provider == "googleai" and "googleapis" in url:
                return payload
            if provider == "cloudflare" and "cloudflare" in url:
                return payload
        raise HarnessError(f"no fixture for {url}")
    return fetch


class _IsolatedHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.config_dir = self.home / ".config" / "harness"
        self.config_dir.mkdir(parents=True)
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        for name in list(os.environ):
            if name.endswith(("_API_KEY", "_KEY")) or name.startswith("HARNESS_"):
                os.environ.pop(name, None)
        self._cfg = mock.patch.object(config, "CONFIG_DIR",
                                      str(self.config_dir))
        self._cfg.start()
        self.cache_path = catalog_refresh.catalog_cache_path()

    def tearDown(self):
        self._cfg.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _refresh(self, providers, feeds=None, **kw):
        keys = dict(_ALL_KEYS)
        for p in providers:
            keys[p] = "test-key"
        return refresh_catalogs(fetch=_fetch_for(feeds or FEEDS),
                                keys=keys, **kw)


class RefreshAdmissionTests(_IsolatedHome):
    def test_tokenrouter_free_ids_arrive_without_committed_entries(self):
        # The acceptance precondition: no committed offer, no committed
        # rung for either id on this tree.
        self.assertNotIn(TR_1214, TOKENROUTER_OFFERS)
        self.assertNotIn(TR_GLM_FREE, TOKENROUTER_OFFERS)
        self.assertNotIn(TR_1214, config.FREE_TIER2_TOKENROUTER_POOL)
        self.assertNotIn(TR_GLM_FREE, config.FREE_TIER2_TOKENROUTER_POOL)
        with self.assertRaises(HarnessError):
            resolve_offer(TR_1214)

        report = self._refresh(["tokenrouter"])
        self.assertEqual(report["tokenrouter"]["status"], "refreshed")
        self.assertEqual(report["tokenrouter"]["priced"], 3)

        free = refreshed_free_models("tokenrouter")
        self.assertEqual(free, [TR_1214, TR_GLM_FREE])
        offer = resolve_offer(TR_1214)
        self.assertEqual((offer.prompt, offer.completion), (0.0, 0.0))
        offer = resolve_offer(TR_GLM_FREE)
        self.assertEqual((offer.prompt, offer.completion), (0.0, 0.0))

        ladder = config.free_ladder("t-key", "", "", "", "", "")
        self.assertIn(TR_1214, ladder)
        self.assertIn(TR_GLM_FREE, ladder)
        # They sit in the TokenRouter tier: after the keyless tiers,
        # before the (absent) later keyed tiers' positions -- and the
        # committed TokenRouter rungs keep their places ahead of them.
        self.assertLess(ladder.index("tokenrouter/deepseek/"
                                     "deepseek-v4.1-flash-1017-free"),
                        ladder.index(TR_1214))

    def test_refreshed_free_id_prices_through_the_governor(self):
        self._refresh(["tokenrouter"])
        from harness.spend import SpendGovernor

        class _RefusingTransport:
            def get(self, *a, **k):
                raise AssertionError("no catalog consult for direct ids")

            def post(self, *a, **k):
                raise AssertionError("no post in a pricing read")

        gov = SpendGovernor(_RefusingTransport(), "or-key")
        pricing = gov.fetch_pricing([TR_1214])
        self.assertEqual(pricing[TR_1214], (0.0, 0.0))
        self.assertTrue(gov.is_free(TR_1214))

    def test_kilo_refreshed_free_rungs_join_the_keyless_tier(self):
        self._refresh(["kilo"])
        ladder = config.free_ladder("", "", "", "", "", "")
        self.assertIn("kilo/upstage/solar-mini-4-5-free", ladder)
        # The committed kilo rung is not duplicated by its feed row.
        self.assertEqual(ladder.count("kilo/kilo-auto/free"), 1)


class AdmissionRefusalTests(_IsolatedHome):
    def test_paid_refreshed_model_never_enters_the_free_ladder(self):
        self._refresh(["tokenrouter"])
        self.assertNotIn(TR_PAID, refreshed_free_models("tokenrouter"))
        ladder = config.free_ladder("t-key", "", "", "", "", "")
        self.assertNotIn(TR_PAID, ladder)
        # ...but its provider-reported price does price it when pinned:
        # $0.075/$0.30 per 1M, exactly as the feed states per token.
        offer = resolve_offer(TR_PAID)
        self.assertAlmostEqual(offer.prompt, 0.075 / 1_000_000)
        self.assertAlmostEqual(offer.completion, 0.30 / 1_000_000)

    def test_dynamic_pricing_marker_is_not_a_price(self):
        self._refresh(["tokenrouter"])
        self.assertIsNone(refreshed_offer("tokenrouter/acme/dynamic-1"))
        with self.assertRaises(HarnessError):
            resolve_offer("tokenrouter/acme/dynamic-1")

    def test_presence_only_feed_admits_and_prices_nothing(self):
        self._refresh(["nim"])
        rows = refreshed_models("nim")
        self.assertEqual([r["wire"] for r in rows],
                         ["acme/presence-only-1", "z-ai/glm-5.3-flash"])
        self.assertEqual(refreshed_free_models("nim"), [])
        with self.assertRaises(HarnessError):
            resolve_offer("nim/acme/presence-only-1")

    def test_implausible_per_token_price_is_not_a_price(self):
        self._refresh(["groq"])
        self.assertIsNone(refreshed_offer("groq/acme/unit-trap-1"))
        with self.assertRaises(HarnessError):
            resolve_offer("groq/acme/unit-trap-1")
        # The unpriced row (no pricing block) is likewise refused.
        with self.assertRaises(HarnessError):
            resolve_offer("groq/whisper-large-v3-turbo")

    def test_refreshed_paid_pricing_and_committed_wins(self):
        self._refresh(["groq"])
        offer = resolve_offer("groq/acme/new-paid-1")
        self.assertAlmostEqual(offer.prompt, 0.2 / 1_000_000)
        self.assertAlmostEqual(offer.completion, 0.8 / 1_000_000)
        # The fixture's attempt to reprice a committed id is ignored:
        # committed offers are the fallback of record and refresh only
        # fills gaps.
        offer = resolve_offer("groq/openai/gpt-oss-120b")
        self.assertAlmostEqual(offer.prompt, 0.15 / 1_000_000)
        self.assertAlmostEqual(offer.completion, 0.60 / 1_000_000)


class CerebrasAndKiloKeylessTests(_IsolatedHome):
    def test_cerebras_feed_prices_and_admits_free(self):
        # Cerebras shares the OpenAI-compatible shape; no key is held
        # on the operator seat, so this lane is fixture-proven only.
        report = self._refresh(["cerebras"])
        self.assertEqual(report["cerebras"]["status"], "refreshed")
        self.assertEqual(refreshed_free_models("cerebras"),
                         ["cerebras/acme/cerebras-free-1"])
        offer = resolve_offer("cerebras/acme/cerebras-paid-1")
        self.assertAlmostEqual(offer.prompt, 0.1 / 1_000_000)

    def test_kilo_sentinel_fetches_with_an_empty_key(self):
        # The keyless sentinel must never be posted as a bearer token:
        # dispatch translates it to "" (chat.py) and the catalog fetch
        # does the same, or Kilo rejects the pull it did not issue.
        seen = {}

        def fetch(url, api_key, auth="bearer"):
            seen["api_key"] = api_key
            return KILO_FEED

        keys = dict(_ALL_KEYS, kilo=config.KILO_NO_KEY_SENTINEL)
        report = refresh_catalogs(fetch=fetch, keys=keys)
        self.assertEqual(report["kilo"]["status"], "refreshed")
        self.assertEqual(seen["api_key"], "")


class BestEffortGateTests(_IsolatedHome):
    def test_best_effort_is_inert_while_the_suite_pin_is_set(self):
        # tests/__init__ pins HARNESS_CATALOG_REFRESH_DISABLE=1 for the
        # whole suite; a server start inside a test must not fetch.
        def fetch(url, api_key, auth="bearer"):
            raise AssertionError("best-effort refresh fetched in a test")

        with mock.patch.dict(os.environ,
                             {"HARNESS_CATALOG_REFRESH_DISABLE": "1"}):
            self.assertEqual(
                catalog_refresh.refresh_catalogs_best_effort(fetch=fetch),
                {})

    def test_best_effort_refreshes_when_the_pin_is_absent(self):
        env = {k: v for k, v in os.environ.items()
               if k != "HARNESS_CATALOG_REFRESH_DISABLE"}
        with mock.patch.dict(os.environ, env, clear=True):
            report = catalog_refresh.refresh_catalogs_best_effort(
                fetch=_fetch_for(FEEDS),
                keys=dict(_ALL_KEYS, tokenrouter="k"))
        self.assertEqual(report["tokenrouter"]["status"], "refreshed")


class FeedShapeTests(_IsolatedHome):
    def test_google_native_shape_strips_prefix_and_filters(self):
        self._refresh(["googleai"])
        rows = refreshed_models("googleai")
        self.assertEqual([r["wire"] for r in rows], ["gemini-new-1"])

    def test_cloudflare_search_shape_uses_name_as_wire(self):
        # Cloudflare refresh needs the account id beside the token.
        with mock.patch.object(config, "resolve_cloudflare_account_id",
                               return_value="acct-1"):
            self._refresh(["cloudflare"])
        rows = refreshed_models("cloudflare")
        self.assertEqual([r["wire"] for r in rows], ["@cf/acme/new-1"])


class FallbackAndTtlTests(_IsolatedHome):
    def test_failed_refresh_changes_nothing(self):
        before = config.free_ladder("t-key", "", "", "", "", "")

        def boom(url, api_key, auth="bearer"):
            raise HarnessError("HTTP 503 from the fixture")

        keys = dict(_ALL_KEYS, tokenrouter="k")
        report = refresh_catalogs(fetch=boom, keys=keys)
        self.assertEqual(report["tokenrouter"]["status"], "failed")
        self.assertIn("503", report["tokenrouter"]["error"])
        self.assertFalse(os.path.exists(self.cache_path))
        self.assertEqual(config.free_ladder("t-key", "", "", "", "", ""),
                         before)
        with self.assertRaises(HarnessError):
            resolve_offer(TR_1214)

    def test_failed_refresh_keeps_the_previous_cache(self):
        self._refresh(["tokenrouter"], now=1_000_000.0)
        with open(self.cache_path, "rb") as f:
            before_bytes = f.read()

        def boom(url, api_key, auth="bearer"):
            raise HarnessError("HTTP 503 from the fixture")

        keys = dict(_ALL_KEYS, tokenrouter="k")
        report = refresh_catalogs(fetch=boom, keys=keys, force=True,
                                  now=1_000_100.0)
        self.assertEqual(report["tokenrouter"]["status"], "failed")
        with open(self.cache_path, "rb") as f:
            self.assertEqual(f.read(), before_bytes)
        # The surviving cache still admits.
        self.assertEqual(refreshed_free_models("tokenrouter"),
                         [TR_1214, TR_GLM_FREE])

    def test_corrupt_cache_reads_as_no_cache(self):
        Path(self.cache_path).write_text("{not json", encoding="utf-8")
        self.assertEqual(catalog_refresh.load_catalog_cache(), {})
        self.assertEqual(refreshed_free_models("tokenrouter"), [])
        ladder = config.free_ladder("t-key", "", "", "", "", "")
        self.assertNotIn(TR_1214, ladder)

    def test_ttl_gates_the_pull_and_force_overrides(self):
        calls = []
        keys = dict(_ALL_KEYS, tokenrouter="k")
        fetch = _fetch_for(FEEDS, calls)
        r1 = refresh_catalogs(fetch=fetch, keys=keys, now=2_000_000.0)
        self.assertEqual(r1["tokenrouter"]["status"], "refreshed")
        self.assertEqual(len(calls), 1)
        r2 = refresh_catalogs(fetch=fetch, keys=keys,
                              now=2_000_000.0 + 3600)
        self.assertEqual(r2["tokenrouter"]["status"], "fresh")
        self.assertEqual(len(calls), 1)
        r3 = refresh_catalogs(fetch=fetch, keys=keys,
                              now=2_000_000.0 + CATALOG_REFRESH_TTL + 1)
        self.assertEqual(r3["tokenrouter"]["status"], "refreshed")
        self.assertEqual(len(calls), 2)
        r4 = refresh_catalogs(fetch=fetch, keys=keys, force=True,
                              now=2_000_000.0 + CATALOG_REFRESH_TTL + 2)
        self.assertEqual(r4["tokenrouter"]["status"], "refreshed")
        self.assertEqual(len(calls), 3)

    def test_no_key_skips_without_fetching_or_writing(self):
        calls = []
        report = refresh_catalogs(fetch=_fetch_for(FEEDS, calls),
                                  keys=dict(_ALL_KEYS))
        self.assertTrue(all(r["status"] == "skipped-no-key"
                            for r in report.values()))
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(self.cache_path))

    def test_cache_file_is_valid_json_with_schema(self):
        self._refresh(["tokenrouter"])
        data = json.loads(Path(self.cache_path).read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        entry = data["backends"]["tokenrouter"]
        self.assertIsNone(entry["error"])
        self.assertEqual(len(entry["models"]), 4)


class EdgeCaseTests(_IsolatedHome):
    def test_refreshed_offer_unknown_prefix_and_cache_miss(self):
        self.assertIsNone(refreshed_offer("bogus/model-1"))
        self.assertIsNone(refreshed_offer("groq/not-in-any-feed"))
        self._refresh(["groq"])
        self.assertIsNone(refreshed_offer("groq/still-not-in-the-feed"))

    def test_non_dict_and_envelopeless_feeds_fail_the_backend(self):
        keys = dict(_ALL_KEYS, groq="k", nim="k")

        def fetch(url, api_key, auth="bearer"):
            if "groq" in url:
                return ["not", "an", "object"]
            return {"unexpected": []}

        report = refresh_catalogs(fetch=fetch, keys=keys)
        self.assertEqual(report["groq"]["status"], "failed")
        self.assertIn("not an object", report["groq"]["error"])
        self.assertEqual(report["nim"]["status"], "failed")
        self.assertIn("no 'data' list", report["nim"]["error"])

    def test_non_dict_cache_json_reads_as_no_cache(self):
        Path(self.cache_path).write_text('["a", "list"]', encoding="utf-8")
        self.assertEqual(catalog_refresh.load_catalog_cache(), {})


class RemainingBranchTests(_IsolatedHome):
    """The error/edge branches the CI coverage audit (D12) named after
    the first cure round: raises and skips that only a deliberately
    malformed feed or a direct call reaches."""

    def test_cloudflare_without_account_id_fails_the_backend(self):
        with mock.patch.object(config, "resolve_cloudflare_account_id",
                               return_value=None):
            report = self._refresh(["cloudflare"])
        self.assertEqual(report["cloudflare"]["status"], "failed")
        self.assertIn("account id", report["cloudflare"]["error"])

    def test_unknown_provider_raises_at_both_seams(self):
        with self.assertRaises(HarnessError):
            catalog_refresh._catalog_url("bogus")
        with self.assertRaises(HarnessError):
            catalog_refresh.provider_prefix("bogus")
        with self.assertRaises(HarnessError):
            refreshed_free_models("bogus")

    def test_non_numeric_price_is_presence_only(self):
        feed = {"data": [{"id": "acme/broken-price",
                          "pricing": {"prompt": "not-a-number",
                                      "completion": "0"}}]}
        keys = dict(_ALL_KEYS, groq="k")
        report = refresh_catalogs(fetch=_fetch_for({"groq": feed}),
                                  keys=keys)
        self.assertEqual(report["groq"]["status"], "refreshed")
        self.assertIsNone(refreshed_offer("groq/acme/broken-price"))
        with self.assertRaises(HarnessError):
            resolve_offer("groq/acme/broken-price")

    def test_unusable_rows_are_skipped_and_empty_parse_fails(self):
        feed = {"data": ["a-string-row", {"id": 42}, {"name": ""},
                         {"id": "acme/usable",
                          "pricing": {"prompt": "0", "completion": "0"}}]}
        keys = dict(_ALL_KEYS, groq="k")
        report = refresh_catalogs(fetch=_fetch_for({"groq": feed}),
                                  keys=keys)
        self.assertEqual(report["groq"]["status"], "refreshed")
        self.assertEqual([r["wire"] for r in refreshed_models("groq")],
                         ["acme/usable"])

        empty = {"data": [{"id": 42}]}
        report = refresh_catalogs(fetch=_fetch_for({"groq": empty}),
                                  keys=keys, force=True)
        self.assertEqual(report["groq"]["status"], "failed")
        self.assertIn("no usable rows", report["groq"]["error"])

    def test_google_row_with_non_string_name_is_skipped(self):
        feed = {"models": [
            {"name": 123,
             "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-ok",
             "supportedGenerationMethods": ["generateContent"]},
        ]}
        report = self._refresh(["googleai"], feeds={"googleai": feed})
        self.assertEqual(report["googleai"]["status"], "refreshed")
        self.assertEqual([r["wire"] for r in refreshed_models("googleai")],
                         ["gemini-ok"])

    def test_resolver_path_when_no_keys_are_injected(self):
        # refresh_catalogs() with keys=None resolves each backend's key
        # itself: in the isolated home only Kilo's keyless sentinel
        # resolves, so Kilo refreshes and the rest skip.
        report = refresh_catalogs(fetch=_fetch_for(FEEDS))
        self.assertEqual(report["kilo"]["status"], "refreshed")
        for provider in ("tokenrouter", "groq", "nim", "zai",
                         "cloudflare", "googleai"):
            self.assertEqual(report[provider]["status"], "skipped-no-key",
                             provider)

    def test_refreshed_zero_rows_join_cloudflare_and_google_tiers(self):
        cache = {"schema_version": 1, "backends": {
            "cloudflare": {"fetched_at": 0, "error": None, "models": [
                {"wire": "@cf/acme/refreshed-free", "prompt": 0.0,
                 "completion": 0.0, "context_length": 0}]},
            "googleai": {"fetched_at": 0, "error": None, "models": [
                {"wire": "gemini-refreshed-free", "prompt": 0.0,
                 "completion": 0.0, "context_length": 0}]},
        }}
        catalog_refresh.save_catalog_cache(cache)
        ladder = config.free_ladder("", "", "", "cf-key", "acct-1",
                                    "g-key")
        self.assertIn("cloudflare/@cf/acme/refreshed-free", ladder)
        self.assertIn("googleai/gemini-refreshed-free", ladder)


class ZaiFeedTests(_IsolatedHome):
    def test_zai_presence_only_feed(self):
        report = self._refresh(["zai"])
        self.assertEqual(report["zai"]["status"], "refreshed")
        rows = refreshed_models("zai")
        self.assertEqual([r["wire"] for r in rows], ["glm-z1", "glm-z2"])
        self.assertEqual(refreshed_free_models("zai"), [])


class _FakeResponse:
    def __init__(self, body):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class DefaultFetchTests(unittest.TestCase):
    """The real catalog GET (_default_fetch) with urlopen mocked out:
    the suite never touches the network, but the fetch's own lines --
    headers, error translation, JSON parsing -- are executed here."""

    def _run(self, urlopen, url="https://api.example.test/v1/models",
             key="k-1", auth="bearer"):
        with mock.patch.object(urllib.request, "urlopen", urlopen):
            return catalog_refresh._default_fetch(url, key, auth=auth)

    def test_bearer_success_and_header(self):
        seen = {}

        def urlopen(req, timeout=None):
            seen["auth"] = req.get_header("Authorization")
            return _FakeResponse(b'{"data": [{"id": "m1"}]}')

        payload = self._run(urlopen)
        self.assertEqual(payload, {"data": [{"id": "m1"}]})
        self.assertEqual(seen["auth"], "Bearer k-1")

    def test_google_auth_header(self):
        seen = {}

        def urlopen(req, timeout=None):
            seen["goog"] = req.get_header("X-goog-api-key")
            seen["auth"] = req.get_header("Authorization")
            return _FakeResponse(b'{"models": []}')

        self._run(urlopen, url="https://generativelanguage.googleapis.com"
                               "/v1beta/models", auth="google")
        self.assertEqual(seen["goog"], "k-1")
        self.assertIsNone(seen["auth"])

    def test_http_error_names_status_and_body(self):
        def urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 503, "unavailable", None,
                io.BytesIO(b"slow down"))

        with self.assertRaises(HarnessError) as ctx:
            self._run(urlopen)
        self.assertIn("HTTP 503", str(ctx.exception))
        self.assertIn("slow down", str(ctx.exception))

    def test_url_error_is_a_harness_error(self):
        def urlopen(req, timeout=None):
            raise urllib.error.URLError("no route")

        with self.assertRaises(HarnessError) as ctx:
            self._run(urlopen)
        self.assertIn("failed", str(ctx.exception))

    def test_non_json_body_is_a_harness_error(self):
        def urlopen(req, timeout=None):
            return _FakeResponse(b"<html>not json</html>")

        with self.assertRaises(HarnessError) as ctx:
            self._run(urlopen)
        self.assertIn("non-JSON", str(ctx.exception))

    def test_error_payload_is_a_harness_error(self):
        def urlopen(req, timeout=None):
            return _FakeResponse(b'{"error": {"message": "bad key"}}')

        with self.assertRaises(HarnessError) as ctx:
            self._run(urlopen)
        self.assertIn("bad key", str(ctx.exception))


class SaveCacheFailureTests(_IsolatedHome):
    def test_failed_replace_cleans_up_and_raises(self):
        cache = {"schema_version": 1, "backends": {}}
        with mock.patch.object(catalog_refresh.os, "replace",
                               side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                catalog_refresh.save_catalog_cache(cache)
        leftovers = [p for p in Path(self.config_dir).iterdir()
                     if p.name.startswith(".catalog_refresh-")]
        self.assertEqual(leftovers, [])
        self.assertFalse(os.path.exists(self.cache_path))


class CliRefreshEntryTests(_IsolatedHome):
    def test_economics_refresh_catalogs_flag_runs_the_writer(self):
        opts = build_parser().parse_args(["economics", "--refresh-catalogs"])
        self.assertTrue(opts.refresh_catalogs)
        report = {"groq": {"status": "refreshed", "models": 11,
                           "priced": 6, "error": None}}
        buf = io.StringIO()
        with mock.patch.object(cli, "refresh_catalogs",
                               return_value=report) as writer:
            with redirect_stdout(buf):
                cli._cmd_economics(opts, None)
        writer.assert_called_once_with(force=True)
        self.assertIn('"groq"', buf.getvalue())
        self.assertIn('"refreshed"', buf.getvalue())


if __name__ == "__main__":
    unittest.main()
