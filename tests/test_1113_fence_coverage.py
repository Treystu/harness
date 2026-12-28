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


class MoreFenceCoverageTests(unittest.TestCase):
    """Second D12 round: the branches the first round's recount named."""

    def test_the_fence_passes_a_not_governed_route_through(self):
        gov = _governor(_record(_table()))
        with mock.patch.object(sa, "is_meta_model_id", return_value=True):
            self.assertEqual(gov._fence_decision("meta/model"),
                             (None, None, None))

    def test_price_multiplier_reads_the_record(self):
        gov = _governor(_record(_table()))
        self.assertEqual(gov.price_multiplier(sa.BASELINE_MODEL), 1.0)

    def test_a_canonical_free_form_is_free(self):
        # The canonical-form branch is defensive: today's canonicalizer
        # strips a trailing :free itself, so this pins the branch with
        # the canonical seam stubbed to a :free-ending form.
        with mock.patch.object(sa, "canonical_model_id",
                               return_value="vendor/model:free"):
            status, mult = sa.multiplier_status("vendor/model:floor",
                                                _table())
        self.assertEqual((status, mult), ("free", 0.0))

    def test_freshness_accepts_a_naive_reference_time(self):
        now = datetime.now(timezone.utc)
        verdict = sa.record_freshness(
            {"captured_at": now.isoformat()},
            now=now.replace(tzinfo=None))
        self.assertTrue(verdict["fresh"])

    def test_parse_expiry_shapes(self):
        self.assertIsNone(sa._parse_expiry(None))
        self.assertIsNone(sa._parse_expiry(42))
        self.assertIsNone(sa._parse_expiry("not-a-date"))
        parsed = sa._parse_expiry("2030-01-01T00:00:00")
        self.assertIsNotNone(parsed)
        self.assertIsNotNone(parsed.tzinfo)

    def test_approval_writing_validates_its_fields(self):
        from harness.errors import HarnessError
        ledger = mock.Mock()
        with self.assertRaises(HarnessError):
            sa.record_spend_approval(ledger, model="  ",
                                     max_multiplier=2.0, approver="owner",
                                     expires_at="2030-01-01T00:00:00Z")
        with self.assertRaises(HarnessError):
            sa.record_spend_approval(ledger, model="vendor/m",
                                     max_multiplier="x", approver="owner",
                                     expires_at="2030-01-01T00:00:00Z")
        with self.assertRaises(HarnessError):
            sa.record_spend_approval(ledger, model="vendor/m",
                                     max_multiplier=0, approver="owner",
                                     expires_at="2030-01-01T00:00:00Z")
        with self.assertRaises(HarnessError):
            sa.record_spend_approval(ledger, model="vendor/m",
                                     max_multiplier=2.0, approver=" ",
                                     expires_at="2030-01-01T00:00:00Z")
        with self.assertRaises(HarnessError):
            sa.record_spend_approval(ledger, model="vendor/m",
                                     max_multiplier=2.0, approver="owner",
                                     expires_at="whenever")


class OperatorApprovalCoverageTests(unittest.TestCase):
    """Third D12 round (build 32969: 307/332): write_operator_approval's
    refusal paths, the approval-row parser's drops, and the loader's
    fail-closed return."""

    def _write(self, **overrides):
        kwargs = dict(model=sa.BASELINE_MODEL, approver="owner",
                      expires_at="2030-01-01T00:00:00Z",
                      price_record=_record(_table()))
        kwargs.update(overrides)
        return sa.write_operator_approval(mock.Mock(), **kwargs)

    def test_writing_an_approval_for_an_unpriced_model_refuses(self):
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            self._write(model="vendor/never-priced")

    def test_writing_an_approval_above_the_owner_line_refuses(self):
        from harness.errors import HarnessError
        table = _table()
        table["vendor/dear"] = (40.0, 40.0)
        with self.assertRaises(HarnessError):
            self._write(model="vendor/dear",
                        price_record=_record(table))

    def test_a_non_numeric_requested_multiplier_refuses(self):
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            self._write(requested_multiplier="lots")

    def test_a_mismatched_requested_multiplier_refuses(self):
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            self._write(requested_multiplier=2.0)

    def test_an_already_expired_approval_refuses(self):
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            self._write(expires_at="2020-01-01T00:00:00Z")

    def test_approval_row_parsing_drops_malformed_rows(self):
        good = {"event": sa.SPEND_APPROVAL_EVENT, "receipt_id": "h",
                "hash": "h", "model": "vendor/m", "approver": "owner",
                "max_multiplier": 2.0,
                "expires_at": "2030-01-01T00:00:00Z"}
        self.assertIsNotNone(sa._parse_approval_row(good))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, event="something_else")))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, receipt_id="other")))
        self.assertIsNone(sa._parse_approval_row(dict(good, model=" ")))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, approver="")))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, max_multiplier=True)))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, max_multiplier=-1)))
        self.assertIsNone(sa._parse_approval_row(
            dict(good, expires_at="whenever")))

    def test_a_ledger_whose_verification_names_no_bad_seq_yields_none(self):
        ledger = mock.Mock()
        ledger.entries.return_value = []
        ledger.verify.return_value = (False, None)
        self.assertEqual(sa.load_spend_approvals(ledger), [])


class CoveringApprovalCoverageTests(unittest.TestCase):
    """Fourth D12 round (build 33015: 313/332 = 94%): the write path's
    expiry-parse refusal and verify-after-write failure, and
    find_covering_approval's skip branches (naive now, bool cap, blank
    approver, blank receipt)."""

    def _write(self, **overrides):
        kwargs = dict(model=sa.BASELINE_MODEL, approver="owner",
                      expires_at="2030-01-01T00:00:00Z",
                      price_record=_record(_table()))
        kwargs.update(overrides)
        return sa.write_operator_approval(mock.Mock(), **kwargs)

    def test_an_unparseable_expiry_refuses_the_write(self):
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            self._write(expires_at="whenever")

    def test_a_write_that_does_not_verify_in_the_chain_is_a_failure(self):
        from harness.errors import HarnessError
        with mock.patch.object(
                sa, "record_spend_approval",
                return_value={"receipt_id": "r-new"}) as _rec, \
                mock.patch.object(sa, "load_spend_approvals",
                                  return_value=[]):
            with self.assertRaises(HarnessError):
                self._write()

    def _good(self, **overrides):
        row = {"model": "vendor/m", "max_multiplier": 2.0,
               "expires_at": "2030-01-01T00:00:00Z",
               "approver": "owner", "receipt_id": "r1"}
        row.update(overrides)
        return row

    def test_a_naive_now_is_read_as_utc(self):
        from datetime import datetime
        found = sa.find_covering_approval(
            [self._good()], "vendor/m", 1.5, now=datetime(2026, 1, 1))
        self.assertIsNotNone(found)

    def test_a_bool_cap_record_is_skipped_for_a_later_good_one(self):
        found = sa.find_covering_approval(
            [self._good(max_multiplier=True), self._good()],
            "vendor/m", 1.5)
        self.assertIsNotNone(found)

    def test_a_blank_approver_record_is_skipped(self):
        found = sa.find_covering_approval(
            [self._good(approver="  "), self._good()], "vendor/m", 1.5)
        self.assertIsNotNone(found)

    def test_a_blank_receipt_record_is_skipped(self):
        found = sa.find_covering_approval(
            [self._good(receipt_id=""), self._good()], "vendor/m", 1.5)
        self.assertIsNotNone(found)


if __name__ == "__main__":
    unittest.main()
