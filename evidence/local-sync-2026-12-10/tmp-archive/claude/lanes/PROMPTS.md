# Lane prompts (2026-09-27 23:30 HST). Trackers: Lane 1 = PR #116 (+#117), Lane 2 = PR #119 (+ draft #118), Lane 3 = PR #120

## Lane 1: REDIRECT for the stopped "Drive PR 116 to Completion" thread (send as the next message)

Resume. Operator redirect: this tightens PR #116; it does not replace it.
You were cut off because the free Freebuff session ran out. Your work on disk is intact.

Verified state at cutoff:
- The worktree is on feat/trusted-pypi-publish-107 (PR #117 @ ff7c69c).
- UNCOMMITTED: decision-gate v2 (jev_packs.py, jev_policy.py, tests/test_jev_decision_gate.py) and the DF-JEV-5/DF-AUDIT-3 canon edits.
- The last green full suite (2360 OK) predates the docs-only edits. The rerun never happened: .suite.log only says "setsid: command not found".
- The #107 owner ask is posted. #108 is untouched.
- A backup of the uncommitted work is on origin/salvage/4e01c2ef-decision-gate-v2 (b781203). Still commit your own branch, and delete the salvage branch once your PR merges.

Next, in order. Commit and push at every green step.
1. `rm .suite.log`. Rerun the suite in two halves, each under 600s. No setsid or nohup.
   `python -W error::ResourceWarning -m unittest discover -s tests -p "test_[a-j]*.py"`, then the same with `-p "test_[k-z]*.py"`.
2. Move gate v2 off the #117 branch: `git stash && git switch -c fix/decision-gate-v2 origin/main && git stash pop`.
   Commit, push, and open its PR. #117 stays at 3 files.
3. Builder != grader: v2 changed the rule that blocked your own merge. Wait for the Lane 3 verification comment (tracker #120).
   Then merge gate v2, then #117, one at a time under the 100%-safe rule.
4. #108: stamp or waive the 9 docs until `scripts/validate_handoff_scope.py` reports zero findings. Prep the warn-mode CI job.
5. HV-1: typed integrations only, in jev_packs.py/jev_policy.py plus tests.
   Mine origin/salvage/5a7406c2-hv1-jev-integrations and origin/salvage/9531ead7-jev-policy-tweak first.
   Call-site wiring belongs to Lane 2 (#119, HV-5).
6. One canon-truth PR (you are the sole canon/AGENTS.md writer):
   - update the STATUS header, which still says "2026-09-24 post PR #88", and record #109 and #111-#115;
   - change AGENTS.md's "HV-0 remains next" to HV-4;
   - make the HV-2 row agree with Next-slice item 15;
   - fix the HV-3 row (live Jev: 46.67, with status_honesty and residual_scope BLOCKING);
   - split the JEV-P4 residual into its own row;
   - add the 3-lane table and the operator ruling: 3 lanes, merges FIFO one at a time, trackers #116/#119/#120.
7. Amend #116's DoD to "mission items complete". Never write "harness comprehensively complete" while HV-4..6 (Lane 2) and the Exit rows are open.
   The final commit deletes the mission file; then seal.
8. RSI and hygiene: the salvage/* branches now preserve all orphaned worktree work. List stale worktrees for Lucas and delete nothing.
   Ledger pollution and the other infra findings belong to Lane 3.
Rules:
- private HARNESS_LEDGER for every run; HARNESS_USE_FREE=false;
- never harness.exe (the shared editable install is stale);
- Lanes 2/3 own their files (table in docs/lane2-hourglass-mission.md on #119).

## Lane 1: mission prompt (only if you start a fresh thread)

Lane 1, Freebuff mission lane. You own PR #116 (docs/harness-completion-mission.md) and PR #117.
Read AGENTS.md, then docs/jev-roadmap.md (the canon), then the mission file.
Lanes 2 (#119, Hourglass HV-4..6) and 3 (#120, verifier + infra) run in parallel; the ownership table is in docs/lane2-hourglass-mission.md.
You own jev_packs.py and jev_policy.py (+ tests), .github/workflows/*, the handoff-scope files, the canon header / Next slice / non-HV rows, and AGENTS.md.
Order:
1. decision-gate v2 PR, on its own branch
2. #117
3. #108
4. HV-1 integrations (no call sites)
5. canon-truth PR, including the 3-lane ruling
6. RSI iterations (Jev KEEP/DROP; stop after 2 zero-KEEP iterations)
7. hygiene: list only, never delete
Merge under the 100%-safe rule, one merge at a time across lanes, and only after a Lane 3 verification comment.
Commit and push at every green checkpoint. Run the suite in two halves. Use a private HARNESS_LEDGER. Never harness.exe or setsid.
DoD: mission items done and the canon honest. Never claim the harness complete while Lane 2 rows are open.
The final commit deletes the mission file; merge #116 as the seal.

## Lane 2: mission prompt

Lane 2, Hourglass chain. You own tracker PR #119. Your mission is docs/lane2-hourglass-mission.md on branch mission/lane2-hourglass.
Read it first, then AGENTS.md and the canon's HV section.
Start with draft PR #118: `git fetch origin && git checkout -B feat/hv4-waist-composition origin/feat/hv4-waist-composition`.
It is the salvaged HV-4 implementation: stages.py plus the named tests, with 113 targeted tests passing.
Reconcile the newer waist wiring on origin/salvage/704d1bdf-hv4-waist-wiring and verify against the HV-4 row.
Drive #118 green, get the Lane 3 verification comment (#120), then merge (100%-safe rule, one at a time, FIFO).
Then HV-5 (wire Lane 1's HV-1 integrations at the call sites), then HV-6 (surfaces and dogfood; the dogfood needs Lucas's spend approval).
You own:
- HV-4: waist.py, stages.py, config.py stage resolution, plan modules
- HV-5: agent.py, apply.py, consent.py
- HV-6: CLI/MCP adapters
- the HV-4..6 canon rows and their jev-phase contracts
Never edit Lane 1 files; ask for changes in your PR body.
Rules:
- commit and push at every green checkpoint;
- operator .venv python -m from the worktree root; private HARNESS_LEDGER;
- suite in two halves; hermetic until HV-6;
- name the tests as coverage evidence, since D12 is inert.
DoD is in the mission file. The final commit deletes it; merge #119 as the seal.

## Lane 3: mission prompt

Lane 3, verifier and infra. You own tracker PR #120. Your mission is docs/lane3-verify-infra-mission.md on branch mission/lane3-verify-infra.
Read it first, then AGENTS.md and the canon.
Job 1, always first: verify every Lane 1/2 PR before it merges.
- Use a clean detached worktree at the PR head with a private HARNESS_LEDGER.
- Run ruff, compileall, both suite halves, audit.py, and a live `jev-phase --phase <ID>`.
- Review adversarially: row DoD, file ownership, scope, STATUS honesty, and tests that execute the new lines.
- Post one "Lane 3 verification: PASS | PASS-WITH-NITS | FAIL" comment. Never approve, merge, or push to others' branches.
- Queue: Lane 1's decision-gate v2 PR (judge the rule on its merits), then #117, then #118.
Job 2 when the queue is empty (your own PRs, one at a time; Lane 1 verifies them):
1. The unit suite pollutes the configured ledger (42,698 fake jev_eval events in the real one).
   Fix it tests-only, add a guard test, and fix test_cost_cli's ignored HARNESS_LEDGER_PATH.
2. DF-AUDIT-3: make D12's skip visible and fail closed in CI, then re-baseline. The traced run takes about 40 minutes; use PowerShell Start-Process, not setsid.
3. Stop ledger.py warning about its own lock file.
4. Add a notice when `jev-phase --all` ignores live mode.
5. Rewrite the repo-summary pack criteria (89% of judgments ambiguous).
6. Report the environment issues to Lucas.
Rules:
- commit and push at every green checkpoint;
- operator .venv python -m; no OpenRouter spend;
- your own files only: test isolation, audits/self/*, harness/ledger.py, packs/repo_summary.pack.json.
DoD is in the mission file. The final commit deletes it; merge #120 as the seal.

## Lane 2: steering #1: WITHDRAWN, DO NOT SEND (contradicted the canon-decides ruling Lane 2 already followed)

Operator rulings. Proceed and take your first green checkpoint.
1. **Composition owner: harness/stages.py**, as you recommended. It is the one owner.
   - Port from salvage/704d1bdf the compose_plan kwargs (token_budget, stages, supplied_brief, supplied_plan, brief_tokens) and
     `plan_result["composition"] = composition_envelope(...)`, as a thin waist.py call site that delegates to stages.py.
   - Port semantics, not functions: drop the salvage's resolve_stages / compose_stages / plan_outcome / _narrow / stage_budget,
     unless one carries behavior stages.py lacks; then move that behavior into stages.py.
   - Retarget the salvage-only tests at stages.py and the call site:
     PlanLaneWiringTests (including "no budget = unchanged behavior"), DefaultAgreementTests,
     CompositionOwnershipTests (assert nothing outside stages.py defines resolve/compose), ComposedRunWalkTests,
     DecreasingAllowanceTests, SuppliedArtifactBypassTests.
   - For the default stage list, keep the stronger assertion and cite it.
   - Update the HV-4 canon row's ownership honestly: composition in stages.py, production call site in waist.py compose_plan
     plus the agent plan path, stage resolution in config.py. Contract required_files: [harness/stages.py, harness/waist.py, harness/config.py].
2. **agent.py: yes, in HV-4, but only the plan-path wiring.** That is the salvage's +9: pass `budget_from_settings(settings, label="edit")`
   and hourglass_stages into compose_plan. Execution-side agent.py / apply.py / consent.py work stays HV-5.
3. **The status-row identity fix ships first**, as its own small PR off origin/main, before #118.
   - Take jev_completion.py's `_row_id_cell`, the exact-ID bonus, word-boundary merged/PR matching, and the six StatusRowIdentityTests.
   - Close the residual: never break a candidate-row tie on document order. Report "ambiguous STATUS row" and refuse
     can_mark_complete (fail closed). Add a regression test with the real HV-4 spec-row tie.
   - It lets any phase borrow another row's merge evidence, so ask Lane 3 to verify it first.
   - Post a one-line note on #116 and #120 that Lane 2 now owns harness/jev_completion.py (status-row matching and the HV-4..6 contracts).
Corrections (my errors; the mission file on #119 is now fixed):
- "113" was four modules: your 49 plus test_jev_completion and test_hourglass_token_budget.
- Cite 7d77907, which is 459bd87 rebased.
- The mission file lives only on mission/lane2-hourglass. Delete it there at the very end, then merge #119. It never goes in #118.
- jev_completion.py is yours.
Order:
1. identity PR, then Lane 3 verification, then merge (FIFO with Lane 1's #121/#117);
2. #118 per rulings 1-2, then verification, then merge;
3. HV-5, then HV-6 (spend approved on #119).
Commit and push at every green checkpoint. In each PR body, list the salvage files you did not take and their owners:
audits/self/* (Lane 3); README.md, handoff_scope_waivers.json and scripts/validate_handoff_scope.py (Lane 1).

## Lane 3: steering #1 (2026-09-28; answers "where to comment" and "live jev-phase spend")

Answers to both questions, plus updated state. Proceed.
Q1: gate v2 is PR #121. Lane 1 opened and MERGED it (17:29Z, head 806bd2d), and merged #117 (17:31Z), before any Lane 3 verification.
- Verify #121 after the merge, at 806bd2d. Its gate-v2 files match the salvage snapshot you examined.
- Re-run the gates at that head and post your "Lane 3 verification" comment on #121.
- Judge the rule on its merits: decisive lead -> proceed; near-tie -> escalate; destructive >= 0.5 -> escalate; missing or unkeyed -> fail closed;
  the gate can only add escalation reasons.
- If it FAILS, list the findings; Lane 1 owns the fix PR. Remove your detached worktree at b781203 (Harness-l3-gatev2) afterwards.
Q2: run jev-phase live. Jev (TypeSafe) calls are approved for all verification work, at about $0.000006 per phase; keep the total under $0.01 per PR.
- jev-phase never calls OpenRouter; its semantic judgment IS Jev.
- "No model spend" means no OpenRouter/LLM spend, which still holds for Job 2.
- Stop asking per call. For #121, run live JEV-P1 plus JEV-BAR as a regression check.
Queue after #121:
1. #122 (Lane 1, #108 handoff stamp + CI job), pre-merge.
2. #118 (Lane 2, head 9215084), pre-merge. Confirm:
   - the identity fix is included;
   - `jev-phase --phase HV-4` hard gates come from HV-4's own row;
   - stages.py is the single owner, called from waist.py compose_plan;
   - ties fail closed.
3. #117 post-merge: publish workflow on main, dry-run path only, never push a tag.
Then Job 2 item 1. Always verify at the PR's current head SHA and quote it.

## Lane 2: steering #2 (2026-09-28, answers its stop-note questions)

Operator status check. HV-4 is verified at 9215084:
- CI 11/11 green (the macOS jobs ran).
- stages.py is gone.
- The identity fix is live: HV-4 honestly reports pr_merged false, no other phase's verdict moved, and --all still shows 31 passing.
The canon-decides ruling (waist.py) stands. The mission file on #119 is corrected (775cbe2).
Your two calls:
1. macOS no longer blocks. Take #118 out of draft now.
   - Rebase onto current main first: #121 and #117 merged after your base. Re-run both suite halves and push.
   - Merge only after Lane 3's verification comment says PASS (or PASS-WITH-NITS with the nits fixed), one merge at a time.
2. Yes, start HV-5 now, on its own branch stacked on #118:
   `git switch -c feat/hv5-execution-handoffs origin/feat/hv4-waist-composition`.
   - Open no PR until #118 merges, then rebase.
   - HV-5 gives compose_stages its production caller and wires Lane 1's HV-1 integrations.
   - Live-dogfood spend is approved on #119.
Commit and push at every green checkpoint.

## Lane 1: status note (2026-09-28; no change to its plan)

Operator status note.
- #121 and #117 merged before any Lane 3 verification. Lane 3 is verifying #121 after the fact and will comment there; if it fails, you own the fix PR.
  From #122 on, do not merge until Lane 3's comment is on the PR.
- Delete origin/salvage/4e01c2ef-decision-gate-v2; its content is on main via #121.
- New small item for you as the workflows owner: the scheduled rankings-report workflow has failed on every run since 09-21.
  It calls `harness rankings ... --json`, and the CLI rejects the flag ("unrecognized arguments: --json").
  Fix the workflow invocation in a small PR after #122.
- Still owed from the redirect: HV-1 integrations, the canon-truth PR (AGENTS.md, lane table), the #116 DoD amendment, RSI, and hygiene (list only).
