"""Model input/output policy: the one chat-completion path and the one
assessment of what a model actually gave us.

Every lane (panel, judge, specialist, consent, apply, probe) sends payloads
through :func:`chat` -- the reasoning-parameter rules, the no-``tools``
guard, and the reasoning-retry live here exactly once. Every lane decides
whether a response is usable through :func:`assess_output` -- empty bodies,
reasoning-only traces, and truncation are protocol conditions, not content,
and must never be mined for votes, file bodies, or consent decisions.
"""
import json
import math
import re
import os
import time
import uuid
from dataclasses import dataclass

from .config import (
    CEREBRAS_PROVIDER,
    CONFIG_DIR,
    FIREWORKS_CHAT_URL,
    FIREWORKS_PROVIDER,
    GROQ_PROVIDER,
    KILO_NO_KEY_SENTINEL,
    KILO_PROVIDER,
    TOKENROUTER_PROVIDER,
    NIM_PROVIDER,
    ZAI_PROVIDER,
    CLOUDFLARE_PROVIDER,
    GOOGLEAI_PROVIDER,
    META_CHAT_URL,
    META_PROVIDER,
    OPENROUTER_CHAT_URL,
    assert_free_gate,
    assert_stealth_gate,
    is_direct_compat_id,
    is_fireworks_model_path,
    is_meta_model_id,
    resolve_fireworks_key,
    resolve_meta_key,
)
from .direct_compat import cost_estimate as direct_cost_estimate
from .direct_compat import resolve_offer as resolve_direct_offer
from .direct_compat import wire_model as direct_wire_model
from .direct_compat import chat_url_for as direct_chat_url_for
from .errors import HarnessError, ProviderUsageUnknown, ToolCancelled
from ._http import (ambiguous_provider_status, authoritative_usage_cost,
                    route_wire_budget_context)
from .events import emit, provider_request_context
from .fireworks import cost_estimate, resolve_offer
from .meta import cost_estimate as meta_cost_estimate
from .meta import resolve_offer as resolve_meta_offer
from .output import eprint
from .provider_errors import (
    ProviderClientBlocked,
    ProviderSpendLimitError,
    account_provider_spend_limit,
    raise_for_provider_spend_limit,
)
from .routing_table import floor_model, strip_variant_suffix
from .tokens import estimate_prompt_tokens

REASONING_FALLBACK_PREFIX = "[NOTE] model returned no content"


class _RoutePreflightError(HarnessError, RuntimeError):
    """Strict preflight failure compatible with both public contracts."""


def _extract_json(text):
    """Extract the first balanced {...} object from arbitrary model output.

    Reasoning-style models (e.g. the Ling family) prose/think-wrap their
    answer -- ``<think>{draft notes}</think>{"verdict":"allow"}`` -- so the
    first ``{`` is not necessarily the payload. Advance to the next ``{``
    candidate whenever the current one fails to parse (or never closes)
    instead of giving up on the first miss.
    """
    if not text:
        return None
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def valid_reported_cost(value):
    """True when a provider-reported cost is a usable price.

    The validity rule for ``usage.cost``: a finite, non-negative number
    (bools excluded). Null, absent, non-numeric, negative, and
    non-finite values are UNKNOWN cost -- never free -- and every lane
    normalizes them (estimate from token counts, or refuse) instead of
    letting them pass through as a $0 call.
    """
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0.0)


def _reported_cost(resp):
    """Read a provider-reported cost even when the HTTP response is an error."""
    try:
        usage = resp.get("usage") or {}
        value = usage.get("cost")
        if value is None:
            value = usage.get("retry_cost")
        if isinstance(value, bool) or value is None:
            return 0.0
        cost = float(value)
        return cost if math.isfinite(cost) and cost >= 0.0 else 0.0
    except (AttributeError, TypeError, ValueError, OverflowError):
        return 0.0


def _retry_cost_value(usage):
    if not isinstance(usage, dict):
        return 0.0
    value = usage.get("retry_cost", 0.0)
    if not valid_reported_cost(value):
        return 0.0
    return float(value)


def _merge_retry_cost(resp, prior_cost):
    """Carry a billable failed reasoning attempt into the retry response."""
    if not prior_cost:
        return resp
    if not isinstance(resp, dict):
        # Keep known spend visible even if the retry body is not an object;
        # downstream extraction will see a malformed answer and the charge.
        return {"_http_response": resp,
                "usage": {"retry_cost": prior_cost}}
    usage = resp.get("usage")
    if not isinstance(usage, dict):
        resp["usage"] = {"retry_cost": prior_cost}
        return resp
    retry_cost = _retry_cost_value(usage)
    usage["retry_cost"] = retry_cost + prior_cost
    if "cost" in usage:
        value = usage.get("cost")
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0.0):
            usage.pop("cost", None)
        else:
            usage["cost"] = float(value) + prior_cost
    return resp


def extract_content_and_cost(resp):
    """Pull content, finish_reason, actual cost, is_byok from a completion.

    Falls back to the reasoning trace when a model emitted reasoning but no
    visible content — reasoning models otherwise "succeed" with empty output
    and a paid call is discarded with nothing to show for it. Callers that need
    *real* content (e.g. apply, which writes output to a file) must treat
    anything starting with REASONING_FALLBACK_PREFIX as "no usable output"
    rather than content.

    Usage is extracted independently of the choice body. Providers can return
    a billable, malformed/empty completion; losing that usage value would make
    the governor and the ledger disagree about spend.
    """
    usage = resp.get("usage") if isinstance(resp, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost", 0.0)
    is_byok = usage.get("is_byok", False)
    try:
        choice = resp["choices"][0]
        message = choice["message"]
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            # This text-only harness must never turn a malformed multimodal/list
            # body into file content or feed it to JSON parsing. Treat it as an
            # unusable response so the caller can rotate/fail closed.
            content = None
        if not (content or "").strip():
            reasoning = message.get("reasoning")
            if isinstance(reasoning, str) and reasoning.strip():
                content = (REASONING_FALLBACK_PREFIX + "; showing reasoning trace instead.\n\n"
                           + reasoning)
        finish_reason = choice.get("finish_reason", "unknown")
        return content, finish_reason, cost, is_byok
    except (AttributeError, KeyError, IndexError, TypeError):
        return None, None, cost, is_byok


def assess_output(content, finish_reason=None, allow_truncated=False):
    """The ONE usability verdict for a model response, shared by every lane.

    Returns ``(usable, reason)``. Empty and reasoning-only bodies are never
    usable: a reasoning trace can embed JSON-looking text that is not a verdict,
    and apply must never write protocol text into a file. A truncated response
    (``finish_reason == "length"``) is usable only when ``allow_truncated`` --
    the prose panel warns on truncation, while structured lanes (claims votes,
    specialist, consent) rotate instead of mining a cut-off body.
    """
    if not (content or "").strip():
        return False, "empty response"
    if content.startswith(REASONING_FALLBACK_PREFIX):
        return False, "reasoning-only output (no visible content)"
    if finish_reason == "length" and not allow_truncated:
        return False, "truncated (hit the token cap)"
    return True, None


def looks_truncated(text):
    """Heuristic for a body cut off mid-JSON (never promoted to a verdict).

    A fence that opens and never closes, or unbalanced braces/brackets,
    means the provider stopped mid-object (the Sep-2026 seat-gate loss was a
    57-char body that just stopped). Prose around balanced JSON is not
    truncation.
    """
    if not text:
        return False
    if text.count("```") % 2 == 1:
        return True
    body = text
    if "```" in body:
        body = body.split("```", 2)[1]
        if body.lstrip().lower().startswith("json") and "\n" in body:
            body = body.split("\n", 1)[1]
    return ((body.count("{") != body.count("}"))
            or (body.count("[") != body.count("]")))


# ------------------------- reasoning / effort -------------------------

_REASONING_HINTS = ("reason", "thinking", "inkling", "qwq", "r1", "o3", "o4",
                    "o1", "gpt-5", "deepseek", "kimi", "glm-4.6", "glm-5.2", "glm-5.3",
                    "glm-5.6", "minimax-reason", "nemotron", "openrouter/free",
                    # Ling 3.x think/prose-wraps its answer (DF-LING-1); no
                    # bare "ling" (would false-positive on unrelated ids) and
                    # no vendor-prefixed "inclusionai/ling-3" (chat.py's own
                    # hardcoded-model-id guard bans "/"-qualified vendor
                    # strings here -- see test_hg_ms_parity).
                    "ling-3")
_EFFORT_VALUES = ("auto", "off", "none", "low", "medium", "high", "on")
# Hints matched against a provider's error body when the reasoning parameter
# may have caused the rejection. "mandatory" covers the mandatory-reasoning
# routes that reject an explicit {"effort": "none"} disable with HTTP 400
# ("Reasoning is mandatory for this endpoint and cannot be disabled").
_REASONING_PARAM_ERR_HINTS = ("reasoning", "mandatory",
                              "unsupported parameter",
                              "unknown parameter", "unexpected parameter")


# Models that have rejected the reasoning parameter in this process. Learned
# from the provider's own rejection text -- never from a provider brand list --
# so a newly routed model is treated the same as a known one.
#
# The dogfood logged 18 reasoning-param rejections in a single session: the
# rejection was detected and retried correctly, but every later call paid for
# the same doomed first attempt again. Remembering it makes the SECOND call
# onwards single-flight, which is the whole saving.
#
# Process-lifetime, like the site breaker board: one relearning call per
# process, not one per request. `reset_reasoning_param_memory` exists so tests
# (and an operator who has changed a route) can drop it. Persisted to config
# cache so restarts don't re-pay for known parameter rejections.
REASONING_PARAM_REJECTED_PATH = os.path.join(CONFIG_DIR, "reasoning_param_rejected.json")

_DEFAULT_REJECTED_REASONING_MODELS = set()



def _load_reasoning_param_rejected():
    s = set(_DEFAULT_REJECTED_REASONING_MODELS)
    try:
        if os.path.exists(REASONING_PARAM_REJECTED_PATH):
            with open(REASONING_PARAM_REJECTED_PATH, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    s.update(strip_variant_suffix(m) for m in data if m)
    except Exception:
        pass
    return s


def _save_reasoning_param_rejected():
    try:
        os.makedirs(os.path.dirname(REASONING_PARAM_REJECTED_PATH), exist_ok=True)
        with open(REASONING_PARAM_REJECTED_PATH, "w", encoding="utf-8") as f:
            json.dump(sorted(_REASONING_PARAM_REJECTED), f, indent=2)
    except Exception:
        pass


_REASONING_PARAM_REJECTED = _load_reasoning_param_rejected()


def note_reasoning_param_rejection(model_id):
    """Remember that this model rejected the reasoning parameter."""
    canonical = strip_variant_suffix(model_id or "")
    if canonical:
        _REASONING_PARAM_REJECTED.add(canonical)
        _save_reasoning_param_rejected()


def reasoning_param_rejected(model_id):
    """True when this model is known to reject the reasoning parameter."""
    return strip_variant_suffix(model_id or "") in _REASONING_PARAM_REJECTED


def reset_reasoning_param_memory(clear_disk=False):
    """Forget every learned rejection (tests; operator route changes)."""
    _REASONING_PARAM_REJECTED.clear()
    if clear_disk:
        try:
            if os.path.exists(REASONING_PARAM_REJECTED_PATH):
                os.remove(REASONING_PARAM_REJECTED_PATH)
        except Exception:
            pass



def looks_reasoning(model_id):
    """Heuristic: does this model id smell like a reasoning model?"""
    m = model_id.lower()
    return any(h in m for h in _REASONING_HINTS)


def _effort_to_send(reasoning_effort, model_id):
    """Resolve the reasoning effort string to send, or None to omit.

    "auto" sends a capped low effort for reasoning-named models and omits the
    key entirely for everyone else. "off"/"none" resolve to the explicit
    disable ("none"): for reasoning-native models (deepseek/*, z-ai/glm-*,
    moonshotai/kimi-*), OMITTING the reasoning key means the provider default
    -- reasoning ON -- which starves the visible output at vote budgets. A
    mandatory-reasoning route rejects the explicit disable with HTTP 400 and
    the standard param-rejection retry then runs the provider default.
    """
    e = (reasoning_effort or "auto").lower()
    if e in ("off", "none"):
        # Always explicit, even for a model whose name does not look like a
        # reasoner: omitting the key means the PROVIDER DEFAULT, which is
        # reasoning ON for endpoints that reason by default. A name heuristic
        # cannot see that, so it must never be allowed to drop the disable
        # (tests/test_reasoning_disable.py pins this; #493).
        return "none"
    if e == "auto":
        return "low" if looks_reasoning(model_id) else None
    if e == "on":
        return "high"
    if e in ("low", "medium", "high"):
        return e
    return None


#: A provider that refuses a request for affordability may name the exact
#: size it can afford ("You requested up to 4096 tokens, but can only afford
#: 563"). That is the provider telling us the one remaining choice, so a single
#: bounded retry at that budget completes the run instead of failing it (#493).
#: The number may or may not be followed by "tokens" (OpenRouter writes
#: "but can only afford 563."), so the unit is optional.
_AFFORDABLE_TOKENS = re.compile(r"can only afford ([0-9][0-9,]*)",
                                re.IGNORECASE)


def affordable_retry_tokens(error, requested):
    """The token budget the provider says this key can afford, or ``None``.

    Reads the provider's own quoted message -- never a model or provider
    table. Only a strictly smaller positive budget qualifies, so a message
    naming a larger budget, or naming none, leaves the original failure to
    propagate unchanged.
    """
    text = " ".join(str(x or "") for x in (
        getattr(error, "provider_message", ""), getattr(error, "detail", "")))
    match = _AFFORDABLE_TOKENS.search(text)
    if not match:
        return None
    # The pattern only matches digits, so int() cannot raise here.
    affordable = int(match.group(1).replace(",", ""))
    if affordable <= 0 or affordable >= int(requested or 0):
        return None
    return affordable


def _build_reasoning_param(model_id, reasoning_effort, max_tokens, budget):
    """Return the reasoning dict to embed in the payload, or None.

    OpenRouter strictly enforces mutual exclusion: only ONE of 'effort'
    and 'max_tokens' can be specified in the reasoning dict; sending both
    produces HTTP 400.
    When effort is active, send {'effort': effort}; an explicit disable sends
    {'effort': 'none'} with no max_tokens cap.
    """
    effort = _effort_to_send(reasoning_effort, model_id)
    if effort is None:
        return None
    if effort == "none":
        return {"effort": "none"}
    return {"effort": effort}


def _chat_reservation_slots(model_id, reasoning_effort="auto", max_429_retries=0):
    """Upper-bound provider calls for one governed logical request.

    A provider may reject a reasoning parameter, causing ``chat`` to make one
    fallback request. Panel calls may also make one bounded 429 retry. The
    preflight reservation must cover both possibilities or the ceiling is only
    approximate for reasoning models. An explicit disable ("none") is a
    single-call request -- EXCEPT it may draw the mandatory-reasoning 400 and
    its retry, which the generic two-slot branch already covers ("none" is a
    reasoning parameter and can be rejected like any other).
    """
    effort = _effort_to_send(reasoning_effort, model_id)
    reasoning_slots = 2 if effort is not None else 1
    return reasoning_slots * (max(0, int(max_429_retries)) + 1)


def route_reservation_slots(model, reasoning_effort="auto"):
    """Match the selected route's complete logical request reservation."""
    if is_meta_model_id(model) or is_direct_compat_id(model):
        return 1
    if is_fireworks_model_path(model) and reasoning_param_rejected(model):
        return 1
    return _chat_reservation_slots(model, reasoning_effort)


def _ensure_accounted(governor, model, resp, usage):
    """Fill a missing usage.cost before any lane can bill the response.

    A reported zero stays zero (the free tier). A *missing* cost on a free
    model is 0. On a paid model it is estimated from the reported token
    counts against the GD-1 pricing of record (packs/tiers.snapshot.json,
    #1110) and flagged cost_estimated; a model the snapshot does not price
    is unpriceable and fetch_pricing's GD-1 refusal decides here too --
    never an estimate from a live catalog read. With neither cost nor
    counts the call fails closed -- billing blind is how a paid lane
    silently free-rides past its ceiling.
    """
    if governor.is_free(model):
        usage["cost"] = 0.0
        return
    try:
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        prompt_tokens = completion_tokens = 0
    if not prompt_tokens and not completion_tokens:
        from .errors import HarnessError
        raise HarnessError(
            f"provider omitted usage accounting (no cost, no token counts) "
            f"for paid model '{model}'; refusing to bill blind")
    prompt_price, completion_price = governor.fetch_pricing([model])[model]
    usage["cost"] = prompt_tokens * prompt_price + \
        completion_tokens * completion_price
    usage["cost_estimated"] = True


@dataclass(frozen=True, init=False, eq=False, repr=False)
class _RouteBilledResponse(dict):
    """In-process receipt; never a provider-supplied JSON field.

    The governor object and exact amount bind the normal response's already
    booked cost to the same owner. JSON serialization preserves the original
    response shape, not this private immutable receipt. Dict equality/repr
    remain the ordinary response semantics; the authority fields are frozen.
    """
    governor: object
    booked_cost: float
    unknown_liability: object
    unknown_status: object
    raw_usage: object

    def __init__(self, response, governor, cost, unknown_liability=None, unknown_status=None, raw_usage=None):
        super().__init__(response)
        object.__setattr__(self, "governor", governor)
        object.__setattr__(self, "booked_cost", cost)
        object.__setattr__(self, "unknown_liability", unknown_liability)
        object.__setattr__(self, "unknown_status", unknown_status)
        object.__setattr__(self, "raw_usage", raw_usage)


def route_unknown_evidence(response, governor):
    """Private route-issued evidence of a retained ambiguous HTTP outcome."""
    if (isinstance(response, _RouteBilledResponse) and response.governor is governor
            and response.unknown_status is not None):
        return {"usage_unknown": True, "reserved_cost": response.unknown_liability,
                "known_cost": response.booked_cost, "http_status": response.unknown_status}
    return {}


def record_lane_actual(governor, response, cost, label, **kwargs):
    """Book only an unmetered response; route-owned receipts are not rebilled.

    A real route books before returning. Legacy/mocked lane responses still
    need their ordinary ledger booking; untrusted JSON cannot suppress it.
    """
    if isinstance(response, _RouteBilledResponse) and response.governor is governor:
        if not math.isclose(float(cost or 0.0), response.booked_cost, rel_tol=1e-9, abs_tol=1e-12):
            raise HarnessError("lane cost differs from already booked route receipt")
        return
    try:
        governor.record_actual(cost, label, **kwargs)
    except HarnessError as exc:
        # A charge reported after dispatch is real despite a cap breach.
        overrun = getattr(governor, "record_overrun", None)
        if callable(overrun) and float(cost or 0.0) > 0.0 and not getattr(exc, "cost_accounted", False):
            overrun(cost, label, **kwargs)
            exc.known_cost = float(cost)
            exc.cost_accounted = True
        raise


class _RouteBilling:
    """One reservation and settlement owner for every chat route.

    Direct, OpenRouter, Meta and Fireworks calls all start through
    :meth:`begin` (preflight + one atomic reservation for the whole logical
    request, including retry slots) and end through :meth:`settle` (book
    the actual or bounded estimate exactly once), :meth:`release` (no bill)
    or :meth:`mark_unknown` (turn the reservation into unknown liability).
    """

    def __init__(self, governor, *, model, messages, max_tokens,
                 bill_to_governor=True, slots=1, label="chat"):
        self.exception_governor = governor
        self.governor = (governor if (governor is not None
                                      and bill_to_governor) else None)
        self.model = model
        self.messages = messages or []
        self.max_tokens = int(max_tokens or 0)
        self.slots = max(1, int(slots or 1))
        self.label = label
        self.token = None
        self.worst = 0.0
        self._booked_cost = None

    def active(self):
        return self.governor is not None

    def prompt_text(self):
        return "\n".join(
            str(message.get("content") or "")
            for message in self.messages if isinstance(message, dict))

    def begin(self):
        """Preflight with the exact model identity and reserve worst case."""
        gov = self.governor
        if gov is None:
            return self
        preflight = getattr(gov, "preflight", None)
        if not callable(preflight):
            return self
        calls = [(self.label, self.model, self.max_tokens, 0)
                 for _ in range(self.slots)]
        try:
            outcome = preflight(self.prompt_text(), calls)
        except HarnessError:
            # A real pricing/snapshot refusal (unpriced id, stale table,
            # ceiling refusal) decides before dispatch.
            raise
        except Exception as exc:
            # Minimal test doubles retain the historical compatibility path;
            # a real governor must never dispatch after a pricing exception.
            from .spend import SpendGovernor
            if isinstance(gov, SpendGovernor):
                raise _RoutePreflightError(
                    "route preflight failed before dispatch") from exc
            return self
        amount = None
        if isinstance(outcome, (tuple, list)) and outcome:
            try:
                amount = float(outcome[0] or 0.0)
            except (TypeError, ValueError):
                amount = None
        elif isinstance(outcome, (int, float)) and not isinstance(outcome, bool):
            amount = float(outcome)
        from .spend import SpendGovernor
        reserve = gov.reserve_route if isinstance(gov, SpendGovernor) else getattr(gov, "reserve", None)
        if isinstance(gov, SpendGovernor) and (amount is None or not math.isfinite(amount) or amount < 0):
            raise HarnessError("real route preflight returned an invalid reservation")
        if amount is not None and callable(reserve):
            self.worst = amount
            # The token carries the exact model identity so reconcile and
            # reclassify_unknown attribute cost/liability to the model (and
            # to the Meta local cap when applicable), not to a lane label.
            self.token = reserve(amount, self.model)
        return self

    def _release_raw_token(self, token):
        gov = self.governor
        release = getattr(gov, "release", None)
        if callable(release):
            try:
                release(token)
                return
            except HarnessError:
                pass
        reconcile = getattr(gov, "reconcile", None)
        if callable(reconcile):
            try:
                reconcile(token, 0.0, lane="apply")
            except HarnessError:
                pass

    def release(self):
        if self.governor is None or self.token is None:
            return
        token, self.token = self.token, None
        self._release_raw_token(token)

    def _book_without_token(self, cost, model_id):
        gov = self.governor
        record = getattr(gov, "record_actual", None)
        if not callable(record):
            return
        try:
            record(cost, model_id)
        except HarnessError as exc:
            overrun = getattr(gov, "record_overrun", None)
            if callable(overrun):
                overrun(cost, model_id)
            exc.known_cost = cost
            exc.cost_accounted = True
            raise

    def settle(self, cost, label=None, propagate=True):
        """Reconcile the reservation with actual/bounded cost once."""
        gov = self.governor
        if gov is None:
            return
        model_id = label or self.model
        try:
            cost = max(0.0, float(cost or 0.0))
        except (TypeError, ValueError):
            cost = 0.0
        if self.token is not None:
            token, self.token = self.token, None
            if cost <= 0.0:
                self._release_raw_token(token)
                return
            atomic = getattr(gov, "settle_billed_reservation", None)
            from .spend import SpendGovernor
            if isinstance(gov, SpendGovernor) and callable(atomic):
                try:
                    atomic(token, cost, lane="apply")
                    self._booked_cost = cost
                except HarnessError:
                    if propagate:
                        raise
                return
            reconcile = getattr(gov, "reconcile", None)
            if callable(reconcile):
                try:
                    reconcile(token, cost, lane="apply")
                    return
                except HarnessError as exc:
                    overrun = getattr(gov, "record_overrun", None)
                    if callable(overrun):
                        overrun(cost, model_id)
                    exc.known_cost = cost
                    exc.cost_accounted = True
                    if propagate:
                        raise
                    return
            self._release_raw_token(token)
        try:
            self._book_without_token(cost, model_id)
        except HarnessError:
            if propagate:
                raise

    def metered_response(self, response):
        if self._booked_cost is not None and isinstance(response, dict):
            return _RouteBilledResponse(response, self.governor, self._booked_cost)
        return response

    def settle_response(self, cost, status, resp):
        try:
            self.settle(cost, label=self.model)
        except HarnessError as exc:
            if exc.cost_accounted:
                exc.route_billed_response = (status, resp)
            raise

    def _unknown_bound(self, *, prompt_text=None, max_tokens=None,
                       fallback=None):
        gov = self.governor
        if fallback is not None:
            try:
                value = float(fallback)
                if math.isfinite(value) and value > 0.0:
                    return value
            except (TypeError, ValueError):
                pass
        try:
            prompt = self.prompt_text() if prompt_text is None else prompt_text
            pp, cp = gov.fetch_pricing([self.model])[self.model]
            out_tokens = max(0, int(max_tokens if max_tokens is not None
                                    else self.max_tokens))
            cost = estimate_prompt_tokens(prompt) * pp + out_tokens * cp
            if math.isfinite(cost) and cost > 0.0:
                return cost
        except Exception:
            pass
        try:
            return max(0.0, max(float(getattr(gov, "max_cost", 0.0) or 0.0),
                                float(gov.remaining() or 0.0)))
        except Exception:
            try:
                return max(0.0, float(getattr(gov, "max_cost", 0.0) or 0.0))
            except Exception:
                return 0.0

    def mark_unknown(self, exc, *, prompt_text=None, max_tokens=None,
                     fallback=None):
        """Turn this call's reservation into bounded unknown liability."""
        gov = self.governor
        if gov is None or getattr(exc, "cost_accounted", False):
            return False
        if self.token is None:
            return False
        token, self.token = self.token, None
        amount = max(0.0, float(token[1]))
        known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
        from .spend import SpendGovernor
        if known > 0.0 and isinstance(gov, SpendGovernor) and callable(getattr(gov, "reclassify_unknown", None)):
            # Keep reservation outstanding before recording known partial cost;
            # never expose a temporarily free budget to another dispatcher.
            reserved = gov.reclassify_unknown(token)
            try:
                self._book_without_token(known, self.model)
            except HarnessError:
                pass
            exc.reserved_cost = reserved
            exc.cost_accounted = True
            return True
        if known > 0.0:
            self._release_raw_token(token)
            try:
                self._book_without_token(known, self.model)
            except HarnessError:
                pass
            reserved = self._unknown_bound(
                prompt_text=prompt_text, max_tokens=max_tokens,
                fallback=fallback if fallback is not None else amount)
            retain = getattr(gov, "retain_unknown", None)
            if callable(retain) and reserved > 0.0:
                retain(reserved, self.model)
            exc.reserved_cost = reserved
            exc.cost_accounted = True
            return True
        if amount <= 0.0:
            self._release_raw_token(token)
            exc.reserved_cost = 0.0
            exc.cost_accounted = True
            return True
        reclass = getattr(gov, "reclassify_unknown", None)
        if callable(reclass):
            try:
                reclass(token)
            except HarnessError:
                self._release_raw_token(token)
                retain = getattr(gov, "retain_unknown", None)
                if callable(retain):
                    retain(amount, self.model)
        else:
            self._release_raw_token(token)
            retain = getattr(gov, "retain_unknown", None)
            if callable(retain):
                retain(amount, self.model)
        exc.reserved_cost = amount
        exc.cost_accounted = True
        return True


def _settle_route_exception(owner, exc):
    """Settle a direct/Meta/Fireworks exception through the one owner."""
    if owner is None:
        return False
    if not owner.active():
        # Normal opt-out responses go to the outer billing owner; exceptions
        # return no response. Match the existing OpenRouter contract: account
        # known/unknown liability here and mark it once for the outer lane.
        gov = owner.exception_governor
        if gov is None or getattr(exc, "cost_accounted", False):
            return False
        known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
        if known > 0:
            try:
                gov.record_actual(known, owner.model)
            except HarnessError:
                gov.record_overrun(known, owner.model)
            exc.cost_accounted = True
        if getattr(exc, "usage_unknown", False):
            try:
                pp, cp = gov.fetch_pricing([owner.model])[owner.model]
                bound = estimate_prompt_tokens(owner.prompt_text()) * pp + owner.max_tokens * cp
            except Exception:
                bound = max(float(gov.max_cost), float(gov.remaining()))
            exc.reserved_cost = gov.retain_unknown(bound, owner.model)
            exc.cost_accounted = True
        return bool(getattr(exc, "cost_accounted", False))
    if getattr(exc, "cost_accounted", False):
        owner.release()
        return True
    known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
    if getattr(exc, "usage_unknown", False):
        if not owner.mark_unknown(exc):
            from .spend import SpendGovernor
            if isinstance(owner.governor, SpendGovernor):
                # A real dispatch with no live token is itself an accounting
                # fault, never evidence of no charge. Retain a conservative
                # bound and preserve the known charge before returning.
                if known > 0:
                    try:
                        owner._book_without_token(known, owner.model)
                    except HarnessError:
                        pass
                bound = owner._unknown_bound()
                exc.reserved_cost = owner.governor.retain_unknown(bound, owner.model)
                exc.cost_accounted = True
            else:
                owner.release()
        return True
    if known > 0.0:
        try:
            owner.settle(known, label=owner.model, propagate=True)
        except HarnessError:
            pass
        exc.cost_accounted = True
    else:
        owner.release()
    return True


def _ambiguous_http_response(owner, status, response, *, return_status=True):
    """Hold an uncertain wire outcome *before* alternate/retry admission.

    Paid partial retry charges are booked once and the reservation remains
    outstanding as unknown liability. A migrated real-route owner can return
    the status so existing bounded fallback works against the reduced budget.
    A legacy opt-out caller gets a typed exception instead of a normal return
    it might rebook or misread. Neither path invents a zero charge.
    """
    from .spend import SpendGovernor
    if (not ambiguous_provider_status(status) or authoritative_usage_cost(response) is not None
            or owner is None or not isinstance(owner.exception_governor, SpendGovernor)):
        return None
    usage = response.get("usage") if isinstance(response, dict) else None
    # Contradictory totals are not full receipts. Preserve a valid prior
    # charge (or the larger explicitly reported numeric lower bound) and
    # leave the remainder unresolved.
    known = _retry_cost_value(usage)
    if isinstance(usage, dict) and valid_reported_cost(usage.get("cost")):
        known = max(known, float(usage["cost"]))
    unknown = ProviderUsageUnknown(f"HTTP {status}: provider usage is unknown", known_cost=known)
    _settle_route_exception(owner, unknown)
    if not unknown.cost_accounted:
        # Actual pricing owner must not release an unaccounted uncertainty.
        raise HarnessError("ambiguous provider response could not be accounted")
    emit("provider_usage_unknown", model=owner.model, known_cost=known,
         reserved_cost=unknown.reserved_cost, phase="http_response", http_status=status)
    if not owner.active() or not return_status:
        raise unknown
    returned = dict(response) if isinstance(response, dict) else {"_http_response": response,
        "error": {"message": "provider returned a non-object error body"}}
    # Keep the original provider usage as raw evidence without exposing an
    # invalid cost or double-billing carried prior charges as the total.
    returned["usage"] = {"retry_cost": known} if known else {}
    return _RouteBilledResponse(returned, owner.exception_governor, known,
                                unknown_liability=unknown.reserved_cost,
                                unknown_status=status, raw_usage=usage)


def _route_post(owner, transport, url, api_key, payload, prior_cost=0.0):
    """POST one direct/Meta/Fireworks request under the shared owner."""
    from .spend import SpendGovernor
    try:
        with route_wire_budget_context(isinstance(getattr(owner, "exception_governor", None), SpendGovernor)):
            return transport.post(url, api_key, payload)
    except (ToolCancelled, ProviderUsageUnknown) as exc:
        if prior_cost and not exc.cost_accounted:
            exc.add_known_cost(prior_cost)
        _settle_route_exception(owner, exc)
        raise
    except (ProviderSpendLimitError, ProviderClientBlocked) as exc:
        if prior_cost and not getattr(exc, "cost_accounted", False):
            exc.known_cost += prior_cost
        if owner is not None and owner.exception_governor is not None:
            _settle_route_exception(owner, exc)
        elif owner is not None and owner.active():
            known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
            if known > 0.0:
                try:
                    owner.settle(known, label=owner.model, propagate=True)
                except HarnessError:
                    pass
                exc.cost_accounted = True
            else:
                owner.release()
        raise
    except (OSError, TimeoutError) as exc:
        unknown = ProviderUsageUnknown(
            "Provider response was lost after dispatch; usage is unknown "
            "and this request will not be retransmitted automatically.",
            known_cost=prior_cost)
        _settle_route_exception(owner, unknown)
        raise unknown from exc
    except Exception as exc:
        if owner is None or owner.exception_governor is None:
            raise
        # The transport entered dispatch; an arbitrary failure is not proof
        # of no provider charge. Do not release or allow blind retry.
        unknown = ProviderUsageUnknown("Provider outcome unknown after transport failure", known_cost=prior_cost)
        _settle_route_exception(owner, unknown)
        raise unknown from exc


def _kilo_dispatch_key(key):
    """The credential actually posted to Kilo for a resolved Kilo key.

    Kilo's free gateway rejects a bearer token it did not issue (401
    INVALID_TOKEN) but serves requests with no token at all, so the
    resolver's no-key sentinel is translated to an empty key here -- the
    transport then posts an empty bearer, which Kilo accepts. A configured
    Kilo key posts as-is.
    """
    return "" if key == KILO_NO_KEY_SENTINEL else key


#: The direct-backend key surface, one row per provider: the config
#: resolver's NAME, the Settings attribute that feeds it, and the
#: refusal text when no key exists anywhere. chat(), chat_for_route()
#: and chat_routed() all draw from this table -- the eight-provider
#: surface exists exactly once, so a new backend is one row, not three
#: chains. The resolver is stored by name and read from its owner
#: module at call time (_key_resolver): the table used to capture the
#: function objects at module load, so a mock.patch of the resolver
#: rebound a module attribute but not the table's reference, and
#: patched tests silently fell through to real key files/environment
#: (F-892-27).
_DIRECT_KEY_SURFACE = {
    GROQ_PROVIDER: (
        "resolve_groq_key", "groq_key",
        "Groq key missing: set ~/.config/scmorc/groq.env, "
        "$HARNESS_CONFIG_DIR/groq.env (default: "
        "~/.config/harness/groq.env), GROQ_API_KEY, or "
        "HARNESS_GROQ_KEY"),
    CEREBRAS_PROVIDER: (
        "resolve_cerebras_key", "cerebras_key",
        "Cerebras key missing: set ~/.config/scmorc/cerebras.env, "
        "$HARNESS_CONFIG_DIR/cerebras.env (default: "
        "~/.config/harness/cerebras.env), CEREBRAS_API_KEY, or "
        "HARNESS_CEREBRAS_KEY"),
    KILO_PROVIDER: (
        "resolve_kilo_key", "kilo_key",
        "Kilo key missing: set ~/.config/scmorc/kilo.env, "
        "$HARNESS_CONFIG_DIR/kilo.env (default: "
        "~/.config/harness/kilo.env), KILO_API_KEY, or "
        "HARNESS_KILO_KEY"),
    TOKENROUTER_PROVIDER: (
        "resolve_tokenrouter_key", "tokenrouter_key",
        "TokenRouter key missing: set "
        "~/.config/scmorc/tokenrouter.env, "
        "$HARNESS_CONFIG_DIR/tokenrouter.env (default: "
        "~/.config/harness/tokenrouter.env), "
        "TOKENROUTER_API_KEY, or HARNESS_TOKENROUTER_KEY"),
    NIM_PROVIDER: (
        "resolve_nim_key", "nim_key",
        "NVIDIA NIM key missing: set "
        "~/.config/scmorc/nvidia.env, "
        "$HARNESS_CONFIG_DIR/nvidia.env (default: "
        "~/.config/harness/nvidia.env), "
        "NVIDIA_API_KEY, or HARNESS_NVIDIA_KEY"),
    ZAI_PROVIDER: (
        "resolve_zai_key", "zai_key",
        "Z.ai key missing: set ~/.config/scmorc/zai.env, "
        "$HARNESS_CONFIG_DIR/zai.env (default: "
        "~/.config/harness/zai.env), "
        "ZAI_API_KEY, or HARNESS_ZAI_KEY"),
    CLOUDFLARE_PROVIDER: (
        "resolve_cloudflare_key", "cloudflare_key",
        "Cloudflare key missing: set "
        "~/.config/scmorc/cloudflare.env, "
        "$HARNESS_CONFIG_DIR/cloudflare.env (default: "
        "~/.config/harness/cloudflare.env), "
        "CLOUDFLARE_API_TOKEN, or HARNESS_CLOUDFLARE_KEY"),
    GOOGLEAI_PROVIDER: (
        "resolve_google_key", "google_key",
        "Google AI key missing: set ~/.config/scmorc/google.env, "
        "$HARNESS_CONFIG_DIR/google.env (default: "
        "~/.config/harness/google.env), "
        "GOOGLE_API_KEY, or HARNESS_GOOGLE_KEY"),
}


def _key_resolver(name):
    """The CURRENT resolver function for a table row's name.

    Read from the owner module (harness.config) at call time, never
    captured: see the _DIRECT_KEY_SURFACE note (F-892-27). Patching
    harness.config.resolve_<provider>_key -- the house convention for
    resolver patches -- is therefore what the table calls.
    """
    from . import config as _config_module
    return getattr(_config_module, name)


def _direct_key_for_provider(provider, explicit=None, settings=None):
    """Resolve one direct backend's key without refusing.

    Precedence: an explicit argument, then the Settings surface that
    feeds that backend, then the configured key. None when unset.
    """
    resolver, attr, _msg = _DIRECT_KEY_SURFACE[provider]
    key = (explicit or getattr(settings, attr, None)
           or _key_resolver(resolver)())
    return key


def _require_direct_key(provider, explicit=None):
    """Resolve one direct backend's key, refusing with its message.

    Kilo's resolver returns the no-key sentinel rather than None, so
    this branch's refusal is unreachable for Kilo in practice -- the
    row is kept so the surface stays uniform.
    """
    key = explicit or _key_resolver(_DIRECT_KEY_SURFACE[provider][0])()
    if not key:
        raise HarnessError(_DIRECT_KEY_SURFACE[provider][2])
    return key


def _may_lend_threaded_key(governor, api_key, backend_label="meta"):
    """Whether the lane-threaded api_key may serve a direct backend (#449).

    Outside Meta mode api_key is the OpenRouter key (session.governor_for)
    and must never be posted to META_CHAT_URL; the same leak would land it on
    the Fireworks endpoint (#304). Only a governor that governor_for built for
    that backend vouches for it: key_info label "meta" or "fireworks" (never
    set by OpenRouter verification) on the governor whose own key is the
    threaded one.
    """
    if not api_key or governor is None:
        return False
    if getattr(governor, "api_key", None) != api_key:
        return False
    label = (getattr(governor, "key_info", None) or {}).get("label")
    return label == backend_label


def chat(transport, api_key, model, messages, max_tokens, reasoning_effort="auto",
         reasoning_token_budget=0.4, governor=None, enable_floor=True,
         max_price=None, provider_sort="price", meta_key=None,
         groq_key=None, cerebras_key=None, kilo_key=None,
         tokenrouter_key=None, nim_key=None, zai_key=None,
         cloudflare_key=None, google_key=None, cloudflare_account_id=None,
         bill_to_governor=True):
    """One chat completion with the spend governor's payload guards.

    Provider dispatch happens at the head: Fireworks model paths and
    bare Muse ids route to their direct lanes (the reasoning and
    provider-object rules below are the OpenRouter path's alone, taken
    by every other model).

    Reasoning is included whenever the effort mode resolves to a value --
    including the explicit disable ("off"/"none" => {"effort": "none"}) --
    and a provider rejection triggers one retry without the reasoning key
    (mandatory-reasoning routes reject the disable with HTTP 400; the retry
    then runs the provider default). A rejected attempt's billable cost is
    merged into the retry response. Every 200 response also passes cost
    accounting: a missing usage.cost is resolved here, once, so no lane can
    bill a paid call as $0.

    Billing ownership (#1086): on the OpenRouter path, a governor-bearing
    call is preflighted and its priced 200 response is booked into the
    governor here, exactly once -- a caller that drives chat/chat_routed
    directly is metered by default instead of silently uncapped. Layers
    that already own billing for their entry point (governed_completion
    and the lanes, which preflight and record the returned cost
    themselves) pass bill_to_governor=False so the call is never counted
    twice. Governors without the preflight/record_actual surface (minimal
    test doubles) are skipped, as with assert_no_tools above.
    """
    # Stealth preset gate (config.assert_stealth_gate): under
    # HARNESS_MODEL_PRESET=stealth, a non-qualifying model is refused here,
    # before any backend branch or HTTP call, on every backend.
    assert_stealth_gate(model)
    assert_free_gate(model)
    if is_meta_model_id(model):
        # #447/#449 P2: a bare Muse id claims the Meta lane, but the
        # threaded api_key is NOT trusted here. Outside Meta mode it is
        # the OpenRouter key (session.governor_for), and posting it to
        # META_CHAT_URL would be a cross-provider credential leak. An
        # explicit meta_key wins, then the configured Meta key; the
        # threaded key is used only when the governor vouches for Meta
        # mode (key_info label "meta", set by governor_for -- never an
        # OpenRouter-verified key). Otherwise fail closed with the
        # Meta-key message instead of falling back to another provider.
        key = meta_key or resolve_meta_key()
        if not key and _may_lend_threaded_key(governor, api_key):
            key = api_key
        if not key:
            raise HarnessError(
                "Meta key missing: set ~/.config/scmorc/meta.env, "
                "$HARNESS_CONFIG_DIR/meta.env (default: "
                "~/.config/harness/meta.env), META_API_KEY, or MUSE_API_KEY")
        if bill_to_governor:
            return _chat_meta(transport, key, model, messages, max_tokens,
                              governor=governor)
        return _chat_meta(transport, key, model, messages, max_tokens,
                          governor=governor, bill_to_governor=False)
    if is_fireworks_model_path(model):
        # #304: a confirmed Fireworks path names its own backend, and the
        # threaded api_key is normally the OpenRouter key -- posting it to
        # FIREWORKS_CHAT_URL would be a cross-provider credential leak. The
        # configured Fireworks key wins; the threaded key is used only when
        # the governor vouches it is the Fireworks key (key_info label
        # "fireworks", set by session.governor_for). No key at all refuses
        # here rather than falling back to another provider.
        key = resolve_fireworks_key()
        if not key and _may_lend_threaded_key(governor, api_key,
                                              backend_label="fireworks"):
            key = api_key
        if not key:
            raise HarnessError(
                "Fireworks key missing: set ~/.config/scmorc/fireworks.env, "
                "$HARNESS_CONFIG_DIR/fireworks.env (default: "
                "~/.config/harness/fireworks.env), FIREWORKS_API_KEY, or "
                "HARNESS_FIREWORKS_KEY")
        if bill_to_governor:
            return _chat_fireworks(
                transport, key, model, messages, max_tokens,
                governor=governor, reasoning_effort=reasoning_effort,
                reasoning_token_budget=reasoning_token_budget)
        return _chat_fireworks(
            transport, key, model, messages, max_tokens,
            governor=governor, reasoning_effort=reasoning_effort,
            reasoning_token_budget=reasoning_token_budget,
            bill_to_governor=False)
    if is_direct_compat_id(model):
        # W0.5 (#510): a namespaced direct id names its own backend. The
        # threaded api_key is the OpenRouter key (session.governor_for) and
        # must never be posted to a direct backend -- only an explicit key
        # for that backend or the configured key is used. No key at all
        # refuses here rather than falling back to another provider. The
        # per-provider surface (resolver + refusal text) is the one table,
        # _DIRECT_KEY_SURFACE; Kilo's sentinel is translated to an empty
        # posted key after resolution (see _kilo_dispatch_key).
        from .direct_compat import provider_for as _provider_for
        provider = _provider_for(model)
        explicit = {
            GROQ_PROVIDER: groq_key, CEREBRAS_PROVIDER: cerebras_key,
            KILO_PROVIDER: kilo_key, TOKENROUTER_PROVIDER: tokenrouter_key,
            NIM_PROVIDER: nim_key, ZAI_PROVIDER: zai_key,
            CLOUDFLARE_PROVIDER: cloudflare_key,
            GOOGLEAI_PROVIDER: google_key,
        }
        key = _require_direct_key(provider, explicit[provider])
        if provider == KILO_PROVIDER:
            key = _kilo_dispatch_key(key)
        if bill_to_governor:
            return _chat_direct(transport, key, model, messages, max_tokens,
                                governor=governor,
                                account_id=cloudflare_account_id)
        return _chat_direct(transport, key, model, messages, max_tokens,
                            governor=governor,
                            account_id=cloudflare_account_id,
                            bill_to_governor=False)
    canonical_model = strip_variant_suffix(model)
    if governor:
        governor.check_byok(canonical_model)
    # One owner preflights with the exact requested identity and reserves the
    # worst case for every possible provider call (including one reasoning
    # retry) before dispatch. Pricing is GD-1's snapshot of record.
    owner = _RouteBilling(
        governor, model=model, messages=messages, max_tokens=max_tokens,
        bill_to_governor=bill_to_governor,
        slots=_chat_reservation_slots(model, reasoning_effort), label="chat")
    if bill_to_governor:
        owner.begin()

    def build(with_reasoning, tokens=None):
        model_to_send = floor_model(model, enable_floor=enable_floor)
        payload = {"model": model_to_send, "messages": messages,
                   "max_tokens": tokens or max_tokens}
        provider_obj = {}
        if provider_sort:
            provider_obj["sort"] = provider_sort
        if max_price:
            provider_obj["max_price"] = max_price
        if provider_obj:
            payload["provider"] = provider_obj
        if with_reasoning:
            rp = _build_reasoning_param(canonical_model, reasoning_effort, max_tokens,
                                        reasoning_token_budget)
            if rp:
                payload["reasoning"] = rp
        if governor:
            try:
                governor.assert_no_tools(payload, canonical_model)
            except AttributeError:
                pass
        return payload

    def _book_success(usage, status, resp):
        """Book a priced 200 response into the governor (#1086).

        At this point usage["cost"] is the logical request's total: the
        transport and the reasoning retry fold dropped-attempt spend into
        it, and the estimation branch adds any carried retry_cost, so
        booking it here is exactly once per chat() call. A paid BYOK
        response is not booked -- its charge is invisible to this key,
        and the owning layers record_byok themselves. A booking that
        crosses the ceiling still lands (record_overrun, the
        governed_completion contract) and then raises, so the caller
        learns its cap was breached instead of reading a false $0.
        """
        if governor is None or not bill_to_governor:
            return
        try:
            cost = float(usage.get("cost") or 0.0)
        except (TypeError, ValueError):
            cost = 0.0
        if not math.isfinite(cost) or cost <= 0.0:
            owner.release()
            return
        if usage.get("is_byok"):
            is_free = getattr(governor, "is_free", None)
            if not (callable(is_free) and is_free(model)):
                owner.release()
                return
        owner.settle_response(cost, status, resp)

    def _account(status, resp, payload):
        if status != 200:
            uncertain = _ambiguous_http_response(owner, status, resp)
            if uncertain is not None:
                return status, uncertain
            if owner.active() and _reported_cost(resp) > 0:
                owner.settle(_reported_cost(resp), label=model)
            else:
                owner.release()
            return status, owner.metered_response(resp)

        usage = resp.get("usage") if isinstance(resp, dict) else None
        retry_cost = _retry_cost_value(usage)
        if isinstance(usage, dict):
            cost = usage.get("cost")
            valid_cost = (isinstance(cost, (int, float))
                          and not isinstance(cost, bool)
                          and math.isfinite(cost) and cost >= 0.0)
            if not valid_cost:
                usage.pop("cost", None)
                if governor is not None:
                    try:
                        _ensure_accounted(governor, model, resp, usage)
                    except HarnessError as exc:
                        # The cause is named on the surface, not buried in
                        # the chain: when _ensure_accounted refused because
                        # the model is unpriceable, the GD-1 refusal text
                        # is the reason this response cannot be accepted.
                        unknown = ProviderUsageUnknown(
                            f"provider omitted usage accounting for paid model "
                            f"'{model}'; refusing to accept a response "
                            f"whose cost cannot be established: {exc}",
                            known_cost=retry_cost)
                        account_unknown_usage(unknown, payload)
                        raise unknown from exc
                elif retry_cost > 0.0:
                    unknown = ProviderUsageUnknown(
                        "provider omitted final usage after a billed retry; "
                        "final request cost is unknown",
                        known_cost=retry_cost)
                    account_unknown_usage(unknown, payload)
                    raise unknown
                else:
                    return status, owner.metered_response(resp)
                # Retry cost is separate until the final attempt's missing
                # provider cost is estimated from its token counts.
                usage["cost"] += retry_cost
            _book_success(usage, status, resp)
            return status, owner.metered_response(resp)

        # A successful HTTP status without an object-shaped usage record is
        # still an unpriced provider call. Preserve any retry charges carried
        # in the synthetic envelope, book those once, and hold liability for
        # this final attempt instead of letting callers accept its content.
        if governor is not None and not governor.is_free(model):
            unknown = ProviderUsageUnknown(
                f"provider returned no usable usage accounting for paid model "
                f"'{model}'; refusing to bill blind",
                known_cost=retry_cost)
            account_unknown_usage(unknown, payload)
            raise unknown
        if retry_cost > 0.0:
            unknown = ProviderUsageUnknown(
                "provider omitted final usage after a billed retry; "
                "final request cost is unknown",
                known_cost=retry_cost)
            account_unknown_usage(unknown, payload)
            raise unknown
        owner.release()
        return status, owner.metered_response(resp)

    # A model already known to reject the reasoning parameter is called
    # without it from the first attempt, rather than paying for a doomed
    # request and a retry every single time.
    gov_supports = (governor is None or not hasattr(governor, "supports_reasoning")
                    or governor.supports_reasoning(canonical_model))
    want_reasoning = (_effort_to_send(reasoning_effort, model) is not None
                      and not reasoning_param_rejected(canonical_model)
                      and gov_supports)

    def account_unknown_usage(exc, payload, prior_cost=0.0):
        if prior_cost and not getattr(exc, "_chat_prior_cost_added", False):
            exc.add_known_cost(prior_cost)
            exc._chat_prior_cost_added = True
        if not getattr(exc, "usage_unknown", False):
            return
        known_cost = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
        reserved_cost = 0.0
        if (owner.active() and owner.token is not None
                and not getattr(exc, "cost_accounted", False)):
            prompt_text = "\n".join(
                str(message.get("content") or "")
                for message in (payload.get("messages") or [])
                if isinstance(message, dict))
            owner.mark_unknown(exc, prompt_text=prompt_text,
                               max_tokens=max_tokens)
            known_cost = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
            reserved_cost = max(0.0, float(
                getattr(exc, "reserved_cost", 0.0) or 0.0))
            emit("provider_usage_unknown", model=model,
                 known_cost=known_cost, reserved_cost=reserved_cost,
                 phase="openrouter")
            return
        if governor is not None and not getattr(exc, "cost_accounted", False):
            if known_cost > 0.0:
                try:
                    governor.record_actual(known_cost, model)
                except HarnessError:
                    governor.record_overrun(known_cost, model)
            try:
                prompt_text = "\n".join(
                    str(message.get("content") or "")
                    for message in (payload.get("messages") or [])
                    if isinstance(message, dict))
                prompt_price, completion_price = governor.fetch_pricing(
                    [model])[model]
                reserved_cost = (
                    estimate_prompt_tokens(prompt_text) * prompt_price
                    + max(0, int(max_tokens)) * completion_price)
            except Exception:
                # If price data is unavailable after an already-dispatched
                # call, hold the whole configured budget to prevent another
                # paid request from reusing it.
                try:
                    reserved_cost = max(
                        float(governor.max_cost), float(governor.remaining()))
                except Exception:
                    reserved_cost = max(0.01, float(getattr(governor, "max_cost", 0.0) or 0.0))
            retain = getattr(governor, "retain_unknown", None)
            if callable(retain) and reserved_cost > 0.0:
                retain(reserved_cost, model)
            exc.cost_accounted = True
            exc.reserved_cost = reserved_cost
        emit("provider_usage_unknown", model=model,
             known_cost=known_cost, reserved_cost=reserved_cost,
             phase="openrouter")

    def request(payload, attempt, prior_cost=0.0):
        started = time.monotonic()
        request_id = uuid.uuid4().hex
        emit("model_request_start", model=model, attempt=attempt,
             request_id=request_id)
        try:
            from .events import raise_if_provider_spend_limited
            raise_if_provider_spend_limited(known_cost=prior_cost, model=model)
            from .spend import SpendGovernor
            governed = isinstance(governor, SpendGovernor)
            with provider_request_context(request_id, model, attempt), route_wire_budget_context(governed):
                status, resp = transport.post(
                    OPENROUTER_CHAT_URL, api_key, payload)
            if not (governed and ambiguous_provider_status(status) and authoritative_usage_cost(resp) is None):
                raise_for_provider_spend_limit(
                    status, resp, known_cost=_reported_cost(resp) + prior_cost,
                    model=model)
        except ProviderSpendLimitError:
            emit("model_request_end", model=model, attempt=attempt,
                 request_id=request_id, outcome="error",
                 error_kind="provider_spend_limit",
                 duration_s=round(time.monotonic() - started, 2))
            raise
        except ProviderClientBlocked as exc:
            if governor is not None:
                if owner.active() and not getattr(exc, "cost_accounted", False):
                    if exc.known_cost > 0.0:
                        try:
                            owner.settle(exc.known_cost, label=model,
                                         propagate=True)
                        except HarnessError:
                            pass
                        exc.cost_accounted = True
                    else:
                        owner.release()
                account_provider_spend_limit(exc, governor, canonical_model)
            emit("model_request_end", model=model, attempt=attempt,
                 request_id=request_id, outcome="error",
                 error_kind="provider_client_blocked",
                 duration_s=round(time.monotonic() - started, 2))
            raise
        except (ToolCancelled, ProviderUsageUnknown) as exc:
            if getattr(exc, "usage_unknown", False):
                account_unknown_usage(exc, payload, prior_cost)
            emit("model_request_end", model=model, attempt=attempt,
                 request_id=request_id,
                 outcome=("cancelled" if isinstance(exc, ToolCancelled)
                          else "error"),
                 usage_unknown=bool(getattr(exc, "usage_unknown", False)),
                 duration_s=round(time.monotonic() - started, 2))
            raise
        except (OSError, TimeoutError) as exc:
            unknown = ProviderUsageUnknown(
                "Provider response was lost after dispatch; usage is unknown "
                "and this request will not be retransmitted automatically.",
                known_cost=prior_cost)
            account_unknown_usage(unknown, payload)
            emit("model_request_end", model=model, attempt=attempt,
                 request_id=request_id, outcome="error", usage_unknown=True,
                 duration_s=round(time.monotonic() - started, 2))
            raise unknown from exc
        except Exception as exc:
            emit("model_request_end", model=model, attempt=attempt,
                 request_id=request_id,
                 outcome=("cancelled" if type(exc).__name__ == "ToolCancelled"
                          else "error"),
                 duration_s=round(time.monotonic() - started, 2))
            raise
        emit("model_request_end", model=model, attempt=attempt,
             request_id=request_id,
             outcome="response", http_status=status,
             duration_s=round(time.monotonic() - started, 2))
        return status, resp

    def account_cancelled(exc, additional_cost=0.0):
        if getattr(exc, "cost_accounted", False):
            return
        exc.add_known_cost(additional_cost)
        if (governor is not None and exc.known_cost > 0.0
                and not exc.cost_accounted):
            if owner.active():
                try:
                    owner.settle(exc.known_cost, label=model, propagate=True)
                except HarnessError:
                    pass
            else:
                try:
                    governor.record_actual(exc.known_cost, model)
                except HarnessError:
                    # The provider has already billed this response. Preserve the
                    # real spend even when it crossed the configured ceiling, and
                    # keep cancellation as the user-visible outcome.
                    governor.record_overrun(exc.known_cost, model)
            exc.cost_accounted = True
        elif owner.active():
            owner.release()

    def account_spend_limit(exc, additional_cost=0.0):
        exc.known_cost = max(0.0, float(exc.known_cost or 0.0)) + max(
            0.0, float(additional_cost or 0.0))
        if (governor is not None and owner.active()
                and not getattr(exc, "cost_accounted", False)
                and exc.known_cost > 0.0):
            try:
                owner.settle(exc.known_cost, label=model, propagate=True)
            except HarnessError:
                pass
            exc.cost_accounted = True
        account_provider_spend_limit(exc, governor, canonical_model)
        emit("provider_spend_limit", model=canonical_model,
             http_status=exc.http_status,
             known_cost_usd=exc.known_cost)

    try:
        status, resp = request(build(want_reasoning), "primary")
    except ProviderSpendLimitError as exc:
        account_spend_limit(exc)
        clamped = affordable_retry_tokens(exc, max_tokens)
        if clamped is None:
            owner.release()
            raise
        if owner.active() and owner.token is None:
            owner = _RouteBilling(
                governor, model=model, messages=messages, max_tokens=clamped,
                bill_to_governor=bill_to_governor, slots=1,
                label="chat-retry")
            owner.begin()
        # The provider named the only request it will accept. Nothing was
        # billed for the refused attempt, so this retry is bounded by the
        # provider's own number rather than by a guess at the balance.
        eprint(f"[retry] provider says this key can afford {clamped} tokens; "
               f"retrying once at that budget instead of {max_tokens}.")
        from . import events as _events
        _events.emit("rotation", model=model, reason="affordable_budget",
                     max_tokens=clamped)
        try:
            retry_status, retry_resp = request(build(want_reasoning, clamped),
                                               "affordable_retry")
        except ProviderSpendLimitError:
            owner.release()
            raise
        return _account(retry_status, retry_resp, build(want_reasoning, clamped))
    except ToolCancelled as exc:
        account_cancelled(exc)
        raise
    if want_reasoning and status == 400:
        err = str(resp.get("error", {}).get("message", resp)
                  if isinstance(resp, dict) else resp).lower()
        if any(h in err for h in _REASONING_PARAM_ERR_HINTS):
            eprint(f"[retry] {model} rejected reasoning param; retrying without it.")
            note_reasoning_param_rejection(canonical_model)
            from . import events as _events
            _events.emit("rotation", model=model, reason="reasoning_param_rejected",
                         note="provider retry without the reasoning parameter")
            prior_cost = _reported_cost(resp)
            try:
                retry_status, retry_resp = request(
                    build(False), "reasoning_retry", prior_cost=prior_cost)
            except ProviderSpendLimitError as exc:
                account_spend_limit(exc)
                owner.release()
                raise
            except ToolCancelled as exc:
                account_cancelled(exc, prior_cost)
                raise
            retry_resp = _merge_retry_cost(retry_resp, prior_cost)
            return _account(retry_status, retry_resp, build(False))
    return _account(status, resp, build(want_reasoning))


def _retain_billed_but_unusable(governor, model, preflight_outcome, cost):
    """Retain unknown liability for a billed call with no usable output. (#340)

    Recon correction for #340: reported costs arrive in the provider
    ``usage.cost`` fields (settled through the governor) -- not from stale
    catalog snapshots -- and the key-billing gap is billed-but-unusable
    responses recorded at $0. An HTTP 200 dispatch is presumed billed, so
    when it yields no usable content and no reported cost, the pre-approved
    preflight worst case is retained as unknown liability (``retain_unknown``
    in :mod:`harness.spend`) instead of recording $0. A free-tier worst case
    is $0, so retention no-ops there without a free-model check; governors
    without ``retain_unknown`` (minimal test doubles) are skipped; nothing
    here may mask the caller's empty-body failure.
    """
    if cost or governor is None:
        return 0.0
    retain = getattr(governor, "retain_unknown", None)
    if not callable(retain):
        return 0.0
    try:
        worst = None
        if (isinstance(preflight_outcome, (tuple, list))
                and len(preflight_outcome) >= 1):
            worst = float(preflight_outcome[0])
    except (TypeError, ValueError):
        worst = None
    if worst is None or not (math.isfinite(worst) and worst > 0.0):
        return 0.0
    try:
        retained = float(retain(float(worst), model) or 0.0)
    except Exception:
        return 0.0
    emit("provider_usage_unknown", model=model, known_cost=0.0,
         reserved_cost=retained, phase="governed_completion",
         reason="billed_but_unusable_zero_cost")
    return retained


def governed_completion(transport, api_key, governor, model, prompt, max_tokens,
                        label="ask", reasoning_effort="auto",
                        reasoning_token_budget=0.4,
                        preserve_billed_overrun=False,
                        groq_key=None, cerebras_key=None, kilo_key=None,
                        tokenrouter_key=None, nim_key=None, zai_key=None,
                        cloudflare_key=None, google_key=None):
    """Single-shot governed call with provider-reported usage metadata.

    This is the sole preflight/chat/billing owner for direct text helpers.
    A real governor's selected chat route owns reservation and settlement;
    the wrapper never rebooks its response. Minimal test doubles retain the
    legacy outer accounting contract. The returned usage is copied after :func:`chat` has completed
    its cost normalization; callers do not estimate or bill it again.
    """
    if governor is None:
        from .errors import HarnessError
        raise HarnessError("governed_text requires a SpendGovernor")
    from .errors import HarnessError
    # Stealth preset gate: refuse a non-qualifying model before preflight
    # or any dispatch (this path's Meta branch bypasses chat()).
    assert_stealth_gate(model)
    assert_free_gate(model)
    governor.check_byok(model)
    preflight_outcome = governor.preflight(prompt, [(label, model, max_tokens, 0)])
    from .spend import SpendGovernor
    route_owner = isinstance(governor, SpendGovernor) or is_direct_compat_id(model)
    budget_overrun = None
    if is_meta_model_id(model):
        # Direct Meta lane: resolve the Meta key for this route (#449
        # P2). The threaded api_key is trusted only when the governor
        # vouches for Meta mode -- outside it, it is the OpenRouter key
        # (session.governor_for) and must never reach META_CHAT_URL.
        meta_key = resolve_meta_key()
        if not meta_key and _may_lend_threaded_key(governor, api_key):
            meta_key = api_key
        if not meta_key:
            raise HarnessError(
                "Meta key missing: set ~/.config/scmorc/meta.env, "
                "$HARNESS_CONFIG_DIR/meta.env (default: "
                "~/.config/harness/meta.env), META_API_KEY, or MUSE_API_KEY")
        try:
            status, resp = _chat_meta(
                transport, meta_key, model,
                [{"role": "user", "content": prompt}], max_tokens,
                governor=governor, bill_to_governor=route_owner)
        except HarnessError as exc:
            paid_response = getattr(exc, "route_billed_response", None)
            if not (route_owner and preserve_billed_overrun and exc.cost_accounted and paid_response is not None):
                raise
            status, resp = paid_response
            budget_overrun = str(exc)
    else:
        # A namespaced direct id names its own backend inside chat(): the
        # threaded key wins for that backend, then the configured key --
        # exactly the explicit-then-configured surface of the Meta branch
        # above, minus the lend. The threaded api_key is the OpenRouter key
        # outside direct modes and is never posted to a direct backend.
        try:
            status, resp = chat(transport, api_key, model,
                                [{"role": "user", "content": prompt}],
                                max_tokens, reasoning_effort=reasoning_effort,
                                reasoning_token_budget=reasoning_token_budget,
                                governor=governor,
                                groq_key=groq_key, cerebras_key=cerebras_key,
                                kilo_key=kilo_key,
                                tokenrouter_key=tokenrouter_key,
                                nim_key=nim_key, zai_key=zai_key,
                                cloudflare_key=cloudflare_key,
                                google_key=google_key,
                                # The real route owns the reservation and book;
                                # minimal test doubles use outer accounting.
                                bill_to_governor=route_owner)
        except HarnessError as exc:
            paid_response = getattr(exc, "route_billed_response", getattr(exc, "direct_billed_response", None))
            if not (route_owner and preserve_billed_overrun and exc.cost_accounted
                    and paid_response is not None):
                raise
            status, resp = paid_response
            budget_overrun = str(exc)
    if status != 200:
        from .results import _http_error
        evidence = route_unknown_evidence(resp, governor)
        if evidence:
            exc = ProviderUsageUnknown(_http_error(status, resp), known_cost=evidence["known_cost"],
                                       reserved_cost=evidence["reserved_cost"])
            exc.cost_accounted = True
            raise exc
        raise HarnessError(_http_error(status, resp))
    content, finish_reason, cost, is_byok = extract_content_and_cost(resp)
    if is_byok:
        governor.record_byok(model)
        raise HarnessError(
            f"response for {model} was BYOK-routed; spend is not tracked on "
            "this key, so the call is refused")
    if cost and not route_owner:
        try:
            governor.record_actual(cost, model)
        except HarnessError as exc:
            # A post-dispatch provider price/usage mismatch cannot undo the
            # charge. Book it, attach the exact amount, and let a bounded
            # answer lane return already-paid useful content without making
            # the next Jev call. Other callers retain the existing raise.
            governor.record_overrun(cost, model)
            exc.known_cost = float(cost)
            exc.cost_accounted = True
            if not preserve_billed_overrun:
                raise
            budget_overrun = str(exc)
    if not content or not content.strip():
        _retain_billed_but_unusable(governor, model, preflight_outcome, cost)
        raise HarnessError(f"empty response body from {model}")
    usage = resp.get("usage") if isinstance(resp, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    return {
        "content": content,
        "cost": float(cost or 0.0),
        "model": model,
        "finish_reason": finish_reason,
        "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens")),
        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
        "cost_estimated": bool(usage.get("cost_estimated", False)),
        **({"budget_overrun": budget_overrun} if budget_overrun else {}),
    }


def governed_text(transport, api_key, governor, model, prompt, max_tokens,
                  label="ask", reasoning_effort="auto",
                  reasoning_token_budget=0.4):
    """Backward-compatible ``(content, cost)`` view of governed completion."""
    completion = governed_completion(
        transport, api_key, governor, model, prompt, max_tokens,
        label=label, reasoning_effort=reasoning_effort,
        reasoning_token_budget=reasoning_token_budget)
    return completion["content"], completion["cost"]


def _usage_counts(usage):
    """(prompt, completion) token counts; non-numeric counts read as zero."""
    try:
        return (int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0))
    except (TypeError, ValueError):
        return 0, 0


def _ensure_fireworks_accounted(offer, usage):
    """Estimate a missing Fireworks usage.cost from the pack's Standard rates.

    The same fail-closed rule as the OpenRouter path: with neither a cost nor
    token counts the call is refused rather than booked as free.
    """
    prompt_tokens, completion_tokens = _usage_counts(usage)
    if not prompt_tokens and not completion_tokens:
        raise HarnessError(
            f"Fireworks omitted usage accounting (no cost, no token counts) for "
            f"'{offer.model}'; refusing to bill blind")
    usage["cost"] = cost_estimate(offer, prompt_tokens, completion_tokens)
    usage["cost_estimated"] = True


def _chat_fireworks(transport, api_key, model, messages, max_tokens,
                    governor=None, reasoning_effort="auto",
                    reasoning_token_budget=0.4, bill_to_governor=True):
    """One Fireworks chat completion.

    No OpenRouter provider object and no floor, but the reasoning control the
    calling lane resolved IS sent (#304). Leaving it out silently broke the
    vote lane's own contract: a vote asks for reasoning off, a reasoning-first
    Fireworks model then spends the whole vote budget on ``reasoning_content``
    and returns no ``content``, and the panel rejects a body the lane had
    explicitly asked to be non-reasoning. A provider that rejects the
    parameter is learned and retried once without it -- the same shape the
    OpenRouter path uses, so the learning stays provider-neutral.

    The worst case is checked against the local budget before anything is
    sent, and a possible reasoning rejection reserves the second call.
    """
    offer = resolve_offer(model)
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
    # Fireworks' OpenAI-shaped surface honours a TOP-LEVEL ``reasoning_effort``
    # and ignores the nested OpenRouter ``reasoning`` object. Measured on the
    # real verify prompt at the vote budget (4096): nested-disabled still spent
    # all 4096 tokens on reasoning_content and returned no content, while
    # reasoning_effort "none" returned 1613 chars with zero reasoning (#304).
    # The lane's control therefore travels in the shape this provider reads.
    effort_to_send = None
    if not reasoning_param_rejected(model):
        effort_to_send = _effort_to_send(reasoning_effort, model)
    if effort_to_send:
        payload["reasoning_effort"] = effort_to_send
    worst_estimate = 0.0
    if governor is not None:
        governor.check_byok(model)
        governor.assert_no_tools(payload, model)
        prompt_text = "\n".join(str(m.get("content", "")) for m in messages)
        worst_estimate = cost_estimate(
            offer, estimate_prompt_tokens(prompt_text), max_tokens)
        # No doubling here: the panel's preflight already reserves one slot per
        # reasoning-capable attempt (`_chat_reservation_slots`), so charging the
        # retry again inside the single-call check double-counts it and refuses
        # budgets that the reserved worst case already covers.
        governor.assert_fireworks_budget(worst_estimate, model)
    owner = _RouteBilling(
        governor, model=model, messages=messages, max_tokens=max_tokens,
        bill_to_governor=bill_to_governor,
        slots=(2 if effort_to_send else 1), label="fireworks")
    if bill_to_governor:
        owner.begin()
    status, resp = _route_post(
        owner, transport, FIREWORKS_CHAT_URL, api_key, payload)
    if effort_to_send and status == 400:
        err = str(resp.get("error", {}).get("message", resp)
                  if isinstance(resp, dict) else resp).lower()
        if any(hint in err for hint in _REASONING_PARAM_ERR_HINTS):
            eprint(f"[retry] {model} rejected reasoning param; retrying without it.")
            note_reasoning_param_rejection(model)
            from . import events as _events
            _events.emit("rotation", model=model,
                         reason="reasoning_param_rejected",
                         note="provider retry without the reasoning parameter")
            prior_cost = _reported_cost(resp)
            payload.pop("reasoning_effort", None)
            status, retry_resp = _route_post(
                owner, transport, FIREWORKS_CHAT_URL, api_key, payload, prior_cost=prior_cost)
            resp = _merge_retry_cost(retry_resp, prior_cost)
    if status != 200:
        uncertain = _ambiguous_http_response(owner, status, resp)
        if uncertain is not None:
            return status, uncertain
    if governor is not None and status == 200 and isinstance(resp, dict):
        usage = resp.get("usage")
        if isinstance(usage, dict):
            retry_cost = _retry_cost_value(usage)
            if not valid_reported_cost(usage.get("cost")):
                # A present-but-unusable cost is not a priced call: normalize
                # it exactly like a missing one instead of letting it pass
                # through as free -- the rule the Meta lane follows (#449).
                usage.pop("cost", None)
                try:
                    _ensure_fireworks_accounted(offer, usage)
                except HarnessError as exc:
                    unknown = ProviderUsageUnknown(str(exc), known_cost=retry_cost)
                    _settle_route_exception(owner, unknown)
                    raise unknown from exc
                usage["cost"] += retry_cost
            if owner.active():
                if usage.get("is_byok"):
                    owner.release()
                    return status, owner.metered_response(resp)
                cost = usage.get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) \
                        and math.isfinite(cost) and cost > 0.0:
                    owner.settle_response(float(cost), status, resp)
                else:
                    owner.release()
        elif governor is not None:
            if not governor.is_free(model):
                unknown = ProviderUsageUnknown("Paid provider returned no usable usage; refusing to bill blind")
                _settle_route_exception(owner, unknown)
                raise unknown
            owner.release()
    elif governor is not None and status == 200 and not governor.is_free(model):
        unknown = ProviderUsageUnknown("Paid provider returned malformed response or usage; refusing to bill blind")
        _settle_route_exception(owner, unknown)
        raise unknown
    elif owner.active():
        reported = _reported_cost(resp)
        if reported > 0:
            owner.settle(reported, label=model)
        else:
            owner.release()
    return status, owner.metered_response(resp)


def _ensure_direct_accounted(offer, usage):
    """Estimate a missing direct-backend usage.cost from the committed rates.

    The same fail-closed rule as the Fireworks path: with neither a cost nor
    token counts the call is refused rather than booked as free.
    """
    prompt_tokens, completion_tokens = _usage_counts(usage)
    if not prompt_tokens and not completion_tokens:
        raise HarnessError(
            f"direct backend omitted usage accounting (no cost, no token "
            f"counts) for '{offer.model}'; refusing to bill blind")
    usage["cost"] = direct_cost_estimate(offer, prompt_tokens,
                                         completion_tokens)
    usage["cost_estimated"] = True


def _chat_direct(transport, api_key, model, messages, max_tokens,
                 governor=None, account_id=None, bill_to_governor=True):
    """One generic OpenAI-compatible chat completion (W0.5 #510).

    The payload is the plain OpenAI shape -- ``model`` (the provider-native
    wire id), ``messages``, ``max_tokens`` -- with no provider object, no
    floor, and no reasoning parameter. The worst case is checked against the
    governor's remaining budget before anything is sent. ``account_id`` is
    the Settings-carried Cloudflare account id, threaded to the URL builder
    (only the Cloudflare backend consults it).
    """
    offer = resolve_direct_offer(model)
    payload = {"model": direct_wire_model(model), "messages": messages,
               "max_tokens": max_tokens}
    prompt_text = "\n".join(str(m.get("content", "")) for m in messages)
    worst_estimate = 0.0
    if governor is not None:
        governor.check_byok(model)
        governor.assert_no_tools(payload, model)
        worst_estimate = direct_cost_estimate(
            offer, estimate_prompt_tokens(prompt_text), max_tokens)
        # An opt-out owner is still subject to the current cap (including
        # retained unknown liability); only booking a returned cost is opted out.
        remaining = governor.remaining()
        if worst_estimate > remaining:
            raise HarnessError(
                f"direct backend spend ${worst_estimate:.6f} would exceed the "
                f"remaining budget ${remaining:.6f} for "
                f"'{model}'; refusing to send")
    owner = _RouteBilling(
        governor, model=model, messages=messages, max_tokens=max_tokens,
        bill_to_governor=bill_to_governor, slots=1, label="direct")
    if bill_to_governor:
        owner.begin()
    status, resp = _route_post(
        owner, transport, direct_chat_url_for(model, account_id=account_id),
        api_key, payload)
    if status != 200:
        _ambiguous_http_response(owner, status, resp, return_status=False)
    if governor is not None and status == 200 and isinstance(resp, dict):
        usage = resp.get("usage")
        if isinstance(usage, dict):
            if not valid_reported_cost(usage.get("cost")):
                # A present-but-unusable cost is not a priced call: normalize
                # it exactly like a missing one instead of letting it pass
                # through as free -- the rule the Meta lane follows (#449).
                usage.pop("cost", None)
                try:
                    _ensure_direct_accounted(offer, usage)
                except HarnessError as exc:
                    unknown = ProviderUsageUnknown(str(exc))
                    _settle_route_exception(owner, unknown)
                    raise unknown from exc
            if owner.active():
                if usage.get("is_byok"):
                    # The wrapper retains its pre-existing refusal/record_byok
                    # ownership; an invisible BYOK charge is not booked as a
                    # tracked provider amount by the route below it.
                    owner.release()
                    return status, owner.metered_response(resp)
                cost = usage.get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) \
                        and math.isfinite(cost) and cost > 0.0:
                    try:
                        owner.settle(float(cost), label=model)
                    except HarnessError as exc:
                        if exc.cost_accounted:
                            exc.direct_billed_response = (status, resp)
                        raise
                else:
                    owner.release()
        elif worst_estimate > 0:
            unknown = ProviderUsageUnknown("Direct provider returned no usable usage; refusing to bill blind")
            _settle_route_exception(owner, unknown)
            raise unknown
        elif owner.active():
            owner.release()
    elif governor is not None and status == 200 and worst_estimate > 0:
        unknown = ProviderUsageUnknown("Direct provider returned malformed response or usage; refusing to bill blind")
        _settle_route_exception(owner, unknown)
        raise unknown
    elif governor is not None:
        reported = _reported_cost(resp)
        if reported > 0:
            if owner.active():
                owner.settle(reported, label=model)
        elif status in (400, 401, 402, 403, 404, 405, 422, 429) or authoritative_usage_cost(resp) is not None:
            owner.release()
        else:
            unknown = ProviderUsageUnknown("Direct provider outcome has unknown usage")
            _settle_route_exception(owner, unknown)
            raise unknown
    return status, owner.metered_response(resp)


def _ensure_meta_accounted(offer, usage):
    """Estimate a missing Meta usage.cost from the committed Muse rates.

    The Meta API reports token counts but no cost. The same fail-closed
    rule as the Fireworks path: with neither a cost nor token counts the
    call is refused rather than booked as free.
    """
    prompt_tokens, completion_tokens = _usage_counts(usage)
    if not prompt_tokens and not completion_tokens:
        raise HarnessError(
            f"Meta omitted usage accounting (no cost, no token counts) for "
            f"'{offer.model}'; refusing to bill blind")
    usage["cost"] = meta_cost_estimate(offer, prompt_tokens, completion_tokens)
    usage["cost_estimated"] = True


def _chat_meta(transport, api_key, model, messages, max_tokens,
               governor=None, bill_to_governor=True):
    """One direct Meta chat completion.

    The payload is plain: no OpenRouter provider object, no floor, and no
    reasoning parameter, mirroring the Fireworks lane's conservative shape.
    The worst case is checked against the local Meta budget before anything
    is sent.
    """
    offer = resolve_meta_offer(model)
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
    prompt_text = "\n".join(str(m.get("content", "")) for m in messages)
    if governor is not None:
        governor.check_byok(model)
        governor.assert_no_tools(payload, model)
        worst = meta_cost_estimate(
            offer, estimate_prompt_tokens(prompt_text), max_tokens)
        governor.assert_meta_budget(worst, model)
    owner = _RouteBilling(
        governor, model=model, messages=messages, max_tokens=max_tokens,
        bill_to_governor=bill_to_governor, slots=1, label="meta")
    if bill_to_governor:
        owner.begin()
    status, resp = _route_post(owner, transport, META_CHAT_URL, api_key, payload)
    if status != 200:
        uncertain = _ambiguous_http_response(owner, status, resp)
        if uncertain is not None:
            return status, uncertain
    if status == 200 and isinstance(resp, dict):
        usage = resp.get("usage")
        if isinstance(usage, dict):
            # #449 P2: a present-but-unusable cost (null, non-numeric,
            # negative, non-finite) is not a priced call -- normalize it
            # exactly like the OpenRouter _account path instead of passing
            # it through.
            cost = usage.get("cost")
            valid_cost = (isinstance(cost, (int, float))
                          and not isinstance(cost, bool)
                          and math.isfinite(cost) and cost >= 0.0)
            if not valid_cost:
                usage.pop("cost", None)
                try:
                    _ensure_meta_accounted(offer, usage)
                except HarnessError as exc:
                    if governor is None:
                        owner.release()
                        raise
                    unknown = ProviderUsageUnknown(
                        f"Meta omitted usage accounting (no cost, no token "
                        f"counts) for '{offer.model}'; refusing to bill blind",
                        known_cost=0.0)
                    # Keep the known pre-dispatch reservation intact, then
                    # preserve the historical conservative full-ceiling
                    # fallback if a fresh rate estimate itself is unavailable.
                    _settle_route_exception(owner, unknown)
                    try:
                        meta_cost_estimate(offer, estimate_prompt_tokens(prompt_text), max_tokens)
                    except Exception:
                        ceiling = max(float(governor.max_cost), float(governor.remaining()))
                        extra = max(0.0, ceiling - unknown.reserved_cost)
                        unknown.reserved_cost += governor.retain_unknown(extra, model)
                    raise unknown from exc
            if owner.active():
                if usage.get("is_byok"):
                    owner.release()
                    return status, owner.metered_response(resp)
                cost = usage.get("cost")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool) \
                        and math.isfinite(cost) and cost > 0.0:
                    owner.settle_response(float(cost), status, resp)
                else:
                    owner.release()
        elif governor is not None:
            if not governor.is_free(model):
                unknown = ProviderUsageUnknown("Paid provider returned no usable usage; refusing to bill blind")
                _settle_route_exception(owner, unknown)
                raise unknown
            owner.release()
    elif governor is not None and status == 200 and not governor.is_free(model):
        unknown = ProviderUsageUnknown("Paid provider returned malformed response or usage; refusing to bill blind")
        _settle_route_exception(owner, unknown)
        raise unknown
    elif owner.active():
        reported = _reported_cost(resp)
        if reported > 0:
            owner.settle(reported, label=model)
        else:
            owner.release()
    return status, owner.metered_response(resp)


def _book_unknown_meta(governor, unknown, payload, model, offer, max_tokens):
    """Book a Meta usage-unknown refusal against the governor (#449 P2).

    The provider may already have billed the request, so the worst case
    for this payload is retained as unresolved liability (every later
    preflight refuses further spend) and the refusal is emitted -- the
    Meta-lane mirror of chat()'s account_unknown_usage.
    """
    prompt_text = "\n".join(
        str(m.get("content", "")) for m in (payload.get("messages") or [])
        if isinstance(m, dict))
    try:
        reserved_cost = meta_cost_estimate(
            offer, estimate_prompt_tokens(prompt_text), max_tokens)
    except Exception:
        try:
            reserved_cost = max(
                float(governor.max_cost), float(governor.remaining()))
        except Exception:
            reserved_cost = max(0.01, float(getattr(governor, "max_cost", 0.0) or 0.0))
    retain = getattr(governor, "retain_unknown", None)
    if callable(retain) and reserved_cost > 0.0:
        # The Meta wire-model label attributes this liability to the
        # Meta cap as well (SpendGovernor.retain_unknown, #449 P2), so a
        # later Meta dispatch cannot pass the local Meta budget on top
        # of this unknown-cost refusal.
        retain(reserved_cost, model)
    unknown.reserved_cost = max(0.0, float(reserved_cost or 0.0))
    unknown.cost_accounted = True
    emit("provider_usage_unknown", model=model,
         known_cost=unknown.known_cost, reserved_cost=unknown.reserved_cost,
         phase="meta")


def chat_for_route(route, transport, openrouter_key, fireworks_key, messages,
                   max_tokens, governor=None, meta_key=None,
                   reasoning_effort="auto", reasoning_token_budget=0.4,
                   groq_key=None, cerebras_key=None, kilo_key=None,
                   tokenrouter_key=None, nim_key=None, zai_key=None,
                   cloudflare_key=None, google_key=None,
                   cloudflare_account_id=None, bill_to_governor=True):
    """Dispatch one call to the provider a Route names.

    OpenRouter routes go through the unchanged chat() path, including the
    reasoning options a lane may have set. Fireworks, Meta, and generic
    direct (Groq/Cerebras/Kilo/TokenRouter/NIM/Z.ai) routes use their
    plain direct payloads and never reach OpenRouter.
    """
    # Stealth preset gate: refuse a non-qualifying route before dispatch.
    assert_stealth_gate(route.wire_model)
    assert_free_gate(route.wire_model)
    if route.provider == META_PROVIDER:
        if not meta_key:
            raise HarnessError(
                "Meta key missing: set ~/.config/scmorc/meta.env, "
                "$HARNESS_CONFIG_DIR/meta.env (default: "
                "~/.config/harness/meta.env), META_API_KEY, or MUSE_API_KEY")
        if bill_to_governor:
            return _chat_meta(transport, meta_key, route.wire_model,
                              messages, max_tokens, governor)
        return _chat_meta(transport, meta_key, route.wire_model,
                          messages, max_tokens, governor,
                          bill_to_governor=False)
    if route.provider in (GROQ_PROVIDER, CEREBRAS_PROVIDER, KILO_PROVIDER,
                          TOKENROUTER_PROVIDER, NIM_PROVIDER, ZAI_PROVIDER,
                          CLOUDFLARE_PROVIDER, GOOGLEAI_PROVIDER):
        # W0.5 (#510): the key surface follows the backend the route names,
        # exactly as the Fireworks/Meta branches do. Without the
        # configured-key fallback a settings-less lane would refuse even
        # when a key is installed. The surface itself (resolver + refusal
        # text) is the one table, _DIRECT_KEY_SURFACE; Kilo's sentinel is
        # translated to an empty posted key (see _kilo_dispatch_key).
        explicit = {
            GROQ_PROVIDER: groq_key, CEREBRAS_PROVIDER: cerebras_key,
            KILO_PROVIDER: kilo_key, TOKENROUTER_PROVIDER: tokenrouter_key,
            NIM_PROVIDER: nim_key, ZAI_PROVIDER: zai_key,
            CLOUDFLARE_PROVIDER: cloudflare_key,
            GOOGLEAI_PROVIDER: google_key,
        }
        direct_key = _require_direct_key(route.provider,
                                         explicit[route.provider])
        if route.provider == KILO_PROVIDER:
            direct_key = _kilo_dispatch_key(direct_key)
        if bill_to_governor:
            return _chat_direct(transport, direct_key, route.wire_model,
                                messages, max_tokens, governor,
                                account_id=cloudflare_account_id)
        return _chat_direct(transport, direct_key, route.wire_model,
                            messages, max_tokens, governor,
                            account_id=cloudflare_account_id,
                            bill_to_governor=False)
    if route.provider == FIREWORKS_PROVIDER:
        if not fireworks_key:
            raise HarnessError(
                "Fireworks key missing: set ~/.config/scmorc/fireworks.env, "
                "$HARNESS_CONFIG_DIR/fireworks.env (default: "
                "~/.config/harness/fireworks.env), or FIREWORKS_API_KEY")
        if bill_to_governor:
            return _chat_fireworks(transport, fireworks_key, route.wire_model,
                                   messages, max_tokens, governor,
                                   reasoning_effort=reasoning_effort,
                                   reasoning_token_budget=reasoning_token_budget)
        return _chat_fireworks(transport, fireworks_key, route.wire_model,
                               messages, max_tokens, governor,
                               reasoning_effort=reasoning_effort,
                               reasoning_token_budget=reasoning_token_budget,
                               bill_to_governor=False)
    return chat(transport, openrouter_key, route.wire_model, messages, max_tokens,
                reasoning_effort, reasoning_token_budget, governor,
                bill_to_governor=bill_to_governor)


def chat_routed(transport, api_key, model, messages, max_tokens,
                reasoning_effort="auto", reasoning_token_budget=0.4,
                governor=None, *, settings=None, meta_key=None,
                fireworks_key=None, groq_key=None, cerebras_key=None,
                kilo_key=None, tokenrouter_key=None, nim_key=None,
                zai_key=None, cloudflare_key=None, google_key=None,
                cloudflare_account_id=None, bill_to_governor=True):
    """Resolve *model* to its backend and dispatch through that route.

    The single entry point for lanes that hold a model id -- panel seats, the
    judge, the convergence specialist, apply and verify. A Muse id dispatches
    to the Meta endpoint and a Fireworks path to Fireworks; neither can reach
    OpenRouter (issue #447), because the provider comes from
    ``routing_table.route_for_model`` rather than from a ``chat()`` branch.

    The key surface follows the backend the route names: an explicit
    argument wins, then the setting that feeds that backend, then the
    configured Meta key. The lane-threaded key is used only when Meta
    mode is positively established -- under the Muse preset it IS the
    Meta key (session.governor_for); outside Meta mode it is the
    OpenRouter key and must never be posted to META_CHAT_URL (#449 P2).
    With no key at all the dispatch refuses with the Meta-key message
    instead of falling back.
    """
    from .routing_table import route_for_model
    # Stealth preset gate, settings-aware: refuse before any key surface
    # or dispatch work when this lane's settings carry the preset.
    assert_stealth_gate(model, settings=settings)
    assert_free_gate(model, settings=settings)
    route = route_for_model(model, settings=settings)
    if route.provider == META_PROVIDER:
        meta_key = (meta_key
                    or getattr(settings, "meta_key", None)
                    or resolve_meta_key())
        if not meta_key:
            use_meta = bool(getattr(settings, "use_meta", False))
            if (use_meta or _may_lend_threaded_key(governor, api_key)) \
                    and api_key:
                meta_key = api_key
    elif route.provider == FIREWORKS_PROVIDER:
        # #304: the key surface follows the backend the route names, exactly
        # as the Meta branch does. Without the configured-key fallback a
        # settings-less lane (the panel's judge and vote seats) reached
        # chat_for_route with no Fireworks key and refused even when a key
        # was installed.
        fireworks_key = (fireworks_key
                         or getattr(settings, "fireworks_key", None)
                         or resolve_fireworks_key())
    elif route.provider in (GROQ_PROVIDER, CEREBRAS_PROVIDER, KILO_PROVIDER,
                            TOKENROUTER_PROVIDER, NIM_PROVIDER,
                            ZAI_PROVIDER, CLOUDFLARE_PROVIDER,
                            GOOGLEAI_PROVIDER):
        # W0.5 (#510): same key-surface rule for the generic direct
        # backends -- the settings surface feeds the route's backend.
        # The resolution itself is the one table, _DIRECT_KEY_SURFACE.
        explicit = {
            GROQ_PROVIDER: groq_key, CEREBRAS_PROVIDER: cerebras_key,
            KILO_PROVIDER: kilo_key, TOKENROUTER_PROVIDER: tokenrouter_key,
            NIM_PROVIDER: nim_key, ZAI_PROVIDER: zai_key,
            CLOUDFLARE_PROVIDER: cloudflare_key,
            GOOGLEAI_PROVIDER: google_key,
        }
        resolved = {provider: _direct_key_for_provider(
            provider, explicit[provider], settings=settings)
            for provider in _DIRECT_KEY_SURFACE}
        groq_key = resolved[GROQ_PROVIDER]
        cerebras_key = resolved[CEREBRAS_PROVIDER]
        kilo_key = resolved[KILO_PROVIDER]
        tokenrouter_key = resolved[TOKENROUTER_PROVIDER]
        nim_key = resolved[NIM_PROVIDER]
        zai_key = resolved[ZAI_PROVIDER]
        cloudflare_key = resolved[CLOUDFLARE_PROVIDER]
        google_key = resolved[GOOGLEAI_PROVIDER]
        cloudflare_account_id = (
            cloudflare_account_id
            or getattr(settings, "cloudflare_account_id", None))
    return chat_for_route(
        route, transport, api_key, fireworks_key, messages, max_tokens,
        governor=governor, meta_key=meta_key,
        reasoning_effort=reasoning_effort,
        reasoning_token_budget=reasoning_token_budget,
        groq_key=groq_key, cerebras_key=cerebras_key, kilo_key=kilo_key,
        tokenrouter_key=tokenrouter_key, nim_key=nim_key,
        zai_key=zai_key, cloudflare_key=cloudflare_key,
        google_key=google_key,
        cloudflare_account_id=cloudflare_account_id,
        bill_to_governor=bill_to_governor)


def chat_ladder(settings) -> list:
    """Single-owner chat lane ladder: tier-1 head + free panel + paid escalation when allowed.

    HG-ms-parity: the last-resort head comes from the settings pool / config
    constants -- chat.py never hardcodes a provider model id.
    """
    from .config import FREE_JUDGE, FREE_PANEL_POOL
    head = None
    for candidate in (
        getattr(settings, "tier1_model", None),
        getattr(settings, "judge", None),
        (list(getattr(settings, "panel_pool", []) or []) or [None])[0],
        FREE_JUDGE,
        (list(FREE_PANEL_POOL) or [None])[0],
    ):
        if candidate:
            head = candidate
            break
    models = [head] if head else []
    for m in list(getattr(settings, "panel_pool", []) or []):
        if m not in models:
            models.append(m)
    if getattr(settings, "allow_escalation", False) and getattr(settings, "escalation_pool", None):
        for m in getattr(settings, "escalation_pool"):
            if m not in models:
                models.append(m)
    return models
