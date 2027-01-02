"""Configuration, API-key resolution, and shared constants.

Key resolution order (back-compatible with SCMessenger's fusion_lite.py):
  1. ~/.config/scmorc/openrouter_fusion.env   (dedicated spend-limited fusion key)
  2. ~/.config/scmorc/openrouter.env
  3. $HARNESS_CONFIG_DIR/openrouter.env        (default: ~/.config/harness/openrouter.env)
  4. $OPENROUTER_API_KEY environment variable

Settings come from $HARNESS_CONFIG_DIR/config.json (default: ~/.config/harness/config.json),
with $HARNESS_* env variables taking precedence.

Free-tier routing: by default (`use_free=True`) every lane uses the best
current free OpenRouter models. Model slugs go stale, so the pools below are
live-validated and rotated at runtime (see harness.spend.discover_free_models and
the rotation logic in apply/panel). `openrouter/free` is OpenRouter's own
free router and serves as a final fallback lane.
"""
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from types import SimpleNamespace

from .errors import HarnessError
from . import osal
from .plan_contracts import STAGE_ORDER
from .output import eprint
from .paths import get_config_dir
from .validation import finite_number

CONFIG_DIR = get_config_dir()

#: #655: the harness UI service owns exactly one loopback port, and this is the
#: one place that number lives. ``harness serve``, ``harness desktop`` (the same
#: server behind a native window) and ``doctor --gui-port`` all read
#: :func:`ui_port`, so the surfaces cannot drift apart again. The media service
#: keeps its own independent default (``127.0.0.1:8765``, ``MEDIA_BASE_URL``)
#: on purpose: `#566` separated the two so UI and media can run together.
DEFAULT_UI_PORT = 8767


def ui_port():
    """Return the loopback port the harness UI service binds.

    ``HARNESS_UI_PORT`` configures it once for every entrypoint. A malformed or
    out-of-range value falls back to :data:`DEFAULT_UI_PORT` rather than binding
    a port the operator did not ask for.
    """
    raw = os.environ.get("HARNESS_UI_PORT")
    if not raw:
        return DEFAULT_UI_PORT
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_UI_PORT
    return port if 0 < port < 65536 else DEFAULT_UI_PORT

# OpenRouter endpoints
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# Fireworks direct provider lane (EV-7)
FIREWORKS_CHAT_URL = "https://api.fireworks.ai/inference/v1/chat/completions"
FIREWORKS_MODEL_PREFIX = "accounts/fireworks/models/"
FIREWORKS_PROVIDER = "fireworks"
FIREWORKS_KEY_ENV = "FIREWORKS_API_KEY"
FIREWORKS_KEY_FILE = os.path.join(CONFIG_DIR, "fireworks.env")


def is_fireworks_model_path(label):
    """True when a model id or spend label names a Fireworks serverless path."""
    return isinstance(label, str) and label.startswith(FIREWORKS_MODEL_PREFIX)


# Meta direct provider lane (Muse models; tracks #379)
META_CHAT_URL = "https://api.meta.ai/v1/chat/completions"
META_MODEL_PREFIX = "muse-"
META_PROVIDER = "meta"
META_KEY_ENV = "META_API_KEY"
META_KEY_FILE = os.path.join(CONFIG_DIR, "meta.env")


def is_meta_model_id(label):
    """True when a model id or spend label names a direct Meta Muse model."""
    return isinstance(label, str) and label.startswith(META_MODEL_PREFIX)


# Groq + Cerebras direct provider lanes (W0.5, issue #510): generic
# OpenAI-compatible backends. The Harness id is "<provider>/<wire>" where
# <wire> is the provider-native model id (which may itself contain "/",
# e.g. "groq/openai/gpt-oss-120b"); only the first segment is the namespace.
# Neither prefix collides with an OpenRouter author slug in the shipped-id
# enumeration (pinned by the namespace test in tests/test_direct_compat.py),
# so a direct id can never be mistaken for an OpenRouter id.
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"
KILO_BASE_URL = "https://ai-gateway.kilo.ai/api/v1"
TOKENROUTER_BASE_URL = "https://api.tokenrouter.com/v1"
NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
ZAI_BASE_URL = "https://api.z.ai/api/paas/v4"
#: Workers AI's OpenAI-compatible base is per-account: the account id
#: (not a secret) is interpolated at dispatch time by
#: direct_compat.base_url_for via resolve_cloudflare_account_id().
CLOUDFLARE_BASE_URL_TEMPLATE = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1")
#: Google AI Studio's OpenAI-compatible base (Bearer GOOGLE_API_KEY).
GOOGLEAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GROQ_PROVIDER = "groq"
CEREBRAS_PROVIDER = "cerebras"
KILO_PROVIDER = "kilo"
TOKENROUTER_PROVIDER = "tokenrouter"
NIM_PROVIDER = "nim"
ZAI_PROVIDER = "zai"
CLOUDFLARE_PROVIDER = "cloudflare"
GOOGLEAI_PROVIDER = "googleai"
GROQ_MODEL_PREFIX = "groq/"
CEREBRAS_MODEL_PREFIX = "cerebras/"
KILO_MODEL_PREFIX = "kilo/"
TOKENROUTER_MODEL_PREFIX = "tokenrouter/"
#: The NIM namespace is "nim/", never "nvidia/": that slug is
#: OpenRouter's author namespace (nvidia/nemotron-*:free ids ride the
#: OpenRouter route), and a direct id must never be mistaken for one.
NIM_MODEL_PREFIX = "nim/"
ZAI_MODEL_PREFIX = "zai/"
CLOUDFLARE_MODEL_PREFIX = "cloudflare/"
#: The Google AI namespace is "googleai/", never "google/": that slug
#: is OpenRouter's author namespace (google/gemma-*:free ids ride the
#: OpenRouter route), and a direct id must never be mistaken for one.
GOOGLEAI_MODEL_PREFIX = "googleai/"
GROQ_KEY_ENV = "GROQ_API_KEY"
GROQ_KEY_FILE = os.path.join(CONFIG_DIR, "groq.env")
CEREBRAS_KEY_ENV = "CEREBRAS_API_KEY"
CEREBRAS_KEY_FILE = os.path.join(CONFIG_DIR, "cerebras.env")
KILO_KEY_ENV = "KILO_API_KEY"
KILO_KEY_FILE = os.path.join(CONFIG_DIR, "kilo.env")
TOKENROUTER_KEY_ENV = "TOKENROUTER_API_KEY"
TOKENROUTER_KEY_FILE = os.path.join(CONFIG_DIR, "tokenrouter.env")
NIM_KEY_ENV = "NVIDIA_API_KEY"
NIM_KEY_FILE = os.path.join(CONFIG_DIR, "nvidia.env")
ZAI_KEY_ENV = "ZAI_API_KEY"
ZAI_KEY_FILE = os.path.join(CONFIG_DIR, "zai.env")
CLOUDFLARE_KEY_ENV = "CLOUDFLARE_API_TOKEN"
CLOUDFLARE_KEY_FILE = os.path.join(CONFIG_DIR, "cloudflare.env")
CLOUDFLARE_ACCOUNT_ENV = "CLOUDFLARE_ACCOUNT_ID"
GOOGLEAI_KEY_ENV = "GOOGLE_API_KEY"
GOOGLEAI_KEY_FILE = os.path.join(CONFIG_DIR, "google.env")

#: The key Kilo dispatch uses when no key is configured. Kilo's gateway
#: serves its free models (e.g. the stealth Glyph Cluster) with no signup
#: and no API key, so resolve_kilo_key() returns this sentinel instead of
#: None: presence of the sentinel is what admits kilo/* ids to the
#: laptop-local pool, exactly as a configured key admits groq/* or
#: cerebras/* ids. It is a placeholder credential, never a secret.
KILO_NO_KEY_SENTINEL = "kilo-no-key-required"


def is_groq_model_id(label):
    """True when a model id or spend label names the direct Groq backend."""
    return isinstance(label, str) and label.startswith(GROQ_MODEL_PREFIX)


def is_cerebras_model_id(label):
    """True when a model id or spend label names the direct Cerebras backend."""
    return isinstance(label, str) and label.startswith(CEREBRAS_MODEL_PREFIX)


def is_kilo_model_id(label):
    """True when a model id or spend label names the direct Kilo backend."""
    return isinstance(label, str) and label.startswith(KILO_MODEL_PREFIX)


def is_tokenrouter_model_id(label):
    """True when a model id or spend label names the TokenRouter backend."""
    return isinstance(label, str) and label.startswith(TOKENROUTER_MODEL_PREFIX)


def is_nim_model_id(label):
    """True when a model id or spend label names the NVIDIA NIM backend."""
    return isinstance(label, str) and label.startswith(NIM_MODEL_PREFIX)


def is_zai_model_id(label):
    """True when a model id or spend label names the direct Z.ai backend."""
    return isinstance(label, str) and label.startswith(ZAI_MODEL_PREFIX)


def is_cloudflare_model_id(label):
    """True when a model id names the Cloudflare Workers AI backend."""
    return isinstance(label, str) and label.startswith(CLOUDFLARE_MODEL_PREFIX)


def is_googleai_model_id(label):
    """True when a model id names the Google AI Studio backend."""
    return isinstance(label, str) and label.startswith(GOOGLEAI_MODEL_PREFIX)


def is_direct_compat_id(label):
    """True when a model id names any generic OpenAI-compatible backend."""
    return (is_groq_model_id(label) or is_cerebras_model_id(label)
            or is_kilo_model_id(label) or is_tokenrouter_model_id(label)
            or is_nim_model_id(label) or is_zai_model_id(label)
            or is_cloudflare_model_id(label)
            or is_googleai_model_id(label))


# ---- Stealth-only zero-spend preset (HARNESS_MODEL_PRESET=stealth) ----
# Lucas's hard gates for the local stealth profile, mirroring the
# Muse-only preset's structural pattern (load-time allowlist enforcement
# in load_settings plus dispatch-time refusal in harness/chat.py):
#   GATE 1 -- every key/route may ONLY ever call stealth/alpha models.
#   GATE 2 -- only $0 routes may dispatch; paid escalation is disabled.
# There is no in-code authorization path that lifts either gate: lifting
# them is the operator changing the config (unsetting the preset) himself.
STEALTH_MODEL_PRESET = "stealth"

#: Codenames of confirmed stealth models whose ids carry neither the word
#: "stealth" nor "alpha" (e.g. OpenCode's "big-pickle"). This set is
#: extended ONLY when a new codename is confirmed as a stealth model --
#: never on a guess, because membership here is half of the dispatch gate.
STEALTH_CODENAMES = frozenset({
    "big-pickle",
    "glyph-cluster",
    "iceman",
    "seaglass",
    "tidepool",
    "hungerg",
})

#: The preset load_settings most recently resolved, recorded so dispatch
#: paths that never receive a Settings object (plain chat() calls) enforce
#: the same gate the load enforced. The environment variable is always
#: consulted too; this records the config-file/override route.
_LOADED_MODEL_PRESET = ""

#: Guards _LOADED_MODEL_PRESET (F-892-30): the write at the end of
#: load_settings and the settings-less readers both go through this
#: lock, so a dispatch reader on another thread can never observe the
#: recorded preset mid-transition during a concurrent load.
_LOADED_MODEL_PRESET_LOCK = threading.Lock()


def _record_loaded_model_preset(preset):
    """Record the preset a fully-validated load resolved (locked)."""
    with _LOADED_MODEL_PRESET_LOCK:
        globals()["_LOADED_MODEL_PRESET"] = preset


def _loaded_model_preset():
    """The recorded preset, read under the same lock as its write."""
    with _LOADED_MODEL_PRESET_LOCK:
        return _LOADED_MODEL_PRESET


def is_stealth_alpha_id(label):
    """True when a model id names a stealth/alpha model (gate 1 identity).

    An id qualifies on identity when it contains "stealth", contains
    "alpha", or carries one of the confirmed STEALTH_CODENAMES. Matching is
    on the lowercased id, so namespaced ids (``kilo/stealth/glyph-cluster``)
    and bare codenames (``big-pickle``) both match.
    """
    if not isinstance(label, str):
        return False
    low = label.lower()
    if "stealth" in low or "alpha" in low:
        return True
    return any(code in low for code in STEALTH_CODENAMES)


#: Committed OpenRouter catalog snapshot: per-token pricing captured from
#: OpenRouter's live catalog (OPENROUTER_MODELS_URL) at the ``captured_at``
#: stamped inside the file, committed as evidence under packs/. The
#: committed-price gate below consults it for OpenRouter ids the ``:free``
#: suffix does not mark: a suffix-less id the catalog itself prices at
#: exactly $0/$0 (a stealth drop, e.g. ``stealth/tinsel-alpha``) is
#: genuinely free, and the snapshot is the proof. It is point-in-time
#: evidence only -- no network lookup happens at admission or dispatch;
#: an id absent from the snapshot has no committed price from this
#: source, and a missing/malformed file or entry fails closed.
OPENROUTER_CATALOG_SNAPSHOT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "packs", "openrouter_catalog.snapshot.json")

#: The snapshot's model table, loaded lazily ({} when unusable).
_openrouter_catalog_snapshot = None


def _load_openrouter_catalog_snapshot():
    """Load the committed OpenRouter catalog snapshot's model table.

    Returns {} on any failure (missing file, malformed JSON, wrong
    shape) so callers fail closed rather than price on a guess.
    """
    # The cache write goes through globals(): a bare `global` statement
    # is a compile-time directive with no bytecode, so no execution can
    # ever record it under trace (the D12 changed-line measure) -- the
    # same form the _LOADED_MODEL_PRESET locked write uses.
    snapshot = globals().get("_openrouter_catalog_snapshot")
    if snapshot is None:
        try:
            with open(OPENROUTER_CATALOG_SNAPSHOT_PATH,
                      encoding="utf-8") as fh:
                raw = json.load(fh)
            models = raw.get("models") if isinstance(raw, dict) else None
            snapshot = (models if isinstance(models, dict) else {})
        except (OSError, ValueError):
            snapshot = {}
        globals()["_openrouter_catalog_snapshot"] = snapshot
    return snapshot


def _openrouter_catalog_price(model):
    """The snapshot's committed (prompt, completion) price for an id.

    None when the id is absent from the snapshot or its entry carries a
    missing/unparseable price component (fail closed).
    """
    entry = _load_openrouter_catalog_snapshot().get(model)
    if not isinstance(entry, dict):
        return None
    try:
        return (float(entry.get("prompt_per_token")),
                float(entry.get("completion_per_token")))
    except (TypeError, ValueError):
        return None


def _stealth_committed_price(model):
    """The committed (prompt, completion) per-token price for a model id,
    or None when no committed price exists (gate 2 fails closed on None).

    Direct backends price from their committed offers (an uncommitted
    direct id has no price and is refused); Meta and Fireworks price from
    their committed offers/pack. An OpenRouter id prices from
    OpenRouter's own markings: exactly $0 when it carries the ``:free``
    suffix, otherwise the committed catalog snapshot's price for the id
    (see ``_openrouter_catalog_price``). Any other OpenRouter id has no
    committed price here and is refused rather than priced on a guess.
    """
    if not isinstance(model, str):
        return None
    if is_direct_compat_id(model):
        from . import direct_compat as _dc
        try:
            offer = _dc.resolve_offer(model)
        except HarnessError:
            return None
        return (offer.prompt, offer.completion)
    if is_meta_model_id(model):
        from .meta import resolve_offer as _meta_offer
        try:
            offer = _meta_offer(model)
        except HarnessError:
            return None
        return (offer.prompt, offer.completion)
    if is_fireworks_model_path(model):
        from .fireworks import resolve_offer as _fw_offer
        try:
            offer = _fw_offer(model)
        except HarnessError:
            return None
        return (offer.price.prompt, offer.price.completion)
    if model.endswith(":free"):
        return (0.0, 0.0)
    return _openrouter_catalog_price(model)


def stealth_qualifies(model):
    """True when a model may dispatch under the stealth preset: gate 1
    (stealth/alpha identity) AND gate 2 (committed price exactly $0/$0).

    The qualifying set is whatever the committed sources price at $0:
    ``kilo/stealth/glyph-cluster`` from the direct offers, and any
    OpenRouter stealth id the committed catalog snapshot prices at
    exactly $0/$0 (``stealth/tinsel-alpha`` is the first such drop). A
    ``:free`` id that is not a stealth model fails gate 1.
    """
    if not is_stealth_alpha_id(model):
        return False
    price = _stealth_committed_price(model)
    return price is not None and price[0] == 0.0 and price[1] == 0.0


def stealth_qualifying_pool():
    """The committed stealth qualifying set, as an ordered pool.

    ONE home for the set every stealth surface composes from: the UNION
    of the Kilo pool ids passing ``stealth_qualifies`` (Kilo's committed
    $0/$0 stealth lane, in DEFAULT_KILO_POOL order, first) and the
    OpenRouter catalog snapshot ids passing ``stealth_qualifies``
    (stealth identity AND a committed $0/$0 price), sorted for
    determinism. Kilo is always composed in; an OpenRouter-only
    narrowing is a settings choice, never this code.
    """
    pool = []
    for _mid in DEFAULT_KILO_POOL:
        if _mid not in pool and stealth_qualifies(_mid):
            pool.append(_mid)
    for _mid in sorted(_load_openrouter_catalog_snapshot()):
        if _mid not in pool and stealth_qualifies(_mid):
            pool.append(_mid)
    return pool


def stealth_preset_active(settings=None):
    """True when the stealth-only zero-spend preset governs this process.

    The Settings object wins when one is supplied; otherwise the preset
    load_settings last resolved, or the HARNESS_MODEL_PRESET environment
    variable, decides.
    """
    preset = getattr(settings, "model_preset", None)
    if preset is not None:
        return str(preset).strip().lower() == STEALTH_MODEL_PRESET
    env_preset = os.environ.get("HARNESS_MODEL_PRESET", "").strip().lower()
    if env_preset:
        return env_preset == STEALTH_MODEL_PRESET
    return _loaded_model_preset() == STEALTH_MODEL_PRESET


def assert_stealth_gate(model, settings=None):
    """Refuse a non-qualifying model under the stealth preset (fail closed).

    A no-op when the preset is off, so existing behavior is unchanged.
    Under the preset, any model that is not BOTH stealth/alpha AND
    committed-$0 raises before any HTTP call is made, on every backend.
    """
    if not stealth_preset_active(settings):
        return
    if not stealth_qualifies(model):
        raise HarnessError(
            f"stealth preset (HARNESS_MODEL_PRESET=stealth) refuses model "
            f"'{model}': only stealth/alpha models with a committed $0 "
            f"price may dispatch under this profile")


# ---- Free-optimization preset (HARNESS_MODEL_PRESET=free) ----
# The shipped free pool, widened beyond the stealth preset under ONE hard
# invariant shared with it: only models with a committed price of exactly
# $0/$0 may dispatch, verified from the provider's own pricing (a direct
# backend's committed offer, or OpenRouter's :free catalog marking) --
# never from a name suffix alone. Paid escalation is disabled; rotation
# stays inside the free ladder. The stealth preset above remains its own
# stricter profile (stealth/alpha identity AND $0); this preset drops the
# identity gate, never the $0 gate. Census: live catalog pulls
# 2026-11-29 (OpenRouter /api/v1/models: 475 models, 11 chat :free ids;
# Kilo gateway: 464 models, 15 zero-priced; OpenCode Zen: 110 models,
# 11 zero-priced but API-gated, see FREE_CATALOG_ONLY below).
# Refresh 2026-12-04: OpenRouter 468 models, 15 zero-priced ids of
# which 13 are chat :free (flint-v1.0 delisted, succeeded by flint-v1.1
# and the ~recursive/flint-latest alias; new :free ids include
# nemotron-3-nano-omni, nemotron-3.5-super-vl, nemotron-3.5-lightning,
# ernie-5.5-flash-preview, particle-1, lfm-3-1.7b and
# scaledown/toolcall -- a tool-call utility, not a general chat rung,
# so it is not pooled; the two google/lyria-3-*-preview ids price $0
# but are music models -- text+image->text+audio -- and are NOT chat
# rungs); Kilo gateway 466 models, 17 zero-priced (glyph-cluster
# still serving; new: reflection/beam-contributor,
# recursive/flint-v1.1); OpenCode Zen 108 models, 10 free ids,
# keyless API still 429 client-gated (see FREE_CATALOG_ONLY); OpenCode
# Go hungerg-free delisted 2026-11-30 (removed from
# FREE_CATALOG_ONLY); Vercel 530 models, 5 zero-priced, still
# catalog-only in practice; NEW ROW -- TokenRouter (169 models):
# exactly two catalog-$0 ids, verified on TokenRouter's own model
# pages 2026-12-04 (deepseek/deepseek-v4.1-flash-1017-free and
# nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free, both $0.0000/
# $0.0000 pay-as-you-go). TokenRouter's earlier free ids
# (qwen/qwen3.8-max-free, z-ai/glm-5.3-free) are delisted (model pages
# 404), so TokenRouter free lanes are promo lanes: admission here rests
# on the catalog price at refresh time, and a delisting removes the
# offer, never re-prices it on a guess. EXPANSION 2026-12-15:
# TokenRouter's free-tier announcement to the account holder added
# deepseek/deepseek-v4.1-flash-1214-free and z-ai/glm-5.3-flash-free,
# both -free catalog ids billing at $0 for every account ($0/M in,
# $0/M out, same endpoint, same API key); both are admitted on that
# announcement in the 1017 -free shape, and the same promo-lane rule
# governs them: a delisting removes the offer, never re-prices it.
# Provider free-tier refresh 2026-12-04 (provider docs/pricing, not
# catalogs): NVIDIA NIM (build.nvidia.com) free endpoints admitted as
# Tier 2d -- the $0 is a property of the endpoint (NVIDIA FAQ: no
# per-token billing, ~40 RPM). Z.ai admitted as Tier 2e -- three
# models carry a committed $0 catalog price on Z.ai's own pricing
# page. Cloudflare Workers AI is admitted as Tier 2f on the
# operator's explicit order (2026-12-04) with its account-plan caveat
# recorded at the pool itself: the $0 is the 10,000 Neurons/day free
# allocation, probe-verified through the operator's account. NOT
# admitted, by design: Groq / Google AI Studio / SambaNova free
# tiers are real, but their $0 is a
# property of an ACCOUNT PLAN (free plan vs billed plan), which no API
# response exposes -- a paid-plan key would silently bill, so these
# lanes cannot satisfy the committed-$0 rule for a specific key and
# stay key-ask/follow-up items on issue #891, never pooled (Groq's
# free-plan models are baselined in the records pack as evidence for
# that future decision; baselining is not admission). Cerebras
# is no longer a free tier at all (one-time $5 trial credit, payment
# method required, 30-day expiry -- Cerebras's own FAQ), Mistral's
# free plan dropped API access in Nov 2026, and GitHub Models was
# retired 2026-07-30; all three are struck from the key-ask list.
# llm7.io's live catalog prices every model above $0 (89 models, 0
# zero-priced on the 2026-12-04 pull), so its "free" gateway claims
# are not admissible evidence. Discovery sources for the next pass:
# the hourly stealth check's catalog polls plus provider pricing
# pages (Groq rate-limits doc, Cloudflare Workers AI pricing doc,
# build.nvidia.com FAQ, docs.z.ai pricing, SambaNova rate-limits doc).
FREE_MODEL_PRESET = "free"

#: Tier 1 -- free stealth/alpha, keyless, verified serving 2026-11-29.
FREE_TIER1_POOL = [
    "kilo/stealth/glyph-cluster",
]

#: Tier 2a -- general free models served keyless through the Kilo gateway
#: (each probe-verified $0-serving 2026-11-29; usage.cost reported 0).
#: google/gemma-4-31b-it:free is deliberately NOT here: the Kilo gateway
#: lists it but answers 404 unavailable, so it rides the OpenRouter route
#: below instead. Order is cheapest-capable: the auto routers first
#: (provider-side selection), then the named 1M-context fast rung.
FREE_TIER2_KILO_POOL = [
    "kilo/kilo-auto/free",
    "kilo/openrouter/free",
    "kilo/nvidia/nemotron-3.5-lightning:free",
]

#: Tier 2b -- OpenRouter :free ids verified in the live catalog
#: 2026-11-29 (needs the operator's OpenRouter key, which costs nothing
#: for these ids). Ordered cheapest-capable per step class: the
#: JSON-reliable Gemma pair heads the judge/panel classes, the 1M-context
#: Nemotron/Particle/Ernie rungs carry long-context work, and the
#: openrouter/free auto-router is the tail fallback.
FREE_TIER2_OPENROUTER_POOL = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-lightning:free",
    "recursive/flint-v1.1:free",
    "particle-ai/particle-1:free",
    "baidu/ernie-5.5-flash-preview:free",
    "openrouter/free",
]

#: Tier 2c -- TokenRouter's catalog-$0 ids (verified on TokenRouter's own
#: model pages 2026-12-04, see the census note above). KEY-GATED: unlike
#: the Kilo rungs these need a TokenRouter API key, so they are NOT in the
#: static FREE_OPTIMIZED_POOL -- free_ladder() inserts them at this tier
#: position only when a key resolves (resolve_tokenrouter_key), and until
#: then they are catalog-only: shipped, priced, and routed the moment a
#: key lands in the TOKENROUTER_API_KEY slot. The DeepSeek rung heads the
#: keyed tiers: V4.1 Flash is the family's proven general/code workhorse
#: (the default apply class in the operator model policy), 1M context.
#: CAUTION -- the bare id deepseek/deepseek-v4.1-flash-1017 is catalog
#: PAID on TokenRouter ($0.075/$0.30 per 1M, its own model page); the
#: "$0 for every account" email describes promo BILLING on that id, not
#: committed catalog pricing, so the bare id is NOT admitted here. Only
#: the -free catalog id, priced $0.0000/$0.0000 on its own page, is.
FREE_TIER2_TOKENROUTER_POOL = [
    "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
    "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
    "tokenrouter/z-ai/glm-5.3-flash-free",
    "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]

#: Tier 2d -- NVIDIA NIM free endpoints (build.nvidia.com; NVIDIA's own
#: FAQ, read 2026-12-04: all catalog models free to prototype, up to
#: 40 RPM for most models, no per-token billing). KEY-GATED the same way
#: as Tier 2c: the $0 is a property of the endpoint, but a free
#: build.nvidia.com API key is still required, so free_ladder() inserts
#: these only when a key resolves (resolve_nim_key). Wire ids are the
#: operator key's live catalog (31 models via the vault connector,
#: 2026-12-04). LATENCY DISCIPLINE: the free endpoint is slow (~85 s
#: on a verified chat call) and its reasoning models eat the token
#: budget on reasoning first, so this tier is for batch/background
#: steps with generous max_tokens only -- never latency-sensitive
#: steps. Kimi heads the tier on capability; the Flash/Lightning
#: rungs tail it as the least-slow options.
FREE_TIER2_NIM_POOL = [
    "nim/moonshotai/kimi-k3.1-pro",
    "nim/nvidia/nemotron-3-ultra-550b-a55b",
    "nim/mistralai/mistral-large-4-1t-a52b",
    "nim/z-ai/glm-5.3-flash",
    "nim/minimaxai/minimax-m3.1-flash",
    "nim/poolside/laguna-xs-2.1",
    "nim/nvidia/nemotron-3.5-lightning-30b-a3b",
]

#: Tier 2e -- Z.ai's catalog-$0 models (Z.ai's own API pricing page:
#: GLM-4.7-Flash, GLM-4.5-Flash and GLM-4.6V-Flash priced $0 for input,
#: cached input and output -- a committed model price, not a trial).
#: KEY-GATED: a free Z.ai account key is required, so free_ladder()
#: inserts these only when a key resolves (resolve_zai_key). Z.ai
#: publishes no numeric rate limit for the free models, so the tier
#: sits at the keyed tail: useful bandwidth insurance, unproven
#: ceiling. GLM-5.3-Flash is PAID and is never admitted on the -Flash
#: name.
FREE_TIER2_ZAI_POOL = [
    "zai/glm-4.7-flash",
    "zai/glm-4.5-flash",
    "zai/glm-4.6v-flash",
]

#: Tier 2f -- Cloudflare Workers AI (the operator's own account;
#: wired at the operator's order 2026-12-04 and probe-verified through
#: the vault connector: model search 200 with 52 models, an
#: @cf/meta/llama-3.1-8b-instruct run 200 with usage.neurons = 0).
#: The $0 here is the free allocation -- 10,000 Neurons/day on both
#: the Free and Paid plans (Cloudflare's own pricing doc) -- not a
#: per-model price: every Workers AI model draws on the one neuron
#: pool, so the ladder admits the allocation-efficient text models
#: and leaves the flagship @cf/zai-org/glm-5.3 OUT (it burns the
#: daily allocation roughly two orders of magnitude faster for no
#: ladder need). CAVEAT, recorded plainly: on a Paid-plan account,
#: usage beyond 10,000 Neurons/day bills at $0.011/1,000 Neurons and
#: no API response exposes which plan an account is on, so this tier
#: rests on the operator's order and the verified $0 probe, not on
#: catalog pricing alone -- the same account-plan caveat that keeps
#: Groq/Google/SambaNova out, accepted here by name by the operator.
#: KEY-GATED on BOTH the API token and the account id (URLs are
#: per-account). The DeepSeek rung is a third route to the
#: v4.1-flash-1017 model (TokenRouter, Zen-client and now Workers AI).
FREE_TIER2_CLOUDFLARE_POOL = [
    "cloudflare/@cf/deepseek-ai/deepseek-v4.1-flash-1017",
    "cloudflare/@cf/openai/gpt-oss-120b",
    "cloudflare/@cf/qwen/qwen3.8-27b",
    "cloudflare/@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "cloudflare/@cf/zai-org/glm-4.7-flash",
    "cloudflare/@cf/google/gemma-4-26b-a4b-it",
    "cloudflare/@cf/openai/gpt-oss-20b",
    "cloudflare/@cf/meta/llama-3.1-8b-instruct",
]

#: Tier 2g -- Google AI Studio free tier (verified live on the
#: operator's key 2026-12-04 through the vault connector: 49
#: generateContent models; gemini-flash-lite-latest served a correct
#: completion as gemini-3.5-flash-lite). TWO caveats ride this tier,
#: recorded plainly: (1) DATA USE -- Google may use free-tier prompts
#: and outputs to improve its products, including human review; this
#: is the one free backend with that string attached, and it is part
#: of why the tier sits at the keyed tail despite Flash's capability:
#: prefer the no-string tiers for sensitive content. (2) The free
#: tier is a property of the project: linking a billing account to
#: the project flips it to paid rates, which no API response exposes
#: -- the same account-plan caveat as Tier 2f, accepted on the
#: operator's verified free-tier key. Free-tier limits are per-model
#: (RPM/TPM/RPD published in AI Studio, varying by model) with 1M
#: context on the Flash line. KEY-GATED (GOOGLE_API_KEY).
FREE_TIER2_GOOGLEAI_POOL = [
    "googleai/gemini-flash-lite-latest",
    "googleai/gemini-2.5-flash",
    "googleai/gemini-flash-latest",
    "googleai/gemma-4-31b-it",
    "googleai/gemma-4-26b-a4b-it",
]

#: The shipped free ladder, cheapest-capable-first across backends: Tier 1
#: stealth, then keyless Tier 2, then keyed Tier 2. Rotation on
#: 429/503/empty-content walks this order (the existing rotation machinery
#: supplies the fallthrough; this list supplies the rung order and, in
#: FREE_LADDER_RATIONALE, the audit record of why each rung sits where it
#: does -- the per-step-class ladder #831 asks for, scoped to $0).
FREE_OPTIMIZED_POOL = list(dict.fromkeys(
    FREE_TIER1_POOL + FREE_TIER2_KILO_POOL + FREE_TIER2_OPENROUTER_POOL))

def free_ladder(tokenrouter_key=None, nim_key=None, zai_key=None,
                cloudflare_key=None, cloudflare_account_id=None,
                google_key=None):
    """The free ladder for a load: FREE_OPTIMIZED_POOL, with the key-gated
    tiers (TokenRouter 2c, NIM 2d, Z.ai 2e, Cloudflare 2f, Google AI
    2g, in that order) inserted after the keyless tiers when (and
    only when) the matching key is present -- an explicit key wins,
    else the configured key resolves. The Cloudflare tier needs its
    account id beside the token. Without a key the result is exactly
    FREE_OPTIMIZED_POOL and that tier's rungs stay catalog-only.
    Each tier additionally gains the refreshed-catalog rungs its
    provider's own feed prices at exactly $0/$0 (catalog_refresh),
    under the same key gate; with no refresh cache the ladder is
    exactly the committed one."""
    ladder = list(FREE_OPTIMIZED_POOL)
    at = len(FREE_TIER1_POOL) + len(FREE_TIER2_KILO_POOL)
    # Refreshed-catalog admission (catalog_refresh): models the provider's
    # own /models feed prices at exactly $0 in AND $0 out join their
    # backend's tier automatically -- no committed rung required -- under
    # the same key gate as the committed pool. A feed that reports no
    # pricing (NIM, Z.ai, Cloudflare, Google) admits nothing this way;
    # its committed rungs stand as they are. The cache read is local and
    # failure-free by construction (a missing/corrupt cache reads empty).
    from .catalog_refresh import refreshed_free_models

    def _insert_refreshed(provider, at):
        added = 0
        for rung in reversed(refreshed_free_models(provider)):
            if rung not in ladder:
                ladder.insert(at, rung)
                added += 1
        return at + added

    # Kilo's tier is keyless and already in the static pool; its refreshed
    # $0 rungs extend the tier at its tail boundary.
    at = _insert_refreshed(KILO_PROVIDER, at)
    for pool, key, resolver, provider in (
            (FREE_TIER2_TOKENROUTER_POOL, tokenrouter_key,
             resolve_tokenrouter_key, TOKENROUTER_PROVIDER),
            (FREE_TIER2_NIM_POOL, nim_key, resolve_nim_key, NIM_PROVIDER),
            (FREE_TIER2_ZAI_POOL, zai_key, resolve_zai_key, ZAI_PROVIDER)):
        if key is None:
            key = resolver()
        if key:
            for rung in reversed(pool):
                if rung not in ladder:
                    ladder.insert(at, rung)
            at += len(pool)
            at = _insert_refreshed(provider, at)
    cf_key = cloudflare_key
    if cf_key is None:
        cf_key = resolve_cloudflare_key()
    cf_account = cloudflare_account_id
    if cf_account is None:
        cf_account = resolve_cloudflare_account_id()
    if cf_key and cf_account:
        for rung in reversed(FREE_TIER2_CLOUDFLARE_POOL):
            if rung not in ladder:
                ladder.insert(at, rung)
        at += len(FREE_TIER2_CLOUDFLARE_POOL)
        at = _insert_refreshed(CLOUDFLARE_PROVIDER, at)
    g_key = google_key
    if g_key is None:
        g_key = resolve_google_key()
    if g_key:
        for rung in reversed(FREE_TIER2_GOOGLEAI_POOL):
            if rung not in ladder:
                ladder.insert(at, rung)
        at += len(FREE_TIER2_GOOGLEAI_POOL)
        at = _insert_refreshed(GOOGLEAI_PROVIDER, at)
    # Baseline admission records govern the ladder's edge (PR #892
    # finding 3: the records had no runtime consumer). The records
    # file's own rule is per-activity -- a model is admitted to the
    # free ladder only for activities with tier >= 1 -- so a model
    # that HAS a record admitting it for no step class at all has no
    # rung here. A model with no record is untouched: baselining is
    # evidence, not a precondition for the catalog-priced ladder, and
    # most rungs were never baselined. Per-activity admission itself
    # is read through free_baseline.ladder_admission.
    from .free_baseline import (baseline_record_for, ladder_admission,
                                load_baseline_records)
    records = load_baseline_records()
    if records:
        def _record_admits(rung):
            record = baseline_record_for(rung, records)
            return record is None or bool(ladder_admission(record))

        ladder = [rung for rung in ladder if _record_admits(rung)]
    return ladder


#: Why each ladder rung was chosen (step class, context, capability note).
#: Recorded beside the ladder so a routing decision can cite its reason
#: instead of re-deriving it.
FREE_LADDER_RATIONALE = {
    "kilo/stealth/glyph-cluster": (
        "tier1-stealth", 256000,
        "stealth design/frontier-class, keyless, $0; head rung where a "
        "stealth model is capable of the step"),
    "kilo/kilo-auto/free": (
        "tier2-general", 256000,
        "Kilo auto-router over its free pool; provider-side cheapest-"
        "capable selection, keyless"),
    "kilo/openrouter/free": (
        "tier2-general", 200000,
        "OpenRouter free auto-router served through Kilo, keyless"),
    "kilo/nvidia/nemotron-3.5-lightning:free": (
        "tier2-general", 1000000,
        "1M-context fast rung through Kilo, keyless, usage.cost=0 "
        "probe-verified"),
    "google/gemma-4-31b-it:free": (
        "tier2-judge", 262144,
        "most JSON-reliable free emitter in live runs (the shipped "
        "FREE_JUDGE); judge/panel head on the OpenRouter route"),
    "google/gemma-4-26b-a4b-it:free": (
        "tier2-judge", 262144, "Gemma fallback rung, same JSON profile"),
    "nvidia/nemotron-3-ultra-550b-a55b:free": (
        "tier2-heavy", 1000000,
        "largest free reasoning rung, 1M context, for hard steps the "
        "light rungs fail"),
    "nvidia/nemotron-3.5-lightning:free": (
        "tier2-general", 1000000,
        "same model as the Kilo rung, on the OpenRouter route -- a "
        "second route to one model is free bandwidth insurance"),
    "recursive/flint-v1.1:free": (
        "tier2-general", 262144,
        "coding-oriented free rung (v1.1, successor of the delisted "
        "flint-v1.0 in the 2026-12-04 catalog)"),
    "particle-ai/particle-1:free": (
        "tier2-heavy", 1048576, "1M-context general rung"),
    "baidu/ernie-5.5-flash-preview:free": (
        "tier2-general", 1024000, "1M-context flash rung, preview"),
    "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free": (
        "tier2-apply", 1000000,
        "TokenRouter catalog-$0 DeepSeek V4.1 Flash, 1214 checkpoint "
        "(the -free id, $0 for every account per TokenRouter's "
        "2026-12-15 free-tier announcement, $0/M in and out); the "
        "better V4.1 Flash checkpoint, head of the keyed tiers, "
        "key-gated (TOKENROUTER_API_KEY)"),
    "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free": (
        "tier2-apply", 1000000,
        "TokenRouter catalog-$0 DeepSeek V4.1 Flash (the -free id, "
        "verified $0.0000/$0.0000 on its TokenRouter model page "
        "2026-12-04); strongest free general/code rung, head of the "
        "keyed tiers, key-gated (TOKENROUTER_API_KEY)"),
    "tokenrouter/z-ai/glm-5.3-flash-free": (
        "tier2-general", 128000,
        "TokenRouter catalog-$0 GLM 5.3 Flash (the -free id, $0 for "
        "every account per TokenRouter's 2026-12-15 free-tier "
        "announcement); the same model as the NIM rung on a second "
        "gateway route -- free bandwidth insurance, key-gated "
        "(TOKENROUTER_API_KEY)"),
    "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": (
        "tier2-general", 256000,
        "TokenRouter catalog-$0 Nemotron nano omni reasoning rung; a "
        "second gateway route to a model the Kilo/OpenRouter free "
        "pools also serve -- free bandwidth insurance, key-gated"),
    "nim/moonshotai/kimi-k3.1-pro": (
        "tier2-heavy", 128000,
        "NVIDIA NIM free endpoint (no per-token billing, ~40 RPM); "
        "strongest model on the operator key's live catalog. BATCH/"
        "BACKGROUND ONLY: free-endpoint latency ~85 s/call and "
        "reasoning-first token burn, key-gated (NVIDIA_API_KEY)"),
    "nim/nvidia/nemotron-3-ultra-550b-a55b": (
        "tier2-heavy", 1000000,
        "NIM route to the ladder's largest free reasoning model; "
        "batch/background only (endpoint latency), key-gated"),
    "nim/mistralai/mistral-large-4-1t-a52b": (
        "tier2-heavy", 128000,
        "NIM Mistral Large 4 rung; batch/background only, key-gated"),
    "nim/z-ai/glm-5.3-flash": (
        "tier2-general", 128000,
        "NIM GLM-5.3-Flash -- the connector-verified chat rung "
        "(authenticated, usage returned); generous max_tokens "
        "mandatory (reasoning-first burn), key-gated"),
    "nim/minimaxai/minimax-m3.1-flash": (
        "tier2-general", 128000,
        "NIM MiniMax Flash general rung; batch/background only, "
        "key-gated"),
    "nim/poolside/laguna-xs-2.1": (
        "tier2-code", 128000,
        "NIM Laguna coding rung; batch/background only, key-gated"),
    "nim/nvidia/nemotron-3.5-lightning-30b-a3b": (
        "tier2-general", 1000000,
        "NIM Nemotron Lightning 30B -- the tier's least-slow rung, "
        "1M context; still batch/background discipline, key-gated"),
    "zai/glm-4.7-flash": (
        "tier2-general", 200000,
        "Z.ai catalog-$0 GLM Flash (committed $0 model price on Z.ai's "
        "pricing page, not a trial); no published rate limit, so it "
        "sits at the keyed tail, key-gated (ZAI_API_KEY)"),
    "zai/glm-4.5-flash": (
        "tier2-general", 128000,
        "Z.ai catalog-$0 GLM Flash fallback rung, key-gated"),
    "zai/glm-4.6v-flash": (
        "tier2-vision", 128000,
        "Z.ai catalog-$0 vision Flash rung -- the ladder's only free "
        "vision-capable keyed rung, key-gated"),
    "cloudflare/@cf/deepseek-ai/deepseek-v4.1-flash-1017": (
        "tier2-apply", 128000,
        "Workers AI route to DeepSeek V4.1 Flash 1017 (the TokenRouter "
        "email model) on the operator's own Cloudflare account; draws "
        "on the 10,000 Neurons/day free allocation, key+account-gated"),
    "cloudflare/@cf/openai/gpt-oss-120b": (
        "tier2-general", 128000,
        "Workers AI gpt-oss-120b -- the Groq-baselined model on a "
        "second, allocation-priced route, key+account-gated"),
    "cloudflare/@cf/qwen/qwen3.8-27b": (
        "tier2-general", 128000,
        "Workers AI Qwen3.8 rung, key+account-gated"),
    "cloudflare/@cf/meta/llama-3.3-70b-instruct-fp8-fast": (
        "tier2-general", 128000,
        "Workers AI Llama 3.3 70B fast rung, key+account-gated"),
    "cloudflare/@cf/zai-org/glm-4.7-flash": (
        "tier2-general", 200000,
        "Workers AI route to the Z.ai catalog-$0 Flash, "
        "key+account-gated"),
    "cloudflare/@cf/google/gemma-4-26b-a4b-it": (
        "tier2-judge", 262144,
        "Workers AI Gemma 4 26B -- a second route to the free "
        "ladder's judge family, key+account-gated"),
    "cloudflare/@cf/openai/gpt-oss-20b": (
        "tier2-general", 128000,
        "Workers AI gpt-oss-20b, the light fast rung, "
        "key+account-gated"),
    "cloudflare/@cf/meta/llama-3.1-8b-instruct": (
        "tier2-general", 128000,
        "Workers AI Llama 3.1 8B -- the probe-verified rung (200, "
        "usage.neurons = 0 on the 2026-12-04 connector probe), "
        "key+account-gated"),
    "googleai/gemini-flash-lite-latest": (
        "tier2-general", 1000000,
        "AI Studio free-tier Flash-Lite (verified live on the "
        "operator's key, served as gemini-3.5-flash-lite); carries "
        "the free-tier data-use caveat -- see the Tier 2g note, "
        "key-gated (GOOGLE_API_KEY)"),
    "googleai/gemini-2.5-flash": (
        "tier2-general", 1000000,
        "AI Studio free-tier Gemini 2.5 Flash, 1M context; data-use "
        "caveat applies, key-gated"),
    "googleai/gemini-flash-latest": (
        "tier2-general", 1000000,
        "AI Studio free-tier latest Flash alias; data-use caveat "
        "applies, key-gated"),
    "googleai/gemma-4-31b-it": (
        "tier2-judge", 262144,
        "AI Studio free-tier Gemma 4 31B -- the free ladder's judge "
        "model on a first-party route; data-use caveat applies, "
        "key-gated"),
    "googleai/gemma-4-26b-a4b-it": (
        "tier2-judge", 262144,
        "AI Studio free-tier Gemma 4 26B fallback rung; data-use "
        "caveat applies, key-gated"),
    "openrouter/free": (
        "tier2-tail", 200000,
        "OpenRouter's own free auto-router; the tail fallback when "
        "named rungs are saturated"),
}

#: Free in a catalog but NOT callable from Harness today -- shipped as
#: data so the census is visible, never admitted to a pool:
#: - OpenCode Zen free ids (10 in the live catalog 2026-12-04:
#:   big-pickle, deepseek-v4.1-flash-free -- the same DeepSeek as the
#:   TokenRouter email, free inside Zen too -- mimo-v2.6-flash-free,
#:   flint-40b-free, jev-1.13-free, hy4-flash-free,
#:   nemotron-3.5-super-vl-free, nemotron-3.5-lightning-free,
#:   iceman-free, seaglass-alpha-free; tidepool-alpha-free has left
#:   the catalog and is removed): the live Zen API answers keyless
#:   probes with 429 FreeUsageLimitError ("Free models work in
#:   OpenCode") -- re-probed 2026-12-04, still client-gated, and the
#:   API path is the paid Go subscription, which is not authorized.
#:   They are genuinely free inside the OpenCode client itself.
#: - OpenCode Go free ids (iceman-contributor-free): $0 tokens but a
#:   $10/mo subscription is required -- not authorized. (hungerg-free
#:   was delisted from the Go catalog itself on 2026-11-30 and is
#:   removed, not carried as catalog data.)
#: - Vercel stealth/glyph-cluster: $0 list price, but the gateway
#:   requires a Pro/Enterprise team with purchased credits for this
#:   model, so it is not $0-accessible in practice.
#: - Gestalt (Contra benchmark stealth): no public API, model ID or
#:   price exists anywhere -- watch-only, not a catalog entry.
FREE_CATALOG_ONLY = [
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/flint-40b-free",
    "opencode/jev-1.13-free",
    "opencode/hy4-flash-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/iceman-free",
    "opencode/seaglass-alpha-free",
    "opencode-go/iceman-contributor-free",
    "vercel/stealth/glyph-cluster",
]


def _free_committed_price(model):
    """Committed (prompt, completion) price for the free preset, or None.

    Same committed-price sources as the stealth gate, plus OpenRouter's
    own free auto-router id, which its catalog prices at exactly $0/$0
    without a ``:free`` suffix.
    """
    if model == "openrouter/free":
        return (0.0, 0.0)
    return _stealth_committed_price(model)


def free_qualifies(model):
    """True when a model may dispatch under the free preset: a committed
    price of exactly $0/$0 exists (fail closed on no committed price)."""
    price = _free_committed_price(model)
    return price is not None and price[0] == 0.0 and price[1] == 0.0


def free_preset_active(settings=None):
    """True when the free-optimization preset governs this process."""
    preset = getattr(settings, "model_preset", None)
    if preset is not None:
        return str(preset).strip().lower() == FREE_MODEL_PRESET
    env_preset = os.environ.get("HARNESS_MODEL_PRESET", "").strip().lower()
    if env_preset:
        return env_preset == FREE_MODEL_PRESET
    return _loaded_model_preset() == FREE_MODEL_PRESET


def assert_free_gate(model, settings=None):
    """Refuse a non-$0 model under the free preset (fail closed).

    A no-op when the preset is off. Under the preset, any model without a
    committed $0/$0 price raises before any HTTP call, on every backend.
    """
    if not free_preset_active(settings):
        return
    if not free_qualifies(model):
        raise HarnessError(
            f"free preset (HARNESS_MODEL_PRESET=free) refuses model "
            f"'{model}': only models with a committed $0 price may "
            f"dispatch under this profile")
# Daily usage rankings (model_permaslug + total_tokens per day). The
# evidence source for pool-candidate refresh (see harness/rankings.py).
OPENROUTER_RANKINGS_URL = "https://openrouter.ai/api/v1/datasets/rankings-daily"

# ---- EV-0..EV-5 model economics constants (see docs/jev-roadmap.md) --------
# EV-4 automatic pool rotation safety bounds:
EV_MIN_VALUE_RATIO = 1.15
EV_MAX_COST_INCREASE_AUTO = 0.0
EV_MAX_MOVES_PER_RUN = 1
EV_COOLDOWN_DAYS = 14
EV_MIN_OBSERVED_SAMPLES = 5
EV_MAX_HEAD_STREAK = 3
EV_MIN_UPTIME_1D = 0.90
EV_AUTO_APPLY = False
# Unified benchmark feed: Artificial Analysis (coding_index / agentic_index /
# intelligence_index), Design Arena, and OpenRouter's own tau-bench / GPQA /
# web-search evals (accuracy, avg_cost_per_task). Requires a key.
OPENROUTER_BENCHMARKS_URL = "https://openrouter.ai/api/v1/benchmarks"
# Per-provider endpoint feed. This is the only source of `discount`,
# `overrides`, `input_cache_read`, published uptime, and the real
# per-provider price spread -- `/models` publishes only an aggregate, which
# is what DF-EV-2 is about. One GET per model id (see the fetch budget).
OPENROUTER_ENDPOINTS_URL = "https://openrouter.ai/api/v1/models/{slug}/endpoints"

# Benchmark sources documented by the /benchmarks endpoint.
BENCHMARK_SOURCES = ("artificial-analysis", "design-arena", "openrouter")

# Published limits on the benchmark feed are 30 requests/minute and 500
# requests/day per account (the numbers are quoted in `fetch_endpoints`'s
# docstring rather than held as unused constants). This is why endpoint
# fetching is bounded rather than catalog-scoped: one GET per model means a
# full-catalog sweep (~400 models) would nearly exhaust the daily budget by
# itself. Catalog-wide coverage comes from /models (unmetered).
MAX_ENDPOINT_FETCHES_PER_RUN = 40

# Discount semantics. OpenRouter publishes a per-endpoint `discount` (0..1)
# alongside `prompt`/`completion`, but does NOT document whether the listed
# rates already have it applied. The two readings differ by exactly 2x at
# discount=0.5, so DF-EV-2 cannot be closed on a guess: EV-0 settles it with
# a measured probe and gates every downstream price computation on the
# recorded answer.
DISCOUNT_LISTED_IS_EFFECTIVE = "listed_is_effective"
DISCOUNT_IS_MULTIPLIER = "discount_is_multiplier"
# Neither hypothesis matched the measured charge (or both did -- provider
# price aliasing makes that possible, see economics.run_discount_probe).
DISCOUNT_UNRESOLVED = "unresolved"
DISCOUNT_AMBIGUOUS = "ambiguous"
# No endpoint carries a discount, so the question does not arise and listed
# rates are used as-is.
DISCOUNT_NOT_APPLICABLE = "not_applicable"
DISCOUNT_SEMANTICS_VALUES = (
    DISCOUNT_LISTED_IS_EFFECTIVE, DISCOUNT_IS_MULTIPLIER,
    DISCOUNT_NOT_APPLICABLE,
)
# Relative tolerance when matching a measured charge against a predicted one.
# OpenRouter computes cost deterministically, but a provider may bill a
# different endpoint than the one priced, so this is a band, not equality.
DISCOUNT_PROBE_TOLERANCE = 0.05
# Probe shape: the smallest call that still returns an itemized `usage`
# block. Reasoning is off deliberately -- hidden thinking is an unbudgeted
# variable in a pricing measurement.
DISCOUNT_PROBE_MAX_TOKENS = 64
DISCOUNT_PROBE_PROMPT = "Reply with the single word: ok"

# Evidence + verdict locations. BOTH are repo-committed, deliberately.
#
# `ECONOMICS_VERDICT_PATH` is what the price gate reads, so it is a REPO path,
# not a machine-global one: a verdict that authorizes every downstream cost
# decision has to be reviewable evidence that travels with the code, and two
# checkouts must not disagree about whether the gate is satisfied. It sits
# under audits/self/dogfood/ because that is where the DoD puts live receipts
# and because D11 (sd_corpus_integrity) already SHA-256-pins every tracked
# file there -- so a hand-edited verdict fails the audit deterministically and
# the refresh is the scripted one. There is deliberately no fallback to
# ~/.config: a verdict that exists only on one machine is not evidence, and a
# fallback would make the gate's answer depend on whose checkout is asking.
ECONOMICS_SCHEMA_VERSION = 1
ECONOMICS_VERDICT_PATH = "audits/self/dogfood/EV0A_DISCOUNT_SEMANTICS.json"

# MorphLite-compatible transformation backend. Selecting the `morph` backend
# explicitly opts into this model; ordinary Harness routing remains unchanged.
MORPH_MODEL = "morph/morph-v3-fast"

# Cost ceilings. The philosophy (inherited from fusion_lite.py): worst-case
# cost is a *guarantee*, computed before any network call, not an estimate.
HARD_MAX_COST = 1.00        # per-call ceiling can never be raised past this
# Default per-call (per-lane-run) ceiling. Raised from $0.02 with the verified
# 2026-09-13 paid slates: the wider vote pool's worst-case preflight reserve is
# ~$0.04 (actual verified cost of a 5-vote paid panel: $0.0038 -- see
# docs/MODEL_SELECTION_HANDOFF_2026-09-13.md). HARD_MAX_COST is unchanged.
DEFAULT_MAX_COST = 0.05
HARD_TASK_MAX_COST = 1.00   # per-task (multi-round apply) hard ceiling
# Raised from $0.05 with default-on paid escalation: the unknown-correctness
# ration (0.4 of the hard cap) must fund one worst-case paid rescue call
# (~$0.084 on the cheapest paid rung) or the saturation ladder starves the
# rung it just stepped up to. Still 2.5x under the hard ceiling.
DEFAULT_TASK_MAX_COST = 0.10
# Verify token budget. On the free tier cost is $0 regardless, so this is
# intentionally generous -- it is NOT a cost cap. It exists so long audit/
# analysis prompts get a full answer instead of truncating (a 300-token default
# made reasoning-heavy free models burn the budget on hidden thinking and
# return empty content). Individual free models still impose their own hard
# per-request output ceilings; anything above a provider's cap is simply
# ignored/truncated by OpenRouter, so a large value here is safe.
DEFAULT_MAX_TOKENS = 2048
DEFAULT_APPLY_MAX_TOKENS = 4096

# Run/stage TOKEN allowances (HV-3). These are not cost caps: a free model
# bills $0.00 and can still overflow a context window. The hard caps below
# are absolute -- like HARD_MAX_COST they cannot be raised past by config,
# env, or a caller, so a misconfigured value is refused before any dispatch.
# harness/token_budget.py is the one owner that enforces them.
DEFAULT_TOKEN_BUDGET_INPUT = 200000
DEFAULT_TOKEN_BUDGET_OUTPUT = 64000
HARD_TOKEN_BUDGET_INPUT = 4000000
HARD_TOKEN_BUDGET_OUTPUT = 1000000

# Composable run stages (HV-4). The *default set* is plan_contracts'
# STAGE_ORDER itself -- the stage vocabulary's one home (#308) -- not a
# restated tuple: the composition owner is harness/waist.py
# (resolve_stages), which is what refuses an unknown stage name; config
# only decides what an operator asks for by default, and the default is
# every stage, which is exactly how the lanes behaved before composition
# was selectable.
DEFAULT_HOURGLASS_STAGES = STAGE_ORDER

# ---- lane budgets and reasoning modes (ONE policy owner) -------------------
# Task-shaped token budgets (2026-09-13 operator ruling: "stop using reasoning
# if it's not needed here, or if it is, then appropriately allocate tokens").
# A vote is a cheap decision: hidden thinking starves the visible JSON, so
# structured votes run with reasoning explicitly disabled and a >=4096 output
# budget (600-700 starved even non-reasoning emitters into truncation). Judge
# synthesis, the convergence specialist, and escalation rungs need bounded
# depth: >=8192 with the caller's reasoning mode (auto by default; the
# auto/low heuristic lives in chat.py). Explicit caller configuration always
# wins over these defaults. Apply keeps its own 4096 budget untouched.
MIN_VOTE_TOKENS = 4096
MIN_SYNTHESIS_TOKENS = 8192
MIN_ANSWER_TOKENS = 4096
DEFAULT_ANSWER_TOKENS = 16384
# Structured claim votes are frequently longer than ordinary prose; the vote
# lane raises its floor when convergence is requested (kept next to the other
# lane minima as the ONE policy home; convergence.py imports it back for its
# own consumers).
MIN_CONVERGENCE_PANEL_TOKENS = 4096


def effective_lane_policy(role, max_tokens=None, reasoning_effort=None):
    """The ONE owner of per-lane token budgets and reasoning modes.

    role is one of "vote" (panel/claim votes), "judge" (judge synthesis and
    the convergence specialist), "escalation" (deep rungs), "apply"
    (unchanged historical behavior), or "answer"/"chat" (conversation and direct
    answers: dynamically bounded default up to 16384 tokens with floor 4096).
    Returns ``(max_tokens, reasoning_effort)`` with the lane minimum applied
    and the reasoning mode resolved: an explicit caller effort always passes
    through; otherwise votes disable reasoning ("off" -- an explicit
    ``{"effort": "none"}`` payload post-patch) and synthesis/escalation/answer
    lanes default to "auto".
    """
    requested = int(max_tokens or 0)
    if role == "vote":
        # "auto" is the settings sentinel, not a caller's explicit choice, so
        # it must not outrank the vote lane's own contract: a vote disables
        # reasoning unless the caller names an effort. Letting "auto" through
        # put a reasoning trace inside the vote budget, which is how a seat
        # returned reasoning-only output and burned that budget (#493).
        chosen = (reasoning_effort or "").strip().lower()
        effort = (chosen if chosen in ("off", "none", "low", "medium", "high", "on")
                  else "off")
        return max(requested, MIN_VOTE_TOKENS), effort
    if role in ("judge", "escalation"):
        effort = reasoning_effort or "auto"
        return max(requested, MIN_SYNTHESIS_TOKENS), effort
    if role in ("answer", "chat"):
        effort = reasoning_effort or "auto"
        tokens = max(requested, MIN_ANSWER_TOKENS) if requested else DEFAULT_ANSWER_TOKENS
        return tokens, effort
    if role == "apply":
        return requested, (reasoning_effort or "auto")
    raise ValueError(f"unknown lane role: {role}")


@dataclass(frozen=True)
class LanePolicy:
    """One lane's resolved spend: the max_tokens floor and reasoning effort."""

    tokens: int
    effort: str


@dataclass(frozen=True)
class PanelLanePolicy:
    """Immutable resolved lane policy for one ``panel_judge`` run.

    Construction applies every caller override EXACTLY ONCE through
    :func:`effective_lane_policy` (still the single policy source); consumers
    -- reservation computations and chat calls -- read
    ``policy.vote.tokens`` / ``policy.judge.tokens`` /
    ``policy.specialist.tokens`` (and ``.effort``) instead of parallel
    token/effort locals threaded through the lane. This is the struct that
    would have prevented the specialist reserve/call mismatch: there is one
    place to look up what a lane spends.

    Attributes (post-override):
        vote: panel votes; when convergence is requested the vote floor is
            the structured-claims minimum (a caller's lower bound is kept but
            raised to avoid truncation in the vote JSON).
        judge: judge synthesis; reserve rows use ``judge_reserve_tokens``
            (the synthesis budget plus the fixed headroom the prompt-builder
            adds), never a different lane's budget.
        specialist: the convergence specialist's JSON-rendering lane -- at the
            vote floor by ruling, NOT the synthesis floor (an 8192 budget
            defeats the window-aware vote trim on small-window specialists).
    """

    vote: LanePolicy
    judge: LanePolicy
    specialist: LanePolicy

    def __init__(self, *, max_tokens=None, reasoning_effort="auto",
                 run_convergence=False):
        vote_tokens, vote_effort = effective_lane_policy(
            "vote", max_tokens=max_tokens, reasoning_effort=reasoning_effort)
        if run_convergence:
            vote_tokens = max(vote_tokens, MIN_CONVERGENCE_PANEL_TOKENS)
        judge_tokens, judge_effort = effective_lane_policy(
            "judge", max_tokens=max_tokens, reasoning_effort=reasoning_effort)
        spec_tokens, spec_effort = effective_lane_policy(
            "vote", max_tokens=max_tokens, reasoning_effort=reasoning_effort)
        object.__setattr__(self, "vote", LanePolicy(vote_tokens, vote_effort))
        object.__setattr__(self, "judge", LanePolicy(judge_tokens, judge_effort))
        object.__setattr__(self, "specialist", LanePolicy(spec_tokens, spec_effort))

# BYOK spend is invisible to the tracked key's balance (confirmed on the
# SCMessenger account: mistralai/ routed via BYOK, plus the P0 block below for
# Claude/Anthropic models reaching the paid OpenRouter path).
#
# HARD prefixes are never used, period (P0). Additional org-prefixes observed
# to route via BYOK on a given account are LEARNED at runtime and persisted to
# byok_prefixes_path, so paid BYOK models rotate away automatically while free
# BYOK models (which cost $0 and leak nothing) are still usable.
BYOK_DENYLIST_PREFIXES = ("mistralai/", "anthropic/")
BYOK_PREFIXES_PATH = os.path.join(CONFIG_DIR, "byok_prefixes.json")

# Model capability registry (declared /models metadata + composite reliability).
CAPABILITIES_PATH = os.path.join(CONFIG_DIR, "capabilities.json")
CAPABILITIES_TTL = 24 * 3600  # refresh /models capability profiles at most once / TTL


def load_byok_prefixes(path=BYOK_PREFIXES_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def save_byok_prefixes(path, prefixes):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sorted(prefixes), f, indent=2)

# ---- Free-tier lanes (default) ----
# Curated from the live OpenRouter free list (Sept 2026), ordered by observed
# track record in real audits and bench probes: JSON-emission reliability,
# willingness to defer, and truncation behavior. north-mini-code is DEMOTED
# from the judge seat (and the panel head): as a reasoning model it burned
# its budget on hidden thinking and returned reasoning-only output in most
# live runs. The router rotates down the list and falls back to
# openrouter/free. Run `harness models` or `harness capabilities --refresh` to
# refresh against the live list.
# DF-MS-4 (2026-09-28): the live OpenRouter catalog no longer serves
# inclusionai/ling-3.0-flash-fin:free. Do not ship it in the free pools.
# Free-pool refresh (2026-11-29, live catalog pull): cohere/north-mini-code:free
# is likewise gone from the OpenRouter catalog; it is replaced above by
# nvidia/nemotron-3-ultra-550b-a55b:free (verified $0/$0, 1M context).
FREE_PANEL_POOL = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "openrouter/free",
]
# Judge must emit strict JSON. gemma is the most JSON-reliable free emitter in
# live runs (structured claims, consent, and specialist lanes all included);
# a reasoning-heavy judge burns its budget on hidden thinking instead.
FREE_JUDGE = "google/gemma-4-31b-it:free"
#
# DF-LING-2 (operator ruling 2026-09-23): Ling may be in rotation but
# never the default. DF-MS-4 removes the delisted free catalog id from both
# shipped free pools; the paid Ling rung remains in DEFAULT_PANEL_PAID at a
# non-default position. Keep all default and first-rung selections non-Ling.
FREE_APPLY_POOL = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "openrouter/free",
]

# Convergence-specialist fallback ladder, tried in order after the primary
# (which defaults to the judge). Ordered by observed track record rather than
# declared capability; only catalog-validated ids belong in shipped defaults.
# Rotation happens before the next start, never after a first failure the
# ledger already predicted. The specialist rotates down this ladder on HTTP
# error, paid-BYOK route, reasoning-only output, truncation, or unparseable JSON.
SPECIALIST_POOL_FREE = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
]

# ---- Paid lanes (use_free=False) ----
# Curated from the live OpenRouter catalog and per-call probes (2026-09-13;
# evidence: docs/MODEL_SELECTION_HANDOFF_2026-09-13.md). Same policy as the
# free pools -- stale ids hard-fatal at fetch_pricing, so re-validate before
# shipping a change here (the round-1 free-pool fix is the precedent).
# Vote pool: reasoning-OFF emitters verified parseable at 4096 budgets,
# ordered cheapest first (gemini-3.8-flash supersedes the banned
# gemini-2.5-pro; the V3-era deepseek ids and granite/llama-3.1-8b are
# dropped as superseded/oldest-generation).
DEFAULT_PANEL_PAID = [
    "deepseek/deepseek-v4-flash",
    "deepseek/deepseek-v4.1-flash",
    "inclusionai/ling-3.0-flash",
    "openai/gpt-4o-mini",
    "openai/gpt-5-mini",
    "openai/gpt-5.6-luna",
    "google/gemini-3.8-flash",
]
# Value-oriented deep-thinking judge (operator-endorsed); its route is
# MANDATORY-reasoning, which the chat lane supports via the param-rejection
# retry (an explicit disable draws one free 400, then the provider default).
DEFAULT_JUDGE_PAID = "z-ai/glm-5.3-flash"
# Price-efficient paid frontier rung (config constant, not a lane-local string).
# sliding_scale.resolve_frontier_model binds the unpaid default from here.
DEFAULT_FRONTIER_PAID = "qwen/qwen3.8-max-0902"
# Apply primary: the operator pick (rankings #3 and climbing), with verified
# cheaper/fallback candidates.
DEFAULT_APPLY_MODEL_PAID = "deepseek/deepseek-v4.1-flash"
DEFAULT_APPLY_POOL_PAID = [
    "deepseek/deepseek-v4.1-flash",
    "deepseek/deepseek-v4-flash",
    "openai/gpt-4o-mini",
    "openai/gpt-5.6-luna",
]

# Paid-lane specialist fallbacks (after the primary): strong JSON emitters
# first.
SPECIALIST_POOL_PAID = [
    "deepseek/deepseek-v4.1-flash",
]

# ---- Escalation ladders (judge-driven auto-escalation with de-escalation) ----
# Ordered from cheapest to most capable. The judge condenses context and
# directs escalation rung-by-rung; after the escalated model produces a plan,
# the system de-escalates back to the last tier that needed escalation.
# Each rung has an implicit per-rung cost cap enforced by SpendGovernor.
ESCALATION_POOL_FREE = [
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    # flint-v1.1, not v1.0: v1.0 is delisted (see the free-pool refresh
    # note above; succeeded by v1.1, which the other pools already
    # carry). Landing interaction (#1115 x #892, 2026-12-10): the
    # stale v1.0 id was the pool's last shipped-but-unspecced member
    # under S8 (#1110).
    "recursive/flint-v1.1:free",
]

# Paid escalation ladder: cheapest -> most capable. qwen3.8-max is the
# price-efficient frontier rung (same listed intelligence tier as the
# anthropic/openai flagships at $2/$6 vs their $10/$50), so it slots in
# before them: the ladder reaches frontier intelligence at frontier-price
# first and only climbs to the $10/$50 flagships when the judge escalates
# past it. Per-rung cost caps are advisory (enforced by SpendGovernor
# preflight). Only catalog-validated ids belong here (stale ids hard-fatal
# at fetch_pricing).
ESCALATION_POOL_PAID = [
    "z-ai/glm-5.3-flash",
    "deepseek/deepseek-v4-pro",
    "qwen/qwen3.8-max-0902",
    "openai/gpt-4.1",
    "openai/gpt-5.6-sol",
]

# The smartest judge available per tier (used when judge auto-selection is on).
# Free tier: gemma-4-31b-it:free (already DEFAULT_JUDGE for free).
# Paid tier: flagship-class from the verified deep-think tier.
DEFAULT_JUDGE_PAID_TOP = "openai/gpt-5.6-sol"

# Per-rung advisory cost caps (USD). Documented policy for operators and the
# judge's worth-gating decision; the hard enforcement is still
# HARD_TASK_MAX_COST / HARD_MAX_COST via SpendGovernor preflight.
ESCALATION_RUNG_CAPS = {
    "free": [0.0, 0.0, 0.0],
    "paid": [0.03, 0.06, 0.15, 0.20, 0.25],
}

# ---- Fireworks direct lanes (EV-7: use_fireworks=True) ----
# Every id here must be a row WITH a dispatch path and a committed rate in
# packs/fireworks.endpoints.json (#512): the laptop-local pool prices each
# candidate from that pack and drops an unpriced id, so a shipped id the pack
# no longer carries makes its whole backend half inert by skew. The pack is
# generated from the priced snapshot, so these lists move only with it, and
# tests/test_direct_compat.py pins the agreement.
DEFAULT_FIREWORKS_APPLY_POOL = [
    "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b",
    "accounts/fireworks/models/deepseek-v4p1-flash",
    "accounts/fireworks/models/kimi-k3",
]
DEFAULT_FIREWORKS_PANEL_POOL = [
    "accounts/fireworks/models/deepseek-v4p1-flash",
    "accounts/fireworks/models/glm-5p3",
    "accounts/fireworks/models/kimi-k3",
]
DEFAULT_FIREWORKS_JUDGE_MODEL = "accounts/fireworks/models/glm-5p3"

# ---- Meta direct lanes (use_meta=True / model_preset="muse") ----
# The Muse-only preset: every surface pinned to Meta's Muse models, served
# by the direct Meta provider, never OpenRouter. Spark is the fast, cheap
# rung; Wonder is the deep rung. Bare ids are the Meta API's own model ids.
DEFAULT_META_PANEL_POOL = [
    "muse-spark-1.3",
    "muse-wonder-1.0",
]
DEFAULT_META_APPLY_POOL = [
    "muse-spark-1.3",
    "muse-wonder-1.0",
]
DEFAULT_META_ESCALATION_POOL = [
    "muse-spark-1.3",
    "muse-wonder-1.0",
]
DEFAULT_META_JUDGE_MODEL = "muse-wonder-1.0"

# ---- Groq / Cerebras direct lanes (W0.5, issue #510) ----
# Every id is "<provider>/<provider-native id>"; the committed offers live in
# harness/direct_compat.py. Each pool is cheapest-first by the committed
# per-token list rates (apply workload: 4000 in / 1500 out). A missing key
# excludes the whole pool (see direct_backend_pool); the pools below never
# enter shipped_model_ids because they are not OpenRouter ids and the
# shipped catalog check only validates OpenRouter ids.
DEFAULT_GROQ_POOL = [
    "groq/openai/gpt-oss-20b",
    "groq/openai/gpt-oss-120b",
    # groq/qwen/qwen3-32b removed (#523): absent from the live model list,
    # so it 404s. Its served replacement qwen/qwen3.8-27b has no committed
    # rate, so the pool stays at two ids until a rate is committed.
]
DEFAULT_CEREBRAS_POOL = [
    "cerebras/gpt-oss-120b",
    "cerebras/qwen-3-32b",
]
# Kilo's committed lane is the free stealth model Glyph Cluster: $0/$0 at
# the provider's published free rate, no key required (see
# harness/direct_compat.py KILO_OFFERS and resolve_kilo_key).
DEFAULT_KILO_POOL = [
    "kilo/stealth/glyph-cluster",
]
# TokenRouter's committed lane is its catalog-$0 set (see
# harness/direct_compat.py TOKENROUTER_OFFERS and the Tier 2c note
# above); the pool assembles only when a key is configured.
DEFAULT_TOKENROUTER_POOL = [
    "tokenrouter/deepseek/deepseek-v4.1-flash-1214-free",
    "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
    "tokenrouter/z-ai/glm-5.3-flash-free",
    "tokenrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]
# NIM's committed lane is its build.nvidia.com free-endpoint set (see
# harness/direct_compat.py NIM_OFFERS); assembles only with a key.
DEFAULT_NIM_POOL = list(FREE_TIER2_NIM_POOL)
# Z.ai's committed lane is its catalog-$0 trio (see ZAI_OFFERS);
# assembles only with a key.
DEFAULT_ZAI_POOL = [
    "zai/glm-4.7-flash",
    "zai/glm-4.5-flash",
    "zai/glm-4.6v-flash",
]
# Workers AI's committed lane is the Tier 2f allocation-efficient set
# (see CLOUDFLARE_OFFERS); assembles only with token + account id.
DEFAULT_CLOUDFLARE_POOL = list(FREE_TIER2_CLOUDFLARE_POOL)
# Google AI Studio's committed lane is the Tier 2g free-tier set (see
# GOOGLEAI_OFFERS); assembles only with a key.
DEFAULT_GOOGLEAI_POOL = list(FREE_TIER2_GOOGLEAI_POOL)


def shipped_model_ids():
    """Every default lane model id this install ships with, across both tier
    policies -- the complete set `capabilities --check-shipped` validates
    against the live catalog (a stale shipped id hard-fatals at
    fetch_pricing; the round-1 free-pool fix and the stale paid default are
    the precedent). One enumeration: add a pool constant here, not to every
    freshness test."""
    return (set(FREE_PANEL_POOL) | {FREE_JUDGE} | set(FREE_APPLY_POOL)
            | set(SPECIALIST_POOL_FREE)
            | set(DEFAULT_PANEL_PAID) | {DEFAULT_JUDGE_PAID}
            | set(DEFAULT_APPLY_POOL_PAID) | set(SPECIALIST_POOL_PAID)
            | set(ESCALATION_POOL_FREE) | set(ESCALATION_POOL_PAID)
            | {DEFAULT_JUDGE_PAID_TOP})


#: Apply-workload shape used to order the laptop-local direct pool
#: cheapest-capable-first (input, output tokens; mirrors the apply lane).
DIRECT_POOL_WORKLOAD = (4000, 1500)


def _direct_offer_rates():
    """Per-token rates for every committed direct-backend id.

    Fireworks rates come from the committed endpoints pack (the existing
    price data), Meta/Groq/Cerebras rates from their committed offers. A
    pack that cannot be read excludes the Fireworks ids loudly (a warning,
    never a silent drop and never a load failure): every other backend still
    assembles.
    """
    from . import direct_compat as _dc
    from .meta import META_OFFERS
    rates = {}
    for mid, offer in list(_dc.GROQ_OFFERS.items()) + list(
            _dc.CEREBRAS_OFFERS.items()) + list(_dc.KILO_OFFERS.items()) \
            + list(_dc.TOKENROUTER_OFFERS.items()) \
            + list(_dc.NIM_OFFERS.items()) + list(_dc.ZAI_OFFERS.items()) \
            + list(_dc.CLOUDFLARE_OFFERS.items()) \
            + list(_dc.GOOGLEAI_OFFERS.items()):
        rates[mid] = (offer.prompt, offer.completion)
    for mid, offer in META_OFFERS.items():
        rates[mid] = (offer.prompt, offer.completion)
    try:
        from .endpoint_pricing import load_fireworks_endpoints
        for path, price in load_fireworks_endpoints()["endpoints"].items():
            rates[path] = (price.prompt, price.completion)
    except HarnessError as exc:
        eprint(f"[warn] direct pool: Fireworks pack unreadable ({exc}); "
               "Fireworks ids excluded from the laptop-local pool.")
    return rates


def direct_backend_pool(*, groq_key=None, cerebras_key=None,
                        fireworks_key=None, meta_key=None, kilo_key=None,
                        tokenrouter_key=None, nim_key=None, zai_key=None,
                        cloudflare_key=None, cloudflare_account_id=None,
                        google_key=None):
    """Key-available direct-backend ids, cheapest-capable-first (W0.5 #510).

    Candidates are the committed Fireworks paths, Muse ids, and groq/* /
    cerebras/* / kilo/* ids; a missing key excludes that backend's ids, and
    an id with no committed offer is excluded rather than priced on a
    guess. Ordering is by blended apply-workload cost from existing price
    data (cheapest first, id tiebreak), so the cheapest capable rung is
    tried first. Keys are presence only here -- their values are never
    logged.

    Kilo is the keyless exception: ``kilo_key=None`` (the default) resolves
    through resolve_kilo_key(), whose no-key sentinel admits the kilo ids
    by default; an explicit empty string opts out.
    """
    in_tok, out_tok = DIRECT_POOL_WORKLOAD
    rates = _direct_offer_rates()
    keyed = []
    if groq_key:
        keyed.extend(DEFAULT_GROQ_POOL)
    if cerebras_key:
        keyed.extend(DEFAULT_CEREBRAS_POOL)
    if kilo_key is None:
        kilo_key = resolve_kilo_key()
    if kilo_key:
        keyed.extend(DEFAULT_KILO_POOL)
    if tokenrouter_key:
        keyed.extend(DEFAULT_TOKENROUTER_POOL)
    if nim_key:
        keyed.extend(DEFAULT_NIM_POOL)
    if zai_key:
        keyed.extend(DEFAULT_ZAI_POOL)
    if cloudflare_key and cloudflare_account_id:
        keyed.extend(DEFAULT_CLOUDFLARE_POOL)
    if google_key:
        keyed.extend(DEFAULT_GOOGLEAI_POOL)
    if fireworks_key:
        keyed.extend(_dedup(list(DEFAULT_FIREWORKS_APPLY_POOL)
                             + list(DEFAULT_FIREWORKS_PANEL_POOL)
                             + [DEFAULT_FIREWORKS_JUDGE_MODEL]))
    if meta_key:
        keyed.extend(_dedup(list(DEFAULT_META_APPLY_POOL)
                             + list(DEFAULT_META_PANEL_POOL)
                             + [DEFAULT_META_JUDGE_MODEL]))
    priced = []
    for mid in _dedup(keyed):
        rate = rates.get(mid)
        if rate is None:
            continue
        prompt, completion = rate
        priced.append((in_tok * prompt + out_tok * completion, mid))
    priced.sort(key=lambda row: (row[0], row[1]))
    return [mid for _, mid in priced]


def laptop_local_pool(*, groq_key=None, cerebras_key=None,
                      fireworks_key=None, meta_key=None, free_pool=None,
                      kilo_key=None, tokenrouter_key=None, nim_key=None,
                      zai_key=None, cloudflare_key=None,
                      cloudflare_account_id=None, google_key=None):
    """The laptop-local pool (W0.5 #510): keyed direct ids, then :free rungs.

    ``free_pool`` defaults to ``FREE_APPLY_POOL``; callers serving another
    lane pass that lane's free pool. Existing pool order semantics are
    untouched -- both halves keep their own order, the direct half sorted
    cheapest-capable-first and the free half exactly as shipped. ``kilo_key``
    follows direct_backend_pool: None resolves (keyless by default), an
    explicit empty string opts Kilo out.
    """
    return (direct_backend_pool(
        groq_key=groq_key, cerebras_key=cerebras_key,
        fireworks_key=fireworks_key, meta_key=meta_key, kilo_key=kilo_key,
        tokenrouter_key=tokenrouter_key, nim_key=nim_key,
        zai_key=zai_key, cloudflare_key=cloudflare_key,
        cloudflare_account_id=cloudflare_account_id,
        google_key=google_key)
        + list(free_pool if free_pool is not None else FREE_APPLY_POOL))


def _blended_committed_cost(model):
    """Blended workload cost of a model from its committed price.

    The cross-backend ordering number for seat-pool admission (#1142):
    the DIRECT_POOL_WORKLOAD token weights over the committed
    (prompt, completion) price -- _free_committed_price covers the
    direct offers, the Meta/Fireworks offers, and the OpenRouter
    catalog snapshot / :free markings, so every backend's ids price
    from the same committed sources the gates use. None when no
    committed price exists: callers never order on a guess.
    """
    price = _free_committed_price(model)
    if price is None:
        return None
    in_tok, out_tok = DIRECT_POOL_WORKLOAD
    return in_tok * price[0] + out_tok * price[1]


def admit_direct_backends(pool, direct_ids):
    """Merge key-gated direct-backend ids into a seat pool (#1142).

    Cheapest-capable ACROSS backends: each direct id is inserted
    before the first existing member whose committed blended cost
    exceeds its own, and after every member that is cheaper, equal,
    or unpriceable. Existing members keep their relative order
    exactly -- their order is a shipped capability judgment, and an
    unpriceable member is never demoted on a guess. ``direct_ids``
    arrives cheapest-first (direct_backend_pool's order) and is
    inserted in that order, so the merged pool's direct subsequence
    is cheapest-first too.
    """
    merged = list(pool or [])
    for mid in direct_ids or []:
        if mid in merged:
            continue
        cost = _blended_committed_cost(mid)
        at = len(merged)
        if cost is not None:
            for i, member in enumerate(merged):
                member_cost = _blended_committed_cost(member)
                if member_cost is not None and member_cost > cost:
                    at = i
                    break
        merged.insert(at, mid)
    return merged

_ENV_NAMES = {
    "use_free": "HARNESS_USE_FREE",
    "use_fireworks": "HARNESS_USE_FIREWORKS",
    "fireworks_key": "FIREWORKS_API_KEY",
    "use_meta": "HARNESS_USE_META",
    "meta_key": "META_API_KEY",
    "model_preset": "HARNESS_MODEL_PRESET",
    "trial_model": "HARNESS_TRIAL_MODEL",
    "panel": "HARNESS_PANEL",
    "panel_pool": "HARNESS_PANEL_POOL",
    "judge": "HARNESS_JUDGE",
    "judge_top": "HARNESS_JUDGE_TOP",
    "convergence_model": "HARNESS_CONVERGENCE_MODEL",
    "specialist_pool": "HARNESS_SPECIALIST_POOL",
    "apply_model": "HARNESS_APPLY_MODEL",
    "apply_pool": "HARNESS_APPLY_POOL",
    "escalation_pool": "HARNESS_ESCALATION_POOL",
    "escalation_model": "HARNESS_ESCALATION_MODEL",
    "max_cost": "HARNESS_MAX_COST",
    "task_max_cost": "HARNESS_TASK_MAX_COST",
    "max_tokens": "HARNESS_MAX_TOKENS",
    "apply_max_tokens": "HARNESS_APPLY_MAX_TOKENS",
    "token_budget_input": "HARNESS_TOKEN_BUDGET_INPUT",
    "token_budget_output": "HARNESS_TOKEN_BUDGET_OUTPUT",
    "hourglass_stages": "HARNESS_HOURGLASS_STAGES",
    "reasoning_effort": "HARNESS_REASONING_EFFORT",
    "reasoning_token_budget": "HARNESS_REASONING_TOKEN_BUDGET",
    "max_panelists": "HARNESS_MAX_PANELISTS",
    "max_rotations": "HARNESS_MAX_ROTATIONS",
    "max_orch_rounds": "HARNESS_MAX_ORCH_ROUNDS",
    "renew_consent": "HARNESS_RENEW_CONSENT",
    "ledger_path": "HARNESS_LEDGER",
    "expect_key_label": "HARNESS_EXPECT_KEY_LABEL",
    "default_require_consent": "HARNESS_DEFAULT_REQUIRE_CONSENT",
    "allow_escalation": "HARNESS_ALLOW_ESCALATION",
    "paid_failover": "HARNESS_PAID_FAILOVER",
    "owner_tier": "HARNESS_OWNER_TIER",
    "jev_primary_mode": "HARNESS_JEV_PRIMARY_MODE",
    "mcp_allow_write": "HARNESS_MCP_ALLOW_WRITE",
    "mcp_allow_verify": "HARNESS_MCP_ALLOW_VERIFY",
    "mcp_allowed_roots": "HARNESS_MCP_ALLOWED_ROOTS",
    "mcp_tool_timeout": "HARNESS_MCP_TOOL_TIMEOUT",
    "mcp_auth_token": "HARNESS_MCP_AUTH_TOKEN",
    "frontier_model": "HARNESS_FRONTIER_MODEL",
    "hourglass_confirm": "HARNESS_HOURGLASS_CONFIRM",
    "hourglass_isolate": "HARNESS_HOURGLASS_ISOLATE",
    "hourglass_parallel": "HARNESS_HOURGLASS_PARALLEL",
    "hourglass_require_attestation": "HARNESS_HOURGLASS_REQUIRE_ATTESTATION",
    "hourglass_decompose": "HARNESS_HOURGLASS_DECOMPOSE",
    "openrouter_floor_default": "HARNESS_OPENROUTER_FLOOR",
    "max_price_prompt": "HARNESS_MAX_PRICE_PROMPT",
    "max_price_completion": "HARNESS_MAX_PRICE_COMPLETION",
    "jev_api_key": "HARNESS_JEV_KEY",
    "jev_endpoint": "HARNESS_JEV_ENDPOINT",
    "jev_model": "HARNESS_JEV_MODEL",
    "min_confidence": "HARNESS_MIN_CONFIDENCE",
    "openrouter_enabled": "HARNESS_OPENROUTER_ENABLED",
    "fireworks_enabled": "HARNESS_FIREWORKS_ENABLED",
    "fireworks_budget_usd": "HARNESS_FIREWORKS_BUDGET_USD",
    "groq_key": "GROQ_API_KEY",
    "cerebras_key": "CEREBRAS_API_KEY",
    "kilo_key": "KILO_API_KEY",
    "tokenrouter_key": "TOKENROUTER_API_KEY",
    "nim_key": "NVIDIA_API_KEY",
    "zai_key": "ZAI_API_KEY",
    "cloudflare_key": "CLOUDFLARE_API_TOKEN",
    "cloudflare_account_id": "CLOUDFLARE_ACCOUNT_ID",
    "google_key": "GOOGLE_API_KEY",
    "use_local_pool": "HARNESS_USE_LOCAL_POOL",
    "meta_enabled": "HARNESS_META_ENABLED",
    "meta_budget_usd": "HARNESS_META_BUDGET_USD",
    "fetch_allowlist_enabled": "HARNESS_FETCH_ALLOWLIST_ENABLED",
    "fetch_allowlist_hosts": "HARNESS_FETCH_ALLOWLIST_HOSTS",
}


def _read_key_file(path, name="OPENROUTER_API_KEY"):
    """Parse a `NAME=...` line (default OPENROUTER_API_KEY) out of an env file."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    if k.strip() == name and v.strip():
                        return v.strip().strip('"').strip("'")
    except OSError:
        return None
    return None


def _warn_insecure_keyfile(path):
    """Loudly warn when a key file is group/world readable (POSIX only).

    A leaked OpenRouter key spends real money, so a permissive key file is a
    silent credential hazard. We warn rather than refuse: the user's working
    setup must not break, but the failure mode must not be silent.

    PLAT-osal: the permission question belongs to osal, which answers
    "not modelled" on Windows (there the ACL is the real control) instead of
    asking ``os.name`` here and pretending a mode exists.
    """
    if osal.keyfile_is_insecure(path):
        mode = osal.keyfile_mode(path)
        # osal answers None where it does not model modes (Windows ACLs);
        # the warning still stands, only the number is unavailable.
        shown = oct(mode) if mode is not None else "unknown"
        eprint(f"[warn] key file {path} is group/world readable (mode "
               f"{shown}); restrict it with chmod 600.")


def _opt_float(raw):
    """Optional float from configuration: absent stays absent.

    ``float(get(...))`` reads the key twice, so the None guard does not reach
    the conversion as far as a type checker is concerned; one read, one
    decision (#445).
    """
    return None if raw is None else float(raw)


def resolve_api_key_with_source():
    """Resolve the OpenRouter key and return safe source metadata.

    Key identity is enforced by SpendGovernor.verify_key (exact match of
    the live /key label, never echoed into errors). An earlier revision
    tried to pre-check the label here by splitting the key string itself,
    which can never yield a label -- that dead guard is gone rather than
    left to reject every real key the day someone passes it a label. The
    source contains only a file path or environment-variable name; callers
    must never serialize or log the key itself.
    """
    for p in (
        os.path.join(os.path.expanduser("~/.config/scmorc"), "openrouter_fusion.env"),
        os.path.join(os.path.expanduser("~/.config/scmorc"), "openrouter.env"),
        os.path.join(CONFIG_DIR, "openrouter.env"),
    ):
        k = _read_key_file(p)
        if k:
            _warn_insecure_keyfile(p)
            return k, {"kind": "file", "path": p}
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        eprint("[warn] using OPENROUTER_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
        return key, {"kind": "environment", "name": "OPENROUTER_API_KEY"}
    return None, None


def resolve_api_key():
    """Resolve the OpenRouter key using the one shared source policy."""
    return resolve_api_key_with_source()[0]


def resolve_jev_key():
    """Resolve the Jev / System One API key: env file first, then environment.

    Checks ~/.config/scmorc/jev.env, $HARNESS_CONFIG_DIR/jev.env (default:
    ~/.config/harness/jev.env), and environment variables HARNESS_JEV_KEY,
    TYPESAFE_API_KEY, and JEV_API_KEY.
    """
    for p in (
        os.path.join(os.path.expanduser("~/.config/scmorc"), "jev.env"),
        os.path.join(CONFIG_DIR, "jev.env"),
    ):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        if k.strip() in ("HARNESS_JEV_KEY", "JEV_API_KEY", "TYPESAFE_API_KEY") and v.strip():
                            _warn_insecure_keyfile(p)
                            return v.strip().strip('"').strip("'")
        except OSError:
            pass
    return (os.environ.get("HARNESS_JEV_KEY")
            or os.environ.get("TYPESAFE_API_KEY")
            or os.environ.get("JEV_API_KEY"))


def resolve_fireworks_key(key_file=None):
    """Resolve the Fireworks key: scmorc file, harness file, then the env var.

    Only presence is ever logged; the value is returned to the caller and
    never echoed. Windows ACL hardening is a setup-time concern and is not
    performed here.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "fireworks.env"),
        os.path.join(CONFIG_DIR, "fireworks.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "FIREWORKS_API_KEY") or _read_key_file(p, "HARNESS_FIREWORKS_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("FIREWORKS_API_KEY") or os.environ.get("HARNESS_FIREWORKS_KEY")
    if key:
        eprint("[warn] using FIREWORKS_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_meta_key(key_file=None):
    """Resolve the Meta (Muse) API key: scmorc file, harness file, then env.

    The credential is the Meta Model API key. Both the META_API_KEY and
    MUSE_API_KEY names are accepted, in key files and in the environment
    (the CivicScope portal's env uses the latter). Only presence is ever
    logged; the value is returned to the caller and never echoed.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "meta.env"),
        os.path.join(CONFIG_DIR, "meta.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "META_API_KEY") or _read_key_file(p, "MUSE_API_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("META_API_KEY") or os.environ.get("MUSE_API_KEY")
    if key:
        eprint("[warn] using META_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_groq_key(key_file=None):
    """Resolve the Groq key: scmorc file, harness file, then the env var.

    Only presence is ever logged; the value is returned to the caller and
    never echoed. Groq offers trial credits on new accounts (console.groq.com),
    so a missing key also means the operator has not onboarded yet.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "groq.env"),
        os.path.join(CONFIG_DIR, "groq.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "GROQ_API_KEY") or _read_key_file(p, "HARNESS_GROQ_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("GROQ_API_KEY") or os.environ.get("HARNESS_GROQ_KEY")
    if key:
        eprint("[warn] using GROQ_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_cerebras_key(key_file=None):
    """Resolve the Cerebras key: scmorc file, harness file, then the env var.

    Only presence is ever logged; the value is returned to the caller and
    never echoed. Cerebras grants $5 in trial credits to new accounts
    (cloud.cerebras.ai), so a missing key also means the operator has not
    onboarded yet.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "cerebras.env"),
        os.path.join(CONFIG_DIR, "cerebras.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "CEREBRAS_API_KEY") or _read_key_file(p, "HARNESS_CEREBRAS_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("CEREBRAS_API_KEY") or os.environ.get("HARNESS_CEREBRAS_KEY")
    if key:
        eprint("[warn] using CEREBRAS_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_kilo_key(key_file=None):
    """Resolve the Kilo key: scmorc file, harness file, then the env var.

    Kilo's gateway needs NO key for its free models (no signup; the free
    stealth model Glyph Cluster serves keyless), so unlike the Groq and
    Cerebras resolvers this one never returns None: with no configured key
    it returns KILO_NO_KEY_SENTINEL, the presence placeholder the pool
    gate and dispatch key on (dispatch translates it to an empty posted
    key, because Kilo rejects bearer tokens it did not issue). A
    configured key (kilo.env files, KILO_API_KEY, or HARNESS_KILO_KEY)
    wins when present, for accounts that hold one. Only presence is ever
    logged; a configured value is returned to the caller and never echoed.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "kilo.env"),
        os.path.join(CONFIG_DIR, "kilo.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "KILO_API_KEY") or _read_key_file(p, "HARNESS_KILO_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("KILO_API_KEY") or os.environ.get("HARNESS_KILO_KEY")
    if key:
        eprint("[warn] using KILO_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
        return key
    return KILO_NO_KEY_SENTINEL


def resolve_tokenrouter_key(key_file=None):
    """Resolve the TokenRouter key: scmorc file, harness file, then env.

    TokenRouter needs a real account key (sign up at tokenrouter.com,
    then console -> API Keys -> Create Key, per the official feature
    guide); unlike Kilo there is no keyless lane, so a missing key
    returns None and the TokenRouter ids stay catalog-only -- the pool
    gate and dispatch refuse them rather than posting a placeholder.
    Only presence is ever logged; the value is never echoed.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "tokenrouter.env"),
        os.path.join(CONFIG_DIR, "tokenrouter.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "TOKENROUTER_API_KEY") or _read_key_file(p, "HARNESS_TOKENROUTER_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("TOKENROUTER_API_KEY") or os.environ.get("HARNESS_TOKENROUTER_KEY")
    if key:
        eprint("[warn] using TOKENROUTER_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_nim_key(key_file=None):
    """Resolve the NVIDIA NIM (build.nvidia.com) key: scmorc file,
    harness file, then env.

    The free endpoints need a real (free) account key from
    build.nvidia.com; a missing key returns None and the nim/* ids
    stay catalog-only. Only presence is ever logged.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "nvidia.env"),
        os.path.join(CONFIG_DIR, "nvidia.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "NVIDIA_API_KEY") or _read_key_file(p, "HARNESS_NVIDIA_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("NVIDIA_API_KEY") or os.environ.get("HARNESS_NVIDIA_KEY")
    if key:
        eprint("[warn] using NVIDIA_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_zai_key(key_file=None):
    """Resolve the Z.ai key: scmorc file, harness file, then env.

    A free Z.ai account key is required even for the catalog-$0
    models; a missing key returns None and the zai/* ids stay
    catalog-only. Only presence is ever logged.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "zai.env"),
        os.path.join(CONFIG_DIR, "zai.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "ZAI_API_KEY") or _read_key_file(p, "HARNESS_ZAI_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("ZAI_API_KEY") or os.environ.get("HARNESS_ZAI_KEY")
    if key:
        eprint("[warn] using ZAI_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def resolve_cloudflare_key(key_file=None):
    """Resolve the Cloudflare API token: scmorc file, harness file, env.

    A Workers-AI-scoped token is required; a missing token returns
    None and the cloudflare/* ids stay catalog-only. Only presence is
    ever logged.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "cloudflare.env"),
        os.path.join(CONFIG_DIR, "cloudflare.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "CLOUDFLARE_API_TOKEN") or _read_key_file(p, "HARNESS_CLOUDFLARE_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("HARNESS_CLOUDFLARE_KEY")
    if key:
        eprint("[warn] using CLOUDFLARE_API_TOKEN from the process "
               "environment; prefer a 0600 key file for interactive use.")
    return key or None


def resolve_cloudflare_account_id(key_file=None):
    """Resolve the Cloudflare account id (not a secret): env, then the
    cloudflare.env key files' CLOUDFLARE_ACCOUNT_ID line.

    Workers AI URLs are per-account, so dispatch needs the id beside
    the token; a missing id returns None and dispatch refuses rather
    than posting to a malformed URL.
    """
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    if account:
        return account.strip() or None
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "cloudflare.env"),
        os.path.join(CONFIG_DIR, "cloudflare.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "CLOUDFLARE_ACCOUNT_ID")
        if k:
            return k
    return None


def resolve_google_key(key_file=None):
    """Resolve the Google AI Studio key: scmorc file, harness file, env.

    A free-tier AI Studio key is required; a missing key returns None
    and the googleai/* ids stay catalog-only. Only presence is logged.
    """
    candidates = ([key_file] if key_file else [
        os.path.join(os.path.expanduser("~/.config/scmorc"), "google.env"),
        os.path.join(CONFIG_DIR, "google.env"),
    ])
    for p in candidates:
        k = _read_key_file(p, "GOOGLE_API_KEY") or _read_key_file(p, "HARNESS_GOOGLE_KEY")
        if k:
            _warn_insecure_keyfile(p)
            return k
    key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("HARNESS_GOOGLE_KEY")
    if key:
        eprint("[warn] using GOOGLE_API_KEY from the process environment; "
               "prefer a 0600 key file for interactive use.")
    return key or None


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _split_list(value):
    """Split a comma string into a clean list; pass lists through unchanged.

    config.json persists lists as JSON lists, so a load -- or an
    ``update_config`` validate-before-write round trip -- hands back a list,
    not the comma string the env var carried. Stringifying it first (the old
    ``_split_list(str(...))`` call sites) corrupted every item with
    bracket/quote characters: ``[]`` came back as ``['[]']`` (caught by the
    #830 census round-trip test). Lists pass through item-by-item; anything
    else keeps the old comma-split behavior exactly.
    """
    if isinstance(value, (list, tuple)):
        return [x.strip() for x in value
                if isinstance(x, str) and x.strip()]
    return [x.strip() for x in str(value).split(",") if x.strip()]


def _dedup(seq):
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


class Settings:
    def __init__(self, use_free, panel, panel_pool, judge, judge_top, convergence_model, specialist_pool,
                 apply_model, apply_pool, escalation_pool, escalation_model, max_cost, task_max_cost, max_tokens,
                 apply_max_tokens, reasoning_effort, reasoning_token_budget,
                 max_panelists, max_rotations, renew_consent, ledger_path,
                  expect_key_label, default_require_consent, allow_escalation,
                  mcp_allow_write=False, mcp_allow_verify=False, mcp_allowed_roots=None,
                  mcp_tool_timeout=1800, mcp_auth_token=None, frontier_model=None,
                  hourglass_confirm=True, hourglass_isolate=True,
                  hourglass_parallel=True, hourglass_require_attestation=True,
                  hourglass_decompose=None,
                  hourglass_stages=None,
                  openrouter_floor_default=True, max_price_prompt=None,
                  max_price_completion=None, jev_api_key=None,
                  jev_disabled=False, jev_primary_mode=False,
                  jev_endpoint="https://api.typesafe.ai/v1/systemone",
                  jev_model="jev-latest", min_confidence=0.70,
                  token_budget_input=DEFAULT_TOKEN_BUDGET_INPUT,
                  token_budget_output=DEFAULT_TOKEN_BUDGET_OUTPUT,
                  openrouter_enabled=True, fireworks_enabled=False,
                  fireworks_budget_usd=0.0,
                  use_fireworks=False, fireworks_key="", trial_model="",
                  fetch_allowlist_enabled=True, fetch_allowlist_hosts=None,
                  meta_enabled=False, use_meta=False, meta_key="",
                  meta_budget_usd=0.0, groq_key="", cerebras_key="",
                  kilo_key="", tokenrouter_key="", nim_key="",
                  zai_key="", cloudflare_key="",
                  cloudflare_account_id="", google_key="",
                  model_preset="",
                  local_pool=None, use_local_pool=False,
                  max_orch_rounds=3, fireworks_budget_explicit=None,
                  paid_failover=False, owner_tier=False):
        self.use_free = use_free
        self.openrouter_enabled = bool(openrouter_enabled)
        self.fireworks_enabled = bool(fireworks_enabled or use_fireworks)
        self.fireworks_budget_usd = float(fireworks_budget_usd)
        # Whether the operator actually set the Fireworks budget (#683
        # finding 7): an explicit zero is a prohibition, not "unset", so the
        # session cannot substitute the whole run budget for it. Callers that
        # construct Settings directly get the intuitive reading -- a positive
        # value was set, a zero was not -- and load_settings records what the
        # environment/config file actually carried.
        if fireworks_budget_explicit is None:
            fireworks_budget_explicit = self.fireworks_budget_usd > 0.0
        self.fireworks_budget_explicit = bool(fireworks_budget_explicit)
        self.meta_enabled = bool(meta_enabled or use_meta)
        self.meta_budget_usd = float(meta_budget_usd)
        if not (self.openrouter_enabled or self.fireworks_enabled
                or self.meta_enabled):
            raise HarnessError(
                "at least one provider must be enabled: set openrouter_enabled, "
                "fireworks_enabled or meta_enabled (all off leaves no route "
                "for any model)")
        self.use_fireworks = self.fireworks_enabled
        self.fireworks_key = str(fireworks_key or "")
        self.use_meta = self.meta_enabled
        self.meta_key = str(meta_key or "")
        # Direct OpenAI-compatible backends (W0.5 #510): keys only gate pool
        # membership (see direct_backend_pool); there is no enable toggle.
        self.groq_key = str(groq_key or "")
        self.cerebras_key = str(cerebras_key or "")
        self.kilo_key = str(kilo_key or "")
        self.tokenrouter_key = str(tokenrouter_key or "")
        self.nim_key = str(nim_key or "")
        self.zai_key = str(zai_key or "")
        self.cloudflare_key = str(cloudflare_key or "")
        self.cloudflare_account_id = str(cloudflare_account_id or "")
        self.google_key = str(google_key or "")
        # The resolved model preset ("" / "muse" / "stealth"): dispatch
        # paths read it through config.stealth_preset_active, so the gate
        # load_settings enforced is the gate chat() enforces.
        self.model_preset = str(model_preset or "")
        # The laptop-local pool: keyed direct ids cheapest-capable-first,
        # then the :free rungs. Computed by load_settings; the walk consumes
        # it only when use_local_pool opts in, otherwise it stays inert.
        self.use_local_pool = bool(use_local_pool)
        self.local_pool = list(local_pool or [])
        # Per-run reversible model trial override (#197) -- never persisted by update_config.
        self.trial_model = str(trial_model or "")
        self.panel = list(panel)
        self.panel_pool = list(panel_pool)
        self.judge = judge
        # The smartest judge available for the current tier (free or paid).
        self.judge_top = judge_top
        # Convergence specialist defaults to the same model as the judge.
        self.convergence_model = convergence_model or judge
        # Ordered fallback ladder for the specialist: the primary is tried
        # first, then these, strongest first.
        self.specialist_pool = list(specialist_pool or [])
        self.apply_model = apply_model
        self.apply_pool = list(apply_pool)
        # Escalation ladder (ordered cheapest->most capable). Used by the
        # auto-escalation driver for judge-driven rung stepping.
        self.escalation_pool = list(escalation_pool or [])
        # Single escalation_model retained for backward-compat (single-rung mode).
        self.escalation_model = escalation_model
        self.max_cost = max_cost
        self.task_max_cost = task_max_cost
        self.max_tokens = max_tokens
        self.apply_max_tokens = apply_max_tokens
        self.reasoning_effort = reasoning_effort
        self.reasoning_token_budget = reasoning_token_budget
        self.max_panelists = max_panelists
        self.max_rotations = max_rotations
        self.max_orch_rounds = max_orch_rounds
        self.renew_consent = renew_consent
        self.ledger_path = ledger_path
        self.expect_key_label = expect_key_label
        self.default_require_consent = default_require_consent
        self.allow_escalation = allow_escalation
        # #1108: paid members join an automatic pool only when the session
        # explicitly opts in (paid_failover for a free session's combined
        # pools; use_free=False is the fully paid session). A connected key
        # alone never arms paid composition.
        self.paid_failover = bool(paid_failover)
        # #1108: the owner tier is the only path that admits automatic
        # selections above the spend fence's owner line; default off.
        self.owner_tier = bool(owner_tier)
        self.mcp_allow_write = mcp_allow_write
        self.mcp_allow_verify = mcp_allow_verify
        self.mcp_allowed_roots = list(mcp_allowed_roots or [])
        self.mcp_tool_timeout = mcp_tool_timeout
        # Shared secret for the stdio MCP peer. Empty/None = no token check
        # (stdio inherits host authority; documented trust model). When set,
        # every tools/call must present matching params._meta.harness_token.
        self.mcp_auth_token = mcp_auth_token or None
        self.frontier_model = frontier_model
        # Auto-scaling hourglass defaults (CLI plan lane + MCP/GUI
        # plan_and_execute): waist confirmation, parallel stages, worktree
        # isolation, and diff-bound write attestation are ON by default;
        # each is opt-out via its flag (--no-*) or this settings file.
        self.hourglass_confirm = hourglass_confirm
        self.hourglass_isolate = hourglass_isolate
        self.hourglass_parallel = hourglass_parallel
        self.hourglass_require_attestation = hourglass_require_attestation
        # None = resolve_hourglass derives the default (True when the
        # hourglass is active: confirm and/or parallel on).
        self.hourglass_decompose = hourglass_decompose
        self.openrouter_floor_default = openrouter_floor_default
        self.max_price_prompt = max_price_prompt
        self.max_price_completion = max_price_completion
        self.jev_api_key = jev_api_key
        self.jev_disabled = bool(jev_disabled)
        self.jev_primary_mode = bool(jev_primary_mode)
        self.jev_endpoint = jev_endpoint
        self.jev_model = jev_model or "jev-latest"
        self.min_confidence = min_confidence
        self.token_budget_input = token_budget_input
        self.token_budget_output = token_budget_output
        # The stages this run composes. None means "the Hourglass default",
        # i.e. every stage; the composition owner validates any subset.
        self.hourglass_stages = (list(hourglass_stages)
                                 if hourglass_stages else None)
        # Web fetch allowlist posture (ONE owner: harness/web.py). When the
        # allowlist is enabled (default) only the listed hosts may be fetched;
        # an empty host list means "use the built-in DEFAULT_FETCH_HOSTS".
        # When disabled, any PUBLIC https host is fetchable -- but the SSRF
        # guard (public-address validation) still applies, so this never
        # becomes an internal-network probe. Sanitized at use-time by web.py.
        self.fetch_allowlist_enabled = bool(fetch_allowlist_enabled)
        self.fetch_allowlist_hosts = list(fetch_allowlist_hosts or [])

    def to_dict(self):
        return {k: getattr(self, k) for k in (
            "use_free", "trial_model",
            "panel", "panel_pool", "judge", "judge_top", "convergence_model",
            "specialist_pool",
            "apply_model", "apply_pool", "escalation_pool", "escalation_model", "max_cost",
            "task_max_cost", "max_tokens", "apply_max_tokens",
            "reasoning_effort", "reasoning_token_budget", "max_panelists",
            "max_rotations", "max_orch_rounds",
            "renew_consent", "ledger_path", "expect_key_label",
            "default_require_consent", "allow_escalation", "paid_failover",
            "owner_tier", "mcp_allow_write",
            "mcp_allow_verify", "mcp_allowed_roots", "mcp_tool_timeout",
            "mcp_auth_token", "frontier_model", "hourglass_confirm",
            "hourglass_isolate", "hourglass_parallel",
            "hourglass_require_attestation", "hourglass_decompose",
            "openrouter_floor_default",
            "max_price_prompt", "max_price_completion", "jev_api_key", "jev_disabled",
            "jev_primary_mode",
            "jev_endpoint", "jev_model", "min_confidence",
            "token_budget_input", "token_budget_output",
            "hourglass_stages", "openrouter_enabled", "fireworks_enabled",
            "fireworks_budget_usd", "meta_enabled", "meta_budget_usd",
            "fetch_allowlist_enabled",
            "fetch_allowlist_hosts")}


# JEV-P4 freeze: the two settings an operator pins after first calibration,
# and the only keys beyond the original runtime set whose writes the freeze
# face is allowed to make. They are declared here, next to ``_ENV_NAMES``,
# so the write allow-list and the freeze face cannot drift apart.
JEV_FREEZE_KEYS = ("jev_model", "min_confidence")


# #830: GUI classification of every settings key. The three sets below must
# partition ``_ENV_NAMES`` exactly -- a key added to the map without a
# classification here fails the census test
# (tests/test_gui_settings_census_830.py). ``update_config`` enforces
# ``GUI_WRITABLE_SETTINGS`` as its allow-list, so the map and the
# enforcement cannot drift apart: widening GUI write access is exactly
# moving a key into the writable set, key class by key class.
GUI_WRITABLE_SETTINGS = frozenset({
    "use_free", "allow_escalation", "max_cost", "task_max_cost",
    "hourglass_stages", "token_budget_input", "token_budget_output",
    "openrouter_enabled", "fireworks_enabled", "fireworks_budget_usd",
    "meta_enabled", "meta_budget_usd",
    "fetch_allowlist_enabled", "fetch_allowlist_hosts",
    # #830 slice 2 (numeric class): every key here is range-validated
    # fail-closed by the loader's ``_num`` (int-cast + finite bounds), so
    # the update_config validate-before-write round trip refuses garbage
    # with no new validation code. Unbounded floats (max_price_*) and
    # switches stay read-only until their classes land.
    "max_tokens", "apply_max_tokens", "reasoning_token_budget",
    "max_panelists", "max_rotations", "max_orch_rounds",
    "mcp_tool_timeout",
    *JEV_FREEZE_KEYS,
})
# Secrets: presence-only in the GUI read (``_settings_view`` nulls the
# value and sets a ``<key>_present`` flag, or never exposes the key at
# all), never echoed, never writable from the GUI.
GUI_SECRET_SETTINGS = frozenset({
    "jev_api_key", "mcp_auth_token", "expect_key_label",
    "fireworks_key", "meta_key", "groq_key", "cerebras_key", "kilo_key",
    "tokenrouter_key", "nim_key", "zai_key", "cloudflare_key",
    "google_key",
})
# Read-only in the GUI pending the #830 slices: model routing and pools,
# token/price floors, consent defaults, MCP posture, Hourglass switches,
# and paths/endpoints. Visible via GET /api/settings; POST refuses them
# with "not runtime-updatable" until their class is deliberately widened.
GUI_READ_ONLY_SETTINGS = frozenset({
    "use_fireworks", "use_meta", "model_preset", "trial_model",
    "panel", "panel_pool", "judge", "judge_top", "convergence_model",
    "specialist_pool", "apply_model", "apply_pool", "escalation_pool",
    "escalation_model", "reasoning_effort", "renew_consent",
    "ledger_path",
    "default_require_consent", "jev_primary_mode", "mcp_allow_write",
    "mcp_allow_verify", "mcp_allowed_roots",
    "frontier_model", "hourglass_confirm", "hourglass_isolate",
    "hourglass_parallel", "hourglass_require_attestation",
    "hourglass_decompose", "openrouter_floor_default",
    "max_price_prompt", "max_price_completion", "jev_endpoint",
    "use_local_pool", "paid_failover", "owner_tier", "cloudflare_account_id",
})

# A pinned model id is data, never free text. Anything with whitespace, a
# control character, or JSON-ish punctuation is rejected rather than being
# coerced to a string and written into the operator's config file.
_JEV_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


def validate_jev_model_id(value):
    """Return ``value`` if it can be a model id, else raise HarnessError."""
    if not isinstance(value, str) or not _JEV_MODEL_ID_RE.match(value):
        raise HarnessError(
            "jev_model must be a model id (letters, digits and . _ : / @ + -, "
            "starting alphanumeric, max 128 chars)")
    return value


def update_config(values):
    """Persist runtime-updatable settings into config.json (the ONE owner of
    config I/O). Each value is validated by a full ``load_settings`` round
    trip BEFORE any write: a hostile or out-of-range value raises and nothing
    is written (fail closed). Reads honor the same precedence the loader
    does -- an env-pinned variable always wins over config.json -- so the
    returned settings are exactly what the next ``load_settings()`` yields.
    The write is atomic (temp file + os.replace) and preserves every key the
    file already carried.
    """
    unknown = set(values) - set(_ENV_NAMES)
    if unknown:
        raise HarnessError(
            "unknown setting(s): " + ", ".join(sorted(unknown)))
    allowed = set(GUI_WRITABLE_SETTINGS)
    disallowed = set(values) - allowed
    if disallowed:
        raise HarnessError(
            "setting(s) not runtime-updatable: " + ", ".join(sorted(disallowed)))
    if "jev_model" in values:
        validate_jev_model_id(values["jev_model"])
    if "hourglass_stages" in values:
        raw_stages = values["hourglass_stages"]
        if isinstance(raw_stages, str):
            stage_list = [s.strip() for s in raw_stages.split(",") if s.strip()]
        elif isinstance(raw_stages, (list, tuple)):
            stage_list = list(raw_stages)
        else:
            raise HarnessError(
                "hourglass_stages must be a list or comma-separated string")
        from .waist import resolve_stages
        resolve_stages(stage_list)

    cfg_path = os.path.join(CONFIG_DIR, "config.json")
    cfg = {}
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    cfg.update(values)

    # Validate the merged config through the real loader before committing:
    # out-of-range numbers or malformed booleans raise here and nothing is
    # written (fail closed). The returned settings carry the same values the
    # next load_settings() will read, modulo env precedence noted above.
    updated = load_settings(overrides=dict(cfg))

    os.makedirs(CONFIG_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".config-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, cfg_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return updated


def _enforce_meta_allowlist(settings):
    """Structural Muse-only pin for the Meta lane (#377/#378).

    With use_meta on, every resolved model surface must name a routable
    Muse model. A stray non-Muse id -- a pool override, a trial model, a
    frontier pin -- fails closed here, at load, instead of silently routing
    to another provider mid-run. Pinning is therefore a property of the
    loaded Settings, not of how carefully the pools were written.
    """
    from .meta import resolve_offer  # local: meta.py holds no config import
    surfaces = {
        "panel": settings.panel,
        "panel_pool": settings.panel_pool,
        "judge": [settings.judge],
        "judge_top": [settings.judge_top],
        "convergence_model": [settings.convergence_model],
        "specialist_pool": settings.specialist_pool,
        "apply_model": [settings.apply_model],
        "apply_pool": settings.apply_pool,
        "escalation_pool": settings.escalation_pool,
        "escalation_model": [settings.escalation_model],
        "frontier_model": [settings.frontier_model],
        "trial_model": [settings.trial_model],
    }
    for surface, models in surfaces.items():
        for model in models:
            if not model:
                continue
            if not is_meta_model_id(model):
                raise HarnessError(
                    f"the Muse-only preset pins every surface to Muse "
                    f"models, but {surface} names '{model}'; refusing to load")
            resolve_offer(model)  # raises for an unroutable Muse id


def _enforce_stealth_allowlist(settings):
    """Fail the load when any resolved surface names a non-qualifying model.

    The stealth-preset mirror of _enforce_meta_allowlist: with the preset
    on, every resolved model surface must name a model that passes BOTH
    gates (stealth/alpha identity AND a committed $0 price, see
    stealth_qualifies). A stray non-qualifying id -- a pool override, a
    trial model, a frontier pin -- fails closed here, at load, instead of
    reaching a provider mid-run.
    """
    surfaces = {
        "panel": settings.panel,
        "panel_pool": settings.panel_pool,
        "judge": [settings.judge],
        "judge_top": [settings.judge_top],
        "convergence_model": [settings.convergence_model],
        "specialist_pool": settings.specialist_pool,
        "apply_model": [settings.apply_model],
        "apply_pool": settings.apply_pool,
        "escalation_pool": settings.escalation_pool,
        "escalation_model": [settings.escalation_model],
        "frontier_model": [settings.frontier_model],
        "trial_model": [settings.trial_model],
        "local_pool": settings.local_pool,
    }
    for surface, models in surfaces.items():
        for model in models:
            if not model:
                continue
            if not stealth_qualifies(model):
                raise HarnessError(
                    f"the stealth preset (stealth/alpha models, $0 routes "
                    f"only) pins every surface, but {surface} names "
                    f"'{model}'; refusing to load")


def _enforce_free_allowlist(settings):
    """Fail the load when any resolved surface names a non-$0 model.

    The free-preset mirror of _enforce_stealth_allowlist: with the preset
    on, every resolved model surface must name a model with a committed
    $0/$0 price (see free_qualifies). A stray paid id -- a pool override,
    a trial model, a frontier pin -- fails closed here, at load.
    """
    surfaces = {
        "panel": settings.panel,
        "panel_pool": settings.panel_pool,
        "judge": [settings.judge],
        "judge_top": [settings.judge_top],
        "convergence_model": [settings.convergence_model],
        "specialist_pool": settings.specialist_pool,
        "apply_model": [settings.apply_model],
        "apply_pool": settings.apply_pool,
        "escalation_pool": settings.escalation_pool,
        "escalation_model": [settings.escalation_model],
        "frontier_model": [settings.frontier_model],
        "trial_model": [settings.trial_model],
        "local_pool": settings.local_pool,
    }
    for surface, models in surfaces.items():
        for model in models:
            if not model:
                continue
            if not free_qualifies(model):
                raise HarnessError(
                    f"the free preset ($0 routes only) pins every "
                    f"surface, but {surface} names '{model}'; refusing "
                    f"to load")


def load_settings(overrides=None):
    cfg = {}
    cfg_path = os.path.join(CONFIG_DIR, "config.json")
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    unknown = set(cfg) - set(_ENV_NAMES)
    if unknown:
        eprint("[warn] unknown config keys ignored: " + ", ".join(sorted(unknown))
               + f" (valid keys are in {cfg_path})")

    def get(key, default):
        if overrides and key in overrides:
            return overrides[key]
        env = os.environ.get(_ENV_NAMES[key])
        if env is not None:
            return env
        return cfg.get(key, default)

    use_free = _as_bool(get("use_free", True))
    use_fireworks = _as_bool(get("use_fireworks", False))
    fireworks_key = str(get("fireworks_key", "") or "").strip() or resolve_fireworks_key()
    trial_model = str(get("trial_model", "") or "").strip()
    if use_fireworks and not fireworks_key:
        raise HarnessError(
            "HARNESS_USE_FIREWORKS=true requires a Fireworks API key "
            f"(set ${FIREWORKS_KEY_ENV} or write {FIREWORKS_KEY_FILE}).")
    # The Muse-only preset (#378): model_preset="muse" is the named,
    # one-switch form of use_meta. The stealth preset
    # (model_preset="stealth") is the second named switch: stealth/alpha
    # models only, $0 routes only, paid escalation off. An unknown preset
    # fails closed rather than silently loading the default pools under a
    # name nothing honors.
    model_preset = str(get("model_preset", "") or "").strip().lower()
    if model_preset not in ("", "muse", STEALTH_MODEL_PRESET,
                            FREE_MODEL_PRESET):
        raise HarnessError(
            f"unknown model_preset '{model_preset}' (only 'muse', "
            f"'stealth' and 'free' are defined)")
    use_meta = _as_bool(get("use_meta", False)) or model_preset == "muse"
    use_stealth = model_preset == STEALTH_MODEL_PRESET
    use_free_opt = model_preset == FREE_MODEL_PRESET
    # _LOADED_MODEL_PRESET is recorded at the END of this function, once
    # every validation below has passed: recording it here would let a
    # refused load poison later settings-less dispatches with a preset
    # that never validated. The recording itself goes through
    # _record_loaded_model_preset (locked, F-892-30).
    meta_key = str(get("meta_key", "") or "").strip() or resolve_meta_key()
    # Direct-backend keys (W0.5 #510) resolve the same way but never raise:
    # a missing key only excludes that backend's ids from the laptop-local
    # pool (key-gated, presence-only). No network is touched here.
    groq_key = str(get("groq_key", "") or "").strip() or resolve_groq_key()
    cerebras_key = (str(get("cerebras_key", "") or "").strip()
                    or resolve_cerebras_key())
    kilo_key = str(get("kilo_key", "") or "").strip() or resolve_kilo_key()
    tokenrouter_key = (str(get("tokenrouter_key", "") or "").strip()
                       or resolve_tokenrouter_key())
    nim_key = (str(get("nim_key", "") or "").strip()
               or resolve_nim_key())
    zai_key = (str(get("zai_key", "") or "").strip()
               or resolve_zai_key())
    cloudflare_key = (str(get("cloudflare_key", "") or "").strip()
                      or resolve_cloudflare_key())
    cloudflare_account_id = (
        str(get("cloudflare_account_id", "") or "").strip()
        or resolve_cloudflare_account_id())
    google_key = (str(get("google_key", "") or "").strip()
                  or resolve_google_key())
    # Explicit opt-in for the laptop-local pool (W0.5 wiring): composing the
    # pool never changes dispatch by itself, following the use_meta /
    # use_fireworks / use_free flag pattern.
    use_local_pool = _as_bool(get("use_local_pool", False))
    if use_meta and not meta_key:
        raise HarnessError(
            "HARNESS_USE_META=true requires a Meta API key "
            f"(set ${META_KEY_ENV} or write {META_KEY_FILE}).")
    # #1108: escalation and paid pool composition are opt-in, never armed
    # by a connected key alone. allow_escalation defaults OFF; a session
    # opts in explicitly (config/env/overrides). paid_failover is the same
    # opt-in for pool composition in a free session: only with it set does
    # a connected paid key extend the free pools with the paid ladders.
    paid_failover = _as_bool(get("paid_failover", False))
    paid_key = (
        (overrides or {}).get("openrouter_api_key")
        or (overrides or {}).get("api_key")
        or resolve_api_key()
    )
    if use_meta:
        default_panel = list(DEFAULT_META_PANEL_POOL)
        default_judge = DEFAULT_META_JUDGE_MODEL
        default_judge_top = DEFAULT_META_JUDGE_MODEL
        default_apply_pool = list(DEFAULT_META_APPLY_POOL)
        default_specialist_pool = list(DEFAULT_META_APPLY_POOL[:1])
        default_escalation_pool = list(DEFAULT_META_ESCALATION_POOL)
    elif use_stealth:
        # Stealth preset defaults: every default surface is the committed
        # qualifying set (today only kilo/stealth/glyph-cluster). No paid
        # saturation is added under this preset, whatever keys exist, and
        # _enforce_stealth_allowlist below fails the load if any override
        # names a non-qualifying model.
        # The qualifying set is computed, not frozen: the Kilo pool ids
        # passing stealth_qualifies, UNION the OpenRouter ids the committed
        # catalog snapshot prices at exactly $0/$0 with a stealth identity
        # (local eval change: the shipped composition named only the Kilo
        # pool, so a qualifying OpenRouter drop could dispatch when named
        # explicitly yet never entered a ladder). Kilo stays composed in.
        stealth_pool = stealth_qualifying_pool()
        default_panel = list(stealth_pool)
        default_judge = stealth_pool[0]
        default_judge_top = stealth_pool[0]
        default_apply_pool = list(stealth_pool)
        default_specialist_pool = list(stealth_pool)
        default_escalation_pool = list(stealth_pool)
    elif use_free_opt:
        # Free-optimization preset defaults: every surface is the shipped
        # free ladder (FREE_OPTIMIZED_POOL) -- Tier 1 stealth first, then
        # keyless Tier 2, then keyed Tier 2. The judge keeps the shipped
        # FREE_JUDGE (the JSON-reliability pick, itself a ladder rung).
        # No paid saturation is added, whatever keys exist, and
        # _enforce_free_allowlist below fails the load on any override
        # naming a model without a committed $0 price.
        _free_ladder = free_ladder(tokenrouter_key, nim_key, zai_key,
                                   cloudflare_key,
                                   cloudflare_account_id, google_key)
        default_panel = list(_free_ladder)
        default_judge = FREE_JUDGE
        default_judge_top = FREE_JUDGE
        default_apply_pool = list(_free_ladder)
        default_specialist_pool = list(_free_ladder[:3])
        default_escalation_pool = list(_free_ladder)
    elif use_fireworks:
        default_panel = list(DEFAULT_FIREWORKS_PANEL_POOL)
        default_judge = DEFAULT_FIREWORKS_JUDGE_MODEL
        default_judge_top = DEFAULT_FIREWORKS_JUDGE_MODEL
        default_apply_pool = list(DEFAULT_FIREWORKS_APPLY_POOL)
        default_specialist_pool = list(DEFAULT_FIREWORKS_APPLY_POOL[:1])
        default_escalation_pool = list(DEFAULT_FIREWORKS_APPLY_POOL)
    elif use_free:
        default_panel = list(FREE_PANEL_POOL)
        default_judge = FREE_JUDGE
        default_judge_top = FREE_JUDGE
        default_apply_pool = list(FREE_APPLY_POOL)
        default_specialist_pool = list(SPECIALIST_POOL_FREE)
        default_escalation_pool = list(ESCALATION_POOL_FREE)
        # Saturation ladder: free rungs only, unless the session explicitly
        # opted into paid failover (paid_failover) -- #1108: a connected
        # paid key by itself no longer appends the paid panel/apply/
        # specialist/escalation pools to a free session's automatic pools.
        if paid_key and paid_failover:
            default_escalation_pool = (ESCALATION_POOL_FREE
                                       + ESCALATION_POOL_PAID)
            default_apply_pool = list(FREE_APPLY_POOL) + list(DEFAULT_APPLY_POOL_PAID)
            default_panel = list(FREE_PANEL_POOL) + list(DEFAULT_PANEL_PAID)
            default_specialist_pool = list(SPECIALIST_POOL_FREE) + list(SPECIALIST_POOL_PAID)
    else:
        default_panel = DEFAULT_PANEL_PAID
        default_judge = DEFAULT_JUDGE_PAID
        default_judge_top = DEFAULT_JUDGE_PAID_TOP
        default_apply_pool = list(DEFAULT_APPLY_POOL_PAID)
        default_specialist_pool = SPECIALIST_POOL_PAID
        default_escalation_pool = ESCALATION_POOL_PAID

    panel = _split_list(get("panel", ",".join(default_panel))) or default_panel
    panel_pool = _split_list(get("panel_pool", ",".join(panel))) or panel
    apply_model = str(get("apply_model", default_apply_pool[0]))
    apply_pool = _split_list(get("apply_pool", ",".join(
        _dedup([apply_model] + default_apply_pool)))) or [apply_model]
    if trial_model:
        apply_model = trial_model
        apply_pool = _dedup([trial_model] + apply_pool)
    judge_top = str(get("judge_top", default_judge_top))
    escalation_pool = _split_list(get("escalation_pool", ",".join(default_escalation_pool))) or default_escalation_pool

    # -- numeric range validation (fail closed on nonsense) ------------------
    # Cost ceilings are HARD: HARD_MAX_COST / HARD_TASK_MAX_COST are absolute
    # per-call / per-task ceilings that no configuration (config.json, env, or
    # CLI override) can raise past. A hostile or misconfigured value must be
    # refused before any network call, not silently applied.
    def _num(key, cast, lo, hi, default):
        raw = get(key, default)
        try:
            value = cast(raw)
        except (TypeError, ValueError, OverflowError):
            raise HarnessError(key + " must be a valid number") from None
        value = finite_number(value, key, lo, hi)
        # finite_number always returns float: integer settings (panelists,
        # tokens, rotations) must go back to int, or range()/max_workers
        # crash the live lanes the hermetic suite never exercises.
        return int(value) if cast is int else value

    max_cost = _num("max_cost", float, 0, HARD_MAX_COST, DEFAULT_MAX_COST)
    task_max_cost = _num("task_max_cost", float, 0, HARD_TASK_MAX_COST, DEFAULT_TASK_MAX_COST)
    if use_stealth or use_free_opt:
        # Gate 2 (zero spend): under the stealth and free presets the
        # model-spend ceilings are zero whatever the config says -- a
        # nonzero ceiling in config is overridden, not honored, and there
        # is no in-code path that raises them again (see
        # assert_stealth_gate / assert_free_gate).
        max_cost = 0.0
        task_max_cost = 0.0
    max_tokens = _num("max_tokens", int, 64, 200000, DEFAULT_MAX_TOKENS)
    apply_max_tokens = _num("apply_max_tokens", int, 64, 200000, DEFAULT_APPLY_MAX_TOKENS)
    reasoning_token_budget = _num("reasoning_token_budget", float, 0.05, 1, 0.4)
    max_panelists = _num("max_panelists", int, 1, 10, 3)
    max_rotations = _num("max_rotations", int, 0, 20, 3)
    max_orch_rounds = _num("max_orch_rounds", int, 1, 20, 3)
    # Per-tool deadline for the MCP server: cooperative (trips cancel_check,
    # same path as notifications/cancelled), so an uncancelled-but-overdue
    # run still stops at the next poll point instead of holding a lane.
    mcp_tool_timeout = _num("mcp_tool_timeout", int, 60, 7200, 1800)
    token_budget_input = _num("token_budget_input", int, 1024,
                              HARD_TOKEN_BUDGET_INPUT,
                              DEFAULT_TOKEN_BUDGET_INPUT)
    token_budget_output = _num("token_budget_output", int, 256,
                               HARD_TOKEN_BUDGET_OUTPUT,
                               DEFAULT_TOKEN_BUDGET_OUTPUT)

    # Settings contract (#347): an omitted key override keeps normal
    # configured/ambient resolution; an explicitly supplied None clears the
    # key for this Settings instance; jev_disabled=True always yields no key
    # and no native dispatch. Explicit False permits resolution unless the
    # key was cleared. An explicit override outranks the environment switch.
    if overrides and "jev_disabled" in overrides:
        jev_disabled = _as_bool(overrides["jev_disabled"])
    else:
        jev_disabled = os.environ.get("HARNESS_JEV_DISABLE") == "1"
    if jev_disabled:
        jev_api_key = None
    elif overrides and "jev_api_key" in overrides:
        jev_api_key = overrides["jev_api_key"]
    else:
        jev_api_key = get("jev_api_key", None) or resolve_jev_key()

    # The laptop-local pool assembles alongside (never inside) the existing
    # use_free/paid saturation above: existing pools keep their order and
    # membership semantics exactly. The walk consumes this composition only
    # when use_local_pool opts in; otherwise the panel_pool ladder is used.
    if use_stealth:
        # Under the stealth preset the local pool is the qualifying set
        # only: the Kilo pool UNION the qualifying OpenRouter set from the
        # surfaces above -- no other backend's ids and no :free rungs are
        # composed in, whatever keys happen to be installed.
        local_pool = list(stealth_pool)
    elif use_free_opt:
        # Under the free preset the local pool is exactly the shipped
        # ladder: no paid direct ids (Groq/Cerebras committed offers are
        # nonzero) and no off-ladder rungs are composed in.
        local_pool = free_ladder(tokenrouter_key, nim_key, zai_key,
                                 cloudflare_key, cloudflare_account_id,
                                 google_key)
    else:
        local_pool = laptop_local_pool(
            groq_key=groq_key or None, cerebras_key=cerebras_key or None,
            fireworks_key=fireworks_key or None, meta_key=meta_key or None,
            kilo_key=kilo_key or None,
            tokenrouter_key=tokenrouter_key or None,
            nim_key=nim_key or None, zai_key=zai_key or None,
            cloudflare_key=cloudflare_key or None,
            cloudflare_account_id=cloudflare_account_id or None,
            google_key=google_key or None)

    specialist_pool = _split_list(get(
        "specialist_pool", ",".join(default_specialist_pool))) \
        or default_specialist_pool

    # Chat-seat direct admission (#1142): the seat pools above are
    # composed from the OpenRouter catalog only, so a direct backend
    # whose key the operator configured in this home (Groq, NIM,
    # Google AI, Z.ai, Cloudflare, Cerebras, TokenRouter, Kilo) could
    # never serve a chat seat -- settings.local_pool reached the seats
    # only through availability.failover_models, which yields direct
    # ids solely when every primary is already ledger-excluded (a
    # total-exhaustion corner ordinary rotation never reaches). Admit
    # the key-gated direct ids here, at pool construction, through the
    # existing direct_backend_pool machinery, merged cheapest-capable
    # across backends (admit_direct_backends). Discipline:
    #   * the stealth and free presets own their loads outright --
    #     skipped, exactly as their local_pool composition is separate;
    #   * the muse preset (use_meta) pins every surface to the Meta
    #     allowlist -- admission does not run under it at all, or the
    #     admitted non-Meta ids make _enforce_meta_allowlist refuse
    #     the load (#1143 Codex P1);
    #   * a plain free session admits only committed-$0 direct ids
    #     unless paid_failover opted into paid composition -- the
    #     #1108 rule, applied to direct ids exactly as it already
    #     applies to the OpenRouter paid pools;
    #   * Kilo joins only when a real kilo key is configured: the
    #     bare no-key sentinel admits its one id (a stealth model) to
    #     the laptop-local pool, but the general seat pools are not
    #     the stealth lane;
    #   * an id with no committed offer never enters --
    #     direct_backend_pool already excludes it (GD-1's
    #     refuse-by-name at composition), so every admitted id meters
    #     at its committed price under its provider prefix.
    if not use_stealth and not use_free_opt and not use_meta:
        _direct_ids = direct_backend_pool(
            groq_key=groq_key or None, cerebras_key=cerebras_key or None,
            kilo_key=(kilo_key if kilo_key
                      and kilo_key != KILO_NO_KEY_SENTINEL else ""),
            tokenrouter_key=tokenrouter_key or None,
            nim_key=nim_key or None, zai_key=zai_key or None,
            cloudflare_key=cloudflare_key or None,
            cloudflare_account_id=cloudflare_account_id or None,
            google_key=google_key or None)
        if use_free and not paid_failover:
            _direct_ids = [
                mid for mid in _direct_ids
                if _free_committed_price(mid) == (0.0, 0.0)]
        if _direct_ids:
            panel = admit_direct_backends(panel, _direct_ids)
            panel_pool = admit_direct_backends(panel_pool, _direct_ids)
            apply_pool = admit_direct_backends(apply_pool, _direct_ids)
            escalation_pool = admit_direct_backends(
                escalation_pool, _direct_ids)
            specialist_pool = admit_direct_backends(
                specialist_pool, _direct_ids)

    settings = Settings(
        use_free=use_free,
        use_fireworks=use_fireworks,
        fireworks_key=fireworks_key or "",
        use_meta=use_meta,
        meta_key=meta_key or "",
        groq_key=groq_key or "",
        cerebras_key=cerebras_key or "",
        kilo_key=kilo_key or "",
        tokenrouter_key=tokenrouter_key or "",
        nim_key=nim_key or "",
        zai_key=zai_key or "",
        cloudflare_key=cloudflare_key or "",
        cloudflare_account_id=cloudflare_account_id or "",
        google_key=google_key or "",
        model_preset=model_preset,
        local_pool=local_pool,
        use_local_pool=use_local_pool,
        trial_model=trial_model,
        panel=panel,
        panel_pool=panel_pool,
        judge=str(get("judge", default_judge)),
        judge_top=judge_top,
        convergence_model=get("convergence_model", None),
        specialist_pool=specialist_pool,
        apply_model=apply_model,
        apply_pool=apply_pool,
        escalation_pool=escalation_pool,
        escalation_model=get("escalation_model", None),
        max_cost=max_cost,
        task_max_cost=task_max_cost,
        max_tokens=max_tokens,
        apply_max_tokens=apply_max_tokens,
        token_budget_input=int(token_budget_input),
        token_budget_output=int(token_budget_output),
        reasoning_effort=str(get("reasoning_effort", "auto")),
        reasoning_token_budget=reasoning_token_budget,
        max_panelists=max_panelists,
        max_rotations=max_rotations,
        max_orch_rounds=max_orch_rounds,
        renew_consent=_as_bool(get("renew_consent", True)),
        ledger_path=str(get("ledger_path", os.path.join(CONFIG_DIR, "ledger.jsonl"))),
        expect_key_label=get("expect_key_label", os.environ.get("FUSIONLITE_EXPECT_KEY_LABEL")),
        default_require_consent=_as_bool(get("default_require_consent", True)),
        allow_escalation=_as_bool(get("allow_escalation", False)),
        paid_failover=paid_failover,
        owner_tier=_as_bool(get("owner_tier", False)),
        mcp_allow_write=_as_bool(get("mcp_allow_write", False)),
        mcp_allow_verify=_as_bool(get("mcp_allow_verify", False)),
        mcp_allowed_roots=_split_list(get("mcp_allowed_roots", "")),
        hourglass_stages=(_split_list(get(
            "hourglass_stages", ",".join(DEFAULT_HOURGLASS_STAGES)))
            or None),
        mcp_tool_timeout=int(mcp_tool_timeout),
        mcp_auth_token=get("mcp_auth_token", None) or None,
        frontier_model=get("frontier_model", None),
        hourglass_confirm=_as_bool(get("hourglass_confirm", True)),
        hourglass_isolate=_as_bool(get("hourglass_isolate", True)),
        hourglass_parallel=_as_bool(get("hourglass_parallel", True)),
        hourglass_require_attestation=_as_bool(
            get("hourglass_require_attestation", True)),
        hourglass_decompose=(None if get("hourglass_decompose", None) is None
                             else _as_bool(get("hourglass_decompose", None))),
        openrouter_floor_default=_as_bool(get("openrouter_floor_default", True)),
        max_price_prompt=_opt_float(get("max_price_prompt", None)),
        max_price_completion=_opt_float(get("max_price_completion", None)),
        jev_disabled=jev_disabled,
        jev_primary_mode=_as_bool(get("jev_primary_mode", False)),
        jev_api_key=jev_api_key,
        jev_endpoint=str(get("jev_endpoint", "https://api.typesafe.ai/v1/systemone")),
        jev_model=str(get("jev_model", "jev-latest")),
        min_confidence=_num("min_confidence", float, 0.0, 1.0, 0.70),
        openrouter_enabled=_as_bool(get("openrouter_enabled", True)),
        fireworks_enabled=_as_bool(get("fireworks_enabled", use_fireworks)),
        fireworks_budget_usd=_num("fireworks_budget_usd", float, 0.0, 1_000_000.0, 0.0),
        meta_enabled=_as_bool(get("meta_enabled", use_meta)),
        meta_budget_usd=_num("meta_budget_usd", float, 0.0, 1_000_000.0, 0.0),
        fetch_allowlist_enabled=_as_bool(get("fetch_allowlist_enabled", True)),
        fetch_allowlist_hosts=_split_list(get("fetch_allowlist_hosts", "")),
        # #683 finding 7: "present and zero" is not "unset". The flag is
        # recorded from the sources themselves, not from the resolved value,
        # so an explicit HARNESS_FIREWORKS_BUDGET_USD=0 survives as a
        # prohibition instead of being read as the default.
        fireworks_budget_explicit=bool(
            (overrides and "fireworks_budget_usd" in overrides)
            or os.environ.get(_ENV_NAMES["fireworks_budget_usd"]) is not None
            or "fireworks_budget_usd" in cfg),
    )
    if settings.use_meta:
        _enforce_meta_allowlist(settings)
    if use_stealth:
        _enforce_stealth_allowlist(settings)
    if use_free_opt:
        _enforce_free_allowlist(settings)
    # The load has fully validated; only now does the resolved preset
    # become the recorded one settings-less dispatches consult.
    _record_loaded_model_preset(model_preset)
    return settings


def load_vision_preflight_settings(*, max_cost_override=None):
    """Load only the fields required by HV-0's no-dispatch preflight.

    This path does not resolve, inspect, or use provider credentials. The
    normal settings loader remains for commands that may dispatch work.
    """
    cfg_path = os.path.join(CONFIG_DIR, "config.json")
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, json.JSONDecodeError):
            raise HarnessError(
                "could not read no-key vision preflight settings") from None
        if not isinstance(cfg, dict):
            raise HarnessError("config.json must contain a JSON object")

    model = os.environ.get("HARNESS_JEV_MODEL", cfg.get("jev_model", "jev-latest"))
    model = str(model or "jev-latest").strip() or "jev-latest"
    raw_limit = os.environ.get(
        "HARNESS_MAX_COST", cfg.get("max_cost", DEFAULT_MAX_COST))
    max_cost = finite_number(raw_limit, "max_cost", 0.0, HARD_MAX_COST)
    if max_cost_override is not None:
        max_cost = finite_number(
            max_cost_override, "max_cost", 0.0, HARD_MAX_COST)
    return SimpleNamespace(jev_model=model, max_cost=max_cost)


def freeze_jev_settings(settings, *, jev_model=None, min_confidence=None,
                        persist=False):
    """JEV-P4 model pin + threshold freeze path.

    Operators freeze after calibration by writing the observed model id and
    the chosen ``min_confidence`` into settings (config.json / env). This
    helper applies one freeze snapshot onto an existing Settings object and
    returns the frozen fields for ledger/docs evidence. It never invents a
    model: omit ``jev_model`` to keep the current pin; omit
    ``min_confidence`` to keep the current threshold.

    ``persist=True`` additionally writes the named keys through
    ``update_config`` -- the ONE config-I/O owner -- so the freeze survives
    the process. Two rules make a persisted freeze honest:

    * an env-pinned key wins over config.json, so persisting a freeze the
      environment overrides would produce a file that *looks* frozen and is
      not; the write is refused before it happens, not after;
    * the returned ``effective`` block is read back with ``load_settings()``,
      so evidence reports what the next run will actually use rather than
      what this call hoped it wrote.

    The returned mapping is the same shape on both paths -- ``persisted``
    says which one ran and ``freeze_keys`` names what was (or would be)
    written -- so a preview and a write are never confusable evidence.
    """
    pending = {}
    if jev_model is not None:
        pending["jev_model"] = validate_jev_model_id(str(jev_model))
    if min_confidence is not None:
        pending["min_confidence"] = finite_number(
            min_confidence, "min_confidence", 0.0, 1.0)

    frozen = {
        "jev_model": settings.jev_model,
        "min_confidence": settings.min_confidence,
        "freeze_keys": sorted(pending),
        "persisted": False,
    }
    for key, value in pending.items():
        setattr(settings, key, value)
        frozen[key] = value
    frozen["jev_model_is_pinned"] = settings.jev_model not in (None, "", "jev-latest")

    if not persist:
        return frozen

    if not pending:
        raise HarnessError(
            "a persisted freeze must name jev_model and/or min_confidence; "
            "nothing to write")
    overridden = sorted(k for k in pending
                        if os.environ.get(_ENV_NAMES[k]) is not None)
    if overridden:
        raise HarnessError(
            "refusing to persist a freeze the environment overrides: "
            + ", ".join(f"{k} via {_ENV_NAMES[k]}" for k in overridden)
            + "; unset it and re-run so the pin is the one that takes effect")

    update_config(dict(pending))
    effective = load_settings()
    frozen["persisted"] = True
    frozen["config_path"] = os.path.join(CONFIG_DIR, "config.json")
    frozen["effective"] = {k: getattr(effective, k) for k in pending}
    return frozen


def resolve_hourglass(settings, opts=None):
    """The effective hourglass switches -- ONE owner of this mapping.

    An explicit per-request flag wins (tri-state: ``None`` means "no
    opinion"), otherwise the settings-file default (the auto-scaling
    hourglass is on by default). Interfaces (CLI/MCP) pass their parsed
    ``opts``; a lane with no per-request knobs -- the agent's edit lane --
    passes ``opts=None`` and inherits exactly what the same settings file
    resolves to for the CLI and MCP lanes, so no lane re-derives the
    switches or silently diverges from them.
    """
    def resolve(flag, key, default=True):
        value = getattr(opts, flag, None) if opts is not None else None
        return getattr(settings, key, default) if value is None else value

    confirm = resolve("confirm", "hourglass_confirm")
    parallel = resolve("parallel", "hourglass_parallel")
    isolate = resolve("isolate", "hourglass_isolate")
    require_diff_authorization = resolve(
        "require_diff_authorization", "hourglass_require_attestation")

    # HG-decompose-default: LLM decomposition rides the hourglass. An explicit
    # flag/settings value wins; otherwise it defaults True whenever the
    # hourglass is active (confirm and/or parallel on) so CLI/MCP/agent share
    # one mapping instead of each hardcoding decompose_llm=False.
    decompose_value = None
    if opts is not None:
        decompose_value = getattr(opts, "decompose", None)
        if decompose_value is None:
            decompose_value = getattr(opts, "decompose_llm", None)
    if decompose_value is None:
        settings_default = getattr(settings, "hourglass_decompose", None)
        if settings_default is not None:
            decompose_value = bool(settings_default)
        else:
            decompose_value = bool(confirm or parallel)

    return {
        "confirm": confirm,
        "parallel": parallel,
        "isolate": isolate,
        "require_diff_authorization": require_diff_authorization,
        "decompose": bool(decompose_value),
    }


def apply_pool_rotation(proposed_pool):
    """Persist a bounded apply_pool rotation proposal via update_config."""
    return update_config({"apply_pool": list(proposed_pool)})

