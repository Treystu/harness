"""Dynamic sliding-scale task complexity classification and model routing ladder.

Inherits the "free lanes first, always" and "cheapest capable model" discipline:
  - Rung 0 (Scout / AST / Fast): Syntax checking, docstrings, formatting, single-file
    scaffolding, and candidate symbol discovery. Free / sub-cent models.
  - Rung 1 (Distiller / Standard): Structured business logic, test implementation,
    context-condensed micro-brief reasoning, and multi-round bug fixing.
  - Rung 2 (Frontier / Specialist): Architectural refactoring, concurrency,
    cryptographic/security invariants, cross-module protocols, and consensus mechanisms.
    Reserved for frontier-class models (the top deep-thinker rung on OpenRouter / Jev).

Vocabulary (GD-2, #1110): this module's three capability levels are RUNGS.
The word "tier" belongs to harness/routing_table's cost tiers (T0..T3);
the two measure different things and neither maps onto the other.

Provides upfront task classification before spend occurs, ensuring expensive
models are dispatched only when warranted and paired with dense micro-briefs.
"""
from dataclasses import dataclass
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .config import (
    DEFAULT_APPLY_POOL_PAID,
    DEFAULT_FRONTIER_PAID,
    DEFAULT_JUDGE_PAID,
    DEFAULT_PANEL_PAID,
    ESCALATION_POOL_FREE,
    ESCALATION_POOL_PAID,
    FREE_APPLY_POOL,
    FREE_JUDGE,
    FREE_PANEL_POOL,
    HARD_MAX_COST,
)

# Sliding-scale rung constants (capability rungs -- not routing tiers)
RUNG_0_SCOUT = 0
RUNG_1_DISTILLER = 1
RUNG_2_FRONTIER = 2

# Curated frontier aliases for operator and user convenience
FRONTIER_ALIASES: Dict[str, str] = {
    "gpt-6": "openai/gpt-6",
    "openai/gpt-6": "openai/gpt-6",
    "gpt-5.6-sol": "openai/gpt-5.6-sol",
    "sol": "openai/gpt-5.6-sol",
    "gpt-4.1": "openai/gpt-4.1",
    "deepseek-v4-pro": "deepseek/deepseek-v4-pro",
    "qwen": "qwen/qwen3.8-max-0902",
    "qwen3.8-max": "qwen/qwen3.8-max-0902",
    "qwen-max": "qwen/qwen3.8-max-0902",
}

# Linguistic keyword markers for complexity heuristics
_RUNG_0_MARKERS = (
    "comment", "docstring", "lint", "format", "typo", "rename",
    "type hint", "annotation", "whitespace", "style", "signature",
    "ast extract", "view", "find", "search", "probe",
)

_RUNG_2_MARKERS = (
    "architect", "concurrency", "deadlock", "race condition", "mutex",
    "lock", "thread", "parallel", "cryptograph", "security", "exploit",
    "vulnerability", "consensus", "protocol", "invariant", "migration",
    "re-architect", "state machine", "distributed", "zero-copy",
    "memory leak", "tamper", "hash chain", "byok",
)

_RUNG_1_MARKERS = (
    "implement", "refactor", "update", "fix", "add test", "handler",
    "endpoint", "dispatch", "parse", "validate", "convert", "transform",
    "serialize", "deserialize", "cache", "retry", "decompose", "subtask",
    "dag", "plan",
)


@dataclass(frozen=True)
class TaskClassification:
    """Immutable classification result for a task or DAG node."""

    rung: int
    score: float
    reasons: Tuple[str, ...]
    recommended_model: str
    estimated_cost_rung: str


@dataclass(frozen=True)
class SlidingScaleRoute:
    """Full sliding-scale route including model ladder and cost ceiling."""

    classification: TaskClassification
    ladder: Tuple[str, ...]
    cost_ceiling: float


def resolve_frontier_model(custom_frontier: Optional[str] = None, use_free: bool = False) -> str:
    """Resolve a user or config frontier model, mapping aliases when present.

    The paid default is the price-efficient frontier: qwen3.8-max lists the
    same intelligence class as the flagship frontier options (53/100
    vs gpt-6-astra) at $2/$6 in/out vs their $10/$50 -- frontier
    work defaults there unless the operator pins something else.
    """
    if custom_frontier:
        stripped = custom_frontier.strip()
        if stripped in FRONTIER_ALIASES:
            return FRONTIER_ALIASES[stripped]
        return stripped
    if use_free:
        return FREE_JUDGE
    # HG-ms-parity: the paid default is a config constant, never a lane-local
    # hardcoded id (operators retune the rung in config.py alone).
    return DEFAULT_FRONTIER_PAID


def classify_task_rung(
    instruction: str,
    target_files: Optional[Sequence[str]] = None,
    diff_size: Optional[int] = None,
    dependency_depth: int = 0,
    is_leaf: bool = True,
    previous_failures: int = 0,
    use_free: bool = True,
    custom_frontier: Optional[str] = None,
    jev_route: Optional[str] = None,
) -> TaskClassification:
    """Classify a task into Rung 0 (Scout), Rung 1 (Distiller), or Rung 2 (Frontier).

    Pure, deterministic evaluation based on instruction semantics, target scope,
    dependency depth, and retry history. Optional ``jev_route`` is the typed
    JEV-P3 route vocabulary (``free-distill``/``diff``/``frontier``) used only
    as a floor — never a brand id; unkeyed callers leave it None and keep the
    existing heuristic.
    """
    reasons: list[str] = []
    score = 0.20  # neutral starting score

    instr_lower = instruction.lower()

    # 1. Semantic keyword matching
    t0_matches = [m for m in _RUNG_0_MARKERS if re.search(r"\b" + re.escape(m), instr_lower)]
    t2_matches = [m for m in _RUNG_2_MARKERS if re.search(r"\b" + re.escape(m), instr_lower)]
    t1_matches = [m for m in _RUNG_1_MARKERS if re.search(r"\b" + re.escape(m), instr_lower)]

    if t2_matches:
        boost = min(0.50, 0.25 * len(t2_matches))
        score += boost
        reasons.append(f"frontier keywords detected (+{boost:.2f}): {', '.join(t2_matches[:3])}")
    elif t0_matches:
        penalty = min(0.30, 0.15 * len(t0_matches))
        score -= penalty
        reasons.append(f"scout/formatting keywords detected (-{penalty:.2f}): {', '.join(t0_matches[:3])}")
    elif t1_matches:
        boost = min(0.30, 0.10 * len(t1_matches))
        score += boost
        reasons.append(f"standard implementation keywords (+{boost:.2f}): {', '.join(t1_matches[:3])}")

    # 2. Scope of target files
    files = list(target_files or [])
    if len(files) > 3:
        score += 0.25
        reasons.append(f"broad target file scope ({len(files)} files, +0.25)")
    elif len(files) in (2, 3):
        score += 0.10
        reasons.append(f"multi-file scope ({len(files)} files, +0.10)")
    elif len(files) == 1:
        reasons.append("single target file scope")

    # 3. Estimated diff size / line churn
    if diff_size is not None:
        if diff_size > 150:
            score += 0.25
            reasons.append(f"large churn estimated ({diff_size} lines, +0.25)")
        elif diff_size > 50:
            score += 0.10
            reasons.append(f"moderate churn estimated ({diff_size} lines, +0.10)")

    # 4. DAG dependency depth & topological position
    if dependency_depth > 2:
        score += 0.20
        reasons.append(f"deep DAG dependency depth ({dependency_depth}, +0.20)")
    elif dependency_depth > 0:
        score += 0.10
        reasons.append(f"DAG dependency depth ({dependency_depth}, +0.10)")

    if not is_leaf:
        score += 0.05
        reasons.append("intermediate non-leaf node (+0.05)")

    # 5. Dynamic retry / escalation history
    if previous_failures > 0:
        esc_boost = min(0.60, 0.30 * previous_failures)
        score += esc_boost
        reasons.append(f"retry escalation ({previous_failures} previous failure(s), +{esc_boost:.2f})")

    # Clamp score to [0.0, 1.0]
    final_score = max(0.0, min(1.0, score))

    # Rung mapping thresholds
    if previous_failures >= 2 or final_score >= 0.65:
        rung = RUNG_2_FRONTIER
        cost_rung = "free" if use_free else "frontier"
    elif final_score >= 0.35:
        rung = RUNG_1_DISTILLER
        cost_rung = "free" if use_free else "budget"
    else:
        rung = RUNG_0_SCOUT
        cost_rung = "free" if use_free else "budget"

    # Optional keyed route floor (JEV-P3-route): never cheaper than the typed
    # judgment; never brand-resolved here.
    if jev_route:
        from .jev_packs import route_rung_hint
        hint = route_rung_hint(jev_route)
        if hint is not None:
            if hint > rung:
                reasons.append(
                    f"jev route '{jev_route}' raised rung floor to {hint}")
                rung = hint
            else:
                reasons.append(
                    f"jev route '{jev_route}' noted (rung stays {rung})")
            if rung == RUNG_2_FRONTIER:
                cost_rung = "free" if use_free else "frontier"
            else:
                cost_rung = "free" if use_free else "budget"

    # Select recommended model for the rung
    rec_model = resolve_rung_recommended_model(rung, use_free=use_free, custom_frontier=custom_frontier)

    return TaskClassification(
        rung=rung,
        score=round(final_score, 3),
        reasons=tuple(reasons),
        recommended_model=rec_model,
        estimated_cost_rung=cost_rung,
    )


def resolve_rung_recommended_model(rung: int, use_free: bool = True, custom_frontier: Optional[str] = None) -> str:
    """Return the primary recommended model for a given rung."""
    if use_free:
        if rung == RUNG_0_SCOUT:
            return FREE_PANEL_POOL[0]
        if rung == RUNG_1_DISTILLER:
            return FREE_APPLY_POOL[0]
        return FREE_JUDGE
    else:
        if rung == RUNG_0_SCOUT:
            return DEFAULT_PANEL_PAID[0]
        if rung == RUNG_1_DISTILLER:
            return DEFAULT_APPLY_POOL_PAID[0]
        return resolve_frontier_model(custom_frontier, use_free=False)


def preset_model_ladder(rung: int, *, settings=None) -> Optional[List[str]]:
    """The committed Muse ladder when the Meta preset is active, else ``None``.

    ONE owner of the preset -> ladder mapping, so the decomposition and
    execution ladders stop being preset-blind (issue #447 Gap 2). Every id
    returned here resolves to the Meta backend through
    ``routing_table.route_for_model``; a preset run therefore cannot pick an
    OpenRouter id by accident. ``None`` means "no preset, use the ordinary
    ladder" -- an active preset that has no committed rung for this rung
    still returns committed ids only, never a cross-provider fallback.
    """
    from .config import (DEFAULT_META_APPLY_POOL, DEFAULT_META_ESCALATION_POOL,
                         DEFAULT_META_JUDGE_MODEL, DEFAULT_META_PANEL_POOL)
    from .config import stealth_preset_active, stealth_qualifying_pool
    if stealth_preset_active(settings):
        # The stealth preset is a committed ladder too: every tier draws
        # from the qualifying set, so a stealth run can never pick a
        # free-pool id the preset's own admission gate will refuse.
        pool = stealth_qualifying_pool()
        return list(pool) if pool else None
    active = bool(settings is not None and (
        getattr(settings, "meta_enabled", False)
        or getattr(settings, "use_meta", False)))
    if not active:
        return None
    if rung == RUNG_0_SCOUT:
        return list(DEFAULT_META_PANEL_POOL)
    if rung == RUNG_1_DISTILLER:
        return list(DEFAULT_META_APPLY_POOL)
    ladder = [DEFAULT_META_JUDGE_MODEL]
    for model_id in DEFAULT_META_ESCALATION_POOL:
        if model_id not in ladder:
            ladder.append(model_id)
    return ladder


def rung_model_ladder(rung: int, use_free: bool = True, custom_frontier: Optional[str] = None, allow_escalation: bool = False, settings=None) -> List[str]:
    """Return an ordered candidate ladder for the given rung, cheapest first."""
    preset = preset_model_ladder(rung, settings=settings)
    if preset is not None:
        return preset
    out: List[str] = []
    if use_free:
        if rung == RUNG_0_SCOUT:
            for m in [FREE_PANEL_POOL[0], FREE_PANEL_POOL[1], "openrouter/free"]:
                if m not in out:
                    out.append(m)
            if allow_escalation:
                for m in [DEFAULT_PANEL_PAID[0], DEFAULT_PANEL_PAID[1]]:
                    if m not in out:
                        out.append(m)
        elif rung == RUNG_1_DISTILLER:
            for m in FREE_APPLY_POOL:
                if m not in out:
                    out.append(m)
            if allow_escalation:
                for m in DEFAULT_APPLY_POOL_PAID:
                    if m not in out:
                        out.append(m)
        else:  # RUNG_2_FRONTIER
            for m in [FREE_JUDGE] + ESCALATION_POOL_FREE:
                if m not in out:
                    out.append(m)
            if allow_escalation:
                frontier = resolve_frontier_model(custom_frontier, use_free=False)
                if frontier not in out:
                    out.append(frontier)
                for m in ESCALATION_POOL_PAID:
                    if m not in out:
                        out.append(m)
    else:
        if rung == RUNG_0_SCOUT:
            candidates = [DEFAULT_PANEL_PAID[0], DEFAULT_PANEL_PAID[1], DEFAULT_PANEL_PAID[2]]
            for m in candidates:
                if m not in out:
                    out.append(m)
        elif rung == RUNG_1_DISTILLER:
            candidates = list(DEFAULT_APPLY_POOL_PAID) + [DEFAULT_JUDGE_PAID]
            for m in candidates:
                if m not in out:
                    out.append(m)
        else:  # RUNG_2_FRONTIER
            frontier = resolve_frontier_model(custom_frontier, use_free=False)
            out.append(frontier)
            for m in ESCALATION_POOL_PAID:
                if m not in out:
                    out.append(m)
    return out


def model_family(model_id) -> str:
    """The pool family of a model id: ``"free"`` for a zero-cost route, else
    its vendor namespace.

    ONE definition of "same family" for every escalation decision: the walk
    annotates the family change and the agent lane stamps
    ``escalated_from_defer`` only on that evidence. A free route is its own
    family, so a free rung rotated to another free rung is still a rung walk
    but is NOT an escalation to a different family -- and reporting it as one
    is exactly the "said escalated, ran ling 100%" defect.
    """
    mid = str(model_id or "").strip().lower()
    if not mid:
        return "unknown"
    if mid == "openrouter/free" or mid.endswith(":free"):
        return "free"
    return mid.split("/", 1)[0] if "/" in mid else mid


def rung_cost_ceiling(rung: int, use_free: bool = True, model_id: Optional[str] = None) -> float:
    """Return the preflight spend ceiling for a given rung in USD (dynamically computed when model_id given)."""
    if use_free:
        return 0.0
    if model_id:
        from .dynamic_allocation import compute_dynamic_rung_ceiling
        return compute_dynamic_rung_ceiling(rung, model_id=model_id, hard_cap=HARD_MAX_COST)
    if rung == RUNG_0_SCOUT:
        return 0.01
    if rung == RUNG_1_DISTILLER:
        return 0.04
    # Rung 2 frontier hard cap
    return min(1.00, HARD_MAX_COST)


def resolve_sliding_scale_route(
    instruction: str,
    target_files: Optional[Sequence[str]] = None,
    diff_size: Optional[int] = None,
    dependency_depth: int = 0,
    is_leaf: bool = True,
    previous_failures: int = 0,
    use_free: bool = True,
    custom_frontier: Optional[str] = None,
    allow_escalation: bool = False,
    jev_route: Optional[str] = None,
) -> SlidingScaleRoute:
    """Classify and resolve full routing ladder and budget ceiling in one call."""
    classification = classify_task_rung(
        instruction=instruction,
        target_files=target_files,
        diff_size=diff_size,
        dependency_depth=dependency_depth,
        is_leaf=is_leaf,
        previous_failures=previous_failures,
        use_free=use_free,
        custom_frontier=custom_frontier,
        jev_route=jev_route,
    )
    ladder = rung_model_ladder(
        rung=classification.rung,
        use_free=use_free,
        custom_frontier=custom_frontier,
        allow_escalation=allow_escalation,
    )
    ceiling = rung_cost_ceiling(
        rung=classification.rung,
        use_free=use_free,
    )
    return SlidingScaleRoute(
        classification=classification,
        ladder=tuple(ladder),
        cost_ceiling=ceiling,
    )


def should_abstain(confidence: float, min_confidence: float = 0.70) -> bool:
    """Calibrated abstention check: if confidence is below threshold,
    abstain from execution and escalate directly to higher rung."""
    return confidence < min_confidence


def decide_probe_verify_escalate(
    instruction: str,
    confidence: Optional[float] = None,
    structural_valid: bool = True,
    current_rung: int = RUNG_1_DISTILLER,
    min_confidence: float = 0.70,
) -> int:
    """The Decide -> Probe -> Verify -> Escalate decision pipeline.

    Given a task's structural validation status and calibrated confidence score,
    determines whether to accept the result at the current rung or escalate to
    the next capability rung.
    """
    if not structural_valid:
        return min(RUNG_2_FRONTIER, current_rung + 1)
    if confidence is not None and should_abstain(confidence, min_confidence):
        return min(RUNG_2_FRONTIER, current_rung + 1)
    return current_rung
