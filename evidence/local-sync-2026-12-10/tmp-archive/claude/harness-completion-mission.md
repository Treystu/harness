# Harness Completion Mission — All Remaining Work (2026-09-26)

**Goal:** Implement all remaining work in priority order (PLAT → HV-2 → HV-3 → HV-4 → HV-5 → HV-6 + residuals) until Exit rows are reached. Each slice lands as a merged PR before the next starts. Stop at Exit rows (operator ruling required).

**Canon:** docs/jev-roadmap.md (single source of truth). Update STATUS rows as you go. Worktrees: one per slice, off origin/main.

---

## Slice 1: PLAT-* Platform Unification (5 items)

**Spec:** docs/jev-roadmap.md "Platform unification (`PLAT-*`)" section (added 2026-09-26).

**Evidence:** 2026-09-26 scout verified 6 claims. cmd.exe rejects forward-slash paths; shlex mangles backslashes; case-sensitive paths; UTF-8 mode off in 3.9; CRLF-safe ledger; port reuse on Windows.

**Items (in order):**
1. **PLAT-cmd-data** — Extract gates from docs into data (argv list, sys.executable). Single run_gate(). Verify + stage-gate both work on all OSes.
2. **PLAT-osal-module** — New harness/osal.py. Owns subprocess, text I/O (UTF-8, newline=''), atomic writes, path comparison, key-file perms, UI. Lint rule blocks OS contact elsewhere.
3. **PLAT-ci-matrix** — .github/workflows/ci.yml: os matrix [ubuntu, windows, macos]. Test + installed-package on all. Audit/ruff on ubuntu only.
4. **PLAT-parity-tests** — tests/test_plat_parity_*.py. Ledger, Jev report, site export, path display. Same hashes on all OSes. .gitattributes eol=lf.
5. **PLAT-docs** — README (platform table), security.md (keyfile/paths), mcp.md (Scripts/bin), CONTRIBUTING.md (line endings).

**Worktree:** Harness-plat-unify at feat/plat-unify already created, PR #104 open with spec. Resume from there OR create fresh if needed.

**Gates:**
- All documented gates (from CLAUDE.md) run successfully on ubuntu + windows + macos (hermetic test).
- CI matrix green on all three OSes.
- Parity test expected values identical across platforms.
- Lint enforces osal.py for all OS contact.
- Test coverage D12 refreshed if new lines added.

**Accept when:** All gates pass + local audit BAR MET + STATUS PLAT-* marked complete.

**Then:** Open PR. Wait for CI green. Operator merges. Post-merge main CI green. Move to slice 2.

---

## Slice 2: HV-2 — Context Condensation + Brief Schema v2

**Spec:** docs/jev-roadmap.md "Hourglass vision realization (`HV-*`)" section, HV-2 row.

**Status:** Implemented + gated locally per hourglass-freebuff-prompts.md. Awaiting implementation PR.

**Depends on:** HV-1 remainder merged (PR #101 on main).

**Also closes:** MS-context.

**Work:**
- Verify brief schema v2 and token-budget owner are complete per spec.
- Run hermetic tests: brief schema, condensation parity, token-budget bounds.
- Write surface-layer (CLI/MCP/agent) calls if not already done.
- Audit coverage D12.

**Gates:**
- Brief schema tests all green.
- Token-budget owner contract tested.
- Condensation parity hermetic (py↔js or similar).
- Ledger shows HV-2 events (site=hourglass).

**Accept when:** All gates pass + local audit BAR MET + STATUS HV-2 marked complete.

**Then:** PR, CI, merge, move to slice 3.

---

## Slice 3: HV-3 — Token-Budget Ownership

**Spec:** docs/jev-roadmap.md HV-3 row.

**Depends on:** HV-2 merged.

**Work:**
- Verify TokenBudget contract + execution dispatch.
- Test bounds validation, preflight, over-ceiling refusal.
- Wire into orchestrator, plan, waist.
- Audit coverage.

**Gates:**
- TokenBudget contract tests all green.
- Execution dispatch bounds hermetic.
- Spend preflight + denial on over-ceiling.

**Accept when:** All gates + audit BAR MET + STATUS HV-3 marked complete.

**Then:** PR, CI, merge, move to slice 4.

---

## Slice 4: HV-4 — Sequential Composition / Planning

**Spec:** docs/jev-roadmap.md HV-4 row.

**Depends on:** HV-3 merged.

**Work:**
- Compose hourglass-stage-v1 dimensions + brief schema v2 + TokenBudget into planning waist.
- Implement stage sequencing (intake → waist → execution).
- Wire Jev availability per stage.
- Test plan composition, ceiling pre-flight, state persistence.

**Gates:**
- Hourglass-stage-v1 dimensions consumed + tests green.
- Planning waist composition hermetic (input → sealed plan).
- Ceiling + token-budget bounds enforced pre-execute.
- Live dogfood: `harness plan --goal X --decompose-llm --confirm` works on small test.

**Accept when:** All gates + audit BAR MET + STATUS HV-4 marked complete.

**Then:** PR, CI, merge, move to slice 5.

---

## Slice 5: HV-5 — Execution + Sovereignty Handoffs

**Spec:** docs/jev-roadmap.md HV-5 row.

**Depends on:** HV-4 merged.

**Work:**
- Implement execution dispatch from sealed plan.
- Sovereignty handoffs (state ownership, checkpoints, resume targets).
- Consent freshness/defer/escalation per execution phase.
- Audit coverage.

**Gates:**
- Execution dispatch from plan hermetic.
- Sovereignty handoffs tested (restart target enum validated + enforced).
- Consent freshness / defer / escalation lane-parity hermetic.
- Live dogfood: `harness plan --goal X --execute` completes or defers correctly.

**Accept when:** All gates + audit BAR MET + STATUS HV-5 marked complete.

**Then:** PR, CI, merge, move to slice 6.

---

## Slice 6: HV-6 — Surface Parity + Acceptance + Residuals

**Spec:** docs/jev-roadmap.md HV-6 row + residuals section.

**Depends on:** HV-5 merged.

**Work:**
- Implement surface parity: CLI + MCP + agent all call same composition/dispatch.
- DF-UI-2 dogfood face (plan-over-HTTP + live binding).
- JEV-P4 residuals: dogfood A/B pass-rate + cost delta recording; `freeze_jev_settings` persistence (config.py + CLI/MCP face).
- JEV-P6 stage C: waist-brief, noul-audit, freshness check in CI pipeline.
- Update docs: architecture.md, hourglass.md, system-one-integration.md.
- Audit coverage D12.

**Gates:**
- CLI + MCP + agent surface parity hermetic.
- DF-UI-2 dogfood face tests green.
- JEV-P4 A/B recorded + freeze persistence working.
- JEV-P6 stage C coverage tested (waist-brief call, noul-audit rejection, freshness scheduler).
- Live multi-surface dogfood: plan over CLI, MCP, agent; verify consensus.

**Accept when:** All gates + audit BAR MET + STATUS HV-6 marked complete.

**Then:** PR, CI, merge.

---

## Exit Rows (Stop Here)

After HV-6 merges, two rows remain:
- **Exit row 1:** Jev P4 checklist all true + HUL shipped → requires verification, not code.
- **Exit row 2:** HUL A–D shipped OR open-problem packs on HUL contract → requires operator ruling.

**Stop and report:** All code-driven work complete. Exit rows are decision gates; they do not move without operator approval.

---

## Rules (No Exceptions)

1. **One slice PR at a time.** Create worktree off origin/main, implement, run gates locally, open PR. Wait for CI + merge before next slice.
2. **Gates before merge:**
   - All named tests green ✓
   - Local audit BAR MET ✓
   - `harness jev-phase --phase <ID> --local-only` pass ✓
   - STATUS updated (mark slice complete in docs/jev-roadmap.md) ✓
   - CI green on PR tip ✓
3. **Post-merge:** Main CI runs again. Must be green before next slice starts.
4. **No parallel plans.** This is the only roadmap. No duplicate work in other branches.
5. **Coverage D12:** After each slice, run `python audits/self/audit.py`. If new lines touched, refresh baseline only after tests execute those lines. Never game the baseline.

---

## Resume / Interrupts

If a slice PR is open but not merged:
- Check CI status.
- If failed: fix + push. Re-run CI.
- If waiting for merge: operator merges. Wait for post-merge CI.
- If merged: move to next slice.

If a slice is half-done:
- Run local gates (`ruff check harness tests audits`, `compileall`, `unittest discover`, `audit.py`).
- Fix blockers.
- Commit + push.
- If PR open: update. If no PR: open one.

---

## Starting Now

1. Check worktree state: `git worktree list`. Harness-plat-unify should exist at feat/plat-unify (PR #104 open).
2. If PR #104 not merged yet: implement PLAT items, run gates, ensure CI green.
3. When PR #104 merges: create next worktree for HV-2.
4. Repeat for each slice until Exit rows.

**Canon:** docs/jev-roadmap.md. No other plan documents. Update STATUS as you go.

Return only the named result + final status. No preamble.
