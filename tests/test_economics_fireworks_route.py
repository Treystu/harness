"""EV-7: the Fireworks lane's route, toggles, key lookup, call shape, and budget.

Hermetic. A recording transport supplies every response. Settings and key
lookup run against a temp HOME and CONFIG_DIR, so the operator's real config
and key files are never read, and a socket guard proves nothing here opens a
connection.
"""
import io
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from types import SimpleNamespace

from harness import config
from harness.chat import chat, chat_for_route, chat_routed
from harness.panel import _run_judge_attempt
from harness.routing_table import route_for_model
from harness.config import (FIREWORKS_CHAT_URL, FIREWORKS_PROVIDER,
                            OPENROUTER_CHAT_URL, load_settings)
from harness.errors import HarnessError
from harness.fireworks import cost_estimate, resolve_offer, resolve_route
from harness.spend import SpendGovernor

NEMO = "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b"
UNCONFIRMED = "accounts/fireworks/models/ember-1"
OR_MODEL = "vendor/some-model"
MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]
_EV7_ENV = ("FIREWORKS_API_KEY", "HARNESS_OPENROUTER_ENABLED",
            "HARNESS_FIREWORKS_ENABLED", "HARNESS_FIREWORKS_BUDGET_USD")


class RecordingTransport:
    """Returns one canned response and records every POST."""

    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append((url, api_key, payload))
        return 200, self.resp

    def get(self, url, api_key, timeout=15):
        raise AssertionError(f"EV-7 tests must not GET {url}")


def _resp(usage):
    return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": usage}


class _IsolatedHome(unittest.TestCase):
    """Point HOME, USERPROFILE and CONFIG_DIR at a temp dir for each test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.config_dir = self.home / ".config" / "harness"
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        for name in _EV7_ENV:
            os.environ.pop(name, None)
        self._cfg = mock.patch.object(config, "CONFIG_DIR", str(self.config_dir))
        self._cfg.start()

    def tearDown(self):
        self._cfg.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _write(self, rel, text):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class RouteTests(unittest.TestCase):
    def test_ordinary_models_stay_on_openrouter(self):
        route = resolve_route(OR_MODEL, openrouter_enabled=True,
                              fireworks_enabled=False)
        self.assertEqual(route.provider, "openrouter")
        self.assertEqual(route.wire_model, OR_MODEL)

    def test_fireworks_path_is_refused_while_fireworks_is_disabled(self):
        with self.assertRaisesRegex(HarnessError, "fireworks is disabled"):
            resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=False)

    def test_confirmed_fireworks_path_routes_to_fireworks_when_enabled(self):
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        self.assertEqual(route.provider, FIREWORKS_PROVIDER)
        self.assertEqual(route.wire_model, NEMO)
        self.assertEqual(route.offer.model, "Nemotron Lightning 3.5 30B A3B")

    def test_unconfirmed_fireworks_path_raises_instead_of_guessing(self):
        with self.assertRaisesRegex(HarnessError, "no confirmed Fireworks endpoint"):
            resolve_route(UNCONFIRMED, openrouter_enabled=True,
                          fireworks_enabled=True)

    def test_a_fireworks_path_never_falls_back_to_openrouter(self):
        with self.assertRaises(HarnessError):
            resolve_route(UNCONFIRMED, openrouter_enabled=True,
                          fireworks_enabled=False)

    def test_ordinary_model_with_openrouter_disabled_raises(self):
        with self.assertRaisesRegex(HarnessError, "OpenRouter is disabled"):
            resolve_route(OR_MODEL, openrouter_enabled=False,
                          fireworks_enabled=True)

    def test_offer_lookup_needs_a_routable_row(self):
        self.assertEqual(resolve_offer(NEMO).model, "Nemotron Lightning 3.5 30B A3B")
        with self.assertRaises(HarnessError):
            resolve_offer(UNCONFIRMED)


class ToggleTests(_IsolatedHome):
    def test_fireworks_is_off_by_default_with_a_zero_budget(self):
        s = load_settings()
        self.assertTrue(s.openrouter_enabled)
        self.assertFalse(s.fireworks_enabled)
        self.assertEqual(s.fireworks_budget_usd, 0.0)

    def test_both_providers_off_is_refused_before_anything_loads(self):
        with self.assertRaisesRegex(HarnessError, "at least one provider"):
            load_settings(overrides={"openrouter_enabled": False,
                                     "fireworks_enabled": False})

    def test_an_explicit_zero_budget_is_flagged_explicit(self):
        # #683 finding 7: zero from the environment is a prohibition, not the
        # unset default that governor_for may replace with the run budget.
        os.environ["HARNESS_FIREWORKS_BUDGET_USD"] = "0"
        s = load_settings()
        self.assertEqual(s.fireworks_budget_usd, 0.0)
        self.assertTrue(s.fireworks_budget_explicit)

    def test_an_unset_budget_is_not_flagged_explicit(self):
        self.assertFalse(load_settings().fireworks_budget_explicit)

    def test_a_config_file_budget_is_flagged_explicit(self):
        self._write(".config/harness/config.json",
                    '{"fireworks_budget_usd": 0}')
        s = load_settings()
        self.assertEqual(s.fireworks_budget_usd, 0.0)
        self.assertTrue(s.fireworks_budget_explicit)

    def test_fireworks_can_be_the_only_enabled_provider(self):
        s = load_settings(overrides={"openrouter_enabled": False,
                                     "fireworks_enabled": True,
                                     "fireworks_budget_usd": 0.05})
        self.assertFalse(s.openrouter_enabled)
        self.assertTrue(s.fireworks_enabled)
        self.assertEqual(s.fireworks_budget_usd, 0.05)

    def test_env_var_turns_fireworks_on(self):
        os.environ["HARNESS_FIREWORKS_ENABLED"] = "1"
        os.environ["HARNESS_FIREWORKS_BUDGET_USD"] = "0.02"
        s = load_settings()
        self.assertTrue(s.fireworks_enabled)
        self.assertEqual(s.fireworks_budget_usd, 0.02)

    def test_toggles_are_settings_but_no_key_is(self):
        s = load_settings(overrides={"fireworks_enabled": True,
                                     "fireworks_budget_usd": 0.05})
        d = s.to_dict()
        self.assertEqual(d["fireworks_enabled"], True)
        self.assertEqual(d["fireworks_budget_usd"], 0.05)
        self.assertFalse(any("fireworks" in k and "key" in k for k in d))


class KeyTests(_IsolatedHome):
    def test_scmorc_file_wins_over_harness_file_and_env(self):
        self._write(".config/scmorc/fireworks.env", "FIREWORKS_API_KEY=scmorc-key\n")
        self._write(".config/harness/fireworks.env", "FIREWORKS_API_KEY=harness-key\n")
        os.environ["FIREWORKS_API_KEY"] = "env-key"
        self.assertEqual(config.resolve_fireworks_key(), "scmorc-key")

    def test_harness_file_is_the_second_source(self):
        self._write(".config/harness/fireworks.env", "FIREWORKS_API_KEY=harness-key\n")
        self.assertEqual(config.resolve_fireworks_key(), "harness-key")

    def test_env_is_used_last_and_its_value_is_never_logged(self):
        os.environ["FIREWORKS_API_KEY"] = "env-secret-value"
        err = io.StringIO()
        with redirect_stderr(err):
            key = config.resolve_fireworks_key()
        self.assertEqual(key, "env-secret-value")
        self.assertIn("FIREWORKS_API_KEY", err.getvalue())
        self.assertNotIn("env-secret-value", err.getvalue())

    def test_openrouter_key_in_the_file_is_not_read_as_fireworks(self):
        self._write(".config/harness/fireworks.env", "OPENROUTER_API_KEY=or-key\n")
        self.assertIsNone(config.resolve_fireworks_key())

    def test_no_key_anywhere_resolves_to_none(self):
        self.assertIsNone(config.resolve_fireworks_key())


class ChatTests(unittest.TestCase):
    def setUp(self):
        # GD-1 (#1110): the governor prices from the tiers snapshot, so
        # the suite's stand-in OpenRouter id carries a fixture price in
        # the table of record while these tests run (the tests._fake
        # registration pattern); unpriced, the governed path refuses it
        # by name before the routing behavior under test is reached.
        from harness.routing_table import SNAPSHOT_PRICE_TABLE
        patcher = mock.patch.dict(SNAPSHOT_PRICE_TABLE, {
            OR_MODEL: {"prompt_per_token": 1e-8,
                       "completion_per_token": 2e-8, "tier": "T1"}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _governor(self, transport, budget=1.0):
        return SpendGovernor(transport, "or-key", max_cost=1.0,
                             fireworks_budget_usd=budget)

    def test_fireworks_call_carries_the_lane_reasoning_control(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        chat_for_route(route, transport, "or-key", "fw-key", MESSAGES, 8,
                       governor=self._governor(transport), reasoning_effort="off")
        url, key, payload = transport.calls[0]
        self.assertEqual(url, FIREWORKS_CHAT_URL)
        self.assertEqual(key, "fw-key")
        # #304: the payload is still plain (no provider object, no floor), but
        # the reasoning control the lane resolved travels with it. This test
        # used to demand its absence, which is what starved a vote's content.
        self.assertEqual(set(payload), {"model", "messages", "max_tokens",
                                        "reasoning_effort"})
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertEqual(payload["model"], NEMO)
        self.assertEqual(payload["max_tokens"], 8)

    def test_openrouter_route_still_calls_openrouter(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        route = resolve_route(OR_MODEL, openrouter_enabled=True,
                              fireworks_enabled=False)
        chat_for_route(route, transport, "or-key", None, MESSAGES, 8,
                       governor=self._governor(transport))
        self.assertEqual(transport.calls[0][0], OPENROUTER_CHAT_URL)
        self.assertEqual(transport.calls[0][1], "or-key")

    def test_missing_fireworks_cost_is_estimated_from_the_pack_rates(self):
        transport = RecordingTransport(
            _resp({"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        _, resp = chat_for_route(route, transport, "or-key", "fw-key", MESSAGES, 8,
                                 governor=self._governor(transport))
        # Nemotron Standard: $0.05 in, $0.20 out per 1M tokens.
        self.assertAlmostEqual(resp["usage"]["cost"], 0.25)
        self.assertTrue(resp["usage"]["cost_estimated"])

    def test_fireworks_usage_with_no_cost_and_no_tokens_is_refused(self):
        transport = RecordingTransport(_resp({}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        with self.assertRaisesRegex(HarnessError, "refusing to bill blind"):
            chat_for_route(route, transport, "or-key", "fw-key", MESSAGES, 8,
                           governor=self._governor(transport))

    def test_worst_case_over_the_local_budget_is_refused_before_dispatch(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        with self.assertRaisesRegex(HarnessError, "local budget"):
            chat_for_route(route, transport, "or-key", "fw-key", MESSAGES, 8,
                           governor=self._governor(transport, budget=0.0))
        self.assertEqual(transport.calls, [])

    def test_missing_fireworks_key_is_refused_before_dispatch(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        with self.assertRaisesRegex(HarnessError, "Fireworks key missing"):
            chat_for_route(route, transport, "or-key", None, MESSAGES, 8,
                           governor=self._governor(transport))
        self.assertEqual(transport.calls, [])


class BudgetTests(unittest.TestCase):
    def test_only_fireworks_labelled_spend_counts_against_the_fireworks_cap(self):
        gov = SpendGovernor(RecordingTransport({}), "k", max_cost=1.0,
                            fireworks_budget_usd=1.0)
        gov.record_actual(0.4, NEMO)
        gov.record_actual(0.5, OR_MODEL)
        self.assertAlmostEqual(gov.fireworks_spent(), 0.4)

    def test_recording_fireworks_spend_past_the_cap_is_refused(self):
        gov = SpendGovernor(RecordingTransport({}), "k", max_cost=1.0,
                            fireworks_budget_usd=0.3)
        with self.assertRaisesRegex(HarnessError, "local budget"):
            gov.record_actual(0.4, NEMO)

    def test_openrouter_spend_does_not_consume_the_fireworks_budget(self):
        gov = SpendGovernor(RecordingTransport({}), "k", max_cost=1.0,
                            fireworks_budget_usd=0.0)
        gov.record_actual(0.01, OR_MODEL)
        self.assertEqual(gov.fireworks_spent(), 0.0)

    def test_cost_estimate_is_linear_in_both_token_counts(self):
        offer = resolve_offer(NEMO)
        self.assertAlmostEqual(cost_estimate(offer, 1_000_000, 0), 0.05)
        self.assertAlmostEqual(cost_estimate(offer, 0, 1_000_000), 0.20)


class NoNetworkTests(unittest.TestCase):
    def test_routing_chat_and_budget_open_no_socket(self):
        def refuse(*_a, **_k):
            raise AssertionError("EV-7 must not touch the network")

        transport = RecordingTransport(
            _resp({"prompt_tokens": 10, "completion_tokens": 10}))
        route = resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True)
        with mock.patch.object(socket, "socket", side_effect=refuse), \
                mock.patch.object(socket, "create_connection", side_effect=refuse), \
                mock.patch.object(socket, "getaddrinfo", side_effect=refuse):
            gov = SpendGovernor(transport, "or-key", max_cost=1.0,
                                fireworks_budget_usd=1.0)
            chat_for_route(route, transport, "or-key", "fw-key", MESSAGES, 8,
                           governor=gov)


if __name__ == "__main__":
    unittest.main()


class IdentityDefaultTests(unittest.TestCase):
    """#304: a confirmed Fireworks path names its own backend with no settings."""

    def test_fireworks_path_resolves_with_no_settings_object(self):
        route = route_for_model(NEMO)
        self.assertEqual(route.provider, FIREWORKS_PROVIDER)
        self.assertEqual(route.wire_model, NEMO)

    def test_explicit_settings_still_refuse_a_disabled_provider(self):
        settings = SimpleNamespace(openrouter_enabled=True,
                                   fireworks_enabled=False, meta_enabled=False)
        with self.assertRaisesRegex(HarnessError, "fireworks is disabled"):
            route_for_model(NEMO, settings=settings)

    def test_ordinary_model_still_resolves_to_openrouter_with_no_settings(self):
        self.assertEqual(route_for_model(OR_MODEL).provider, "openrouter")


class SettingslessDispatchTests(_IsolatedHome):
    """The panel shape: chat_routed with settings=None and a key installed."""

    def test_routed_fireworks_call_resolves_the_configured_key(self):
        self._write(".config/harness/fireworks.env",
                    "FIREWORKS_API_KEY=fw-file-key\n")
        transport = RecordingTransport(_resp({"cost": 0.0}))
        status, _ = chat_routed(transport, "or-key", NEMO, MESSAGES, 8)
        self.assertEqual(status, 200)
        url, key, _payload = transport.calls[0]
        self.assertEqual(url, FIREWORKS_CHAT_URL)
        self.assertEqual(key, "fw-file-key")
        self.assertNotEqual(key, "or-key")

    def test_routed_call_with_no_key_refuses_before_dispatch(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        with self.assertRaisesRegex(HarnessError, "Fireworks key missing"):
            chat_routed(transport, "or-key", NEMO, MESSAGES, 8)
        self.assertEqual(transport.calls, [])

    def test_panel_judge_seat_dispatches_to_fireworks(self):
        # The reported symptom: this seat raised "fireworks is disabled"
        # even with the provider enabled in the deployment.
        self._write(".config/harness/fireworks.env",
                    "FIREWORKS_API_KEY=fw-file-key\n")
        transport = RecordingTransport(_resp({"cost": 0.0}))
        gov = SpendGovernor(transport, "or-key", max_cost=1.0,
                            fireworks_budget_usd=0.05)
        _run_judge_attempt(
            transport=transport, api_key="or-key", governor=gov,
            judge_prompt="return JSON", model=NEMO, judge_reserve_tokens=8,
            reasoning_effort="auto", reasoning_token_budget=0.4,
            task_id=None, ledger=None, task_type="panel",
        )
        self.assertEqual(transport.calls[0][0], FIREWORKS_CHAT_URL)
        self.assertEqual(transport.calls[0][1], "fw-file-key")


class DirectChatKeyFallbackTests(_IsolatedHome):
    """chat()'s own Fireworks head resolves the key instead of lending it."""

    def _governor(self, transport, key, label):
        gov = SpendGovernor(transport, key, max_cost=1.0,
                            fireworks_budget_usd=0.05)
        gov.key_info = {"label": label, "limit": 1.0, "remaining": 1.0}
        return gov

    def test_direct_fireworks_chat_never_posts_the_openrouter_key(self):
        self._write(".config/harness/fireworks.env",
                    "FIREWORKS_API_KEY=fw-file-key\n")
        transport = RecordingTransport(_resp({"cost": 0.0}))
        chat(transport, "or-key", NEMO, MESSAGES, 8,
             governor=self._governor(transport, "or-key", "openrouter"))
        self.assertEqual(transport.calls[0][0], FIREWORKS_CHAT_URL)
        self.assertEqual(transport.calls[0][1], "fw-file-key")

    def test_direct_fireworks_chat_without_a_key_refuses(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        with self.assertRaisesRegex(HarnessError, "Fireworks key missing"):
            chat(transport, "or-key", NEMO, MESSAGES, 8,
                 governor=self._governor(transport, "or-key", "openrouter"))
        self.assertEqual(transport.calls, [])

    def test_threaded_key_is_lent_only_when_the_governor_vouches(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        chat(transport, "fw-threaded", NEMO, MESSAGES, 8,
             governor=self._governor(transport, "fw-threaded", "fireworks"))
        self.assertEqual(transport.calls[0][1], "fw-threaded")

    def test_unvouched_threaded_key_is_refused(self):
        transport = RecordingTransport(_resp({"cost": 0.0}))
        with self.assertRaisesRegex(HarnessError, "Fireworks key missing"):
            chat(transport, "or-key", NEMO, MESSAGES, 8,
                 governor=self._governor(transport, "or-key", "openrouter"))
        self.assertEqual(transport.calls, [])


class VoteReasoningControlTests(unittest.TestCase):
    """#304/#493: the vote lane's reasoning contract reaches every backend."""

    def test_vote_lane_treats_the_settings_sentinel_as_reasoning_off(self):
        tokens, effort = config.effective_lane_policy("vote", 64, None)
        self.assertEqual(effort, "off")
        self.assertEqual(tokens, config.MIN_VOTE_TOKENS)
        _tokens, auto = config.effective_lane_policy("vote", 64, "auto")
        self.assertEqual(auto, "off")
        _tokens, explicit = config.effective_lane_policy("vote", 64, "medium")
        self.assertEqual(explicit, "medium")

    def test_fireworks_learns_a_rejected_reasoning_parameter(self):
        bodies = []

        class TwoStep:
            def post(self, url, key, payload, *a, **kw):
                bodies.append(dict(payload))
                if "reasoning_effort" in payload:
                    return 400, {"error": {"message":
                                           "unsupported parameter: reasoning"}}
                return 200, {"choices": [{"message": {"content": "ok"}}],
                             "usage": {"cost": 0.0}}

        with mock.patch("harness.chat.reasoning_param_rejected",
                        return_value=False),                 mock.patch("harness.chat.note_reasoning_param_rejection") as noted:
            status, _resp = chat_for_route(
                resolve_route(NEMO, openrouter_enabled=True, fireworks_enabled=True),
                TwoStep(), "or-key", "fw-key", MESSAGES, 64,
                governor=None, reasoning_effort="off")
        self.assertEqual(status, 200)
        self.assertIn("reasoning_effort", bodies[0])
        self.assertNotIn("reasoning_effort", bodies[1])
        noted.assert_called_once()

    def test_affordable_budget_retry_reads_the_provider_message(self):
        from harness.chat import affordable_retry_tokens
        from harness.provider_errors import ProviderSpendLimitError

        err = ProviderSpendLimitError(
            "This request requires more credits, or fewer max_tokens. You "
            "requested up to 4096 tokens, but can only afford 563.",
            http_status=402, cause="unknown")
        self.assertEqual(affordable_retry_tokens(err, 4096), 563)
        self.assertIsNone(affordable_retry_tokens(err, 563))
        self.assertIn("563", str(err))

    def test_a_named_affordable_budget_is_retried_once(self):
        """The provider named 563 tokens; the run retries at that budget
        instead of failing, and sends nothing larger again."""
        bodies = []

        class Budgeted:
            def post(self, url, key, payload, *a, **kw):
                bodies.append(dict(payload))
                if len(bodies) == 1:
                    return 402, {"error": {"message":
                                           "This request requires more credits. "
                                           "You requested up to 4096 tokens, "
                                           "but can only afford 563."}}
                return 200, {"choices": [{"message": {"content": "ok"}}],
                             "usage": {"cost": 0.0}}

            def get(self, *a, **kw):
                return 200, {}

        status, _resp = chat(Budgeted(), "or-key", "vendor/paid-pro", MESSAGES, 4096)
        self.assertEqual(status, 200)
        self.assertEqual([b["max_tokens"] for b in bodies], [4096, 563])

    def test_a_second_refusal_at_the_named_budget_propagates(self):
        """If the provider still refuses at the budget it named, the run
        stops with that refusal instead of retrying again."""
        from harness.provider_errors import ProviderSpendLimitError

        bodies = []

        class NeverBudgeted:
            def post(self, url, key, payload, *a, **kw):
                bodies.append(dict(payload))
                return 402, {"error": {"message":
                                       "You requested up to 4096 tokens, but "
                                       "can only afford 563."}}

            def get(self, *a, **kw):
                return 200, {}

        with self.assertRaises(ProviderSpendLimitError):
            chat(NeverBudgeted(), "or-key", "vendor/paid-pro", MESSAGES, 4096)
        self.assertEqual([b["max_tokens"] for b in bodies], [4096, 563])

    def test_a_message_without_a_number_keeps_the_original_failure(self):
        from harness.chat import affordable_retry_tokens
        from harness.provider_errors import ProviderSpendLimitError

        err = ProviderSpendLimitError("insufficient credits", http_status=402,
                                      cause="unknown")
        self.assertIsNone(affordable_retry_tokens(err, 4096))
        zero = ProviderSpendLimitError("can only afford 0 tokens",
                                       http_status=402, cause="unknown")
        self.assertIsNone(affordable_retry_tokens(zero, 4096))

    def test_the_provider_message_is_quoted_and_redacted(self):
        from harness.provider_errors import ProviderSpendLimitError

        # Assembled at runtime: a literal key-shaped string in a test is
        # what the driving-hygiene credential scan flags.
        fake_key = "sk-" + "or-v1-" + "a" * 24
        err = ProviderSpendLimitError(
            "insufficient credits for " + fake_key,
            http_status=402, cause="unknown")
        text = str(err)
        self.assertIn("[REDACTED]", text)
        self.assertNotIn("a" * 24, text)
