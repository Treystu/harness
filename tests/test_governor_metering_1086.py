"""#1086: the chat/chat_routed library path must meter through the governor.

Before the cure, a caller driving chat_routed directly with a governor
attached got check_byok / assert_no_tools / pricing normalization but no
preflight and no booking: governor.spent stayed 0.0 no matter what the
provider billed, so a caller relying on the governor alone for a cap was
uncapped. The cure makes chat the default billing owner (preflight +
record_actual on the priced success path); layers that already own
billing for their entry point (governed_completion, the lanes) opt out
with bill_to_governor=False and must still be counted exactly once.
"""
import unittest

from harness.chat import chat_routed, governed_text
from harness.errors import HarnessError
from harness.spend import SpendGovernor
from tests._fake import FakeTransport, comp, m


def _resp(*, cost="omit", prompt_tokens=0, completion_tokens=0,
          content="ok", is_byok=False):
    usage = {"prompt_tokens": prompt_tokens,
             "completion_tokens": completion_tokens, "is_byok": is_byok}
    if cost != "omit":
        usage["cost"] = cost
    return {"choices": [{"message": {"content": content},
                         "finish_reason": "stop"}],
            "usage": usage}


class DirectPathMeteringTests(unittest.TestCase):
    """A bare chat_routed call (the report-card runner's shape) is metered."""

    def _gov(self, fake, **kw):
        return SpendGovernor(fake, "sk-test", **kw)

    def test_reported_cost_is_booked(self):
        fake = FakeTransport(models=[m("paid/x", "0.000001", "0.000002")],
                             posts=[_resp(cost=0.004)])
        gov = self._gov(fake)
        status, resp = chat_routed(fake, "k", "paid/x",
                                   [{"role": "user", "content": "hi"}], 64,
                                   governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(resp["usage"]["cost"], 0.004)
        self.assertAlmostEqual(gov.spent, 0.004)
        self.assertAlmostEqual(gov.cost_by_model()["paid/x"], 0.004)

    def test_estimated_cost_is_booked(self):
        # No provider cost: _ensure_accounted estimates from token counts
        # (1000 x $1e-6 + 500 x $2e-6 = $0.002); the estimate is what the
        # governor must accumulate, not $0.
        fake = FakeTransport(models=[m("paid/x", "0.000001", "0.000002")],
                             posts=[_resp(prompt_tokens=1000,
                                          completion_tokens=500)])
        gov = self._gov(fake)
        status, resp = chat_routed(fake, "k", "paid/x",
                                   [{"role": "user", "content": "hi"}], 64,
                                   governor=gov)
        self.assertEqual(status, 200)
        self.assertTrue(resp["usage"]["cost_estimated"])
        self.assertAlmostEqual(gov.spent, 0.002)

    def test_preflight_refuses_before_dispatch_when_over_ceiling(self):
        fake = FakeTransport(models=[m("paid/x", "0.000001", "0.000002")],
                             posts=[_resp(cost=0.004)])
        gov = self._gov(fake, max_cost=0.000001)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "paid/x",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

    def test_free_model_stays_zero(self):
        fake = FakeTransport(models=[m("free/x", "0", "0")],
                             posts=[_resp(cost=0.0)])
        gov = self._gov(fake)
        status, _resp_body = chat_routed(
            fake, "k", "free/x", [{"role": "user", "content": "hi"}], 64,
            governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(gov.spent, 0.0)


class NoDoubleBookingTests(unittest.TestCase):
    """Layers that already own billing are counted exactly once."""

    def test_governed_completion_books_exactly_once(self):
        fake = FakeTransport(models=[m("cheap/x")],
                             posts=[comp("hello plan", cost=0.002)])
        gov = SpendGovernor(fake, "sk-test")
        content, cost = governed_text(fake, "k", gov, "cheap/x", "p", 64)
        self.assertEqual(content, "hello plan")
        self.assertEqual(cost, 0.002)
        self.assertAlmostEqual(gov.spent, 0.002)

    def test_opt_out_caller_books_exactly_once(self):
        # The lane shape: opt out of chat-owned billing, then record the
        # returned cost itself (panel/consent/apply all do this).
        fake = FakeTransport(models=[m("paid/x", "0.000001", "0.000002")],
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test")
        status, resp = chat_routed(fake, "k", "paid/x",
                                   [{"role": "user", "content": "hi"}], 64,
                                   governor=gov, bill_to_governor=False)
        self.assertEqual(status, 200)
        self.assertEqual(gov.spent, 0.0)
        gov.record_actual(resp["usage"]["cost"], "paid/x")
        self.assertAlmostEqual(gov.spent, 0.004)


if __name__ == "__main__":
    unittest.main()
