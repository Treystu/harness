"""D12 coverage for PR #1113's spend-fence surface: the pure
multiplier/freshness classifiers in spend_approval and the governor's
_fence_decision branches, exercised directly at their seams."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from harness import spend_approval as sa
from harness.spend import SpendGovernor


def _table(**entries):
    table = {sa.BASELINE_MODEL: {"prompt_per_token": 1.0,
                                 "completion_per_token": 2.0}}
    table.update(entries)
    return table


class MultiplierStatusTests(unittest.TestCase):
    def test_an_empty_id_is_unpriced(self):
        self.assertEqual(sa.multiplier_status("", _table()),
                         ("unpriced", None))

    def test_a_free_form_id_is_free(self):
        self.assertEqual(sa.multiplier_status("vendor/model:free", _table()),
                         ("free", 0.0))

    def test_a_route_with_its_own_record_is_not_governed(self):
        with mock.patch.object(sa, "is_meta_model_id", return_value=True):
            self.assertEqual(sa.multiplier_status("meta/model", _table()),
                             ("not_governed", None))

    def test_a_missing_entry_is_unpriced(self):
        self.assertEqual(sa.multiplier_status("vendor/absent", _table()),
                         ("unpriced", None))

    def test_a_malformed_entry_is_unpriced(self):
        table = _table(**{"vendor/bad": {"prompt_per_token": "x",
                                         "completion_per_token": 1.0}})
        self.assertEqual(sa.multiplier_status("vendor/bad", table),
                         ("unpriced", None))

    def test_a_zero_baseline_is_unpriced(self):
        table = {sa.BASELINE_MODEL: {"prompt_per_token": 0.0,
                                     "completion_per_token": 2.0},
                 "vendor/m": {"prompt_per_token": 1.0,
                              "completion_per_token": 1.0}}
        self.assertEqual(sa.multiplier_status("vendor/m", table),
                         ("unpriced", None))

    def test_a_priced_model_reports_the_worse_axis_ratio(self):
        table = _table(**{"vendor/m": {"prompt_per_token": 3.0,
                                       "completion_per_token": 2.0}})
        status, mult = sa.multiplier_status("vendor/m", table)
        self.assertEqual(status, "priced")
        self.assertEqual(mult, 3.0)


class RecordFreshnessTests(unittest.TestCase):
    def test_a_record_without_a_capture_date_is_named(self):
        verdict = sa.record_freshness({})
        self.assertFalse(verdict["ok"])
        self.assertIn("no captured_at", verdict["warning"])

    def test_an_unparseable_capture_date_is_named(self):
        verdict = sa.record_freshness({"captured_at": "not-a-date"})
        self.assertFalse(verdict["ok"])
        self.assertIn("not-a-date", verdict["warning"])

    def test_a_non_numeric_age_limit_falls_back_to_the_default(self):
        verdict = sa.record_freshness({"captured_at": "not-a-date",
                                       "max_age_days": "abc"})
        self.assertEqual(verdict["max_age_days"], 14.0)

    def test_a_fresh_zulu_record_is_fresh(self):
        now = datetime.now(timezone.utc)
        verdict = sa.record_freshness(
            {"captured_at": now.isoformat().replace("+00:00", "Z")},
            now=now)
        self.assertTrue(verdict["ok"])
        self.assertTrue(verdict["fresh"])

    def test_an_old_naive_record_is_stale(self):
        old = (datetime.now(timezone.utc) - timedelta(days=90)).replace(
            tzinfo=None)
        verdict = sa.record_freshness({"captured_at": old.isoformat()})
        self.assertFalse(verdict["fresh"])
        self.assertFalse(verdict["ok"])
        self.assertIn("days old", verdict["warning"])


def _record(table, captured_days_ago=0):
    captured = (datetime.now(timezone.utc)
                - timedelta(days=captured_days_ago)).isoformat()
    return {"price_table": table, "captured_at": captured,
            "max_age_days": 14}


def _governor(record, approvals=(), owner_tier=False):
    return SpendGovernor(None, None, price_record=record,
                         spend_approvals=approvals, owner_tier=owner_tier)


class FenceDecisionTests(unittest.TestCase):
    def test_no_record_governs_nothing(self):
        gov = SpendGovernor(None, None)
        self.assertEqual(gov._fence_decision("vendor/m"),
                         (None, None, None))
        self.assertIsNone(gov.price_multiplier("vendor/m"))

    def test_a_free_model_is_admitted_at_zero(self):
        gov = _governor(_record(_table()))
        self.assertEqual(gov._fence_decision("vendor/model:free"),
                         (0.0, None, None))

    def test_a_stale_record_refuses_fail_closed(self):
        gov = _governor(_record(_table(), captured_days_ago=90))
        mult, approver, refusal = gov._fence_decision(sa.BASELINE_MODEL)
        self.assertIsNone(approver)
        self.assertIn("stale", refusal)

    def test_an_unpriced_model_refuses_fail_closed(self):
        gov = _governor(_record(_table()))
        mult, approver, refusal = gov._fence_decision("vendor/absent")
        self.assertIsNone(mult)
        self.assertIn("not priced", refusal)

    def test_a_model_at_the_baseline_is_admitted(self):
        gov = _governor(_record(_table()))
        self.assertEqual(gov._fence_decision(sa.BASELINE_MODEL),
                         (1.0, None, None))

    def test_a_covering_approval_admits_above_the_fence(self):
        table = _table(**{"vendor/m": {"prompt_per_token": 3.0,
                                       "completion_per_token": 2.0}})
        approval = {"model": "vendor/m", "max_multiplier": 4.0,
                    "expires_at": (datetime.now(timezone.utc)
                                   + timedelta(days=1)).isoformat(),
                    "approver": "owner", "receipt_id": "r-1"}
        gov = _governor(_record(table), approvals=[approval])
        mult, approver, refusal = gov._fence_decision("vendor/m")
        self.assertEqual((mult, approver, refusal), (3.0, "owner", None))

    def test_the_owner_tier_admits_above_the_fence(self):
        table = _table(**{"vendor/m": {"prompt_per_token": 3.0,
                                       "completion_per_token": 2.0}})
        gov = _governor(_record(table), owner_tier=True)
        self.assertEqual(gov._fence_decision("vendor/m"),
                         (3.0, "owner_tier", None))

    def test_above_the_owner_line_an_approval_alone_never_covers(self):
        table = _table(**{"vendor/m": {"prompt_per_token": 9.0,
                                       "completion_per_token": 2.0}})
        approval = {"model": "vendor/m", "max_multiplier": 10.0,
                    "expires_at": (datetime.now(timezone.utc)
                                   + timedelta(days=1)).isoformat(),
                    "approver": "owner", "receipt_id": "r-1"}
        gov = _governor(_record(table), approvals=[approval])
        mult, approver, refusal = gov._fence_decision("vendor/m")
        self.assertIsNone(approver)
        self.assertIn("owner", refusal)

    def test_above_the_fence_without_cover_refuses(self):
        table = _table(**{"vendor/m": {"prompt_per_token": 3.0,
                                       "completion_per_token": 2.0}})
        gov = _governor(_record(table))
        mult, approver, refusal = gov._fence_decision("vendor/m")
        self.assertIsNone(approver)
        self.assertIn("no verified approval", refusal)


if __name__ == "__main__":
    unittest.main()
