"""Codex subscription backend: spend a ChatGPT subscription, not API tokens.

A model reaches this backend only when it is named by its Harness
namespace id (``codex-subscription/<wire>``) and that wire id is in the
committed model list (``DEFAULT_CODEX_WIRE_MODELS``, owned by
``harness/config.py`` alongside the tier's other committed constants
and imported below). Every other model stays on its existing
provider. An id carrying the ``codex-subscription/`` prefix but no
committed wire id fails closed: the prefix claims the lane, and an
unlisted model must never be routed on a guess.

Billing honesty: calls through this backend carry NO per-token price --
not because they are free, but because they draw on the operator's
ChatGPT subscription (Plus/Pro) Codex usage quota. They are therefore
never admitted to any free pool, free preset, or $0 claim. Usage records
carry ``cost: 0.0`` with ``cost_basis="subscription_quota"`` so reports
can always tell a subscription-quota call from a genuinely free one.

Routing priority is a separate, deliberate policy (the owner's
free-vs-API-cost-equivalent choice): cheapest-capable ranking prices
this tier at a shadow price -- by default the Platform API price of the
model's closest API sibling (``api_equivalent`` mode), so the tier
ranks below genuinely-free capacity and the shared quota is preserved;
``HARNESS_CODEX_SUBSCRIPTION_RANK=free`` ranks it at 0 when the owner
wants the quota spent first. See ``subscription_shadow_price`` and the
policy block in ``harness/config.py``. The shadow price is a ranking
input only: it never changes spend accounting and never admits these
ids to the free ladder.

Protocol (OpenAI's Codex backend, Dec 2026):

- ``POST https://chatgpt.com/backend-api/codex/responses`` -- the
  Responses API, not Chat Completions. ``stream`` MUST be true (the
  server rejects ``stream: false`` with HTTP 400) and the answer is
  assembled from SSE events. ``store`` is always false.
- Auth is OAuth 2.0 (Authorization Code + PKCE) against
  ``https://auth.openai.com`` with the Codex CLI's public client id --
  the same sign-in Zed and OpenClaw use for personal subscription use.
  The token bundle is read from the Harness slot
  (``~/.config/harness/codex-subscription.json``, written by
  ``scripts/codex_subscription_login.py``) or from the Codex CLI's own
  ``~/.codex/auth.json`` (written by ``codex login``). A bundle near
  expiry is refreshed proactively and the rotated bundle is persisted
  back to the Harness slot (0600).
- Fail closed: with no usable bundle the backend refuses with the
  sign-in message. It never falls back to any paid route -- a
  subscription id can only ever be served by the subscription.

This module cannot ride ``harness.chat``'s JSON transport (the endpoint
is streaming-only), so it takes an injectable stream opener; the tests
drive it with fakes and no test touches the network.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import (
    CODEX_CLI_AUTH_FILE,
    CODEX_SUBSCRIPTION_MODEL_PREFIX,
    CODEX_SUBSCRIPTION_RESPONSES_URL,
    CODEX_SUBSCRIPTION_SLOT_FILE,
    DEFAULT_CODEX_WIRE_MODELS,
)
from .errors import HarnessError

#: OAuth surface (auth.openai.com) and the Codex CLI's public client id.
OAUTH_AUTHORIZE_URL = "https://auth.openai.com/oauth/authorize"
OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
OAUTH_REDIRECT_URI = "http://localhost:1455/auth/callback"
OAUTH_SCOPES = "openid profile email offline_access"

#: Env override for the committed wire-model list (comma-separated wire
#: ids or full namespaced ids). Read at dispatch time, never at import.
MODELS_ENV = "HARNESS_CODEX_SUBSCRIPTION_MODELS"

#: The committed Codex-family wire models live in harness/config.py
#: (DEFAULT_CODEX_WIRE_MODELS, imported above) -- one source of truth
#: shared with the namespaced preset pool, which is derived from it.
#: No pricing is attached to any of them: the cost basis is the
#: subscription quota, never a per-token rate, invented or otherwise.

#: Refresh the access token when it expires within this window.
REFRESH_WINDOW_SECONDS = 300

#: The one refusal every missing/expired-credential path raises.
SIGN_IN_MESSAGE = (
    "Codex subscription sign-in missing or expired: run "
    "scripts/codex_subscription_login.py (or `codex login` with the "
    "Codex CLI) once to install a token bundle at "
    "~/.config/harness/codex-subscription.json or ~/.codex/auth.json. "
    "The codex-subscription backend never falls back to a paid route.")

#: The account id rides the token's auth claim. OpenAI issues it
#: NESTED -- {"https://api.openai.com/auth": {"chatgpt_account_id":
#: ...}} -- so the nested object is the primary read; the flattened
#: dotted key is a fallback for tokens that carry it in that shape.
_ACCOUNT_ID_AUTH_CLAIM = "https://api.openai.com/auth"
_ACCOUNT_ID_CLAIM = "https://api.openai.com/auth.chatgpt_account_id"

_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


# ---- model list -----------------------------------------------------------


def available_wire_models():
    """The committed Codex wire ids, with the env override applied."""
    raw = os.environ.get(MODELS_ENV, "").strip()
    if not raw:
        return list(DEFAULT_CODEX_WIRE_MODELS)
    models = []
    for part in raw.split(","):
        part = part.strip()
        if part.startswith(CODEX_SUBSCRIPTION_MODEL_PREFIX):
            part = part[len(CODEX_SUBSCRIPTION_MODEL_PREFIX):]
        if part:
            models.append(part)
    return models or list(DEFAULT_CODEX_WIRE_MODELS)


def wire_model(model):
    """The Codex wire id for a namespaced id, else raise (fail closed).

    An unknown wire id under the known prefix is refused -- the prefix
    claims the lane, so falling back to another provider would silently
    move a pinned model onto per-token billing.
    """
    if isinstance(model, str) and model.startswith(
            CODEX_SUBSCRIPTION_MODEL_PREFIX):
        wire = model[len(CODEX_SUBSCRIPTION_MODEL_PREFIX):]
        if wire in available_wire_models():
            return wire
    raise HarnessError(
        f"model '{model}' names no committed Codex subscription model; "
        f"committed wire ids: {', '.join(available_wire_models())} "
        f"(override with ${MODELS_ENV})")


def subscription_price(model):
    """The governor price for a subscription id: (0.0, 0.0) per token.

    This is a marginal-cost statement, not a free-tier price: the call
    draws the subscription's Codex quota instead of a metered API
    balance. It exists so the governor never looks a subscription id up
    in the OpenRouter catalog (where it does not exist); free-pool and
    free-preset admission work from committed $0 offers and catalogs,
    which never list these ids.
    """
    wire_model(model)
    return (0.0, 0.0)


def subscription_rank_mode():
    """The routing-priority mode for the subscription tier.

    Reads ``HARNESS_CODEX_SUBSCRIPTION_RANK`` at call time. The default
    (and the resolution of any unrecognized value) is
    ``api_equivalent``: an unknown switch position must never silently
    rank the tier as free.
    """
    from .config import (CODEX_SUBSCRIPTION_RANK_DEFAULT,
                         CODEX_SUBSCRIPTION_RANK_ENV,
                         CODEX_SUBSCRIPTION_RANK_FREE)
    raw = os.environ.get(CODEX_SUBSCRIPTION_RANK_ENV, "").strip().lower()
    if raw == CODEX_SUBSCRIPTION_RANK_FREE:
        return CODEX_SUBSCRIPTION_RANK_FREE
    return CODEX_SUBSCRIPTION_RANK_DEFAULT


def subscription_shadow_price(model):
    """The RANKING-ONLY per-token price for a subscription id.

    Cheapest-capable ordering consumes this; spend accounting never
    does (it keeps subscription_price's (0.0, 0.0) /
    cost_basis="subscription_quota"). In ``api_equivalent`` mode the
    shadow is the Platform API price of the model's closest API sibling
    (config.CODEX_SUBSCRIPTION_API_EQUIVALENTS), or the conservative
    configured default for an unmapped model -- never 0, so the tier
    ranks below genuinely-free ($0 committed) capacity and competes
    fairly with paid API routes. In ``free`` mode the shadow is
    (0.0, 0.0): the owner has chosen to spend the quota first.
    """
    from .config import (CODEX_SUBSCRIPTION_API_EQUIVALENTS,
                         CODEX_SUBSCRIPTION_DEFAULT_SHADOW_PRICE,
                         CODEX_SUBSCRIPTION_RANK_FREE)
    wire = wire_model(model)
    if subscription_rank_mode() == CODEX_SUBSCRIPTION_RANK_FREE:
        return (0.0, 0.0)
    equivalent = CODEX_SUBSCRIPTION_API_EQUIVALENTS.get(wire)
    if equivalent is not None:
        return (equivalent[1], equivalent[2])
    return CODEX_SUBSCRIPTION_DEFAULT_SHADOW_PRICE


# ---- token bundle ---------------------------------------------------------


def bundle_paths():
    """Token bundle locations, Harness slot first, Codex CLI second."""
    return [CODEX_SUBSCRIPTION_SLOT_FILE, CODEX_CLI_AUTH_FILE]


def bundle_present():
    """Presence only: a bundle file exists at either location.

    Pool assembly gates on this (the same presence-only rule the API-key
    backends use). Presence says nothing about validity: load_bundle
    returns None when no file holds a bundle and raises on a corrupt
    one, and ensure_bundle is the dispatch gate -- it refreshes a
    near-expiry bundle and raises the sign-in message when no usable
    bundle (or no account id) can be established.
    """
    return any(os.path.exists(path) for path in bundle_paths())


def _normalize_bundle(data, source_path):
    """One bundle shape out of the Codex CLI / slot file shapes."""
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) \
        else data
    access = tokens.get("access_token")
    if not access:
        return None
    return {
        "access_token": access,
        "refresh_token": tokens.get("refresh_token") or "",
        "id_token": tokens.get("id_token") or "",
        "account_id": tokens.get("account_id") or "",
        "last_refresh": data.get("last_refresh") or "",
        "source_path": source_path,
    }


def load_bundle():
    """The installed token bundle, or None when no file holds one.

    A file that exists but cannot be parsed raises: a corrupt bundle is
    an operator error to surface, not a missing sign-in to paper over.
    """
    for path in bundle_paths():
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            raise HarnessError(
                f"Codex subscription token bundle at {path} is unreadable "
                f"({exc}); re-run scripts/codex_subscription_login.py to "
                "replace it.") from exc
        bundle = _normalize_bundle(data, path)
        if bundle is not None:
            return bundle
    return None


def save_bundle(bundle, path=None):
    """Persist a bundle to the Harness slot (0600), Codex CLI shape."""
    path = path or CODEX_SUBSCRIPTION_SLOT_FILE
    payload = {
        "tokens": {
            "access_token": bundle.get("access_token") or "",
            "refresh_token": bundle.get("refresh_token") or "",
            "id_token": bundle.get("id_token") or "",
            "account_id": bundle.get("account_id") or "",
        },
        "last_refresh": bundle.get("last_refresh") or "",
    }
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    # Write a 0600 temp file in the same directory and rename it over
    # the target. Truncating the live file in place could leave a
    # partial bundle behind on a crash or a concurrent write -- and
    # the rotated refresh token it holds is the operator's only way
    # back in -- and would keep any pre-existing looser mode until a
    # later chmod. The rename is atomic and the mode is set before the
    # file ever appears at the target path.
    fd, tmp_path = tempfile.mkstemp(dir=directory or ".",
                                    prefix=".codex-subscription-",
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def jwt_claims(token):
    """The claims of a JWT, decoded without signature verification.

    Only used to read routing metadata (account id, expiry) off a token
    the operator's own sign-in produced; the server remains the sole
    authority on whether the token is accepted.
    """
    if not token or token.count(".") != 2:
        return {}
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        claims = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _account_id_from_claims(claims):
    """The account id out of one token's claims, in either issued shape."""
    auth = claims.get(_ACCOUNT_ID_AUTH_CLAIM)
    if isinstance(auth, dict):
        account_id = auth.get("chatgpt_account_id")
        if account_id:
            return str(account_id)
    account_id = claims.get(_ACCOUNT_ID_CLAIM) \
        or claims.get("chatgpt_account_id")
    return str(account_id) if account_id else ""


def account_id_for(bundle):
    """The ChatGPT account id: bundle field, else the JWT claim."""
    if bundle.get("account_id"):
        return bundle["account_id"]
    for token in (bundle.get("access_token"), bundle.get("id_token")):
        account_id = _account_id_from_claims(jwt_claims(token or ""))
        if account_id:
            return account_id
    return ""


def token_expiry(bundle):
    """The access token's exp (epoch seconds), or None if unreadable."""
    exp = jwt_claims(bundle.get("access_token") or "").get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        return float(exp)
    return None


def is_available():
    """True when a token bundle is installed (shape only, no network)."""
    try:
        return load_bundle() is not None
    except HarnessError:
        return False


# ---- OAuth token endpoint -------------------------------------------------


def post_form(url, form, timeout=30):
    """POST a form to an OAuth endpoint; returns (status, parsed JSON)."""
    body = urllib.parse.urlencode(form).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": {"message": raw}}


def bundle_from_token_response(data, prior=None):
    """A bundle out of a token-endpoint response, carrying rotation."""
    prior = prior or {}
    bundle = {
        "access_token": data.get("access_token") or "",
        "refresh_token": (data.get("refresh_token")
                          or prior.get("refresh_token") or ""),
        "id_token": data.get("id_token") or prior.get("id_token") or "",
        "account_id": prior.get("account_id") or "",
        "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_path": prior.get("source_path") or "",
    }
    bundle["account_id"] = account_id_for(bundle)
    return bundle


def refresh_bundle(bundle, *, post_form_fn=None):
    """Exchange the refresh token for a fresh bundle and persist it.

    The rotated bundle always lands in the Harness slot (0600), even
    when the source bundle came from the Codex CLI's file -- the CLI's
    own file is never overwritten by Harness.
    """
    post_form_fn = post_form_fn or post_form
    if not bundle.get("refresh_token"):
        raise HarnessError(SIGN_IN_MESSAGE)
    status, data = post_form_fn(OAUTH_TOKEN_URL, {
        "grant_type": "refresh_token",
        "refresh_token": bundle["refresh_token"],
        "client_id": OAUTH_CLIENT_ID,
    })
    if status != 200 or not isinstance(data, dict) \
            or not data.get("access_token"):
        raise HarnessError(
            f"Codex subscription token refresh failed (HTTP {status}); "
            + SIGN_IN_MESSAGE)
    fresh = bundle_from_token_response(data, prior=bundle)
    save_bundle(fresh)
    return fresh


def ensure_bundle(*, post_form_fn=None, now=None):
    """A usable bundle: loaded, refreshed when near expiry, else raise.

    Fails closed with the sign-in message when no bundle is installed,
    when an expired bundle has no refresh token, or when the account id
    cannot be established (the backend requires it as a header).
    """
    now = time.time() if now is None else now
    bundle = load_bundle()
    if bundle is None:
        raise HarnessError(SIGN_IN_MESSAGE)
    expiry = token_expiry(bundle)
    if expiry is not None and expiry - now <= REFRESH_WINDOW_SECONDS:
        bundle = refresh_bundle(bundle, post_form_fn=post_form_fn)
    if not account_id_for(bundle):
        raise HarnessError(
            "Codex subscription token bundle carries no account id "
            "(neither the bundle field nor the access-token claim); "
            + SIGN_IN_MESSAGE)
    return bundle


# ---- request construction ---------------------------------------------------


def _message_text(content):
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return str(content)


def build_payload(model, messages, max_tokens, reasoning_effort="auto"):
    """The Responses-API body for one completion.

    Chat-style messages map onto Responses items: system/developer
    messages join into ``instructions``; user messages become
    ``input_text`` items; assistant messages become ``output_text``
    items (the Responses replay shape). ``stream`` is always true and
    ``store`` always false -- both are protocol requirements of the
    Codex backend, not options. ``max_tokens`` is accepted for parity
    with the other backends' signatures but is NEVER sent:
    ``max_output_tokens`` is on OpenAI's published list of fields to
    omit for ChatGPT-plan Responses requests, and sending it gets
    authenticated calls rejected.
    """
    instructions = []
    items = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user").lower()
        text = _message_text(message.get("content"))
        if role in ("system", "developer"):
            if text:
                instructions.append(text)
        elif role == "assistant":
            items.append({"role": "assistant", "content": [
                {"type": "output_text", "text": text}]})
        else:
            items.append({"role": "user", "content": [
                {"type": "input_text", "text": text}]})
    payload = {
        "model": wire_model(model),
        "instructions": "\n\n".join(instructions),
        "input": items,
        "stream": True,
        "store": False,
    }
    effort = str(reasoning_effort or "").strip().lower()
    if effort in _EFFORTS:
        payload["reasoning"] = {"effort": effort}
    return payload


def build_headers(bundle):
    """The Codex backend headers for an authenticated bundle."""
    return {
        "Authorization": f"Bearer {bundle['access_token']}",
        "ChatGPT-Account-Id": account_id_for(bundle),
        "originator": "codex_cli_rs",
        "OpenAI-Beta": "responses=experimental",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "codex_cli_rs",
    }


# ---- SSE assembly -----------------------------------------------------------


def iter_sse_events(lines):
    """Parsed JSON events out of an SSE line stream."""
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _completed_text(response):
    """Output text out of a completed response object, when present."""
    parts = []
    for item in response.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) \
                    and content.get("type") == "output_text":
                parts.append(str(content.get("text") or ""))
    return "".join(parts)


def assemble_response(events, model):
    """One chat-completions-shaped response out of Codex SSE events.

    Error events raise: a stream that reports failure must surface as a
    failure, never as an empty success. The returned usage carries
    ``cost: 0.0`` with ``cost_basis="subscription_quota"`` -- the call
    drew subscription quota; it was not a free-tier call.
    """
    deltas = []
    done_text = None
    completed = None
    for event in events:
        kind = event.get("type") or ""
        if kind == "response.output_text.delta":
            deltas.append(str(event.get("delta") or ""))
        elif kind == "response.output_text.done":
            done_text = str(event.get("text") or "")
        elif kind == "response.completed":
            response_obj = event.get("response")
            if not isinstance(response_obj, dict) or not response_obj:
                raise HarnessError(
                    "Codex backend sent a response.completed event "
                    "with no response object; refusing to treat it "
                    "as a completion.")
            completed = response_obj
        elif kind in ("error", "response.failed"):
            error = event.get("error")
            if not isinstance(error, dict):
                response_obj = event.get("response") or {}
                error = (response_obj.get("error")
                         if isinstance(response_obj, dict) else None)
            if not isinstance(error, dict):
                error = {}
            # Top-level error events carry message/code on the event
            # itself; read them before giving up on the provider's
            # own words.
            message = (error.get("message") or error.get("code")
                       or event.get("message") or event.get("code")
                       or "unknown Codex backend error")
            raise HarnessError(f"Codex backend error: {message}")
    if completed is None:
        raise HarnessError(
            "Codex backend stream ended without a response.completed "
            "event; refusing to treat a truncated stream as a completion.")
    text = "".join(deltas) or done_text or _completed_text(completed)
    usage = completed.get("usage") or {}
    prompt_tokens = usage.get("input_tokens") or 0
    completion_tokens = usage.get("output_tokens") or 0
    return {
        "id": completed.get("id") or "",
        "model": completed.get("model") or wire_model(model),
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": usage.get("total_tokens")
            or (prompt_tokens + completion_tokens),
            "cost": 0.0,
            "cost_basis": "subscription_quota",
        },
    }


# ---- dispatch -----------------------------------------------------------------


def _default_open_stream(url, headers, body, timeout=300):
    """POST and stream the response body as lines: (status, lines).

    On an HTTP error the error body is returned as the line stream so
    the caller can surface the provider's own error shape.
    """
    request = urllib.request.Request(
        url, data=body, method="POST", headers=headers)
    try:
        resp = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace").splitlines()
    lines = resp.read().decode("utf-8", "replace").splitlines()
    return resp.status, lines


def complete(model, messages, max_tokens, reasoning_effort="auto", *,
             governor=None, open_stream=None, post_form_fn=None, now=None):
    """One Codex subscription completion: (status, chat-shaped response).

    Mirrors the direct backends' contract in ``harness.chat``: the
    governor's BYOK denylist and no-tools guards run against the actual
    payload before anything is sent, an HTTP error status is returned
    with the provider's error body, and a stream-level error raises.
    Credential failures raise before any HTTP call (fail closed).
    """
    wire_model(model)  # fail closed on an uncommitted id, before auth
    bundle = ensure_bundle(post_form_fn=post_form_fn, now=now)
    payload = build_payload(model, messages, max_tokens, reasoning_effort)
    if governor is not None:
        governor.check_byok(model)
        governor.assert_no_tools(payload, model)
    opener = open_stream or _default_open_stream
    status, lines = opener(
        CODEX_SUBSCRIPTION_RESPONSES_URL, build_headers(bundle),
        json.dumps(payload).encode("utf-8"))
    if status != 200:
        raw = "\n".join(
            line.decode("utf-8", "replace") if isinstance(line, bytes)
            else str(line) for line in lines)
        try:
            resp = json.loads(raw)
        except ValueError:
            resp = {"error": {"message": raw}}
        return status, resp
    return 200, assemble_response(iter_sse_events(lines), model)
