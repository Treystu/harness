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
        # GD-1 (#1110): the model must be priced in the tiers snapshot
        # for the governed path to dispatch it at all (openai/gpt-4.1
        # is); the provider-reported cost is then booked exactly.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004)])
        gov = self._gov(fake)
        status, resp = chat_routed(fake, "k", "openai/gpt-4.1",
                                   [{"role": "user", "content": "hi"}], 64,
                                   governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(resp["usage"]["cost"], 0.004)
        self.assertAlmostEqual(gov.spent, 0.004)
        self.assertAlmostEqual(gov.cost_by_model()["openai/gpt-4.1"], 0.004)

    def test_estimated_cost_is_booked(self):
        # No provider cost: _ensure_accounted estimates from token counts
        # against the GD-1 pricing of record (#1110: the tiers snapshot,
        # never a live catalog read). openai/gpt-4.1 is priced in the
        # snapshot at $2e-6 prompt / $8e-6 completion per token, so
        # 1000 x $2e-6 + 500 x $8e-6 = $0.006; the estimate is what the
        # governor must accumulate, not $0.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(prompt_tokens=1000,
                                          completion_tokens=500)])
        gov = self._gov(fake)
        status, resp = chat_routed(fake, "k", "openai/gpt-4.1",
                                   [{"role": "user", "content": "hi"}], 64,
                                   governor=gov)
        self.assertEqual(status, 200)
        self.assertTrue(resp["usage"]["cost_estimated"])
        self.assertAlmostEqual(gov.spent, 0.006)

    def test_preflight_refuses_before_dispatch_when_over_ceiling(self):
        # GD-1 (#1110): the model is priced from the tiers snapshot
        # (openai/gpt-4.1, $2e-6 / $8e-6 per token), so the worst-case
        # preflight estimate clears the $1e-6 ceiling and refuses before
        # any dispatch.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004)])
        gov = self._gov(fake, max_cost=0.000001)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "openai/gpt-4.1",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

    def test_paid_byok_response_is_not_booked_by_chat(self):
        # A paid BYOK response's charge is invisible to this key: chat
        # must not book it (the owning layers record_byok themselves),
        # even though the provider reported a cost.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004, is_byok=True)])
        gov = self._gov(fake)
        status, _resp_body = chat_routed(
            fake, "k", "openai/gpt-4.1",
            [{"role": "user", "content": "hi"}], 64, governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(gov.spent, 0.0)

    def test_free_byok_response_still_books(self):
        # The BYOK guard's free exception: a free model's BYOK response
        # has no invisible paid charge to leak, so its reported cost
        # books normally. (The guard asks is_free about the CANONICAL
        # id, so the pin uses openrouter/free, whose canonical prices
        # 0/0 under GD-1; a `:free` variant of an unpriced canonical
        # refuses inside the guard instead -- GD-1 again.)
        fake = FakeTransport(models=[m("openrouter/free", "0", "0")],
                             posts=[_resp(cost=0.004, is_byok=True)])
        gov = self._gov(fake)
        status, _resp_body = chat_routed(
            fake, "k", "openrouter/free",
            [{"role": "user", "content": "hi"}], 64, governor=gov)
        self.assertEqual(status, 200)
        self.assertAlmostEqual(gov.spent, 0.004)

    def test_booking_that_crosses_the_ceiling_lands_as_overrun(self):
        # The preflight worst case fits the ceiling, but the provider's
        # reported cost crosses it: the booking still lands (as an
        # overrun, the governed_completion contract) and the caller is
        # told the exact amount instead of reading a false $0.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004)])
        gov = self._gov(fake, max_cost=0.002)
        with self.assertRaises(HarnessError) as caught:
            chat_routed(fake, "k", "openai/gpt-4.1",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertAlmostEqual(caught.exception.known_cost, 0.004)
        self.assertTrue(caught.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent, 0.004)

    def test_free_model_stays_zero(self):
        # GD-1 (#1110): an explicitly catalogued free alias prices 0/0
        # from its own snapshot entry, not from its suffix.
        fake = FakeTransport(models=[m("google/gemma-4-31b-it:free",
                                       "0", "0")],
                             posts=[_resp(cost=0.0)])
        gov = self._gov(fake)
        status, _resp_body = chat_routed(
            fake, "k", "google/gemma-4-31b-it:free",
            [{"role": "user", "content": "hi"}], 64,
            governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(gov.spent, 0.0)


class VariantPricingIdentityTests(unittest.TestCase):
    """Preflight prices the REQUESTED variant's identity (Codex patrol,
    PR #1098): a `:free` variant is a distinct catalog entry priced 0/0,
    so reserving against its paid canonical sibling refuses free
    requests outright once the paid budget is gone. Under GD-1 (#1110)
    the tiers snapshot is the price table of record: an explicitly
    catalogued `:free` alias uses its own zero entry (never a suffix
    shortcut), a non-free variant suffix on a catalogued canonical
    prices as the canonical id (the snapshot reader's identity rule), a
    variant the snapshot does not price is refused by name before
    dispatch, and the ceiling still refuses a genuinely paid request."""

    CATALOG = None  # built per test: paid sibling + its :free variant

    def _catalog(self):
        return [m("paid/x", "0.000001", "0.000002"),
                m("paid/x:free", "0", "0")]

    def _price_table(self):
        from harness import routing_table
        return {**routing_table.SNAPSHOT_PRICE_TABLE,
                "paid/x:free": {"prompt_per_token": 0.0,
                                "completion_per_token": 0.0,
                                "tier": "T0"}}

    def test_free_variant_admitted_at_zero_budget(self):
        from unittest import mock
        from harness import routing_table
        fake = FakeTransport(models=self._catalog(),
                             posts=[_resp(cost=0.0)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with mock.patch.dict(routing_table.SNAPSHOT_PRICE_TABLE,
                             self._price_table()):
            status, _body = chat_routed(
                fake, "k", "paid/x:free", [{"role": "user", "content": "hi"}],
                64, governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertEqual(gov.spent, 0.0)

    def test_free_variant_admitted_when_budget_exhausted(self):
        from unittest import mock
        from harness import routing_table
        fake = FakeTransport(models=self._catalog(),
                             posts=[_resp(cost=0.0)])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
        gov.record_actual(1.0, "paid/x")  # paid budget fully spent
        with mock.patch.dict(routing_table.SNAPSHOT_PRICE_TABLE,
                             self._price_table()):
            status, _body = chat_routed(
                fake, "k", "paid/x:free", [{"role": "user", "content": "hi"}],
                64, governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 1.0)

    def test_paid_model_still_refused_at_zero_budget(self):
        # The variant fix must not open the ceiling: the canonical paid
        # request itself still reserves at its real price and refuses.
        # GD-1 (#1110): the price is the snapshot's (openai/gpt-4.1 is
        # priced in packs/tiers.snapshot.json), not a live catalog read.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "openai/gpt-4.1",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

    def test_variant_of_catalogued_canonical_prices_as_canonical(self):
        # GD-1 (#1110) identity rule: `:nitro` is a routing suffix with
        # no snapshot entry of its own, and its canonical IS priced in
        # the snapshot, so the variant prices as the canonical model --
        # and the zero ceiling refuses it, before dispatch.
        fake = FakeTransport(models=[m("openai/gpt-4.1",
                                       "0.000002", "0.000008")],
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "k", "openai/gpt-4.1:nitro",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

    def test_uncatalogued_variant_refused_under_gd1(self):
        # GD-1 (#1110) governs, replacing the old live-catalog fallback:
        # a variant whose canonical the snapshot does not price is
        # uncatalogued = unpriceable, so fetch_pricing's refusal is the
        # answer -- the dispatch is refused by name before any post, it
        # does not estimate around the refusal or slip through free.
        # The id is one no fixture registers in the snapshot table (the
        # live catalog below WOULD price it; the table of record does
        # not, and the table is what governs).
        fake = FakeTransport(models=[m("gd1-unpriced/model",
                                       "0.000001", "0.000002")],
                             posts=[_resp(cost=0.004)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError) as caught:
            chat_routed(fake, "k", "gd1-unpriced/model:nitro",
                        [{"role": "user", "content": "hi"}], 64,
                        governor=gov)
        self.assertIn("not priced in packs/tiers.snapshot.json",
                      str(caught.exception))
        self.assertEqual(fake.chat_posts(), [])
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
