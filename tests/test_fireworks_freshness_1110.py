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
        # The verdict must agree with the pack's own dates: fresh iff the
        # age is within the limit, with the warning naming the pack
        # exactly when it is stale. (Until the 2026-12-11 re-capture this
        # test pinned the F1 finding itself -- captured 2026-10-08, stale
        # at any later read; the cure cured the premise, so the pin now
        # states the invariant instead of the stale instance.)
        self.assertEqual(verdict["fresh"],
                         verdict["age_days"] <= verdict["max_age_days"])
        if verdict["fresh"]:
            self.assertIsNone(verdict["warning"])
        else:
            self.assertIn("fireworks.endpoints.json", verdict["warning"])

    # D12 coverage (PR #1115 landing): the checker's three malformed-
    # pack branches, each a named not-fresh verdict, never an exception.

    def test_an_unreadable_pack_is_a_named_not_fresh_verdict(self):
        with tempfile.TemporaryDirectory() as d:
            missing = os.path.join(d, "no-such-pack.json")
            verdict = check_fireworks_pack_freshness(missing)
        self.assertFalse(verdict["ok"])
        self.assertFalse(verdict["fresh"])
        self.assertIn("unreadable", verdict["warning"])

    def test_a_pack_without_a_captured_date_is_named(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fireworks.endpoints.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"models": []}, fh)
            verdict = check_fireworks_pack_freshness(path)
        self.assertFalse(verdict["fresh"])
        self.assertIn("no captured date", verdict["warning"])

    def test_a_pack_with_an_invalid_captured_date_is_named(self):
        with tempfile.TemporaryDirectory() as d:
            path = _pack(d, "not-a-date")
            verdict = check_fireworks_pack_freshness(path)
        self.assertFalse(verdict["fresh"])
        self.assertIn("not a valid date", verdict["warning"])


if __name__ == "__main__":
    unittest.main()
