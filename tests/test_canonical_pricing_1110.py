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


class SnapshotReloadTests(unittest.TestCase):
    """Codex patrol (PR #1115): prices and freshness read the same
    snapshot version -- a refresh on disk reaches a long-running
    process's pricing without a restart."""

    def setUp(self):
        import harness.routing_table as rt
        self._rt = rt
        self._saved_table = dict(rt.SNAPSHOT_PRICE_TABLE)
        self._saved_key = rt._SNAPSHOT_FILE_KEY
        self.addCleanup(self._restore)

    def _restore(self):
        self._rt.SNAPSHOT_PRICE_TABLE.clear()
        self._rt.SNAPSHOT_PRICE_TABLE.update(self._saved_table)
        self._rt._SNAPSHOT_FILE_KEY = self._saved_key

    def _write_snapshot(self, path, prompt_rate):
        import json
        doc = {"captured_at": "2026-12-11T00:00:00Z", "max_age_days": 14,
               "price_table": {"acme/model": {
                   "prompt_per_token": prompt_rate,
                   "completion_per_token": 2.0, "tier": "T1"}}}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def test_a_refreshed_snapshot_reaches_pricing_in_process(self):
        import os
        import tempfile
        from harness.routing_table import (
            check_tier_snapshot_freshness, snapshot_price_per_token)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tiers.snapshot.json")
            self._write_snapshot(path, 1.0)
            with mock.patch.object(self._rt, "TIERS_SNAPSHOT_PATH", path):
                self._rt._SNAPSHOT_FILE_KEY = None
                self.assertEqual(snapshot_price_per_token("acme/model"),
                                 (1.0, 2.0))
                # Rewrite with new rates and a moved mtime: the next
                # price read serves the refreshed table, the version
                # the freshness check validates.
                self._write_snapshot(path, 3.0)
                st = os.stat(path)
                os.utime(path, ns=(st.st_atime_ns,
                                   st.st_mtime_ns + 1_000_000_000))
                self.assertEqual(snapshot_price_per_token("acme/model"),
                                 (3.0, 2.0))
                verdict = check_tier_snapshot_freshness(
                    path, now=None)
                self.assertEqual(verdict["captured_at"],
                                 "2026-12-11T00:00:00Z")


class SnapshotClockPinTests(unittest.TestCase):
    """Codex patrol (PR #1115): the freshness clock is pinnable via
    HARNESS_SNAPSHOT_NOW; an explicit now always outranks the pin."""

    def _verdict(self, path, **kwargs):
        from harness.routing_table import check_tier_snapshot_freshness
        return check_tier_snapshot_freshness(path, **kwargs)

    def test_env_pin_and_explicit_now_precedence(self):
        import json
        import os
        import tempfile
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tiers.snapshot.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"captured_at": "2026-12-11T00:00:00Z",
                           "max_age_days": 14, "price_table": {}}, fh)
            with mock.patch.dict(
                    os.environ,
                    {"HARNESS_SNAPSHOT_NOW": "2026-12-12T00:00:00+00:00"}):
                self.assertTrue(self._verdict(path)["fresh"])
            with mock.patch.dict(
                    os.environ,
                    {"HARNESS_SNAPSHOT_NOW": "2027-01-15T00:00:00+00:00"}):
                self.assertFalse(self._verdict(path)["fresh"])
                # Explicit now outranks the pin, in both directions.
                self.assertTrue(self._verdict(
                    path, now=datetime(2026, 12, 12,
                                       tzinfo=timezone.utc))["fresh"])
            with mock.patch.dict(
                    os.environ,
                    {"HARNESS_SNAPSHOT_NOW": "2026-12-12T00:00:00+00:00"}):
                self.assertFalse(self._verdict(
                    path, now=datetime(2027, 1, 15,
                                       tzinfo=timezone.utc))["fresh"])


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
