"""#1110 S1 (GD-1): the tiers snapshot is the single price table of record.

Pins the cured contract:
- SpendGovernor.fetch_pricing prices OpenRouter ids from
  packs/tiers.snapshot.json and never reads a live catalog at runtime
  (these governors are built with transport=None: any live read would
  raise AttributeError, so a green run proves no live read happened).
- An id the snapshot does not price is refused by name.
- A stale snapshot fails closed at preflight with a named refusal.
- dynamic_allocation's spec table carries context windows only; prices
  derive from the snapshot.
"""
import unittest
from unittest import mock

from harness.errors import HarnessError
from harness.routing_table import SNAPSHOT_PRICE_TABLE
from harness.spend import SpendGovernor


def _governor():
    return SpendGovernor(transport=None, api_key="k")


class SnapshotPricingTests(unittest.TestCase):
    def test_fetch_pricing_reads_the_snapshot_not_a_live_catalog(self):
        gov = _governor()
        entry = SNAPSHOT_PRICE_TABLE["google/gemini-3.8-flash"]
        priced = gov.fetch_pricing(["google/gemini-3.8-flash"])
        self.assertEqual(
            priced["google/gemini-3.8-flash"],
            (entry["prompt_per_token"], entry["completion_per_token"]))

    def test_fetch_pricing_free_ids_price_at_zero_without_a_read(self):
        gov = _governor()
        priced = gov.fetch_pricing(
            ["google/gemma-4-31b-it:free", "openrouter/free"])
        self.assertEqual(priced["google/gemma-4-31b-it:free"], (0.0, 0.0))
        self.assertEqual(priced["openrouter/free"], (0.0, 0.0))

    def test_fetch_pricing_refuses_an_unpriced_id_by_name(self):
        gov = _governor()
        with self.assertRaises(HarnessError) as caught:
            gov.fetch_pricing(["unknown-vendor/not-in-the-table"])
        self.assertIn("not priced in packs/tiers.snapshot.json",
                      str(caught.exception))

    def test_fetch_pricing_fails_closed_on_a_stale_snapshot(self):
        gov = _governor()
        stale = {"ok": False, "fresh": False, "captured_at": "2026-11-03",
                 "age_days": 37.0, "max_age_days": 14.0,
                 "warning": "tiers.snapshot.json is 37.0 days old "
                            "(exceeds max_age_days=14)"}
        with mock.patch("harness.routing_table.check_tier_snapshot_freshness",
                        return_value=stale):
            with self.assertRaises(HarnessError) as caught:
                gov.fetch_pricing(["google/gemini-3.8-flash"])
        self.assertIn("stale", str(caught.exception))
        self.assertIn("GD-1", str(caught.exception))


class StruckPriceHomeTests(unittest.TestCase):
    def test_spec_table_carries_no_prices(self):
        from harness.dynamic_allocation import resolve_model_spec

        spec = resolve_model_spec("google/gemini-3.8-flash")
        self.assertFalse(hasattr(spec, "input_cost_per_million"))
        self.assertFalse(hasattr(spec, "output_cost_per_million"))
        self.assertEqual(spec.context_window, 1_048_576)

    def test_prices_derive_from_the_snapshot(self):
        from harness.dynamic_allocation import snapshot_price_per_million

        entry = SNAPSHOT_PRICE_TABLE["google/gemini-3.8-flash"]
        self.assertEqual(
            snapshot_price_per_million("google/gemini-3.8-flash"),
            (entry["prompt_per_token"] * 1e6,
             entry["completion_per_token"] * 1e6))
        self.assertIsNone(
            snapshot_price_per_million("unknown-vendor/not-in-the-table"))
        self.assertEqual(
            snapshot_price_per_million("google/gemma-4-31b-it:free"),
            (0.0, 0.0))

    def test_require_fresh_snapshot_raises_a_named_refusal(self):
        from harness.routing_table import (StaleSnapshotError,
                                           require_fresh_snapshot)

        stale = {"ok": False, "fresh": False,
                 "warning": "tiers.snapshot.json is 20.0 days old"}
        with mock.patch("harness.routing_table.check_tier_snapshot_freshness",
                        return_value=stale):
            with self.assertRaises(StaleSnapshotError):
                require_fresh_snapshot()
        verdict = require_fresh_snapshot()
        self.assertTrue(verdict["fresh"])


class SnapshotPriceEdgeTests(unittest.TestCase):
    """D12 coverage (PR #1115 landing): snapshot_price_per_token's None
    branches and the terminal reserve's unpriced-judge fallback."""

    def test_empty_id_prices_as_none(self):
        from harness.routing_table import snapshot_price_per_token
        self.assertIsNone(snapshot_price_per_token(""))
        self.assertIsNone(snapshot_price_per_token(None))

    def test_entry_missing_a_rate_prices_as_none(self):
        from harness.routing_table import snapshot_price_per_token
        with mock.patch.dict(
                SNAPSHOT_PRICE_TABLE,
                {"acme/half-priced": {"prompt_per_token": 0.5}}):
            self.assertIsNone(snapshot_price_per_token("acme/half-priced"))

    def test_unpriced_judge_falls_back_to_the_callers_reserve(self):
        from harness.dynamic_allocation import (
            compute_dynamic_terminal_reserve)
        reserve = compute_dynamic_terminal_reserve(
            "python -m pytest tests", judge_model="acme/unpriced-judge",
            fallback_reserve=0.0075)
        self.assertEqual(reserve, 0.0075)


if __name__ == "__main__":
    unittest.main()
