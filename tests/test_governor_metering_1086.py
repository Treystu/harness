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


class VariantPricingIdentityTests(unittest.TestCase):
    """Preflight prices the REQUESTED variant's identity (Codex patrol,
    PR #1098): a `:free` variant is a distinct catalog entry priced 0/0,
    so reserving against its paid canonical sibling refuses free
    requests outright once the paid budget is gone. A variant the
    catalog does not carry falls back to the canonical price, and the
    ceiling still refuses a genuinely paid request."""

    CATALOG = None  # built per test: paid sibling + its :free variant

    def _catalog(self):
        return [m("paid/x", "0.000001", "0.000002"),
                m("paid/x:free", "0", "0")]

    def test_free_variant_admitted_at_zero_budget(self):
        fake = FakeTransport(models=self._catalog(),
                             posts=[_resp(cost=0.0)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        status, _body = chat_routed(
            fake, "k", "paid/x:free", [{"role": "user", "content": "hi"}],
            64, governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertEqual(gov.spent, 0.0)

    def test_free_variant_admitted_when_budget_exhausted(self):
        fake = FakeTransport(models=self._catalog(),
                             posts=[_resp(cost=0.0)])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
        gov.record_actual(1.0, "paid/x")  # paid budget fully spent
        status, _body = chat_routed(
            fake, "k", "paid/x:free", [{"role": "user", "content": "hi"}],
            64, governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 1.0)

    def test_paid_model_still_refused_at_zero_budget(self):
        # The variant fix must not open the ceiling: the canonical paid
        # request itself still reserves at its real price and refuses.
        fake = FakeTransport(models=self._catalog(),
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "paid/x",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

    def test_uncatalogued_variant_falls_back_to_canonical_pricing(self):
        # `:nitro` is a routing suffix with no catalog entry of its own:
        # it prices as the canonical model (refused at a zero budget),
        # it does not hard-fail the pricing lookup or slip through free.
        fake = FakeTransport(models=[m("paid/x", "0.000001", "0.000002")],
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "paid/x:nitro",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])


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
