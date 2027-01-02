"""W0.5 (#510): generic OpenAI-compatible direct backends (Groq, Cerebras, Kilo, TokenRouter, NIM, Z.ai, Cloudflare Workers AI, Google AI Studio).

A model reaches a direct backend only when it is named by its Harness
namespace id (``groq/<wire>``, ``cerebras/<wire>``, ``kilo/<wire>``,
``tokenrouter/<wire>``, ``nim/<wire>``, ``zai/<wire>``,
``cloudflare/<wire>`` or ``googleai/<wire>``) and
that wire id has a committed offer below -- or a trustworthy refreshed
price from the provider's own catalog feed (``catalog_refresh``, which
never overrides a committed offer). Every other model stays on its
existing provider, so no existing pool, panel, or apply lane changes
dispatch because this module exists. An id carrying a ``groq/``,
``cerebras/`` or ``kilo/`` prefix but no committed offer fails closed: the
prefix claims the direct lane, and an unpriced model must never be routed
on a guess or booked as free.

Prices are the providers' published per-token list rates (Nov 2026: Groq
``openai/gpt-oss-20b`` $0.075/$0.30, ``openai/gpt-oss-120b`` $0.15/$0.60
per 1M input/output; Cerebras ``gpt-oss-120b`` $0.35/$0.75, ``qwen-3-32b``
$0.40/$0.80 per 1M; Kilo ``stealth/glyph-cluster`` $0.00/$0.00 -- the $0
committed rate is Kilo's published free rate for that model, not a guess).
The provider-reported
``usage.cost`` always wins; the committed rates only price a response that
carries token counts but no cost (exactly the Fireworks lane's rule), and a
response with neither is refused rather than booked as free.

Committed wire ids are the currently self-serve ones, attested per provider
below. On Cloudflare Workers AI that includes two Llama wire ids
(``@cf/meta/llama-3.3-70b-instruct-fp8-fast`` and
``@cf/meta/llama-3.1-8b-instruct``), attested in the operator account's live
model search and priced against its free Neuron allocation (see
CLOUDFLARE_OFFERS). Wire ids that are not self-serve on a provider's own
surface are not committed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .config import (CEREBRAS_BASE_URL, CEREBRAS_MODEL_PREFIX,
                     CEREBRAS_PROVIDER, CLOUDFLARE_BASE_URL_TEMPLATE,
                     CLOUDFLARE_MODEL_PREFIX, CLOUDFLARE_PROVIDER,
                     GOOGLEAI_BASE_URL, GOOGLEAI_MODEL_PREFIX,
                     GOOGLEAI_PROVIDER,
                     GROQ_BASE_URL, GROQ_MODEL_PREFIX,
                     GROQ_PROVIDER, KILO_BASE_URL, KILO_MODEL_PREFIX,
                     KILO_PROVIDER, NIM_BASE_URL, NIM_MODEL_PREFIX,
                     NIM_PROVIDER, TOKENROUTER_BASE_URL,
                     TOKENROUTER_MODEL_PREFIX, TOKENROUTER_PROVIDER,
                     ZAI_BASE_URL, ZAI_MODEL_PREFIX, ZAI_PROVIDER,
                     resolve_cloudflare_account_id)
from .errors import HarnessError

#: Env names that override the default base URLs (no network at import or
#: config time; read when a call is dispatched).
GROQ_BASE_URL_ENV = "HARNESS_GROQ_BASE_URL"
CEREBRAS_BASE_URL_ENV = "HARNESS_CEREBRAS_BASE_URL"
KILO_BASE_URL_ENV = "HARNESS_KILO_BASE_URL"
TOKENROUTER_BASE_URL_ENV = "HARNESS_TOKENROUTER_BASE_URL"
NIM_BASE_URL_ENV = "HARNESS_NIM_BASE_URL"
ZAI_BASE_URL_ENV = "HARNESS_ZAI_BASE_URL"
CLOUDFLARE_BASE_URL_ENV = "HARNESS_CLOUDFLARE_BASE_URL"
GOOGLEAI_BASE_URL_ENV = "HARNESS_GOOGLEAI_BASE_URL"

#: OpenAI-compatible chat path appended to the base URL.
CHAT_COMPLETIONS_PATH = "/chat/completions"


@dataclass(frozen=True)
class DirectOffer:
    """One committed direct-backend offer for one namespaced model id."""

    model: str       # Harness id, e.g. "groq/openai/gpt-oss-120b"
    wire: str        # provider-native id posted on the wire
    provider: str    # GROQ/CEREBRAS/KILO/TOKENROUTER/NIM/ZAI/CLOUDFLARE/
                     # GOOGLEAI provider constant
    prompt: float    # USD per input token
    completion: float  # USD per output token


def _offer(model, wire, provider, input_per_mtok, output_per_mtok):
    return DirectOffer(model, wire, provider,
                       float(input_per_mtok) / 1_000_000.0,
                       float(output_per_mtok) / 1_000_000.0)


#: Committed Groq offers, cheapest first (provider list rates, Nov 2026).
#: ``groq/qwen/qwen3-32b`` was removed (#523): it is absent from the
#: account's live model list, so it 404s. Its served replacement
#: (``qwen/qwen3.8-27b``) has no committed list rate, and an id without a
#: committed offer is excluded, never priced on a guess -- it rejoins the
#: pool only with a committed rate.
GROQ_OFFERS = {
    "groq/openai/gpt-oss-20b": _offer(
        "groq/openai/gpt-oss-20b", "openai/gpt-oss-20b", GROQ_PROVIDER,
        0.075, 0.30),
    "groq/openai/gpt-oss-120b": _offer(
        "groq/openai/gpt-oss-120b", "openai/gpt-oss-120b", GROQ_PROVIDER,
        0.15, 0.60),
}

#: Committed Cerebras offers, cheapest first (provider list rates, Nov 2026).
CEREBRAS_OFFERS = {
    "cerebras/gpt-oss-120b": _offer(
        "cerebras/gpt-oss-120b", "gpt-oss-120b", CEREBRAS_PROVIDER,
        0.35, 0.75),
    "cerebras/qwen-3-32b": _offer(
        "cerebras/qwen-3-32b", "qwen-3-32b", CEREBRAS_PROVIDER,
        0.40, 0.80),
}

#: Committed Kilo offers (provider list rates, Nov 2026). Kilo serves the
#: stealth model Glyph Cluster free ($0.00/$0.00 per 1M, 200 req/hr per IP,
#: no signup, no API key -- see config.resolve_kilo_key), so the single
#: committed offer is priced at exactly zero.
KILO_OFFERS = {
    "kilo/stealth/glyph-cluster": _offer(
        "kilo/stealth/glyph-cluster", "stealth/glyph-cluster",
        KILO_PROVIDER, 0.0, 0.0),
    # Tier 2 free-optimization rungs (live-probed $0-serving through the
    # keyless Kilo gateway 2026-11-29; the gateway reports usage.cost 0).
    # The two auto-router ids let Kilo/OpenRouter pick the cheapest
    # capable free model provider-side; the named Nemotron rung is the
    # 1M-context fast lane. google/gemma-4-31b-it:free is NOT offered
    # here: Kilo lists it but answers 404 unavailable (2026-11-29 probe).
    "kilo/kilo-auto/free": _offer(
        "kilo/kilo-auto/free", "kilo-auto/free", KILO_PROVIDER, 0.0, 0.0),
    "kilo/openrouter/free": _offer(
        "kilo/openrouter/free", "openrouter/free", KILO_PROVIDER, 0.0, 0.0),
    "kilo/nvidia/nemotron-3.5-lightning:free": _offer(
        "kilo/nvidia/nemotron-3.5-lightning:free",
        "nvidia/nemotron-3.5-lightning:free", KILO_PROVIDER, 0.0, 0.0),
}

#: Committed TokenRouter offers (catalog prices verified on TokenRouter's
#: own model pages 2026-12-04). TokenRouter is an OpenAI-compatible
#: gateway (https://api.tokenrouter.com/v1; one account key, created in
#: the console under API Keys). Exactly two of its 169 catalog ids are
#: priced $0.0000/$0.0000 pay-as-you-go, and only those two are committed
#: here -- both as the provider's -free / :free catalog ids, so the wire
#: id IS the $0 id. The bare deepseek/deepseek-v4.1-flash-1017 id is
#: catalog PAID ($0.075/$0.30 per 1M on its own model page): a seasonal
#: promo may bill it at $0, but promo billing is not a committed price,
#: so it has no offer and fails closed like every uncommitted id.
#: TokenRouter free lanes are promo lanes (its qwen3.8-max-free and
#: glm-5.3-free ids were delisted between Aug and Dec 2026), so these
#: offers stand only while the catalog pages price them at $0; a
#: delisting removes the offer at the next census refresh.
#: 2026-12-15 expansion: TokenRouter's free-tier announcement to the
#: account holder (email, 2026-12-15) added two more -free catalog ids
#: billing at $0 for every account ($0/M in, $0/M out, same endpoint,
#: same API key): deepseek/deepseek-v4.1-flash-1214-free (the newer
#: V4.1 Flash checkpoint, alongside the 1017 id) and
#: z-ai/glm-5.3-flash-free. Both are committed below on that
#: announcement, in the same -free-id shape as the 1017 precedent; like
#: every promo lane they stand only while the provider prices them $0.
TOKENROUTER_OFFERS = {
    "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free": _offer(
        "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
        "deepseek/deepseek-v4.1-flash-1214-free",
        TOKENROUTER_PROVIDER, 0.0, 0.0),
    "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free": _offer(
        "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
        "deepseek/deepseek-v4.1-flash-1017-free",
        TOKENROUTER_PROVIDER, 0.0, 0.0),
    "tokenrouter/z-ai/glm-5.3-flash-free": _offer(
        "tokenrouter/z-ai/glm-5.3-flash-free",
        "z-ai/glm-5.3-flash-free",
        TOKENROUTER_PROVIDER, 0.0, 0.0),
    "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": _offer(
        "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        TOKENROUTER_PROVIDER, 0.0, 0.0),
}

#: Committed NVIDIA NIM offers (build.nvidia.com free endpoints, verified
#: against NVIDIA's own FAQ 2026-12-04: "All models on build.nvidia.com
#: are free to prototype with... up to 40 requests per minute for most
#: models, with no per-token billing"). The $0 here is a property of the
#: ENDPOINT, not of an account plan -- the free API catalog has no
#: per-token price at all -- so these ids are admissible under the free
#: preset's committed-$0 rule. The Harness namespace is ``nim/`` (NOT
#: ``nvidia/``: that slug is OpenRouter's author namespace and its ids,
#: e.g. nvidia/nemotron-3-ultra-550b-a55b:free, must never be mistaken
#: for direct ids). Wire ids are the operator key's LIVE catalog
#: (GET /v1/models through the vault connector, 2026-12-04: 31 models
#: reachable; the chat-capable general models are committed below --
#: embed/safety/detector specialties are not chat rungs). Two serving
#: facts shape this tier's use: free-endpoint latency is high (a
#: verified chat call took ~85 s), and its reasoning models spend the
#: token budget on reasoning first -- NIM rungs are for
#: latency-insensitive (batch/background) steps with generous
#: max_tokens, never for interactive steps.
NIM_OFFERS = {
    "nim/moonshotai/kimi-k3.1-pro": _offer(
        "nim/moonshotai/kimi-k3.1-pro", "moonshotai/kimi-k3.1-pro",
        NIM_PROVIDER, 0.0, 0.0),
    "nim/nvidia/nemotron-3-ultra-550b-a55b": _offer(
        "nim/nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3-ultra-550b-a55b", NIM_PROVIDER, 0.0, 0.0),
    "nim/mistralai/mistral-large-4-1t-a52b": _offer(
        "nim/mistralai/mistral-large-4-1t-a52b",
        "mistralai/mistral-large-4-1t-a52b", NIM_PROVIDER, 0.0, 0.0),
    "nim/z-ai/glm-5.3-flash": _offer(
        "nim/z-ai/glm-5.3-flash", "z-ai/glm-5.3-flash",
        NIM_PROVIDER, 0.0, 0.0),
    "nim/minimaxai/minimax-m3.1-flash": _offer(
        "nim/minimaxai/minimax-m3.1-flash", "minimaxai/minimax-m3.1-flash",
        NIM_PROVIDER, 0.0, 0.0),
    "nim/poolside/laguna-xs-2.1": _offer(
        "nim/poolside/laguna-xs-2.1", "poolside/laguna-xs-2.1",
        NIM_PROVIDER, 0.0, 0.0),
    "nim/nvidia/nemotron-3.5-lightning-30b-a3b": _offer(
        "nim/nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-lightning-30b-a3b", NIM_PROVIDER, 0.0, 0.0),
}

#: Committed Z.ai offers (Z.ai's own API pricing page, read 2026-11-23
#: and re-confirmed 2026-12-04: exactly three models are priced $0 for
#: input, cached input and output -- GLM-4.7-Flash, GLM-4.5-Flash and
#: the vision model GLM-4.6V-Flash). The $0 is the models' committed
#: pay-as-you-go catalog price, not a trial credit and not an account
#: plan, so these ids are admissible under the free preset. Z.ai
#: publishes no numeric rate limit for the free models. Note the trap:
#: GLM-5.3-Flash is PAID ($0.15/$0.50) -- the -Flash suffix no longer
#: means free on the 5.x generation, and no 5.x id is committed here.
ZAI_OFFERS = {
    "zai/glm-4.7-flash": _offer(
        "zai/glm-4.7-flash", "glm-4.7-flash", ZAI_PROVIDER, 0.0, 0.0),
    "zai/glm-4.5-flash": _offer(
        "zai/glm-4.5-flash", "glm-4.5-flash", ZAI_PROVIDER, 0.0, 0.0),
    "zai/glm-4.6v-flash": _offer(
        "zai/glm-4.6v-flash", "glm-4.6v-flash", ZAI_PROVIDER, 0.0, 0.0),
}

#: Committed Cloudflare Workers AI offers (operator's account, wired
#: 2026-12-04). Workers AI bills in Neurons, not per-token prices:
#: every account gets 10,000 Neurons/day free (Cloudflare's pricing
#: doc), so these offers are priced 0.0/0.0 against that allocation --
#: see the Tier 2f caveat in harness/config.py (a Paid-plan account
#: bills overage past the allocation; the operator accepted this tier
#: by name after a verified $0 probe: an @cf/meta/llama-3.1-8b-instruct
#: run returned 200 with usage.neurons = 0). Only the
#: allocation-efficient text models are committed; the flagship
#: @cf/zai-org/glm-5.3 is deliberately excluded (allocation burn).
#: Wire ids are the provider's @cf/... catalog ids, attested in the
#: account's live model search (52 models, 2026-12-04).
CLOUDFLARE_OFFERS = {
    "cloudflare/@cf/deepseek-ai/deepseek-v4.1-flash-1017": _offer(
        "cloudflare/@cf/deepseek-ai/deepseek-v4.1-flash-1017",
        "@cf/deepseek-ai/deepseek-v4.1-flash-1017",
        CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/openai/gpt-oss-120b": _offer(
        "cloudflare/@cf/openai/gpt-oss-120b", "@cf/openai/gpt-oss-120b",
        CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/qwen/qwen3.8-27b": _offer(
        "cloudflare/@cf/qwen/qwen3.8-27b", "@cf/qwen/qwen3.8-27b",
        CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/meta/llama-3.3-70b-instruct-fp8-fast": _offer(
        "cloudflare/@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/zai-org/glm-4.7-flash": _offer(
        "cloudflare/@cf/zai-org/glm-4.7-flash",
        "@cf/zai-org/glm-4.7-flash", CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/google/gemma-4-26b-a4b-it": _offer(
        "cloudflare/@cf/google/gemma-4-26b-a4b-it",
        "@cf/google/gemma-4-26b-a4b-it", CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/openai/gpt-oss-20b": _offer(
        "cloudflare/@cf/openai/gpt-oss-20b", "@cf/openai/gpt-oss-20b",
        CLOUDFLARE_PROVIDER, 0.0, 0.0),
    "cloudflare/@cf/meta/llama-3.1-8b-instruct": _offer(
        "cloudflare/@cf/meta/llama-3.1-8b-instruct",
        "@cf/meta/llama-3.1-8b-instruct", CLOUDFLARE_PROVIDER, 0.0, 0.0),
}

#: Committed Google AI Studio offers (free tier verified live on the
#: operator's key 2026-12-04 via the vault connector: 49
#: generateContent models listed; gemini-flash-lite-latest served a
#: correct completion). Priced 0.0/0.0 against the AI Studio free
#: tier -- see the Tier 2g caveats in harness/config.py (free-tier
#: data use; a billing-linked project flips the tier to paid).
#: Only models attested in the key's live catalog are committed.
GOOGLEAI_OFFERS = {
    "googleai/gemini-flash-lite-latest": _offer(
        "googleai/gemini-flash-lite-latest", "gemini-flash-lite-latest",
        GOOGLEAI_PROVIDER, 0.0, 0.0),
    "googleai/gemini-2.5-flash": _offer(
        "googleai/gemini-2.5-flash", "gemini-2.5-flash",
        GOOGLEAI_PROVIDER, 0.0, 0.0),
    "googleai/gemini-flash-latest": _offer(
        "googleai/gemini-flash-latest", "gemini-flash-latest",
        GOOGLEAI_PROVIDER, 0.0, 0.0),
    "googleai/gemma-4-31b-it": _offer(
        "googleai/gemma-4-31b-it", "gemma-4-31b-it",
        GOOGLEAI_PROVIDER, 0.0, 0.0),
    "googleai/gemma-4-26b-a4b-it": _offer(
        "googleai/gemma-4-26b-a4b-it", "gemma-4-26b-a4b-it",
        GOOGLEAI_PROVIDER, 0.0, 0.0),
}


def provider_for(model):
    """The direct backend a namespaced id names, else raise (fail closed)."""
    if isinstance(model, str) and model.startswith(GROQ_MODEL_PREFIX):
        return GROQ_PROVIDER
    if isinstance(model, str) and model.startswith(CEREBRAS_MODEL_PREFIX):
        return CEREBRAS_PROVIDER
    if isinstance(model, str) and model.startswith(KILO_MODEL_PREFIX):
        return KILO_PROVIDER
    if isinstance(model, str) and model.startswith(TOKENROUTER_MODEL_PREFIX):
        return TOKENROUTER_PROVIDER
    if isinstance(model, str) and model.startswith(NIM_MODEL_PREFIX):
        return NIM_PROVIDER
    if isinstance(model, str) and model.startswith(ZAI_MODEL_PREFIX):
        return ZAI_PROVIDER
    if isinstance(model, str) and model.startswith(CLOUDFLARE_MODEL_PREFIX):
        return CLOUDFLARE_PROVIDER
    if isinstance(model, str) and model.startswith(GOOGLEAI_MODEL_PREFIX):
        return GOOGLEAI_PROVIDER
    raise HarnessError(f"model '{model}' names no direct backend")


def resolve_offer(model):
    """The direct offer for a namespaced id, else raise.

    Committed offers win. An id the committed tables do not carry falls
    to the refreshed catalog (``catalog_refresh``): the provider's own
    /models feed, cached under the config dir, may price it -- but only
    at a trustworthy provider-reported price (both sides, inside the
    plausibility bound). An unknown wire id under a known prefix with no
    trustworthy refreshed price is refused -- the prefix claims the
    direct lane, so falling back to another provider would silently move
    a pinned model, and guessing a price would silently misbill it.
    """
    offers = None
    if isinstance(model, str) and model.startswith(GROQ_MODEL_PREFIX):
        offers = GROQ_OFFERS
    elif isinstance(model, str) and model.startswith(CEREBRAS_MODEL_PREFIX):
        offers = CEREBRAS_OFFERS
    elif isinstance(model, str) and model.startswith(KILO_MODEL_PREFIX):
        offers = KILO_OFFERS
    elif isinstance(model, str) and model.startswith(TOKENROUTER_MODEL_PREFIX):
        offers = TOKENROUTER_OFFERS
    elif isinstance(model, str) and model.startswith(NIM_MODEL_PREFIX):
        offers = NIM_OFFERS
    elif isinstance(model, str) and model.startswith(ZAI_MODEL_PREFIX):
        offers = ZAI_OFFERS
    elif isinstance(model, str) and model.startswith(CLOUDFLARE_MODEL_PREFIX):
        offers = CLOUDFLARE_OFFERS
    elif isinstance(model, str) and model.startswith(GOOGLEAI_MODEL_PREFIX):
        offers = GOOGLEAI_OFFERS
    else:
        raise HarnessError(f"model '{model}' names no direct backend")
    offer = offers.get(model)
    if offer is None:
        from .catalog_refresh import refreshed_offer
        offer = refreshed_offer(model)
    if offer is None:
        raise HarnessError(f"no committed direct endpoint for '{model}'")
    return offer


def wire_model(model):
    """The provider-native id posted on the wire for a namespaced id."""
    return resolve_offer(model).wire


def base_url_for(model, account_id=None):
    """The base URL a namespaced id dispatches to (env override wins).

    ``account_id`` is the caller's Settings-carried Cloudflare account id
    (threaded from load_settings through dispatch); it is consulted only
    for the Cloudflare backend, whose URLs are per-account, and wins over
    the env/key-file resolver -- a Settings object is the more specific
    surface. Other backends ignore it.
    """
    provider = provider_for(model)
    if provider == GROQ_PROVIDER:
        return (os.environ.get(GROQ_BASE_URL_ENV) or GROQ_BASE_URL).rstrip("/")
    if provider == KILO_PROVIDER:
        return (os.environ.get(KILO_BASE_URL_ENV)
                or KILO_BASE_URL).rstrip("/")
    if provider == TOKENROUTER_PROVIDER:
        return (os.environ.get(TOKENROUTER_BASE_URL_ENV)
                or TOKENROUTER_BASE_URL).rstrip("/")
    if provider == NIM_PROVIDER:
        return (os.environ.get(NIM_BASE_URL_ENV)
                or NIM_BASE_URL).rstrip("/")
    if provider == ZAI_PROVIDER:
        return (os.environ.get(ZAI_BASE_URL_ENV)
                or ZAI_BASE_URL).rstrip("/")
    if provider == CLOUDFLARE_PROVIDER:
        override = os.environ.get(CLOUDFLARE_BASE_URL_ENV)
        if override:
            return override.rstrip("/")
        # A Settings-carried id is normalized exactly like the
        # resolver's own value: surrounding whitespace is not part of
        # an account id, and a whitespace-only id is a MISSING id
        # (fall back to the resolver, then refuse below) -- never a
        # URL segment (F-892-31).
        account_id = (str(account_id or "").strip()
                      or resolve_cloudflare_account_id())
        if not account_id:
            raise HarnessError(
                "Cloudflare account id missing: set "
                "CLOUDFLARE_ACCOUNT_ID or the cloudflare_account_id "
                "setting (Workers AI URLs are per-account)")
        return CLOUDFLARE_BASE_URL_TEMPLATE.format(
            account_id=account_id).rstrip("/")
    if provider == GOOGLEAI_PROVIDER:
        return (os.environ.get(GOOGLEAI_BASE_URL_ENV)
                or GOOGLEAI_BASE_URL).rstrip("/")
    return (os.environ.get(CEREBRAS_BASE_URL_ENV)
            or CEREBRAS_BASE_URL).rstrip("/")


def chat_url_for(model, account_id=None):
    """The full chat-completions URL a namespaced id dispatches to."""
    return base_url_for(model, account_id=account_id) + CHAT_COMPLETIONS_PATH


def cost_estimate(offer, prompt_tokens, completion_tokens):
    """Estimated USD from the offer's per-token list rates.

    Cached input is billed at the full input rate here, so the estimate is
    an upper bound on the prompt side (the Fireworks lane's rule).
    """
    return (float(prompt_tokens) * offer.prompt
            + float(completion_tokens) * offer.completion)
