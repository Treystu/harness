"""Autonomous orchestration policy.

This module owns the decisions around a planned edit: repository triage,
completion judgment, bounded round progression, and artifact-truth checks.
Execution mechanics remain injected through ``execute_plan`` so the shared
PlanExecutor stays the single owner of reservations, workers, isolation, and
gates.
"""
import re
import stat
from pathlib import Path
from typing import Callable, Dict, List

from .chat import _extract_json
from .errors import HarnessError, ToolCancelled
from .plan_decompose import _contractual_literals
from .restart_policy import (
    ASSISTANCE_REQUESTED_EVENT,
    consume_restart_decision,
    produce_assistance_request,
)

MAX_TRIAGE_FILES = 15
MAX_ORCH_ROUNDS = 3

_COMPLETION_PROMPT = """You are the completion judge for an autonomous coding orchestrator.
A goal was broken into subtasks and executed by cheaper models. Decide whether
the goal is now COMPLETE, using only the execution state below.

GOAL:
{goal}

EXECUTION STATE (per-subtask results, verification gates, errors):
{state}

Answer with ONE JSON object, no prose:
{{"complete": true|false, "remaining": "<what is still missing, empty when complete>", "reason": "<one line justification>"}}
Be strict: partial work, failed gates, or unfinished scope mean complete=false.
"""

_TRIAGE_PROMPT = """You are the file-triage pass for an autonomous coding orchestrator.
GOAL:
{goal}

REPOSITORY FILES:
{files}

Pick the files that plausibly need to be read or modified to serve this goal
(new files the goal should create are NOT in this list; name only existing ones).
Answer with ONE JSON object, no prose:
{{"files": ["<path>", ...]}}
At most {max_n} paths, all copied exactly from the repository list above.
"""


def _result_probability(result, key):
    """Read a typed noul probability without treating it as confidence."""
    answers = getattr(result, "answers", None)
    if not isinstance(answers, dict):
        return None
    value = answers.get(key)
    if isinstance(value, dict):
        value = value.get("noul")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(1.0, float(value)))


def _extract_json_blob(text):
    """The first balanced {...} block in the response, or None."""
    if not text:
        return None
    cleaned = re.sub(
        r"<(?:think|thought|reasoning|reflection)\b[^>]*>[\s\S]*?</(?:think|thought|reasoning|reflection)>",
        "", text, flags=re.IGNORECASE).strip()
    return _extract_json(cleaned) or _extract_json(text)


def assess_completion(goal, state_summary, chat_fn):
    """Return a strict completion verdict, or ``None`` for unusable output."""
    prompt = _COMPLETION_PROMPT.format(goal=goal.strip(),
                                       state=state_summary.strip())
    data = _extract_json_blob(chat_fn(prompt))
    if not isinstance(data, dict) or not isinstance(data.get("complete"), bool):
        return None
    return {
        "complete": data["complete"],
        "remaining": str(data.get("remaining") or "")[:2000],
        "reason": str(data.get("reason") or "")[:500],
    }


def triage_files(goal, files, chat_fn, max_files=MAX_TRIAGE_FILES,
                 jev_policy=None):
    """Select relevant files, validating every model-selected path.

    When ``jev_policy`` is supplied, JEV-P3-triage-files runs through the one
    policy owner (typed noul relevance + listing validation). Unkeyed policy
    and model failure fall through to the keyword heuristic honestly.
    """
    if not files:
        return []
    if jev_policy is not None:
        try:
            result, envelope = jev_policy.evaluate_file_triage(
                goal, files, known_files=files, site="triage-files",
                max_files=max_files)
            picked = list((result.answers or {}).get("files") or
                          envelope.get("files") or [])
            if picked:
                return picked
            if not result.is_fallback:
                # Keyed live answer said nothing relevant — keep empty.
                return []
        except (HarnessError, OSError, ValueError):
            pass
        return keyword_fallback(goal, files, max_files=max_files)
    listing = "\n".join(files[:400])
    prompt = _TRIAGE_PROMPT.format(goal=goal.strip(), files=listing,
                                   max_n=max_files)
    try:
        data = _extract_json_blob(chat_fn(prompt))
    except (HarnessError, OSError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return []
    known = set(files)
    picked: List[str] = []
    for item in data["files"]:
        path = str(item).strip().replace("\\", "/")
        if path in known and path not in picked:
            picked.append(path)
        if len(picked) >= max_files:
            break
    return picked


def assess_completion_nouls(goal, state_summary, *, jev_policy=None,
                            named_artifacts=None, root_dir=None):
    """JEV-P3-completion: typed/artifact nouls before the generative judge.

    Missing named artifact is code-owned: ``cannot_complete`` is True and the
    generative judge must not stand as a complete verdict.
    """
    if jev_policy is not None:
        result, structural = jev_policy.evaluate_completion_nouls(
            goal, state_summary, named_artifacts=named_artifacts,
            root_dir=root_dir, site="completion")
        missing = list(structural.get("missing_artifacts") or [])
        cannot = bool(structural.get("cannot_complete"))
        if cannot:
            remaining = "; ".join(missing) or (
                result.reasons[0] if result.reasons else
                "completion nouls refused goal achievement")
            reason = ("named artifact missing" if missing else
                      "completion nouls did not affirm goal")
            return {
                "cannot_complete": True,
                "missing_artifacts": missing,
                "remaining": remaining,
                "reason": reason,
                "structural": structural,
                "result": result,
            }
        return {
            "cannot_complete": False,
            "missing_artifacts": [],
            "remaining": "",
            "reason": "completion nouls passed",
            "structural": structural,
            "result": result,
            "jev_native": not bool(getattr(result, "is_fallback", True)),
            "jev_supported": _result_probability(result, "goal_achieved"),
        }
    # Pure code-owned path when no policy is attached.
    from .jev_packs import missing_named_artifacts, named_artifact_status
    facts = named_artifacts
    if facts is None:
        facts = named_artifact_status(goal, root_dir=root_dir)
    normalized = []
    for item in facts:
        if isinstance(item, dict):
            normalized.append(item)
        else:
            from pathlib import Path as _Path
            base = _Path(root_dir) if root_dir is not None else _Path.cwd()
            rel = str(item).replace("\\", "/")
            normalized.append({"path": rel,
                               "present": (base / rel).is_file(),
                               "lines": None})
    missing = missing_named_artifacts(normalized)
    return {
        "cannot_complete": bool(missing),
        "missing_artifacts": missing,
        "remaining": "; ".join(f"artifact truth: {p} MISSING"
                                for p in missing),
        "reason": "named artifact missing" if missing else "no named artifacts",
        "structural": None,
        "result": None,
    }


def triage_files_keyword(goal, files, max_files=MAX_TRIAGE_FILES):
    """Expose the keyword fallback for callers that skip generative/policy triage."""
    return keyword_fallback(goal, files, max_files=max_files)


def keyword_fallback(goal, files, max_files=MAX_TRIAGE_FILES):
    """The no-model triage fallback: keyword overlap with file names/stems."""
    words = set(re.findall(r"[a-z_0-9]+", goal.lower()))
    scored: List[tuple] = []
    for f in files:
        stem = re.sub(r"\.[^.]+$", "", f.rsplit("/", 1)[-1]).lower()
        stem_words = set(stem.split("_")) | {stem}
        score = len(words & stem_words)
        if score:
            scored.append((-score, f))
    scored.sort()
    return [f for _, f in scored[:max_files]]


def build_state_summary(node_results, extra_notes=(), max_chars=8000):
    """Render bounded execution state for the completion judge."""
    lines = [f"- note: {n}" for n in extra_notes]
    for res in node_results:
        if not isinstance(res, dict):
            continue
        lines.append(
            f"- subtask {res.get('node_id', '?')} target={res.get('file_path') or '?'} "
            f"status={res.get('status', '?')} error={str(res.get('error') or '')[:200]}")
    return "\n".join(lines)[:max_chars]


# Direct-reference completion (#459): the per-subtask status lines are
# navigation-only. The evidence is the deliverable contents plus the real
# verification output, supplied by code. This label travels inside the
# summary so BOTH judges (pre-judge nouls and the generative verdict)
# receive contents with the summary marked navigation-only.
_SUMMARY_NAVIGATION_ONLY_NOTE = (
    "completion evidence note: per-subtask status lines above are "
    "navigation-only; the completion evidence is the deliverable contents "
    "and verification output below, supplied by code rather than condensed "
    "by a generative step")

# Bounded deliverable reader: a single file larger than this is not read --
# its content is declared unavailable (chunking honesty) rather than
# silently truncated into the evidence.
_DELIVERABLE_CONTENT_MAX_BYTES = 32 * 1024
# Fair-share pool across deliverable files, in characters: the pool is split
# evenly so one large deliverable cannot crowd out the rest. Each file is
# additionally capped so a lone deliverable stays bounded.
_DELIVERABLE_CONTENT_TOTAL_CHARS = 6000
_DELIVERABLE_CONTENT_PER_FILE_CHARS = 2000


def _safe_content_path(root_dir, rel):
    """Resolve a deliverable name inside ``root_dir``, or None when unsafe.

    Same normalization as ``note_artifact`` (slash folding, quote/space
    stripping, ``..`` refusal), plus absolute-path refusal and symlink
    containment: a name that resolves outside the deliverable root is never
    read, even when the OS would serve it.
    """
    text = str(rel).replace("\\", "/").strip("`'\" .")
    if not text or ".." in text:
        return None
    if text.startswith(("/", "~")):
        return None
    if len(text) > 2 and text[1] == ":":
        return None
    try:
        root = Path(root_dir).resolve()
        resolved = (root / text).resolve()
    except OSError:
        return None
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    return resolved


def deliverable_content_evidence(paths, root_dir):
    """Read deliverable files for the completion judges.

    Bounded, traversal/symlink-safe reader: names are contained in
    ``root_dir`` per :func:`_safe_content_path`, each file is preflighted
    against ``_DELIVERABLE_CONTENT_MAX_BYTES``, and the pre-read size is
    compared against the post-read size so a file that grows mid-read is
    refused rather than excerpted inconsistently. Text is decoded with
    ``errors="replace"``, mirroring ``note_artifact``.

    Fair-share chunking: the char pool is split evenly across the named
    files (each file capped), so one large deliverable cannot crowd out the
    rest. Returns text PLUS declared counts/chunk descriptors -- what was
    excerpted is declared: every file gets a chunk entry, and files whose
    content code could not supply get an ``unavailable`` entry with the
    reason. A merely absent file is declared ``missing`` (artifact truth
    owns missing files) and does not count as unavailable.
    """
    names: List[str] = []
    seen = set()
    for raw in paths or []:
        # Traversal intent is rejected before normalization strips the dots:
        # ``note_artifact`` owns such names as MISSING artifact truth, and
        # this reader must never be coaxed into resolving them.
        if ".." in str(raw):
            continue
        rel = str(raw).replace("\\", "/").strip("`'\" .")
        if not rel or rel in seen or ".." in rel:
            continue
        seen.add(rel)
        names.append(rel)
    per_file = _DELIVERABLE_CONTENT_PER_FILE_CHARS
    if names:
        per_file = min(per_file,
                       _DELIVERABLE_CONTENT_TOTAL_CHARS // len(names))
    chunks: List[Dict] = []
    unavailable: List[Dict] = []
    notes: List[str] = []
    for rel in names:
        safe = _safe_content_path(root_dir, rel)
        if safe is None:
            chunks.append({"path": rel, "status": "unsafe",
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({"path": rel, "reason":
                                "unsafe path: outside the deliverable root"})
            notes.append(f"content: {rel} UNAVAILABLE "
                         "(unsafe path: outside the deliverable root)")
            continue
        try:
            pre = safe.stat()
        except OSError:
            chunks.append({"path": rel, "status": "missing",
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            notes.append(f"content: {rel} UNAVAILABLE (missing on disk; "
                         "artifact truth owns missing files)")
            continue
        pre_size = pre.st_size
        if not stat.S_ISREG(pre.st_mode):
            chunks.append({"path": rel, "status": "not-regular",
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({"path": rel,
                                "reason": "not a regular file"})
            notes.append(f"content: {rel} UNAVAILABLE (not a regular file)")
            continue
        if pre_size > _DELIVERABLE_CONTENT_MAX_BYTES:
            chunks.append({"path": rel, "status": "too-large",
                           "size_bytes": pre_size,
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({
                "path": rel,
                "reason": (f"exceeds per-file bound ({pre_size} bytes > "
                           f"{_DELIVERABLE_CONTENT_MAX_BYTES})")})
            notes.append(f"content: {rel} UNAVAILABLE (exceeds per-file "
                         f"bound: {pre_size} bytes > "
                         f"{_DELIVERABLE_CONTENT_MAX_BYTES})")
            continue
        try:
            with open(safe, "rb") as handle:
                data = handle.read()
            post_size = safe.stat().st_size
        except OSError as exc:
            chunks.append({"path": rel, "status": "unreadable",
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({"path": rel,
                                "reason": f"unreadable: {exc}"})
            notes.append(f"content: {rel} UNAVAILABLE (unreadable: {exc})")
            continue
        if post_size != pre_size:
            chunks.append({"path": rel, "status": "changed-during-read",
                           "size_bytes": pre_size,
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({
                "path": rel,
                "reason": (f"changed during read ({pre_size} -> "
                           f"{post_size} bytes); refusing excerpt")})
            notes.append(f"content: {rel} UNAVAILABLE (changed during read: "
                         f"{pre_size} -> {post_size} bytes; refusing excerpt)")
            continue
        if b"\x00" in data:
            chunks.append({"path": rel, "status": "binary",
                           "size_bytes": pre_size,
                           "excerpt_start": 0, "excerpt_chars": 0,
                           "truncated": False})
            unavailable.append({"path": rel, "reason":
                                "binary content: not supplied as text"})
            notes.append(f"content: {rel} UNAVAILABLE "
                         "(binary content: not supplied as text)")
            continue
        full = data.decode("utf-8", errors="replace")
        excerpt = full[:per_file]
        truncated = len(full) > per_file
        shown_lines = excerpt.count("\n") + (1 if excerpt else 0)
        chunks.append({"path": rel, "status": "included",
                       "size_bytes": pre_size,
                       "chars_total": len(full),
                       "excerpt_start": 0, "excerpt_chars": len(excerpt),
                       "lines_shown": shown_lines, "truncated": truncated})
        if truncated:
            notes.append(
                f"content: {rel} ({pre_size} bytes on disk; excerpt chars "
                f"0:{len(excerpt)} of {len(full)}, {shown_lines} lines "
                f"shown, TRUNCATED -- remainder not supplied to the judges):\n"
                f"{excerpt}")
        else:
            notes.append(
                f"content: {rel} ({pre_size} bytes on disk, {len(full)} "
                f"chars, {shown_lines} lines, complete):\n{excerpt}")
    return {"text": "\n".join(notes), "chunks": chunks,
            "unavailable": unavailable}


_BARE_ARTIFACT_RE = re.compile(
    r"[\w\-./]+\.(?:py|js|ts|tsx|jsx|md|json|toml|yaml|yml)")


def _next_round_goal(original_goal: str, candidate: str) -> str:
    """The goal the next round plans against.

    A model-authored remaining-scope (the completion judge's ``remaining``,
    the completion nouls' remaining) is a RESTATED instruction when it
    carries quoted literals, and a restatement can substitute them --
    measured 2026-12-11 (#1126, third manufacturing site): the judge's
    remaining text rewrote "prints exactly: hello from tinsel" as a
    request to print 'Hello, world!', and the next round planned against
    the rewrite. When a candidate drops a contractual literal of the
    original goal while carrying quoted text of its own, the original
    goal governs the next round; the candidate still stands as the
    recorded remaining_scope for reporting.

    #1148: a candidate that is only a bare filename (or a list of them)
    is not a restatement at all -- the completion nouls' remaining for a
    missing artifact is the artifact's path ("palindrome.py"), and
    planning a round against a filename gives execution nothing to
    dispatch. The original goal governs; the candidate still stands as
    the recorded remaining_scope for reporting.
    """
    if not candidate:
        return original_goal
    parts = [part.strip() for part in re.split(r"[;,]", candidate)
             if part.strip()]
    if parts and all(_BARE_ARTIFACT_RE.fullmatch(part) for part in parts):
        return original_goal
    lowered = " ".join(candidate.lower().split())
    if "'" not in candidate and '"' not in candidate:
        return candidate
    for literal in _contractual_literals(original_goal):
        if " ".join(literal.lower().split()) not in lowered:
            return original_goal
    return candidate


def drive(*, goal: str, target_files: List[str], initial_plan: Dict,
          root_dir, plan_round: Callable[[str], Dict],
          execute_plan: Callable[[Dict], Dict],
          completion_chat: Callable[[str], str], emit: Callable[..., None],
          cancel_check=None, refused=None, max_rounds=MAX_ORCH_ROUNDS,
          jev_policy=None, jev_completion_threshold=None,
          preflight_budget=None, renew_consent=None):
    """Run plan -> execute -> judge until complete or the round budget ends.

    ``execute_plan`` is the only execution seam: the caller supplies the
    already-composed PlanExecutor invocation, while this function owns round
    state, re-planning, artifact truth, and completion semantics.

    ``preflight_budget`` and ``renew_consent`` are the restart-transition
    seams, both optional. When a paused round carries an allowed
    ``judgment["restart"]`` decision (read from the round plan's
    ``stage_judgments``), the transition re-enters at the declared target
    with completed evidence preserved: ``preflight_budget`` is called so the
    re-entered round re-preflights before any dispatch, and ``renew_consent``
    is called so the re-entered assignment renews consent rather than reusing
    the paused round's. Both receive the transition dict; their returns are
    not interpreted (a failure raises loudly instead of re-entering quietly).
    """
    all_results: Dict[str, Dict] = {}
    total_cost = 0.0
    rounds_history: List[Dict] = []
    #: What each executed round actually ran against, kept out of
    #: ``rounds_history`` so the round record's published shape is unchanged.
    executed_rounds: List[Dict] = []
    final_all_ok = False
    remaining_scope = ""
    consent_handoff = None
    current_goal = goal
    plan = initial_plan

    for round_no in range(1, max_rounds + 1):
        if cancel_check and cancel_check():
            raise ToolCancelled("Prompt execution was cancelled by user")
        if round_no > 1:
            emit("orchestration_round", round=round_no, goal=current_goal)
            plan = plan_round(current_goal)
            if plan.get("status") == "refused":
                if refused is not None:
                    # The refusal renderer must know what earlier rounds
                    # already executed: their writes are still on disk, so an
                    # unconditional "nothing was saved" would be false (#683
                    # finding 17). Short actions have no history yet.
                    return refused(plan, executed_rounds)
                return {"status": "refused", "plan": plan}
            emit("dag_planned", total_nodes=plan["total_nodes"],
                 total_ceiling=plan["total_cost_ceiling"],
                 nodes=[{"node_id": n["node_id"],
                         "instruction": n["instruction"],
                         "target": (n.get("target_files") or [""])[0]}
                        for n in plan.get("nodes", [])])

        nodes = (plan.get("dag") or {}).get("nodes") or []
        if not nodes:
            remaining_scope = ("planner produced no executable nodes "
                               f"for: {current_goal[:150]}")
            break

        round_results = execute_plan(plan)
        for nid, result in round_results.items():
            if isinstance(result, dict):
                result.setdefault("node_id", nid)
        all_results.update({f"r{round_no}/{nid}": result
                            for nid, result in round_results.items()})
        round_cost = sum(float(result.get("cost", 0.0) or 0.0)
                         for result in round_results.values())
        total_cost = round(total_cost + round_cost, 6)
        round_ok = bool(round_results) and all(
            result.get("status") in {"ok", "changed", "completed"}
            for result in round_results.values())
        rounds_history.append({
            "round": round_no, "goal": current_goal[:200],
            "nodes": len(nodes), "all_nodes_ok": round_ok,
            "cost": round(round_cost, 6),
        })
        # Named so a later refusal can say what this round left written instead
        # of claiming the run wrote nothing (#683 finding 17).
        executed_rounds.append({
            "round": round_no,
            "targets": sorted({
                str(target)
                for node in (list(nodes) + list(plan.get("nodes") or []))
                if isinstance(node, dict)
                for target in (node.get("target_files")
                               or node.get("targets") or [])
                if str(target).strip()}),
        })

        # A consent decline/defer is a sovereign stop. Preserve the completed
        # node results and return a handoff envelope instead of
        # asking a completion model to override the decision or planning a
        # fresh package in the same run.
        blocked = next((result for result in round_results.values()
                        if isinstance(result, dict) and result.get("status")
                        in {"consent_blocked", "deferred"}), None)
        if blocked is not None:
            # Assistance breakpoint (#460): when the paused result names the
            # help it needs (kind + detail quadruple), say so on the event
            # stream and pin it to this round's history. A malformed or
            # absent need fails closed to no request -- the pause below is
            # unchanged, and the completion judge is still never consulted
            # for a sovereign stop.
            assistance = produce_assistance_request(blocked)
            if assistance["requested"]:
                emit(ASSISTANCE_REQUESTED_EVENT,
                     kind=assistance["kind"],
                     artifact=assistance["detail"]["requested_artifact"],
                     detail=assistance["detail"],
                     node_id=blocked.get("node_id"),
                     reason=str(blocked.get("reason") or
                               "execution consent deferred"))
                rounds_history[-1]["assistance"] = {
                    "requested": True,
                    "kind": assistance["kind"],
                    "detail": assistance["detail"],
                }
            # Slice-2 restart controller (#459): the paused round re-enters
            # when (and only when) its plan carries an allowed
            # ``judgment["restart"]`` decision. The reader is
            # ``consume_restart_decision``; a refused, blocked, terminal, or
            # absent decision keeps the pause below exactly as before.
            restart_decision = ((
                plan.get("stage_judgments") or {}).get("execution") or {}
            ).get("restart") if isinstance(plan, dict) else None
            if restart_decision is not None:
                transition = consume_restart_decision(
                    restart_decision, completed_results=all_results)
                rounds_history[-1]["restart"] = {
                    "reentered": bool(transition["reenter"]),
                    "target": transition["target"],
                    "preserved_stages": transition["preserved_stages"],
                    "preserved_nodes": sorted(
                        transition["preserved_evidence"]),
                    "consent_renewal_required": transition[
                        "consent_renewal_required"],
                    "staleness_reason": transition["staleness_reason"],
                }
                if transition["reenter"]:
                    if preflight_budget is not None:
                        preflight_budget(transition)
                    if renew_consent is not None:
                        renew_consent(transition)
                    preserved_ids = sorted(
                        transition["preserved_evidence"])
                    emit("orchestration_note",
                         note=("restart to {0}: re-entering with {1} "
                               "completed node(s) preserved ({2}); budgets "
                               "re-preflighted; consent stale ({3}), "
                               "renewal forced".format(
                                   transition["target"],
                                   len(preserved_ids),
                                   ", ".join(preserved_ids)
                                   if preserved_ids else "none",
                                   transition["staleness_reason"])))
                    remaining_scope = (
                        "restart to {0}: {1}; preserved evidence: {2}".format(
                            transition["target"],
                            str(blocked.get("reason") or
                                "execution consent deferred"),
                            ", ".join(preserved_ids)
                            if preserved_ids else "none"))
                    current_goal = remaining_scope or goal
                    continue
                emit("orchestration_note",
                     note=("restart refused or blocked ({0}); keeping the "
                           "pause".format("; ".join(
                               transition["reasons"]) or "no reason given")))
            remaining_scope = str(blocked.get("reason") or
                                  "execution consent deferred")
            consent_handoff = {
                "schema": "jev-work-package-handoff-v1",
                "status": blocked.get("status"),
                "node_id": blocked.get("node_id"),
                "assignment_id": blocked.get("assignment_id"),
                "assignment_digest": blocked.get("assignment_digest"),
                "completed_results": dict(all_results),
                "reason": remaining_scope,
            }
            if assistance["requested"]:
                consent_handoff["assistance"] = {
                    "kind": assistance["kind"],
                    "detail": assistance["detail"],
                }
            break

        artifact_notes = []
        seen_paths = set()

        def note_artifact(rel):
            rel = str(rel).replace("\\", "/").strip("`'\" .")
            if (not rel or rel in seen_paths or len(seen_paths) >= 8
                    or ".." in rel):
                return
            seen_paths.add(rel)
            path = Path(root_dir) / rel
            if path.is_file():
                try:
                    lines = len(path.read_text(encoding="utf-8",
                                               errors="replace").splitlines())
                except OSError:
                    lines = 0
                artifact_notes.append(f"artifact truth: {rel} present ({lines} lines)")
            else:
                artifact_notes.append(f"artifact truth: {rel} MISSING from the repository")

        for target in target_files:
            note_artifact(target)
        for match in re.finditer(
                r"\b[\w-]+\.(?:py|js|ts|tsx|jsx|md|json|toml|yaml|yml)\b",
                goal):
            note_artifact(match.group(0))

        # Direct-reference completion (#459): the judges read the
        # deliverable contents (bounded, chunked, declared) plus the real
        # verification output, supplied by code. Absent files stay with
        # artifact truth (``missing``); files whose content code could not
        # supply are the code-owned refusal below.
        content = deliverable_content_evidence(list(seen_paths), root_dir)
        content_unavailable = list(content["unavailable"])
        verification_notes = []
        final_gate = round_results.get("final_gate")
        if isinstance(final_gate, dict):
            verification_notes.append(
                "verification final_gate status="
                f"{final_gate.get('status', '?')} returncode="
                f"{final_gate.get('returncode', '?')} gate="
                f"{str(final_gate.get('gate') or '')[:200]} output="
                f"{str(final_gate.get('output') or '')[-1000:]}")

        summary = build_state_summary(
            list(round_results.values()),
            extra_notes=[f"orchestrator round {round_no} of {max_rounds}"]
            + artifact_notes
            + [_SUMMARY_NAVIGATION_ONLY_NOTE]
            + ([content["text"]] if content["text"] else [])
            + verification_notes)
        # JEV-P3-completion: when a policy owner is attached, run artifact/goal
        # nouls BEFORE the generative judge. Without policy, keep the existing
        # judge-then-artifact-override contract (unchanged hermetic tests).
        missing = [note for note in artifact_notes if "MISSING" in note]
        if jev_policy is not None:
            pre_judge = assess_completion_nouls(
                goal, summary, jev_policy=jev_policy,
                named_artifacts=list(seen_paths) if seen_paths else None,
                root_dir=root_dir)
            rounds_history[-1]["jev"] = {
                "native": bool(pre_judge.get("jev_native")),
                "supported": pre_judge.get("jev_supported"),
                "cannot_complete": bool(pre_judge.get("cannot_complete")),
                "reason": pre_judge.get("reason"),
                "fallback_reason": getattr(
                    pre_judge.get("result"), "fallback_reason", None),
            }
            if pre_judge["cannot_complete"] or content_unavailable:
                content_note = (
                    "; deliverable content unavailable: "
                    + ", ".join(item["path"] for item in content_unavailable)
                    if content_unavailable else "")
                emit("orchestration_note",
                     note=f"completion nouls refuse complete: {pre_judge['reason']}"
                          + (f" ({len(pre_judge['missing_artifacts'])} missing)"
                             if pre_judge["missing_artifacts"] else "")
                          + content_note)
                if pre_judge["missing_artifacts"] or content_unavailable:
                    final_all_ok = False
                    content_remaining = (
                        "deliverable content unavailable: "
                        + "; ".join(f"{item['path']} ({item['reason']})"
                                    for item in content_unavailable)
                        if content_unavailable else "")
                    remaining_scope = "; ".join(part for part in
                                                [(pre_judge["remaining"]
                                                  or pre_judge["reason"]),
                                                 content_remaining]
                                                if part)
                    current_goal = _next_round_goal(goal, remaining_scope)
                    # Code-owned fail: do not spend the generative judge.
                    continue
            # A live Jev completion signal can require another round before
            # the generative judge is allowed to spend.  The threshold is
            # opt-in so existing library callers retain their historical
            # contract; the agent lane supplies the operator's confidence gate.
            # Operator ruling (2026-12-07): the bar is "verifiably done" --
            # a round whose work is verifiably done (every node ok incl.
            # the final verification gate, no missing artifacts, no
            # unavailable deliverable content) is not held for another
            # round by the probabilistic support score; the score stays
            # recorded in the round history. Rounds that are NOT
            # verifiably done keep the full threshold.
            jev_supported = pre_judge.get("jev_supported")
            verifiably_done = bool(round_ok) and not missing \
                and not content_unavailable
            if (pre_judge.get("jev_native")
                    and jev_completion_threshold is not None
                    and isinstance(jev_supported, (int, float))
                    and float(jev_supported) < float(jev_completion_threshold)
                    and not verifiably_done):
                final_all_ok = False
                remaining_scope = (
                    f"Jev completion support {float(jev_supported):.3f} is below "
                    f"the required {float(jev_completion_threshold):.3f}")
                # The deficit here is certification, not scope: the work
                # itself is the original goal, so the next round keeps
                # that goal. Replacing it with this status sentence (the
                # pattern the cannot-complete branch uses for genuinely
                # actionable scope) makes later rounds plan and judge
                # against a sentence about the judge -- measured support
                # decayed across rounds (0.97, 0.75, 0.82) on identical
                # completed work.
                emit("orchestration_note", note=remaining_scope)
                continue
        try:
            verdict = assess_completion(goal, summary, completion_chat)
        except HarnessError as exc:
            emit("orchestration_note", note=f"completion judge failed: {exc}")
            verdict = None
        if verdict is None:
            final_all_ok = round_ok
            if not final_all_ok:
                remaining_scope = "completion judge unavailable; see per-node failures"
            break
        if verdict["complete"] and not round_ok:
            emit("orchestration_note",
                 note="judge said complete but one or more nodes did not succeed; "
                      "overriding to incomplete")
            verdict = {"complete": False,
                       "remaining": "one or more execution nodes did not complete",
                       "reason": "node failure despite completion verdict"}
        if verdict["complete"] and missing:
            emit("orchestration_note",
                 note=f"judge said complete but {len(missing)} named artifact(s) missing; "
                      "overriding to incomplete")
            verdict = {"complete": False,
                       "remaining": "; ".join(missing),
                       "reason": "named artifacts missing despite verdict"}
        if verdict["complete"] and content_unavailable:
            emit("orchestration_note",
                 note="judge said complete but deliverable content for "
                      f"{len(content_unavailable)} file(s) was unavailable; "
                      "overriding to incomplete")
            verdict = {"complete": False,
                       "remaining": "; ".join(
                           f"{item['path']} ({item['reason']})"
                           for item in content_unavailable),
                       "reason": "deliverable content unavailable despite verdict"}
        if verdict["complete"]:
            final_all_ok = True
            break
        remaining_scope = verdict["remaining"] or verdict["reason"]
        current_goal = _next_round_goal(goal, remaining_scope)

    return {
        **({"status": "deferred", "handoff": consent_handoff}
           if consent_handoff is not None else {}),
        "all_results": all_results,
        "total_cost": total_cost,
        "rounds_history": rounds_history,
        "final_all_ok": final_all_ok,
        "remaining_scope": remaining_scope,
        "plan": plan,
    }
