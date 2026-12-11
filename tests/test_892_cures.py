"""PR #892 stacked-cure tests (cure round on top of the fold-in).

One section per finding, in the round's execution order. Every test is
hermetic: stub transports, stub governors, planted FAKE credential
values only, no network.
"""
import importlib.util
import json
import os
import sys
import tempfile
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

    def test_file_nonce_mismatch_fails(self):
        # The marker carries the parent's nonce (so the marker check
        # passes) but the verdict FILE was stamped by someone else:
        # the file's own nonce check is what refuses.
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                                 "nonce": "0" * 32})
            return CommandResult(
                0, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n",
                "")
        self.assertFalse(self._run(behavior))

    def test_unparseable_verdict_file_fails(self):
        def behavior(req):
            with open(req["verdict_path"], "w", encoding="utf-8") as fh:
                fh.write("this is not json")
            return CommandResult(
                0, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n",
                "")
        self.assertFalse(self._run(behavior))

    def test_result_count_mismatch_fails(self):
        def behavior(req):
            _write_verdict(req, {"ok": True, "results": [5, 0],
                                 "nonce": req["nonce"]})
            return CommandResult(
                0, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n",
                "")
        self.assertFalse(self._run(behavior))


# ---------------------------------------------------------------------------
# F-892-01 (partial deepening): the generated-code child runs with a
# scrubbed environment and its cwd confined to the per-run scratch
# dir. Same OS user -- surface reduction, not a sandbox.
# ---------------------------------------------------------------------------

class ChildEnvScrubTests(unittest.TestCase):
    """_child_env strips credential-bearing variables by name and by
    shape, keeps the innocuous ones, and repoints HOME at the
    scratch dir. All planted values are FAKE."""

    def test_named_and_patterned_credentials_are_stripped(self):
        planted = {
            "HARNESS_GROQ_KEY": "fake-groq-value",
            "OPENROUTER_API_KEY": "fake-openrouter-value",
            "ACME_API_TOKEN": "fake-token-value",
            "DB_PASSWORD": "fake-password-value",
            "OPERATOR_SESSION_ID": "fake-session-value",
            "PLAIN_KEEP_ME": "keep-me",
        }
        with mock.patch.dict(os.environ, planted):
            env = free_baseline._child_env("/scratch/xyz")
        for name in planted:
            if name == "PLAIN_KEEP_ME":
                continue
            self.assertNotIn(name, env)
        self.assertEqual(env["PLAIN_KEEP_ME"], "keep-me")
        self.assertIn("PATH", env)

    def test_home_is_repointed_at_the_scratch_dir(self):
        env = free_baseline._child_env("/scratch/xyz")
        self.assertEqual(env["HOME"], "/scratch/xyz")
        self.assertEqual(env["USERPROFILE"], "/scratch/xyz")


class _CapturingOsalRun:
    def __init__(self):
        self.kwargs = None

    def __call__(self, argv, cwd=None, timeout=None, input_text=None,
                 env=None):
        self.kwargs = {"cwd": cwd, "env": env}
        req = json.loads(input_text)
        _write_verdict(req, {"ok": True, "results": [5, 0, 10],
                             "nonce": req["nonce"]})
        return CommandResult(
            0, f"{free_baseline.VERDICT_MARKER} {req['nonce']}\n", "")


class ChildIsolationSeamTests(unittest.TestCase):
    def test_child_gets_scratch_cwd_and_scrubbed_env(self):
        fake = _CapturingOsalRun()
        with mock.patch.dict(os.environ,
                             {"HARNESS_GROQ_KEY": "fake-groq-value"}), \
                mock.patch.object(free_baseline, "_osal_run", fake):
            ok = free_baseline._run_generated_code(
                _CLAMP_OK, "clamp", _CLAMP_CASES)
        self.assertTrue(ok)
        cwd = fake.kwargs["cwd"]
        env = fake.kwargs["env"]
        self.assertTrue(os.path.basename(cwd).startswith(
            "harness-baseline-"))
        self.assertNotIn("HARNESS_GROQ_KEY", env)
        self.assertEqual(env["HOME"], cwd)


_GET_OS = (
    "def _get_os():\n"
    "    for c in ().__class__.__base__.__subclasses__():\n"
    "        try:\n"
    "            g = c.__init__.__globals__\n"
    "            b = g[\"__builtins__\"]\n"
    "            try:\n"
    "                imp = b[\"__import__\"]\n"
    "            except:\n"
    "                imp = b.__import__\n"
    "            return imp(\"os\")\n"
    "        except:\n"
    "            continue\n"
    "    return None\n")

_ENV_PROBE = _GET_OS + (
    "def probe(x):\n"
    "    os = _get_os()\n"
    "    if os is None:\n"
    "        return 'no-escape'\n"
    "    return ('present' if 'BASELINE_PLANT_SECRET' in os.environ\n"
    "            else 'absent')\n")

_CWD_PROBE = _GET_OS + (
    "def probe(x):\n"
    "    os = _get_os()\n"
    "    if os is None:\n"
    "        return 'no-escape'\n"
    "    return ('scratch' if 'harness-baseline-' in os.getcwd()\n"
    "            else 'elsewhere')\n")

_FILE_PROBE = _GET_OS + (
    "def probe(x):\n"
    "    os = _get_os()\n"
    "    if os is None:\n"
    "        return 'no-escape'\n"
    "    try:\n"
    "        fh = os.open('planted_secret_892.txt', 0)\n"
    "        os.close(fh)\n"
    "        return 'readable'\n"
    "    except:\n"
    "        return 'unreadable'\n")


class ChildIsolationRealChildTests(unittest.TestCase):
    """Through the real child: escaped generated code (the census's
    own traversal) must find the planted credential GONE, its cwd in
    the scratch dir, and a relative-path file in the parent's cwd
    out of reach."""

    def test_planted_credential_env_var_is_absent_in_child(self):
        with mock.patch.dict(
                os.environ,
                {"BASELINE_PLANT_SECRET": "fake-planted-value"}):
            self.assertTrue(free_baseline._run_generated_code(
                _ENV_PROBE, "probe", [((0,), "absent")]))

    def test_child_cwd_is_the_scratch_dir(self):
        self.assertTrue(free_baseline._run_generated_code(
            _CWD_PROBE, "probe", [((0,), "scratch")]))

    def test_relative_file_in_parent_cwd_is_unreadable(self):
        planted = os.path.join(os.getcwd(), "planted_secret_892.txt")
        with open(planted, "w", encoding="utf-8") as fh:
            fh.write("fake-contents")
        try:
            self.assertTrue(free_baseline._run_generated_code(
                _FILE_PROBE, "probe", [((0,), "unreadable")]))
        finally:
            os.unlink(planted)


# ---------------------------------------------------------------------------
# Finding 3: the baseline admission records get a runtime consumer --
# config.free_ladder reads them through free_baseline's loader and
# ladder_admission, and a recorded model admitted for no step class
# at all holds no rung in the free ladder.
# ---------------------------------------------------------------------------

from harness import config  # noqa: E402


def _record(admitted_map):
    return {"activities": {
        name: {"tier": 1 if admitted else 0, "admitted": admitted}
        for name, admitted in admitted_map.items()}}


class LoadBaselineRecordsTests(unittest.TestCase):
    def test_committed_records_load(self):
        records = free_baseline.load_baseline_records()
        self.assertIn("kilo/kilo-auto/free", records)
        record = free_baseline.baseline_record_for(
            "kilo/kilo-auto/free", records)
        self.assertIsNotNone(record)
        self.assertIn("structured_json",
                      free_baseline.ladder_admission(record))

    def test_unknown_model_has_no_record(self):
        self.assertIsNone(free_baseline.baseline_record_for(
            "nobody/never-baselined", {}))

    def test_non_dict_record_entry_reads_as_no_record(self):
        self.assertIsNone(free_baseline.baseline_record_for(
            "some/model", {"some/model": "not-a-record"}))

    def test_default_records_argument_loads_the_committed_file(self):
        self.assertIsNotNone(
            free_baseline.baseline_record_for("kilo/kilo-auto/free"))

    def test_missing_and_malformed_files_read_as_no_records(self):
        self.assertEqual(free_baseline.load_baseline_records(
            path="/nonexistent/free_baseline.records.json"), {})
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write("{not json")
            bad = fh.name
        try:
            self.assertEqual(
                free_baseline.load_baseline_records(path=bad), {})
        finally:
            os.unlink(bad)


class LadderAdmissionSupersededTests(unittest.TestCase):
    def test_superseded_activity_does_not_admit(self):
        record = {"activities": {
            "claims_verification": {
                "tier": 2, "admitted": True, "superseded": True},
            "extraction": {"tier": 1, "admitted": True},
            "code_generation": {"tier": 0, "admitted": False},
        }}
        self.assertEqual(free_baseline.ladder_admission(record),
                         ["extraction"])


class FreeLadderRecordsConsumerTests(unittest.TestCase):
    """The consumer, at its runtime seam: free_ladder's output."""

    def _ladder(self, records):
        with mock.patch.object(free_baseline, "load_baseline_records",
                               return_value=records):
            return config.free_ladder(
                tokenrouter_key="", nim_key="", zai_key="",
                cloudflare_key="", cloudflare_account_id="",
                google_key="")

    def test_unrecorded_ladder_is_exactly_the_static_pool(self):
        self.assertEqual(self._ladder({}),
                         list(config.FREE_OPTIMIZED_POOL))

    def test_record_admitting_nothing_drops_the_rung(self):
        records = {"kilo/kilo-auto/free": _record(
            {"structured_json": False, "extraction": False})}
        ladder = self._ladder(records)
        self.assertNotIn("kilo/kilo-auto/free", ladder)
        self.assertIn("kilo/stealth/glyph-cluster", ladder)

    def test_record_admitting_something_keeps_the_rung(self):
        records = {"kilo/kilo-auto/free": _record(
            {"structured_json": True, "extraction": False})}
        self.assertIn("kilo/kilo-auto/free", self._ladder(records))

    def test_committed_records_change_nothing_today(self):
        # Every model in the committed records admits at least one
        # activity, so the consumer is behavior-preserving on the
        # current ladder -- it governs when a record says a model is
        # admitted for nothing, not before.
        real = free_baseline.load_baseline_records()
        self.assertEqual(self._ladder(real),
                         list(config.FREE_OPTIMIZED_POOL))


# ---------------------------------------------------------------------------
# F-892-26: ordered_pool's direct-id hold is confirmed against
# committed offers, not shape-only -- an uncommitted wire id is
# dropped at the routing boundary instead of killing the run later
# at offer resolution.
# ---------------------------------------------------------------------------

from harness.capability import (  # noqa: E402
    _has_committed_offer, build_profiles_from_models, ordered_pool)

_CATALOG_MODELS = [
    {"id": "m://panel-a:free",
     "pricing": {"prompt": "0", "completion": "0"},
     "context_length": 131072,
     "supported_parameters": ["max_tokens", "structured_outputs"]},
]

UNCONFIRMED_FIREWORKS = "accounts/fireworks/models/ember-1"


class CommittedOfferBoundaryTests(unittest.TestCase):
    def _ordered(self, pool):
        ordered, _profiles = ordered_pool(
            pool, governor=None, ledger=None, task="default",
            free_tier=True,
            profiles=build_profiles_from_models(_CATALOG_MODELS))
        return ordered

    def test_helper_verdicts(self):
        self.assertTrue(_has_committed_offer(GROQ_MODEL))
        self.assertFalse(_has_committed_offer("groq/no-such-wire-id"))
        self.assertTrue(_has_committed_offer(FIREWORKS_MODEL))
        self.assertFalse(_has_committed_offer(UNCONFIRMED_FIREWORKS))
        self.assertFalse(_has_committed_offer("m://panel-a:free"))

    def test_uncommitted_direct_id_is_dropped_at_the_boundary(self):
        ordered = self._ordered(
            [GROQ_MODEL, "groq/no-such-wire-id", "m://panel-a:free",
             "kilo/stealth/glyph-cluster"])
        self.assertIn(GROQ_MODEL, ordered)
        self.assertIn("kilo/stealth/glyph-cluster", ordered)
        self.assertIn("m://panel-a:free", ordered)
        self.assertNotIn("groq/no-such-wire-id", ordered)

    def test_unconfirmed_fireworks_path_is_dropped(self):
        ordered = self._ordered([UNCONFIRMED_FIREWORKS,
                                 "m://panel-a:free"])
        self.assertNotIn(UNCONFIRMED_FIREWORKS, ordered)
        self.assertIn("m://panel-a:free", ordered)

    def test_confirmed_fireworks_path_is_held(self):
        ordered = self._ordered([FIREWORKS_MODEL, "m://panel-a:free"])
        self.assertIn(FIREWORKS_MODEL, ordered)


# ---------------------------------------------------------------------------
# F-892-27: _DIRECT_KEY_SURFACE stores resolver names and reads them
# from the owner module (harness.config) at call time, so a
# mock.patch on harness.config.resolve_<provider>_key -- the house
# convention for resolver patches -- actually reaches key resolution
# (the captured-function-object table silently ignored patches).
# ---------------------------------------------------------------------------

class DirectKeySurfacePatchTests(unittest.TestCase):
    def test_patched_resolver_reaches_both_consumers(self):
        with mock.patch.object(config, "resolve_groq_key",
                               return_value="patched-fake-key") as m:
            self.assertEqual(
                chat._direct_key_for_provider(chat.GROQ_PROVIDER),
                "patched-fake-key")
            self.assertEqual(
                chat._require_direct_key(chat.GROQ_PROVIDER),
                "patched-fake-key")
        self.assertTrue(m.called)

    def test_explicit_and_settings_still_outrank_the_resolver(self):
        with mock.patch.object(config, "resolve_groq_key",
                               return_value="patched-fake-key"):
            self.assertEqual(
                chat._direct_key_for_provider(
                    chat.GROQ_PROVIDER, explicit="explicit-key"),
                "explicit-key")
            settings = SimpleNamespace(groq_key="settings-key")
            self.assertEqual(
                chat._direct_key_for_provider(
                    chat.GROQ_PROVIDER, settings=settings),
                "settings-key")

    def test_refusal_message_still_comes_from_the_table(self):
        with mock.patch.object(config, "resolve_zai_key",
                               return_value=None):
            with self.assertRaises(HarnessError) as ctx:
                chat._require_direct_key(chat.ZAI_PROVIDER)
        self.assertIn("Z.ai key missing", str(ctx.exception))


# ---------------------------------------------------------------------------
# F-892-28: the free-preset isolated-home fixture clears EVERY
# HARNESS_*_KEY resolver alias, not five of the ten.
# ---------------------------------------------------------------------------

class IsolatedHomeAliasTests(unittest.TestCase):
    ALIASES = ("HARNESS_GROQ_KEY", "HARNESS_CEREBRAS_KEY",
               "HARNESS_KILO_KEY", "HARNESS_FIREWORKS_KEY",
               "HARNESS_META_KEY")

    def test_fixture_clears_and_restores_every_key_alias(self):
        from tests.test_free_preset import _IsolatedHome
        case = _IsolatedHome()
        planted = {name: "fake-value" for name in self.ALIASES}
        with mock.patch.dict(os.environ, planted):
            case.setUp()
            try:
                for name in self.ALIASES:
                    self.assertNotIn(name, os.environ)
            finally:
                case.tearDown()
            for name in self.ALIASES:
                self.assertEqual(os.environ[name], "fake-value")


# ---------------------------------------------------------------------------
# F-892-29: every committed record's claims_verification entry was
# scored by the pre-split probe pair (both claims REFUTED). Those
# entries are marked superseded in the records themselves, their
# admission is withdrawn, and their historical tiers are preserved
# as history.
# ---------------------------------------------------------------------------

class SupersededClaimsRecordsTests(unittest.TestCase):
    def test_every_committed_claims_entry_is_superseded(self):
        records = free_baseline.load_baseline_records()
        self.assertTrue(records)
        for model, record in records.items():
            with self.subTest(model=model):
                entry = record["activities"]["claims_verification"]
                self.assertTrue(entry["superseded"])
                self.assertIn("superseded_reason", entry)
                self.assertFalse(entry["admitted"])
                self.assertNotIn("claims_verification",
                                 record["admitted_activities"])
                self.assertNotIn(
                    "claims_verification",
                    free_baseline.ladder_admission(record))

    def test_historical_tiers_are_preserved_not_rewritten(self):
        records = free_baseline.load_baseline_records()
        tier2 = [m for m, r in records.items()
                 if r["activities"]["claims_verification"]["tier"] == 2]
        # The seven records the old pair scored at tier 2 keep their
        # historical tier on the face of the record; only admission
        # was withdrawn.
        self.assertEqual(len(tier2), 7)


# ---------------------------------------------------------------------------
# F-892-30: _LOADED_MODEL_PRESET's write and its settings-less readers
# are synchronized under one lock.
# ---------------------------------------------------------------------------

import threading  # noqa: E402


class LoadedPresetLockTests(unittest.TestCase):
    def setUp(self):
        self._saved = config._LOADED_MODEL_PRESET
        self._saved_env = os.environ.pop("HARNESS_MODEL_PRESET", None)

    def tearDown(self):
        config._record_loaded_model_preset(self._saved)
        if self._saved_env is not None:
            os.environ["HARNESS_MODEL_PRESET"] = self._saved_env

    def test_record_and_read_round_trip_through_the_lock(self):
        config._record_loaded_model_preset("free")
        self.assertEqual(config._loaded_model_preset(), "free")
        self.assertTrue(config.free_preset_active())
        self.assertFalse(config.stealth_preset_active())
        config._record_loaded_model_preset("")
        self.assertFalse(config.free_preset_active())

    def test_concurrent_writers_and_readers_never_see_a_foreign_value(self):
        values = {"", "free", "stealth", "muse"}
        seen = []
        errors = []

        def writer(value):
            try:
                for _ in range(200):
                    config._record_loaded_model_preset(value)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        def reader():
            try:
                for _ in range(400):
                    seen.append(config._loaded_model_preset())
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = ([threading.Thread(target=writer, args=(v,))
                    for v in ("free", "stealth", "muse")]
                   + [threading.Thread(target=reader) for _ in range(3)])
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertTrue(seen)
        self.assertLessEqual(set(seen), values)


# ---------------------------------------------------------------------------
# F-892-31: a Settings-carried Cloudflare account_id is stripped like
# the resolver's own value; a whitespace-only id is missing, not a
# URL segment. F-892-32: the module header's Llama claim now matches
# the committed Cloudflare offers (checked in the docstring test).
# ---------------------------------------------------------------------------

_CF_MODEL = "cloudflare/@cf/meta/llama-3.1-8b-instruct"


class CloudflareAccountIdNormalizationTests(unittest.TestCase):
    def _url(self, account_id, resolver_value="acct-999"):
        env = dict(os.environ)
        env.pop(direct_compat.CLOUDFLARE_BASE_URL_ENV, None)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(direct_compat,
                                  "resolve_cloudflare_account_id",
                                  return_value=resolver_value):
            return direct_compat.base_url_for(
                _CF_MODEL, account_id=account_id)

    def test_surrounding_whitespace_is_stripped(self):
        self.assertEqual(
            self._url("  acct-123  "),
            "https://api.cloudflare.com/client/v4/accounts/"
            "acct-123/ai/v1")

    def test_whitespace_only_falls_back_to_the_resolver(self):
        self.assertIn("/accounts/acct-999/", self._url("   "))

    def test_whitespace_only_with_no_resolver_value_is_refused(self):
        with self.assertRaises(HarnessError):
            self._url("   ", resolver_value=None)

    def test_header_no_longer_claims_llama_free(self):
        self.assertNotIn("Llama-namespace-free",
                         direct_compat.__doc__)
        self.assertIn("@cf/meta/llama-3.1-8b-instruct",
                      direct_compat.__doc__)


if __name__ == "__main__":
    unittest.main()
