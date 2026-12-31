"""Apply-engine internals: per-round flow, consent, rotation, escalation.

One owner for the engine's round machinery -- billing, the edit loop,
consent offer/renewal, judge context, candidate selection, the attempt
round, honest deferrals, diff merge, and the escalation ladder. Methods
here are mixed into :class:`harness.apply.ApplyEngine` verbatim, so every
call site and test keeps its shape; apply.py owns the lifecycle surface
(construction, apply_edit entry, batch dispatch) and this module owns the
per-round flow. Prompt text stays in :mod:`harness.prompts`; filesystem
and gate-execution policy stays in :mod:`harness.filesafety` and
:mod:`harness.apply_gate`.
"""
from .apply_state import request_cost, request_committed
from .apply_state import AttemptOutcome, RunState
from .prompts import (
    CAPABILITY_MARKER,
    _extract_file_content, _parse_ready, _apply_unified_diff,
    screen_non_candidate_response,
)
from .results import (_defer_result, _http_error, _round_entry,
                       model_envelope)
from .chat import (
    chat_routed, extract_content_and_cost, _extract_json,
    REASONING_FALLBACK_PREFIX, _reported_cost, _chat_reservation_slots,
    record_lane_actual, route_unknown_evidence,
)
from . import events as _events
from .consent import probe_consent, consent_renew
from .errors import HarnessError, ToolCancelled
from .ledger import require_intact_chain
from .token_budget import USAGE_ACTUAL, USAGE_UNAVAILABLE
from .output import eprint
from .prompts import build_apply_prompt, consent_mechanics_text
from .tokens import estimate_prompt_tokens
from .decision_trace import DecisionTrace
from .escalation import (EscalationDriver, _annotate_escalation,
                         jev_escalation_directive)


def _counted_jev_component(jev_worst, settings):
    """The Jev verification price counted against the task's spend cap.

    Under a zero-spend preset (stealth/free) the task cap is the
    MODEL-spend ceiling, hard-forced to zero by the preset itself
    (config: "the model-spend ceilings are zero whatever the config
    says"). The Jev component is verifier spend, not model spend;
    folding it into the candidate's worst case makes a keyed Jev
    inadmissible alongside every zero-cost model -- the exact
    composition (free stealth models, Jev as verifier) the preset
    exists to serve. The component is still computed and recorded on
    the preflight record; only the exclusion test ignores it under a
    zero-spend preset. Every other configuration counts the full
    worst case, as before.
    """
    if jev_worst and settings is not None:
        from .config import free_preset_active, stealth_preset_active
        if stealth_preset_active(settings) or free_preset_active(settings):
            return 0.0
    return jev_worst

VERIFY_FEEDBACK_CHARS = 6000

#: #472: the routed call's candidate pool (as it stood before the call, plus
#: the order the engine will try it in) and one row per attempt it made. Both
#: live in the trace family `harness/decision_trace.py` already owns.
CANDIDATES_EVENT = "routing.candidates"
ATTEMPT_EVENT = "routing.attempt"


class ApplyEngineMixin:
    """Mixin: the apply engine's per-round machinery (see module docstring)."""

    @staticmethod
    def _attach_envelopes(result, state):
        """Keep the shared structural + model-selection (MS) envelopes on
        every apply terminal -- one seam, both envelopes."""
        if isinstance(result, dict):
            if state.structural is not None:
                result.setdefault("structural", state.structural)
            rounds = result.get("rounds") or state.rounds
            result.update(model_envelope(
                model_requested=state.model_requested,
                model_observed=[r.get("model") for r in rounds
                                if isinstance(r, dict)]))
        return result

    def _route_trace(self):
        """The engine's one trace writer, or None when none was supplied."""
        return getattr(self, "trace", None)

    def _record_candidates(self, req, pool_order, candidates, configured=None):
        """Persist this call's candidate pool and its order (#472).

        ``pool_order`` is the pool as it stood *before* ordering (the caller's
        configured pool, or the order the caller supplied); ``candidates`` is
        the sequence the engine will actually try. Nothing is invented here:
        the rank is the position the router handed over, so a reader compares
        intended order against the attempt rows instead of trusting a summary.
        """
        trace = self._route_trace()
        task_id = getattr(req, "task_id", None)
        if trace is None or not task_id:
            return
        configured = list(configured if configured is not None
                          else pool_order or [])
        payload = {
            "lane": "apply",
            "primary": getattr(req, "model", None),
            "informed_order": req.profiles is not None,
            "configured_pool": configured,
            "pool": [{"rank": index + 1, "model": model}
                     for index, model in enumerate(candidates)],
            "dropped": [model for model in configured
                        if model not in candidates],
        }
        ranks = {}
        for index, model in enumerate(candidates):
            ranks.setdefault(model, index + 1)
        self._route_ranks = getattr(self, "_route_ranks", {})
        self._route_ranks[task_id] = ranks
        trace.record(CANDIDATES_EVENT, payload=payload, subject_id=task_id,
                     call_id="apply.rotation",
                     spec_ref="apply_policy._candidate_models")

    def _record_attempt(self, req, model_id, status, fields):
        """Persist one attempt of this routed call, in the order it happened."""
        trace = self._route_trace()
        task_id = getattr(req, "task_id", None)
        if trace is None or not task_id:
            return
        ranks = (getattr(self, "_route_ranks", None) or {}).get(task_id) or {}
        payload = {
            "lane": "apply",
            "model": model_id,
            "rank": ranks.get(model_id),
            "status": status,
        }
        for key in ("error", "http_status", "reason", "round",
                    "worst_case", "task_max_cost"):
            value = fields.get(key)
            if value is not None:
                payload[key] = value
        trace.record(ATTEMPT_EVENT, payload=payload, subject_id=task_id,
                     call_id="apply.rotation",
                     spec_ref="apply_policy._record_billable")

    def _receipt_fields(self, model_id, lane):
        """#1108 receipt fields for one automatic dispatch on this lane
        (the governor's multiplier + approver for the model). Best-effort
        like the lane's other evidence: a governor that cannot answer
        never fails the attempt the row records."""
        try:
            fields = self.governor.receipt_fields(model_id, lane)
        except Exception:
            return {}
        return fields if isinstance(fields, dict) else {}

    def _record_billable(self, req, model_id, amount, status, *, response=None,
                         already_accounted=False, enforce_task_limit=True, **fields):
        """Record every billable apply attempt, including rotated failures."""
        try:
            amount = float(amount or 0.0)
        except (TypeError, ValueError):
            amount = 0.0
        event_fields = {
            "model": model_id, "task_type": "code", "json_expected": False,
            "json_ok": None, "status": status, "cost": amount,
            "tracked_cost": amount, "backend": req.backend,
        }
        event_fields.update(fields)
        event_fields.update(route_unknown_evidence(response, self.governor))
        # #1108: every automatic dispatch's row carries its receipt
        # fields; the ledger stamps the receipt id (its own chain hash).
        # Escalation attempts billed through this funnel are the
        # escalation lane's dispatches and stamp under that name.
        event_fields.update(self._receipt_fields(
            model_id, "escalation" if fields.get("escalation") else "apply"))
        try:
            if not already_accounted:
                record_lane_actual(self.governor, response, amount, model_id)
        except HarnessError as exc:
            # A provider charge is real even if it broke the ceiling. Match
            # the ledger tracked amount to the governor's explicit receipt;
            # never call a rejected charge free or book it twice.
            tracked = amount if getattr(exc, "cost_accounted", False) else 0.0
            rejected = dict(event_fields)
            rejected["status"] = "rejected"
            rejected["cost"] = tracked
            rejected["tracked_cost"] = tracked
            rejected["reported_cost"] = amount
            self.ledger.append("model_result", task_id=req.task_id,
                               stamp_receipt=True,
                               event_note="apply", **rejected)
            raise
        self.ledger.append("model_result", task_id=req.task_id,
                           stamp_receipt=True,
                           event_note="apply", **event_fields)
        self._record_attempt(req, model_id, status, fields)
        if enforce_task_limit and request_committed(req, self.governor) > req.task_max_cost:
            raise HarnessError(
                f"actual task cost would exceed --task-max-cost ${req.task_max_cost:.6f}; refusing")

    def _record_route_fault(self, req, model, exc, *, escalation=False):
        """File a billed/ambiguous route fault without replaying its spend."""
        if not getattr(exc, "cost_accounted", False):
            return
        known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
        unknown = bool(getattr(exc, "usage_unknown", False))
        reserved = max(0.0, float(getattr(exc, "reserved_cost", 0.0) or 0.0))
        # ProviderSpendLimitError may already own a stamped cost receipt.
        # Preserve only new liability evidence here if that charge is filed.
        already_filed = bool(getattr(exc, "ledger_recorded", False))
        if (not known or already_filed) and not unknown:
            return
        self._record_billable(req, model, 0.0 if already_filed else known,
                              "error" if unknown else "rejected",
                              already_accounted=True, enforce_task_limit=False,
                              escalation=escalation, error=str(exc),
                              reported_cost=known,
                              **({"usage_unknown": True, "reserved_cost": reserved} if unknown else {}))

    # ---------------- spend admission -------------------------------------

    @staticmethod
    def _next_candidate(state):
        """The next candidate this round may still call: not already failed,
        not deferred on capability grounds, and not excluded by spend
        admission."""
        return next(
            (m_ for m_ in state.candidates
             if m_ not in state.failed_models
             and m_ not in state.deferred_models
             and m_ not in state.excluded_models),
            None)

    def _preflight_exclusion(self, req, state, model_id, *, slots, estimate,
                             jev_component):
        """Exclude ONE candidate whose worst case exceeds the remaining task
        allowance, without refusing the task (#805 spend-allowance ruling).

        Admission is decided by the worst case, so an over-budget candidate
        never reaches a model call. The remedy is a narrower, split or
        different candidate -- not a looser test and not a bare refusal: only
        when every affordable candidate is exhausted does the task become
        SPEND-BLOCKED. The record carries what the measurement owes: the
        rejected estimate, its Jev component, and the balance it was tested
        against.
        """
        remaining = request_committed(req, self.governor)
        worst_case = remaining + float(estimate) + float(jev_component)
        record = {
            "model": model_id,
            "round": state.round_no,
            "slots": slots,
            "estimate": round(float(estimate), 6),
            "jev_component": round(float(jev_component), 6),
            "remaining": round(remaining, 6),
            "task_max_cost": round(float(req.task_max_cost), 6),
            "worst_case": round(worst_case, 6),
        }
        # Durable measurement trail: an excluded candidate is a recorded row
        # (zero cost -- no model was called), distinct from a failed attempt.
        self.ledger.append(
            "model_result", task_id=req.task_id, event_note="apply",
            model=model_id, task_type="code", json_expected=False, json_ok=None,
            status="excluded", cost=0.0, tracked_cost=0.0, backend=req.backend,
            reason="spend_preflight", round=state.round_no,
            estimate=record["estimate"], jev_component=record["jev_component"],
            remaining=record["remaining"], worst_case=record["worst_case"],
            task_max_cost=record["task_max_cost"])
        self._record_attempt(req, model_id, "excluded", {
            "reason": "spend_preflight", "round": state.round_no,
            "worst_case": record["worst_case"],
            "task_max_cost": record["task_max_cost"]})
        _events.emit("spend_preflight", task_id=req.task_id, model=model_id,
                     round=state.round_no, worst_case=record["worst_case"],
                     task_max_cost=record["task_max_cost"])
        return record

    def _spend_blocked(self, req, exclusions):
        """Name the task SPEND-BLOCKED (a named impossibility under the
        fixed-point standard): every affordable candidate was excluded by
        worst-case admission and no narrower one remained. Never a bare
        bounce -- the message names each excluded candidate and its
        worst case so the operator can narrow, split or raise the allowance."""
        tested = "; ".join(
            f"{record['model']} worst-case ${record['worst_case']:.6f}"
            for record in exclusions)
        spent = request_committed(req, self.governor)
        return HarnessError(
            f"SPEND-BLOCKED: every affordable candidate's worst case exceeds "
            f"--task-max-cost ${float(req.task_max_cost):.6f} "
            f"(task spend ${spent:.6f}); excluded: {tested}. "
            f"Narrow or split the task, or raise --task-max-cost.")

    # ---------------- orchestration ---------------------------------------

    def _apply_edit(self, req):
        """The round loop: initial consent, then per round -- renewed consent,
        retry context, candidate selection, dispatch, merge, preview/write +
        gate -- then gated escalation and the honest terminal assembly.
        Single exit per outcome; every mutation lives in ``state``."""
        # #825: a dispatch is work whose evidence must be recordable. Refuse it
        # before consent is minted, so no offer exists for work whose record
        # could never be trusted.
        require_intact_chain(self.ledger, "this dispatch")
        state = RunState(
            model_requested=req.model,
            rounds=list(req.continuation.get("history") or []),
            history=list(req.continuation.get("history") or []),
            # Capability deferrals keep un-gated partial output out of the
            # target, but it is still useful context for the next model. The
            # target hash remains the original on-disk baseline; only the
            # in-memory proposal starts from this saved partial.
            current_content=req.continuation.get("partial_content") or req.original)
        consent = self._initial_consent(req)
        if consent is None and not req.continuation:
            # The public apply entry has already minted and offered a new ID,
            # or required the caller's existing ID before any writer runs.
            self.ledger.require_offered_task_id(req.task_id)
        if consent is not None and consent.get("decision") != "accept":
            return {"status": "consent_blocked", "task_id": req.task_id, **consent}
        state.consent_attempts = (consent.get("attempts", [])
                                  if isinstance(consent, dict) else [])

        self.ledger.append("dispatch_start", task_id=req.task_id, model=req.model,
                           continuation=bool(req.continuation))

        for round_no in range(1, req.max_rounds + 1):
            if req.cancel_check and req.cancel_check():
                raise ToolCancelled()
            state.round_no = round_no
            if req.renew:
                deferral = self._renew_consent(req, state)
                if deferral is not None:
                    return self._attach_envelopes(deferral, state)

            state.round_ctx, state.gate_broken = self._round_context(req, state)
            if state.gate_broken:
                break

            state.candidates = self._candidate_models(req)
            attempt_model = self._next_candidate(state)
            if attempt_model is None:
                # Pool exhausted (e.g. the cheap tier saturated with 429s):
                # the escalation ladder may still have rungs -- walk it or
                # land the honest terminal failure. Never a bare raise here:
                # that would bypass the ladder entirely and kill the task
                # while the lowest paid rung was still untried.
                break

            outcome = self._attempt_round(req, state, attempt_model)
            if outcome.model_used is None:
                empty = self._empty_outcome_result(req, state, outcome)
                if empty is not None:
                    return empty
                break

            while True:
                if CAPABILITY_MARKER in outcome.content:
                    deferred = self._capability_deferral(req, state, outcome)
                    escalated = self._escalate(req, state)
                    return self._attach_envelopes(escalated or deferred, state)

                if req.backend == "diff":
                    # Strict-match merge (#11): a non-matching or malformed diff is
                    # never written; it is recorded as a failed attempt WITH the
                    # error as next-round feedback (the promise the strict contract
                    # was built on -- dogfooding caught it propagating as FATAL).
                    new_content = self._merge_or_extract(req, state, outcome)
                    if new_content is None:
                        if outcome.ready == "missing":
                            self._note_model_health(outcome.model_used, ok=False)
                        break
                else:
                    new_content = _extract_file_content(outcome.content)
                result = self.gate.apply_candidate(req, state, outcome, new_content)
                if outcome.ready == "missing":
                    passed = result is not None and result.get("status") in ("ok", "preview")
                    self._note_model_health(outcome.model_used, ok=passed)
                if result is None:
                    break
                if result.get("status") != "jev_failed":
                    return self._attach_envelopes(result, state)
                # #1151: the gate refused THIS candidate on structural
                # grounds and recorded the refusal in state.jev_refusals.
                # Rotate the walk within this round -- the refused model
                # joins failed_models, the refusal's feedback becomes the
                # next candidate's context -- instead of ending the
                # dispatch on one candidate's verdict. The jev_failed
                # terminal stands only when the ladder is exhausted (or
                # the rotated walk yields nothing usable), and it names
                # every refusal recorded.
                refused_model = outcome.model_used
                state.failed_models.add(refused_model)
                state.rotations += 1
                self._note_model_health(refused_model, ok=False)
                _events.emit("rotation", task_id=req.task_id,
                             model=refused_model, reason="jev_refusal",
                             round=state.round_no)
                next_model = self._next_candidate(state)
                if next_model is None:
                    return self._refusal_terminal(req, state, result)
                state.round_ctx = state.jev_refusals[-1]["feedback"]
                outcome = self._attempt_round(req, state, next_model)
                if outcome.model_used is None:
                    empty = self._empty_outcome_result(req, state, outcome)
                    if empty is not None:
                        return empty
                    return self._refusal_terminal(req, state, result)

        result = self._escalate(req, state) or self.gate.terminal_failure(req, state)
        return self._attach_envelopes(result, state)

    def _refusal_terminal(self, req, state, result):
        """Return the gate's saved Jev-refusal terminal with its scalar
        accounting refreshed from the live governor / run state. The
        gate built the result at the (first) refusal; a rotated walk
        that then yields nothing usable spends further attempts and
        rotations those saved scalars predate, while the shared
        rounds list is already current. Refreshing at return keeps
        the terminal's cost/rotations equal to what the run actually
        spent (Codex P2 on PR #1152)."""
        result["cost"] = request_cost(req, self.governor)
        result["rotations"] = state.rotations
        return self._attach_envelopes(result, state)

    def _empty_outcome_result(self, req, state, outcome):
        """Terminal handling when an attempt walk produced no usable
        candidate. Returns the result ``_apply_edit`` should return, or
        None when the caller closes the round loop and falls through to
        escalation / terminal assembly (the api_error path, whose round
        entry is appended here). Shared by the round's first walk and
        the #1151 Jev-refusal rotation's re-walk, so both walks end the
        same honest ways."""
        if outcome.last_defer_reason is not None:
            # A readiness defer is evidence that the current rung
            # cannot finish the task, not a terminal handoff. Give
            # the configured paid ladder its chance before returning
            # the honest deferral envelope.
            escalated = self._escalate(req, state)
            if escalated is not None:
                return escalated
            return self._attach_envelopes(
                self._readiness_deferral(req, state, outcome), state)
        state.rounds.append(_round_entry(
            state.round_no, req.model or outcome.model, "api_error",
            cost=_reported_cost(outcome.resp), verify_output="",
            error=(outcome.last_error or "no model reachable")))
        return None

    # ---------------- phases ----------------------------------------------

    def _initial_consent(self, req):
        """Sovereignty gate: the judge model accepts the visible work or the
        task never dispatches. Returns the consent record, or None when the
        probe is disabled or this is a continuation (already consented)."""
        if not req.want_consent or req.continuation:
            return None
        consent = probe_consent(
            transport=self.transport, api_key=self.api_key, governor=self.governor,
            task_id=req.task_id, task=consent_mechanics_text(
                req.file_path, req.original, req.instruction),
            model=self.router.judge, ledger=self.ledger, required=True,
            fallback_pool=self.router.panel_pool,
            min_confidence=req.min_confidence,
            assignment_context=req.assignment_context,
            token_budget=req.consent_token_budget or req.token_budget)
        if request_committed(req, self.governor) > req.task_max_cost:
            raise HarnessError(
                f"consent cost exceeded task ceiling ${req.task_max_cost:.6f}; refusing to dispatch")
        return consent

    def _renew_consent(self, req, state):
        """Continued consensus before each round; a revocation defers the task
        with partial work preserved. Returns a terminal deferral or None."""
        # Skip re-asking models already shown unable to answer the consent
        # probe this run (e.g. reasoning-only emitters): the primary just
        # fails again and the rotation ladder absorbs it.
        consent_unusable = {
            a["model"] for a in (state.consent_attempts or [])
            if a.get("status") == "error"}
        renew_pool = [m_ for m_ in self.router.panel_pool
                      if m_ not in consent_unusable]
        renew_model = (
            getattr(self.router, "cheap_judge", None)
            if getattr(self.router, "cheap_judge", None) and not req.allow_escalation
            else self.router.judge
        )
        stale_reason = getattr(req, "staleness_reason", None) or getattr(state, "consent_staleness_reason", None)
        cr = consent_renew(
            transport=self.transport, api_key=self.api_key, governor=self.governor,
            task_id=req.task_id, task=consent_mechanics_text(
                req.file_path, state.current_content, req.instruction),
            model=renew_model, ledger=self.ledger, required=True,
            fallback_pool=renew_pool, min_confidence=req.min_confidence,
            assignment_context=req.assignment_context,
            token_budget=req.consent_token_budget or req.token_budget,
            staleness_reason=stale_reason)
        if request_committed(req, self.governor) > req.task_max_cost:
            raise HarnessError(
                f"consent renewal exceeded task ceiling ${req.task_max_cost:.6f}; refusing to continue")
        if cr["decision"] != "accept":
            self.ledger.append("defer_midtask", task_id=req.task_id, category="consent",
                               reason=cr["reason"], confidence=cr.get("confidence"),
                               model=renew_model)
            return _defer_result(
                task_id=req.task_id, file_path=req.file_path, category="consent",
                reason=cr["reason"], remaining_scope=req.instruction,
                rounds=state.rounds, history=state.history, cost=request_cost(req, self.governor),
                backend=req.backend, verify_only=req.verify_only, max_lines=req.max_lines,
                edit_snippet=req.edit_snippet, verify_cmd=req.verify_cmd)
        return None

    def _round_context(self, req, state):
        """Retry context for this round, plus the broken-gate stop: a gate
        that fails with the SAME output on consecutive rounds is broken (bad
        path, missing dependency, wrong interpreter), not something the model
        can fix by rewording code -- stop instead of burning the remaining
        rounds on it. Only REAL gate outputs participate: merge-failure
        feedback is model error, not gate evidence (two identical merge
        errors must retry with feedback, not abort), and history entries
        restored from a continuation carry no verify_output; an all-empty
        pair must not read as 'the gate failed identically'.
        Returns (round_ctx, gate_broken); records the stop when broken."""
        if not state.rounds:
            return None, False
        last = state.rounds[-1]
        if last.get("status") == "jev_refused":
            # #1151: the gate recorded the refusal's own feedback text as
            # this entry's output; it IS the retry context, correctly
            # phrased (the generic text below would claim the attempt
            # "was applied", which a refused candidate never was).
            return (last.get("verify_output") or None), False
        tail = (last.get("verify_output") or "")[-VERIFY_FEEDBACK_CHARS:]
        prev_outputs = [r.get("verify_output") or "" for r in state.rounds
                        if r.get("status") == "verify_failed"]
        if (len(prev_outputs) >= 2 and prev_outputs[-1] == prev_outputs[-2]
                and prev_outputs[-1]):
            state.rounds.append(_round_entry(
                state.round_no, req.model or "(none)", "gate_broken",
                cost=0.0, verify_output=tail,
                reason="verification gate failed identically "
                       "on consecutive rounds; the gate itself "
                       "appears broken, not the edit"))
            state.history.append({"round": state.round_no, "status": "gate_broken"})
            return None, True
        closing = ("Return the corrected unified diff against the current content."
                   if req.backend == "diff" else
                   "Return the corrected COMPLETE file content.")
        round_ctx = (
            "Your previous attempt was applied but did not pass verification.\n"
            f"Verification command: {req.verify_cmd}\n"
            f"Last {VERIFY_FEEDBACK_CHARS} chars of output:\n```\\n{tail}\\n```\\n\\n"
            + closing)
        return round_ctx, False

    def _note_model_health(self, model, ok):
        """Record one attempt outcome so rotation order reflects reality.

        Best-effort by design: a router that does not carry health (a test
        double, an embedding supplying its own) must not fail a run over
        an ordering refinement.
        """
        note = getattr(self.router, "note_model_result", None)
        if callable(note):
            note(model, ok=ok)

    def _candidate_models(self, req):
        """Rotation order for this round: the primary followed by the pool,
        minus ids the live catalog does not know. Pools are live-validated at
        the public routing boundary, but a library caller can still supply
        stale ids. Exclude those ids from the reservation and rotation
        sequence rather than discovering the problem only after a failed
        model has already consumed a call.

        #1148: an informed (plan-supplied) ladder is a preference order,
        not a wall. A node whose route ladder is the 3-rung scout ladder
        ([panel head pair, openrouter/free]) exhausted it live -- 429,
        429, reasoning-only -- and the run died while the seat's own
        apply pool still held untried models. The run's candidate ladder
        is therefore composed the way the verifier ladder is (#1145):
        the request's ordered ladder first, then the router's apply
        pool members not already in it. The trace keeps the supplied
        ladder as ``configured_pool``, so the extension stays auditable
        as pool-beyond-configured rather than silently rewriting what
        the caller asked for."""
        pool_order = req.ordered if req.profiles is not None else self.router.apply_pool
        configured = getattr(req, "configured_pool", None) or pool_order
        candidates = []
        for m_ in ([req.model] + list(pool_order)):
            if m_ not in candidates:
                candidates.append(m_)
        if req.profiles is not None:
            for m_ in (self.router.apply_pool or []):
                if m_ not in candidates:
                    candidates.append(m_)
        try:
            known_models = {entry.get("id") for entry in self.governor.fetch_models()}
            candidates = [m_ for m_ in candidates if m_ in known_models]
        except HarnessError:
            pass
        self._record_candidates(req, pool_order, candidates,
                                configured=configured)
        return candidates

    def _attempt_round(self, req, state, attempt_model):
        """Dispatch candidates until one yields usable content or the
        rotation budget is spent. Records every billable attempt; rotation
        across the pool on error / BYOK / reasoning-only / readiness-defer.
        Returns the attempt outcome; ``model_used`` is None when no model
        produced usable content."""
        outcome = AttemptOutcome(model=attempt_model)
        while attempt_model is not None:
            if req.cancel_check and req.cancel_check():
                raise ToolCancelled()
            prompt = build_apply_prompt(req.file_path, req.instruction, req.edit_snippet,
                                        state.current_content, state.round_ctx,
                                        req.continuation, backend=req.backend)
            a_pp, a_cp = self.governor.fetch_pricing([attempt_model])[attempt_model]
            est = estimate_prompt_tokens(prompt)
            slots = _chat_reservation_slots(attempt_model, req.reasoning, 0)
            token_allowance = None
            per_call_estimate = slots * (est * a_pp + req.max_tokens * a_cp)
            jev_worst = 0.0
            if getattr(self, "jev_policy", None) is not None and getattr(self.jev_policy, "keyed", False):
                from .jev import jev_cost
                from .jev_policy import JEV_MAX_INPUT_TOKENS
                jev_worst = jev_cost(JEV_MAX_INPUT_TOKENS)
            if (request_committed(req, self.governor)
                    + per_call_estimate
                    + _counted_jev_component(
                        jev_worst,
                        getattr(self.jev_policy, "settings", None))
                    > req.task_max_cost):
                # #805 spend-allowance ruling: an over-budget CANDIDATE is
                # excluded before its first call and the round narrows to the
                # next candidate that still fits the remaining balance. The
                # task is only SPEND-BLOCKED once every candidate is excluded.
                outcome.exclusions.append(self._preflight_exclusion(
                    req, state, attempt_model, slots=slots,
                    estimate=per_call_estimate, jev_component=jev_worst))
                state.excluded_models.add(attempt_model)
                attempt_model = self._next_candidate(state)
                if attempt_model is None:
                    raise self._spend_blocked(req, outcome.exclusions)
                continue
            if jev_worst > 0.0 and hasattr(self.governor, "preflight_jev"):
                self.governor.preflight_jev(JEV_MAX_INPUT_TOKENS, label="apply_candidate")
            # This reservation is made immediately before every candidate,
            # including dynamically rotated models and reasoning fallbacks.
            # The actual-cost guard in _record_billable remains authoritative
            # if provider billing exceeds the live pricing estimate.
            self.governor.preflight(
                prompt,
                [(f"apply attempt {i + 1}/{slots}", attempt_model, req.max_tokens, 0)
                 for i in range(slots)],
            )
            if req.token_budget is not None:
                token_allowance = req.token_budget.allowance(
                    est * slots, max_output_tokens=req.max_tokens * slots,
                    label=f"apply:{req.task_id}:round-{state.round_no}")
            _events.emit("attempt_start", task_id=req.task_id, model=attempt_model,
                         round=state.round_no, backend=req.backend)
            try:
                status, resp = chat_routed(self.transport, self.api_key, attempt_model,
                                    [{"role": "user", "content": prompt}], req.max_tokens,
                                    req.reasoning, self.reasoning_token_budget, self.governor,
                                    bill_to_governor=True)  # route atomically reserves and settles
            except Exception as exc:
                try:
                    if token_allowance is not None:
                        req.token_budget.settle(token_allowance,
                                                source=USAGE_UNAVAILABLE)
                finally:
                    self._record_route_fault(req, attempt_model, exc)
                raise
            if token_allowance is not None:
                usage = resp.get("usage") if isinstance(resp, dict) else None
                if isinstance(usage, dict) and "prompt_tokens" in usage and "completion_tokens" in usage:
                    comp_details = usage.get("completion_tokens_details") or {}
                    prompt_details = usage.get("prompt_tokens_details") or {}
                    reasoning_toks = comp_details.get("reasoning_tokens") or usage.get("reasoning_tokens") or 0
                    cached_toks = prompt_details.get("cached_tokens") or usage.get("cached_tokens") or 0
                    req.token_budget.settle(
                        token_allowance,
                        input_tokens=usage.get("prompt_tokens"),
                        output_tokens=usage.get("completion_tokens"),
                        reasoning_tokens=reasoning_toks,
                        cached_tokens=cached_toks,
                        source=USAGE_ACTUAL)
                elif str(status) == "429":
                    # #1144: a 429 is a provider door refusal -- no generation,
                    # no billing, no tokens consumed. Settling it UNAVAILABLE
                    # would charge the full worst-case reservation, and two
                    # such charges exhaust a composed stage ceiling so the
                    # rotation ladder dies at rung 2 on a BudgetRefusal.
                    # Release the reservation instead: nothing was billed,
                    # and saying so is the point of cancel().
                    #
                    # #1146 (Codex P2): that premise fails when the 429's
                    # usage carries a billed retry_cost -- the transport
                    # folds the spend of dropped transient attempts into
                    # the terminal body, so real attempts WERE metered
                    # before the refusal. Cancelling then would zero the
                    # counters and reopen the stage ceiling the walk is
                    # spending against. The terminal body carries no
                    # token counts for those attempts (only their folded
                    # cost), so the billed portion settles under the
                    # budget's own unreadable-usage rule: the reservation
                    # is charged. A pure door refusal (retry_cost absent
                    # or zero) still cancels in full.
                    _retry_cost = 0.0
                    if isinstance(usage, dict):
                        try:
                            _retry_cost = max(
                                0.0, float(usage.get("retry_cost") or 0.0))
                        except (TypeError, ValueError):
                            _retry_cost = 0.0
                    if _retry_cost > 0.0 or _reported_cost(resp) > 0.0:
                        req.token_budget.settle(
                            token_allowance, source=USAGE_UNAVAILABLE)
                    else:
                        req.token_budget.cancel(token_allowance)
                else:
                    req.token_budget.settle(token_allowance,
                                            source=USAGE_UNAVAILABLE)
            outcome.resp = resp
            if status != 200:
                err = _http_error(status, resp)
                outcome.last_error = err
                self._record_billable(req, attempt_model, _reported_cost(resp), "error", response=resp,
                                      error=err, http_status=status,
                                      retryable=status == 429)
                state.failed_models.add(attempt_model)
                self._note_model_health(attempt_model, ok=False)
                state.rotations += 1
                if str(status) == "429":
                    # #1144: a door refusal is capacity-walking, not quality
                    # churn; it is reported in rotations but does not spend
                    # the max_rot break budget (see the loop tail).
                    state.rate_limited_rotations += 1
                eprint(f"[apply] {attempt_model} FAILED: {err} -- rotating.")
                _events.emit("rotation", task_id=req.task_id, model=attempt_model,
                             reason="http_error", http_status=status, error=err,
                             round=state.round_no)
            else:
                content, _, cost, is_byok = extract_content_and_cost(resp)
                outcome.cost = cost
                if is_byok and not self.governor.is_free(attempt_model):
                    # Paid BYOK route: spend is invisible to the tracked key.
                    self.governor.record_byok(attempt_model)
                    self.ledger.append(
                        "model_result", task_id=req.task_id, event_note="apply",
                        stamp_receipt=True,
                        model=attempt_model, task_type="code", json_expected=False,
                        json_ok=None, status="error", cost=0.0, tracked_cost=0.0,
                        reported_cost=cost, backend=req.backend,
                        reason="paid BYOK route",
                        **self._receipt_fields(attempt_model, "apply"))
                    # Billing stays exactly as it was (no tracked charge); the
                    # routing trace still records that this candidate WAS
                    # tried, so per-candidate histories are complete (row 60).
                    self._record_attempt(req, attempt_model, "error",
                                         {"reason": "paid BYOK route",
                                          "round": state.round_no})
                    outcome.last_error = "model is BYOK-routed (paid); no tracked output"
                    state.failed_models.add(attempt_model)
                    self._note_model_health(attempt_model, ok=False)
                    state.rotations += 1
                    eprint(f"[apply] {attempt_model} is BYOK-routed (paid); recorded and rotating.")
                    _events.emit("rotation", task_id=req.task_id, model=attempt_model,
                                 reason="paid_byok", round=state.round_no)
                elif not content or content.startswith(REASONING_FALLBACK_PREFIX):
                    # No usable output: a reasoning-only response must NOT be
                    # treated as file content (it would corrupt the target).
                    self._record_billable(req, attempt_model, cost, "error", response=resp,
                                          reason="no usable content")
                    outcome.last_error = ("model returned a reasoning-only response "
                                          "(no usable content)")
                    state.failed_models.add(attempt_model)
                    self._note_model_health(attempt_model, ok=False)
                    state.rotations += 1
                    eprint(f"[apply] {attempt_model} returned no content (reasoning-only); rotating.")
                    _events.emit("rotation", task_id=req.task_id, model=attempt_model,
                                 reason="reasoning_only", round=state.round_no)
                else:
                    ready, ready_reason, content = _parse_ready(content)
                    if ready == "defer":
                        self._record_billable(req, attempt_model, cost, "deferred", response=resp,
                                              readiness="defer",
                                              reason=ready_reason or "model declared not ready")
                        self.ledger.append("readiness", task_id=req.task_id,
                                           model=attempt_model, round=state.round_no,
                                           decision="defer")
                        # The model declines on capability grounds; rotate to the
                        # next pool model before accepting the deferral.
                        state.deferred_models[attempt_model] = ready_reason
                        self._note_model_health(attempt_model, ok=False)
                        outcome.last_defer_reason = ready_reason or "model declared not ready"
                        state.rotations += 1
                        eprint(f"[apply] {attempt_model} declares HARNESS_READY: defer "
                               f"({(ready_reason or '')[:70]}) -- rotating.")
                        _events.emit("rotation", task_id=req.task_id, model=attempt_model,
                                     reason="readiness_defer", detail=ready_reason,
                                     round=state.round_no)
                    else:
                        screen_reason = screen_non_candidate_response(
                            content, backend=req.backend,
                            file_path=req.file_path, ready=ready)
                        if screen_reason is not None:
                            self._record_billable(
                                req, attempt_model, cost, "error", response=resp,
                                readiness=ready,
                                reason=f"no usable content ({screen_reason})")
                            outcome.last_error = (
                                f"model returned {screen_reason} "
                                "(no usable content)")
                            state.failed_models.add(attempt_model)
                            self._note_model_health(attempt_model, ok=False)
                            state.rotations += 1
                            eprint(f"[apply] {attempt_model} returned "
                                   f"{screen_reason}; rotating.")
                            _events.emit("rotation", task_id=req.task_id,
                                         model=attempt_model,
                                         reason="non_candidate",
                                         detail=screen_reason,
                                         round=state.round_no)
                        elif ready == "missing":
                            # Unverified missing-marker candidates record spend
                            # at intake without claiming status="ok" or
                            # healthy model credit until downstream gates pass.
                            self._record_billable(req, attempt_model, cost,
                                                  "unverified", response=resp, readiness=ready)
                            eprint(f"[apply] {attempt_model} did not emit HARNESS_READY; "
                                   f"treating as confident (verify + DEFER still guard).")
                            _events.emit("readiness", task_id=req.task_id,
                                         model=attempt_model, round=state.round_no,
                                         decision="missing")
                            outcome.model_used = attempt_model
                            outcome.content = content
                            outcome.ready = ready
                            break
                        else:
                            self._record_billable(req, attempt_model, cost, "ok", response=resp,
                                                  readiness=ready)
                            _events.emit("readiness", task_id=req.task_id,
                                         model=attempt_model, round=state.round_no,
                                         decision="confident")
                            self.ledger.append("readiness", task_id=req.task_id,
                                               model=attempt_model, round=state.round_no,
                                               decision="confident")
                            self._note_model_health(attempt_model, ok=True)
                            outcome.model_used = attempt_model
                            outcome.content = content
                            outcome.ready = ready
                            break
            if (state.rotations - state.rate_limited_rotations
                    > req.max_rot):
                # #1144: only rotations that consumed something (a generated
                # response, a billed call) spend the rotation budget; a walk
                # across 429'd rungs continues until the ladder is exhausted
                # or a real budget bound ends the run.
                break
            attempt_model = self._next_candidate(state)
        outcome.model = attempt_model
        return outcome

    def _readiness_deferral(self, req, state, outcome):
        """Every reachable model declined on readiness grounds; accept the
        deferral with partial work preserved."""
        reason = outcome.last_defer_reason
        self.ledger.append("defer_midtask", task_id=req.task_id, category="readiness",
                           reason=reason, model=req.model or outcome.model)
        state.rounds.append(_round_entry(state.round_no, req.model or outcome.model,
                                         "deferred", cost=0.0, verify_output="",
                                         reason=reason))
        state.history.append({"round": state.round_no, "model": req.model or outcome.model,
                              "status": "deferred", "reason": reason})
        return _defer_result(
            task_id=req.task_id, file_path=req.file_path, category="readiness",
            reason=reason, remaining_scope=req.instruction,
            rounds=state.rounds, history=state.history, cost=request_cost(req, self.governor),
            backend=req.backend, verify_only=req.verify_only, max_lines=req.max_lines,
            edit_snippet=req.edit_snippet, verify_cmd=req.verify_cmd)

    def _capability_deferral(self, req, state, outcome):
        """The model hit its capability limit (HARNESS_DEFER marker): stop,
        preserve the partial in the continuation state -- never the tree."""
        round_no = state.round_no
        head, _, tail = outcome.content.partition(CAPABILITY_MARKER)
        partial = _extract_file_content(head).strip("\n")
        info = _extract_json(tail)
        # Models often defer in prose rather than strict JSON; keep the
        # model's own words when we can't parse structured JSON.
        prose = " ".join(tail.strip().split())[:200] if tail.strip() else ""
        reason = (info or {}).get("reason") or prose or "model reached its capability limit"
        remaining = (info or {}).get("remaining_scope") or prose or req.instruction
        # Dogfood finding (round-1 self-apply): a deferred run must
        # NEVER write its partial to the target -- no gate has seen
        # it, and a later run in the continuation chain silently
        # builds on ungated code (this corrupted config.py mid-chain
        # and the corruption surfaced as an unrelated verify_failed).
        # The partial travels in the result/state instead.
        deferred_partial = None
        if partial and partial != state.current_content and not req.verify_only:
            deferred_partial = partial
        self.ledger.append("defer_midtask", task_id=req.task_id, category="capability",
                           reason=reason, model=outcome.model_used)
        state.rounds.append(_round_entry(round_no, outcome.model_used, "deferred",
                                         cost=outcome.cost, verify_output="", reason=reason))
        state.history.append({"round": round_no, "model": outcome.model_used,
                              "status": "deferred", "reason": reason})
        return _defer_result(
            task_id=req.task_id, file_path=req.file_path, category="capability",
            reason=reason, remaining_scope=remaining, rounds=state.rounds,
            history=state.history, cost=request_cost(req, self.governor),
            backend=req.backend, verify_only=req.verify_only, max_lines=req.max_lines,
            edit_snippet=req.edit_snippet, verify_cmd=req.verify_cmd,
            partial_content=deferred_partial)

    def _merge_or_extract(self, req, state, outcome):
        """Diff backend only: merge the proposed unified diff. A malformed or
        non-matching diff is recorded as a failed attempt (with the error as
        next-round feedback) and returns None; the caller continues."""
        try:
            return _apply_unified_diff(state.current_content, outcome.content)
        except HarnessError as merge_err:
            state.rounds.append(_round_entry(state.round_no, outcome.model_used,
                                             "merge_failed",
                                             cost=outcome.cost,
                                             verify_output=f"diff merge failed: {merge_err}",
                                             changed=False, verify_passed=None))
            state.history.append({"round": state.round_no, "model": outcome.model_used,
                                  "status": "merge_failed"})
            return None

    def _escalate(self, req, state):
        """Multi-rung escalation when a ladder is configured; else legacy rung."""
        if req.verify_only or not req.verify_cmd or state.gate_broken:
            return None
        max_rot = getattr(req, "max_rot", 1)
        if req.allow_escalation is not None:
            allowed = req.allow_escalation
        else:
            allowed = self.router.allow_escalation and max_rot > 0
        if not allowed:
            return None
        if not self.router.escalation_pool:
            return self._escalate_legacy(req, state)

        # Seed judge condensed context / preferred rung from the verify lane
        # so later rungs actually see the failure guidance.
        for rnd in reversed(state.rounds):
            esc = rnd.get("escalation") or {}
            if isinstance(esc, dict) and esc.get("needed"):
                state.escalation_condensed_context = esc.get("condensed_context") or ""
                if esc.get("target_rung") is not None:
                    state.de_escalation_target_rung = int(esc.get("target_rung") or 0)
                break
            # Specialist directives also live under the verify result.
            spec = rnd.get("specialist") or {}
            if isinstance(spec, dict):
                esc = spec.get("escalation") or {}
                if isinstance(esc, dict) and esc.get("needed"):
                    state.escalation_condensed_context = esc.get("condensed_context") or ""
                    if esc.get("target_rung") is not None:
                        state.de_escalation_target_rung = int(esc.get("target_rung") or 0)
                    break

        # JEV-P2-dead-code (Jev-directed escalation): when the verify lane
        # gave nothing to steer with, ask the shared Jev policy whether the
        # next candidate should escalate, at what rung to resume, or abstain
        # entirely. The directive is parked on state for the driver (ONE
        # consumer); lane directives keep priority inside the driver.
        lane_directed = bool(getattr(state, "escalation_condensed_context", "") or "")
        if not lane_directed and self.jev_policy is not None:
            try:
                tail = (state.rounds[-1].get("verify_output") or "")[-600:] \
                    if state.rounds else ""
                failure_context = "\n".join(
                    [f"instruction: {req.instruction}",
                     f"rounds tried: {state.round_no}",
                     f"last verify output: {tail}"])
                jev_result, _structural = self.jev_policy.evaluate_escalation_decision(
                    failure_context, task_id=req.task_id)
                if jev_result is not None:
                    state.pending_jev_directive = jev_escalation_directive(
                        jev_result, ladder_size=len(self.router.escalation_pool),
                        current_rung=max(state.round_no - 1, 0),
                        condensed_context=failure_context)
            except HarnessError:
                state.pending_jev_directive = None

        def base_prompt_fn(st, rung_context):
            last = st.rounds[-1] if st.rounds else {}
            tail = (last.get("verify_output") or "")[-VERIFY_FEEDBACK_CHARS:]
            round_ctx = (
                "A cheaper model exhausted its retry budget without passing verification.\n"
                f"Verification command: {req.verify_cmd}\n"
                f"Last {VERIFY_FEEDBACK_CHARS} chars:\n```\\n{tail}\\n```\\n\\n"
                "Return the corrected COMPLETE file content.")
            if rung_context:
                round_ctx = rung_context + "\n\n" + round_ctx
            return build_apply_prompt(req.file_path, req.instruction, req.edit_snippet,
                                      st.current_content, round_ctx, req.continuation,
                                      backend=req.backend)

        def finish_fn(model, content, cost):
            if not content:
                return self.gate.finish_escalation(
                    req, state, model, state.current_content, cost, False)
            if CAPABILITY_MARKER in content:
                outcome = AttemptOutcome(
                    model=model, model_used=model, content=content, cost=cost)
                return self._capability_deferral(req, state, outcome)
            if req.backend == "diff":
                new_content = _apply_unified_diff(state.current_content, content)
                if new_content is None:
                    state.rounds.append(_round_entry(
                        "escalation", model, "verify_failed",
                        changed=False, verify_passed=False, cost=cost,
                        verify_output="escalation returned a non-matching unified diff"))
                    return None
            else:
                new_content = _extract_file_content(content)
            self.ledger.append("escalate", task_id=req.task_id,
                               from_model=req.model, to_model=model)
            return self.gate.finish_escalation(
                req, state, model, new_content, cost, bool(new_content))

        driver = EscalationDriver(
            # #471: the attempt trace goes through the one writer bound to the
            # ledger this policy already owns.
            trace=DecisionTrace(self.ledger) if self.ledger else None,
            router=self.router,
            transport=self.transport,
            api_key=self.api_key,
            governor=self.governor,
            ledger=self.ledger,
            task_id=req.task_id,
            reasoning_token_budget=self.reasoning_token_budget,
            # Apply keeps its normal 4096-token behavior; an ESCALATION rung
            # is deep adjudication and gets the synthesis lane budget (>=8192,
            # auto) inside the driver via the ONE lane-policy owner.
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning,
            task_start_spent=req.task_start_spent,
            task_max_cost=req.task_max_cost,
            task_scope=getattr(req, "task_scope", None),
        )
        return driver.run_with_escalation(req, state, base_prompt_fn, finish_fn)

    def _escalate_legacy(self, req, state):
        """Legacy single-rung escalation (kept for backward compatibility)."""
        if req.verify_only or not req.verify_cmd or state.gate_broken:
            return None
        esc = self.router.escalation(override=req.allow_escalation)
        if not (esc and state.rounds
                and state.rounds[-1].get("status") in ("verify_failed", "api_error")):
            return None
        self.ledger.append("escalate", task_id=req.task_id, from_model=req.model,
                           to_model=esc["model"])
        last = state.rounds[-1]
        tail = (last.get("verify_output") or "")[-VERIFY_FEEDBACK_CHARS:]
        round_ctx = (
            "A cheaper model exhausted its retry budget without passing verification.\n"
            f"Verification command: {req.verify_cmd}\n"
            f"Last {VERIFY_FEEDBACK_CHARS} chars:\n```\\n{tail}\\n```\\n\\n"
            "Return the corrected COMPLETE file content.")
        prompt = build_apply_prompt(req.file_path, req.instruction, req.edit_snippet,
                                    state.current_content, round_ctx, req.continuation,
                                    backend=req.backend)
        esc_slots = _chat_reservation_slots(esc["model"], "high", 0)
        e_pp, e_cp = self.governor.fetch_pricing([esc["model"]])[esc["model"]]
        est = estimate_prompt_tokens(prompt)
        esc_estimate = esc_slots * (est * e_pp + req.max_tokens * e_cp)
        jev_worst = 0.0
        if getattr(self, "jev_policy", None) is not None and getattr(self.jev_policy, "keyed", False):
            from .jev import jev_cost
            from .jev_policy import JEV_MAX_INPUT_TOKENS
            jev_worst = jev_cost(JEV_MAX_INPUT_TOKENS)
        if (request_committed(req, self.governor)
                + esc_estimate
                + _counted_jev_component(
                    jev_worst, getattr(self.jev_policy, "settings", None))
                > req.task_max_cost):
            # #805 spend-allowance ruling: an unaffordable escalation rung is
            # EXCLUDED, and the task narrows to finishing on the rung it
            # already reached. The exclusion stays auditable, so a narrower
            # completion is never mistaken for a full one.
            self._preflight_exclusion(req, state, esc["model"],
                                      slots=esc_slots, estimate=esc_estimate,
                                      jev_component=jev_worst)
            state.excluded_models.add(esc["model"])
            return None
        if jev_worst > 0.0 and hasattr(self.governor, "preflight_jev"):
            self.governor.preflight_jev(JEV_MAX_INPUT_TOKENS, label="apply_escalation")
        self.governor.preflight(
            prompt,
            [(f"escalation attempt {i + 1}/{esc_slots}", esc["model"], req.max_tokens, 0)
             for i in range(esc_slots)],
        )
        try:
            status, resp = chat_routed(self.transport, self.api_key, esc["model"],
                                [{"role": "user", "content": prompt}], req.max_tokens,
                                "high", self.reasoning_token_budget, self.governor,
                                bill_to_governor=True)  # route atomically reserves and settles
        except Exception as exc:
            self._record_route_fault(req, esc["model"], exc, escalation=True)
            raise
        if status != 200:
            err = _http_error(status, resp)
            self._record_billable(req, esc["model"], _reported_cost(resp), "error", response=resp,
                                  escalation=True, error=err, http_status=status)
            state.rounds.append(_round_entry("escalation", esc["model"], "api_error",
                                             cost=_reported_cost(resp), verify_output="",
                                             error=_http_error(status, resp)))
            return None
        content, _, cost, is_byok = extract_content_and_cost(resp)
        if is_byok and not self.governor.is_free(esc["model"]):
            self.governor.record_byok(esc["model"])
            self.ledger.append(
                "model_result", task_id=req.task_id, event_note="escalation",
                stamp_receipt=True,
                model=esc["model"], task_type="code", json_expected=False,
                json_ok=None, status="error", cost=0.0, tracked_cost=0.0,
                reported_cost=cost, backend=req.backend,
                reason="paid BYOK route",
                **self._receipt_fields(esc["model"], "escalation"))
            content = None
            cost = 0.0
        else:
            usable = bool(content and not content.startswith(REASONING_FALLBACK_PREFIX))
            self._record_billable(req, esc["model"], cost,
                                  "ok" if usable else "error", response=resp, escalation=True)
            if not usable:
                content = None
        new_content = _extract_file_content(content) if content else state.current_content
        result = self.gate.finish_escalation(
            req, state, esc["model"], new_content, cost, bool(content))
        if result and result.get("status") == "ok":
            # Same provenance contract as the ladder: a single-rung escalation
            # is a real rung walk too, so it must carry its evidence.
            _annotate_escalation(result, from_model=req.model,
                                 to_model=esc["model"], rungs=[esc["model"]])
        return result
