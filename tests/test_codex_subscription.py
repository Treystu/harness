"""Codex subscription backend -- namespace, bundle auth, SSE dispatch,
accounting, preset, and the login helper.

Hermetic. A recording stream opener supplies every SSE response and a
fake form poster supplies every OAuth response. Bundle files live in a
temp directory (the operator's real ~/.codex and ~/.config/harness are
never read), and a socket guard proves nothing here opens a non-loopback
connection. No test touches the network or needs a subscription.
"""
import base64
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from harness import codex_subscription as cs
from harness import config
from harness.chat import (chat, chat_routed, extract_content_and_cost,
                          governed_completion)
from harness.config import (
    CODEX_SUBSCRIPTION_PROVIDER,
    DEFAULT_CODEX_SUBSCRIPTION_POOL,
    is_codex_subscription_id,
)
from harness.errors import HarnessError
from harness.routing_table import (
    backend_for_model,
    backend_registry,
    route_for_model,
)
from harness.spend import SpendGovernor

MODEL = "codex-subscription/gpt-5.4"
MESSAGES = [
    {"role": "system", "content": "You are terse."},
    {"role": "user", "content": "Say hello"},
]
ACCOUNT_CLAIM = "https://api.openai.com/auth.chatgpt_account_id"


def _jwt(claims):
    def enc(obj):
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{enc({'alg': 'none', 'typ': 'JWT'})}.{enc(claims)}.sig"


def _access_token(exp, account_id="acct-123"):
    return _jwt({"exp": exp, ACCOUNT_CLAIM: account_id})


def _sse_lines(events):
    lines = []
    for event in events:
        lines.append("data: " + json.dumps(event))
        lines.append("")
    return lines


def _completed_event(text_usage=None):
    usage = text_usage or {"input_tokens": 11, "output_tokens": 7,
                           "total_tokens": 18}
    return {"type": "response.completed",
            "response": {"id": "resp_1", "model": "gpt-5.4",
                         "status": "completed", "usage": usage}}


def _hello_lines():
    return _sse_lines([
        {"type": "response.output_text.delta", "delta": "Hel"},
        {"type": "response.output_text.delta", "delta": "lo"},
        _completed_event(),
    ])


class RecordingStream:
    """Returns canned (status, lines) and records every stream open."""

    def __init__(self, status=200, lines=None):
        self.status = status
        self.lines = lines if lines is not None else _hello_lines()
        self.calls = []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        return self.status, list(self.lines)


class ExplodingTransport:
    """The JSON transport: a subscription call must never ride it."""

    def post(self, url, api_key, payload, timeout=45):
        raise AssertionError(f"subscription dispatch used transport.post({url})")

    def get(self, url, api_key, timeout=15):
        raise AssertionError(f"subscription pricing used transport.get({url})")


class _SocketGuard:
    """Refuse non-loopback connects: hermetic means hermetic."""

    def __enter__(self):
        self._real = socket.socket.connect

        def guarded(sock, address):
            host = address[0] if isinstance(address, tuple) else ""
            if host in ("127.0.0.1", "::1", "localhost"):
                return self._real(sock, address)
            raise AssertionError(f"test opened a connection to {address}")

        socket.socket.connect = guarded
        return self

    def __exit__(self, *exc):
        socket.socket.connect = self._real
        return False


class BundleTestCase(unittest.TestCase):
    """Base: temp bundle paths + a clean model-list environment."""

    def setUp(self):
        self._guard = _SocketGuard()
        self._guard.__enter__()
        self.addCleanup(self._guard.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.slot = os.path.join(self.dir, "slot", "codex-subscription.json")
        self.cli = os.path.join(self.dir, "codex", "auth.json")
        for attr, value in (("CODEX_SUBSCRIPTION_SLOT_FILE", self.slot),
                            ("CODEX_CLI_AUTH_FILE", self.cli)):
            patcher = mock.patch.object(cs, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(cs.MODELS_ENV, None)
        os.environ.pop("HARNESS_MODEL_PRESET", None)

    def write_bundle(self, path, *, exp=None, account_id="acct-123",
                     refresh_token="rt-1", access=None):
        access = access or _access_token(
            exp if exp is not None else time.time() + 86400, account_id)
        tokens = {"access_token": access, "refresh_token": refresh_token,
                  "id_token": "", "account_id": account_id}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"tokens": tokens, "last_refresh": "2026-12-01"}, f)
        return access


class RequestConstructionTests(BundleTestCase):

    def test_request_shape_and_headers(self):
        access = self.write_bundle(self.slot)
        stream = RecordingStream()
        status, resp = cs.complete(MODEL, MESSAGES, 256, open_stream=stream)
        self.assertEqual(status, 200)
        self.assertEqual(len(stream.calls), 1)
        url, headers, body = stream.calls[0]
        self.assertEqual(url, config.CODEX_SUBSCRIPTION_RESPONSES_URL)
        self.assertEqual(headers["Authorization"], f"Bearer {access}")
        self.assertEqual(headers["ChatGPT-Account-Id"], "acct-123")
        self.assertEqual(headers["originator"], "codex_cli_rs")
        self.assertEqual(headers["OpenAI-Beta"], "responses=experimental")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["model"], "gpt-5.4")
        self.assertIs(payload["stream"], True)
        self.assertIs(payload["store"], False)
        self.assertEqual(payload["instructions"], "You are terse.")
        self.assertEqual(payload["input"], [
            {"role": "user",
             "content": [{"type": "input_text", "text": "Say hello"}]}])
        # max_output_tokens is on OpenAI's published omit-list for
        # ChatGPT-plan Responses requests: sending it gets the call
        # rejected, so the wire body must not carry it at any limit.
        self.assertNotIn("max_output_tokens", payload)
        self.assertNotIn("reasoning", payload)

    def test_reasoning_effort_and_assistant_replay(self):
        self.write_bundle(self.slot)
        stream = RecordingStream()
        messages = MESSAGES + [{"role": "assistant", "content": "Hi."},
                               {"role": "user", "content": "Again"}]
        cs.complete(MODEL, messages, 64, reasoning_effort="high",
                    open_stream=stream)
        payload = json.loads(stream.calls[0][2].decode("utf-8"))
        self.assertEqual(payload["reasoning"], {"effort": "high"})
        self.assertEqual(payload["input"][1], {
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Hi."}]})


class SSEAssemblyTests(BundleTestCase):

    def setUp(self):
        super().setUp()
        self.write_bundle(self.slot)

    def test_deltas_assemble_into_a_chat_completion(self):
        status, resp = cs.complete(MODEL, MESSAGES, 64,
                                   open_stream=RecordingStream())
        self.assertEqual(status, 200)
        content, finish, cost, _ = extract_content_and_cost(resp)
        self.assertEqual(content, "Hello")
        self.assertEqual(finish, "stop")
        self.assertEqual(cost, 0.0)
        usage = resp["usage"]
        self.assertEqual(usage["prompt_tokens"], 11)
        self.assertEqual(usage["completion_tokens"], 7)
        # The honesty marker: subscription quota, never a free tier.
        self.assertEqual(usage["cost_basis"], "subscription_quota")

    def test_completed_output_is_the_fallback_text(self):
        event = _completed_event()
        event["response"]["output"] = [{
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "From output"}]}]
        stream = RecordingStream(lines=_sse_lines([event]))
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(resp["choices"][0]["message"]["content"],
                         "From output")

    def test_error_event_surfaces(self):
        stream = RecordingStream(lines=_sse_lines([
            {"type": "error",
             "error": {"message": "usage limit reached", "code": "quota"}}]))
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertIn("usage limit reached", str(ctx.exception))

    def test_response_failed_surfaces(self):
        stream = RecordingStream(lines=_sse_lines([
            {"type": "response.failed",
             "response": {"error": {"message": "model overloaded"}}}]))
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertIn("model overloaded", str(ctx.exception))

    def test_truncated_stream_refuses(self):
        stream = RecordingStream(lines=_sse_lines([
            {"type": "response.output_text.delta", "delta": "partial"}]))
        with self.assertRaises(HarnessError):
            cs.complete(MODEL, MESSAGES, 64, open_stream=stream)

    def test_top_level_error_event_message_surfaces(self):
        # Top-level error events carry message/code on the event
        # itself, not in a nested error object.
        stream = RecordingStream(lines=_sse_lines([
            {"type": "error", "message": "stream blew up",
             "code": "server_error"}]))
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertIn("stream blew up", str(ctx.exception))

    def test_completed_without_a_response_object_refuses(self):
        # A response.completed event with no (or an empty) response
        # object is not a completion: accepting it would book an
        # empty success.
        for event in ({"type": "response.completed"},
                      {"type": "response.completed", "response": {}}):
            stream = RecordingStream(lines=_sse_lines([event]))
            with self.assertRaises(HarnessError) as ctx:
                cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
            self.assertIn("no response object", str(ctx.exception))

    def test_http_error_status_returns_provider_body(self):
        stream = RecordingStream(
            status=429, lines=['{"error": {"message": "slow down"}}'])
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(status, 429)
        self.assertEqual(resp["error"]["message"], "slow down")


class RefreshTests(BundleTestCase):

    def test_near_expiry_refreshes_and_persists_rotation(self):
        self.write_bundle(self.slot, exp=time.time() + 60)
        new_access = _access_token(time.time() + 86400)
        forms = []

        def fake_post_form(url, form):
            forms.append((url, form))
            return 200, {"access_token": new_access,
                         "refresh_token": "rt-2", "id_token": ""}

        stream = RecordingStream()
        status, _ = cs.complete(MODEL, MESSAGES, 64, open_stream=stream,
                                post_form_fn=fake_post_form)
        self.assertEqual(status, 200)
        self.assertEqual(len(forms), 1)
        url, form = forms[0]
        self.assertEqual(url, cs.OAUTH_TOKEN_URL)
        self.assertEqual(form["grant_type"], "refresh_token")
        self.assertEqual(form["refresh_token"], "rt-1")
        self.assertEqual(form["client_id"], cs.OAUTH_CLIENT_ID)
        # The call itself rode the NEW access token.
        self.assertEqual(stream.calls[0][1]["Authorization"],
                         f"Bearer {new_access}")
        # The rotated bundle persisted to the slot at 0600.
        with open(self.slot, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["tokens"]["refresh_token"], "rt-2")
        self.assertEqual(saved["tokens"]["access_token"], new_access)
        self.assertTrue(saved["last_refresh"])
        self.assertEqual(stat.S_IMODE(os.stat(self.slot).st_mode), 0o600)

    def test_fresh_token_never_refreshes(self):
        self.write_bundle(self.slot, exp=time.time() + 86400)

        def no_refresh(url, form):
            raise AssertionError("fresh token triggered a refresh")

        status, _ = cs.complete(MODEL, MESSAGES, 64,
                                open_stream=RecordingStream(),
                                post_form_fn=no_refresh)
        self.assertEqual(status, 200)

    def test_cli_bundle_refresh_persists_to_the_slot_only(self):
        self.write_bundle(self.cli, exp=time.time() + 60)
        new_access = _access_token(time.time() + 86400)

        def fake_post_form(url, form):
            return 200, {"access_token": new_access,
                         "refresh_token": "rt-9"}

        status, _ = cs.complete(
            MODEL, MESSAGES, 64, open_stream=RecordingStream(),
            post_form_fn=fake_post_form)
        self.assertEqual(status, 200)
        self.assertTrue(os.path.exists(self.slot))
        with open(self.cli, encoding="utf-8") as f:
            cli_after = json.load(f)
        self.assertEqual(cli_after["tokens"]["refresh_token"], "rt-1")

    def test_expired_without_refresh_token_fails_closed(self):
        self.write_bundle(self.slot, exp=time.time() - 10, refresh_token="")
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=RecordingStream())
        self.assertIn("sign-in", str(ctx.exception))

    def test_failed_save_leaves_the_live_bundle_untouched(self):
        # save_bundle writes a temp file and renames it over the slot:
        # a failure mid-write must leave the previous bundle -- the
        # one holding the still-valid refresh token -- byte-identical,
        # and must not litter the directory with the temp file.
        access = self.write_bundle(self.slot)
        bundle = cs.load_bundle()
        bundle["refresh_token"] = "rt-rotated"
        with mock.patch.object(cs.json, "dump",
                               side_effect=ValueError("disk died")):
            with self.assertRaises(ValueError):
                cs.save_bundle(bundle)
        with open(self.slot, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["tokens"]["access_token"], access)
        self.assertEqual(saved["tokens"]["refresh_token"], "rt-1")
        self.assertEqual(os.listdir(os.path.dirname(self.slot)),
                         [os.path.basename(self.slot)])


def _nested_access_token(exp, account_id="acct-nested"):
    """A token in the shape OpenAI actually issues: the account id
    nested inside the https://api.openai.com/auth claim object."""
    return _jwt({"exp": exp, "https://api.openai.com/auth": {
        "chatgpt_account_id": account_id,
        "chatgpt_plan_type": "plus"}})


class AccountIdTests(BundleTestCase):

    def test_account_id_decoded_from_access_token_claim(self):
        access = _access_token(time.time() + 86400, account_id="acct-jwt")
        self.write_bundle(self.slot, access=access, account_id="")
        stream = RecordingStream()
        cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(stream.calls[0][1]["ChatGPT-Account-Id"], "acct-jwt")

    def test_account_id_decoded_from_nested_auth_claim(self):
        access = _nested_access_token(time.time() + 86400)
        self.write_bundle(self.slot, access=access, account_id="")
        stream = RecordingStream()
        cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(stream.calls[0][1]["ChatGPT-Account-Id"],
                         "acct-nested")

    def test_account_id_from_top_level_claim_key(self):
        access = _jwt({"exp": time.time() + 86400,
                       "chatgpt_account_id": "acct-top"})
        self.write_bundle(self.slot, access=access, account_id="")
        stream = RecordingStream()
        cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(stream.calls[0][1]["ChatGPT-Account-Id"], "acct-top")

    def test_jwt_claims_round_trip(self):
        token = _jwt({"exp": 1900000000, ACCOUNT_CLAIM: "acct-x"})
        claims = cs.jwt_claims(token)
        self.assertEqual(claims["exp"], 1900000000)
        self.assertEqual(claims[ACCOUNT_CLAIM], "acct-x")
        self.assertEqual(cs.jwt_claims("not-a-jwt"), {})

    def test_no_account_id_anywhere_fails_closed(self):
        self.write_bundle(self.slot, access=_jwt({"exp": time.time() + 86400}),
                          account_id="")
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=RecordingStream())
        self.assertIn("no account id", str(ctx.exception))


class FailClosedTests(BundleTestCase):

    def test_no_bundle_refuses_with_the_sign_in_message(self):
        stream = RecordingStream()
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        message = str(ctx.exception)
        self.assertIn("codex_subscription_login", message)
        self.assertIn("never falls back", message)
        self.assertEqual(stream.calls, [])
        self.assertFalse(cs.is_available())

    def test_unknown_wire_id_refused_before_auth(self):
        with self.assertRaises(HarnessError) as ctx:
            cs.complete("codex-subscription/gpt-9-nope", MESSAGES, 64,
                        open_stream=RecordingStream())
        self.assertIn("no committed Codex subscription model",
                      str(ctx.exception))

    def test_corrupt_bundle_surfaces(self):
        os.makedirs(os.path.dirname(self.slot), exist_ok=True)
        with open(self.slot, "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64, open_stream=RecordingStream())
        self.assertIn("unreadable", str(ctx.exception))

    def test_cli_auth_file_is_an_accepted_source(self):
        self.write_bundle(self.cli)
        self.assertTrue(cs.is_available())
        status, _ = cs.complete(MODEL, MESSAGES, 64,
                                open_stream=RecordingStream())
        self.assertEqual(status, 200)


class ChatIntegrationTests(BundleTestCase):

    def setUp(self):
        super().setUp()
        self.write_bundle(self.slot)
        patcher = mock.patch.object(cs, "_default_open_stream",
                                    RecordingStream())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_chat_dispatches_and_extracts(self):
        status, resp = chat(ExplodingTransport(), "openrouter-key", MODEL,
                            MESSAGES, 128)
        self.assertEqual(status, 200)
        content, _, cost, _ = extract_content_and_cost(resp)
        self.assertEqual(content, "Hello")
        self.assertEqual(cost, 0.0)

    def test_chat_routed_dispatches(self):
        status, resp = chat_routed(ExplodingTransport(), "openrouter-key",
                                   MODEL, MESSAGES, 128)
        self.assertEqual(status, 200)
        self.assertEqual(resp["choices"][0]["message"]["content"], "Hello")

    def test_chat_without_bundle_fails_closed(self):
        os.unlink(self.slot)
        with self.assertRaises(HarnessError):
            chat(ExplodingTransport(), "openrouter-key", MODEL, MESSAGES, 128)

    def test_governed_completion_record_carries_the_cost_basis(self):
        # The shared completion record is what reports are built on:
        # the subscription_quota basis must survive into it, or a
        # quota call is indistinguishable from a free one downstream.
        class _Governor:
            def check_byok(self, model):
                pass

            def preflight(self, prompt, calls):
                return None

            def assert_no_tools(self, payload, model):
                pass

        completion = governed_completion(
            ExplodingTransport(), "openrouter-key", _Governor(), MODEL,
            "Say hello", 128)
        self.assertEqual(completion["content"], "Hello")
        self.assertEqual(completion["cost"], 0.0)
        self.assertEqual(completion["cost_basis"], "subscription_quota")


class RegistrationTests(BundleTestCase):

    def test_namespace_and_registry(self):
        self.assertTrue(is_codex_subscription_id(MODEL))
        self.assertFalse(is_codex_subscription_id("groq/openai/gpt-oss-120b"))
        self.assertEqual(backend_for_model(MODEL), CODEX_SUBSCRIPTION_PROVIDER)
        self.assertIn(CODEX_SUBSCRIPTION_PROVIDER, backend_registry())
        route = route_for_model(MODEL)
        self.assertEqual(route.provider, CODEX_SUBSCRIPTION_PROVIDER)
        self.assertEqual(route.wire_model, MODEL)

    def test_default_pool_ids_all_resolve(self):
        for model_id in DEFAULT_CODEX_SUBSCRIPTION_POOL:
            self.assertIn(cs.wire_model(model_id),
                          cs.DEFAULT_CODEX_WIRE_MODELS)

    def test_governor_pricing_is_local_and_fail_closed(self):
        governor = SpendGovernor(
            ExplodingTransport(), "key",
            byok_prefixes_path=os.path.join(self.dir, "byok.txt"))
        self.assertEqual(governor.fetch_pricing([MODEL]), {MODEL: (0.0, 0.0)})
        with self.assertRaises(HarnessError):
            governor.fetch_pricing(["codex-subscription/gpt-9-nope"])

    def test_subscription_ids_are_not_free_to_the_governor(self):
        # Pricing a subscription call costs 0.0 in spend terms, but the
        # free predicate must not classify quota-backed calls as free:
        # every free-only / BYOK path reads is_free.
        governor = SpendGovernor(
            ExplodingTransport(), "key",
            byok_prefixes_path=os.path.join(self.dir, "byok.txt"))
        self.assertFalse(governor.is_free(MODEL))
        self.assertEqual(governor.fetch_pricing([MODEL]),
                         {MODEL: (0.0, 0.0)})

    def test_direct_offer_rates_skip_ids_the_override_excludes(self):
        # An operator running a narrower committed list must still get
        # a settings load: excluded default ids have no rate and are
        # never pooled, instead of raising out of the rate table.
        os.environ[cs.MODELS_ENV] = "gpt-5.4"
        rates = config._direct_offer_rates()
        self.assertEqual(rates[MODEL],
                         cs.subscription_shadow_price(MODEL))
        self.assertNotIn("codex-subscription/gpt-5.1-codex", rates)

    def test_codex_preset_loads_subscription_pools(self):
        with mock.patch.object(config, "CONFIG_DIR", self.dir):
            settings = config.load_settings(
                overrides={"model_preset": "codex"})
        self.assertTrue(settings.apply_pool)
        self.assertTrue(all(is_codex_subscription_id(m)
                            for m in settings.apply_pool))
        self.assertEqual(settings.judge,
                         "codex-subscription/gpt-5.4")
        self.assertEqual(settings.model_preset, "codex")

    def test_codex_preset_conflicts_with_use_meta_fail_closed(self):
        # The two switches name different billing sources; the Meta
        # branch must not silently win over the codex preset.
        with mock.patch.object(config, "CONFIG_DIR", self.dir):
            with self.assertRaises(HarnessError) as ctx:
                config.load_settings(overrides={
                    "model_preset": "codex", "use_meta": True,
                    "meta_key": "meta-key"})
        self.assertIn("cannot be combined", str(ctx.exception))

    def test_unknown_preset_still_fails_closed(self):
        with mock.patch.object(config, "CONFIG_DIR", self.dir):
            with self.assertRaises(HarnessError):
                config.load_settings(overrides={"model_preset": "bogus"})


class PresetWiringTests(BundleTestCase):
    """The codex preset must hold end to end: tier ladders and session
    initialization included, not just the load_settings pools."""

    def test_tier_ladders_are_subscription_only_under_the_preset(self):
        import types
        from harness.sliding_scale import (preset_model_ladder,
                                           tier_model_ladder)
        settings = types.SimpleNamespace(model_preset="codex")
        for tier in (0, 1, 2):
            ladder = preset_model_ladder(tier, settings=settings)
            self.assertTrue(ladder)
            self.assertTrue(all(is_codex_subscription_id(m)
                                for m in ladder))
            self.assertEqual(tier_model_ladder(tier, settings=settings),
                             ladder)
        self.assertEqual(preset_model_ladder(2, settings=settings)[0],
                         "codex-subscription/gpt-5.4")

    def test_no_preset_no_ladder_override(self):
        import types
        from harness.sliding_scale import preset_model_ladder
        self.assertIsNone(preset_model_ladder(
            0, settings=types.SimpleNamespace(model_preset="")))
        self.assertIsNone(preset_model_ladder(0, settings=None))

    def test_governor_for_codex_preset_needs_no_openrouter_key(self):
        from harness import session
        with mock.patch.object(config, "CONFIG_DIR", self.dir):
            settings = config.load_settings(
                overrides={"model_preset": "codex"})
        with mock.patch.object(session, "resolve_api_key",
                               return_value="") as resolve:
            api_key, governor = session.governor_for(settings)
        # The subscription branch returns before any OpenRouter key
        # resolution or verification: a subscription-only operator
        # with no OpenRouter key gets a session governor.
        resolve.assert_not_called()
        self.assertEqual(api_key, "")
        self.assertEqual(governor.key_info["label"], "codex-subscription")
        self.assertEqual(governor.max_cost, settings.max_cost)
        # An explicit override is honored on the same branch.
        _, governor2 = session.governor_for(settings,
                                            max_cost_override=0.5)
        self.assertEqual(governor2.max_cost, 0.5)


class LoginHelperTests(BundleTestCase):

    def _login_module(self):
        from scripts import codex_subscription_login
        return codex_subscription_login

    def test_pkce_challenge_matches_verifier(self):
        login = self._login_module()
        verifier, challenge = login.generate_pkce()
        import hashlib
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        expected = base64.urlsafe_b64encode(digest) \
            .decode("ascii").rstrip("=")
        self.assertEqual(challenge, expected)

    def test_authorize_url_carries_the_flow(self):
        login = self._login_module()
        url = login.build_authorize_url("state-1", "challenge-1")
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "auth.openai.com")
        self.assertEqual(params["client_id"], [cs.OAUTH_CLIENT_ID])
        self.assertEqual(params["redirect_uri"], [cs.OAUTH_REDIRECT_URI])
        self.assertEqual(params["scope"], [cs.OAUTH_SCOPES])
        self.assertEqual(params["code_challenge"], ["challenge-1"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertEqual(params["state"], ["state-1"])

    def test_exchange_code_builds_a_bundle(self):
        login = self._login_module()
        id_token = _jwt({ACCOUNT_CLAIM: "acct-login"})
        seen = []

        def fake_post_form(url, form):
            seen.append((url, form))
            return 200, {"access_token": _jwt({"exp": time.time() + 3600}),
                         "refresh_token": "rt-login",
                         "id_token": id_token}

        bundle = login.exchange_code("code-1", "verifier-1",
                                     post_form_fn=fake_post_form)
        url, form = seen[0]
        self.assertEqual(url, cs.OAUTH_TOKEN_URL)
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["code"], "code-1")
        self.assertEqual(form["code_verifier"], "verifier-1")
        self.assertEqual(form["redirect_uri"], cs.OAUTH_REDIRECT_URI)
        self.assertEqual(cs.account_id_for(bundle), "acct-login")
        # And the bundle saves at 0600 in the Codex CLI shape.
        cs.save_bundle(bundle)
        with open(self.slot, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["tokens"]["refresh_token"], "rt-login")
        self.assertEqual(stat.S_IMODE(os.stat(self.slot).st_mode), 0o600)

    def test_exchange_code_accepts_the_nested_claim_shape(self):
        # The login P1's repro: the token endpoint's id_token carries
        # the account id nested in the auth claim (the shape OpenAI
        # issues), and there is no preexisting account id anywhere --
        # the exchange must still install the bundle.
        login = self._login_module()
        id_token = _nested_access_token(time.time() + 3600)

        def fake_post_form(url, form):
            return 200, {"access_token": _jwt({"exp": time.time() + 3600}),
                         "refresh_token": "rt-login",
                         "id_token": id_token}

        bundle = login.exchange_code("code-1", "verifier-1",
                                     post_form_fn=fake_post_form)
        self.assertEqual(cs.account_id_for(bundle), "acct-nested")

    def test_exchange_code_requires_a_refresh_token(self):
        # Without a refresh token the bundle dies with the access
        # token; the sign-in must refuse it up front instead of
        # promising automatic refresh it cannot deliver.
        login = self._login_module()
        id_token = _jwt({ACCOUNT_CLAIM: "acct-login"})

        def fake_post_form(url, form):
            return 200, {"access_token": _jwt({"exp": time.time() + 3600}),
                         "id_token": id_token}

        with self.assertRaises(HarnessError) as ctx:
            login.exchange_code("code-1", "verifier-1",
                                post_form_fn=fake_post_form)
        self.assertIn("no refresh token", str(ctx.exception))

    @staticmethod
    def _free_port():
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def _serve_callback(self, login, port, state="expected-state"):
        outcome = {}

        def serve():
            try:
                outcome["code"] = login.wait_for_callback(
                    state, port=port, timeout=15)
                outcome["result"] = "accepted"
            except HarnessError as exc:
                outcome["result"] = str(exc)

        thread = threading.Thread(target=serve)
        thread.start()
        return thread, outcome

    def _get_until_served(self, url, deadline_s=10):
        deadline = time.time() + deadline_s
        while time.time() < deadline:
            try:
                return urllib.request.urlopen(url, timeout=2)
            except urllib.error.HTTPError as exc:
                return exc
            except Exception:
                time.sleep(0.1)
        raise AssertionError(f"listener never answered {url}")

    def test_callback_state_mismatch_is_refused(self):
        login = self._login_module()
        port = self._free_port()
        thread, outcome = self._serve_callback(login, port)
        reply = self._get_until_served(
            f"http://127.0.0.1:{port}/auth/callback"
            "?code=x&state=wrong-state")
        reply.close()
        thread.join(20)
        self.assertIn("state mismatch", outcome.get("result", ""))

    def test_callback_survives_a_stray_request(self):
        # A browser asks for /favicon.ico before (or instead of) the
        # callback: the listener must keep waiting, not report a
        # timeout the moment any request arrives.
        login = self._login_module()
        port = self._free_port()
        thread, outcome = self._serve_callback(login, port)
        stray = self._get_until_served(f"http://127.0.0.1:{port}/favicon.ico")
        self.addCleanup(stray.close)
        self.assertEqual(stray.code, 404)
        self.assertTrue(thread.is_alive())
        reply = self._get_until_served(
            f"http://127.0.0.1:{port}/auth/callback"
            "?code=code-9&state=expected-state")
        reply.close()
        thread.join(20)
        self.assertEqual(outcome.get("code"), "code-9")


class CoverageCompletionTests(BundleTestCase):
    """The remaining backend branches, driven hermetically: the real
    form poster and stream opener with urlopen faked, malformed bundle
    shapes, and the SSE assembler's less-travelled lines."""

    def setUp(self):
        super().setUp()
        self.write_bundle(self.slot)

    def test_env_override_accepts_namespaced_ids(self):
        os.environ[cs.MODELS_ENV] = "codex-subscription/gpt-5.4, gpt-5.2"
        self.assertEqual(cs.available_wire_models(),
                         ["gpt-5.4", "gpt-5.2"])

    def test_non_dict_bundle_file_is_no_bundle(self):
        os.makedirs(os.path.dirname(self.slot), exist_ok=True)
        with open(self.slot, "w", encoding="utf-8") as f:
            json.dump(["not", "a", "bundle"], f)
        self.assertIsNone(cs.load_bundle())
        self.assertFalse(cs.is_available())

    def test_bundle_without_an_access_token_is_no_bundle(self):
        os.makedirs(os.path.dirname(self.slot), exist_ok=True)
        with open(self.slot, "w", encoding="utf-8") as f:
            json.dump({"tokens": {"refresh_token": "rt-1"}}, f)
        self.assertIsNone(cs.load_bundle())

    def test_corrupt_bundle_makes_is_available_false(self):
        os.makedirs(os.path.dirname(self.slot), exist_ok=True)
        with open(self.slot, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertFalse(cs.is_available())

    def test_save_failure_with_unlink_failure_still_raises_the_write(self):
        self.write_bundle(self.slot)
        bundle = cs.load_bundle()
        with mock.patch.object(cs.json, "dump",
                               side_effect=ValueError("disk died")), \
                mock.patch.object(cs.os, "unlink",
                                  side_effect=OSError("stuck")):
            with self.assertRaises(ValueError):
                cs.save_bundle(bundle)

    def test_jwt_claims_reject_malformed_tokens(self):
        self.assertEqual(cs.jwt_claims("only.two"), {})
        bad_payload = base64.urlsafe_b64encode(b"\xff\xfe not json") \
            .decode("ascii").rstrip("=")
        self.assertEqual(cs.jwt_claims(f"aaa.{bad_payload}.sig"), {})
        list_payload = base64.urlsafe_b64encode(b"[1, 2]") \
            .decode("ascii").rstrip("=")
        self.assertEqual(cs.jwt_claims(f"aaa.{list_payload}.sig"), {})

    def test_token_expiry_unreadable_shapes(self):
        self.assertIsNone(cs.token_expiry(
            {"access_token": _jwt({"sub": "x"})}))
        self.assertIsNone(cs.token_expiry(
            {"access_token": _jwt({"exp": True})}))
        self.assertIsNone(cs.token_expiry({"access_token": ""}))
        self.assertEqual(cs.token_expiry(
            {"access_token": _jwt({"exp": 1900000000})}), 1900000000.0)

    def test_post_form_success_and_http_error_shapes(self):
        import io

        class _Resp:
            status = 200

            def read(self):
                return b'{"access_token": "tok"}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch("urllib.request.urlopen",
                        return_value=_Resp()) as opened:
            status, data = cs.post_form(
                "https://auth.example/token", {"grant_type": "x"})
        self.assertEqual((status, data), (200, {"access_token": "tok"}))
        request = opened.call_args[0][0]
        self.assertEqual(request.headers["Content-type"],
                         "application/x-www-form-urlencoded")

        def _raise_json(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://auth.example/token", 400, "bad", None,
                io.BytesIO(b'{"error": "invalid_grant"}'))

        with mock.patch("urllib.request.urlopen", _raise_json):
            status, data = cs.post_form(
                "https://auth.example/token", {"grant_type": "x"})
        self.assertEqual((status, data), (400, {"error": "invalid_grant"}))

        def _raise_text(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://auth.example/token", 500, "oops", None,
                io.BytesIO(b"raw failure"))

        with mock.patch("urllib.request.urlopen", _raise_text):
            status, data = cs.post_form(
                "https://auth.example/token", {"grant_type": "x"})
        self.assertEqual(status, 500)
        self.assertEqual(data["error"]["message"], "raw failure")

    def test_refresh_failure_surfaces(self):
        self.write_bundle(self.slot, exp=time.time() + 60)

        def fake_post_form(url, form):
            return 401, {"error": "invalid_grant"}

        with self.assertRaises(HarnessError) as ctx:
            cs.complete(MODEL, MESSAGES, 64,
                        open_stream=RecordingStream(),
                        post_form_fn=fake_post_form)
        self.assertIn("refresh failed", str(ctx.exception))

    def test_message_text_and_non_dict_message_shapes(self):
        payload = cs.build_payload(MODEL, [
            "not-a-dict",
            {"role": "user", "content": None},
            {"role": "user", "content": 123},
            {"role": "system", "content": ""},
        ], 64)
        self.assertEqual(payload["input"], [
            {"role": "user",
             "content": [{"type": "input_text", "text": ""}]},
            {"role": "user",
             "content": [{"type": "input_text", "text": "123"}]},
        ])
        self.assertEqual(payload["instructions"], "")

    def test_sse_bytes_and_junk_lines_are_tolerated(self):
        raw = [
            b"event: ping",
            b"data: [DONE]",
            b"data: {not json",
            b"data: " + json.dumps(
                {"type": "response.output_text.delta",
                 "delta": "Hi"}).encode("utf-8"),
            b"data: " + json.dumps(_completed_event()).encode("utf-8"),
        ]
        stream = RecordingStream(lines=raw)
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(status, 200)
        self.assertEqual(resp["choices"][0]["message"]["content"], "Hi")

    def test_output_text_done_is_a_text_source(self):
        stream = RecordingStream(lines=_sse_lines([
            {"type": "response.output_text.done", "text": "Done text"},
            _completed_event(),
        ]))
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(resp["choices"][0]["message"]["content"],
                         "Done text")

    def test_default_stream_opener_success_and_http_error(self):
        import io
        self.write_bundle(self.slot)
        body = "\n".join(_hello_lines()).encode("utf-8")

        class _Resp:
            status = 200

            def read(self):
                return body

        with mock.patch("urllib.request.urlopen", return_value=_Resp()):
            status, resp = cs.complete(MODEL, MESSAGES, 64)
        self.assertEqual(status, 200)
        self.assertEqual(resp["choices"][0]["message"]["content"], "Hello")

        def _raise(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://chatgpt.com/backend-api/codex/responses",
                429, "slow", None,
                io.BytesIO(b'{"error": {"message": "quota"}}'))

        with mock.patch("urllib.request.urlopen", _raise):
            status, resp = cs.complete(MODEL, MESSAGES, 64)
        self.assertEqual(status, 429)
        self.assertEqual(resp["error"]["message"], "quota")

    def test_http_error_with_a_non_json_body(self):
        stream = RecordingStream(status=500, lines=["plain failure text"])
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(status, 500)
        self.assertEqual(resp["error"]["message"], "plain failure text")

    def test_completed_output_skips_non_dict_items(self):
        event = _completed_event()
        event["response"]["output"] = [
            "not-a-dict",
            {"type": "message", "content": [
                {"type": "output_text", "text": "Kept"}]},
        ]
        stream = RecordingStream(lines=_sse_lines([event]))
        status, resp = cs.complete(MODEL, MESSAGES, 64, open_stream=stream)
        self.assertEqual(resp["choices"][0]["message"]["content"], "Kept")


class RoutingPriorityTests(unittest.TestCase):
    """The owner's routing-priority policy: shadow price for ranking,
    (0.0, 0.0) / subscription_quota for spend, never free admission."""

    MAPPED = "codex-subscription/gpt-5.1-codex"
    UNMAPPED = "codex-subscription/gpt-5.4"

    def _rank_env(self, value):
        env = dict(os.environ)
        if value is None:
            env.pop(config.CODEX_SUBSCRIPTION_RANK_ENV, None)
        else:
            env[config.CODEX_SUBSCRIPTION_RANK_ENV] = value
        return mock.patch.dict(os.environ, env, clear=True)

    @staticmethod
    def _blended(rate):
        in_tok, out_tok = config.DIRECT_POOL_WORKLOAD
        return in_tok * rate[0] + out_tok * rate[1]

    def test_default_mode_shadow_is_the_api_equivalent_price(self):
        with self._rank_env(None):
            self.assertEqual(cs.subscription_rank_mode(), "api_equivalent")
            self.assertEqual(cs.subscription_shadow_price(self.MAPPED),
                             (1.25e-6, 1.0e-5))
            self.assertEqual(
                cs.subscription_shadow_price(
                    "codex-subscription/gpt-5.1-codex-mini"),
                (0.25e-6, 2.0e-6))

    def test_unmapped_model_gets_the_conservative_default_never_zero(self):
        with self._rank_env(None):
            shadow = cs.subscription_shadow_price(self.UNMAPPED)
            self.assertEqual(
                shadow, config.CODEX_SUBSCRIPTION_DEFAULT_SHADOW_PRICE)
            self.assertNotEqual(shadow, (0.0, 0.0))
            for _, prompt, completion in (
                    config.CODEX_SUBSCRIPTION_API_EQUIVALENTS.values()):
                self.assertGreaterEqual(shadow[0], prompt)
                self.assertGreaterEqual(shadow[1], completion)

    def test_free_mode_shadow_is_zero(self):
        with self._rank_env("free"):
            self.assertEqual(cs.subscription_rank_mode(), "free")
            self.assertEqual(cs.subscription_shadow_price(self.MAPPED),
                             (0.0, 0.0))
            self.assertEqual(cs.subscription_shadow_price(self.UNMAPPED),
                             (0.0, 0.0))

    def test_unrecognized_mode_value_resolves_to_the_default(self):
        with self._rank_env("bogus"):
            self.assertEqual(cs.subscription_rank_mode(), "api_equivalent")
            self.assertNotEqual(cs.subscription_shadow_price(self.MAPPED),
                                (0.0, 0.0))

    def test_shadow_price_unknown_wire_id_fails_closed(self):
        with self._rank_env(None):
            with self.assertRaises(HarnessError):
                cs.subscription_shadow_price("codex-subscription/gpt-9-nope")

    def test_default_ranking_below_free_and_comparable_to_equivalent(self):
        zero_id = "groq/openai/gpt-oss-20b"
        real_rates = config._direct_offer_rates

        def rates_with_zero_candidate():
            rates = real_rates()
            rates[zero_id] = (0.0, 0.0)
            return rates

        with self._rank_env(None), mock.patch.object(
                config, "_direct_offer_rates", rates_with_zero_candidate):
            pool = config.direct_backend_pool(
                groq_key="g", codex_subscription=True)
        # Below genuinely-free capacity: the $0 candidate ranks first.
        self.assertLess(pool.index(zero_id), pool.index(self.MAPPED))
        # Comparable to its API equivalent: the blended ranking cost IS
        # the blended cost of the equivalent's published API rates.
        _, eq_prompt, eq_completion = (
            config.CODEX_SUBSCRIPTION_API_EQUIVALENTS["gpt-5.1-codex"])
        self.assertEqual(
            self._blended(cs.subscription_shadow_price(self.MAPPED)),
            self._blended((eq_prompt, eq_completion)))
        self.assertGreater(
            self._blended(cs.subscription_shadow_price(self.MAPPED)), 0.0)

    def test_free_mode_ranks_the_tier_at_zero_in_the_pool(self):
        with self._rank_env("free"):
            pool = config.direct_backend_pool(
                groq_key="g", codex_subscription=True)
            rates = config._direct_offer_rates()
        self.assertEqual(rates[self.MAPPED], (0.0, 0.0))
        groq_positions = [i for i, m in enumerate(pool)
                          if m.startswith("groq/")]
        sub_positions = [i for i, m in enumerate(pool)
                         if is_codex_subscription_id(m)]
        self.assertTrue(sub_positions and groq_positions)
        self.assertLess(max(sub_positions), min(groq_positions))

    def test_tier_joins_the_local_pool_only_with_presence(self):
        with self._rank_env(None):
            without = config.laptop_local_pool()
            with_tier = config.laptop_local_pool(codex_subscription=True)
        self.assertFalse(any(is_codex_subscription_id(m) for m in without))
        direct_half = with_tier[:len(with_tier) - len(config.FREE_APPLY_POOL)]
        self.assertTrue(any(is_codex_subscription_id(m)
                            for m in direct_half))
        self.assertEqual(with_tier[len(direct_half):],
                         list(config.FREE_APPLY_POOL))

    def test_spend_accounting_is_unchanged_in_both_modes(self):
        for value in (None, "free"):
            with self._rank_env(value):
                governor = SpendGovernor(
                    ExplodingTransport(), "key",
                    byok_prefixes_path=os.path.join(
                        tempfile.mkdtemp(), "byok.txt"))
                self.assertEqual(governor.fetch_pricing([MODEL]),
                                 {MODEL: (0.0, 0.0)})

    def test_free_ladder_admission_excludes_the_tier_in_both_modes(self):
        from harness.availability import is_free_model
        free_ids = (set(config.FREE_PANEL_POOL) | {config.FREE_JUDGE}
                    | set(config.FREE_APPLY_POOL)
                    | set(config.SPECIALIST_POOL_FREE)
                    | set(config.ESCALATION_POOL_FREE))
        for value in (None, "free"):
            with self._rank_env(value):
                self.assertFalse(any(is_codex_subscription_id(m)
                                     for m in free_ids))
                self.assertFalse(is_free_model(MODEL))


if __name__ == "__main__":
    unittest.main()
