"""Free-optimization preset + free-pool admission baseline.

Hermetic: a recording transport and scripted completers supply every
response; no network, no provider key. The preset tests mirror the
stealth gate tests in test_direct_compat.py; the baseline tests drive
harness.free_baseline with completers that answer from ground truth.
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from harness import config
from harness.chat import chat
from harness.config import (FREE_CATALOG_ONLY, FREE_LADDER_RATIONALE,
                            FREE_OPTIMIZED_POOL, free_qualifies,
                            load_settings)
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
