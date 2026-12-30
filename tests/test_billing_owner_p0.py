"""P0 billing-owner regressions for #1086, #1101 and #1119.

Hermetic only: FakeTransport feeds canned provider bodies and no provider
key or network is used. The three Dot reproductions come first; the other
cases pin retry, in-flight concurrency, cancellation and no double booking.
"""
import threading
import unittest
from unittest import mock

from harness import routing_table
from harness.chat import chat_routed, governed_completion
from harness.errors import HarnessError, ToolCancelled
from harness.spend import SpendGovernor
from tests._fake import FakeTransport


def _resp(*, cost="omit", prompt_tokens=0, completion_tokens=0,
          content="ok", is_byok=False):
    usage = {"prompt_tokens": prompt_tokens,
             "completion_tokens": completion_tokens, "is_byok": is_byok}
    if cost != "omit":
        usage["cost"] = cost
    return {"choices": [{"message": {"content": content},
                         "finish_reason": "stop"}],
            "usage": usage}


MESSAGES = [{"role": "user", "content": "hi"}]
GROQ_MODEL = "groq/openai/gpt-5.4-mini"  # replaced below with the real id
GROQ_MODEL = "groq/openai/gpt-oss-120b"


class BillingOwnerDotReproductions(unittest.TestCase):
    def test_1086_direct_groq_reserves_and_refuses_second_call(self):
        fake = FakeTransport(posts=[
            _resp(cost=0.000546, prompt_tokens=40, completion_tokens=900),
            _resp(cost=0.000546, prompt_tokens=40, completion_tokens=900),
        ])
        gov = SpendGovernor(fake, "sk-test", max_cost=0.0008)

        status, _body = chat_routed(
            fake, "or-key", GROQ_MODEL, MESSAGES, 900,
            governor=gov, groq_key="groq-key")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(gov.spent, 0.000546)
        self.assertAlmostEqual(gov.remaining(), 0.000254, places=6)

        with self.assertRaises(HarnessError):
            chat_routed(fake, "or-key", GROQ_MODEL, MESSAGES, 900,
                        governor=gov, groq_key="groq-key")
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.000546)
        self.assertAlmostEqual(gov.remaining(), 0.000254, places=6)

    def test_1101_explicit_zero_free_alias_uses_exact_identity_for_fallback(self):
        zero = {"prompt_per_token": 0.0, "completion_per_token": 0.0,
                "tier": "T0"}
        fake = FakeTransport(posts=[_resp(
            prompt_tokens=1000, completion_tokens=500)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0.01)
        with mock.patch.dict(routing_table.SNAPSHOT_PRICE_TABLE,
                             {"openai/gpt-4.1:free": zero}):
            status, body = chat_routed(
                fake, "or-key", "openai/gpt-4.1:free", MESSAGES, 64,
                governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(body["usage"]["cost"], 0.0)
        self.assertNotIn("cost_estimated", body["usage"])
        self.assertEqual(gov.spent, 0.0)
        self.assertEqual(gov.outstanding, 0.0)

    def test_1119_unknown_and_nonzero_free_ids_refuse_before_post_at_zero_cap(self):
        # Unknown :free suffix: no explicit catalog identity -> no 0/0.
        self.assertIsNone(
            routing_table.snapshot_price_per_token("synthetic/unlisted-987654:free"))
        fake = FakeTransport(posts=[_resp(cost=0.001)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0)
        with self.assertRaises(HarnessError):
            chat_routed(fake, "or-key", "synthetic/unlisted-987654:free",
                        MESSAGES, 64, governor=gov)
        self.assertEqual(fake.chat_posts(), [])
        self.assertEqual(gov.spent, 0.0)

        # Explicit catalog entry with a nonzero rate is not free because of
        # its :free suffix; the zero ceiling must refuse before the POST.
        paid = {"prompt_per_token": 1e-6, "completion_per_token": 2e-6,
                "tier": "T1"}
        with mock.patch.dict(routing_table.SNAPSHOT_PRICE_TABLE,
                             {"synthetic/paid-free:free": paid}):
            self.assertEqual(
                routing_table.snapshot_price_per_token(
                    "synthetic/paid-free:free"), (1e-6, 2e-6))
            fake2 = FakeTransport(posts=[_resp(cost=0.001)])
            gov2 = SpendGovernor(fake2, "sk-test", max_cost=0)
            with self.assertRaises(HarnessError):
                chat_routed(fake2, "or-key", "synthetic/paid-free:free",
                            MESSAGES, 64, governor=gov2)
        self.assertEqual(fake2.chat_posts(), [])
        self.assertEqual(gov2.spent, 0.0)


class BillingOwnerRegressions(unittest.TestCase):
    def test_retry_books_merged_actual_once_and_releases_reservation(self):
        rates = {"prompt_per_token": 1e-6, "completion_per_token": 2e-6,
                 "tier": "T1"}
        first = {"error": {"message": "unsupported parameter: reasoning"},
                 "usage": {"cost": 0.0001}}
        final = _resp(cost=0.0001, prompt_tokens=51, completion_tokens=64)
        with mock.patch.dict(routing_table.SNAPSHOT_PRICE_TABLE,
                             {"retry/x": rates}), \
                mock.patch("harness.chat._effort_to_send", return_value="low"), \
                mock.patch("harness.chat.reasoning_param_rejected",
                           return_value=False), \
                mock.patch("harness.chat.note_reasoning_param_rejection"):
            fake = FakeTransport(posts=[(400, first), (200, final)])
            gov = SpendGovernor(fake, "sk-test", max_cost=0.01)
            status, body = chat_routed(
                fake, "or-key", "retry/x", MESSAGES, 64,
                reasoning_effort="low", governor=gov)
        self.assertEqual(status, 200)
        self.assertEqual(len(fake.chat_posts()), 2)
        self.assertAlmostEqual(body["usage"]["cost"], 0.0002)
        self.assertAlmostEqual(gov.spent, 0.0002)
        self.assertEqual(gov.outstanding, 0.0)
        self.assertAlmostEqual(gov.cost_by_model()["retry/x"], 0.0002)

    def test_inflight_direct_call_blocks_concurrent_over_cap_call(self):
        class BlockingTransport(FakeTransport):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.first = True
                self.started = threading.Event()
                self.release = threading.Event()

            def post(self, *args, **kwargs):
                if self.first:
                    self.first = False
                    self.started.set()
                    self.release.wait(5)
                return super().post(*args, **kwargs)

        fake = BlockingTransport(posts=[
            _resp(cost=0.000546, prompt_tokens=40, completion_tokens=900)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0.0008)
        result = {}

        def first_call():
            try:
                result["first"] = chat_routed(
                    fake, "or-key", GROQ_MODEL, MESSAGES, 900,
                    governor=gov, groq_key="groq-key")
            except BaseException as exc:  # pragma: no cover - diagnostic
                result["first_error"] = exc

        thread = threading.Thread(target=first_call)
        thread.start()
        try:
            self.assertTrue(fake.started.wait(5))
            with self.assertRaises(HarnessError):
                chat_routed(fake, "or-key", GROQ_MODEL, MESSAGES, 900,
                            governor=gov, groq_key="groq-key")
        finally:
            fake.release.set()
            thread.join(5)
        self.assertNotIn("first_error", result)
        self.assertEqual(result["first"][0], 200)
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.000546)
        self.assertEqual(gov.outstanding, 0.0)

    def test_cancelled_direct_call_books_known_cost_once_and_releases(self):
        class CancelTransport(FakeTransport):
            def post(self, *args, **kwargs):
                raise ToolCancelled(known_cost=0.0003)

        fake = CancelTransport()
        gov = SpendGovernor(fake, "sk-test", max_cost=0.01)
        with self.assertRaises(ToolCancelled) as cancelled:
            chat_routed(fake, "or-key", GROQ_MODEL, MESSAGES, 900,
                        governor=gov, groq_key="groq-key")
        self.assertTrue(cancelled.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent, 0.0003)
        self.assertEqual(gov.outstanding, 0.0)
        self.assertAlmostEqual(gov.cost_by_model()[GROQ_MODEL], 0.0003)

    def test_direct_opt_out_does_not_book_and_caller_books_once(self):
        fake = FakeTransport(posts=[
            _resp(cost=0.000546, prompt_tokens=40, completion_tokens=900)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0.01)
        status, body = chat_routed(
            fake, "or-key", GROQ_MODEL, MESSAGES, 900,
            governor=gov, bill_to_governor=False, groq_key="groq-key")
        self.assertEqual(status, 200)
        self.assertEqual(gov.spent, 0.0)
        self.assertEqual(gov.outstanding, 0.0)
        gov.record_actual(body["usage"]["cost"], GROQ_MODEL)
        self.assertAlmostEqual(gov.spent, 0.000546)

    def test_governed_completion_direct_books_once(self):
        fake = FakeTransport(posts=[
            _resp(cost=0.000546, prompt_tokens=40, completion_tokens=900)])
        gov = SpendGovernor(fake, "sk-test", max_cost=0.01)
        completion = governed_completion(
            fake, "or-key", gov, GROQ_MODEL, "hi", 900,
            groq_key="groq-key")
        self.assertEqual(completion["content"], "ok")
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.spent, 0.000546)
        self.assertEqual(gov.outstanding, 0.0)


if __name__ == "__main__":
    unittest.main()
