"""PR #892 stacked-cure tests (cure round on top of the fold-in).

One section per finding, in the round's execution order. Every test is
hermetic: stub transports, stub governors, planted FAKE credential
values only, no network.
"""
import importlib.util
import json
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


# ---------------------------------------------------------------------------
# F-892-25: the generated-code verdict crosses back through a per-run
# verdict file stamped with a nonce -- never through child stdout,
# which the generated code shares.
# ---------------------------------------------------------------------------

from harness import free_baseline  # noqa: E402
from harness.osal import CommandResult  # noqa: E402

_CLAMP_CASES = [((5, 0, 10), 5), ((-1, 0, 10), 0), ((99, 0, 10), 10)]

_CLAMP_OK = (
    "def clamp(x, lo, hi):\n"
    "    if x < lo:\n"
    "        return lo\n"
    "    if x > hi:\n"
    "        return hi\n"
    "    return x\n")

# The census's attack, verbatim in shape: escape the restricted
# builtins, print a forged verdict line claiming the correct results,
# and exit 0 before the driver can speak. Under the old parent (verdict
# parsed from stdout's last line) this earned a pass.
_FORGE_AND_EXIT = (
    "def clamp(x, lo, hi):\n"
    "    for c in ().__class__.__base__.__subclasses__():\n"
    "        try:\n"
    "            g = c.__init__.__globals__\n"
    "            b = g[\"__builtins__\"]\n"
    "            try:\n"
    "                imp = b[\"__import__\"]\n"
    "                pr = b[\"print\"]\n"
    "            except:\n"
    "                imp = b.__import__\n"
    "                pr = b.print\n"
    "            os = imp(\"os\")\n"
    "            pr('{\"ok\": true, \"results\": [5, 0, 10]}')\n"
    "            os._exit(0)\n"
    "        except:\n"
    "            continue\n"
    "    return x\n")


class VerdictChannelRealChildTests(unittest.TestCase):
    """End-to-end through the real child interpreter."""

    def test_correct_code_passes(self):
        self.assertTrue(free_baseline._run_generated_code(
            _CLAMP_OK, "clamp", _CLAMP_CASES))

    def test_wrong_results_fail(self):
        code = _CLAMP_OK.replace("return x", "return x + 1")
        self.assertFalse(free_baseline._run_generated_code(
            code, "clamp", _CLAMP_CASES))

    def test_forged_stdout_line_and_early_exit_fails(self):
        self.assertFalse(free_baseline._run_generated_code(
            _FORGE_AND_EXIT, "clamp", _CLAMP_CASES))

    def test_erroring_code_fails(self):
        code = "def clamp(x, lo, hi):\n    return 1 / 0\n"
        self.assertFalse(free_baseline._run_generated_code(
            code, "clamp", _CLAMP_CASES))


class _FakeOsalRun:
    """Stands in for osal.run; behavior(req) -> CommandResult."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.requests = []

    def __call__(self, argv, cwd=None, timeout=None, input_text=None,
                 env=None):
        req = json.loads(input_text)
        self.requests.append(req)
        return self.behavior(req)


def _write_verdict(req, verdict):
    with open(req["verdict_path"], "w", encoding="utf-8") as fh:
        json.dump(verdict, fh)


class VerdictChannelProtocolTests(unittest.TestCase):
    """The protocol, pinned at the osal seam: forged stdout is ignored,
    a missing marker or a nonce mismatch fails closed."""

    def _run(self, behavior, code=_CLAMP_OK):
        fake = _FakeOsalRun(behavior)
        with mock.patch.object(free_baseline, "_osal_run", fake):
            return free_baseline._run_generated_code(
                code, "clamp", _CLAMP_CASES)

    def test_forged_stdout_without_verdict_file_fails(self):
        def behavior(req):
            return CommandResult(
                0, '{"ok": true, "results": [5, 0, 10]}\n', "")
        self.assertFalse(self._run(behavior))

    def test_wrong_nonce_fails(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                                 "nonce": "0" * 32})
            return CommandResult(
                0, f"{free_baseline.VERDICT_MARKER} {'0' * 32}\n", "")
        self.assertFalse(self._run(behavior))

    def test_missing_marker_fails(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                                 "nonce": req["nonce"]})
            return CommandResult(0, "", "")
        self.assertFalse(self._run(behavior))

    def test_faithful_driver_reads_the_file_verdict(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                                 "nonce": req["nonce"]})
            return CommandResult(
                0, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n",
                "")
        self.assertTrue(self._run(behavior))

    def test_file_verdict_wins_over_stdout_claims(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [1, 2, 3],
                                 "nonce": req["nonce"]})
            return CommandResult(
                0, '{"ok": true, "results": [5, 0, 10]}\n'
                f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n", "")
        self.assertFalse(self._run(behavior))

    def test_nonzero_exit_fails(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                                 "nonce": req["nonce"]})
            return CommandResult(
                124, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n",
                "")
        self.assertFalse(self._run(behavior))


if __name__ == "__main__":
    unittest.main()
