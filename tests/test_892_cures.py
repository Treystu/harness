"""PR #892 stacked-cure tests (cure round on top of the fold-in).

One section per finding, in the round's execution order. Every test is
hermetic: stub transports, stub governors, planted FAKE credential
values only, no network.
"""
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from harness import chat, direct_compat
from harness.errors import HarnessError
from harness.fireworks import cost_estimate as fireworks_cost_estimate
from harness.fireworks import resolve_offer as fireworks_resolve_offer

GROQ_MODEL = "groq/openai/gpt-oss-20b"
FIREWORKS_MODEL = "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b"


class _Transport:
    """Returns one canned (status, resp) per post; records calls."""

    def __init__(self, status, resp):
        self.status = status
        self.resp = resp
        self.calls = []

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append((url, api_key, payload))
        return self.status, self.resp

    def get(self, url, api_key, timeout=15):
        raise AssertionError("892 cure tests must not GET")


class _StubGovernor:
    """Only the governor surface the direct/fireworks lanes touch."""

    def __init__(self, remaining=1.0):
        self._remaining = remaining

    def check_byok(self, model_id):
        return None

    def assert_no_tools(self, payload, label):
        return None

    def assert_fireworks_budget(self, worst, model):
        return None

    def remaining(self):
        return self._remaining


def _resp(usage, content="ok"):
    return {"choices": [{"message": {"content": content},
                         "finish_reason": "stop"}],
            "usage": dict(usage)}


# ---------------------------------------------------------------------------
# F-892-24: a present-but-null usage.cost is UNKNOWN, never free.
# ---------------------------------------------------------------------------

class NullCostDirectLaneTests(unittest.TestCase):
    """_chat_direct normalizes a present-but-unusable cost like a
    missing one (the Meta lane's #449 rule), instead of passing it
    through to be read as a $0 call."""

    def _call(self, usage):
        resp = _resp(usage)
        transport = _Transport(200, resp)
        status, out = chat._chat_direct(
            transport, "key", GROQ_MODEL,
            [{"role": "user", "content": "hi"}], 100,
            governor=_StubGovernor())
        self.assertEqual(status, 200)
        return out["usage"]

    def test_null_cost_with_counts_is_estimated(self):
        usage = self._call({"cost": None, "prompt_tokens": 100,
                            "completion_tokens": 50})
        offer = direct_compat.resolve_offer(GROQ_MODEL)
        self.assertEqual(usage["cost"],
                         direct_compat.cost_estimate(offer, 100, 50))
        self.assertTrue(usage["cost_estimated"])

    def test_null_cost_without_counts_is_refused(self):
        with self.assertRaises(HarnessError):
            self._call({"cost": None})

    def test_negative_cost_without_counts_is_refused(self):
        with self.assertRaises(HarnessError):
            self._call({"cost": -1.0})

    def test_absent_cost_with_counts_is_estimated(self):
        # The lanes own the absent case (extract_content_and_cost maps
        # it to a 0.0 default downstream, so the runner cannot see it):
        # absent + counts estimates, absent + no counts refuses.
        usage = self._call({"prompt_tokens": 100,
                            "completion_tokens": 50})
        offer = direct_compat.resolve_offer(GROQ_MODEL)
        self.assertEqual(usage["cost"],
                         direct_compat.cost_estimate(offer, 100, 50))

    def test_absent_cost_without_counts_is_refused(self):
        with self.assertRaises(HarnessError):
            self._call({})

    def test_real_zero_stays_zero(self):
        usage = self._call({"cost": 0.0})
        self.assertEqual(usage["cost"], 0.0)
        self.assertNotIn("cost_estimated", usage)

    def test_priced_cost_is_untouched(self):
        usage = self._call({"cost": 0.25})
        self.assertEqual(usage["cost"], 0.25)
        self.assertNotIn("cost_estimated", usage)


class NullCostFireworksLaneTests(unittest.TestCase):
    """The Fireworks lane had the identical present-but-null hole."""

    def _call(self, usage):
        resp = _resp(usage)
        transport = _Transport(200, resp)
        with mock.patch.object(chat, "reasoning_param_rejected",
                               return_value=True):
            status, out = chat._chat_fireworks(
                transport, "key", FIREWORKS_MODEL,
                [{"role": "user", "content": "hi"}], 100,
                governor=_StubGovernor())
        self.assertEqual(status, 200)
        return out["usage"]

    def test_null_cost_with_counts_is_estimated(self):
        usage = self._call({"cost": None, "prompt_tokens": 100,
                            "completion_tokens": 50})
        offer = fireworks_resolve_offer(FIREWORKS_MODEL)
        self.assertEqual(usage["cost"],
                         fireworks_cost_estimate(offer, 100, 50))
        self.assertTrue(usage["cost_estimated"])

    def test_null_cost_without_counts_is_refused(self):
        with self.assertRaises(HarnessError):
            self._call({"cost": None})


def _load_runner():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "scripts", "run_free_baseline.py")
    spec = importlib.util.spec_from_file_location(
        "run_free_baseline_892", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _RunnerGovernor:
    def __init__(self, transport, api_key, max_cost=None):
        self.spent = 0.0
        self.booked = []

    def record_actual(self, cost, model):
        self.booked.append(cost)
        self.spent += cost

    def record_overrun(self, cost, model):
        self.booked.append(cost)
        self.spent += cost


class NullCostRunnerTests(unittest.TestCase):
    """The baseline runner refuses an unpriced 200 instead of counting
    it toward the run's $0 claim; a real 0.0 still reads free and a
    priced cost still books (and stops the run, as before)."""

    def _run_main(self, usage, governors=None):
        mod = _load_runner()
        if governors is None:
            governors = []

        def make_governor(transport, api_key, max_cost=None):
            gov = _RunnerGovernor(transport, api_key, max_cost)
            governors.append(gov)
            return gov

        def fake_run_baseline(complete, model, max_tokens=400):
            complete(model, "prompt", max_tokens)
            return {"accuracy": 1.0, "admitted_activities": [],
                    "activities": {}, "operational": {"errors": 0}}

        resp = _resp(usage)
        with mock.patch.object(mod, "load_settings",
                               return_value=SimpleNamespace(max_cost=0.0)), \
                mock.patch.object(mod, "resolve_api_key",
                                  return_value="key"), \
                mock.patch.object(mod, "HttpTransport", object), \
                mock.patch.object(mod, "SpendGovernor", make_governor), \
                mock.patch.object(
                    mod, "chat_routed",
                    return_value=(200, resp)), \
                mock.patch.object(mod, "run_baseline", fake_run_baseline), \
                mock.patch.object(sys, "argv",
                                  ["run_free_baseline.py", "some/model"]):
            result = mod.main()
        return result, governors[0]

    def test_null_cost_stops_the_run(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run_main({"cost": None})
        self.assertIn("usage cost unknown", str(ctx.exception))

    def test_string_cost_stops_the_run(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run_main({"cost": "0.0"})
        self.assertIn("usage cost unknown", str(ctx.exception))

    def test_real_zero_reads_free(self):
        result, gov = self._run_main({"cost": 0.0})
        self.assertEqual(result, 0)
        self.assertEqual(gov.booked, [])

    def test_priced_cost_books_and_stops(self):
        governors = []
        with self.assertRaises(RuntimeError):
            self._run_main({"cost": 0.5}, governors)
        self.assertEqual(governors[0].booked, [0.5])


if __name__ == "__main__":
    unittest.main()
