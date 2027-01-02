# Architecture

Harness is a dependency-light Python package with three surfaces:

- `harness.cli`: command-line parsing and presentation;
- `harness.mcp`: JSON-RPC/MCP parsing and presentation;
- library modules: policy, orchestration, transport, and evidence.

## Ownership

- `osal.py`: the ONE owner of operating-system contact (PLAT-osal-module):
  process launch (`run`, `run_bounded` — argv lists, never a shell string),
  text I/O with fixed encoding and newline policy (`read_text`, `write_text`,
  `atomic_write_text`, `detect_newline`), path comparison and containment
  (`norm_path`, `same_path`, `is_within`, `display_path`,
  `normalize_roots`), key-file permissions (`keyfile_mode`,
  `keyfile_is_insecure` — "not modelled" on Windows, never a fabricated
  mode), and the browser hand-off (`open_url`). `tests/test_osal_boundary.py`
  enforces the boundary: `subprocess`, `os.name`, `sys.platform` and
  `webbrowser` outside this module fail the build.
- `gate_runner.py`: gates as DATA (PLAT-cmd-data). The documented gates
  (`GATES`, with `{python}` resolved from `sys.executable` at render time),
  the one shell-free runner `run_gate`, the Windows-aware `split_command`
  (POSIX shlex eats backslashes, so drive letters and UNC prefixes are
  protected before tokenizing), and `validate_gate` for preflight. The verify
  gate (`filesafety.default_run_verify`) and the plan stage gate
  (`cli.on_stage_done`) both go through it, so a gate cannot work in one code
  path and fail in another.
- `config.py`: settings, model-pool defaults, lane budgets, and Jev endpoint/model/threshold configuration
  (`effective_lane_policy` is the ONE owner of per-lane output budgets and
  reasoning modes; lanes resolve policy through it, never locally).
  `resolve_hourglass(settings, opts)` is the ONE owner of the hourglass
  switch mapping: a per-request flag wins, otherwise the settings file. The
  CLI passes its parsed flags, MCP is seeded from it at startup, and the
  agent's edit lane passes no flags -- every lane therefore runs the same
  hourglass the settings file describes instead of re-deriving it.
- `jev.py`: the Phase 0 TypeSafe System One adapter: official primitive
  packs and answer parsing, input-token cost math, live thresholding, and
  honest local AST/JSON/diff fallback. Lane policy does **not** live here.
- `jev_policy.py`: the ONE Jev policy owner (JEV-P1/P3/P5): when a typed
  call may dispatch, bounded spend preflight, one ledger `jev_eval`, the
  shared `structural` envelope, and utilization packs (route, triage-files,
  context, claims, completion, issue-sort). `session.jev_for` and
  `engine_for` route through `policy_for` — no orphan `JevEvaluator`
  construction outside this owner.
  Resilience: identical live calls are answered from a bounded process-wide
  cache (hits are zero-cost `cache_hit` ledger rows); free fallbacks and
  refusals are deduped per (site, reason, state) with `repeat_count` deltas
  (`flush_fallbacks()` writes the tail); and a per-site circuit breaker opens
  after consecutive transport failures, degrading calls exactly like a
  transport failure (`fallback_reason=circuit_open`, never harder). On the
  real transport the cache and breaker board are shared per process and
  endpoint+key (policies are built per request); an injected transport gets
  private ones, so the breaker is per-`JevPolicy` there.
- `jev_route.py`: the SITE-2 model-route evaluator family (#309): the
  query-text view, the cheapest capable declared rung with the
  confidence-aware escalation floor (`LOW_CONFIDENCE_FLOOR`), and the
  fail-closed envelope that answers with the code-owned tier heuristic and
  never invents a rung. Lane choice stays in `evaluate_route`. It receives
  the `JevPolicy` instance and never imports it at module scope, so
  dispatch, spend, settlement and ledger semantics stay in the one policy
  owner.
- `jev_claims.py`: the JEV-P3 claim-support evaluator family (#309): the
  optional lean support flags a caller may ask for before a panel judge,
  advisory only, with an unusable live answer reported as unknown rather
  than invented, and the `claims_skipped` path when the check is off or the
  payload is empty. Claims lint stays in `harness.claims`. It receives the
  `JevPolicy` instance and never imports it at module scope, so dispatch,
  spend, settlement and ledger semantics stay in the one policy owner.
- `jev_audit_dimensions.py`: the 4-dimensional self-audit evaluator family
  (#309): the dimension-text view, the declared-legend resolver with its
  low-confidence rule, `not_evaluated` for a dimension the run did not
  measure (never a fabricated zero) and the `bar_95_pass` gate that fails
  closed on any partial run. The resolver also stays importable from
  `harness.jev_policy`, where callers import it. It receives the `JevPolicy`
  instance and never imports it at module scope, so dispatch, spend,
  settlement and ledger semantics stay in the one policy owner.
- `jev_phase_completion.py`: the JEV-BAR phase-completion evaluator family
  (#309): the bounded evidence-text view, the judgment carrying declared
  axis levels and bucket ids only (an out-of-pack answer is reported,
  never replaced by a guess) and the fail-closed envelope with the
  pack-keyword fallback. It receives the `JevPolicy` instance and never
  imports it at module scope, so dispatch, spend, settlement and ledger
  semantics stay in the one policy owner.
- `jev_repo.py`: the JEV-P6 repo-summary evaluator family (#309): the
  bounded element-text view, the judgment carrying declared axis, score
  and noul ids only (an out-of-vocabulary answer is reported, never
  replaced by a guess) and the 0-hallucination envelope with the keyword
  fallback. It receives the `JevPolicy` instance and never imports it at
  module scope, so dispatch, spend, settlement and ledger semantics stay
  in the one policy owner.
- `jev_log.py`: the JEV-LOG log-item evaluator family (#309): item-text
  normalization, the judgment bound to operator pack fields and declared
  score levels only (no invented bucket, path, action or level) and the
  0-hallucination envelope with the keyword fallback. It receives the
  `JevPolicy` instance and never imports it at module scope, so dispatch,
  spend, settlement and ledger semantics stay in the one policy owner.
- `jev_issue_sort.py`: the JEV-P5 issue-sort evaluator family (#309):
  issue-text normalization, the combo bound to operator pack fields only
  (no invented path or action) and the 0-hallucination envelope, with the
  keyword fallback for unkeyed, transport-failed and out-of-pack answers.
  It receives the `JevPolicy` instance and never imports it at module
  scope, so dispatch, spend, settlement and ledger semantics stay in the
  one policy owner.
- `jev_scope.py`: the HUL-C mission-scope evaluator family (#309): the
  typed answer readers, the determination (complete only when verifier,
  success, scope coverage, claims and the human block all hold; an unkeyed
  or fallback evaluation can never alone mark complete), the state-facts
  normalizer and the fail-closed envelope. It receives the `JevPolicy`
  instance and never imports it at module scope, so dispatch, spend,
  settlement and ledger semantics stay in the one policy owner.
- `jev_packs.py`: typed question packs + local heuristics imported by
  `jev_policy` (still one policy owner, never a second client).
- `jev_completion.py`: owns the phase-completion bar; packs in `jev_packs.py`; policy call via `JevPolicy.evaluate_phase_completion` (site `phase_completion`).
- `site_export.py`: the ONE boundary owner between a private evidence ledger
  and the public Proof Bench site (SITE-*): rebuilds sanitized runs from an
  allowlist of ledger events, requires a consent record and a hash chain
  that verifies, and refuses (never redacts) on secret-shaped content.
  No other module may produce a `site-bundle-v1` payload.
- `service.py`: canonical verify/claims request assembly shared by the CLI
  and web interfaces (prompt/claims reading, cancelled-run envelope,
  cost/meta attachment). Interfaces consume it; they do not re-derive the
  verify lane.
- `validation.py`: shared trust-boundary validation.
- `spend.py`: cost ceilings, pricing, BYOK, model discovery, and the HUL-B dual-budget envelope (ONE owner of `working_remaining = max_cost - spent - terminal_reserve`; attempt preflight/reserve/record never eat the terminal reserve; terminal findings may spend up to the reserve).
- `chat.py`: model transport payloads and output usability (one owner of the
  text-shape verdicts: `assess_output` for lane gates, `looks_truncated` for
  bodies cut off mid-JSON).
- `panel.py`: panel/judge verification. The judge seat is a rotation: one
  predicate (`_judge_fallback_candidates`) names both the preflight reserve
  seats and the runtime fallback candidates, so the worst-case ceiling always
  covers rotation; `_run_judge_attempt` is the single owner of one seat
  attempt (call, classify, bill, ledger, emit) shared by the primary, the
  bounded transient retry, and each fallback. BYOK judges stay
  single-attempt (`record_byok` only -- invisible spend never bills); the
  seat never fabricates a verdict (exhausted seat defers with raw panel
  outputs).
- `convergence.py`: deterministic structured-claim tally and specialist lane.
- `consent.py`: consent probes and renewal.
- `apply.py`: request preparation, model dispatch, rotation, and round orchestration.
- `apply_gate.py`: candidate writes, verification, previews, escalation gates, and failed-run transaction policy.
- `apply_state.py`: frozen request data and mutable per-run state for the apply engine.
- `batch.py`: multi-file orchestration over the apply engine.
- `prompts.py`: prompt and response contracts.
- `filesafety.py`: atomic writes, backups, and verification execution.
- `continuation.py`: persisted continuation authority and gate identity.
- `ledger.py`: hash-chained evidence.
- `decision_trace.py`: the ONE home for durable decision traces (D5-1, #466
  record 7002802650): the versioned `trace_v1` envelope (event/kind/subject/
  call/attempt/causal ids, happened/appended times, spec ref) and the shared
  terminal payload, one writer (`DecisionTrace.record`) appending
  `decision_trace` rows to the hash-chained ledger, one reader spanning the
  active file and retained segments (`ledger.segment_paths`), per-brief
  window pinning (segments + hashes + ledger positions + coverage/gaps), and
  the `campaign.event` kind that keeps campaign histories after the sidecar
  is gone (#469). Fail-closed on an unavailable sink applies only to
  audit-enabled entry points; ordinary traffic records the gap for the
  reader instead of deferring.
- `results.py`: apply result vocabulary and exit-code policy.
- `rankings.py`: rankings-driven pool-candidate refresh (daily OpenRouter
  rankings -> catalog intersection -> one-vote probe gate). Advisory only:
  it never mutates configuration.
- `dag.py`: DAG data only (`DAGNode`, `TaskDAG`, validation, topological
  batches, serialization).
- `plan_contracts.py`: the plan lane's vocabulary contract -- stage, state
  and outcome names plus the round-trip/brief bounds. Stage composition,
  context intake, consensus and the waist import these instead of
  redefining them (#308).
- `plan_decompose.py`: decomposition owner (M1) -- `build_decomposition_prompt`,
  the strict JSON recovery helpers, `parse_decomposition_response`,
  `decomposition_repair_record`, `heuristic_decompose_goal` and
  `decompose_via_llm`. Nothing here knows about consensus or budgets (#308).
- `plan_consensus.py`: consensus and confirmation owner (M2) -- the consensus
  prompt/parse, tier classification (`plan_task`), the window reader
  (`read_window`), the verdict vocabulary and the confirmation gate
  (`confirm_plan`). The gate resolves its own frontier rung (never a
  decomposition seam) and fail-closes on a refusal or an unreachable rung;
  spend still flows through the caller's one governor (#308).
- `plan_context.py`: context-intake owner -- `compose_arguments`, brief
  assembly (`intake_brief`), the recondense decision and the wanted-stage
  selection (`resolve_stages`), which the recondense evidence drives. It
  reads files through a caller-supplied reader; it never spends or
  dispatches (#308).
- `plan_stages.py`: stage composition and budget owner -- `compose_stages`,
  the per-stage ceiling (`stage_budget`), the state view
  (`stage_states`), `composition_envelope`, `plan_outcome` and the
  `planning_ladder` (#308).
- `plan_chunker.py`: the tier-0 chunking policy owner -- the one-pass output
  budget (`single_pass_output_tokens`), the word-boundary instruction split,
  each node's rung read budget (`rung_read_budgets`), range slicing and
  `chunk_oversized_nodes`: a target past the engine's rewrite cap or output
  budget becomes ONE node with the `backend: "diff"` hint, while an
  instruction past `MAX_INSTRUCTION_CHARS` or a target larger than the
  rung's declared read budget -- `capability.source_budget_for` -- splits
  into ordered chunks (#308).
- `waist.py`: the plan-lane composition root. It keeps `compose_plan`, the
  planning loop (`run_planning`/`PlanningOutcome`), the single-pass fitting
  wrapper (`_fit_plan_to_single_pass`, which applies the chunker owner's
  policy and re-derives node details when the DAG changed), per-node routing
  kwargs (`node_apply_kwargs`) and the ladder resolvers. Callers plan by calling `compose_plan`; the
  concerns above are owned by their own modules and remain importable from
  the waist for existing callers (`_COMPAT_308`).
- `worktree.py`: `WorktreeIsolation` -- create/audit/**commit**/merge/discard
  per-node worktrees. `merge(handle, paths)` commits the node's declared work
  before merging the branch: a worker writes files but a branch carries only
  what the worktree committed, so merging an uncommitted worktree is
  "Already up to date" and the edit silently never lands while the node
  reports ok. Declared targets may be repo-relative (agent lane) or absolute
  (MCP lane); both are normalized to worktree-relative paths for the audit
  and the commit.
- `executor.py`: `FileLockManager`, `ConcurrentExecutor` (reserver/isolator
  seams), and `PlanExecutor` -- the ONE plan-lane execution assembly: worker
  count, per-node cost reservations, git-worktree isolation rooted at the
  tree being edited, write attestation, and per-node routing kwargs. The
  CLI, MCP, and the agent's edit lane all build this object, so how a plan
  runs is derived once, and each passes `run_ceiling` (the session budget it
  is really running under) so no lane bounds a reservation by a nominal
  default. The reservation itself is `spend.NodeReserver`'s: a node's own
  route ceiling (a free tier's $0.00 included) or a fallback capped by the
  run ceiling, with `SpendGovernor.remaining()` as the single answer to
  "what can this run still commit".
- `orchestrator.py`: the autonomous edit driver. It owns bounded
  plan -> execute -> completion-judge rounds, re-planning remaining scope,
  artifact-truth checks, and round/result state. `assess_completion`,
  `triage_files`, `keyword_fallback`, and `build_state_summary` are its
  injectable decision helpers; execution is supplied through one
  `execute_plan` callback backed by `executor.PlanExecutor`.
- `repo_scope.py`: repo file discovery and verification-gate discovery.
- `history.py`: chat-turn persistence and session listing (CLI/ui-server
  seam included).
- `web.py`: web context gathering for the chat lane.
- `agent.py`: the chat/GUI lane's intent classifier and dispatch façade; its
  edit path composes `repo_scope` -> `waist.compose_plan` ->
  `orchestrator.drive` -> `executor.PlanExecutor` -> `history`. It owns only
  lane-specific apply callbacks and presentation/event assembly, not round
  progression, completion policy, or plan state.
- `session.py`: dependency composition.
- `mcp.py`: MCP JSON-RPC framing, request lifecycle, tool contracts, boundary validation, and engine dispatch.

Interfaces translate input into shared request policy; they do not reimplement
engine or safety behavior. MCP and library callers pass through the shared
validators in `validation.py` before engine dispatch. Every network call is
governed, every model response is untrusted, and a gated edit is only successful
after the real verification command passes.

## Worktree merge external-writer contract

`WorktreeIsolation.merge` is a guarded local merge, not an atomic transaction.
It serializes merge attempts per repository path inside one process with a
`threading.Lock`. It computes the merge tree without touching the checkout,
checks the exact checked-out symbolic ref or detached HEAD and the index and
worktree before updating the ref, and advances the destination ref with
`git update-ref` against the captured base commit (compare-and-swap). It
re-checks the ref, index and worktree afterward and refuses on detected drift.
When it still owns the ref and tree, it attempts a best-effort rollback.

It does not make a merge universally atomic or overwrite-proof. The ref
update, index update and worktree update are separate git steps, not one
transaction. The lock excludes threads in the same process only; it does not
exclude another process or any external writer that does not take the same
lock. A writer can change the ref, index or worktree between checks or after
the final verification, and a crash between steps can leave partial state.
Detected external changes are left in place, but undetected or later changes
cannot be prevented. External writers must serialize with Harness or use a
separate clone or worktree; Harness does not coordinate with uncooperative
git writers.

## Data flow and state ownership

```
CLI/MCP input -> validation.py -> session composition -> ApplyEngine/PanelEngine
                         |                 |                    |
                         |                 |                    +-> chat.py -> SpendGovernor
                         |                 +-> Router, Ledger, filesystem ports
                         +-> plain request data                         |
                                                          result dict <- results.py
```

Plan-lane direction (one owner per stage): interfaces validate -> `waist.compose_plan`
plans (decompose, classify, confirm) -> `executor.PlanExecutor` executes
(parallel workers, reservations, isolation, attestation) -> `spend`/`ledger`
record -> interfaces render. The agent's edit lane is a caller of that same
chain, with `orchestrator.drive` owning its judge loop; the hourglass switches
it reads come from `config.resolve_hourglass`, exactly as the CLI's do.

`ApplyRequest` is an immutable value object for one apply, including its bound continuation gate. `RunState` is the sole mutable transaction record and is passed explicitly through orchestration and gate operations. `GatePolicy` owns only filesystem/gate effects and result events; `AutonomyLedger` owns persisted evidence; and `Router` owns configured pools but is never mutated per request. `McpServer` owns JSON-RPC framing, tool contracts, shared boundary validation, lane scheduling (one serial worker each for mutation / spendy / observe), cooperative cancellation and per-tool deadlines, engine dispatch, and response lifecycle. Identified MCP request IDs remain reserved through response serialization, while notifications never emit responses. Rendering and exit-code policy remain at the CLI/MCP boundary (`cli.py`, `mcp.py`, `output.py`).
