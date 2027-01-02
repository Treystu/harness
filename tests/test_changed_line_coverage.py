"""Focused executions for billing-owner and event-bound error branches.

These cover the changed harness lines introduced by the #1244 billing owner
and the #1245 event-memory bound without weakening any rule. All calls use
hermetic stubs or local fakes; no provider or network is contacted.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import worktree  # noqa: F401
from harness import server as ui
from harness.chat import _RouteBilling, _route_post, _settle_route_exception
from harness.errors import (
    HarnessError,
    ProviderUsageUnknown,
    ToolCancelled,
)
from harness.provider_errors import (
    ProviderClientBlocked,
    ProviderSpendLimitError,
)
from harness.spend import SpendGovernor
from tests._fake import FakeTransport


class StubGov:
    """Minimal non-SpendGovernor double for _RouteBilling branches."""

    def __init__(
        self,
        *,
        pricing=(1.0, 2.0),
        preflight=("ok",),
        reserve_ok=True,
        release_error=False,
        reconcile_error=False,
        record_error=False,
        fetch_error=False,
        remaining_error=False,
        max_cost_error=False,
        max_cost=5.0,
        remaining=1.0,
        reclassify="ok",
        has_reconcile=True,
        has_reclassify=True,
    ):
        self.pricing = pricing
        self.preflight_result = preflight
        self.reserve_ok = reserve_ok
        self.release_error = release_error
        self.reconcile_error = reconcile_error
        self.record_error = record_error
        self.fetch_error = fetch_error
        self.remaining_error = remaining_error
        self.max_cost_error = max_cost_error
        self.max_cost = max_cost
        self.remaining_value = remaining
        self.reclassify = reclassify
        self.released = []
        self.reconciled = []
        self.recorded = []
        self.overruns = []
        self.retained = []
        self.reclassified = []
        if not has_reconcile:
            self.reconcile = None
        if not has_reclassify:
            self.reclassify_unknown = None

    def preflight(self, prompt, calls):
        return self.preflight_result

    def reserve(self, amount, model):
        return ("tok", amount, model)

    def release(self, token):
        if self.release_error:
            raise HarnessError("release failed")
        self.released.append(token)

    def reconcile(self, token, actual, lane=None):
        if self.reconcile_error:
            raise HarnessError("reconcile failed")
        self.reconciled.append((token, actual))

    def record_actual(self, cost, label):
        if self.record_error:
            raise HarnessError("record failed")
        self.recorded.append((cost, label))

    def record_overrun(self, cost, label):
        self.overruns.append((cost, label))

    def fetch_pricing(self, models):
        if self.fetch_error:
            raise HarnessError("pricing unavailable")
        return {model: self.pricing for model in models}

    def retain_unknown(self, amount, label):
        self.retained.append((amount, label))
        return amount

    def reclassify_unknown(self, token):
        if self.reclassify == "raise":
            raise HarnessError("reclassify failed")
        self.reclassified.append(token)
        return token[1]

    def remaining(self):
        if self.remaining_error:
            raise RuntimeError("remaining failed")
        return self.remaining_value


class BadMaxGov(StubGov):
    @property
    def max_cost(self):
        raise RuntimeError("max_cost failed")

    @max_cost.setter
    def max_cost(self, value):
        pass


class NoPreflightGov:
    pass


def owner_for(gov, **kw):
    kw.setdefault("model", "fixture/model")
    kw.setdefault("messages", [{"role": "user", "content": "fixture prompt"}])
    kw.setdefault("max_tokens", 10)
    return _RouteBilling(gov, **kw)


class RouteBillingBeginTests(unittest.TestCase):
    def test_begin_without_callable_preflight_returns_self(self):
        owner = owner_for(NoPreflightGov())
        self.assertIs(owner.begin(), owner)
        self.assertIsNone(owner.token)

    def test_begin_accepts_numeric_and_invalid_tuple_outcomes(self):
        gov = StubGov(preflight=2.5)
        owner = owner_for(gov)
        owner.begin()
        self.assertEqual(owner.worst, 2.5)
        self.assertEqual(owner.token, ("tok", 2.5, "fixture/model"))

        gov = StubGov(preflight=("bad",))
        owner = owner_for(gov)
        owner.begin()
        self.assertIsNone(owner.token)

    def test_real_governor_rejects_invalid_preflight_reservation(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1.0)
        gov.preflight = lambda prompt, calls: ("bad",)
        owner = owner_for(gov)
        with self.assertRaises(HarnessError):
            owner.begin()


class RouteBillingReleaseSettleTests(unittest.TestCase):
    def test_release_falls_back_to_reconcile_and_swallows_failures(self):
        gov = StubGov(release_error=True)
        owner = owner_for(gov)
        owner.token = ("tok", 1.0, "fixture/model")
        owner._release_raw_token(owner.token)
        self.assertEqual(gov.reconciled, [(("tok", 1.0, "fixture/model"), 0.0)])

        gov = StubGov(release_error=True, reconcile_error=True)
        owner = owner_for(gov)
        owner.token = ("tok", 1.0, "fixture/model")
        owner._release_raw_token(owner.token)
        self.assertEqual(gov.reconciled, [])

    def test_settle_without_governor_and_with_invalid_cost(self):
        owner_for(None).settle(1.0)
        gov = StubGov()
        owner = owner_for(gov)
        owner.settle("not-a-number")
        self.assertEqual(gov.recorded, [(0.0, "fixture/model")])

    def test_settle_releases_zero_actual_and_uses_reconcile(self):
        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        token = owner.token
        owner.settle(0.0)
        self.assertEqual(gov.released, [token])

        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        token = owner.token
        owner.settle(0.5)
        self.assertEqual(gov.reconciled, [(token, 0.5)])

    def test_settle_reconcile_failure_books_overrun_and_honors_propagate(self):
        gov = StubGov(preflight=1.0, reconcile_error=True)
        owner = owner_for(gov)
        owner.begin()
        with self.assertRaises(HarnessError) as caught:
            owner.settle(0.5)
        self.assertTrue(caught.exception.cost_accounted)
        self.assertEqual(gov.overruns, [(0.5, "fixture/model")])

        gov = StubGov(preflight=1.0, reconcile_error=True)
        owner = owner_for(gov)
        owner.begin()
        owner.settle(0.5, propagate=False)
        self.assertEqual(gov.overruns, [(0.5, "fixture/model")])

    def test_settle_without_reconcile_uses_release_and_record(self):
        gov = StubGov(preflight=1.0, has_reconcile=False)
        owner = owner_for(gov)
        owner.begin()
        token = owner.token
        owner.settle(0.5)
        self.assertEqual(gov.released, [token])
        self.assertEqual(gov.recorded, [(0.5, "fixture/model")])


class UnknownBoundTests(unittest.TestCase):
    def test_fallback_and_pricing_paths(self):
        gov = StubGov()
        owner = owner_for(gov)
        self.assertEqual(owner._unknown_bound(fallback=2.5), 2.5)

        estimate = owner._unknown_bound(fallback="bad", prompt_text="hello", max_tokens=10)
        self.assertGreater(estimate, 0.0)

        zero_rate = owner_for(StubGov(pricing=(0.0, 0.0)))
        self.assertEqual(zero_rate._unknown_bound(fallback="bad"), 5.0)

        failing = owner_for(StubGov(fetch_error=True, max_cost=4.0, remaining=1.0))
        self.assertEqual(failing._unknown_bound(), 4.0)

        no_remaining = owner_for(StubGov(fetch_error=True, remaining_error=True, max_cost=4.0))
        self.assertEqual(no_remaining._unknown_bound(), 4.0)

        bad_max = owner_for(BadMaxGov(fetch_error=True, remaining_error=True))
        self.assertEqual(bad_max._unknown_bound(), 0.0)


class MarkUnknownTests(unittest.TestCase):
    def test_guard_paths(self):
        self.assertFalse(owner_for(None).mark_unknown(ProviderUsageUnknown("x")))
        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        exc = ProviderUsageUnknown("x")
        exc.cost_accounted = True
        self.assertFalse(owner.mark_unknown(exc))

    def test_known_partial_cost_releases_books_and_retains(self):
        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        token = owner.token
        exc = ProviderUsageUnknown("x", known_cost=0.5)
        self.assertTrue(owner.mark_unknown(exc, prompt_text="hi", max_tokens=5))
        self.assertEqual(gov.released, [token])
        self.assertEqual(gov.recorded, [(0.5, "fixture/model")])
        self.assertEqual(len(gov.retained), 1)
        self.assertTrue(exc.cost_accounted)

    def test_known_partial_cost_record_failure_is_swallowed(self):
        gov = StubGov(preflight=1.0, record_error=True)
        owner = owner_for(gov)
        owner.begin()
        exc = ProviderUsageUnknown("x", known_cost=0.5)
        self.assertTrue(owner.mark_unknown(exc))
        self.assertTrue(exc.cost_accounted)

    def test_zero_reservation_releases_without_retaining(self):
        gov = StubGov(preflight=0.0)
        owner = owner_for(gov)
        owner.begin()
        exc = ProviderUsageUnknown("x")
        self.assertTrue(owner.mark_unknown(exc))
        self.assertEqual(exc.reserved_cost, 0.0)
        self.assertEqual(gov.retained, [])
        self.assertEqual(gov.released, [("tok", 0.0, "fixture/model")])

    def test_reclassify_failure_and_absent_reclassify_release_and_retain(self):
        gov = StubGov(preflight=1.0, reclassify="raise")
        owner = owner_for(gov)
        owner.begin()
        exc = ProviderUsageUnknown("x")
        self.assertTrue(owner.mark_unknown(exc))
        self.assertEqual(len(gov.retained), 1)

        gov = StubGov(preflight=1.0, has_reclassify=False)
        owner = owner_for(gov)
        owner.begin()
        exc = ProviderUsageUnknown("x")
        self.assertTrue(owner.mark_unknown(exc))
        self.assertEqual(len(gov.retained), 1)


class SettleRouteExceptionTests(unittest.TestCase):
    def test_guard_and_inactive_paths(self):
        self.assertFalse(_settle_route_exception(None, ProviderUsageUnknown("x")))
        owner = owner_for(None, bill_to_governor=False)
        self.assertFalse(_settle_route_exception(owner, ToolCancelled()))

    def test_inactive_record_failure_and_pricing_fallback(self):
        gov = StubGov(record_error=True)
        owner = owner_for(gov, bill_to_governor=False)
        exc = ProviderUsageUnknown("x", known_cost=0.5)
        self.assertTrue(_settle_route_exception(owner, exc))
        self.assertEqual(gov.overruns, [(0.5, "fixture/model")])

        gov = StubGov(fetch_error=True, max_cost=3.0, remaining=1.0)
        owner = owner_for(gov, bill_to_governor=False)
        exc = ProviderUsageUnknown("x")
        self.assertTrue(_settle_route_exception(owner, exc))
        self.assertEqual(gov.retained[0][0], 3.0)

    def test_active_accounted_release_and_known_zero_release(self):
        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        exc = ToolCancelled(known_cost=0.5)
        exc.cost_accounted = True
        self.assertTrue(_settle_route_exception(owner, exc))

        owner = owner_for(gov)
        owner.begin()
        self.assertTrue(_settle_route_exception(owner, ToolCancelled()))
        self.assertEqual(len(gov.released), 2)

    def test_active_settle_failure_is_recorded_not_raised(self):
        gov = StubGov(preflight=1.0, reconcile_error=True)
        owner = owner_for(gov)
        owner.begin()
        exc = ToolCancelled(known_cost=0.5)
        self.assertTrue(_settle_route_exception(owner, exc))
        self.assertTrue(exc.cost_accounted)


class RoutePostTests(unittest.TestCase):
    class Transport:
        def __init__(self, exc):
            self.exc = exc

        def post(self, url, key, payload, timeout=45):
            raise self.exc

    def test_unknown_after_prior_cost_adds_known_cost(self):
        exc = ProviderUsageUnknown("lost")
        with self.assertRaises(ProviderUsageUnknown) as caught:
            _route_post(None, self.Transport(exc), "url", "key", {}, prior_cost=1.0)
        self.assertEqual(caught.exception.known_cost, 1.0)

    def test_spend_limit_with_owner_and_prior_cost_books(self):
        gov = StubGov()
        owner = owner_for(gov)
        owner.begin()
        with mock.patch("harness.events.mark_provider_spend_limit"):
            exc = ProviderSpendLimitError("limit", known_cost=0.1)
        with self.assertRaises(ProviderSpendLimitError):
            _route_post(owner, self.Transport(exc), "url", "key", {}, prior_cost=0.2)
        self.assertAlmostEqual(gov.recorded[0][0], 0.3)
        self.assertEqual(gov.recorded[0][1], "fixture/model")

    def test_unexpected_transport_failure_without_owner_propagates(self):
        with self.assertRaises(ValueError):
            _route_post(None, self.Transport(ValueError("boom")), "url", "key", {})


class RouteBranchTests(unittest.TestCase):
    def setUp(self):
        for name, value in [
            ("resolve_meta_key", "fixture-meta"),
            ("resolve_fireworks_key", "fixture-fw"),
            ("reasoning_param_rejected", True),
        ]:
            patcher = mock.patch("harness.chat." + name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def gov(self, model):
        return (
            SpendGovernor(
                FakeTransport(), "fixture", max_cost=10, meta_budget_usd=10, fireworks_budget_usd=10
            ),
            0.001,
        )

    def body(self, cost, **extra):
        usage = {"cost": cost, "prompt_tokens": 51, "completion_tokens": 90}
        usage.update(extra)
        return {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": usage,
        }

    def test_openrouter_error_with_reported_cost_and_free_missing_usage(self):
        from harness.chat import chat

        gov, _ = self.gov("vendor/paid-pro")
        fake = FakeTransport(posts=[(502, {"usage": {"cost": 0.0005}})])
        status, _ = chat(
            fake,
            "or-key",
            "vendor/paid-pro",
            [{"role": "user", "content": "hi"}],
            100,
            governor=gov,
            reasoning_effort="none",
        )
        self.assertEqual(status, 502)
        self.assertAlmostEqual(gov.spent, 0.0005)

        fake = FakeTransport(posts=[{"choices": [{"message": {"content": "ok"}}]}])
        status, _ = chat(
            fake,
            "or-key",
            "vendor/paid-pro",
            [{"role": "user", "content": "hi"}],
            100,
            governor=None,
            reasoning_effort="none",
        )
        self.assertEqual(status, 200)

    def test_unknown_usage_record_overrun_and_cancelled_overrun(self):
        from harness.chat import chat

        class Lost(FakeTransport):
            def __init__(self, exc):
                super().__init__()
                self.exc = exc

            def post(self, url, key, payload, timeout=45):
                raise self.exc

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=10)
        with mock.patch.object(gov, "record_actual", side_effect=HarnessError("cap")):
            with self.assertRaises(ProviderUsageUnknown):
                chat(
                    Lost(ProviderUsageUnknown("lost", known_cost=0.001)),
                    "or-key",
                    "vendor/paid-pro",
                    [{"role": "user", "content": "hi"}],
                    100,
                    governor=gov,
                    bill_to_governor=False,
                    reasoning_effort="none",
                )
        self.assertEqual(gov.overruns, 1)

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=10)
        with mock.patch.object(gov, "record_actual", side_effect=HarnessError("cap")):
            with self.assertRaises(ToolCancelled):
                chat(
                    Lost(ToolCancelled(known_cost=0.001)),
                    "or-key",
                    "vendor/paid-pro",
                    [{"role": "user", "content": "hi"}],
                    100,
                    governor=gov,
                    bill_to_governor=False,
                    reasoning_effort="none",
                )
        self.assertEqual(gov.overruns, 1)

    def test_client_blocked_zero_and_overrun_paths(self):
        from harness.chat import chat

        class Blocked(FakeTransport):
            def __init__(self, zero):
                super().__init__()
                self.zero = zero

            def post(self, url, key, payload, timeout=45):
                known = 0.0 if self.zero else 1000.0
                raise ProviderClientBlocked("blocked", known_cost=known)

        gov, cap = self.gov("vendor/paid-pro")
        with self.assertRaises(ProviderClientBlocked):
            chat(
                Blocked(True),
                "or-key",
                "vendor/paid-pro",
                [{"role": "user", "content": "hi"}],
                100,
                governor=gov,
                reasoning_effort="none",
            )

        gov, cap = self.gov("vendor/paid-pro")
        with mock.patch.object(gov, "record_overrun"):
            with self.assertRaises(ProviderClientBlocked):
                chat(
                    Blocked(False),
                    "or-key",
                    "vendor/paid-pro",
                    [{"role": "user", "content": "hi"}],
                    100,
                    governor=gov,
                    reasoning_effort="none",
                )

    def test_provider_spend_limit_settle_failure_is_swallowed(self):
        from harness.chat import chat

        class Limit(FakeTransport):
            def post(self, url, key, payload, timeout=45):
                raise ProviderSpendLimitError("limit", known_cost=1000.0)

        gov, cap = self.gov("vendor/paid-pro")
        with mock.patch("harness.events.mark_provider_spend_limit"):
            with self.assertRaises(ProviderSpendLimitError):
                chat(
                    Limit(),
                    "or-key",
                    "vendor/paid-pro",
                    [{"role": "user", "content": "hi"}],
                    100,
                    governor=gov,
                    reasoning_effort="none",
                )

    def test_fireworks_byok_and_error_cost_branches(self):
        from harness.chat import chat

        model = "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b"
        gov, cap = self.gov(model)
        fake = FakeTransport(posts=[self.body(cap / 2, is_byok=True)])
        status, _ = chat(
            fake, "fixture", model, [{"role": "user", "content": "hi"}], 100, governor=gov
        )
        self.assertEqual(status, 200)
        self.assertEqual(gov.outstanding, 0)

        gov, cap = self.gov(model)
        fake = FakeTransport(posts=[(502, {"usage": {"cost": cap / 2}})])
        status, _ = chat(
            fake, "fixture", model, [{"role": "user", "content": "hi"}], 100, governor=gov
        )
        self.assertEqual(status, 502)
        self.assertAlmostEqual(gov.spent, cap / 2)

    def test_meta_byok_zero_cost_malformed_and_error_branches(self):
        from harness.chat import chat

        model = "muse-spark-1.3"
        gov, cap = self.gov(model)
        status, _ = chat(
            FakeTransport(posts=[self.body(cap / 2, is_byok=True)]),
            "fixture",
            model,
            [{"role": "user", "content": "hi"}],
            100,
            governor=gov,
        )
        self.assertEqual(status, 200)
        self.assertEqual(gov.outstanding, 0)

        gov, cap = self.gov(model)
        status, _ = chat(
            FakeTransport(posts=[self.body(0.0)]),
            "fixture",
            model,
            [{"role": "user", "content": "hi"}],
            100,
            governor=gov,
        )
        self.assertEqual(status, 200)
        self.assertEqual(gov.outstanding, 0)

        gov, cap = self.gov(model)
        with self.assertRaises(ProviderUsageUnknown):
            chat(
                FakeTransport(posts=["not-a-dict"]),
                "fixture",
                model,
                [{"role": "user", "content": "hi"}],
                100,
                governor=gov,
            )

        gov, cap = self.gov(model)
        status, _ = chat(
            FakeTransport(posts=[(502, {"usage": {"cost": cap / 2}})]),
            "fixture",
            model,
            [{"role": "user", "content": "hi"}],
            100,
            governor=gov,
        )
        self.assertEqual(status, 502)
        self.assertAlmostEqual(gov.spent, cap / 2)

        gov, cap = self.gov(model)
        status, _ = chat(
            FakeTransport(posts=[(502, {"error": {"message": "x"}})]),
            "fixture",
            model,
            [{"role": "user", "content": "hi"}],
            100,
            governor=gov,
        )
        self.assertEqual(status, 502)
        # Ambiguous 502 retains the pre-dispatch reservation as unknown.
        self.assertGreater(gov.outstanding, 0)
        self.assertGreater(gov.snapshot().get("unknown_liability", 0.0), 0.0)


class EventProjectionTests(unittest.TestCase):
    def test_cap_rejects_bad_sequence_and_marks_identity(self):
        self.assertIsNone(ui.cap_event_payload({"seq": 0}))
        self.assertIsNone(ui.cap_event_payload({"seq": True}))

        entry = ui.cap_event_payload({"seq": 1, "task_id": None})
        self.assertIsNotNone(entry)
        self.assertIsNone(entry[1])
        decoded = ui.json.loads(entry[2])
        self.assertIn("task_id", decoded)
        self.assertIsNone(decoded["task_id"])

        entry = ui.cap_event_payload({"seq": 2, "task_id": 123})
        decoded = ui.json.loads(entry[2])
        self.assertTrue(decoded["event_identity_truncated"])

    def test_projection_clips_large_list_and_preview_fields(self):
        entry = ui.cap_event_payload({"seq": 3, "items": list(range(5000))})
        self.assertEqual(entry[0], 3)
        self.assertLessEqual(len(entry[2]), ui.MAX_EVENT_PAYLOAD_BYTES)

        with mock.patch.object(ui, "MAX_EVENT_PAYLOAD_BYTES", 300):
            entry = ui.cap_event_payload(
                {"seq": 4, "task_id": 123, "status": 7, "detail": "ok", "junk": "z" * 5000}
            )
            decoded = ui.json.loads(entry[2])
            self.assertTrue(decoded["event_identity_truncated"])
            self.assertEqual(decoded.get("status"), 7)

        with mock.patch.object(ui, "MAX_EVENT_PAYLOAD_BYTES", 80):
            entry = ui.cap_event_payload({"seq": 5, "task_id": "t" * 200, "content": "y" * 200})
            self.assertEqual(entry[0], 5)
            self.assertTrue(ui.json.loads(entry[2])["event_payload_truncated"])


class EventUiStateTests(unittest.TestCase):
    def test_duplicate_drop_and_dropped_ranges(self):
        state = ui.UiState()
        state._record_dropped_locked(5)
        state._record_dropped_locked(5)
        self.assertEqual(list(state._dropped_ranges), [(5, 5)])

        state = ui.UiState()
        with mock.patch.object(ui, "MAX_EVENT_BUFFER", 1):
            for seq in (1, 2, 3):
                state._on_event({"seq": seq, "type": "fixture"})
        self.assertEqual(state.dropped_ranges(), [{"start": 1, "end": 2}])

    def test_persist_failure_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "not-a-directory"
            blocker.write_text("x", encoding="utf-8")
            state = ui.UiState(history_dir=blocker)
            state._on_event({"seq": 1, "type": "fixture"})
            self.assertEqual(state.last_seq, 1)


class SpendBranchTests(unittest.TestCase):
    def test_learned_blocked_ignores_snapshot_error(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1.0)
        with mock.patch(
            "harness.routing_table.snapshot_price_per_token", side_effect=RuntimeError("missing")
        ):
            self.assertFalse(gov.learned_blocked("vendor/paid-pro"))

    def test_release_and_settle_unknown_token_raise(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1.0)
        with self.assertRaises(HarnessError):
            gov.release(("unknown", 1.0))
        with self.assertRaises(HarnessError):
            gov.settle_billed_reservation(("unknown", 1.0), 0.5)

    def test_settle_billed_zero_preset_and_local_cap_overrun(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=10.0)
        token = gov.reserve(1.0, "vendor/m")
        with (
            mock.patch("harness.config.free_preset_active", return_value=True),
            mock.patch("harness.config.stealth_preset_active", return_value=False),
        ):
            with self.assertRaises(HarnessError) as caught:
                gov.settle_billed_reservation(token, 0.5)
        self.assertTrue(caught.exception.cost_accounted)
        self.assertEqual(gov.overruns, 1)

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=10.0, meta_budget_usd=0.0001)
        token = gov.reserve(0.00005, "muse-spark-1.3")
        with self.assertRaises(HarnessError) as caught:
            gov.settle_billed_reservation(token, 0.5)
        self.assertTrue(caught.exception.cost_accounted)
        self.assertEqual(gov.overruns, 1)

    def test_real_governor_unknown_without_live_token_books_known(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1.0)
        owner = _RouteBilling(
            gov, model="paid/x", messages=[{"role": "user", "content": "hi"}], max_tokens=64
        )
        exc = ProviderUsageUnknown("lost", known_cost=0.01)
        with mock.patch.object(gov, "fetch_pricing", return_value={"paid/x": (1e-6, 2e-6)}):
            self.assertTrue(_settle_route_exception(owner, exc))
        self.assertTrue(exc.cost_accounted)
        self.assertAlmostEqual(gov.spent, 0.01)
        self.assertGreater(gov.snapshot()["unknown_liability"], 0.0)

    def test_route_post_oserror_without_owner_keeps_prior_cost(self):
        class Lost:
            def post(self, url, key, payload, timeout=45):
                raise OSError("connection lost")

        with self.assertRaises(ProviderUsageUnknown) as caught:
            _route_post(None, Lost(), "url", "key", {}, prior_cost=0.01)
        self.assertEqual(caught.exception.known_cost, 0.01)

    def test_route_post_legacy_owner_spend_limit_settles_and_releases(self):
        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        owner.exception_governor = None
        with mock.patch("harness.events.mark_provider_spend_limit"):
            exc = ProviderSpendLimitError("limit", known_cost=0.1)
        with self.assertRaises(ProviderSpendLimitError):
            _route_post(owner, RoutePostTests.Transport(exc), "url", "key", {})
        self.assertTrue(exc.cost_accounted)

        gov = StubGov(preflight=1.0)
        owner = owner_for(gov)
        owner.begin()
        owner.exception_governor = None
        with mock.patch("harness.events.mark_provider_spend_limit"):
            exc = ProviderSpendLimitError("limit", known_cost=0.0)
        with self.assertRaises(ProviderSpendLimitError):
            _route_post(owner, RoutePostTests.Transport(exc), "url", "key", {})
        self.assertEqual(len(gov.released), 1)


class RoundScopeAndRouteSlotTests(unittest.TestCase):
    def test_record_lane_actual_overrun_marks_accounted(self):
        from harness.chat import record_lane_actual

        gov = StubGov(record_error=True)
        exc = HarnessError("cap")
        gov.record_actual = mock.Mock(side_effect=exc)
        gov.record_overrun = mock.Mock()
        with self.assertRaises(HarnessError):
            record_lane_actual(gov, {}, 0.5, "fixture/model")
        gov.record_overrun.assert_called_once_with(0.5, "fixture/model")
        self.assertTrue(exc.cost_accounted)
        self.assertEqual(exc.known_cost, 0.5)

    def test_begin_with_stub_preflight_error_returns_self(self):
        gov = StubGov()
        gov.preflight = mock.Mock(side_effect=RuntimeError("no pricing"))
        owner = owner_for(gov)
        self.assertIs(owner.begin(), owner)

    def test_windows_active_run_generation_success_and_fallback(self):
        import sys
        import types

        state = ui.UiState()

        class FILETIME:
            def __init__(self):
                self.dwHighDateTime = 0
                self.dwLowDateTime = 42

        class K32:
            def __init__(self, ok):
                self.GetCurrentProcess = lambda: 1
                self.GetProcessTimes = lambda *args: ok
                self.GetCurrentProcess.restype = None
                self.GetProcessTimes.argtypes = []
                self.GetProcessTimes.restype = None

        fake = types.ModuleType("ctypes")
        fake.wintypes = types.SimpleNamespace(HANDLE=int, BOOL=int, FILETIME=FILETIME)
        fake.POINTER = lambda t: lambda x: x
        fake.byref = lambda x: x
        fake.WinDLL = lambda *a, **k: K32(True)
        old = sys.modules.get("ctypes")
        sys.modules["ctypes"] = fake
        try:
            with mock.patch.object(ui.osal, "IS_WINDOWS", True):
                self.assertTrue(state._active_run_generation().endswith("-42"))
        finally:
            if old is not None:
                sys.modules["ctypes"] = old
            else:
                sys.modules.pop("ctypes", None)

        fake.WinDLL = mock.Mock(side_effect=OSError("no WinDLL"))
        sys.modules["ctypes"] = fake
        try:
            with mock.patch.object(ui.osal, "IS_WINDOWS", True):
                self.assertEqual(state._active_run_generation(), "")
        finally:
            if old is not None:
                sys.modules["ctypes"] = old
            else:
                sys.modules.pop("ctypes", None)

    def test_scope_snapshot_requires_an_open_scope(self):
        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1.0)
        with self.assertRaises(HarnessError):
            gov.scope_snapshot(None)

    def test_route_reservation_slots_meta_and_rejected_fireworks(self):
        from harness import chat as c

        with mock.patch.object(c, "is_meta_model_id", return_value=True):
            self.assertEqual(c.route_reservation_slots("muse-spark-1.3"), 1)
        with (
            mock.patch.object(c, "is_meta_model_id", return_value=False),
            mock.patch.object(c, "is_direct_compat_id", return_value=False),
            mock.patch.object(c, "is_fireworks_model_path", return_value=True),
            mock.patch.object(c, "reasoning_param_rejected", return_value=True),
        ):
            self.assertEqual(c.route_reservation_slots("accounts/fireworks/models/x"), 1)


if __name__ == "__main__":
    unittest.main()
