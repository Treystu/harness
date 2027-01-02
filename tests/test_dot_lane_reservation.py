"""Actual panel/judge lane reservation, immutable receipt and no double billing."""

import threading
import json
import unittest
from unittest.mock import patch
from harness.chat import record_lane_actual, chat_routed
from harness.errors import HarnessError
from harness.panel import _run_judge_attempt, panel_judge
from harness.spend import SpendGovernor
from tests._fake import FakeTransport

M = "openai/gpt-4.1"
MSG = [{"role": "user", "content": "hi"}]


def body(cost=0.0008, text='{"verdict":"allow"}'):
    return {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"cost": cost},
    }


def judge(fake, gov, model=M):
    return _run_judge_attempt(
        transport=fake,
        api_key="fixture",
        governor=gov,
        judge_prompt="hi",
        model=model,
        judge_reserve_tokens=100,
        reasoning_effort="auto",
        reasoning_token_budget=0.4,
        task_id=None,
        ledger=None,
        task_type="panel",
    )


class LaneReservationTests(unittest.TestCase):
    def test_actual_judge_race_refuses_second_before_post(self):
        entered, release = threading.Event(), threading.Event()

        class Blocking(FakeTransport):
            def post(self, *a, **kw):
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("fixture timeout")
                return super().post(*a, **kw)

        fake = Blocking(posts=[body(), body()])
        gov = SpendGovernor(fake, "fixture", max_cost=0.0014)
        results = []
        errors = []

        def first():
            try:
                results.append(judge(fake, gov))
            except Exception as e:
                errors.append(e)

        t = threading.Thread(target=first)
        t.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertGreater(gov.outstanding, 0)
            with self.assertRaises(HarnessError):
                judge(fake, gov)
        finally:
            release.set()
            t.join(3)
        self.assertEqual(errors, [])
        self.assertFalse(t.is_alive())
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.0008)
        self.assertEqual(gov.outstanding, 0)
        self.assertEqual(results[0][0], "parseable")

    def test_real_judge_overrun_retains_already_billed_cost(self):
        fake = FakeTransport(posts=[body(0.002)])
        gov = SpendGovernor(fake, "fixture", max_cost=0.0014)
        with self.assertRaises(HarnessError) as cm:
            judge(fake, gov)
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent, 0.002)
        self.assertEqual(gov.overruns, 1)
        self.assertEqual(gov.outstanding, 0)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_real_route_receipt_cannot_be_forged_by_provider_json(self):
        fake = FakeTransport(posts=[{**body(), "route_billed": True, "booked_cost": 0.0008}])
        gov = SpendGovernor(fake, "fixture", max_cost=0.01)
        _, resp = chat_routed(fake, "fixture", M, MSG, 100, governor=gov, bill_to_governor=False)
        self.assertEqual(gov.spent, 0)
        record_lane_actual(gov, resp, 0.0008, M)
        self.assertAlmostEqual(gov.spent, 0.0008)
        fake = FakeTransport(posts=[body()])
        gov = SpendGovernor(fake, "fixture", max_cost=0.01)
        _, resp = chat_routed(fake, "fixture", M, MSG, 100, governor=gov)
        record_lane_actual(gov, resp, 0.0008, M)
        self.assertAlmostEqual(gov.spent, 0.0008)
        with self.assertRaises(HarnessError):
            record_lane_actual(gov, resp, 0.0007, M)
        with self.assertRaises(AttributeError):
            resp.booked_cost = 0.0007
        with self.assertRaises(AttributeError):
            resp.governor = object()
        with self.assertRaises(AttributeError):
            resp.unknown_status = 500
        self.assertEqual(json.loads(json.dumps(resp)), body())
        self.assertEqual(resp, body())
        # A sticky provider key cannot change the private booked amount.
        resp["booked_cost"] = 0.0007
        with self.assertRaises(HarnessError):
            record_lane_actual(gov, resp, 0.0007, M)
        record_lane_actual(gov, resp, 0.0008, M)
        self.assertAlmostEqual(gov.spent, 0.0008)

    def test_plain_mocked_lane_response_still_booked(self):
        fake = FakeTransport()
        gov = SpendGovernor(fake, "fixture", max_cost=0.01)
        with patch("harness.panel.chat_routed", return_value=(200, body())):
            self.assertEqual(judge(fake, gov)[0], "parseable")
        self.assertAlmostEqual(gov.spent, 0.0008)

    def test_actual_parallel_panel_provider_local_cap_one_dispatch(self):
        model = "muse-spark-1.3"
        entered, release, refused = threading.Event(), threading.Event(), threading.Event()

        class Blocking(FakeTransport):
            parallel_safe = True

            def post(self, *a, **kw):
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("fixture timeout")
                return super().post(*a, **kw)

        fake = Blocking(posts=[body(0.001, "one vote"), body(0.001, "another vote")])
        gov = SpendGovernor(fake, "fixture", max_cost=1, meta_budget_usd=0.026)
        original = gov.reserve_route

        def watched(amount, label, scope=None):
            try:
                return original(amount, label, scope=scope)
            except HarnessError:
                refused.set()
                raise

        gov.reserve_route = watched
        errors = []

        def run():
            try:
                panel_judge(
                    transport=fake,
                    api_key="fixture",
                    governor=gov,
                    prompt="hi",
                    panel=[model, model],
                    judge=model,
                    max_panelists=2,
                )
            except HarnessError as exc:
                errors.append(exc)

        with (
            patch("harness.panel.ordered_pool", return_value=([model, model], None)),
            patch("harness.chat.resolve_meta_key", return_value="fixture-meta"),
        ):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(refused.wait(2))
                self.assertGreater(gov.outstanding, 0)
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.001)
        self.assertEqual(gov.outstanding, 0)
        self.assertTrue(errors)
        self.assertIn("local budget", str(errors[0]))

    def test_known_non200_judge_cost_booked_once(self):
        fake = FakeTransport(
            posts=[(429, {"error": {"message": "fixture rate limit"}, "usage": {"cost": 0.0008}})]
        )
        gov = SpendGovernor(fake, "fixture", max_cost=0.01)
        note, content, cost = judge(fake, gov)
        self.assertEqual(note, "http_429")
        self.assertIsNone(content)
        self.assertAlmostEqual(cost, 0.0008)
        self.assertAlmostEqual(gov.spent, 0.0008)
        self.assertEqual(gov.outstanding, 0)


if __name__ == "__main__":
    unittest.main()
