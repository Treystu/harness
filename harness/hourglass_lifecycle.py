"""Interruption-safe, Jev-reviewed answer lifecycle.

This mixin owns the bounded answer/review/resume route. Provider and checkpoint
effects are recorded through the shared lifecycle coordinator.
"""
import hashlib
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import script as _script
from .chat_policy import (
    DEFAULT_CHAT_SYSTEM_PROMPT, DEFAULT_RUN_WALL_SECONDS, TRUNCATION_NOTICE,
    evidence_state_statement,
    find_retrieval_denial,
    is_product_local_request,
    is_research_question,
    _SCRIPT_CAPABILITY_NOTE,
    _DEFAULT_HOURGLASS_CONFIDENCE,
    _MAX_HOURGLASS_ANSWER_ROUNDS,
    _MAX_HOURGLASS_CONTEXT_CHARS,
    _MAX_HOURGLASS_CONTEXT_FILES,
    _MAX_WEB_CONTEXT_CHARS,
    _MAX_WORKSPACE_REVIEW_CHARS,
    _MAX_WORKSPACE_REVIEW_FILES,
    _MAX_WORKSPACE_REVIEW_TOKENS,
    _NO_EVIDENCE_NOTE,
    _NO_WEB_DISCLOSURE,
    _EVIDENCE_LEGEND,
    _WEB_CAPABILITY_NOTE
)
from .chat import (
    assess_output,
    chat_routed,
    extract_content_and_cost,
    looks_truncated,
    _reported_cost, record_lane_actual, route_unknown_evidence, route_reservation_slots,
)
from .condenser import CONDENSE_MIN_TOKENS, MicroBrief, distill_context
from .config import (
    effective_lane_policy,
    resolve_api_key,
    resolve_hourglass,
)
from .errors import HarnessError, ProviderUsageUnknown, ToolCancelled
from .events import cancellation_context, emit
from .history import (
    ChatResumePayload,
    clear_chat_checkpoint,
    load_chat_history,
    save_chat_checkpoint,
    save_chat_turn,
)
from .jev_policy import jev_cost_ceiling, policy_for
from .orchestrator import keyword_fallback
from .prompts import CAPABILITY_MARKER
from .request_intent import no_tools_requested
from .provider_errors import ProviderSpendLimitError
from .research_plan import (
    ResearchPlan,
    decide_research_plan,
    plan_authorizes_url,
    saved_plan_approval,
    validate_plan,
)
from .repo_scope import (
    discover_target_files,
    enumerate_repo_files,
    workspace_review_candidates,
)
from .conversation_context import (
    assemble_history,
    facts_block,
    load_memory,
    needs_earlier_context,
    policy_recall_judge,
    referential,
    sole_site,
)
from .chat_policy import research_detour_blocked
from .jev_identity import jev_identity_block, jev_mentioned
from .session import (
    ensure_offered_task_id, governor_for, maybe_ledger_for as ledger_for,
)
from .site_evidence import evidence_summary, render_site_evidence
from .simple_request import (
    is_comprehensive_workspace_inspection_request,
    is_current_information_request,
    is_site_audit_request,
    is_workspace_inspection_request,
)
from .token_budget import resolve_lane_max_tokens as _resolve_lane_max_tokens
from .tokens import estimate_prompt_tokens
from .web import extract_site_target, resolve_fetch_allowlist, source_label
from .workspace import resolve_workspace_path


#: How long gathered web evidence stays reusable on a resumed request. A
#: checkpoint older than this re-gathers instead of delivering stale snippets
#: as current evidence (#344).
_CONTEXT_REUSE_MAX_AGE_S = 300.0


_EVIDENCE_DEFER_WORDS = (
    "evidence", "search", "web", "research", "source", "retriev",
    "browse", "internet", "look up", "lookup", "verify", "current",
)


def _defer_reason_is_evidence(reason: str) -> bool:
    """True when a deferral's stated reason is missing evidence (D4)."""
    lowered = str(reason or "").lower()
    return any(word in lowered for word in _EVIDENCE_DEFER_WORDS)


def _envelope_observed(envelope) -> Optional[float]:
    value = ((envelope or {}).get("confidence") or {}).get("observed")
    return float(value) if isinstance(value, (int, float)) else None


def _unreachable_evidence_gap(prompt: str, answer: str, envelope,
                              history) -> bool:
    """True when another answer round cannot raise sufficiency (T3, #1136).

    The reviewer's named gap must be evidence-shaped (its reasons name
    missing evidence or verification), and the evidence must be
    unobtainable by this lane, in one of two deterministic shapes:

    * the request's target is the product's own local layout (F7) --
      host state no web or workspace evidence can settle; or
    * sufficiency did not move across the last two rounds while the
      reasons stayed evidence-shaped: the evidence set is fixed at
      intake, so a further round only re-answers against the same set.

    A retrieval denial in the current answer is never this exit -- the
    in-loop correction (P2, #1118) owns that shape, and a second round
    genuinely can fix it.
    """
    if find_retrieval_denial(answer):
        return False
    reasons = [str(r) for r in (envelope.get("reasons") or [])]
    if not any(_defer_reason_is_evidence(r) for r in reasons):
        return False
    if is_product_local_request(prompt):
        return True
    if len(history) >= 2:
        current = _envelope_observed(history[-1].get("jev"))
        previous = _envelope_observed(history[-2].get("jev"))
        previous_reasons = [
            str(r) for r in
            ((history[-2].get("jev") or {}).get("reasons") or [])]
        if (current is not None and previous is not None
                and current <= previous
                and any(_defer_reason_is_evidence(r)
                        for r in previous_reasons)):
            return True
    return False


def _answerless_statement(web, web_sources, failure):
    """The no-model-call terminal for an answerless run (T5, #1141).

    Composed from the run's own record when the answer pool produced
    no usable content and no budget survives for another attempt: the
    evidence state (when retrieval ran) and what the pool actually
    returned, naming what could not be obtained. It invents no answer
    -- but unlike the bare provider string it replaces, it tells the
    user what happened and what would have to change.
    """
    lines = []
    if web:
        lines.append(evidence_state_statement(web_sources))
        lines.append("")
    detail = str(failure or "").strip()
    if len(detail) > 600:
        detail = detail[:600].rstrip() + "..."
    lines.append(
        "No answer could be delivered for this request in this run: "
        "the answer pool produced no usable content on any attempted "
        "model, and the run's remaining budget did not permit another "
        "attempt. What the pool returned: "
        + (detail or "every attempt errored or returned unusable content")
        + ". No answer is invented in its place; the request can be "
        "retried when the pool has capacity.")
    return "\n".join(lines)


def _request_identity(prompt: str) -> str:
    """Normalised identity of the effective request, for checkpoint binding."""
    return " ".join(str(prompt or "").split()).lower()


def _chat_receipt_id(request_id: str, generation: int, kind: str,
                     round_no: int) -> str:
    """Name an answer/review receipt under its context generation (#776).

    A resume that invalidates the checkpoint context rebuilds it and clears
    the checkpoint answer, so the new generation must not find the previous
    generation's completed receipt. Accounting history is untouched: older
    receipts stay in the lifecycle usage under their own keys.
    """
    return f"{request_id}:chat-{kind}:{int(generation)}:{int(round_no)}"


class HourglassLifecycleMixin:
    """The Jev-reviewed answer route and its checkpoint helpers."""

    def _hourglass_workspace_candidates(
            self, prompt: str, *, repo_files: Optional[List[str]] = None) -> List[str]:
        if self.root_dir is None:
            return []
        candidates = discover_target_files(prompt, self.root_dir)
        if is_comprehensive_workspace_inspection_request(prompt):
            inventory = (repo_files if repo_files is not None else
                         enumerate_repo_files(self.root_dir, limit=1000))
            return workspace_review_candidates(
                prompt, inventory, max_files=_MAX_WORKSPACE_REVIEW_FILES,
                preferred=candidates)
        if not candidates:
            candidates = keyword_fallback(
                prompt, enumerate_repo_files(self.root_dir),
                max_files=_MAX_HOURGLASS_CONTEXT_FILES)
        return candidates[:_MAX_HOURGLASS_CONTEXT_FILES]
    def _hourglass_request_context(self, prompt: str, web: bool = False,
                                  workspace: bool = True,
                                  web_prompt: Optional[str] = None,
                                  session_id: Optional[str] = None,
                                  jev_policy=None,
                                  plan=None, approval=None,
                                  request_id: str = ""):
        """Gather a bounded, cheap intake brief for a non-edit request.

        Intake is local and deterministic: explicit paths win, then filename
        overlap, then no context.  It never feeds an unbounded repository to a
        model.  Web evidence is added only when the caller explicitly enables
        the existing bounded web lane.
        """
        files = {}
        broad_review = bool(
            workspace
            and is_comprehensive_workspace_inspection_request(prompt))
        repo_inventory = None
        if broad_review and self.root_dir is not None:
            repo_inventory = enumerate_repo_files(self.root_dir, limit=1000)
        if self.root_dir is not None and workspace:
            candidates = self._hourglass_workspace_candidates(
                prompt, repo_files=repo_inventory)
            for rel in candidates:
                try:
                    path = resolve_workspace_path(
                        self.root_dir, rel, must_exist=True)
                    if path.is_file():
                        files[rel] = path.read_text(encoding="utf-8", errors="replace")
                except (OSError, HarnessError):
                    continue
        context_limit = (_MAX_WORKSPACE_REVIEW_CHARS if broad_review
                         else _MAX_HOURGLASS_CONTEXT_CHARS)
        context_tokens = (_MAX_WORKSPACE_REVIEW_TOKENS if broad_review else 1800)
        summary = prompt
        if broad_review:
            top_level_counts: Dict[str, int] = {}
            for rel in repo_inventory or []:
                top = rel.split("/", 1)[0]
                top_level_counts[top] = top_level_counts.get(top, 0) + 1
            inventory_note = ", ".join(
                f"{name}: {count}" for name, count in
                sorted(top_level_counts.items(), key=lambda item: (-item[1], item[0]))[:12])
            summary = (
                f"{prompt}\n\nRead-only repository review scope: the inventory "
                f"contains up to {len(repo_inventory or [])} eligible files; "
                f"{len(files)} files were selected using project guidance, "
                "design/roadmap documents, manifests, source entry points, and "
                "tests as selection priorities. Top-level inventory counts: "
                f"{inventory_note or 'no files found'}. Treat this as a bounded "
                "review sample: ground findings in the selected evidence and "
                "name important areas that were not inspected instead of "
                "claiming exhaustive coverage.")
        gathered_tokens = estimate_prompt_tokens(
            summary + "".join(files[path] for path in sorted(files)))
        if gathered_tokens < CONDENSE_MIN_TOKENS:
            # F8 (#1136): below the floor there is nothing to condense --
            # the brief cannot be smaller than its input, so the
            # MicroBrief stage can only cost, never save (in the owner's
            # trace it ran over a ~110-token context). Skip the distill
            # call: the answer seat reads the gathered material plainly,
            # and the marker brief carries no file content (briefs never
            # carry raw bodies at any size). The brief_built ledger
            # event below still records the intake -- with
            # condensed=False -- because the event is the request's
            # context linkage (HV-2), not a claim that condensation ran.
            lines = []
            if summary:
                lines.append(f"CONTEXT SUMMARY:\n{summary.strip()}\n")
            for path in sorted(files):
                lines.append(f"--- File: {path} ---")
                lines.append(files[path].strip())
            context = "\n".join(lines).strip()[:context_limit]
            brief = MicroBrief(
                summary=summary, condensed=False,
                estimated_tokens=estimate_prompt_tokens(context))
        else:
            brief = distill_context(
                files=files, summary=summary, max_tokens=context_tokens)
            context = brief.to_prompt_context()[:context_limit]
        # HV-2 evidence: the intake brief is a ledger event, not a
        # private step -- site=hourglass, schema-v2 pack attached to the
        # MicroBrief when one was distilled; below the F8 floor the
        # event records condensed=False for the plain intake.
        request_ledger = ledger_for(self.settings, caller="agent")
        if request_ledger is not None:
            event = {"site": "hourglass", "schema": 2,
                     "condensed": brief.condensed,
                     **brief.ledger_fields()}
            if session_id is not None:
                event["task_id"] = session_id
            request_ledger.append("brief_built", **event)
        web_sources = []
        detour_note = None
        if web:
            # #342: the route, the caller's flag and the text heuristics are
            # proposals only. Without a plan this lane already accepted, no
            # search, fetch or browser render may run.
            plan_check = validate_plan(
                plan, request_id=request_id, prompt=prompt,
                capabilities=("search", "fetch"), approval=approval)
            if not plan_check.ok:
                emit("research_plan_gate", phase="blocked",
                     code=plan_check.code, lane="hourglass")
                web = False
                detour_note = ("blocked: no accepted research plan "
                               f"({plan_check.code})")
        if web and research_detour_blocked(prompt):
            # #542: the request's end state is an artifact, so web-research
            # planning adds nothing and would consume the run. Record the
            # block and continue on the direct/build path.
            emit("research_detour_blocked", lane="hourglass",
                 note="request ends in an artifact; direct path")
            web = False
            detour_note = ("blocked: request ends in an artifact; "
                           "answered on the direct path")
        if web:
            # D7 (#1118): reuse this request tree's gathered+reviewed
            # evidence for an identical intake instead of re-searching,
            # re-fetching and re-reviewing on every lane re-entry. The
            # scope id is bumped once per top-level hourglass run, so the
            # reuse never crosses into a later request. A failed gather is
            # not cached -- its placeholder is a per-build disclosure, and
            # a re-entry may legitimately retry it.
            plan_key = ""
            if plan is not None:
                try:
                    plan_key = str(plan.hash())
                except Exception:  # a plan that cannot hash cannot key
                    plan_key = ""
            cache_key = (
                int(getattr(self, "_web_evidence_scope_value", 0) or 0),
                session_id or "",
                hashlib.sha256(
                    (web_prompt or prompt).encode("utf-8")).hexdigest()[:16],
                plan_key)
            cache = getattr(self, "_web_evidence_cache", None)
            if cache is None:
                cache = self._web_evidence_cache = {}
            # T2 (#1136, F2): evidence carried across the plan-lane
            # escalation outranks even this tree's own cache -- it is the
            # admitted set the escalating lane judged with, handed over
            # so this re-entry does not re-search. The research-plan gate
            # above still ran; carried evidence never widens retrieval.
            carried = self._carried_escalation_context(session_id, prompt)
            carried_sources = (
                carried.get("web_sources")
                if isinstance(carried, dict) else None)
            if isinstance(carried_sources, list) and carried_sources:
                web_sources = [dict(s) for s in carried_sources
                               if isinstance(s, dict)]
                emit("web_evidence_carried", task_id=session_id,
                     sources=len(web_sources))
            elif cache_key in cache:
                web_sources = list(cache[cache_key])
                emit("web_evidence_reused", task_id=session_id,
                     sources=len(web_sources))
            else:
                gather_failed = False
                try:
                    web_sources = self._gather_web_context(
                        web_prompt or prompt, jev_policy=jev_policy,
                        task_id=session_id, plan=plan, approval=approval,
                        request_id=request_id)
                except (ToolCancelled, ProviderSpendLimitError):
                    raise
                except Exception as exc:  # context failure must not kill the lane
                    gather_failed = True
                    web_sources = [{"kind": "web", "ok": False,
                                    "note": f"web tools error: {type(exc).__name__}"}]
                if not gather_failed:
                    cache[cache_key] = list(web_sources)
                    while len(cache) > 8:
                        cache.pop(next(iter(cache)))
            if (is_site_audit_request(web_prompt or prompt)
                    or referential(prompt)):
                target = extract_site_target(web_prompt or prompt)
                if target and not plan_authorizes_url(plan, target):
                    # #342/#426: the direct renderer is its own network path;
                    # an incidental or quoted URL is not an accepted action.
                    emit("site_evidence", phase="skipped", url=target,
                         reason="not_in_accepted_plan")
                elif target:
                    try:
                        evidence = render_site_evidence(
                            target,
                            screenshot_dir=(
                                Path(self.history_dir) / "site_evidence"
                                if self.history_dir else None))
                        web_sources.append({
                            "kind": "browser", "ok": True,
                            "url": evidence.get("final_url") or target,
                            "title": evidence.get("title") or "",
                            "text": evidence_summary(evidence),
                        })
                    except Exception as exc:  # noqa: BLE001
                        web_sources.append({
                            "kind": "browser", "ok": False, "url": target,
                            "note": ("site drive unavailable: "
                                     f"{type(exc).__name__}: {exc}"),
                        })
            if (any(source.get("ok") for source in web_sources)
                    and not any(
                        source.get("ok")
                        and str(source.get("text") or "").strip()
                        for source in web_sources)):
                # #542: no usable text means the detour bought nothing. Abort
                # it in the record instead of continuing the plan around it.
                emit("research_detour_aborted", lane="hourglass",
                     note="every gathered source was empty")
                detour_note = ("aborted: every gathered source returned "
                               "0 chars")
            for source in web_sources:
                if source.get("kind") == "reviewer":
                    # #660 line 1: disclose a reviewer outage in the evidence
                    # block; withheld results must never read as "nothing found".
                    context += ("\n\nEVIDENCE REVIEW: "
                                + str(source.get("note") or "results withheld"))
                    continue
                if source.get("ok"):
                    body = str(source.get("text") or "")[:_MAX_WEB_CONTEXT_CHARS]
                    context += (f"\n\nWEB EVIDENCE ({source_label(source)}): "
                                f"{source.get('title') or ''} "
                                f"{source.get('url') or ''}\n" + body)
            context = context[:context_limit]
        if detour_note is not None:
            web_sources.append({"kind": "detour", "ok": False,
                                "note": detour_note})
        emit("context_condensed", estimated_tokens=brief.estimated_tokens,
             condensed=brief.condensed,
             files=list(files), web_sources=len(web_sources),
             scope=("repository-review" if broad_review else
                    "targeted-workspace" if workspace else "none"))
        return context, files, brief, web_sources

    def _answer_ladder(self):
        """The answer seat's ladder, cheapest rung first: the configured
        panel/scout pool, then judge, convergence, and escalation rungs."""
        ladder = []
        for source in (getattr(self.settings, "panel_pool", ()),
                       (getattr(self.settings, "judge", None),),
                       (getattr(self.settings, "convergence_model", None),),
                       getattr(self.settings, "escalation_pool", ())):
            for model in source:
                if model and model not in ladder:
                    ladder.append(model)
        return ladder

    def _hourglass_answer_once(self, prompt: str, context: str,
                               prior: Optional[Dict[str, Any]] = None,
                               model_offset: int = 0,
                               cancel_check=None, governor=None,
                               api_key=None, past_turns=None,
                               remembered: str = "",
                               web: bool = False,
                               web_sources=None,
                               max_tokens: Optional[int] = None,
                               reasoning_effort: Optional[str] = None,
                               token_budget: Optional[Any] = None,
                               exclude_models=()) -> Dict[str, Any]:
        """Run one cheap-to-capable answer attempt through the shared ladder."""
        if cancel_check and cancel_check():
            raise ToolCancelled("Prompt execution was cancelled by user")
        if governor is None:
            api_key, governor = governor_for(self.settings,
                                            transport=self.transport)
        if api_key is None:
            api_key = resolve_api_key()
        gov = governor
        target_tokens, lane_effort = effective_lane_policy(
            "answer", max_tokens=max_tokens, reasoning_effort=reasoning_effort)
        # The ordinary chat helper puts the judge first because it optimizes
        # structured chat.  The all-request answer loop instead starts with
        # the configured panel/scout pool, then adds judge and escalation
        # rungs; this keeps the first paid attempt cheap and capability grows
        # only when Jev asks for another iteration.
        ladder = self._answer_ladder()
        if not ladder:
            raise HarnessError("answer ladder is empty")
        start = max(0, min(int(model_offset), len(ladder) - 1))
        ordered = ladder[start:] + ladder[:start]
        system = DEFAULT_CHAT_SYSTEM_PROMPT
        if getattr(self, "script_proposals", False):
            system += "\n\n" + _SCRIPT_CAPABILITY_NOTE
        if web:
            _allowed, _any = resolve_fetch_allowlist(self.settings)
            if _any:
                hosts = "any public website (SSRF-guarded)"
            else:
                hosts = ", ".join(sorted(_allowed)) or "(none configured)"
            # D3 (#1118): the capability note asserts results follow below.
            # The note stays (the tools were attached), but over an empty
            # evidence set the no-evidence rider follows it, so the model
            # is told the true evidence state instead of discovering an
            # absence the prompt denied.
            system += "\n\n" + _WEB_CAPABILITY_NOTE.format(hosts=hosts)
            if not any(source.get("ok") for source in (web_sources or [])):
                system += "\n\n" + _NO_EVIDENCE_NOTE
            lines = []
            for source in (web_sources or []):
                if source.get("ok"):
                    lines.append(f"SOURCE ({source_label(source)}): {source.get('title') or ''} {source.get('url')}\n" + str(source.get("text") or "")[:_MAX_WEB_CONTEXT_CHARS])
                else:
                    # A failed source read nothing, so it carries no
                    # evidence provenance -- only the kind that failed.
                    lines.append(f"SOURCE ({source.get('kind')}) FAILED: {source.get('url') or ''} {source.get('note')}")
            if lines:
                system += ("\n\n[Web tool results for this turn -- cite only "
                           "these; do not invent others. " + _EVIDENCE_LEGEND
                           + "]\n" + "\n\n".join(lines))
        else:
            system += "\n\n" + _NO_WEB_DISCLOSURE
        if context:
            system += ("\n\n[Retained local context — use it as evidence, "
                       "but do not claim facts that it does not contain]\n"
                       + context)
        user = prompt
        if prior:
            user += ("\n\n[Previous candidate and bounded Jev review]\n"
                     "Candidate answer:\n"
                     + str(prior.get("answer") or "")[:2400]
                     + "\nJev review:\n"
                     + str(prior.get("feedback") or "")[:1200]
                     + "\nProduce a fresh, corrected answer. Do not mention the "
                       "review process unless it helps the user.")
        if remembered:
            system += "\n\n" + remembered
        if jev_mentioned(user):
            system += "\n\n" + jev_identity_block()
        messages = [{"role": "system", "content": system}]
        for turn in (past_turns or []):
            if "role" in turn and "content" in turn:
                messages.append({"role": str(turn["role"]),
                                 "content": str(turn["content"])})
            elif turn.get("prompt"):
                messages.append({"role": "user", "content": turn["prompt"]})
                if turn.get("response"):
                    messages.append({"role": "assistant",
                                     "content": turn["response"]})
            elif turn.get("response"):
                messages.append({"role": "assistant", "content": turn["response"]})
        messages.append({"role": "user", "content": user})
        attempts = []
        ladder_known = 0.0
        ladder_unknown = 0.0
        ladder_usage_unknown = False
        # T5 (#1141): the models this attempt actually dispatched to,
        # shared with the caller through the instance so the answerless
        # fallback can exclude them -- a rung that just 429'd or
        # returned reasoning-only content is not retried as the
        # "surviving" backend.
        attempted_models: List[str] = []
        self._answer_attempted_models = attempted_models
        best_truncated_content = None
        best_truncated_model = None
        best_truncated_cost = 0.0
        from .availability import (
            default_ledger as _availability,
            failover_models as _failover_models,
        )

        _ledger = _availability()
        # #1108: the answer ladder writes a model_result row per attempt,
        # like every other lane -- before this cure its model choices left
        # no per-call ledger record at all. Rows carry the governor's
        # receipt fields; the ledger stamps the receipt id.
        try:
            _result_ledger = ledger_for(self.settings, caller="agent")
        except Exception:
            _result_ledger = None

        def _record_attempt(model, status, cost, error=None, **usage_evidence):
            if _result_ledger is None:
                return
            fields = dict(event_note="hourglass", model=model,
                          task_type="answer", json_expected=False,
                          json_ok=None, status=status, cost=cost)
            fields.update(gov.receipt_fields(model, "hourglass"))
            if error:
                fields["error"] = error
            fields.update(usage_evidence)
            try:
                _result_ledger.append("model_result", stamp_receipt=True,
                                      **fields)
            except Exception:
                # Evidence is best-effort on this lane (the #207 posture
                # the probe paths already use): the hourglass wrote no
                # rows at all before #1108, so an unresolvable or broken
                # ledger -- a stub settings object, a ledger-free facade
                # -- must never fail the answer the row would record.
                pass

        _prefer_free = bool(getattr(self.settings, "use_free", False))
        _local_pool = getattr(self.settings, "local_pool", None)
        _candidates = self._rate_circuit.available(ordered) or ordered
        active_ladder = list(
            _failover_models(_candidates, _local_pool, prefer_free=_prefer_free)
            or _ledger.order(_candidates, prefer_free=_prefer_free)
        )
        _failover_extended = False
        for model in active_ladder:
            if exclude_models and model in exclude_models:
                continue
            if (
                _failover_extended
                and model in _candidates
                and "/" in str(model)
                and _ledger.is_excluded(model)
            ):
                continue
            if cancel_check and cancel_check():
                exc = ToolCancelled("Prompt execution was cancelled by user",
                                    known_cost=ladder_known, usage_unknown=ladder_usage_unknown)
                exc.reserved_cost = ladder_unknown
                exc.cost_accounted = True
                raise exc
            full_prompt = "\n".join(str(message.get("content") or "") for message in messages)
            slots = route_reservation_slots(model, lane_effort)
            allocated_tokens = _resolve_lane_max_tokens(
                gov, model, full_prompt, target_tokens, token_budget=token_budget,
                wire_slots=slots)
            if allocated_tokens < 1:
                attempts.append(f"{model}: insufficient budget for output tokens")
                continue
            attempted_models.append(model)
            try:
                gov.preflight(full_prompt, [("answer", model, allocated_tokens, 0)
                                            for _ in range(slots)])
                status, response = chat_routed(
                    transport=self.transport, api_key=api_key, model=model,
                    messages=messages, max_tokens=allocated_tokens,
                    reasoning_effort=lane_effort, governor=gov,
                    bill_to_governor=True)  # route atomically reserves and settles
            except ToolCancelled as exc:
                if getattr(exc, "cost_accounted", False) and not getattr(exc, "ledger_recorded", False):
                    _record_attempt(model, "error", float(exc.known_cost or 0.0), error=str(exc),
                                    **({"usage_unknown": True, "reserved_cost": float(getattr(exc, "reserved_cost", 0.0) or 0.0)}
                                       if exc.usage_unknown else {}))
                exc.add_known_cost(ladder_known)
                exc.reserved_cost = max(0.0, float(getattr(exc, "reserved_cost", 0.0) or 0.0)) + ladder_unknown
                exc.usage_unknown = bool(exc.usage_unknown or ladder_usage_unknown)
                raise
            except ProviderSpendLimitError as exc:
                # #538: provider exhaustion is an availability outcome for THIS
                # backend. Record it and rotate; stopping here deferred the
                # request while other configured backends were unprobed.
                from .availability import record_error

                record_error(model, exc, kind="spend_exhausted")
                if not _failover_extended:
                    _extra = _failover_models(
                        _candidates, _local_pool, prefer_free=_prefer_free
                    )
                    if _extra:
                        _failover_extended = True
                        for _m in _extra:
                            if _m not in active_ladder:
                                active_ladder.append(_m)
                attempts.append(f"{model}: {exc}")
                known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0)) if getattr(exc, "cost_accounted", False) else 0.0
                ladder_known += known
                _record_attempt(model, "error", 0.0 if getattr(exc, "ledger_recorded", False) else known, error=str(exc))
                emit("rotation", model=model, reason="answer_ladder_advance",
                     note=str(exc))
                continue
            except HarnessError as exc:
                attempts.append(f"{model}: {exc}")
                known = max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0)) if getattr(exc, "cost_accounted", False) else 0.0
                ladder_known += known
                unresolved = {}
                if getattr(exc, "cost_accounted", False) and getattr(exc, "usage_unknown", False):
                    ladder_usage_unknown = True
                    reserved = max(0.0, float(getattr(exc, "reserved_cost", 0.0) or 0.0))
                    ladder_unknown += reserved
                    unresolved = {"usage_unknown": True, "reserved_cost": reserved}
                _record_attempt(model, "error", 0.0 if getattr(exc, "ledger_recorded", False) else known,
                                error=str(exc), **unresolved)
                if "429" in str(exc) or "rate limit" in str(exc).lower():
                    self._rate_circuit.note_rate_limited(model)
                continue
            if status != 200:
                attempts.append(f"{model}: HTTP {status}")
                known = _reported_cost(response)
                if known:
                    record_lane_actual(gov, response, known, model)
                ladder_known += known
                unresolved = route_unknown_evidence(response, gov)
                if unresolved:
                    ladder_usage_unknown = True
                    ladder_unknown += float(unresolved.get("reserved_cost") or 0.0)
                _record_attempt(model, "error", known, error=f"HTTP {status}", **unresolved)
                if status == 429:
                    self._rate_circuit.note_rate_limited(model)
                emit("rotation", model=model, reason="answer_ladder_advance",
                     note=f"HTTP {status}")
                continue
            content, finish_reason, cost, is_byok = \
                extract_content_and_cost(response)
            if is_byok:
                gov.record_byok(model)
                attempts.append(f"{model}: BYOK route refused")
                _record_attempt(model, "error", 0.0,
                                error="BYOK route refused")
                continue
            if cost:
                record_lane_actual(gov, response, cost, model)
            ladder_known += cost
            usable, why = assess_output(content, finish_reason)
            if usable and looks_truncated(content):
                usable, why = False, "response truncated mid-body"
            if not usable:
                attempts.append(f"{model}: {why}")
                _record_attempt(model, "error", cost, error=why)
                if content and len(content) > len(best_truncated_content or ""):
                    best_truncated_content = content
                    best_truncated_model = model
                    best_truncated_cost = cost
                emit("rotation", model=model, reason="answer_ladder_advance",
                     note=why)
                continue
            _record_attempt(model, "ok", cost)
            return {"model": model, "answer": content.strip(), "cost": ladder_known,
                    "truncated": False,
                    **({"selected_cost": cost} if ladder_known != cost else {}),
                    **({"usage_unknown": True, "unknown_liability": ladder_unknown} if ladder_usage_unknown else {})}
        if best_truncated_content:
            return {
                "model": best_truncated_model,
                "answer": best_truncated_content.strip() + TRUNCATION_NOTICE,
                "cost": ladder_known,
                "truncated": True,
                **({"selected_cost": best_truncated_cost} if ladder_known != best_truncated_cost else {}),
                **({"usage_unknown": True, "unknown_liability": ladder_unknown} if ladder_usage_unknown else {}),
            }
        exc = HarnessError("answer failed on every ladder model: " + "; ".join(attempts))
        exc.known_cost = ladder_known
        exc.reserved_cost = ladder_unknown
        exc.usage_unknown = ladder_usage_unknown
        exc.cost_accounted = True
        raise exc

    def _answer_attempt_receipt(self, *args, **kwargs):
        """A finished-but-exhausted ladder still has billable/unknown usage.

        Record an ordinary completed lifecycle receipt for the bounded ladder
        walk, even when it yields no usable answer. The caller owns the next
        fallback; replaying this receipt cannot redispatch or rebill it.
        """
        try:
            return self._hourglass_answer_once(*args, **kwargs)
        except HarnessError as exc:
            if not str(exc).startswith("answer failed on every ladder model"):
                raise
            return {"exhausted": True, "failure": str(exc), "answer": "", "model": None,
                    "cost": max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0)),
                    "usage_unknown": bool(getattr(exc, "usage_unknown", False)),
                    "unknown_liability": max(0.0, float(getattr(exc, "reserved_cost", 0.0) or 0.0))}
    @staticmethod
    def _jev_answer_envelope(result, structural: Dict[str, Any],
                             threshold: float) -> Dict[str, Any]:
        answers = result.answers if isinstance(result.answers, dict) else {}
        sufficient = structural.get("answer_sufficient")
        native = bool(structural.get("native"))
        passed = bool(native and isinstance(sufficient, (int, float))
                      and float(sufficient) >= threshold
                      and not bool(structural.get("iteration_required")))
        return {
            "native": native,
            "is_fallback": bool(result.is_fallback),
            "fallback_reason": result.fallback_reason,
            "verdict": result.verdict,
            "supported": result.supported,
            "answers": answers,
            "reasons": list(result.reasons or []),
            "cost": float(structural.get("cost") or 0.0),
            "input_tokens": int(structural.get("input_tokens") or 0),
            "output_tokens": int(structural.get("output_tokens") or 0),
            "model": result.model,
            "pack_version": structural.get("pack_version"),
            "confidence": {
                "threshold": threshold,
                "observed": sufficient,
                "passed": passed,
                "source": "jev.noul.answer_sufficient",
            },
        }
    def _persist_chat_checkpoint(self, session_id: str,
                                 checkpoint: ChatResumePayload) -> None:
        try:
            save_chat_checkpoint(session_id, checkpoint, self.history_dir)
        except (HarnessError, OSError, TypeError, ValueError) as exc:
            emit("chat_checkpoint_unavailable",
                 error_type=type(exc).__name__)
    def _clear_chat_checkpoint(self, session_id: str) -> None:
        try:
            clear_chat_checkpoint(session_id, self.history_dir)
        except (HarnessError, OSError):
            emit("chat_checkpoint_clear_failed", session_id=session_id)
    @staticmethod
    def _restore_continuation_budget(gov, checkpoint, lifecycle_state):
        """Rehydrate the canonical provider ledger, preserving display cursor.

        A provider receipt can land before its legacy checkpoint. Charge its
        known/unknown liability into the *fresh* governor before any new
        dispatch. Replay later advances the checkpoint's display cursor; it
        cannot book the already restored amount again.
        """
        prior_known = max(0.0, float(checkpoint.get("known_cost") or 0.0))
        prior_unknown = max(0.0, float(checkpoint.get("unknown_liability") or 0.0))
        usage = lifecycle_state["usage"]
        rehydrate_known = max(prior_known, float(usage.get("known_cost") or 0.0))
        rehydrate_unknown = max(prior_unknown, float(usage.get("unknown_liability") or 0.0))
        if rehydrate_known:
            gov.record_actual(rehydrate_known, "chat-continuation", lane="answer")
        if rehydrate_unknown:
            gov.retain_unknown(rehydrate_unknown, "cancelled-chat-provider-call")
            checkpoint["unknown_liability"] = rehydrate_unknown
            checkpoint["usage_unknown"] = True
        return prior_known

    @staticmethod
    def _checkpoint_interruption(checkpoint: ChatResumePayload, exc: Exception,
                                 known_cost: float) -> None:
        checkpoint["status"] = "interrupted"
        checkpoint["known_cost"] = round(
            max(0.0, float(known_cost or 0.0)
                + float(getattr(exc, "known_cost", 0.0) or 0.0)), 8)
        reserved = max(0.0, float(getattr(exc, "reserved_cost", 0.0) or 0.0))
        if getattr(exc, "usage_unknown", False) and reserved:
            checkpoint["unknown_liability"] = round(
                max(0.0, float(checkpoint.get("unknown_liability") or 0.0))
                + reserved, 8)
        checkpoint["usage_unknown"] = bool(
            checkpoint.get("usage_unknown") or getattr(exc, "usage_unknown", False))
    def _checkpoint_context_reusable(
            self, checkpoint: ChatResumePayload, prompt: str, *,
            retrieval_allowed: bool = True
    ) -> Tuple[bool, str]:
        """Whether a resumed checkpoint's gathered context may be reused.

        Reuse is bound to the *current* effective request and its retrieval
        decision (#344): a saved context belongs to the request that produced
        it, so a changed request cannot inherit its evidence, web evidence is
        incompatible with a turn that declines retrieval, and evidence older
        than ``_CONTEXT_REUSE_MAX_AGE_S`` is stale regardless of whether this
        turn asked for web -- an answer route that reuses day-old snippets is
        the case this predicate exists to stop.

        Returns ``(reusable, reason)``; ``reason`` is the recorded why-not.
        """
        if not isinstance(checkpoint.get("context"), str):
            return False, "no-saved-context"
        # ``request_prompt`` is what this build records; checkpoints written
        # before it existed still carry the request that produced the context
        # as ``prompt``, and continuation reuse binds to that just as strictly.
        saved_prompt = checkpoint.get("request_prompt")
        if saved_prompt is None:
            saved_prompt = checkpoint.get("prompt")
        if (not isinstance(saved_prompt, str)
                or _request_identity(saved_prompt)
                != _request_identity(prompt)):
            return False, "request-changed"
        if not self._hourglass_context_matches(checkpoint):
            return False, "workspace-changed"
        sources = checkpoint.get("web_sources") or []
        if sources and not retrieval_allowed:
            # Evidence gathered for a research decision is not evidence for a
            # turn that declined retrieval; inheriting it would answer from
            # sources the current request never asked for.
            return False, "retrieval-declined"
        if sources:
            try:
                age = time.time() - float(
                    checkpoint.get("context_updated_at") or 0.0)
            except (TypeError, ValueError):
                return False, "unreadable-context-age"
            if age > _CONTEXT_REUSE_MAX_AGE_S:
                return False, "evidence-stale"
        return True, "reusable"

    def _saved_route_decision_reusable(
            self, checkpoint: ChatResumePayload, prompt: str,
            plan: Optional[Any] = None,
            approval: Optional[Any] = None,
    ) -> Tuple[bool, str]:
        """Whether a resumed checkpoint's saved route decision still applies.

        The saved ``route_preflight`` is the routing receipt: it records what
        Jev, or the simple strategy fallback, chose for the request that
        produced it -- including whether the choice was native. Reusing it for a
        different request would inherit a routing judgment nothing made, so a
        resumed turn with a changed request must ask again instead of adopting
        the old decision (#344). An unchanged continuation still reuses it, and
        does not pay for the review twice.

        Returns ``(reusable, reason)``; ``reason`` is the recorded why-not.
        """
        saved = checkpoint.get("route_preflight")
        if not isinstance(saved, dict) or not saved:
            return False, "no-saved-route"
        # ``route_request_prompt`` is the request the decision was made for.
        # Checkpoints written before it existed carry that request as
        # ``prompt``, and the binding is just as strict for them.
        recorded = checkpoint.get("route_request_prompt")
        if recorded is None:
            recorded = checkpoint.get("prompt")
        if not isinstance(recorded, str) or not recorded.strip():
            return False, "route-request-unknown"
        if _request_identity(recorded) != _request_identity(prompt):
            return False, "request-changed"
        return self._saved_route_plan_reusable(checkpoint, plan, approval)

    @staticmethod
    def _saved_route_plan_reusable(
            checkpoint: ChatResumePayload,
            plan: Optional[Any], approval: Optional[Any]
    ) -> Tuple[bool, str]:
        """Whether the saved decision was made under this accepted plan.

        #344: a routing decision is bound to the request AND to the approved
        research plan the retrieval was authorized under. A checkpoint that
        records a plan cannot be reused without that same plan and its native
        accepting receipt; a checkpoint written before plan binding (no plan
        field at all) keeps its original, request-only binding, so an existing
        save does not lose reuse for a field it never had.
        """
        saved = str(checkpoint.get("approved_plan_hash") or "")
        current = ""
        if plan is not None:
            hasher = getattr(plan, "hash", None)
            current = str(hasher() or "") if callable(hasher) else ""
        if not saved and not current:
            return True, "reusable"
        if not saved:
            # The live request carries an accepted plan the checkpoint never
            # saw: its route decision did not judge that plan.
            return False, "plan-unrecorded"
        if not current:
            return False, "plan-unknown"
        if saved != current:
            return False, "plan-changed"
        receipt = checkpoint.get("plan_approval")
        if not isinstance(receipt, dict) or not receipt:
            return False, "plan-receipt-missing"
        if not receipt.get("native"):
            return False, "plan-receipt-not-native"
        if str(receipt.get("decision") or "") != "accept":
            return False, "plan-receipt-declined"
        if str(receipt.get("plan_hash") or "") != saved:
            return False, "plan-receipt-mismatch"
        if approval is not None and str(
                getattr(approval, "plan_hash", "") or "") not in ("", saved):
            return False, "plan-approval-mismatch"
        return True, "reusable"

    @staticmethod
    def _recorded_plan(checkpoint: ChatResumePayload) -> Optional[ResearchPlan]:
        """Rebuild the plan body a checkpoint recorded, or ``None``.

        #344: the checkpoint stores the accepted plan's canonical payload
        beside its hash. A resume that supplies no plan used to fail the route
        binding with ``plan-unknown`` and pay for a second route review even
        though the checkpoint held the plan that review judged. A body that no
        longer hashes to the recorded value, or that does not parse, returns
        ``None`` so the route is decided again rather than inherited.
        """
        saved = str(checkpoint.get("approved_plan_hash") or "")
        if not saved:
            return None
        plan = ResearchPlan.from_payload(checkpoint.get("research_plan_body"))
        if plan is None or plan.hash() != saved:
            return None
        return plan

    def _hourglass_context_matches(self, checkpoint: ChatResumePayload) -> bool:
        expected_root = str(checkpoint.get("workspace_root") or "")
        actual_root = str(self.root_dir or "")
        if expected_root != actual_root:
            # Temporary directories on macOS are commonly exposed through
            # /var while Path.resolve() stores /private/var. Treat those as
            # the same selected workspace, but fail closed for missing or
            # malformed checkpoint paths.
            if not expected_root or self.root_dir is None:
                return False
            try:
                if Path(expected_root).resolve(strict=True) != \
                        self.root_dir.resolve(strict=True):
                    return False
            except (OSError, RuntimeError, ValueError):
                return False
        if (self.root_dir is not None
                and bool(checkpoint.get("workspace_context_used"))):
            prompt = checkpoint.get("prompt")
            if not isinstance(prompt, str):
                return False
            current_files = self._hourglass_workspace_candidates(prompt)
            saved_files = checkpoint.get("context_files") or []
            if (not isinstance(saved_files, list)
                    or sorted(current_files) != sorted(saved_files)):
                return False
        hashes = checkpoint.get("file_hashes") or {}
        if not isinstance(hashes, dict):
            return False
        for rel, expected in hashes.items():
            try:
                path = resolve_workspace_path(
                    self.root_dir, rel, must_exist=True)
                actual = hashlib.sha256(
                    path.read_bytes()).hexdigest()
            except (OSError, HarnessError, TypeError):
                return False
            if actual != expected:
                return False
        return True
    def _research_plan_decision(
            self, prompt: str, *, policy, request_id: str,
            task_id: Optional[str] = None, now: Optional[float] = None,
            capabilities: Tuple[str, ...] = ("search", "fetch"),
            saved_plan: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Any], Optional[Any], Dict[str, Any]]:
        """Propose a research plan and band one native judgment on it.

        #342: the proposal, the single native judgment and the validation band
        are owned by :func:`harness.research_plan.decide_research_plan`, so the
        chat lane and this lane cannot drift. Only an accepted plan returns an
        approval here.
        """
        return decide_research_plan(
            prompt, policy=policy, request_id=request_id, task_id=task_id,
            now=now, capabilities=capabilities, saved_plan=saved_plan)

    def run_hourglass_request(
            self, prompt: str, *, session_id: Optional[str] = None,
            cancel_check=None, web: bool = False,
            confidence_threshold: Optional[float] = None,
            max_rounds: int = _MAX_HOURGLASS_ANSWER_ROUNDS,
            auto_apply: bool = False,
            max_tokens: Optional[int] = None,
            reasoning_effort: Optional[str] = None,
            token_budget: Optional[Any] = None,
            max_wall_seconds: Optional[float] = None,
            request_preflight: Optional[Dict[str, Any]] = None,
            resume_state: Optional[ChatResumePayload] = None,
            research_plan: Optional[Any] = None,
            plan_approval: Optional[Any] = None) -> Dict[str, Any]:
        """Run the all-request composition used by external local drivers.

        Edit requests enter the existing hourglass plan/executor lane. Direct
        answers use local context intake, the cheapest configured answer rung,
        and native Jev sufficiency/iteration signals in a bounded escalation
        loop.  A plan signal is advisory: only an explicit edit/action request
        can cross the write boundary.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise HarnessError("Prompt cannot be empty")
        threshold = float(
            getattr(self.settings, "min_confidence",
                    _DEFAULT_HOURGLASS_CONFIDENCE)
            if confidence_threshold is None else confidence_threshold)
        if threshold < 0.0 or threshold > 1.0:
            raise HarnessError("confidence_threshold must be between 0 and 1")
        rounds = max(1, min(int(max_rounds), _MAX_HOURGLASS_ANSWER_ROUNDS))
        sid = session_id or "default"
        # T1 (#1136) request-scoping: publish THIS request's deadline
        # before ANY branch can open a handoff tree. The edit branch
        # below enters _handler_handoff() before the fall-through
        # publish, and the tree reads the published value at open -- an
        # entry publish here means the tree always inherits the CURRENT
        # request's budget, never a previous request's spent one.
        wall_budget = (DEFAULT_RUN_WALL_SECONDS if max_wall_seconds is None
                       else float(max_wall_seconds))
        self._tree_bounded_deadline(wall_budget)
        if self._handler_handoff_depth() == 0:
            # D7 (#1118): a top-level run opens a new evidence scope. Lane
            # re-entries inside the run (handoff depth >= 1) share it, so
            # gathered+reviewed evidence is gathered once per request tree.
            self._web_evidence_scope_value = int(
                getattr(self, "_web_evidence_scope_value", 0) or 0) + 1
        request_ledger = ledger_for(self.settings, caller="agent")
        ensure_offered_task_id(
            request_ledger, sid, model="(agent)", required=False,
            source="hourglass_request")
        intent = self._classify_prompt_intent(prompt)
        hourglass_policy = resolve_hourglass(self.settings)
        emit("hourglass_request", intent=intent, confidence_threshold=threshold,
             max_rounds=rounds)
        if intent == "audit" and not is_workspace_inspection_request(prompt):
            return self._handle_audit(prompt, sid, cancel_check)
        if intent == "simple-action":
            return self.run_simple_action(prompt, session_id=sid,
                                          cancel_check=cancel_check)
        if intent == "edit" and not self._handoff_suppressed("edit_lane"):
            # #1089: the edit lane can decline a no-workspace edit prompt
            # back through the router into this dispatch; the dispatch
            # spends the shared #705 handoff budget, and past it this lane
            # answers the prompt itself below instead of re-entering the
            # edit lane.
            with self._handler_handoff():
                result = self._handle_edit(
                    prompt, sid, auto_apply, cancel_check,
                    use_jev_completion=True)
            result.setdefault("hourglass", {
                "stages": ["context_intake", "planning_waist", "execution",
                           "completion_jev"],
                "source": "agent_edit_lane",
            })
            return result

        # Current-data requests earn web retrieval; workspace references are
        # handled from the selected local tree and never become web searches.
        # An explicit "do not call tools" instruction outranks every heuristic
        # that would add retrieval (issue #448).
        web = False if no_tools_requested(prompt) else (
            bool(web) or is_research_question(prompt)
            or is_current_information_request(prompt))
        # wall_budget was computed and published at this run's entry
        # (request-scoping); inside a request tree this run inherits the
        # tree's REMAINING budget instead of a fresh wall_budget -- one
        # deadline per request, however many lanes it crosses. The helper
        # also publishes the resulting deadline for any tree this run
        # opens.
        run_started = time.monotonic()
        deadline = self._tree_bounded_deadline(wall_budget)
        budget_seconds = max(0.0, deadline - run_started)
        checkpoint = dict(resume_state or {})
        resuming = bool(resume_state)
        if not resuming:
            initial_cost = max(
                0.0, float((request_preflight or {}).get("cost") or 0.0))
            checkpoint = {
                "route": "hourglass", "status": "running", "stage": "route",
                "prompt": prompt, "intent": intent,
                "web_requested": web, "workspace_root": str(self.root_dir or ""),
                "workspace_context_used": False,
                "known_cost": round(initial_cost, 8),
                "unknown_liability": 0.0,
                "max_review_rounds": rounds,
                "confidence_threshold": threshold,
                "usage_unknown": False, "next_round": 1, "rounds": [],
            }
            if isinstance(request_preflight, dict):
                checkpoint["route_preflight"] = request_preflight
            try:
                existing = self.lifecycle.load(sid)
            except HarnessError:
                # A new request supersedes a stale pre-contract checkpoint.
                self.lifecycle.clear(sid)
                existing = None
            if (request_preflight is not None and existing is not None
                    and existing["lane"] == "chat"
                    and existing["status"] in ("running", "interrupted")
                    and existing["original_request"] == prompt):
                lifecycle_state = existing
                if lifecycle_state["review"]["rounds"] == 0:
                    lifecycle_state["review"]["max_rounds"] = rounds
            else:
                lifecycle_state = self.lifecycle.begin(
                    "chat", sid, prompt, stage="route",
                    max_review_rounds=rounds,
                    data={"route": "hourglass"})
            self._persist_chat_checkpoint(sid, checkpoint)
        try:
            lifecycle_state = self.lifecycle.load(sid)
        except HarnessError:
            if not resuming:
                raise
            self.lifecycle.clear(sid)
            lifecycle_state = None
        if resuming and lifecycle_state is None:
            lifecycle_state = self.lifecycle.adopt_chat_payload(sid, checkpoint)
        if lifecycle_state is None or lifecycle_state["lane"] != "chat":
            raise HarnessError("chat request lifecycle could not be restored")
        api_key, gov = governor_for(self.settings, transport=self.transport)
        policy = policy_for(
            self.settings, transport=self.transport, governor=gov,
            ledger=ledger_for(self.settings, caller="agent"))
        policy_ledger = getattr(policy, "ledger", None)
        ensure_offered_task_id(
            policy_ledger, sid, model="(agent)", required=False,
            source="hourglass_request")
        # Durable context is assembled once, before the route decides whether
        # to ask the operator to repeat a target this session already named.
        turns = load_chat_history(sid, self.history_dir)
        memory = load_memory(self.history_dir)
        answer_tokens, _ = effective_lane_policy(
            "answer", max_tokens=max_tokens, reasoning_effort=reasoning_effort)
        history_budget = max(2400, int(answer_tokens) * 4)
        remembered = facts_block(
            memory, budget_chars=max(1200, history_budget // 2), focus=prompt)
        recent_text = "\n".join(
            f"User: {str(turn.get('prompt') or '')[:240]}\n"
            f"Assistant: {str(turn.get('response') or '')[:240]}"
            for turn in turns[-2:] if isinstance(turn, dict))
        recall = needs_earlier_context(
            prompt,
            judge=policy_recall_judge(
                policy, remembered, recent_text,
                site="chat-context", task_id=sid))
        if resuming:
            total_cost = self._restore_continuation_budget(gov, checkpoint, lifecycle_state)
        else:
            total_cost = max(0.0, float((request_preflight or {}).get("cost") or 0.0))
            if total_cost:
                gov.record_actual(total_cost, "chat-route-preflight", lane="answer")
            checkpoint["known_cost"] = round(total_cost, 8)

        route_preflight = request_preflight
        if not route_preflight and resuming:
            # A saved routing receipt belongs to the request it judged; only a
            # continuation of that same request may adopt it. A caller that
            # supplies no plan still has the plan the checkpoint recorded, so
            # the binding compares the plan the route actually judged (#344).
            judged_plan = (research_plan if research_plan is not None
                           else self._recorded_plan(checkpoint))
            route_reusable, route_reuse_reason = (
                self._saved_route_decision_reusable(
                    checkpoint, prompt, plan=judged_plan,
                    approval=plan_approval))
            route_preflight = (checkpoint.get("route_preflight")
                               if route_reusable else None)
            emit("chat_route", phase="end", reused=route_reusable,
                 reason=route_reuse_reason)
        if (not isinstance(route_preflight, dict)
                and not callable(getattr(policy,
                                         "evaluate_request_workflow", None))):
            route_preflight = {
                "source": "request-workflow-unavailable",
                "choice": None, "native": False, "cost": 0.0,
            }
        route_unknown_reason = None
        if not isinstance(route_preflight, dict):
            try:
                def evaluate_route_once():
                    route_evaluation = policy.evaluate_request_workflow(
                        {"request": prompt,
                         "remembered_facts": remembered},
                        task_id=sid, max_input_tokens=512)
                    if (not isinstance(route_evaluation, (tuple, list))
                            or len(route_evaluation) != 2
                            or not isinstance(route_evaluation[1], dict)
                            or not hasattr(route_evaluation[0], "answers")):
                        return {
                            "source": "jev_request_workflow_unusable",
                            "choice": None, "native": False, "cost": 0.0,
                        }
                    route_result, route_structural = route_evaluation
                    route_answer = (route_result.answers.get("workflow_tier")
                                    if isinstance(route_result.answers, dict)
                                    else None)
                    route_cost = route_structural.get("cost")
                    return {
                        "source": "jev_request_workflow",
                        "choice": (route_answer.get("choice")
                                   if isinstance(route_answer, dict) else None),
                        "native": not bool(getattr(
                            route_result, "is_fallback", True)),
                        "is_fallback": bool(getattr(
                            route_result, "is_fallback", True)),
                        "cost": (float(route_cost) if isinstance(
                            route_cost, (int, float)) else 0.0),
                    }

                # Bind the provider-call key to the plan as well, so a changed
                # plan does not replay a cached route decision (#79/#83). With
                # no plan the key stays the historical one: a persisted
                # unknown-completion receipt must still suppress a replay
                # instead of being billed a second time.
                _plan_tag = (str(getattr(research_plan, "hash", lambda: "")())
                             if research_plan is not None else "")
                _route_key = lifecycle_state["request_id"] + ":chat-route-review"
                if _plan_tag:
                    _route_key += ":" + _plan_tag
                route_preflight = self.lifecycle.provider_call(
                    lifecycle_state,
                    _route_key,
                    evaluate_route_once,
                    cost=lambda value: float(value.get("cost") or 0.0),
                    retry_unknown=True)
            except (ToolCancelled, ProviderUsageUnknown) as exc:
                self._checkpoint_interruption(checkpoint, exc, total_cost)
                self._persist_chat_checkpoint(sid, checkpoint)
                raise
            except HarnessError as exc:
                if "unknown completion" not in str(exc):
                    raise
                route_preflight = {
                    "source": "jev_request_workflow_unknown",
                    "choice": None, "native": False, "cost": 0.0,
                }
                route_unknown_reason = str(exc)
                checkpoint["unknown_liability"] = lifecycle_state["usage"][
                    "unknown_liability"]
                checkpoint["usage_unknown"] = bool(
                    checkpoint["unknown_liability"] or any(
                        call.get("status") == "unknown"
                        for call in lifecycle_state["usage"][
                            "provider_calls"].values()))
            if route_preflight.get("source") == "jev_request_workflow_unusable":
                emit("request_route_unusable",
                     reason_code="invalid_judgment_shape")
            total_cost += float(route_preflight.get("cost") or 0.0)
        checkpoint["route_preflight"] = route_preflight
        checkpoint["route_request_prompt"] = prompt
        checkpoint["route_recorded_at"] = time.time()
        checkpoint["known_cost"] = round(total_cost, 8)
        selected_workspace = (
            is_workspace_inspection_request(prompt)
            or route_preflight.get("choice") in {
                "workspace-inspection", "workspace_inspection"})
        if selected_workspace:
            # Explicit local-workspace intent is stronger evidence than an
            # advisory Jev route: never send a repo audit to web search.
            web = False
        elif no_tools_requested(prompt):
            # The operator forbade tools; an advisory Jev web-research route
            # cannot override that (issue #448).
            web = False
        elif (bool(route_preflight.get("native"))
              and route_preflight.get("choice") == "web-research"):
            web = True
        elif (route_preflight.get("source") == "simple_strategy"
              and route_preflight.get("choice") == "web_research"):
            web = True
        if is_product_local_request(prompt):
            # F7 (#1136): the target is the product's own local layout --
            # host state web results cannot settle, however the route was
            # proposed. The lane answers from product knowledge; when
            # sufficiency cannot be met the T3 exit labels the answer
            # unverified instead of searching or escalating.
            web = False
        if (route_preflight.get("choice") in {
                "workspace-inspection", "workspace_inspection"}
                and self.root_dir is None):
            return self._workspace_context_deferred(prompt, sid)
        saved_plan = None
        if resuming:
            # #344: a resumed turn may adopt the acceptance this checkpoint
            # recorded, but only for the identical plan; the gate decides.
            saved_plan = {
                "plan_hash": str(checkpoint.get("approved_plan_hash") or ""),
                "receipt": checkpoint.get("plan_approval"),
            }
        # Resolve the remembered target before drafting the plan so the
        # proposal, approval and execution all bind to one request text.
        # #786: previously web_prompt was appended after the plan was decided,
        # causing a request_hash mismatch in execute_plan.
        _resolved_site = sole_site(memory, session_id=sid)
        web_prompt = prompt
        if (_resolved_site and referential(prompt)
                and not any(fact in prompt.lower()
                            for fact in (_resolved_site,))):
            web_prompt = f"{prompt}\nTarget site: https://{_resolved_site}"
        if web and research_plan is None:
            # #342: route choice only proposes retrieval. The plan is proposed
            # here, judged once by native Jev, and only acceptance keeps web
            # on; a decline, an outage or an unkeyed reviewer leaves the lane
            # at zero search, zero fetch and zero renders.
            proposed, approval, plan_record = self._research_plan_decision(
                web_prompt, policy=policy,
                request_id=str(lifecycle_state["request_id"]),
                task_id=sid, now=(time.time() if saved_plan else None),
                saved_plan=saved_plan)
            total_cost += float(plan_record.get("cost") or 0.0)
            checkpoint["research_plan_gate"] = plan_record
            if proposed is not None:
                research_plan = proposed
                plan_approval = approval
            if approval is None:
                web = False
        elif web:
            reused_receipt = False
            if plan_approval is None and saved_plan:
                # A caller that re-supplies the identical plan on resume gets
                # the recorded acceptance instead of a silent decline.
                plan_approval = saved_plan_approval(
                    research_plan, plan_hash=saved_plan.get("plan_hash"),
                    receipt=saved_plan.get("receipt"))
                reused_receipt = plan_approval is not None
            check = validate_plan(
                research_plan,
                request_id=str(lifecycle_state["request_id"]),
                prompt=web_prompt, capabilities=("search", "fetch"),
                approval=plan_approval,
                now=(time.time() if reused_receipt else None))
            checkpoint["research_plan_gate"] = {
                "source": "research_plan_gate", "proposed": True,
                "plan_hash": str(getattr(research_plan, "hash", lambda: "")()),
                "state": "accepted" if check.ok else "declined",
                "native": bool(getattr(plan_approval, "native", False)),
                "decision": str(getattr(plan_approval, "decision", "") or ""),
                "reason": "" if check.ok else f"{check.code}: {check.reason}",
                "cost": 0.0, "reused": reused_receipt,
            }
            if reused_receipt:
                emit("research_plan_gate", phase="reused", code="",
                     plan_hash=checkpoint["research_plan_gate"]["plan_hash"])
            if not check.ok:
                web = False
        if research_plan is not None:
            # #344: record the plan this decision was made under, with the
            # receipt that approved it, so a later resume compares both.
            hasher = getattr(research_plan, "hash", None)
            checkpoint["approved_plan_hash"] = (
                str(hasher() or "") if callable(hasher) else "")
            # #344: record the plan body too, so a resume that supplies no plan
            # can bind its saved route decision to the plan it was made under.
            body = getattr(research_plan, "payload", None)
            if callable(body):
                checkpoint["research_plan_body"] = dict(body())
            # The whole receipt is recorded, not a subset: a later resume can
            # only adopt it if the per-query verdicts and expiry come with it.
            # Preserve the existing receipt when reusing the same plan without a
            # replacement approval instead of serializing None over it (#84).
            payload = getattr(plan_approval, "payload", None)
            if callable(payload):
                checkpoint["plan_approval"] = dict(payload())
            elif plan_approval is None and isinstance(
                    checkpoint.get("plan_approval"), dict):
                # keep the previously recorded receipt
                pass
            else:
                checkpoint["plan_approval"] = {
                    "decision": "", "native": False, "plan_hash": "",
                    "request_hash": "", "revision": 0, "consent_id": "",
                }
        checkpoint["known_cost"] = round(total_cost, 8)
        checkpoint["web_requested"] = web
        checkpoint["intent"] = intent
        resolved_site = _resolved_site
        if (route_preflight.get("choice") == "clarify"
                and bool(route_preflight.get("native"))
                and resolved_site and referential(prompt)):
            # Clarification exists to recover a missing detail.  When durable
            # memory already holds the only site this session named, asking
            # again is a regression, not a safety gate: answer with it instead.
            route_preflight = dict(route_preflight)
            route_preflight["choice"] = "answer"
            route_preflight["clarification_resolved_by"] = (
                f"memory:site={resolved_site}")
            emit("memory_resolved_clarification", site=resolved_site)
        effective_route = (
            "workspace-inspection" if (
                is_workspace_inspection_request(prompt)
                or route_preflight.get("choice") == "workspace-inspection"
                or route_preflight.get("choice") == "workspace_inspection")
            else "web-research" if web
            else "answer")
        workspace_needed = effective_route == "workspace-inspection"
        checkpoint["effective_route"] = effective_route
        checkpoint["workspace_context_used"] = workspace_needed
        emit("request_route_selected",
             selected=route_preflight.get("choice"),
             effective=effective_route,
             source=route_preflight.get("source"),
             native=bool(route_preflight.get("native")))
        if (route_preflight.get("choice") == "clarify"
                and bool(route_preflight.get("native"))):
            result = {
                "status": "deferred", "intent": intent,
                "workflow_tier": "clarification", "prompt": prompt,
                "response": "I need one clarification before I can answer safely.",
                "model": None, "cost": round(total_cost, 6),
                "defer_reason": "Jev selected clarification",
                "next_step": "clarify the missing request detail",
                "jev": {"workflow_tier": "clarify",
                        "native": True},
            }
            save_chat_turn(sid, result, self.history_dir)
            self._finish_chat_request(sid, result)
            return result

        saved_context = checkpoint.get("context")
        reusable, reuse_reason = (False, "not-resuming")
        if resuming:
            reusable, reuse_reason = self._checkpoint_context_reusable(
                checkpoint, prompt, retrieval_allowed=web)
            emit("chat_context", phase="end", reused=reusable,
                 reason=reuse_reason)
        if reusable:
            context = saved_context
            context_files = list(checkpoint.get("context_files") or [])
            context_tokens = int(checkpoint.get("context_tokens") or 0)
            web_sources = list(checkpoint.get("web_sources") or [])
        else:
            # web_prompt already resolved above (#786); keep resolved_site
            # in sync for the site-audit / referential checks below.
            resolved_site = _resolved_site
            context, file_contents, brief, web_sources = \
                self._hourglass_request_context(
                    prompt, web=web, workspace=workspace_needed,
                    web_prompt=web_prompt, session_id=sid,
                    jev_policy=policy, plan=research_plan,
                    approval=plan_approval,
                    request_id=str(lifecycle_state["request_id"]))
            # A relevance review billed during context intake is part of this
            # run's total, so a continuation rebuilding its governor from the
            # checkpoint does not regain that spend (row 78).
            web_review_cost = float(
                getattr(web_sources, "cost", 0.0) or 0.0)
            total_cost += web_review_cost
            checkpoint["known_cost"] = round(total_cost, 8)
            context_files = list(file_contents)
            context_tokens = int(brief.estimated_tokens)
            file_hashes = {
                rel: hashlib.sha256(resolve_workspace_path(
                    self.root_dir, rel, must_exist=True).read_bytes()).hexdigest()
                for rel in file_contents}
            remaining_source_chars = _MAX_HOURGLASS_CONTEXT_CHARS
            bounded_sources = []
            for source in web_sources:
                item = {key: source[key] for key in
                        ("kind", "ok", "url", "title", "note", "evidence",
                         "pinned", "review", "found", "gathered", "excluded")
                        if key in source}
                if source.get("text") and remaining_source_chars > 0:
                    text = str(source.get("text"))[:min(
                        1600, remaining_source_chars)]
                    item["text"] = text
                    remaining_source_chars -= len(text)
                bounded_sources.append(item)
            web_sources = bounded_sources
            checkpoint.update({
                "context": context,
                "context_files": context_files,
                "context_tokens": context_tokens,
                "context_scope": (
                    "repository-review" if (
                        workspace_needed and
                        is_comprehensive_workspace_inspection_request(prompt))
                    else "targeted-workspace" if workspace_needed else "none"),
                "file_hashes": file_hashes,
                "web_sources": web_sources,
                "context_updated_at": time.time(),
                "workspace_root": str(self.root_dir or ""),
                "workspace_context_used": workspace_needed,
                "request_prompt": prompt,
            })
            if resuming and not reusable:
                checkpoint["request_generation"] = int(
                    checkpoint.get("request_generation") or 0) + 1
                checkpoint["answer"] = None
                checkpoint["prior"] = None
                checkpoint["rounds"] = []
                checkpoint["next_round"] = 1
                checkpoint["stage"] = "answer"
            self._persist_chat_checkpoint(sid, checkpoint)

        if resuming:
            turns = [turn for turn in turns if turn.get("prompt") != prompt]
        past_turns = assemble_history(
            prompt, turns, budget_chars=history_budget,
            memory=memory, expand=recall.needed)
        context_assembly = {
            "facts": sum(1 for line in remembered.splitlines()
                         if line.startswith("- ")),
            "turns": sum(1 for message in past_turns
                         if message.get("role") == "user"),
            "expanded": bool(recall.needed),
            "native": bool(recall.native),
            "reason": recall.reason,
        }
        emit("chat_context", phase="end", facts=context_assembly["facts"],
             turns=context_assembly["turns"],
             expanded=bool(recall.needed), native=bool(recall.native),
             reason=recall.reason)
        prior = checkpoint.get("prior") if resuming else None
        history = list(checkpoint.get("rounds") or []) if resuming else []
        answer = str(checkpoint.get("answer") or "") if resuming else ""
        model = checkpoint.get("answer_model") if answer else None
        pending_review = bool(resuming and answer
                              and checkpoint.get("stage") == "jev_review")
        first_round = max(1, int(checkpoint.get("next_round") or 1)) \
            if resuming else 1
        generation = int(checkpoint.get("request_generation") or 0)
        jev_structural = None
        previous_envelopes = [
            entry.get("jev") for entry in history
            if isinstance(entry, dict) and isinstance(entry.get("jev"), dict)]
        last_envelope = previous_envelopes[-1] if previous_envelopes else None
        best_envelope = max(
            (item for item in previous_envelopes if item.get("native")),
            key=lambda item: (item.get("confidence") or {}).get("observed") or 0.0,
            default=None)
        stop_reason = route_unknown_reason
        status = "needs_iteration"
        unreachable_evidence = False
        # T5 (#1141): the answerless shapes -- the ladder exhausted
        # without usable content, or the deadline killed the round's
        # call in flight. The fallback after the loop owns delivery
        # for both; these record which one happened and the pool's
        # own account of it.
        answer_exhausted = False
        answer_failure = ""
        attempt = ({"answer": answer, "model": model,
                    "cost": float(checkpoint.get("answer_cost") or 0.0),
                    "truncated": bool(checkpoint.get("truncated"))}
                   if pending_review else {})
        def _deadline_cancelled():
            # T1 (#1136): the run/tree deadline expressed as a cancellation
            # signal, so it binds INSIDE a provider call -- through the
            # transport's cancellation context -- and not only between
            # rounds. One 75s answer call used to be uninterruptible by
            # the deadline it was spending. A user cancel stays
            # distinguishable: it is the caller's own cancel_check firing
            # while the deadline has not passed.
            return bool((cancel_check and cancel_check())
                        or time.monotonic() >= deadline)

        for round_no in range(first_round, rounds + 1):
            if cancel_check and cancel_check():
                if not (pending_review and round_no == first_round):
                    checkpoint["stage"] = "answer"
                    checkpoint["next_round"] = round_no
                    checkpoint["prior"] = prior
                checkpoint["known_cost"] = round(total_cost, 8)
                self._persist_chat_checkpoint(sid, checkpoint)
                raise ToolCancelled("Prompt execution was cancelled by user")
            if time.monotonic() >= deadline:
                # Stop iterating, but keep whatever was answered so far: the
                # standing rule is that a run returns a real answer with an
                # honest disclosure, never a bare dead end.
                status = "needs_iteration"
                stop_reason = (
                    f"wall-clock budget of {budget_seconds:.0f}s exhausted "
                    f"after round {round_no - 1}")
                if not answer:
                    answer_exhausted = True
                    answer_failure = stop_reason
                break
            if round_no > 1:
                remaining = (gov.working_remaining()
                             if callable(getattr(gov, "working_remaining", None))
                             else None)
                if isinstance(remaining, (int, float)) and remaining < jev_cost_ceiling():
                    status = "deferred"
                    stop_reason = (
                        "Jev budget cannot safely reserve another answer review")
                    break
            if not (pending_review and round_no == first_round):
                checkpoint.update({
                    "stage": "answer", "next_round": round_no,
                    "prior": prior, "known_cost": round(total_cost, 8),
                })
                self._persist_chat_checkpoint(sid, checkpoint)
                prior_attempt = attempt
                try:
                    with cancellation_context(_deadline_cancelled):
                        attempt = self.lifecycle.provider_call(
                            lifecycle_state,
                            _chat_receipt_id(lifecycle_state["request_id"],
                                             generation, "answer", round_no),
                            lambda: self._answer_attempt_receipt(
                                prompt, context, prior=prior,
                                model_offset=round_no - 1,
                                cancel_check=_deadline_cancelled, governor=gov,
                                api_key=api_key, past_turns=past_turns,
                                remembered=remembered,
                                web=web, web_sources=web_sources,
                                max_tokens=max_tokens,
                                reasoning_effort=reasoning_effort,
                                token_budget=token_budget),
                            cost=lambda value: float(value.get("cost") or 0.0),
                            unknown_cost=lambda value: float(value.get("unknown_liability") or 0.0),
                            retry_unknown=True)
                except (ToolCancelled, ProviderUsageUnknown) as exc:
                    if (not (cancel_check and cancel_check())
                            and time.monotonic() >= deadline):
                        # T1 (#1136): the deadline, not the user, stopped
                        # this call in flight. Abort the round and keep
                        # whatever was answered so far, with the honest
                        # reason -- the same terminal shape as the
                        # between-rounds deadline stop above. The killed
                        # call's completion is unknown; its liability is
                        # recorded exactly as the unknown-completion path
                        # below records it.
                        total_cost += max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
                        checkpoint["known_cost"] = round(total_cost, 8)
                        checkpoint["unknown_liability"] = lifecycle_state["usage"][
                            "unknown_liability"]
                        checkpoint["usage_unknown"] = bool(
                            checkpoint["unknown_liability"] or any(
                                call.get("status") == "unknown"
                                for call in lifecycle_state["usage"][
                                    "provider_calls"].values()))
                        status = "needs_iteration"
                        stop_reason = (
                            f"answer call in round {round_no} aborted "
                            f"in flight: wall-clock budget of "
                            f"{budget_seconds:.0f}s exhausted")
                        if not answer:
                            answer_exhausted = True
                            answer_failure = stop_reason
                        break
                    self._checkpoint_interruption(checkpoint, exc, total_cost)
                    self._persist_chat_checkpoint(sid, checkpoint)
                    raise
                except HarnessError as exc:
                    if str(exc).startswith(
                            "answer failed on every ladder model"):
                        # T5 (#1141): the pool yielded no usable content
                        # this round -- every rung errored, rate-limited,
                        # or returned unusable output. That is an
                        # availability outcome, not a run failure: stop
                        # iterating and let the answerless fallback after
                        # the loop deliver the run's terminal answer
                        # (a surviving-backend attempt, or the composed
                        # evidence-state statement) instead of raising
                        # the run dead.
                        answer_exhausted = True
                        answer_failure = str(exc)
                        status = "needs_iteration"
                        stop_reason = str(exc)
                        break
                    if "unknown completion" not in str(exc):
                        raise
                    checkpoint["unknown_liability"] = lifecycle_state["usage"][
                        "unknown_liability"]
                    checkpoint["usage_unknown"] = bool(
                        checkpoint["unknown_liability"] or any(
                            call.get("status") == "unknown"
                            for call in lifecycle_state["usage"][
                                "provider_calls"].values()))
                    status = "deferred"
                    stop_reason = str(exc)
                    break
                answer_cost = float(attempt.get("cost") or 0.0)
                total_cost += answer_cost
                checkpoint["unknown_liability"] = lifecycle_state["usage"]["unknown_liability"]
                checkpoint["usage_unknown"] = bool(checkpoint.get("usage_unknown") or attempt.get("usage_unknown")
                    or checkpoint["unknown_liability"])
                if attempt.get("exhausted"):
                    answer_exhausted = True
                    answer_failure = attempt.get("failure", "answer ladder exhausted")
                    status = "needs_iteration"
                    stop_reason = answer_failure
                    checkpoint["known_cost"] = round(total_cost, 8)
                    self._persist_chat_checkpoint(sid, checkpoint)
                    if answer:
                        attempt = prior_attempt
                    break
                answer = attempt["answer"]
                model = attempt["model"]
                checkpoint.update({
                    "stage": "jev_review", "next_round": round_no,
                    "answer": answer, "answer_model": model,
                    "answer_cost": answer_cost,
                    "truncated": bool(attempt.get("truncated")),
                    "known_cost": round(total_cost, 8),
                })
                self._persist_chat_checkpoint(sid, checkpoint)
                pending_review = False
            # A marked script proposal is a consent gate, not a candidate
            # answer: hand it back before Jev reviews or another round runs.
            if getattr(self, "script_proposals", False) and self.root_dir is not None:
                draft = {"response": answer, "model": model,
                         "cost": round(total_cost, 6)}
                proposal = _script.proposal_turn(
                    prompt, draft, root=self.root_dir,
                    policy=_script.resolve_script_policy(self.settings),
                    task_id=sid)
                answer = draft["response"]
                if proposal is not None:
                    checkpoint["known_cost"] = round(total_cost, 8)
                    self._persist_chat_checkpoint(sid, checkpoint)
                    save_chat_turn(sid, proposal, self.history_dir)
                    self._finish_chat_request(sid, proposal)
                    emit("hourglass_complete", status="awaiting_consent",
                         confidence=None)
                    return proposal
            try:
                jev_call_id = _chat_receipt_id(
                    lifecycle_state["request_id"], generation, "review",
                    round_no)

                def evaluate_answer_once():
                    result, structural = policy.evaluate_answer(
                        prompt, answer, context, site="answer", task_id=sid)
                    envelope = self._jev_answer_envelope(
                        result, structural, threshold)
                    return {"envelope": envelope,
                            "structural": dict(structural or {})}

                with cancellation_context(_deadline_cancelled):
                    reviewed = self.lifecycle.provider_call(
                        lifecycle_state, jev_call_id, evaluate_answer_once,
                        cost=lambda value: float(
                            value.get("structural", {}).get("cost") or 0.0),
                        retry_unknown=True)
                envelope = reviewed["envelope"]
                jev_structural = reviewed["structural"]
            except (ToolCancelled, ProviderUsageUnknown) as exc:
                if (not (cancel_check and cancel_check())
                        and time.monotonic() >= deadline):
                    # T1 (#1136): the deadline stopped the review call in
                    # flight, not the user. Abort the round with the
                    # honest reason; the best envelope so far still
                    # stands, and the killed call's unknown liability is
                    # recorded as below.
                    checkpoint["unknown_liability"] = lifecycle_state["usage"][
                        "unknown_liability"]
                    checkpoint["usage_unknown"] = bool(
                        checkpoint["unknown_liability"] or any(
                            call.get("status") == "unknown"
                            for call in lifecycle_state["usage"][
                                "provider_calls"].values()))
                    status = "needs_iteration"
                    stop_reason = (
                        f"answer review in round {round_no} aborted "
                        f"in flight: wall-clock budget of "
                        f"{budget_seconds:.0f}s exhausted")
                    break
                self._checkpoint_interruption(checkpoint, exc, total_cost)
                self._persist_chat_checkpoint(sid, checkpoint)
                raise
            except HarnessError as exc:
                if "unknown completion" not in str(exc):
                    raise
                checkpoint["unknown_liability"] = lifecycle_state["usage"][
                    "unknown_liability"]
                checkpoint["usage_unknown"] = bool(
                    checkpoint["unknown_liability"] or any(
                        call.get("status") == "unknown"
                        for call in lifecycle_state["usage"][
                            "provider_calls"].values()))
                status = "deferred"
                stop_reason = str(exc)
                break
            total_cost += float(jev_structural.get("cost") or 0.0)
            last_envelope = envelope
            observed = envelope["confidence"].get("observed")
            if (envelope["native"]
                    and (best_envelope is None
                         or not isinstance(observed, (int, float))
                         or float(observed) > float(
                             best_envelope["confidence"].get("observed") or 0.0))):
                best_envelope = envelope
            history.append({"round": round_no, "model": model,
                            "jev": envelope})
            checkpoint["known_cost"] = round(total_cost, 8)
            checkpoint["rounds"] = history
            checkpoint["last_jev"] = envelope
            checkpoint["answer"] = answer
            checkpoint["answer_model"] = model
            checkpoint["answer_cost"] = float(attempt.get("cost") or 0.0)
            checkpoint["next_round"] = round_no
            checkpoint["stage"] = "jev_review"
            transition = self.lifecycle.review(
                lifecycle_state, jev_call_id, {
                    "verdict": ("pass" if envelope["native"]
                                and isinstance(observed, (int, float))
                                and float(observed) >= threshold
                                and not jev_structural.get("iteration_required")
                                and not jev_structural.get("plan_required")
                                else envelope.get("verdict", "fail")),
                    "native": bool(envelope.get("native")),
                    "supported": (envelope.get("confidence") or {}).get("observed"),
                    "confidence": envelope.get("supported"),
                    "iteration_required": bool(
                        jev_structural.get("iteration_required")),
                    "plan_required": bool(jev_structural.get("plan_required")),
                    "cost": jev_structural.get("cost", 0.0),
                }, confidence_threshold=threshold, final=True)
            self._persist_chat_checkpoint(sid, checkpoint)
            emit("answer_judged", round=round_no, model=model,
                 native=envelope["native"],
                 confidence=envelope["confidence"]["observed"],
                 confidence_threshold=threshold,
                 iteration_required=bool(jev_structural.get("iteration_required")),
                 status=transition.decision)
            if jev_structural.get("plan_required"):
                # A direct-answer request must not turn an advisory Jev signal
                # into a write.  The edit lane owns plan/execute; callers can
                # explicitly resubmit this request as an edit when appropriate.
                status = "plan_required"
                break
            if not envelope["native"] and not envelope["is_fallback"]:
                # A rejected, malformed, or preflight-refused live request is
                # not an allowed local fallback and cannot use the independent
                # fulfillment check to turn it into approval.
                status = "deferred"
                stop_reason = "; ".join(envelope["reasons"] or []) or (
                    "Jev could not produce a usable live judgment")
                break
            if not envelope["native"] and envelope["is_fallback"]:
                # Keep the useful answer without pretending it was semantically
                # reviewed or paying for a second generic completion model.
                status = "ok"
                stop_reason = (
                    "Jev unavailable; response returned without semantic review")
                break
            if transition.terminal_pass:
                status = "ok"
                break
            if not transition.should_continue:
                status = "needs_iteration"
                stop_reason = (
                    "Jev review did not authorize another bounded answer attempt")
                break
            if _unreachable_evidence_gap(prompt, answer, envelope, history):
                # T3 (#1136, F4): the reviewer's gap is evidence this lane
                # cannot obtain -- another round re-answers against the
                # same fixed evidence set and cannot raise sufficiency.
                # Terminate here with the run's answer, labeled
                # unverified (the composition below), instead of burning
                # the remaining rounds and escalating into a second full
                # pipeline. A bare marker defer is not an answer worth
                # labeling, though: it keeps the D4/escalation semantics.
                _marker = CAPABILITY_MARKER in answer
                _head = answer.partition(CAPABILITY_MARKER)[0].strip()
                if not _marker or len(_head.split()) >= 40:
                    status = "needs_iteration"
                    stop_reason = "unreachable_evidence"
                    unreachable_evidence = True
                    break
            prior = {
                "answer": answer,
                "feedback": "Jev says another answer attempt is needed: "
                            + ("; ".join(envelope["reasons"])
                               or "improve sufficiency against the retained context"),
            }
            if web:
                # P2 (#1118): a retrieval-capability denial while search
                # was enabled is a false claim, not feedback to absorb.
                # Correct it explicitly for the next attempt: the tool
                # ran, and its true state is the record below.
                denial = find_retrieval_denial(answer)
                if denial:
                    emit("capability_denial_caught", site="hourglass",
                         round=round_no, denial=denial)
                    prior["feedback"] += (
                        " CORRECTION: your previous reply claimed you "
                        "cannot look up or retrieve information, but web "
                        "search WAS enabled for this request and ran. "
                        + evidence_state_statement(web_sources)
                        + " Answer using the admitted evidence, or answer "
                        "from your own knowledge labeled as your own "
                        "knowledge (unverified). Do not claim you lack "
                        "retrieval.")
            checkpoint.update({
                "stage": "answer", "next_round": round_no + 1,
                "prior": prior, "answer": None,
                "answer_model": None, "answer_cost": 0.0,
            })
            self._persist_chat_checkpoint(sid, checkpoint)

        # T5 (#1141): an answerless run must still deliver. The pool
        # produced no usable content (answer_exhausted) or the budget
        # died before any round could answer; the old terminal for
        # this shape was the bare "did not return a recoverable
        # response" string -- a dead end, not an answer. Two honest
        # deliveries remain, in order:
        #   1. budget survives and an untried ladder model exists:
        #      ONE final attempt on the healthiest surviving backend
        #      with the plain-answer prompt shape (web=False -- the
        #      labeled-knowledge form), inside the remaining budget;
        #   2. otherwise: the evidence-state statement composed from
        #      the run's own record, with NO model call.
        answer_fallback = False
        answerless_statement = None
        if not answer:
            _attempted = list(
                getattr(self, "_answer_attempted_models", []) or [])
            _survivors = [m for m in self._answer_ladder()
                          if m not in _attempted]
            if (_survivors and time.monotonic() < deadline
                    and not (cancel_check and cancel_check())):
                try:
                    with cancellation_context(_deadline_cancelled):
                        _fb_attempt = self.lifecycle.provider_call(
                            lifecycle_state,
                            _chat_receipt_id(
                                lifecycle_state["request_id"],
                                generation, "answer_fallback", 1),
                            lambda: self._answer_attempt_receipt(
                                prompt, context,
                                cancel_check=_deadline_cancelled,
                                governor=gov, api_key=api_key,
                                past_turns=past_turns,
                                remembered=remembered,
                                web=False, web_sources=None,
                                max_tokens=max_tokens,
                                reasoning_effort=reasoning_effort,
                                token_budget=token_budget,
                                exclude_models=_attempted),
                            cost=lambda value: float(
                                value.get("cost") or 0.0),
                            unknown_cost=lambda value: float(value.get("unknown_liability") or 0.0),
                            retry_unknown=True)
                    answer = _fb_attempt["answer"]
                    model = _fb_attempt["model"]
                    _fb_cost = float(_fb_attempt.get("cost") or 0.0)
                    total_cost += _fb_cost
                    checkpoint["unknown_liability"] = lifecycle_state["usage"]["unknown_liability"]
                    checkpoint["usage_unknown"] = bool(checkpoint.get("usage_unknown") or _fb_attempt.get("usage_unknown")
                        or checkpoint["unknown_liability"])
                    answer_fallback = not _fb_attempt.get("exhausted", False)
                    attempt = _fb_attempt
                    checkpoint.update({
                        "answer": answer, "answer_model": model,
                        "answer_cost": _fb_cost,
                        "known_cost": round(total_cost, 8),
                    })
                    self._persist_chat_checkpoint(sid, checkpoint)
                    if answer_fallback:
                        emit("answerless_fallback", site="hourglass", model=model)
                except ToolCancelled as exc:
                    if cancel_check and cancel_check():
                        raise
                    # The same unknown-usage bookkeeping the adjacent
                    # handler performs: a deadline-killed fallback call
                    # may carry an unknown completion liability, and
                    # the result must say so.
                    total_cost += max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
                    checkpoint["known_cost"] = round(total_cost, 8)
                    checkpoint["unknown_liability"] = lifecycle_state[
                        "usage"]["unknown_liability"]
                    checkpoint["usage_unknown"] = bool(
                        checkpoint["unknown_liability"] or any(
                            call.get("status") == "unknown"
                            for call in lifecycle_state["usage"][
                                "provider_calls"].values()))
                    answer = ""
                except Exception as exc:
                    # Any other fallback failure (exhaustion again, the
                    # deadline landing mid-call, an unknown-completion
                    # refusal) falls through to the composed statement
                    # below -- the run still terminates with a
                    # delivered, honest terminal. A killed call's
                    # unknown liability is recorded exactly as the
                    # in-loop abort paths record it.
                    total_cost += max(0.0, float(getattr(exc, "known_cost", 0.0) or 0.0))
                    checkpoint["known_cost"] = round(total_cost, 8)
                    checkpoint["unknown_liability"] = lifecycle_state[
                        "usage"]["unknown_liability"]
                    checkpoint["usage_unknown"] = bool(
                        checkpoint["unknown_liability"] or any(
                            call.get("status") == "unknown"
                            for call in lifecycle_state["usage"][
                                "provider_calls"].values()))
                    answer = ""
            if not answer:
                answerless_statement = _answerless_statement(
                    web, web_sources,
                    answer_failure or stop_reason
                    or "the answer pool produced no usable content")
                emit("answerless_statement", site="hourglass",
                     exhausted=answer_exhausted)

        total_cost = max(total_cost, float(lifecycle_state["usage"].get("known_cost") or 0.0))
        is_truncated = bool(attempt.get("truncated"))
        result = {
            "status": status,
            "intent": intent,
            "workflow_tier": effective_route,
            "prompt": prompt,
            "context": context_assembly,
            "response": (answer or "The answer provider did not return a recoverable response."),
            "model": model,
            "cost": round(total_cost, 6),
            "request_workflow": {
                "selected": route_preflight.get("choice"),
                "effective": effective_route,
                "source": route_preflight.get("source"),
                "native": bool(route_preflight.get("native")),
            },
            # #342: retrieval is reported with the gate that allowed or
            # blocked it, so a zero-call turn says why it made no call.
            **({"research_plan": dict(checkpoint["research_plan_gate"])}
               if isinstance(checkpoint.get("research_plan_gate"), dict)
               else {}),
            "verification": {
                "status": ("jev_verified" if status == "ok"
                           and bool((best_envelope or last_envelope or {}).get("confidence", {}).get("passed"))
                           else "unverified" if not bool((best_envelope or last_envelope or {}).get("native"))
                           else "needs_review"),
                "source": "jev.answer_sufficiency",
                **({"reason": stop_reason} if stop_reason else {}),
            },
            **({"usage_unknown": True,
                "unknown_cost_reserve": round(
                    float(checkpoint.get("unknown_liability") or 0.0), 6)}
               if checkpoint.get("usage_unknown") else {}),
            **({"truncated": True} if is_truncated else {}),
            # Every stop_reason above -- the Jev budget, the deferred branch
            # and the new wall-clock ceiling -- was computed and then dropped
            # on the floor here, so a caller could only see "needs_iteration"
            # with no reason. A run that stops must say why.
            **({"stop_reason": stop_reason} if stop_reason else {}),
            "web_used": bool(web_sources and any(s.get("ok") for s in web_sources)),
            "web_sources": [
                {k: s[k] for k in ("kind", "ok", "url") if k in s}
                for s in web_sources],
            "confidence": ((best_envelope or last_envelope or {}).get(
                "confidence", {"threshold": threshold, "observed": None,
                               "passed": False,
                               "source": "jev.noul.answer_sufficient"})),
            "jev": (best_envelope or last_envelope),
            **({"jev_last": last_envelope}
               if last_envelope is not best_envelope else {}),
            "hourglass": {
                "stages": ["context_intake", "answer", "jev_review"],
                "skipped": ["planning_waist", "execution"],
                "settings": hourglass_policy,
                "context_files": context_files,
                "context_tokens": context_tokens,
                "context_scope": checkpoint.get("context_scope", "none"),
                "rounds": history,
                "request_workflow": {
                    "selected": route_preflight.get("choice"),
                    "effective": effective_route,
                    "source": route_preflight.get("source"),
                    "native": bool(route_preflight.get("native")),
                },
                "web_sources": [
                    {k: s[k] for k in ("kind", "ok", "url") if k in s}
                    for s in web_sources],
            },
        }
        marker_defer = CAPABILITY_MARKER in answer
        defer_reason = None
        if marker_defer:
            _head, _, _tail = answer.partition(CAPABILITY_MARKER)
            defer_reason = (_tail.strip().splitlines()[0].strip()
                            if _tail.strip() else "")
        # D4 (#1118): a deferral whose stated reason is missing evidence,
        # when the admitted evidence set is empty, is a strategy signal --
        # not a routing fact. Escalating on it re-enters the same lanes
        # with the same empty set (the webloop). The run instead ends with
        # one honest terminal answer naming the evidence state.
        retrieval_ran = bool(web and any(
            s.get("kind") in ("search", "fetch", "reviewer")
            for s in web_sources))
        evidence_empty = bool(web and not any(
            s.get("ok") for s in web_sources))
        evidence_defer = bool(
            marker_defer and retrieval_ran and evidence_empty
            and defer_reason and _defer_reason_is_evidence(defer_reason))
        # P2/P3 (#1118): a retrieval-capability denial in the final answer
        # while search was enabled and ran is false on this record; it is
        # never the run's answer and never a deferral reason. A run Jev
        # already passed (status ok) is not rewritten -- a caveat sentence
        # inside a delivered answer is the #543 case, not this one.
        denial = (find_retrieval_denial(answer)
                  if retrieval_ran and status != "ok" else None)
        if evidence_defer or denial:
            statement = evidence_state_statement(web_sources)
            if denial:
                emit("capability_denial_caught", site="hourglass",
                     round=None, denial=denial)
                result["response"] = (
                    statement + "\n\nThe answer model declined to answer "
                    "from this state and claimed retrieval was "
                    "unavailable; that claim is incorrect -- web search "
                    "was enabled for this request and ran, as recorded "
                    "above.")
                result["capability_denial"] = denial
            else:
                emit("evidence_empty_deferral", site="hourglass",
                     reason=defer_reason)
                result["response"] = (
                    statement + "\n\nThe answer model deferred for lack "
                    "of evidence instead of answering from this state, "
                    "so this record is the run's terminal answer.")
            result["evidence_state"] = {
                "retrieval_ran": retrieval_ran,
                "admitted": sum(1 for s in web_sources if s.get("ok")),
                "sources": len(web_sources),
            }
            # The evidence disposition is the run's terminal reason: it,
            # not the iteration bookkeeping that preceded it, is why the
            # answer below is the retrieval-state statement.
            stop_reason = ("evidence_empty_deferral" if evidence_defer
                           else "capability_denial_caught")
            result["stop_reason"] = stop_reason
        if unreachable_evidence and not evidence_defer and not denial:
            # T3 (#1136, F4): the honest terminal for an unobtainable-
            # evidence gap -- the run's answer, delivered with the
            # evidence state (when retrieval ran) and labeled unverified,
            # per the product's own standing rule for this shape. No
            # further rounds were burned and the escalation below is
            # suppressed: the plan lane would re-run the same loop
            # against the same evidence.
            emit("unreachable_evidence_exit", site="hourglass",
                 round=len(history))
            best_answer = answer
            if CAPABILITY_MARKER in best_answer:
                best_answer = (best_answer.partition(CAPABILITY_MARKER)[0]
                               .strip() or best_answer)
            labeled = best_answer
            if web:
                labeled += "\n\n" + evidence_state_statement(web_sources)
            labeled += (
                "\n\nUnverified: this answer is given from the model's "
                "own knowledge. The review asked for evidence this lane "
                "cannot obtain, so no further round could raise its "
                "sufficiency; it is delivered labeled, not verified.")
            result["response"] = labeled
            result["evidence_state"] = {
                "retrieval_ran": retrieval_ran,
                "admitted": sum(1 for s in web_sources if s.get("ok")),
                "sources": len(web_sources),
            }
            result["verification"] = {
                **result["verification"],
                "status": "unverified",
                "reason": "unreachable_evidence",
            }
            result["stop_reason"] = "unreachable_evidence"
        if answer_fallback and not evidence_defer and not denial:
            # T5 (#1141): the fallback attempt's answer, delivered
            # labeled -- the primary pool produced no usable content
            # this run, so the answer is the model's own knowledge
            # from a surviving backend, not a reviewed answer.
            labeled = answer
            if web:
                labeled += "\n\n" + evidence_state_statement(web_sources)
            labeled += (
                "\n\nUnverified: the answer pool produced no usable "
                "content on its primary rungs in this run (errors, "
                "rate limits, or unusable output on every attempted "
                "model); this answer comes from a final fallback "
                "attempt on a surviving backend and is delivered "
                "labeled, not verified.")
            result["response"] = labeled
            result["evidence_state"] = {
                "retrieval_ran": retrieval_ran,
                "admitted": sum(1 for s in web_sources if s.get("ok")),
                "sources": len(web_sources),
            }
            result["verification"] = {
                **result["verification"],
                "status": "unverified",
                "reason": "answerless_fallback",
            }
            result["stop_reason"] = "answerless_fallback"
            result["answer_fallback"] = True
        if answerless_statement is not None and not evidence_defer \
                and not denial:
            # T5 (#1141): no budget or no surviving backend -- the
            # composed statement IS the delivered terminal. Escalation
            # is suppressed (below): the plan lane would re-run the
            # same loop against the same degraded pool.
            result["response"] = answerless_statement
            result["evidence_state"] = {
                "retrieval_ran": retrieval_ran,
                "admitted": sum(1 for s in web_sources if s.get("ok")),
                "sources": len(web_sources),
            }
            result["verification"] = {
                **result["verification"],
                "status": "unverified",
                "reason": "answer_pool_exhausted",
            }
            result["stop_reason"] = (
                stop_reason or "answer_pool_exhausted")
            result["answer_fallback"] = False
        # #705: the plan lane may have already refused and re-entered this
        # lane; past the handoff budget, escalating again is the recursion,
        # not a new attempt.
        # T2 (#1136, F3): the escalation carries a repeat signature --
        # target + prompt + the reason it will actually escalate with --
        # so the IDENTICAL second escalation is suppressed on sight and
        # the run terminates with this lane's honest best answer instead
        # of stacking a second full pipeline (the owner's trace).
        escalation_reason = (
            defer_reason if marker_defer
            else "execution request routed to plan & execute lane")
        escalate = (not evidence_defer and not denial
                    and not unreachable_evidence
                    and answerless_statement is None
                    and self._escalation_authorized(prompt, marker_defer, status)
                    and not self._handoff_suppressed(
                        "plan_lane",
                        signature=self._handoff_signature(
                            "plan_lane", prompt, escalation_reason)))
        if escalate:
            defer_reason = escalation_reason
            emit("chat_escalated", reason=defer_reason, target="plan_lane")
            try:
                with self._handler_handoff():
                    _envelope = last_envelope or best_envelope or {}
                    escalated = self._handle_edit(
                        prompt, sid, auto_apply=True,
                        cancel_check=cancel_check,
                        escalation_note=defer_reason,
                        # T2 (#1136, F2): the accumulated evidence crosses
                        # the handoff -- admitted web sources, the
                        # evidence state, the prior answer, and the
                        # sufficiency feedback -- so the receiving lane
                        # reuses them instead of re-searching from zero.
                        escalation_context={
                            "web_sources": web_sources,
                            "evidence_state": {
                                "retrieval_ran": retrieval_ran,
                                "admitted": sum(
                                    1 for s in web_sources if s.get("ok")),
                                "sources": len(web_sources),
                            },
                            "prior_answer": answer,
                            "feedback": "; ".join(
                                _envelope.get("reasons") or []),
                            "sufficiency": (
                                _envelope.get("confidence") or {}).get(
                                    "observed"),
                        },
                        use_jev_completion=True)
                    if isinstance(escalated, dict):
                        escalated.setdefault("hourglass", {
                            "stages": ["context_intake", "planning_waist", "execution",
                                       "completion_jev"],
                            "source": "hourglass_auto_escalation",
                        })
                        save_chat_turn(sid, escalated, self.history_dir)
                        return escalated
            except ToolCancelled:
                raise
            except Exception:
                pass

        if status == "needs_iteration":
            result["remaining_scope"] = (
                "Jev requested or retained another review, but the bounded "
                "answer path stopped without claiming completion")
        elif stop_reason:
            result["remaining_scope"] = stop_reason
        save_chat_turn(sid, result, self.history_dir)
        self._finish_chat_request(sid, result, candidate=answer)
        emit("hourglass_complete", status=status,
             confidence=result["confidence"].get("observed"))
        return result
