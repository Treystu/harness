"""Actual chat/judge transport and bounded ambiguity fallback, hermetic only."""

import unittest
from unittest.mock import patch
from harness._http import HttpTransport, authoritative_usage_cost
from harness.chat import (
    chat_routed,
    governed_completion,
    record_lane_actual,
    route_unknown_evidence,
)
from harness.errors import HarnessError, ProviderUsageUnknown
from harness.panel import _run_judge_attempt, panel_judge
from harness.spend import SpendGovernor
from tests._fake import FakeTransport, m, comp
from tests.test_http import _http_error, _ok

MODELS = (
    "openai/gpt-4.1",
    "muse-spark-1.3",
    "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b",
)
MSG = [{"role": "user", "content": "hi"}]
TOKENS = 100


def body(cost=0.0008, text='{"verdict":"allow"}'):
    return {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"cost": cost},
    }


class AmbiguousHttpTests(unittest.TestCase):
    def setUp(self):
        for name, value in [
            ("resolve_meta_key", "fixture-meta"),
            ("resolve_fireworks_key", "fixture-fw"),
            ("reasoning_param_rejected", True),
        ]:
            p = patch("harness.chat." + name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def gov(self, fake, model, cap_multiplier=1.5):
        baseline = SpendGovernor(
            fake, "fixture", max_cost=10, meta_budget_usd=10, fireworks_budget_usd=10
        )
        worst, _ = baseline.preflight("hi", [("fixture", model, TOKENS, 0)])
        return SpendGovernor(
            fake,
            "fixture",
            max_cost=worst * cap_multiplier,
            meta_budget_usd=10,
            fireworks_budget_usd=10,
        ), worst

    def route(self, fake, gov, model, **kw):
        return chat_routed(fake, "fixture", model, MSG, TOKENS, governor=gov, **kw)

    def judge(self, fake, gov, model):
        return _run_judge_attempt(
            transport=fake,
            api_key="fixture",
            governor=gov,
            judge_prompt="hi",
            model=model,
            judge_reserve_tokens=TOKENS,
            reasoning_effort="auto",
            reasoning_token_budget=0.4,
            task_id=None,
            ledger=None,
            task_type="panel",
        )

    def test_actual_judge_ambiguous_500_502_408_refuses_second_before_post(self):
        for model in MODELS:
            for status in (408, 500, 502):
                with self.subTest(model=model, status=status):
                    fake = FakeTransport(
                        posts=[(status, {"error": {"message": "fixture lost"}})] * 2
                    )
                    gov, worst = self.gov(fake, model)
                    self.assertEqual(self.judge(fake, gov, model)[0], f"http_{status}")
                    self.assertEqual(gov.spent, 0)
                    self.assertAlmostEqual(gov.outstanding, worst)
                    self.assertGreater(gov.snapshot()["unknown_liability"], 0)
                    with self.assertRaises(HarnessError):
                        self.judge(fake, gov, model)
                    self.assertEqual(len(fake.chat_posts()), 1)

    def test_full_explicit_zero_and_positive_cost_distinguished(self):
        for model in MODELS:
            for fraction in (0, 0.25):
                with self.subTest(model=model, fraction=fraction):
                    fake = FakeTransport()
                    gov, worst = self.gov(fake, model)
                    fake.posts = [
                        (
                            502,
                            {"error": {"message": "fixture"}, "usage": {"cost": worst * fraction}},
                        )
                    ]
                    _, resp = self.route(fake, gov, model)
                    self.assertFalse(route_unknown_evidence(resp, gov))
                    self.assertEqual(gov.outstanding, 0)
                    self.assertAlmostEqual(gov.spent, worst * fraction)

    def test_partial_retry_cost_retained_and_not_double_booked(self):
        for model in MODELS:
            with self.subTest(model=model):
                fake = FakeTransport()
                gov, worst = self.gov(fake, model, 3)
                known = worst / 10
                fake.posts = [
                    (502, {"error": {"message": "fixture"}, "usage": {"retry_cost": known}})
                ]
                status, resp = self.route(fake, gov, model)
                self.assertEqual(status, 502)
                e = route_unknown_evidence(resp, gov)
                self.assertTrue(e["usage_unknown"])
                self.assertAlmostEqual(e["reserved_cost"], worst)
                self.assertAlmostEqual(e["known_cost"], known)
                record_lane_actual(gov, resp, known, model)
                self.assertAlmostEqual(gov.spent, known)
                self.assertAlmostEqual(gov.outstanding, worst)

    def test_legacy_optout_raises_accounted_unknown_not_normal_response(self):
        for model in MODELS:
            with self.subTest(model=model):
                fake = FakeTransport(posts=[(408, {"error": {"message": "fixture"}})])
                gov, worst = self.gov(fake, model)
                with self.assertRaises(ProviderUsageUnknown) as cm:
                    self.route(fake, gov, model, bill_to_governor=False)
                self.assertTrue(cm.exception.cost_accounted)
                self.assertAlmostEqual(gov.outstanding, worst)

    def test_actual_wrapper_raises_accounted_unknown(self):
        fake = FakeTransport(posts=[(502, {"error": {"message": "fixture"}})])
        gov, worst = self.gov(fake, MODELS[0])
        with self.assertRaises(ProviderUsageUnknown) as cm:
            governed_completion(fake, "fixture", gov, MODELS[0], "hi", TOKENS)
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(cm.exception.reserved_cost, worst)
        self.assertAlmostEqual(gov.outstanding, worst)

    def test_actual_http_transport_does_not_blindly_retransmit(self):
        for model in MODELS:
            for status in (500, 502, 408):
                with self.subTest(model=model, status=status):
                    transport = HttpTransport()
                    gov, worst = self.gov(transport, model)
                    with (
                        patch(
                            "urllib.request.urlopen",
                            side_effect=[
                                _http_error(status, {"error": {"message": "fixture"}}),
                                _ok(body()),
                            ],
                        ) as wire,
                        patch("time.sleep"),
                    ):
                        self.assertEqual(self.judge(transport, gov, model)[0], f"http_{status}")
                    self.assertEqual(wire.call_count, 1)
                    self.assertAlmostEqual(gov.outstanding, worst)

    def test_actual_http_transport_explicit_zero_can_retry(self):
        model = MODELS[0]
        transport = HttpTransport()
        gov, worst = self.gov(transport, model)
        with (
            patch(
                "urllib.request.urlopen",
                side_effect=[_http_error(502, {"usage": {"cost": 0.0}}), _ok(body(worst / 2))],
            ) as wire,
            patch("time.sleep"),
        ):
            self.assertEqual(self.judge(transport, gov, model)[0], "parseable")
        self.assertEqual(wire.call_count, 2)
        self.assertEqual(gov.outstanding, 0)
        self.assertAlmostEqual(gov.spent, worst / 2)

    def test_actual_http_transport_billed_transient_returns_before_retry(self):
        model = MODELS[0]
        transport = HttpTransport()
        gov, worst = self.gov(transport, model)
        with (
            patch(
                "urllib.request.urlopen",
                side_effect=[_http_error(429, {"usage": {"cost": worst / 2}}), _ok(body())],
            ) as wire,
            patch("time.sleep"),
        ):
            self.assertEqual(self.judge(transport, gov, model)[0], "http_429")
        self.assertEqual(wire.call_count, 1)
        self.assertEqual(gov.outstanding, 0)
        self.assertAlmostEqual(gov.spent, worst / 2)

    def test_invalid_or_partial_totals_are_not_authoritative(self):
        for usage in (
            {"cost": False},
            {"cost": None},
            {"cost": "0"},
            {"cost": float("nan")},
            {"retry_cost": 0.0001},
            {"cost": 0, "retry_cost": 0.0001},
            {"cost": 10**1000},
        ):
            self.assertIsNone(authoritative_usage_cost({"usage": usage}))
        self.assertEqual(
            authoritative_usage_cost({"usage": {"cost": 0.001, "retry_cost": 0.0001}}), 0.001
        )

    def test_uncertain_reasoning_error_does_not_trigger_unreserved_retry(self):
        for model in (MODELS[0], MODELS[2]):
            with self.subTest(model=model):
                fake = FakeTransport(
                    posts=[
                        (502, {"error": {"message": "unsupported parameter: reasoning"}}),
                        body(),
                    ]
                )
                gov, worst = self.gov(fake, model, 4)
                with (
                    patch("harness.chat.reasoning_param_rejected", return_value=False),
                    patch("harness.chat._effort_to_send", return_value="low"),
                ):
                    status, resp = self.route(fake, gov, model)
                self.assertEqual(status, 502)
                self.assertTrue(route_unknown_evidence(resp, gov))
                self.assertEqual(len(fake.chat_posts()), 1)

    def test_panel_bounded_alternate_observes_retained_unknown_before_dispatch(self):
        from tests._fake import P1, P2, JUDGE

        observed = []

        class Observe(FakeTransport):
            def post(self, *args, **kw):
                observed.append(gov.snapshot().get("unknown_liability", 0))
                return super().post(*args, **kw)

        fake = Observe(
            models=[m(P1), m(P2), m(JUDGE)],
            posts=[
                (502, {"error": {"message": "fixture server error"}}),
                comp("alternate vote"),
                comp("verdict"),
            ],
        )
        gov = SpendGovernor(fake, "fixture", max_cost=0.05)
        with patch("harness.panel.ordered_pool", return_value=([P1, P2], None)):
            result = panel_judge(
                transport=fake,
                api_key="fixture",
                governor=gov,
                prompt="hi",
                panel=[P1, P2],
                judge=JUDGE,
                max_panelists=1,
            )
        self.assertEqual(len(fake.chat_posts()), 3)
        self.assertEqual(observed[0], 0)
        self.assertGreater(observed[1], 0)
        self.assertGreater(observed[2], 0)
        self.assertGreater(gov.outstanding, 0)
        self.assertEqual(result["panel_results"][0]["model"], P2)
        self.assertTrue(result["panel_failures"][0]["usage_unknown"])
        self.assertGreater(result["panel_failures"][0]["reserved_cost"], 0)

    def test_direct_partial_unknown_and_authoritative_zero(self):
        model = "groq/openai/gpt-oss-120b"
        fake = FakeTransport()
        gov, worst = self.gov(fake, model, 3)
        known = worst / 10
        fake.posts = [(502, {"usage": {"retry_cost": known}})]
        with self.assertRaises(ProviderUsageUnknown) as cm:
            chat_routed(fake, "fixture", model, MSG, TOKENS, governor=gov, groq_key="fixture")
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent, known)
        self.assertAlmostEqual(gov.outstanding, worst)
        fake = FakeTransport(posts=[(502, {"usage": {"cost": 0.0}})])
        gov, worst = self.gov(fake, model)
        status, resp = chat_routed(
            fake, "fixture", model, MSG, TOKENS, governor=gov, groq_key="fixture"
        )
        self.assertEqual(status, 502)
        self.assertEqual(gov.outstanding, 0)

    def test_real_preflight_pricing_failure_never_dispatches(self):
        fake = FakeTransport(posts=[body()])
        gov = SpendGovernor(fake, "fixture", max_cost=0.01)
        with patch.object(gov, "fetch_pricing", side_effect=RuntimeError("fixture pricing failed")):
            with self.assertRaisesRegex(HarnessError, "preflight failed before dispatch"):
                self.route(fake, gov, MODELS[0])
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.outstanding, 0)


if __name__ == "__main__":
    unittest.main()
