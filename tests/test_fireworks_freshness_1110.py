"""#1110 S3: the Fireworks pack carries the same freshness rule as the tiers snapshot.

Before this strike packs/fireworks.endpoints.json had a captured date and
no max_age and no checker: its staleness was invisible to every surface
that prices from it. The checker mirrors
routing_table.check_tier_snapshot_freshness's verdict shape.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from harness.endpoint_pricing import (check_fireworks_pack_freshness,
                                      load_fireworks_endpoints)


def _pack(directory, captured, max_age_days=14):
    path = os.path.join(directory, "fireworks.endpoints.json")
    doc = {"captured": captured, "unit": "usd_per_1m_tokens", "models": []}
    if max_age_days is not None:
        doc["max_age_days"] = max_age_days
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return path


class FireworksFreshnessTests(unittest.TestCase):
    def test_a_fresh_pack_passes(self):
        with tempfile.TemporaryDirectory() as d:
            path = _pack(d, "2026-12-10")
            verdict = check_fireworks_pack_freshness(
                path, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
            self.assertTrue(verdict["fresh"])
            self.assertTrue(verdict["ok"])
            self.assertIsNone(verdict["warning"])

    def test_a_stale_pack_fails_with_a_named_warning(self):
        with tempfile.TemporaryDirectory() as d:
            path = _pack(d, "2026-10-08")
            verdict = check_fireworks_pack_freshness(
                path, now=datetime(2026, 12, 10, tzinfo=timezone.utc))
            self.assertFalse(verdict["fresh"])
            self.assertIn("fireworks.endpoints.json", verdict["warning"])
            self.assertIn("max_age_days=14", verdict["warning"])

    def test_a_pack_without_max_age_uses_the_default_rule(self):
        with tempfile.TemporaryDirectory() as d:
            path = _pack(d, "2026-10-08", max_age_days=None)
            verdict = check_fireworks_pack_freshness(
                path, now=datetime(2026, 12, 10, tzinfo=timezone.utc))
            self.assertEqual(verdict["max_age_days"], 14.0)
            self.assertFalse(verdict["fresh"])

    def test_the_committed_pack_carries_the_rule_and_reports_its_age(self):
        loaded = load_fireworks_endpoints()
        self.assertEqual(loaded["max_age_days"], 14)
        verdict = loaded["freshness"]
        self.assertEqual(verdict["captured_at"], loaded["captured"])
        # Captured 2026-10-08: outside a 14-day window at any later read.
        self.assertFalse(verdict["fresh"])
        self.assertIn("fireworks.endpoints.json", verdict["warning"])


if __name__ == "__main__":
    unittest.main()
