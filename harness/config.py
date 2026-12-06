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
from dataclasses import dataclass
from types import SimpleNamespace

from .errors import HarnessError
from . import osal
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
GROQ_PROVIDER = "groq"
CEREBRAS_PROVIDER = "cerebras"
GROQ_MODEL_PREFIX = "groq/"
CEREBRAS_MODEL_PREFIX = "cerebras/"
GROQ_KEY_ENV = "GROQ_API_KEY"
GROQ_KEY_FILE = os.path.join(CONFIG_DIR, "groq.env")
CEREBRAS_KEY_ENV = "CEREBRAS_API_KEY"
CEREBRAS_KEY_FILE = os.path.join(CONFIG_DIR, "cerebras.env")


def is_groq_model_id(label):
    """True when a model id or spend label names the direct Groq backend."""
    return isinstance(label, str) and label.startswith(GROQ_MODEL_PREFIX)


def is_cerebras_model_id(label):
    """True when a model id or spend label names the direct Cerebras backend."""
    return isinstance(label, str) and label.startswith(CEREBRAS_MODEL_PREFIX)


def is_direct_compat_id(label):
    """True when a model id names any generic OpenAI-compatible backend."""
    return is_groq_model_id(label) or is_cerebras_model_id(label)


# Codex subscription lane: spends the operator's ChatGPT subscription
# (Plus/Pro) through OpenAI's Codex backend instead of per-token API
# billing. The Harness id is "codex-subscription/<wire>" where <wire> is
# the Codex-native model id. This is NOT an OpenAI-compatible backend and
# NOT a free tier: calls carry no per-token charge because they draw on
# the subscription's Codex usage quota, so the ids never enter any free
# pool, free preset, or $0 claim -- the backend lives in
# harness/codex_subscription.py and its usage records carry
# cost_basis="subscription_quota" to keep that distinction auditable.
# The credential is an OAuth token bundle, not an API key: the Harness
# slot below (written by scripts/codex_subscription_login.py) or the
# Codex CLI's own auth file (written by `codex login`).
CODEX_SUBSCRIPTION_PROVIDER = "codex_subscription"
CODEX_SUBSCRIPTION_MODEL_PREFIX = "codex-subscription/"
CODEX_SUBSCRIPTION_RESPONSES_URL = (
    "https://chatgpt.com/backend-api/codex/responses")
CODEX_SUBSCRIPTION_SLOT_FILE = os.path.join(
    CONFIG_DIR, "codex-subscription.json")
CODEX_CLI_AUTH_FILE = os.path.join(
    os.path.expanduser("~"), ".codex", "auth.json")


def is_codex_subscription_id(label):
    """True when a model id names the Codex subscription backend."""
    return isinstance(label, str) and label.startswith(
        CODEX_SUBSCRIPTION_MODEL_PREFIX)


# ---- Codex subscription routing priority (shadow price) ------------------
# Billing truth and routing rank are separate questions for this tier.
# Actual spend accounting never changes: subscription ids price at
# (0.0, 0.0) with cost_basis="subscription_quota" (see
# codex_subscription.subscription_price). But a (0.0, 0.0) price must not
# silently make the tier rank as free capacity in cheapest-capable
# ordering: the quota it draws on is finite and shared with the owner's
# own lane sessions. So cheapest-capable ranking prices subscription ids
# at a SHADOW price, used only as a ranking input -- never for spend,
# never for admission (the free ladder admits from committed $0 offers
# and catalogs only, which never list these ids).
#
# Modes (HARNESS_CODEX_SUBSCRIPTION_RANK):
#   api_equivalent (DEFAULT): the shadow price is the per-token Platform
#     API price of the model's closest API sibling (mapping below), so
#     the tier ranks below genuinely-free ($0 committed) capacity and
#     competes fairly with paid API routes, preserving the shared quota.
#   free: shadow price (0.0, 0.0) -- rank the tier as free when the
#     owner wants the subscription quota spent first.
# An unrecognized value resolves to the default, never to free.
CODEX_SUBSCRIPTION_RANK_ENV = "HARNESS_CODEX_SUBSCRIPTION_RANK"
CODEX_SUBSCRIPTION_RANK_API_EQUIVALENT = "api_equivalent"
CODEX_SUBSCRIPTION_RANK_FREE = "free"
CODEX_SUBSCRIPTION_RANK_DEFAULT = CODEX_SUBSCRIPTION_RANK_API_EQUIVALENT

#: wire id -> (Platform API sibling, prompt $/token, completion $/token).
#: Source: OpenAI Platform API pricing page, checked Dec 2026 (GPT-5 /
#: GPT-5.1 at $1.25 per 1M input and $10 per 1M output; GPT-5 mini at
#: $0.25 / $2). Only models whose sibling carries a published API price
#: are mapped; every other committed wire id takes the conservative
#: default below rather than a guessed sibling price.
CODEX_SUBSCRIPTION_API_EQUIVALENTS = {
    "gpt-5.1-codex": ("gpt-5.1", 1.25e-6, 1.0e-5),
    "gpt-5.1-codex-mini": ("gpt-5-mini", 0.25e-6, 2.0e-6),
    "gpt-5-codex": ("gpt-5", 1.25e-6, 1.0e-5),
}

#: Shadow price for a committed subscription model with no mapped API
#: equivalent: deliberately at or above every mapped equivalent, so an
#: unmapped model never ranks as cheap on a guess. Ranking input only.
CODEX_SUBSCRIPTION_DEFAULT_SHADOW_PRICE = (2.5e-6, 2.0e-5)

#: The committed Codex-family wire models (Dec 2026) -- the ONE source
#: of truth for the subscription lane's model list. The backend
#: (harness/codex_subscription.py) imports this tuple as
#: DEFAULT_CODEX_WIRE_MODELS for dispatch validation, and the
#: namespaced preset pool below is derived from it, so the preset and
#: the dispatch validator cannot drift apart. No pricing is attached
#: to any of them: the cost basis is the subscription quota, never a
#: per-token rate, invented or otherwise. The operator override
#: (HARNESS_CODEX_SUBSCRIPTION_MODELS) is applied by the backend at
#: dispatch time, never here.
DEFAULT_CODEX_WIRE_MODELS = (
    "gpt-5.1-codex",
    "gpt-5.1-codex-mini",
    "gpt-5-codex",
    "gpt-5.2",
    "gpt-5.3-codex",
    "gpt-5.4",
    "gpt-5.4-mini",
)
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

# Composable run stages (HV-4). Declared here as the *default set*; the
# composition owner is harness/waist.py (resolve_stages), which is what
# refuses an unknown stage name -- config only decides what an operator
# asks for by default, and the default is every stage, which is exactly how
# the lanes behaved before composition was selectable.
DEFAULT_HOURGLASS_STAGES = ("context", "planning", "execution",
                            "verification")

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
FREE_PANEL_POOL = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "cohere/north-mini-code:free",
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
    "cohere/north-mini-code:free",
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
    "cohere/north-mini-code:free",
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

# ---- Codex subscription lane ----
# Every id is "codex-subscription/<wire>", derived from the one wire
# list above (DEFAULT_CODEX_WIRE_MODELS) so this pool and the backend's
# dispatch validator can never disagree. Like the direct pools above,
# these ids never enter shipped_model_ids: they are not OpenRouter ids.
# A missing token bundle excludes the lane at dispatch (fail closed with
# a sign-in message), never by falling back to a paid route.
DEFAULT_CODEX_SUBSCRIPTION_POOL = [
    CODEX_SUBSCRIPTION_MODEL_PREFIX + wire
    for wire in DEFAULT_CODEX_WIRE_MODELS
]
DEFAULT_CODEX_SUBSCRIPTION_JUDGE_MODEL = "codex-subscription/gpt-5.4"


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
            _dc.CEREBRAS_OFFERS.items()):
        rates[mid] = (offer.prompt, offer.completion)
    for mid, offer in META_OFFERS.items():
        rates[mid] = (offer.prompt, offer.completion)
    # Codex subscription ids enter the rate table at their SHADOW price
    # (ranking input only -- see the routing-priority block above and
    # codex_subscription.subscription_shadow_price). Spend accounting
    # never reads this table for them; the governor prices them locally
    # at (0.0, 0.0) with cost_basis="subscription_quota".
    from .codex_subscription import (available_wire_models,
                                     subscription_shadow_price)
    committed = {CODEX_SUBSCRIPTION_MODEL_PREFIX + wire
                 for wire in available_wire_models()}
    for mid in DEFAULT_CODEX_SUBSCRIPTION_POOL:
        if mid not in committed:
            # The operator's HARNESS_CODEX_SUBSCRIPTION_MODELS override
            # narrows the committed list: an excluded id has no rate
            # and never gets pooled. (Pricing it would raise -- the
            # shadow price fails closed on uncommitted ids -- and a
            # settings load must not fail for an operator who runs a
            # narrower list.)
            continue
        rates[mid] = subscription_shadow_price(mid)
    try:
        from .endpoint_pricing import load_fireworks_endpoints
        for path, price in load_fireworks_endpoints()["endpoints"].items():
            rates[path] = (price.prompt, price.completion)
    except HarnessError as exc:
        eprint(f"[warn] direct pool: Fireworks pack unreadable ({exc}); "
               "Fireworks ids excluded from the laptop-local pool.")
    return rates


def direct_backend_pool(*, groq_key=None, cerebras_key=None,
                        fireworks_key=None, meta_key=None,
                        codex_subscription=False):
    """Key-available direct-backend ids, cheapest-capable-first (W0.5 #510).

    Candidates are the committed Fireworks paths, Muse ids, and groq/* /
    cerebras/* ids; a missing key excludes that backend's ids, and an id
    with no committed offer is excluded rather than priced on a guess.
    Ordering is by blended apply-workload cost from existing price data
    (cheapest first, id tiebreak), so the cheapest capable rung is tried
    first. Keys are presence only here -- their values are never logged.

    ``codex_subscription`` is the subscription tier's presence flag (the
    caller passes bundle presence; the bundle itself is the dispatch
    gate). Its ids join the same cost sort at their shadow price: in the
    default api_equivalent mode they rank below any committed-$0
    candidate and alongside paid API routes; in free mode they rank at
    0. They never enter any free pool -- this is the paid/direct half's
    ordering, and admission to the free ladder is a separate surface
    that works from committed $0 offers only.
    """
    in_tok, out_tok = DIRECT_POOL_WORKLOAD
    rates = _direct_offer_rates()
    keyed = []
    if groq_key:
        keyed.extend(DEFAULT_GROQ_POOL)
    if cerebras_key:
        keyed.extend(DEFAULT_CEREBRAS_POOL)
    if codex_subscription:
        keyed.extend(DEFAULT_CODEX_SUBSCRIPTION_POOL)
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
                      codex_subscription=False):
    """The laptop-local pool (W0.5 #510): keyed direct ids, then :free rungs.

    ``free_pool`` defaults to ``FREE_APPLY_POOL``; callers serving another
    lane pass that lane's free pool. Existing pool order semantics are
    untouched -- both halves keep their own order, the direct half sorted
    cheapest-capable-first and the free half exactly as shipped.
    ``codex_subscription`` (bundle presence) adds the subscription tier
    to the direct half at its shadow price; the free half is never
    touched by it.
    """
    return (direct_backend_pool(
        groq_key=groq_key, cerebras_key=cerebras_key,
        fireworks_key=fireworks_key, meta_key=meta_key,
        codex_subscription=codex_subscription)
        + list(free_pool if free_pool is not None else FREE_APPLY_POOL))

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
                  local_pool=None, use_local_pool=False,
                  max_orch_rounds=3, fireworks_budget_explicit=None,
                  model_preset=""):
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
        # The named preset this Settings was loaded under ("" when none):
        # session/routing read it to give the preset's backend its own
        # initialization path instead of inferring the preset from pool
        # membership after the fact.
        self.model_preset = str(model_preset or "")
        # Direct OpenAI-compatible backends (W0.5 #510): keys only gate pool
        # membership (see direct_backend_pool); there is no enable toggle.
        self.groq_key = str(groq_key or "")
        self.cerebras_key = str(cerebras_key or "")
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
            "default_require_consent", "allow_escalation", "mcp_allow_write",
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
    "fireworks_key", "meta_key", "groq_key", "cerebras_key",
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
    "use_local_pool",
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
    # one-switch form of use_meta. An unknown preset fails closed rather
    # than silently loading the default pools under a name nothing honors.
    model_preset = str(get("model_preset", "") or "").strip().lower()
    if model_preset not in ("", "muse", "codex"):
        raise HarnessError(
            f"unknown model_preset '{model_preset}' "
            "(only 'muse' and 'codex' are defined)")
    use_meta = _as_bool(get("use_meta", False)) or model_preset == "muse"
    if model_preset == "codex" and _as_bool(get("use_meta", False)):
        # Fail closed instead of silently loading the Meta pools: the
        # two switches name different billing sources (the operator's
        # ChatGPT subscription vs the Meta lane), and the use_meta
        # branch below would win without a word.
        raise HarnessError(
            "model_preset 'codex' cannot be combined with use_meta: "
            "the presets name different billing sources (the ChatGPT "
            "subscription vs the Meta lane). Set one or the other.")
    meta_key = str(get("meta_key", "") or "").strip() or resolve_meta_key()
    # Direct-backend keys (W0.5 #510) resolve the same way but never raise:
    # a missing key only excludes that backend's ids from the laptop-local
    # pool (key-gated, presence-only). No network is touched here.
    groq_key = str(get("groq_key", "") or "").strip() or resolve_groq_key()
    cerebras_key = (str(get("cerebras_key", "") or "").strip()
                    or resolve_cerebras_key())
    # Explicit opt-in for the laptop-local pool (W0.5 wiring): composing the
    # pool never changes dispatch by itself, following the use_meta /
    # use_fireworks / use_free flag pattern.
    use_local_pool = _as_bool(get("use_local_pool", False))
    if use_meta and not meta_key:
        raise HarnessError(
            "HARNESS_USE_META=true requires a Meta API key "
            f"(set ${META_KEY_ENV} or write {META_KEY_FILE}).")
    # Auto-escalation defaults ON when a paid key is connected: when the
    # cheap tier saturates (429 across the pool) or exhausts its verify
    # budget, the judge walks the escalation ladder into the lowest paid
    # rung instead of failing the task. An explicit allow_escalation=false
    # (config/env/overrides) still disarms it, and with no paid key there
    # is nothing to walk into -- the default stays off.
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
    elif model_preset == "codex":
        # The Codex subscription preset: every lane defaults to the
        # subscription pool. No key is required at load time -- the token
        # bundle is the gate, enforced at dispatch (fail closed with the
        # sign-in message), exactly like the direct backends' keys. The
        # preset names a billing source (the operator's subscription),
        # not a price tier: these ids are never free-pool members.
        default_panel = list(DEFAULT_CODEX_SUBSCRIPTION_POOL)
        default_judge = DEFAULT_CODEX_SUBSCRIPTION_JUDGE_MODEL
        default_judge_top = DEFAULT_CODEX_SUBSCRIPTION_JUDGE_MODEL
        default_apply_pool = list(DEFAULT_CODEX_SUBSCRIPTION_POOL)
        default_specialist_pool = list(DEFAULT_CODEX_SUBSCRIPTION_POOL[:1])
        default_escalation_pool = list(DEFAULT_CODEX_SUBSCRIPTION_POOL)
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
        # Saturation ladder: free rungs first (they cost nothing), then the
        # paid ladder cheapest-first -- a busy free rung rotates onward.
        # Auto paid failover: when free tier exhausts (429 across pool),
        # rotate seamlessly into the cheapest capable paid models.
        if paid_key:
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
    from .codex_subscription import bundle_present as _codex_bundle_present
    local_pool = laptop_local_pool(
        groq_key=groq_key or None, cerebras_key=cerebras_key or None,
        fireworks_key=fireworks_key or None, meta_key=meta_key or None,
        codex_subscription=_codex_bundle_present())

    settings = Settings(
        use_free=use_free,
        use_fireworks=use_fireworks,
        fireworks_key=fireworks_key or "",
        use_meta=use_meta,
        meta_key=meta_key or "",
        model_preset=model_preset,
        groq_key=groq_key or "",
        cerebras_key=cerebras_key or "",
        local_pool=local_pool,
        use_local_pool=use_local_pool,
        trial_model=trial_model,
        panel=panel,
        panel_pool=panel_pool,
        judge=str(get("judge", default_judge)),
        judge_top=judge_top,
        convergence_model=get("convergence_model", None),
        specialist_pool=_split_list(get("specialist_pool", ",".join(default_specialist_pool))) or default_specialist_pool,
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
        allow_escalation=_as_bool(get("allow_escalation", bool(paid_key))),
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

