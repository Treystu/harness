# HARNESS RUN TELEMETRY — COMM-2026-12-09-02, LEG 3 (local Harness audit attempt)

This document is the efficiency audit of the leg-3 run itself: every Harness act the operator invoked, what it cost, how long it took, and what it produced. It is self-contained; the narrative report is AUDIT-LEG3-HARNESS.md.

## 1. Run identity and configuration

- Harness: sovereign-harness 0.5.1, Treystu/harness @ **b1aacf53** (pristine worktree `~/workspace/harness-rsi-epoch1`), invoked from source (`harness.cli:main`; no console script installed). A second local checkout (upstream Sovereign-Communication/harness @ ffeb4d2) exists in the workspace and has **no Meta lane at all** — installation identity matters; only the Treystu fork carries the connectors' documented lanes.
- Run home: `~/workspace/oversight/audits/kalshi-full-audit-2026-12-09/leg3-run/` (brief, dossier, prompts, events JSONL per attempt, result JSONs, fresh config dir with its ledger + lifecycle checkpoint).
- Backends attempted, in order: Meta Model API (Muse preset, via `run-with-lane-keys` bridge) → Fireworks AI (via `run-with-fireworks-key` bridge; Jev key resolved from the local key file). Jev evaluations (TypeSafe) ran throughout as the Harness's judge plumbing.
- Spend authorization (jev-1.14.0, run by the operator before exceeding the $0.01 default): **Lucas Gate ESCALATE/proceed 0.94 advances / 0.10 destructive, conf 0.20; product Jev ESCALATE/proceed 0.93 / 0.12, conf 0.24** — PASS (confidence-only pattern), hard ceiling $0.10 for the leg. Commission-level gates (run by main): Lucas 0.92/0.12 conf 0.30; Jev 0.89/0.12 conf 0.20.
- Committed price bases used by the Harness: Meta — Spark $1.25/$4.25, Wonder $4/$20 per 1M in/out (harness/meta.py). Fireworks pack (2026-10-08 snapshot) — DeepSeek V4.1 Flash $0.30/$1.20, GLM 5.3 $1.40/$4.40 per 1M in/out. Jev — $0.042 per 1M input (spend scope readout), metered against a separate $5 monthly credit.

## 2. Act-by-act record (2026-12-10, UTC)

| # | Time (wall) | Act | Backend / model | Latency | Tokens (in/out, where exposed) | Cost | Outcome |
|---|---|---|---|---|---|---|---|
| 1 | ~01:31Z | `harness doctor` (upstream checkout) | — | 23.9 s | — | $0 | Preflight: Jev key configured; OpenRouter/DNS degraded; no Meta lane in that checkout |
| 2 | ~01:36Z | `ask` smoke ("READY") | Meta preset — refused | 15.9 s | — | $0 | **Refused pre-send**: `HARNESS_META_BUDGET_USD` = $0.000000. Preflight estimates for one trivial ask: Spark $0.073572, Wonder $0.126344 |
| 3 | ~01:37Z | `ask` smoke, budget env raised to $0.10 | Meta / muse-spark-1.3 | 12.1 s | unknown | $0 booked; liability unknown | Request dispatched; **response lost (URLError)** — egress proxy returns 403 on CONNECT to api.meta.ai (verified by direct probe). Wonder refused at preflight (estimate > budget) |
| 4 | ~01:38Z | Fireworks models read (bridge check) | Fireworks API | 2.4 s | — | $0 | HTTP 200 — Fireworks lane viable |
| 5 | ~01:39Z | Jev classifications for acts 2–3 | Jev (TypeSafe) | — | 19,780 / 226 (4 calls) | $0.000831 (Jev credit scope) | Booked, main ledger |
| 6 | ~01:40Z | `ask` smoke ("READY"), shared config dir | Fireworks / glm-5p3 | 8.6 s | not exposed in result (≈20k in implied by cost at GLM rates; context: 126 facts, **287 turns** of shared chat history) | **$0.031642** (result JSON) | OK — one-word answer at judge-model rates over the full shared history |
| 7 | ~01:41Z | `plan --execute` run 1 (audit goal, Fireworks pools configured) | OpenRouter ladder (engine default) | 18.5 s | — | $0 | Decomposition 401 ("No cookie auth credentials found") → heuristic fallback → 3 file-fix nodes, 0 completed, all rounds 401 |
| 8 | ~01:42Z | `plan --execute` run 2 (+ `--model` pinned to Fireworks DeepSeek, `HARNESS_USE_FREE=false`) | OpenRouter ladder for decomposition | 17.3 s | — | $0 | Decomposition 401 again → heuristic fallback; nodes requested the Fireworks model but failed at a pre-dispatch gate, empty rounds, 0 completed |
| 9 | ~01:43Z | `ask` with full brief + dossier (21,572 chars) | — | 3.5 s | — | $0 | **Refused by lifecycle validation**: original request > 20,000 chars (lifecycle_types.py:234) |
| 10 | ~01:42Z | `ask` smoke ("READY"), **fresh config dir** | Fireworks / deepseek-v4p1-flash | 5.6 s | not exposed (context: 0 facts, 0 turns) | **$0.000196** (result JSON) | OK — the clean configuration; ~160x cheaper than act 6 |
| 11 | ~01:44Z | Audit ask A (brief + dossier §§1–2, 8,246 chars) | Fireworks / glm-5p3 (intent classified **"edit"**) | 92.3 s | not exposed (≈11k out implied by governor cost at GLM rates) | **$0.050531 governor-reported actual; $0 booked** | **Aborted at the $0.05 session ceiling; generation discarded** (checkpoint candidate empty). Jev rows for this window: $0.0000462 (2 calls, 1,100/127) booked in the fresh-config ledger |
| 12 | ~01:51Z | Audit ask B1 (brief + dossier §§1–5, 14,684 chars) | Fireworks / glm-5p3 (intent **"edit"** again) | 95.2 s | not exposed | **$0.050637 governor-reported actual; $0 booked anywhere found** | **Aborted identically; generation discarded.** Operator stopped the leg here |

Total Harness invocation wall time: ≈271 s (~4.5 min) across all attempts, of which 187.5 s was the two discarded generations. Operator setup + evidence assembly: ~25 min (not Harness time).

## 3. Cost accounting — three tiers, kept separate on purpose

- **Booked / result-reported provider spend (Fireworks): $0.031838** (act 6 $0.031642 + act 10 $0.000196).
- **Governor-reported actuals, booked nowhere: $0.101168** (acts 11–12). The governor computed these from real usage responses, then aborted and left no ledger row; act 12 left no rows in either ledger at all.
- **Real-spend estimate for the leg (Fireworks): $0.133006.**
- **Jev (separate TypeSafe credit scope): $0.000877 booked** across both ledgers (6 calls; 20,880 in / 353 out where exposed). Monthly credit $5; not the binding constraint.
- **Meta: $0 booked; one dispatched call (act 3) has an unknown provider-side liability** — the response was lost and the Harness meters nothing. Named, not estimated into the totals.
- **Against the gated ceiling: $0.133006 estimated vs $0.10 authorized — an overrun of ≈$0.033.** Cause, stated plainly: the Harness's session governor is per-process ($0.05) and does not carry spend across processes, so each ask could burn a full $0.05 before aborting; the operator, after the first abort, launched one more substantive ask expecting the conversational route that act 10 had demonstrated, and it repeated act 11's routing exactly. No spend occurred after act 12.
- A ledger-only audit of this leg would have reported $0.0319 — understating real spend by ~76%. The Harness's books do not currently capture aborted-run usage.

## 4. Where the Harness was efficient

- The clean conversational configuration (act 10) is genuinely cheap and fast: fresh context, apply-pool model, $0.000196 and 5.6 s end-to-end including Jev classification. The machinery's floor is good; its defaults are the problem.
- Jev plumbing is economical throughout: 6 classification/judgment calls for $0.000877 total.
- Fail-closed behaviour worked as designed in three places: the $0 Meta budget refused pre-send (no silent spend), the lifecycle validator refused the oversized request before any call, and the session governor stopped runaway generations at its ceiling. The failures are of routing, persistence, and accounting — not of the safety reflexes.

## 5. Defects and gaps exposed (evidence in the run home)

- **D1 — $0.00 default provider budget, silently.** The Meta lane ships disarmed; only a preflight refusal reveals it. Doctor does not flag it.
- **D2 — Provider-ladder binding incomplete.** Plan decomposition/routing ignore configured Fireworks pools and default to OpenRouter ids; with a dead OpenRouter credential the whole plan lane is inert, and the heuristic fallback silently reframes analysis goals as file-repair tasks.
- **D3 — Document ceiling in the conversational lifecycle.** Original request ≤20,000 chars, follow-ups ≤4,000 (lifecycle_types.py) — below the size of any real audit brief + evidence.
- **D4 — Intent misrouting + abort discards output.** Audit-class prompts classify as "edit," execute on the judge model at ~4–15x the apply model's rates, and on ceiling-abort the completed generation is discarded (checkpoint candidate empty, `provider_calls: {}`). This defect alone cost $0.101168 and both audit artifacts.
- **D5 — Aborted usage is unbooked; ledgers fragment across config dirs.** Two ledger homes were written by different subsystems in one leg; act 12 wrote nothing anywhere. `harness spend`'s session scope ($0.05 ceiling) is per-process and invisible across runs.
- **D6 — Shared-context cost blow-up.** The default config's 287-turn chat history is hauled into trivial asks (act 6 vs act 10: 160x). There is no per-request context hygiene by default.
- **D7 — Preflight estimate inflation (Meta lane).** A one-word ask preflights at $0.0736 on Spark — a worst-case envelope ~40x the comparable Fireworks actual — which makes budget gates refuse feasible work on that lane.
- NOT VERIFIED: whether a per-run env lever exists to raise the ask lifecycle's $0.05 session ceiling (none was found in the time available); the exact token split of acts 6, 11, 12 (the Harness did not expose usage for them); the mechanism by which act 10's provider rows landed in the main ledger while act 11's Jev rows landed in the fresh-config ledger.

## 6. Publication

Published with AUDIT-LEG3-HARNESS.md to Treystu/harness, branch `evidence/kalshi-full-audit-2026-12-09`, under `audits/`, with FILE_HASHES manifest entries, blob-SHA verified and read back by the operator in the same pass; the branch tip and verification counts are reported to main with this leg's return. Local originals: `~/workspace/oversight/audits/kalshi-full-audit-2026-12-09/` (this file + AUDIT-LEG3-HARNESS.md); full run artifacts in `leg3-run/` (kept local: prompts, events, result JSONs, ledgers — they contain no credentials; the bridges' surrogates never touch disk).
