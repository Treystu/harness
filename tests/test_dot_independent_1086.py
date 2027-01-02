# ruff: noqa: E701, E702
"""Synthetic direct booking, concurrency and variant cost regressions."""
import threading
import unittest
from unittest.mock import patch

from harness.chat import chat, chat_routed, governed_completion
from harness.direct_compat import resolve_offer
from harness.errors import HarnessError, ProviderUsageUnknown, ToolCancelled
from harness.routing_table import SNAPSHOT_PRICE_TABLE
from harness.spend import SpendGovernor
from tests._fake import FakeTransport

MODEL = "groq/openai/gpt-oss-120b"
MESSAGES = [{"role": "user", "content": "fixture request"}]
OFFER = resolve_offer(MODEL)
CHARGE = 40 * OFFER.prompt + 900 * OFFER.completion

def response(cost="omit", prompt=40, completion=900):
    usage = {"prompt_tokens": prompt, "completion_tokens": completion,
             "is_byok": False}
    if cost != "omit":
        usage["cost"] = cost
    return {"choices": [{"message": {"content": "fixture-ok"},
                        "finish_reason": "stop"}], "usage": usage}

def direct(caller, fake, gov, **kwargs):
    return caller(fake, "fixture-router-key", MODEL, MESSAGES, 1000,
                  governor=gov, groq_key="fixture-groq-key", **kwargs)

class DirectBookingTests(unittest.TestCase):
    def test_bare_chat_and_routed_cap_second_request(self):
        for caller in (chat, chat_routed):
            with self.subTest(caller=caller.__name__):
                fake = FakeTransport(posts=[response(CHARGE), response(CHARGE)])
                gov = SpendGovernor(fake, "fixture", max_cost=.0008)
                self.assertEqual(direct(caller, fake, gov)[0], 200)
                self.assertAlmostEqual(gov.spent, CHARGE)
                self.assertAlmostEqual(gov.cost_by_model()[MODEL], CHARGE)
                self.assertEqual(gov.outstanding, 0)
                with self.assertRaises(HarnessError):
                    direct(caller, fake, gov)
                self.assertEqual(len(fake.chat_posts()), 1)

    def test_direct_estimated_cost_booked(self):
        fake = FakeTransport(posts=[response()])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        status, body = direct(chat_routed, fake, gov)
        self.assertEqual(status, 200)
        self.assertTrue(body["usage"]["cost_estimated"])
        self.assertAlmostEqual(gov.spent, CHARGE)
        self.assertEqual(gov.outstanding, 0)

    def test_outer_billing_once_and_explicit_optout(self):
        fake = FakeTransport(posts=[response(CHARGE), response(CHARGE)])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        direct(chat_routed, fake, gov, bill_to_governor=False)
        self.assertEqual(gov.spent, 0)
        governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                            groq_key="fixture-groq-key")
        self.assertAlmostEqual(gov.spent, CHARGE)
        self.assertEqual(len(fake.chat_posts()), 2)
        with self.assertRaises(HarnessError):
            governed_completion(fake, "fixture", gov, MODEL, "fixture request",
                                1000, groq_key="fixture-groq-key")
        self.assertEqual(len(fake.chat_posts()), 2)

    def test_provider_overrun_truthfully_booked(self):
        fake = FakeTransport(posts=[response(.001)])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        with self.assertRaises(HarnessError) as cm:
            direct(chat_routed, fake, gov)
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(cm.exception.known_cost, .001)
        self.assertAlmostEqual(gov.spent, .001)
        self.assertEqual(gov.overruns, 1)
        self.assertEqual(gov.outstanding, 0)

    def test_missing_usage_retains_liability(self):
        fake = FakeTransport(posts=[{"choices": [{"message": {"content": "x"}}]}])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        with self.assertRaises(ProviderUsageUnknown) as cm:
            direct(chat_routed, fake, gov)
        self.assertTrue(cm.exception.cost_accounted)
        self.assertGreater(gov.outstanding, 0)
        self.assertGreater(gov.snapshot()["unknown_liability"], 0)
        with self.assertRaises(HarnessError):
            direct(chat_routed, fake, gov)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_inflight_reservation_prevents_parallel_overspend(self):
        entered, release = threading.Event(), threading.Event()
        class BlockingFake(FakeTransport):
            def post(self, *args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("fixture timeout")
                return super().post(*args, **kwargs)
        fake = BlockingFake(posts=[response(CHARGE), response(CHARGE)])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        errors = []
        def worker():
            try:
                direct(chat_routed, fake, gov)
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertGreater(gov.outstanding, 0)
            with self.assertRaises(HarnessError):
                direct(chat_routed, fake, gov)
        finally:
            release.set()
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertFalse(thread.is_alive())
        self.assertAlmostEqual(gov.spent, CHARGE)
        self.assertEqual(gov.outstanding, 0)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_outer_unknown_is_retained_once_and_not_rebooked(self):
        class LostReply(FakeTransport):
            def post(self, url, api_key, payload, timeout=45):
                self.calls.append(("POST", url, payload))
                raise ProviderUsageUnknown("fixture loss", known_cost=.0001)
        for caller in (chat_routed, governed_completion):
            with self.subTest(caller=caller.__name__):
                fake = LostReply()
                gov = SpendGovernor(fake, "fixture", max_cost=.0008)
                with self.assertRaises(ProviderUsageUnknown) as cm:
                    if caller is chat_routed:
                        direct(caller, fake, gov, bill_to_governor=False)
                    else:
                        caller(fake, "fixture", gov, MODEL, "fixture request", 1000,
                               groq_key="fixture-groq-key")
                self.assertTrue(cm.exception.cost_accounted)
                self.assertAlmostEqual(gov.spent, .0001)
                self.assertGreater(cm.exception.reserved_cost, 0)
                self.assertAlmostEqual(gov.outstanding, cm.exception.reserved_cost)
                self.assertAlmostEqual(gov.snapshot()["unknown_liability"], cm.exception.reserved_cost, places=6)
                with self.assertRaises(HarnessError):
                    direct(chat_routed, fake, gov, bill_to_governor=False)
                self.assertEqual(len(fake.chat_posts()), 1)

    def test_outer_timeout_retains_exactly_one_liability(self):
        class LostReply(FakeTransport):
            def post(self, url, api_key, payload, timeout=45):
                self.calls.append(("POST", url, payload))
                raise TimeoutError("fixture timeout")
        fake = LostReply()
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        with self.assertRaises(ProviderUsageUnknown) as cm:
            governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                groq_key="fixture-groq-key")
        self.assertTrue(cm.exception.cost_accounted)
        self.assertEqual(gov.spent, 0)
        self.assertGreater(gov.outstanding, 0)
        self.assertAlmostEqual(gov.outstanding, cm.exception.reserved_cost)
        self.assertAlmostEqual(gov.snapshot()["unknown_liability"], cm.exception.reserved_cost, places=6)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_outer_known_cancellation_books_once(self):
        class Cancelled(FakeTransport):
            def post(self, url, api_key, payload, timeout=45):
                self.calls.append(("POST", url, payload))
                raise ToolCancelled(known_cost=.0001)
        fake = Cancelled()
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        with self.assertRaises(ToolCancelled) as cm:
            governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                groq_key="fixture-groq-key")
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent, .0001)
        self.assertEqual(gov.outstanding, 0)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_actual_governed_wrapper_concurrent_reservation(self):
        entered, release = threading.Event(), threading.Event()
        class Block(FakeTransport):
            def post(self, *a, **kw):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("fixture timeout")
                return super().post(*a, **kw)
        fake = Block(posts=[response(CHARGE), response(CHARGE)])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        errors = []
        def wrapped():
            return governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                       groq_key="fixture-groq-key")
        def worker():
            try: wrapped()
            except Exception as exc: errors.append(exc)
        thread = threading.Thread(target=worker); thread.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertGreater(gov.outstanding, 0)
            with self.assertRaises(HarnessError): wrapped()
        finally:
            release.set(); thread.join(5)
        self.assertEqual(errors, [])
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, CHARGE)
        self.assertEqual(gov.outstanding, 0)

    def test_wrapper_preserves_already_billed_overrun_without_duplicate(self):
        fake = FakeTransport(posts=[response(.001)])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        result = governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                     groq_key="fixture-groq-key", preserve_billed_overrun=True)
        self.assertEqual(result["content"], "fixture-ok")
        self.assertAlmostEqual(result["cost"], .001)
        self.assertIn("budget_overrun", result)
        self.assertAlmostEqual(gov.spent, .001)
        self.assertEqual(gov.overruns, 1)
        self.assertEqual(gov.outstanding, 0)

    def test_wrapper_missing_usage_retains_liability(self):
        fake = FakeTransport(posts=[{"choices":[{"message":{"content":"x"}}]}])
        gov = SpendGovernor(fake,"fixture",max_cost=.0008)
        with self.assertRaises(ProviderUsageUnknown):
            governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                groq_key="fixture-groq-key")
        self.assertGreater(gov.outstanding,0)
        self.assertEqual(len(fake.chat_posts()),1)

    def test_wrapper_byok_refusal_preserves_untracked_spend_semantics(self):
        body = response(CHARGE)
        body["usage"]["is_byok"] = True
        fake = FakeTransport(posts=[body])
        gov = SpendGovernor(fake, "fixture", max_cost=.0008)
        with self.assertRaises(HarnessError):
            governed_completion(fake, "fixture", gov, MODEL, "fixture request", 1000,
                                groq_key="fixture-groq-key")
        self.assertEqual(gov.spent, 0)
        self.assertEqual(gov.outstanding, 0)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_outer_optout_unknown_http_and_raw_transport_are_not_free(self):
        for mode in ("502", "raw"):
            class Problem(FakeTransport):
                def post(self, url, api_key, payload, timeout=45):
                    self.calls.append(("POST",url,payload))
                    if mode == "raw": raise RuntimeError("fixture lost")
                    return 502, {"error":{"message":"fixture unavailable"}}
            fake = Problem()
            gov = SpendGovernor(fake, "fixture", max_cost=.0008)
            with self.assertRaises(ProviderUsageUnknown) as cm:
                direct(chat_routed, fake, gov, bill_to_governor=False)
            self.assertTrue(cm.exception.cost_accounted)
            self.assertGreater(gov.outstanding, 0)
            self.assertEqual(len(fake.chat_posts()), 1)

    def test_requested_free_variant_omitted_cost_is_not_paid_sibling(self):
        variant = "openai/gpt-4.1:free"
        with patch.dict(SNAPSHOT_PRICE_TABLE, {
                variant: {"prompt_per_token": 0., "completion_per_token": 0.,
                          "tier": "T0"}}):
            fake = FakeTransport(posts=[response(prompt=1000, completion=500)])
            gov = SpendGovernor(fake, "fixture", max_cost=0)
            status, body = chat_routed(fake, "fixture", variant, MESSAGES, 64,
                                       governor=gov)
            self.assertEqual(status, 200)
            self.assertEqual(body["usage"]["cost"], 0.)
            self.assertEqual(gov.spent, 0.)
            self.assertEqual(len(fake.chat_posts()), 1)
