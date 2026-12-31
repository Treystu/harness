"""Data contracts for one apply request and its mutable run.

The apply engine owns the transaction; these records own the data crossing
its request, attempt, and gate phases.
"""
from dataclasses import dataclass, field


def request_committed(req, governor):
    """The request's attributed spend plus outstanding unknown/in-flight cost."""
    scope = getattr(req, "task_scope", None)
    if scope is not None:
        return governor.scope_snapshot(scope)["committed"]
    return float(governor.spent) - float(req.task_start_spent)


def request_cost(req, governor):
    """Report this request's actual settled charge, not a sibling's charge."""
    scope = getattr(req, "task_scope", None)
    if scope is not None:
        return governor.scope_snapshot(scope)["spent"]
    # Direct internal phase/fixture callers retain the historical shape.
    return governor.spent


@dataclass(frozen=True)
class ApplyRequest:
    """Validated, immutable inputs for one apply operation."""
    task_id: str
    file_path: str
    instruction: str
    edit_snippet: object
    verify_cmd: object
    backend: str
    verify_only: bool
    max_lines: int
    max_rounds: int
    max_tokens: int
    task_max_cost: float
    max_rot: int
    reasoning: str
    renew: bool
    allow_escalation: object
    model: str
    ordered: object
    profiles: object
    want_consent: bool
    original: str
    task_start_spent: float
    continuation: dict
    continuation_gate: object
    task_runner: object
    cancel_check: object
    trust_combined: int = 0
    trust_correctness: int = 0
    require_diff_authorization: bool = False
    attest_model: object = None
    # #1145: the verifier ladder behind attest_model (fallbacks the
    # verifier rotates through when the pinned judge cannot serve a
    # usable verdict). None = the pinned judge alone, as before.
    attest_models: object = None
    min_confidence: float = 0.70
    token_budget: object = None
    # The consent probes (initial + renewals) draw on this budget when one
    # is supplied, instead of token_budget: consent is a run-level
    # governance cost, and charging it to a stage budget sized for the
    # node's own calls starves the apply call it exists to authorize
    # (measured: a 572-token probe left 708 of a 1280 stage ceiling for
    # an 1136-token apply call). None keeps the historical behavior.
    consent_token_budget: object = None
    assignment_context: object = None
    staleness_reason: object = None
    # The pool before capability ordering ran, so an informed-order trace can
    # show which candidates ordering removed (row 59).
    configured_pool: object = None
    # #456 greenfield creation: this request creates a new file instead of
    # editing an existing one. The engine validates accordingly (missing
    # target required, no original, no backup) while governance -- atomic
    # write, diff authorization, the file's own verification gate -- is
    # identical to the edit path.
    create: bool = False
    # Bound by the public engine after request validation; legacy direct
    # phase tests can still construct requests without a live scope.
    task_scope: object = None


@dataclass
class RunState:
    """Mutable state for one apply transaction, shared by its phases."""
    rounds: list
    history: list
    current_content: str
    round_no: int = 0
    round_ctx: object = None
    gate_broken: bool = False
    candidates: list = field(default_factory=list)
    failed_models: set = field(default_factory=set)
    deferred_models: dict = field(default_factory=dict)
    # #805 spend-allowance ruling: candidates whose worst case exceeds the
    # remaining task allowance are EXCLUDED (never called, never counted as
    # a failed attempt) so a narrower candidate can still complete the task.
    excluded_models: set = field(default_factory=set)
    rotations: int = 0
    # #1144: rotations caused by an HTTP 429 door refusal. They are counted
    # in ``rotations`` for reporting but do not spend the max_rot break
    # budget: a 429 walk is capacity-walking the admitted ladder, not
    # quality churn, and capping it truncates the ladder mid-walk.
    rate_limited_rotations: int = 0
    backup: object = None
    consent_attempts: list = field(default_factory=list)
    # Auto-escalation / de-escalation state
    escalation_condensed_context: str = ""
    de_escalation_target_rung: int = 0
    # Jev-directed escalation decision (JEV-P2-dead-code): parked directive
    # for the escalation driver (ONE consumer); None = no Jev signal.
    pending_jev_directive: object = None
    structural: object = None
    # #1151: structural Jev refusals recorded per candidate by the gate
    # (model + verdict + evaluator reasons + the feedback text the next
    # candidate's prompt carries). The dispatch rotates on a refusal, so
    # this list is both the walk's memory and the exhaustion terminal's
    # evidence: a jev_failed result names every entry here.
    jev_refusals: list = field(default_factory=list)
    # MS envelope: the requested primary for this run (ApplyRequest.model).
    # rounds[] already record every model that actually served (observed).
    model_requested: object = None
    diff_auth: object = None
    consent_staleness_reason: object = None


@dataclass
class AttemptOutcome:
    """Normalized result of one candidate dispatch and any rotations."""
    model: object = None
    model_used: object = None
    content: object = None
    cost: float = 0.0
    ready: str = "missing"
    resp: object = None
    last_error: object = None
    last_defer_reason: object = None
    # Preflight exclusions recorded while this round walked its candidates.
    exclusions: list = field(default_factory=list)
