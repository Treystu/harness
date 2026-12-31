"""Cost-bounded spend: the governor that makes ceilings guarantees, not hopes.

Everything billable passes through :class:`SpendGovernor`: pre-flight
worst-case math against live per-token pricing, mid-batch fail-closed checks,
BYOK denylist/learning, and the key-identity gate. Free-model discovery also
lives here because it is pricing policy over the same live catalog.

HUL-B dual envelope (ONE owner of the dollar formula and enforcement)::

    working_remaining = max_cost_usd - spent - terminal_reserve.cost_usd

Non-terminal *attempt* work never spends into ``terminal_reserve``. Terminal
FINDINGS may spend up to the reserve only when the mission is already
terminal. Mission packs store the same numbers via :mod:`harness.mission_record`
which delegates the formula here — no second governor.
"""
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field as dataclass_field
import time
from typing import Any, Dict

from .config import (
    OPENROUTER_KEY_URL, OPENROUTER_MODELS_URL,
    BYOK_DENYLIST_PREFIXES, BYOK_PREFIXES_PATH, load_byok_prefixes,
    save_byok_prefixes, DEFAULT_MAX_COST, is_direct_compat_id,
    is_fireworks_model_path, is_meta_model_id,
)
from .errors import HarnessError, ToolCancelled
from .provider_errors import ProviderSpendLimitError
from .output import eprint
from .tokens import estimate_prompt_tokens
from .validation import finite_number

FREE_ROUTER_MODEL_IDS = frozenset(("openrouter/free", "openrouter/auto"))

# Dual-budget phases. Attempts are the default and never eat the reserve.
PHASE_ATTEMPT = "attempt"
PHASE_TERMINAL = "terminal"
_PHASES = frozenset((PHASE_ATTEMPT, PHASE_TERMINAL))


#: The trace kind one ceiling refusal writes (#476): the facts the Champion's
#: protective-vs-starving classification needs (which check refused, the phase,
#: the envelope it refused against, the amount requested) and the refused
#: call's own outcome. It rides the trace family ``harness/decision_trace.py``
#: already owns -- there is no second stream, table, file or reader.
REFUSAL_EVENT = "spend.refusal"

#: The refused call's outcome: it did not run. The family's own vocabulary
#: (``decision_trace.TERMINAL_STATES``).
REFUSAL_OUTCOME = "refused"

#: An accounting overrun: the call already ran and was billed before the
#: ceiling rejected its cost. ``refused`` would say it never ran (#683 row 70).
OVERRUN_OUTCOME = "failed"


def normalize_phase(phase):
    """Validate a dual-budget phase name (attempt | terminal)."""
    if phase is None:
        return PHASE_ATTEMPT
    text = str(phase).strip().lower()
    if text not in _PHASES:
        raise HarnessError(
            f"spend phase must be one of {sorted(_PHASES)}; got {phase!r}")
    return text


def working_remaining(max_cost_usd, spent, terminal_reserve_cost_usd):
    """HOLY remaining attempt budget after spent and terminal reserve.

    ``working_remaining = max(0, max_cost - spent - terminal_reserve)``.

    This is the ONE formula owner. Mission ``budget.json`` and
    :class:`SpendGovernor` both call here so the dual envelope cannot drift.
    """
    max_cost = finite_number(max_cost_usd, "max_cost_usd", 0.0)
    spent_f = finite_number(spent, "spent", 0.0)
    reserve = finite_number(terminal_reserve_cost_usd,
                            "terminal_reserve_cost_usd", 0.0)
    return max(0.0, max_cost - spent_f - reserve)


def dual_budget_envelope(max_cost_usd, spent, terminal_reserve_cost_usd,
                         *, phase=PHASE_ATTEMPT, outstanding=0.0):
    """Honest dual-envelope numbers for budget.json / governor snapshots.

    ``working_remaining`` always uses the attempt formula (reserve excluded).
    ``phase_remaining`` is what the current phase may still commit:
    attempts exclude the reserve; terminal findings may spend into it.
    """
    max_cost = finite_number(max_cost_usd, "max_cost_usd", 0.0)
    spent_f = finite_number(spent, "spent", 0.0)
    reserve = finite_number(terminal_reserve_cost_usd,
                            "terminal_reserve_cost_usd", 0.0)
    outstanding_f = finite_number(outstanding, "outstanding", 0.0)
    if reserve > max_cost:
        raise HarnessError(
            "terminal_reserve.cost_usd must not exceed max_cost_usd")
    phase_n = normalize_phase(phase)
    work = max(0.0, max_cost - spent_f - reserve)
    if phase_n == PHASE_TERMINAL:
        phase_ceiling = max_cost
        terminal_available = max(0.0, max_cost - spent_f - outstanding_f)
    else:
        phase_ceiling = max(0.0, max_cost - reserve)
        terminal_available = max(0.0, max_cost - spent_f - outstanding_f)
    phase_rem = max(0.0, phase_ceiling - spent_f - outstanding_f)
    return {
        "max_cost_usd": max_cost,
        "spent": spent_f,
        "outstanding": outstanding_f,
        "terminal_reserve_cost_usd": reserve,
        "working_remaining": work,
        "phase": phase_n,
        "phase_ceiling": phase_ceiling,
        "phase_remaining": phase_rem,
        "terminal_available": terminal_available,
    }


def assert_spend_allowed(max_cost_usd, spent, amount, terminal_reserve_cost_usd,
                         *, phase=PHASE_ATTEMPT, outstanding=0.0, label="spend"):
    """Fail-closed dual-budget check. Returns the validated amount.

    Attempt phase refuses any worst-case/actual that would eat into
    ``terminal_reserve``. Terminal phase may spend up to ``max_cost``
    (reserve unlocked only for terminal findings / terminal mission work).
    """
    env = dual_budget_envelope(
        max_cost_usd, spent, terminal_reserve_cost_usd,
        phase=phase, outstanding=outstanding)
    amount_f = finite_number(amount, "amount", 0.0)
    if amount_f == 0.0:
        # $0 (free-tier / unkeyed fallback) never eats the reserve; keep the
        # numbers honest instead of inventing a refusal for a non-spend.
        return amount_f
    ceiling = env["phase_ceiling"]
    if env["spent"] + env["outstanding"] + amount_f > ceiling:
        if env["phase"] == PHASE_ATTEMPT and env["terminal_reserve_cost_usd"] > 0.0:
            raise HarnessError(
                f"{label} worst-case ${amount_f:.6f} would eat terminal_reserve "
                f"${env['terminal_reserve_cost_usd']:.6f}; attempt working remaining "
                f"is ${env['phase_remaining']:.6f} "
                f"(max=${env['max_cost_usd']:.6f}, spent=${env['spent']:.6f}, "
                f"outstanding=${env['outstanding']:.6f}). Refusing.")
        raise HarnessError(
            f"{label} ${amount_f:.6f} would exceed phase ceiling ${ceiling:.6f} "
            f"(spent=${env['spent']:.6f}, outstanding=${env['outstanding']:.6f}, "
            f"phase={env['phase']}). Refusing.")
    return amount_f


class SpendGovernor:
    """Enforces the guarantees that make sub-cent runs a *guarantee*, not a hope."""

    def __init__(self, transport, api_key, expect_key_label=None,
                 max_cost=DEFAULT_MAX_COST, byok_prefixes_path=BYOK_PREFIXES_PATH,
                 terminal_reserve=0.0, fireworks_budget_usd=0.0,
                 meta_budget_usd=0.0, trace=None,
                 price_record=None, spend_approvals=(), owner_tier=False):
        self.transport = transport
        self.api_key = api_key
        self.expect_key_label = expect_key_label
        self.max_cost = finite_number(max_cost, "max_cost", 0.0)
        self.fireworks_budget_usd = finite_number(
            fireworks_budget_usd, "fireworks_budget_usd", 0.0)
        self.meta_budget_usd = finite_number(
            meta_budget_usd, "meta_budget_usd", 0.0)
        self.terminal_reserve = finite_number(
            terminal_reserve, "terminal_reserve", 0.0)
        if self.terminal_reserve > self.max_cost:
            raise HarnessError(
                "terminal_reserve must not exceed max_cost")
        # #476: where a ceiling refusal is recorded. Any object with a
        # ``record(kind, payload=...)`` method serves -- the session attaches a
        # ``DecisionTrace`` over the ledger the run already holds. Left None
        # (library use, direct construction) no row is written and the refusal
        # raises exactly as before.
        self.trace = trace
        # #1108 tier fence: the committed price record this governor judges
        # multipliers against, the chain-verified approval records it
        # honors, and whether the session is the owner's tier. All three
        # are supplied by session construction (session.governor_for); a
        # governor built without a price record has nothing to judge
        # against and the fence does not engage -- its callers own that
        # wiring exactly as they own the ceiling.
        self._price_record = price_record
        self._spend_approvals = list(spend_approvals or ())
        self._owner_tier = bool(owner_tier)
        # #1108 receipt integrity (patrol P2, PR #1113): the fence
        # decision captured at admission (preflight), per model. Receipt
        # fields read this first -- an approval expiring mid-request
        # must not rewrite who admitted the dispatch.
        self._fence_admissions = {}
        self._phase = PHASE_ATTEMPT
        # Nested per-task scopes; each carries its own spent/outstanding/
        # unknown ledger, and the stack narrows enforcement min-over-stack.
        self._task_scopes = ContextVar("harness_task_scopes", default=())
        self.spent = 0.0
        self.overruns = 0  # billed calls booked past the ceiling
        self._outstanding = 0.0
        self._unknown_liability = 0.0
        # #449 P2: unknown liability attributed to Meta labels, so the
        # Meta-local cap sees the same unresolved spend the general
        # ceiling already sees via _outstanding/_unknown_liability.
        self._meta_unknown_liability = 0.0
        self._reservations = []
        self._cost_by_model = {}
        self._cost_by_lane = {}
        # Fan-out safety (#10): spend mutations happen from panel threads.
        self._spend_lock = threading.RLock()
        self.key_info = None
        self._pricing_cache = {}
        self._pricing_fetched_at = 0.0
        self._models_fetched_at = 0.0
        self._CATALOG_TTL = 900.0  # refresh the live catalog mid-run every 15 min
        self._models = None
        self._byok_path = byok_prefixes_path
        self._learned_byok = set(load_byok_prefixes(byok_prefixes_path))

    # 4 + 6
    def verify_key(self):
        try:
            info = self.transport.get(OPENROUTER_KEY_URL, self.api_key)
        except ToolCancelled:
            raise
        except ProviderSpendLimitError:
            raise
        except Exception as e:
            raise HarnessError(f"could not verify key limit: {e}") from e
        data = info.get("data", {})
        limit = data.get("limit")
        label = data.get("label", "<no label>")
        if limit is None:
            raise HarnessError(
                f"key '{label}' has NO spend limit configured. Refusing to run.")
        remaining = data.get("limit_remaining")
        if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) \
                and remaining <= 0:
            raise ProviderSpendLimitError(
                "provider key status reports no remaining spend allowance")
        remaining_display = (f"${remaining:.6f}"
                             if isinstance(remaining, (int, float))
                             and not isinstance(remaining, bool)
                             else "unknown")
        reset_scope = data.get("limit_reset") or "window"
        eprint(f"[OK] using key '{label}', key_limit=${limit}, "
               f"key_remaining={remaining_display} (resets: {reset_scope})")
        from . import events as _events
        _events.emit("spend_check", lane="key", limit=limit, remaining=remaining,
                     reset=data.get("limit_reset"), expect_label=bool(self.expect_key_label))
        if self.expect_key_label is not None and label != self.expect_key_label:
            # Exact match (audit #9b): a substring match let a wrong-but-
            # similarly-named key through, and echoing labels into errors is
            # needless exposure. Only a binary match/mismatch is reported.
            raise HarnessError(
                "resolved key label does not exactly match --expect-key-label. "
                "Refusing to run -- fix the key source, or drop --expect-key-label "
                "if this key is actually correct.")
        self.key_info = {
            "label": label, "limit": limit, "remaining": remaining,
            "limit_reset": data.get("limit_reset"),
            "limit_scope": f"key:{reset_scope}",
        }
        return self.key_info

    def key_status(self) -> Dict[str, Any]:
        """The key identity plus this session's spend, as one JSON-ready map.

        Explicitly ``Any``-valued: callers add their own nested blocks (the UI
        spend route attaches ``session``), so a narrower value type would make
        an honest payload a type error.
        """
        if not self.key_info:
            self.verify_key()
        out = dict(self.key_info or {}, session_spent=self.spent)
        if self.overruns:
            out["overruns"] = self.overruns
        return out

    def set_phase(self, phase):
        """Set the dual-budget phase: attempt (default) or terminal.

        Terminal unlocks spending into ``terminal_reserve``. Mission packs
        additionally require the pack itself to be terminal before they
        record findings spend (mission_record owns that gate).
        """
        self._phase = normalize_phase(phase)
        return self._phase

    @property
    def phase(self):
        return self._phase

    def dual_envelope(self):
        """Honest dual-budget snapshot from the one formula owner."""
        with self._spend_lock:
            return dual_budget_envelope(
                self.max_cost, self.spent, self.terminal_reserve,
                phase=self._phase, outstanding=self._outstanding)

    def working_remaining(self):
        """Attempt budget still available — reserve never included."""
        with self._spend_lock:
            return working_remaining(
                self.max_cost, self.spent + self._outstanding,
                self.terminal_reserve)

    def _phase_ceiling(self):
        """Dollar ceiling the current phase may spend up to (session line).

        Per-request scopes no longer narrow this number: each scope carries
        its own spent/outstanding/unknown ledger (see :meth:`task_scope`),
        and every entry point that commits spend enforces the scope ledgers
        ANDed with this session ceiling. Unrelated concurrent spending then
        consumes shared capacity without being charged against another
        request's individual allowance. A scope that already exited never
        widens or narrows this number: its in-flight tokens still settle
        against their reservation snapshot (see :meth:`reserve`), not
        against whatever scopes happen to be open at settle time.
        """
        with self._spend_lock:
            if self._phase == PHASE_TERMINAL:
                return float(self.max_cost)
            return max(0.0, float(self.max_cost) - float(self.terminal_reserve))

    def _resolve_scope(self, scope):
        """Resolve this execution context's innermost scope, not a sibling's.

        Explicit tokens may be used by another worker on this same governor;
        their immutable ancestry still determines which ledgers own spend.
        No-lock helper: call with ``_spend_lock`` held.
        """
        if scope is None:
            scopes = self._task_scopes.get()
            return scopes[-1] if scopes else None
        if not isinstance(scope, _TaskScope) or scope.governor is not self:
            raise HarnessError(
                "scope must be a task scope belonging to this governor. Refusing.")
        return scope

    def _scope_targets(self, bound):
        """A task and its actual lexical parents; not overlapping siblings.

        Reservation tokens also snapshot these targets, so a late settlement
        cannot be charged to a different task after the origin's scope exits.
        """
        if bound is None:
            return []
        return [bound, *bound.parents]

    def scope_snapshot(self, scope):
        """Synchronized reporting of one explicitly attributed task's ledger."""
        with self._spend_lock:
            bound = self._resolve_scope(scope)
            if bound is None:
                raise HarnessError("task scope is required for scoped spend reporting")
            return {"spent": bound.spent, "outstanding": bound.outstanding,
                    "unknown_liability": bound.unknown,
                    "committed": bound.spent - bound.exempt_spent + bound.outstanding,
                    "max_cost": bound.max_cost}

    @staticmethod
    def _token_targets(token, current):
        """Ledger targets that must release/settle one in-flight token.

        ``current`` is the fresh-stack reconstruction
        (``_scope_targets(bound)``); the token's own snapshot wins whenever
        it carries one, so an exited scope's late settlement replays the
        scopes charged at :meth:`reserve` time instead of whatever is open
        now. Tokens built by hand (2- or 3-tuples) carry no snapshot and
        fall back to the reconstruction.
        """
        if isinstance(token, tuple) and len(token) > 3 and token[3]:
            return list(token[3])
        return current

    def attach_trace(self, trace):
        """Bind the one trace writer so refusals are recorded (#476).

        Kept a mutator so the session can attach the run's ledger after
        :func:`harness.session.governor_for` has verified the key -- every
        constructor call site stays exactly as it was.
        """
        self.trace = trace
        return self

    def _record_refusal(self, *, site, reason, requested=None, label=None,
                        scope=None, outcome=REFUSAL_OUTCOME,
                        scope_envelope=None):
        """Persist one ceiling refusal through the shared trace writer (#476).

        ``site`` names the check that refused, ``requested`` is the amount that
        did not fit, and ``envelope`` is the dual-budget snapshot it was
        measured against, so the refusal is replayable against the numbers the
        governor actually held. ``outcome`` is the refused call's own outcome:
        a pre-dispatch refusal means the call did not run, while an accounting
        overrun names the call that already ran (#683 row 70).
        ``scope_envelope`` carries the rejecting task scope's own allowance and
        balances, which the global envelope cannot describe (#683 row 71).

        Unknown is absent, never defaulted: a refusal the governor cannot
        attribute to a task scope records no ``scope`` key at all, and a
        refusal with no label records no ``label``. ``subject_id`` carries the
        scope label when there is one, so a later terminal row for the same
        subject can be joined through the family's own envelope.
        """
        record = getattr(self.trace, "record", None)
        if record is None:
            return None
        env = dual_budget_envelope(
            self.max_cost, self.spent, self.terminal_reserve,
            phase=self._phase, outstanding=self._outstanding)
        payload = {
            "site": site,
            "phase": env["phase"],
            "outcome": outcome,
            "envelope": {
                "max_cost": env["max_cost_usd"],
                "spent": env["spent"],
                "outstanding": env["outstanding"],
                "terminal_reserve": env["terminal_reserve_cost_usd"],
                "phase_ceiling": env["phase_ceiling"],
                "phase_remaining": env["phase_remaining"],
            },
            "reason": str(reason),
        }
        if requested is not None:
            payload["requested"] = float(requested)
        if label:
            payload["label"] = str(label)
        if scope:
            payload["scope"] = str(scope)
        if scope_envelope:
            payload["scope_envelope"] = dict(scope_envelope)
        try:
            return record(REFUSAL_EVENT, payload=payload,
                          subject_id=scope or None,
                          spec_ref="spend.ceiling")
        except Exception:  # a trace failure must never change the refusal
            return None

    def _refuse_over_scope(self, targets, amount, what,
                           *, count_outstanding=True, ending="Refusing.",
                           dispatched=False):
        """Fail-closed scope leg: every target ledger must fit ``amount``.

        No-lock helper: call with ``_spend_lock`` held. Mirrors the global
        ``spent + outstanding + amount > ceiling`` shape against each
        scope's own allowance. Reconcile passes ``count_outstanding=False``
        because its liability was already released, exactly like the global
        reconcile check.
        """
        for target in targets:
            committed = target.spent - target.exempt_spent
            if count_outstanding:
                committed += target.outstanding
            if committed + amount > target.max_cost:
                reason = (
                    f"{what} ${amount:.6f} would exceed task-scope "
                    f"'{target.label}' allowance ${target.max_cost:.6f} "
                    f"(scope counted spent=${target.spent - target.exempt_spent:.6f}, "
                    f"outstanding=${target.outstanding:.6f}). {ending}")
                # #683 row 71: the rejecting scope's own numbers, not only
                # the global governor's envelope. #683 row 70: a settlement
                # refusal names a call that already ran and was billed.
                self._record_refusal(
                    site="task_scope", reason=reason, requested=amount,
                    scope=target.label,
                    outcome=(OVERRUN_OUTCOME if dispatched
                             else REFUSAL_OUTCOME),
                    scope_envelope={
                        "allowance": float(target.max_cost),
                        "spent": float(target.spent - target.exempt_spent),
                        "outstanding": float(target.outstanding),
                        "committed": float(committed),
                        "remaining": float(target.max_cost - committed),
                    })
                raise HarnessError(reason)

    @staticmethod
    def _scope_settle(targets, *, spent=0.0, outstanding=0.0, unknown=0.0,
                      exempt_spent=0.0):
        """Ledger-only settle onto scope ledgers: no checks, no refusal.

        The checks already ran fail-closed in the caller; this only moves
        the numbers. ``_TaskScope`` is frozen, so this writes via the same
        ``object.__setattr__`` idiom as its ``__post_init__``.
        """
        for target in targets:
            if spent:
                object.__setattr__(target, "spent", target.spent + spent)
            if exempt_spent:
                object.__setattr__(target, "exempt_spent", target.exempt_spent + exempt_spent)
            if outstanding:
                object.__setattr__(target, "outstanding",
                                   max(0.0, target.outstanding + outstanding))
            if unknown:
                object.__setattr__(target, "unknown", target.unknown + unknown)

    @contextmanager
    def task_scope(self, task_max_cost, label="task", *, allow_zero=False):
        """Bound this block of work to its own per-task ceiling.

        The dual-budget contract is "extend the one governor, not fork it", so
        a per-task cap is a scope on the SAME governor rather than a second
        class: session accounting, ``cost_by_model``, the envelope and the
        chain all keep reading one truth, and the cap simply refuses earlier.

        The yielded scope is the request's OWN ledger and its attribution
        token: spend inside the block attributes to the innermost open scope
        (pass the scope as ``scope=`` to attribute elsewhere), and every
        commit enforces each enclosing scope's allowance ANDed with the
        shared session ceiling. Exiting removes the scope from the stack so
        later work is unaffected; the scope object keeps its settled
        counters, and in-flight tokens still settle against it.
        """
        cap = finite_number(task_max_cost, "task_max_cost", 0.0)
        if cap <= 0.0 and not allow_zero:
            raise HarnessError("task_max_cost must be greater than zero")
        parents = self._task_scopes.get()
        with self._spend_lock:
            scope = _TaskScope(self, cap, label, parents=parents)
        token = self._task_scopes.set((*parents, scope))
        try:
            yield scope
        finally:
            self._task_scopes.reset(token)

    def snapshot(self):
        """Return the synchronized spend state for result envelopes.

        Dual-envelope fields appear only when a terminal reserve or a
        non-default phase is in force, so non-mission runs keep the
        historical spent/outstanding/ceiling shape.
        """
        with self._spend_lock:
            out = {
                "spent": round(float(self.spent), 6),
                "outstanding": round(float(self._outstanding), 6),
                "ceiling": round(float(self.max_cost), 6),
            }
            if self._unknown_liability > 0.0:
                out["unknown_liability"] = round(
                    float(self._unknown_liability), 6)
            if self.overruns:
                out["overruns"] = self.overruns
            if self.terminal_reserve != 0.0 or self._phase != PHASE_ATTEMPT:
                env = dual_budget_envelope(
                    self.max_cost, self.spent, self.terminal_reserve,
                    phase=self._phase, outstanding=self._outstanding)
                out["terminal_reserve"] = round(env["terminal_reserve_cost_usd"], 6)
                out["working_remaining"] = round(env["working_remaining"], 6)
                out["phase"] = env["phase"]
                out["phase_remaining"] = round(env["phase_remaining"], 6)
            return out

    def cost_by_model(self):
        """Actual session spend per model label, for per-run cost reports."""
        return dict(sorted(self._cost_by_model.items(), key=lambda kv: -kv[1]))

    def cost_by_lane(self):
        """Actual session spend per lane (#196), sorted descending by spend."""
        return dict(sorted(self._cost_by_lane.items(), key=lambda kv: -kv[1]))

    # 3
    def check_byok(self, model_id):
        """Hard block: raises for prefixes that must NEVER run (P0)."""
        for prefix in BYOK_DENYLIST_PREFIXES:
            if model_id.startswith(prefix):
                raise HarnessError(
                    f"model '{model_id}' matches BYOK denylist prefix '{prefix}'. Refusing.")

    def learned_blocked(self, model_id):
        """True if this paid org-prefix was observed routing via BYOK.

        A learned paid-provider prefix must not suppress an explicitly free
        model from that same provider: those variants have no tracked spend
        to leak. Pricing already cached from a preflight is treated the same
        way.
        """
        if (model_id in FREE_ROUTER_MODEL_IDS
                or self._pricing_cache.get(model_id) == (0.0, 0.0)):
            return False
        # An explicitly catalogued zero-rate free alias is not blocked by a
        # learned paid org prefix; the suffix alone is never a zero claim.
        try:
            from .routing_table import snapshot_price_per_token
            if snapshot_price_per_token(model_id) == (0.0, 0.0):
                return False
        except Exception:
            pass
        return any(model_id.startswith(p) for p in self._learned_byok)

    def record_byok(self, model_id):
        """Persist an observed BYOK org-prefix so future runs skip it."""
        prefix = model_id.split("/", 1)[0] + "/"
        self._learned_byok.add(prefix)
        try:
            save_byok_prefixes(self._byok_path, self._learned_byok)
        except OSError:
            pass

    def is_free(self, model_id):
        """True if the model's per-token pricing is zero (no spend to leak)."""
        pp, cp = self.fetch_pricing([model_id])[model_id]
        return pp == 0.0 and cp == 0.0

    # 1
    def assert_no_tools(self, payload, label):
        if "tools" in payload:
            raise HarnessError(
                f"payload for {label} contains a 'tools' key -- refusing to send.")

    def _fresh_fireworks_pack(self):
        """The committed Fireworks pack, or a named refusal when it is
        past its own expiry (GD-1, #1110). One freshness rule, judged at
        SERVE time as well as load time: a rate cached while the pack
        was fresh must not be served after the pack expires -- the
        cache TTL (900s) and the run-wide fetched-at stamp say nothing
        about the pack's own age, and before this cure the warm-cache
        path crossed the expiry silently (Dot's warm-cache sub-case on
        PR #1128, #69 c.7626278749)."""
        from .endpoint_pricing import load_fireworks_endpoints
        pack = load_fireworks_endpoints()
        freshness = pack.get("freshness") or {}
        if not freshness.get("fresh"):
            raise HarnessError(
                str(freshness.get("warning") or
                    "fireworks endpoints pack is stale; refusing "
                    "to price from it (GD-1, #1110). Re-verify the "
                    "rates and regenerate the pack via "
                    "audits/self/refresh_fireworks_pack.py."))
        return pack

    # 2
    def fetch_pricing(self, model_ids):
        from .fireworks import is_fireworks_model_path
        fw_pack = None
        if any(is_fireworks_model_path(m_) for m_ in model_ids):
            fw_pack = self._fresh_fireworks_pack()
        missing = [m_ for m_ in model_ids if m_ not in self._pricing_cache
                   or time.time() - self._pricing_fetched_at > self._CATALOG_TTL]
        if missing:
            fw_missing = [m_ for m_ in missing if is_fireworks_model_path(m_)]
            meta_missing = [m_ for m_ in missing if is_meta_model_id(m_)]
            direct_missing = [m_ for m_ in missing if is_direct_compat_id(m_)]
            or_missing = [m_ for m_ in missing
                          if not is_fireworks_model_path(m_)
                          and not is_meta_model_id(m_)
                          and not is_direct_compat_id(m_)]
            if fw_missing:
                # GD-1 (#1110) names ONE freshness rule for every committed
                # price record: the OpenRouter branch below fails closed on
                # a stale tiers snapshot via require_fresh_snapshot(), and
                # the Fireworks pack carries the same rule -- judged by
                # _fresh_fireworks_pack above before any rate, cached or
                # fresh, is served (census F1 at pin 520d9c00: the pack
                # was 64 days old against its own 14-day limit while
                # pricing continued).
                fw_eps = fw_pack["endpoints"]
                for mid in fw_missing:
                    if mid not in fw_eps:
                        slug = mid.rsplit("/", 1)[-1]
                        priced_but_pathless = (fw_pack.get("pathless") or {})
                        if slug in priced_but_pathless:
                            raise HarnessError(
                                f"model '{mid}' is priced in the fireworks "
                                f"endpoints pack as "
                                f"{priced_but_pathless[slug]!r} but the pack "
                                f"carries no confirmed dispatch path for it; "
                                f"confirm slug '{slug}' in "
                                f"audits/self/dogfood/fireworks-price-snapshot.md "
                                f"(a 'confirmed:' path cell) and regenerate the "
                                f"pack, or select a model that has a path.")
                        raise HarnessError(
                            f"model '{mid}' not found in fireworks endpoints pack.")
                    ep = fw_eps[mid]
                    self._pricing_cache[mid] = (ep.prompt, ep.completion)
            if meta_missing:
                # Muse ids are priced from the committed offers, never the
                # OpenRouter catalog: the direct lane must stay priced (and
                # usable) exactly when OpenRouter is unavailable or unusable.
                # An uncommitted muse- id raises here, fail closed.
                from .meta import resolve_offer as _meta_offer
                for mid in meta_missing:
                    offer = _meta_offer(mid)
                    self._pricing_cache[mid] = (offer.prompt, offer.completion)
            if direct_missing:
                # Groq/Cerebras ids are priced from the committed offers, never
                # the OpenRouter catalog: the direct lane must stay priced (and
                # usable) exactly when OpenRouter is unavailable or unusable.
                # An uncommitted groq-/cerebras- id raises here, fail closed.
                from .direct_compat import resolve_offer as _direct_offer
                for mid in direct_missing:
                    offer = _direct_offer(mid)
                    self._pricing_cache[mid] = (offer.prompt, offer.completion)
            if or_missing:
                # GD-1 (#1110): packs/tiers.snapshot.json is the single price
                # table of record for OpenRouter ids. The live catalog read
                # is demoted to the snapshot's refresh writer (`harness
                # economics --refresh-snapshot`) and cross-check; it is never
                # a runtime price source. A stale snapshot fails closed here
                # with a named refusal, and an id the snapshot does not price
                # is refused by name rather than priced live.
                from .routing_table import (StaleSnapshotError,
                                            require_fresh_snapshot,
                                            snapshot_price_per_token)
                try:
                    require_fresh_snapshot()
                except StaleSnapshotError as exc:
                    raise HarnessError(str(exc)) from exc
                for mid in or_missing:
                    if mid in FREE_ROUTER_MODEL_IDS:
                        self._pricing_cache[mid] = (0.0, 0.0)
                        continue
                    rates = snapshot_price_per_token(mid)
                    if rates is None:
                        raise HarnessError(
                            f"model '{mid}' is not priced in "
                            f"packs/tiers.snapshot.json, the price table of "
                            f"record; refusing to price it from a live "
                            f"catalog read (GD-1, #1110). Refresh or extend "
                            f"the snapshot to price it.")
                    self._pricing_cache[mid] = rates
            self._pricing_fetched_at = time.time()
        return {m_: self._pricing_cache[m_] for m_ in model_ids}

    def supports_reasoning(self, model_id):
        """Check if a model in the catalog advertises reasoning support."""
        if not model_id:
            return True
        from .fireworks import is_fireworks_model_path
        if is_fireworks_model_path(model_id):
            return True
        if is_meta_model_id(model_id):
            return True
        from .routing_table import strip_variant_suffix
        canonical = strip_variant_suffix(model_id)
        if canonical in ("openrouter/free", "openrouter/auto"):
            return False
        if self._models is None:
            return True
        by_id = {m_["id"]: m_ for m_ in self._models}
        entry = by_id.get(model_id) or by_id.get(canonical)
        if entry is None:
            return True
        supported = entry.get("supported_parameters")
        if supported is None:
            return True
        return "reasoning" in supported

    def fetch_models(self, refresh=False):
        """Live GET /models, cached per governor instance. The cache expires
        after _CATALOG_TTL so a long run picks up pricing/pool changes
        mid-run instead of trusting a stale snapshot forever (#18)."""
        stale = (self._models is None
                 or time.time() - self._models_fetched_at > self._CATALOG_TTL)
        if refresh or stale:
            try:
                self._models = self.transport.get(OPENROUTER_MODELS_URL, self.api_key,
                                                  timeout=20).get("data", [])
                self._models_fetched_at = time.time()
            except ToolCancelled:
                raise
            except ProviderSpendLimitError:
                raise
            except Exception as e:
                if self._models is not None:
                    eprint(f"[warn] model list refresh failed, using cached catalog: {e}")
                else:
                    raise HarnessError(f"could not fetch model list: {e}") from e
        return self._models

    def preflight_jev(self, input_tokens, label="jev"):
        """Preflight a TypeSafe call at its fixed input-token price.

        Dual-budget aware: attempt-phase preflight never spends into
        terminal_reserve; terminal phase may use the full remaining ceiling.
        """
        from .jev import jev_cost
        worst = jev_cost(input_tokens)
        from .config import free_preset_active, stealth_preset_active
        if stealth_preset_active() or free_preset_active():
            # Zero-spend preset: the ceiling is the MODEL-spend ceiling,
            # hard-zeroed by the preset itself. Jev is verifier spend on
            # its own account, recorded in the ledger at the call site --
            # not model spend. Testing it against $0 makes a keyed Jev
            # unusable alongside every zero-cost model, the exact
            # composition (free stealth models, Jev as verifier) the
            # preset exists to serve. Other configurations keep the
            # ceiling test below.
            return worst
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            if self.spent + self._outstanding + worst > ceiling:
                reason = (
                    f"Jev worst-case ${worst:.6f} for {label} exceeds remaining "
                    f"budget ${self.remaining():.6f} "
                    f"(phase={self._phase}, ceiling=${ceiling:.6f}); refusing.")
                self._record_refusal(site="jev_preflight", reason=reason,
                                     requested=worst, label=label)
                raise HarnessError(reason)
            self._refuse_over_scope(
                self._scope_targets(self._resolve_scope(None)), worst,
                f"Jev worst-case for {label}")
        return worst

    def _fence_decision(self, model_id):
        """The #1108 tier-fence decision for one candidate model.

        Returns ``(multiplier, approver, refusal)``: the model's
        multiplier against the committed price record (None when no
        record governs it), the approver that admits it (None when no
        cover was needed), and the named refusal reason (None when the
        dispatch may proceed). One source for both the preflight fence
        and the receipt fields stamped on the dispatch's ledger row, so
        the two can never disagree about why a model ran.
        """
        if self._price_record is None:
            return None, None, None
        from .spend_approval import (FENCE_LINE, OWNER_LINE,
                                     canonical_model_id,
                                     find_covering_approval,
                                     multiplier_status, record_freshness)
        table = self._price_record.get("price_table") or {}
        status, mult = multiplier_status(model_id, table)
        if status == "free":
            return 0.0, None, None
        if status == "not_governed":
            return None, None, None
        canonical = canonical_model_id(model_id)
        fresh = record_freshness(self._price_record)
        if not fresh["ok"]:
            return mult, None, (
                f"tier fence: the committed price record is stale "
                f"(captured {fresh['captured_at'] or 'unknown'}, "
                f"{fresh['warning']}); refusing '{model_id}' fail-closed "
                f"until the snapshot is refreshed")
        if status == "unpriced":
            return None, None, (
                f"tier fence: model '{canonical}' is not priced in the "
                f"committed price record; failing closed")
        if mult <= FENCE_LINE:
            return mult, None, None
        cover = find_covering_approval(
            self._spend_approvals, canonical, mult)
        if cover is not None and mult <= OWNER_LINE:
            return mult, cover["approver"], None
        if self._owner_tier:
            return mult, "owner_tier", None
        if mult > OWNER_LINE:
            return mult, None, (
                f"tier fence: model '{canonical}' multiplier {mult:.2f}x "
                f"vs the price record exceeds the {OWNER_LINE:g}x owner "
                f"line; only an owner-tier session (owner_tier) admits "
                f"it; refusing pre-spend")
        return mult, None, (
            f"tier fence: model '{canonical}' multiplier {mult:.2f}x vs "
            f"the price record exceeds {FENCE_LINE:g}x with no verified "
            f"approval covering it; refusing pre-spend")

    def price_multiplier(self, model_id):
        """The model's multiplier vs the price record, or None when no
        record governs it (no record wired, or a route with its own
        committed record). 0.0 for $0 models."""
        if self._price_record is None:
            return None
        from .spend_approval import multiplier_status
        _status, mult = multiplier_status(
            model_id, self._price_record.get("price_table") or {})
        return mult

    def receipt_fields(self, model_id, lane):
        """The #1108 receipt fields for one automatic dispatch's ledger
        row: the model's multiplier vs the price record and who approved
        the dispatch -- the covering approval's approver, ``owner_tier``
        when the owner's session flag admitted it, or the honest
        ``automatic:<lane>`` when no human approved anything. The row's
        receipt id is stamped by the ledger itself (its own chain hash).

        The decision is the one captured at admission (preflight) when
        this governor admitted the model: the fence's inputs are
        time-sensitive (an approval can expire while the provider
        request runs), and re-deciding at receipt time would record the
        re-decision's outcome -- a refusal, discarded here -- instead of
        the admission that actually let the call through (patrol P2,
        PR #1113). A governor that never preflighted the model computes
        the decision on the spot, as before.
        """
        admitted = self._fence_admissions.get(model_id)
        if admitted is not None:
            mult, approver = admitted
        else:
            mult, approver, _refusal = self._fence_decision(model_id)
        return {"multiplier": mult,
                "approver": approver or f"automatic:{lane}"}

    def preflight(self, prompt_text, calls):
        """calls = [(label, model, max_tokens, extra_input)] -> (total, breakdown).

        Worst-case: every call maxes its max_tokens. extra_input accounts for
        tokens a later call consumes beyond the base prompt (e.g. the judge
        reading panel outputs). The estimate is checked against the *remaining*
        phase ceiling (attempt ceiling excludes terminal_reserve), so a later
        rotation cannot spend through an earlier call's budget or into the
        terminal reserve. Callers should include every bounded replacement they
        may try in ``calls``.
        """
        if not calls:
            # Pre-guard kept for clarity: an empty call list costs nothing.
            return 0.0, []
        if self._price_record is not None:
            # #1108 tier fence: every candidate is judged against the
            # committed price record BEFORE any pricing or dispatch --
            # above the fence line with no verified approval covering it,
            # a stale record, or a model the record does not price all
            # refuse pre-spend with the named reason.
            seen = set()
            for _label, _model, _max_tokens, _extra in calls:
                if _model in seen:
                    continue
                seen.add(_model)
                _mult, _approver, refusal = self._fence_decision(_model)
                if refusal is not None:
                    self._record_refusal(site="tier_fence", reason=refusal,
                                         label=_label)
                    raise HarnessError(refusal)
                self._fence_admissions[_model] = (_mult, _approver)
        models = [m_ for _, m_, _, _ in calls]
        # Stealth preset gates (config.assert_stealth_gate): under
        # HARNESS_MODEL_PRESET=stealth every preflighted model must be a
        # qualifying stealth/alpha $0 model, and the priced worst case
        # below must come out at exactly $0 -- any nonzero estimate is
        # refused here, before dispatch, whatever the budget ceiling is.
        from .config import (assert_free_gate, assert_stealth_gate,
                             free_preset_active, stealth_preset_active)
        _stealth = stealth_preset_active()
        _free_opt = free_preset_active()
        if _stealth:
            for m_ in models:
                assert_stealth_gate(m_)
        if _free_opt:
            for m_ in models:
                assert_free_gate(m_)
        pricing = self.fetch_pricing(models)
        prompt_tokens = estimate_prompt_tokens(prompt_text)
        total = 0.0
        breakdown = []
        for label, model, max_tokens, extra in calls:
            pp, cp = pricing[model]
            cost = (prompt_tokens + extra) * pp + max_tokens * cp
            breakdown.append((label, model, cost))
            total += cost
        if (_stealth or _free_opt) and total > 0.0:
            reason = (
                f"zero-spend preset refuses preflight: worst-case "
                f"estimate ${total:.6f} is not $0")
            # Recorded under the spend lock, like every other refusal
            # in this class: the trace row is governor state.
            with self._spend_lock:
                self._record_refusal(site="preflight", reason=reason,
                                     requested=total)
            raise HarnessError(reason)
        if _stealth or _free_opt:
            # The $0 test above is the preset's fence for model calls:
            # total is exactly $0 here. The ceiling test below compares
            # against a ceiling the preset hard-zeroed, with `spent`
            # carrying Jev verifier spend -- so it would refuse every
            # $0 model call after the first Jev evaluation. Verifier
            # spend is not model spend; skip the ceiling test under a
            # zero-spend preset.
            return total, breakdown
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            if self.spent + self._outstanding + total > ceiling:
                if (self._phase == PHASE_ATTEMPT
                        and self.terminal_reserve > 0.0):
                    reason = (
                        f"worst-case estimate ${total:.6f} would eat "
                        f"terminal_reserve ${self.terminal_reserve:.6f}; "
                        f"attempt working remaining is ${self.remaining():.6f}. "
                        f"Refusing.")
                else:
                    reason = (
                        f"worst-case estimate "
                        f"${self.spent + self._outstanding + total:.6f} "
                        f"exceeds remaining ceiling ${ceiling:.6f} "
                        f"(outstanding reservations: ${self._outstanding:.6f}; "
                        f"phase={self._phase}). Refusing.")
                self._record_refusal(site="preflight", reason=reason,
                                     requested=total)
                raise HarnessError(reason)
            self._refuse_over_scope(
                self._scope_targets(self._resolve_scope(None)), total,
                "worst-case estimate")
        return total, breakdown

    # 4b
    def reserve(self, amount, label, scope=None):
        """Atomically reserve worst-case spend for an in-flight call.

        Parallel dispatch (the DAG executor) cannot rely on per-call
        preflight alone: W workers can each preflight against the full
        remaining ceiling before any of them records, and the billed sum
        overspends. A reservation is real liability: ``spent +
        outstanding + new`` must stay under the ceiling or the reserve is
        refused, and every preflight sees outstanding reservations.
        Returns a reservation token for :meth:`reconcile`.

        ``scope`` attributes the reservation to one request's own ledger:
        an explicit scope wins, otherwise the innermost open scope. The
        reservation must fit BOTH the shared session ceiling AND every
        attributed scope's own ``max_cost`` allowance, so unrelated
        concurrent spending consumes shared capacity without being charged
        against another request's individual allowance. Existing callers
        pass nothing and keep innermost attribution.

        The returned token snapshots the attributed target scopes, so a
        later :meth:`reconcile` (or :meth:`reclassify_unknown`) settles the
        liability against the scopes charged here even when the bound scope
        already exited. The token stays a plain tuple ``(label, amount,
        bound, targets)``; readers must tolerate 2- and 3-tuples built by
        hand (no snapshot) via :meth:`_token_targets`.
        """
        amount = finite_number(amount or 0.0, "reservation", 0.0)
        from .config import free_preset_active, stealth_preset_active
        _preset_zero = stealth_preset_active() or free_preset_active()
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            if not _preset_zero and self.spent + self._outstanding + amount > ceiling:
                if (self._phase == PHASE_ATTEMPT
                        and self.terminal_reserve > 0.0):
                    reason = (
                        f"reservation ${amount:.6f} ({label}) would eat "
                        f"terminal_reserve ${self.terminal_reserve:.6f}; "
                        f"attempt working remaining is ${self.remaining():.6f}. "
                        f"Refusing.")
                else:
                    reason = (
                        f"reservation ${amount:.6f} would put spent+outstanding "
                        f"at ${self.spent + self._outstanding + amount:.6f}, over "
                        f"ceiling ${ceiling:.6f} "
                        f"(${self.remaining():.6f} still unreserved; "
                        f"phase={self._phase}). Refusing.")
                self._record_refusal(site="reserve", reason=reason,
                                     requested=amount, label=label)
                raise HarnessError(reason)
            bound = self._resolve_scope(scope)
            targets = self._scope_targets(bound)
            self._refuse_over_scope(targets, amount, f"reservation ({label})")
            self._outstanding += amount
            self._scope_settle(targets, outstanding=amount)
            token = (label, amount, bound, tuple(targets))
            self._reservations.append(token)
            return token

    def _assert_route_local_capacity(self, amount, label):
        """Under the spend lock, include every outstanding same-provider token.

        Unknown reservations carry a suffixed model label, still classified by
        provider prefix. Count these once, not also via Meta's mirror counter.
        """
        if is_meta_model_id(label):
            predicate, budget, spent, name = is_meta_model_id, self.meta_budget_usd, self.meta_spent(), "Meta"
        elif is_fireworks_model_path(label):
            predicate, budget, spent, name = is_fireworks_model_path, self.fireworks_budget_usd, self.fireworks_spent(), "Fireworks"
        else:
            return
        held = sum(token[1] for token in self._reservations if predicate(token[0]))
        if spent + held + amount > budget:
            raise HarnessError(f"{name} spend ${spent+held+amount:.6f} includes in-flight or unknown liability and exceeds local budget ${budget:.6f}")

    def reserve_route(self, amount, label, scope=None):
        """Reserve a chat route atomically against shared and provider-local caps."""
        amount = finite_number(amount, "reservation", 0.0)
        with self._spend_lock:
            self._assert_route_local_capacity(amount, label)
            return self.reserve(amount, label, scope=scope)

    def retain_unknown(self, amount, label, scope=None):
        """Keep conservative liability after dispatch loses its usage reply.

        A provider may have accepted and billed the request. This cannot be a
        normal ceiling-checked reservation because dispatch already happened;
        retain the amount even if it puts the run over budget so every later
        preflight sees the unresolved liability and refuses further spend.

        ``scope`` attributes the liability to one request's own ledger
        (explicit scope, else innermost); the session-wide liability is
        always retained too. There is no ceiling check -- dispatch happened.
        """
        amount = finite_number(amount or 0.0, "unknown liability", 0.0)
        if amount <= 0.0:
            return 0.0
        with self._spend_lock:
            self._outstanding += amount
            self._unknown_liability += amount
            if is_meta_model_id(label):
                self._meta_unknown_liability += amount
            bound = self._resolve_scope(scope)
            targets = self._scope_targets(bound)
            self._scope_settle(targets, outstanding=amount, unknown=amount)
            self._reservations.append(
                (f"{label} (usage unknown)", amount, bound, tuple(targets)))
        return amount

    def release(self, token):
        """Release a reservation without booking spend (failed/zero call).

        Removes the outstanding liability and restores the reservation's
        scope snapshots. It records no actual cost and no model label.
        """
        with self._spend_lock:
            try:
                self._reservations.remove(token)
            except ValueError:
                raise HarnessError(
                    "release of an unknown reservation token") from None
            self._outstanding = max(0.0, self._outstanding - token[1])
            origin = (token[2] if isinstance(token, tuple) and len(token) > 2
                      else self._resolve_scope(None))
            targets = self._token_targets(
                token, self._scope_targets(origin))
            self._scope_settle(targets, outstanding=-token[1])
            return token[1]

    def reclassify_unknown(self, token):
        """Convert an existing dispatch reservation into unknown liability.

        This is the atomic form for callers that reserved before dispatch. The
        amount stays outstanding, but it is surfaced separately so snapshots
        and later budget decisions can identify unresolved provider usage.
        The token's own scope ledger surfaces it too, so the request that
        reserved the liability keeps seeing it. The unknown lands on the
        reservation's snapshot scopes (see :meth:`reserve`), never on
        whatever scopes happen to be open now.
        """
        with self._spend_lock:
            try:
                index = self._reservations.index(token)
            except ValueError:
                raise HarnessError(
                    "reclassify of an unknown reservation token") from None
            amount = token[1]
            label = token[0]
            bound = (token[2] if isinstance(token, tuple) and len(token) > 2
                     else None)
            targets = self._token_targets(
                token, self._scope_targets(bound))
            self._reservations[index] = (
                (f"{label} (usage unknown)", amount, bound,
                 tuple(targets))
                if isinstance(token, tuple) and len(token) > 3
                else (f"{label} (usage unknown)", amount, bound))
            self._unknown_liability += amount
            if is_meta_model_id(label):
                self._meta_unknown_liability += amount
            self._scope_settle(targets, unknown=amount)
            return amount

    def reconcile(self, token, actual, lane="apply", scope=None):
        """Settle a reservation: release the worst-case liability, record
        the billed actual. The reservation is released even when ``actual``
        would fail the ceiling check (the liability was already counted).

        The release always replays the token's own reservation snapshot
        (the scopes charged at :meth:`reserve` time), so an exited scope's
        own ledger is cleared and unrelated open scopes are never touched.
        ``scope`` overrides only where the billed actual lands; otherwise
        the spend settles on the token's own scope (explicit scope at
        reserve time, else the innermost open scope then) plus every scope
        outside it.
        """
        with self._spend_lock:
            try:
                self._reservations.remove(token)
            except ValueError:
                raise HarnessError(
                    "reconcile of an unknown reservation token") from None
            self._outstanding = max(0.0, self._outstanding - token[1])
            if isinstance(token, tuple) and len(token) > 2:
                origin = token[2]
            else:
                origin = self._resolve_scope(None)
            release_targets = self._token_targets(
                token, self._scope_targets(origin))
            self._scope_settle(release_targets, outstanding=-token[1])
            if scope is not None:
                spend_targets = self._scope_targets(
                    self._resolve_scope(scope))
            else:
                spend_targets = release_targets
            targets = spend_targets
        label = token[0]
        try:
            actual_f = finite_number(actual or 0.0, "reported cost", 0.0)
        except HarnessError:
            raise HarnessError(f"invalid reported cost {actual!r} (after '{label}').") from None
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            from .config import free_preset_active, stealth_preset_active
            _preset_zero = (stealth_preset_active()
                            or free_preset_active())
            # A zero settlement can never breach a ceiling (even one already
            # exceeded by a booked overrun), so it is never refused.
            if not _preset_zero and actual_f > 0.0 and self.spent + actual_f > ceiling:
                if (self._phase == PHASE_ATTEMPT
                        and self.terminal_reserve > 0.0):
                    raise HarnessError(
                        f"actual running cost ${self.spent + actual_f:.6f} would "
                        f"exceed ceiling ${ceiling:.6f} by eating terminal_reserve "
                        f"${self.terminal_reserve:.6f} (after '{label}'). Aborting.")
                raise HarnessError(
                    f"actual running cost ${self.spent + actual_f:.6f} would exceed ceiling "
                    f"${ceiling:.6f} (after '{label}'; phase={self._phase}). Aborting.")
            if actual_f > 0.0 and not _preset_zero:
                self._refuse_over_scope(targets, actual_f,
                                        f"actual running cost (after '{label}')",
                                        count_outstanding=False,
                                        ending="Aborting.", dispatched=True)
            self.spent += actual_f
            self._scope_settle(targets, spent=actual_f)
            self._cost_by_model[label] = (self._cost_by_model.get(label, 0.0) + actual_f)
            lane_key = str(lane or "apply")
            self._cost_by_lane[lane_key] = (
                self._cost_by_lane.get(lane_key, 0.0) + actual_f)

    def settle_billed_reservation(self, token, actual, lane="apply"):
        """Atomically settle a chat route's reserved and already billed usage.

        Unlike reconcile's general contract, retain a provider charge even
        when it exceeds its cap, and report that overrun to the caller.
        The reservation's original scope snapshot owns the settlement.
        """
        actual = finite_number(actual, "reported cost", 0.0)
        with self._spend_lock:
            if token not in self._reservations:
                raise HarnessError("settlement of an unknown reservation token")
            label = token[0]
            bound = token[2] if len(token) > 2 else None
            targets = self._token_targets(token, self._scope_targets(bound))
            # Hold the outer lock while releasing the reservation and booking
            # the charge, so another worker cannot spend the released budget
            # before the actual charge replaces it.
            self.reconcile(token, 0.0, lane=lane)
            breach = None
            if actual > 0.0:
                from .config import free_preset_active, stealth_preset_active
                if free_preset_active() or stealth_preset_active():
                    breach = HarnessError("provider charged a zero-spend request")
                elif self.spent + self._outstanding + actual > self._phase_ceiling():
                    breach = HarnessError(
                        f"billed route cost ${actual:.6f} exceeds the remaining ceiling")
                else:
                    try:
                        self._assert_route_local_capacity(actual, label)
                        self._refuse_over_scope(
                            targets, actual, "billed route cost",
                            ending="Aborting.", dispatched=True)
                    except HarnessError as exc:
                        breach = exc
            self.spent += actual
            self._scope_settle(targets, spent=actual)
            self._cost_by_model[label] = self._cost_by_model.get(label, 0.0) + actual
            lane_key = str(lane or "apply")
            self._cost_by_lane[lane_key] = self._cost_by_lane.get(lane_key, 0.0) + actual
            if breach is not None:
                self.overruns += 1
                breach.known_cost = actual
                breach.cost_accounted = True
                self._record_refusal(site="direct_settlement", reason=str(breach),
                                     requested=actual, label=label,
                                     outcome=OVERRUN_OUTCOME)
                raise breach

    def record_overrun(self, cost, label, lane="apply"):
        """Book a billed amount that no longer fits the ceiling.

        The provider already charged it, so ``spent`` must reflect it even
        though :meth:`reconcile`/:meth:`record_actual` refuse to cross the
        ceiling. Counted in ``overruns`` so the breach is visible, and the
        next preflight sees the true (over-ceiling) spend and refuses.
        """
        actual = finite_number(cost or 0.0, "reported cost", 0.0)
        with self._spend_lock:
            self.spent += actual
            self.overruns += 1
            self._scope_settle(
                self._scope_targets(self._resolve_scope(None)), spent=actual)
            self._cost_by_model[label] = (
                self._cost_by_model.get(label, 0.0) + actual)
            lane_key = str(lane or "apply")
            self._cost_by_lane[lane_key] = (
                self._cost_by_lane.get(lane_key, 0.0) + actual)

    @property
    def outstanding(self):
        """Worst-case liability currently reserved by in-flight calls."""
        return self._outstanding

    def remaining(self):
        """The budget this run can still commit under the current phase, in dollars.

        ``spent`` and outstanding reservations both count, because a
        reservation is real liability. Attempt phase additionally excludes
        ``terminal_reserve`` (dual envelope); terminal phase may still spend
        the reserve. This is the ONE accessor for "what can this run still
        afford", so a lane that bounds a dispatch by the remaining budget
        (the DAG reserver) does not re-derive the arithmetic from three
        public fields. Open scopes narrow it further: the answer is the
        minimum of the session line and every open scope's own headroom
        (min-over-stack), so one request's spending never reads as another
        request's remaining allowance.
        """
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            headroom = ceiling - (self.spent + self._outstanding)
            for scope in self._task_scopes.get():
                scope_room = scope.max_cost - (scope.spent - scope.exempt_spent) - scope.outstanding
                if scope_room < headroom:
                    headroom = scope_room
            return max(0.0, headroom)

    def fireworks_spent(self):
        """Recorded spend on Fireworks labels (see is_fireworks_model_path)."""
        with self._spend_lock:
            return sum(v for k, v in self._cost_by_model.items()
                       if is_fireworks_model_path(k))

    def assert_fireworks_budget(self, amount, label):
        """Refuse a Fireworks call whose worst case would pass the local cap.

        Called before dispatch with the worst-case estimate, so a call that
        cannot fit is never sent. A cap of zero refuses every Fireworks call.
        """
        projected = self.fireworks_spent() + float(amount)
        if projected > self.fireworks_budget_usd:
            raise HarnessError(
                f"Fireworks spend ${projected:.6f} would exceed the local budget "
                f"${self.fireworks_budget_usd:.6f} (HARNESS_FIREWORKS_BUDGET_USD) "
                f"for '{label}'; refusing to send.")

    def meta_spent(self):
        """Recorded spend on Meta labels (see is_meta_model_id)."""
        with self._spend_lock:
            return sum(v for k, v in self._cost_by_model.items()
                       if is_meta_model_id(k))

    def meta_unknown_liability(self):
        """Unresolved Meta-attributed unknown liability (#449 P2).

        Retained by retain_unknown when a Meta dispatch loses its usage
        reply; counted by both Meta-budget projections so a later Meta
        call cannot pass the local cap on top of an unknown-cost refusal.
        """
        with self._spend_lock:
            return self._meta_unknown_liability

    def assert_meta_budget(self, amount, label):
        """Refuse a Meta call whose worst case would pass the local cap.

        Called before dispatch with the worst-case estimate, so a call that
        cannot fit is never sent. A cap of zero refuses every Meta call.
        Unresolved Meta unknown liability counts against the cap (#449 P2).
        """
        projected = (self.meta_spent() + self.meta_unknown_liability()
                     + float(amount))
        if projected > self.meta_budget_usd:
            raise HarnessError(
                f"Meta spend ${projected:.6f} would exceed the local budget "
                f"${self.meta_budget_usd:.6f} (HARNESS_META_BUDGET_USD) "
                f"for '{label}'; refusing to send.")

    # 5
    def record_actual(self, cost, label, lane="apply", scope=None):
        """Record a billable response without ever moving ``spent`` over the
        phase ceiling (attempt ceiling excludes terminal_reserve).

        ``scope`` attributes the spend to one request's own ledger
        (explicit scope, else innermost): the actual must fit BOTH the
        shared session ceiling AND every attributed scope's own allowance.
        """
        try:
            actual = finite_number(cost or 0.0, "reported cost", 0.0)
        except HarnessError:
            raise HarnessError(f"invalid reported cost {cost!r} (after '{label}').") from None
        with self._spend_lock:
            ceiling = self._phase_ceiling()
            if is_fireworks_model_path(label) and actual > 0.0:
                projected = self.fireworks_spent() + actual
                if projected > self.fireworks_budget_usd:
                    raise HarnessError(
                        f"Fireworks spend ${projected:.6f} would exceed the local "
                        f"budget ${self.fireworks_budget_usd:.6f} after '{label}'. "
                        "Aborting.")
            if is_meta_model_id(label) and actual > 0.0:
                projected = (self.meta_spent()
                             + self._meta_unknown_liability + actual)
                if projected > self.meta_budget_usd:
                    raise HarnessError(
                        f"Meta spend ${projected:.6f} would exceed the local "
                        f"budget ${self.meta_budget_usd:.6f} after '{label}'. "
                        "Aborting.")
            from .config import free_preset_active, stealth_preset_active
            _preset_zero = (stealth_preset_active()
                            or free_preset_active())
            if not _preset_zero and actual > 0.0 and self.spent + self._outstanding + actual > ceiling:
                if (self._phase == PHASE_ATTEMPT
                        and self.terminal_reserve > 0.0):
                    reason = (
                        f"actual running cost "
                        f"${self.spent + self._outstanding + actual:.6f} "
                        f"would exceed ceiling ${ceiling:.6f} by eating terminal_reserve "
                        f"${self.terminal_reserve:.6f} (after '{label}'). Aborting.")
                else:
                    reason = (
                        f"actual running cost "
                        f"${self.spent + self._outstanding + actual:.6f} "
                        f"would exceed ceiling ${ceiling:.6f} "
                        f"(outstanding reservations: ${self._outstanding:.6f}; "
                        f"after '{label}'; phase={self._phase}). Aborting.")
                self._record_refusal(site="record_actual", reason=reason,
                                     requested=actual, label=label,
                                     outcome=OVERRUN_OUTCOME)
                raise HarnessError(reason)
            bound = self._resolve_scope(scope)
            targets = self._scope_targets(bound)
            if actual > 0.0 and not _preset_zero:
                self._refuse_over_scope(targets, actual,
                                        f"actual running cost (after '{label}')",
                                        ending="Aborting.", dispatched=True)
            self.spent += actual
            # Existing zero-spend preset explicitly exempts verifier charges
            # from model-budget admission. Keep those actual bills visible in
            # scope.spent without letting them consume its zero model ceiling.
            self._scope_settle(targets, spent=actual,
                               exempt_spent=actual if _preset_zero else 0.0)
            self._cost_by_model[label] = (self._cost_by_model.get(label, 0.0) + actual)
            lane_key = str(lane or "apply")
            self._cost_by_lane[lane_key] = (
                self._cost_by_lane.get(lane_key, 0.0) + actual)


# ------------------------- live discovery -------------------------

@dataclass(frozen=True, eq=False)
class _TaskScope:
    """The record a :meth:`SpendGovernor.task_scope` block carries.

    Deliberately NOT a governor: it holds no transport and no pricing of
    its own. It remembers where the task started, what it is allowed to
    spend, and -- per-request attribution (#345) -- its OWN ledger:
    ``spent``/``outstanding``/``unknown`` count only what was attributed to
    this scope (explicitly or as the innermost open scope), so unrelated
    concurrent spending consumes shared capacity without being charged
    against this scope's individual allowance.
    """

    governor: "SpendGovernor"
    max_cost: float
    label: str
    # Where the session stood when this task began: the task's allowance is
    # independent of what the session already spent before it.
    baseline: float = dataclass_field(default=0.0)
    # This request's own ledger (attributed spend only; see above).
    spent: float = dataclass_field(default=0.0)
    outstanding: float = dataclass_field(default=0.0)
    unknown: float = dataclass_field(default=0.0)
    exempt_spent: float = dataclass_field(default=0.0)
    # Context-bound ancestry is fixed when the scope opens, even if a sibling
    # opens or closes concurrently. Identity equality distinguishes same-name
    # same-budget independent tasks and their reservation tokens.
    parents: tuple = dataclass_field(default=(), repr=False)

    def __post_init__(self):
        if self.baseline == 0.0 and self.governor is not None:
            object.__setattr__(self, "baseline", self.governor.spent)


class NodeReserver:
    """Cost-liability seam for parallel DAG dispatch (MR-6 verdict): each
    node's worst case is reserved before dispatch and reconciled against the
    billed actual, so W concurrent preflights can never overspend the shared
    ceiling.

    The amount is the node's OWN worst case, read from its plan route:

    * a declared route ceiling is used verbatim -- including a $0.00
      free-tier ceiling, which is a real ceiling (every rung on that ladder
      bills $0.00). Passing $0.00 as a request's ``task_max_cost`` is
      deliberately suppressed by :func:`harness.waist.node_apply_kwargs`
      (a zero task budget would refuse the escalation ladder), so reading
      the route's declared ceiling *here* is what keeps a free node
      reserving $0.00 instead of the nominal default;
    * a node with no declared ceiling falls back to ``default_amount``,
      itself bounded by ``run_ceiling`` -- the budget the lane is really
      running under. An unrelated default ($0.10) larger than the run
      ceiling ($0.05) used to refuse every node before any work, free nodes
      included: a fallback is only ever a bound, so it is capped by the
      run's own ceiling rather than trusted as a cost.
    * the reservation is never more than what the run can still afford, and
      an amount larger than that remaining budget is REFUSED rather than
      trimmed to fit: trimming would let a call that may bill its full
      ceiling dispatch while only part of it is reserved, and the overspend
      would surface at reconcile time -- after the money was spent.
      Fail-closed means refuse before dispatch (MR-6).
    """

    def __init__(self, governor, node_routes, default_amount,
                 route_kwargs_fn=None, run_ceiling=None):
        self.governor = governor
        self.node_routes = node_routes or {}
        self._route_kwargs_fn = route_kwargs_fn
        ceiling = run_ceiling
        if ceiling is None:
            ceiling = getattr(governor, "max_cost", None)
        ceiling = _dollar_amount(ceiling)
        fallback = _dollar_amount(default_amount)
        if fallback is not None and ceiling is not None:
            fallback = min(fallback, ceiling)
        self.run_ceiling = ceiling
        self.default_amount = fallback

    def declared_ceiling(self, node):
        """This node's own worst case from its plan route, or None.

        A route's cost ceiling is the tier ceiling the planner computed, so
        $0.00 is returned as $0.00 (free tier) and is NOT confused with
        "unknown". Routes the plan never classified (or a lane running an
        unplanned node) return None and fall back to ``default_amount``.
        """
        detail = self.node_routes.get(node.node_id)
        route = detail.get("route") if isinstance(detail, dict) else None
        if isinstance(route, dict):
            declared = _dollar_amount(route.get("cost_ceiling"))
            if declared is not None:
                return declared
        if self._route_kwargs_fn is not None:
            kwargs = self._route_kwargs_fn(detail) or {}
            if "task_max_cost" in kwargs:
                return _dollar_amount(kwargs.get("task_max_cost"))
        return None

    def reserve(self, node):
        amount = self.declared_ceiling(node)
        reason = "planned route ceiling"
        if amount is None:
            amount = self.default_amount
            reason = "fallback bound"
        if amount is None:
            # No route and no usable nominal bound (a test fake engine): the
            # reservation is zero and the governor's own ceiling check at
            # preflight/reconcile stays the gate.
            amount = 0.0
        remaining = _dollar_amount(self.remaining())
        if remaining is not None and amount > remaining:
            ceiling = "?" if self.run_ceiling is None else f"${self.run_ceiling:.6f}"
            raise HarnessError(
                f"node '{node.node_id}' worst case ${amount:.6f} ({reason}) does not "
                f"fit the ${remaining:.6f} this run can still afford (ceiling "
                f"{ceiling}). Refusing to dispatch it.")
        return self.governor.reserve(amount, node.node_id)

    def remaining(self):
        """What this run can still commit, or None if the governor cannot say."""
        remaining = getattr(self.governor, "remaining", None)
        if callable(remaining):
            return remaining()
        return None

    def reconcile(self, token, actual):
        self.governor.reconcile(token, actual)


def _dollar_amount(value):
    """``value`` as a non-negative finite dollar amount, or None.

    Advisory boundary: a caller (or a test fake) may hand over something
    that is not a number at all, which is "unknown", never "zero" and never
    a crash -- the governor's ceiling check remains the gate either way.
    """
    try:
        return finite_number(value, "amount", 0.0)
    except HarnessError:
        return None


def _is_free_model(m):
    p = m.get("pricing", {})
    return str(p.get("prompt")) == "0" and str(p.get("completion")) == "0"


def discover_free_models(transport, api_key, prefer=None, limit=40):
    """Return the ordered list of free model ids, curated preference first.

    prefer is an ordered list of ids to rank highest; other free models are
    appended after. Any prefer entry that is no longer free/existing is
    dropped. Sorted by name for a stable tail.
    """
    gov = SpendGovernor(transport, api_key)
    models = gov.fetch_models()
    free = [m_["id"] for m_ in (models or []) if _is_free_model(m_)]
    free_set = set(free)
    ordered = []
    for pid in (prefer or []):
        if pid in free_set and pid not in ordered:
            ordered.append(pid)
    for mid in sorted(free):
        if mid not in ordered:
            ordered.append(mid)
    return ordered[:limit]
