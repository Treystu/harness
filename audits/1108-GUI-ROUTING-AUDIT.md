# #1108 AUDIT — GUI automatic model selection → google/gemini-3.8-flash

**Auditor:** the local RSI seat (this seat), first-person. **Date:** 2026-12-10 (HST).
**Pin audited:** Treystu/harness main @ `b1aacf53a62d61e820024295a5cde6e329be46cb`, read in the pristine worktree `~/workspace/harness-rsi-epoch1` (verified at that commit, clean). Cure-line differences checked against `~/workspace/harness-tinsel-eval` @ c31b9ee.
**Method:** full read of issue #1108 and #1107; code trace at the pin; zero-spend mechanical replication with a fake transport (no real provider calls, no paid calls, no code changes).
**Scope split, stated up front:** the CODE facts below are proven at the pin. Which path the owner's actual session took, what his laptop's settings contained, and what his GUI logs recorded are NOT provable from this sandbox — they are exactly the evidence FB-REQ 49 tasks Buffy to file. I do not claim them.

---

## 1. Selection path trace — every automatic route to google/gemini-3.8-flash

The model enters every candidate set from ONE composition decision in settings resolution, then three distinct automatic walkers can dispatch it.

### 1.0 The composition decision (why the model is in the pool at all)

- `harness/config.py:1315` — `use_free` defaults to **True**.
- `harness/config.py:1353-1357` — a "paid key" is detected when any OpenRouter key resolves (file or environment).
- `harness/config.py:1380-1389` — **when `use_free=True` AND a paid key is connected, the paid panel is appended to the free panel**: `default_panel = list(FREE_PANEL_POOL) + list(DEFAULT_PANEL_PAID)`. `DEFAULT_PANEL_PAID` (`config.py:440-448`, comment "ordered cheapest first") ends with `"google/gemini-3.8-flash"`. `panel_pool` defaults to `panel` (config.py:1391-1392).
- `harness/config.py:1389` — with `use_free=False`, the panel is `DEFAULT_PANEL_PAID` alone; gemini is again its last member.
- `harness/config.py:1503` — `allow_escalation` defaults to `bool(paid_key)`: escalation is armed by default whenever a paid key is connected.
- Measured (replication Part A, §5): a default settings resolution with only a key file present yields `panel_pool` of 12 models with **gemini at index 11** (use_free=True) and at **index 6 of 7** (use_free=False). The apply pool and specialist pool do NOT contain the model in either mode; the escalation pools do NOT contain it either (`ESCALATION_POOL_PAID`, config.py:491-497: glm-5.3-flash, deepseek-v4-pro, qwen3.8-max, gpt-4.1, gpt-5.6-sol).

So: **in any default GUI session with an OpenRouter key connected — free mode or paid mode — gemini-3.8-flash sits in the panel pool.** No user action, preset, or approval puts it there; the shipped defaults do.

### 1.1 Path P1 — the panel (verify lane)

- GUI entry: `POST /api/runs` verify task → `harness/server.py:469 run_verify_task` → `harness/service.py:224 run_verify` → `harness/service.py:331 panel_judge(...)` with `panel=resolved.panel` (the settings panel pool), `max_panelists` default **3** (config.py:1429).
- `harness/panel.py:160 panel_judge`: the pool is first reordered by `ordered_pool` (capability.py:814) — capability/reliability ordering over live-catalog profiles, with ledger demotion; on any data failure it degrades to the configured order (proven in replication: with prior-less profiles the configured order is kept verbatim).
- Dispatch (panel.py:494-545): the first `target` candidates are fanned out concurrently; **every failure — HTTP error, 429 exhaustion, unusable/reasoning-only output, paid-BYOK route — rotates the next pool member in** until `target` seats fill or the pool is exhausted. There is no price, tier, or multiplier test anywhere in this walk.
- **Replication (§5) proves the endpoint of this walk: with the 11 cheaper members failing, rotation reaches gemini, dispatches it (as `google/gemini-3.8-flash:floor` — `floor_model`, routing_table.py, applied by the chat lane), seats it as the panel's only successful vote, and bills it.**

### 1.2 Path P2 — the hourglass answer ladder (GUI chat, non-simple requests)

- GUI entry: `POST /api/chat` → `harness/server.py:539 run_chat_task` → `AutonomousAgent.run_prompt` → conversation lane → hourglass answer loop for requests the simple lane declines.
- `harness/hourglass_lifecycle.py:315-327`: the ladder is built as **panel_pool + judge + convergence_model + escalation_pool**, deduplicated, in that order; then reordered by the availability ledger (`availability.order(...)`, prefer_free from settings) and the rate circuit.
- The loop (hourglass_lifecycle.py:~410-465) walks the ladder calling `chat_routed` per model, with only a **per-call** `gov.preflight` before each attempt (hourglass_lifecycle.py:421). Measured ladder composition (replication Part C): 17 models, **gemini at index 11** in a default session.
- I traced this path in code but did not execute a full hourglass run (it needs the agent/Jev scaffolding); the composition and the per-call-only fence are code-proven, the walk mechanics are the same rotation pattern as P1. Buffy's logs or a full agent run would settle whether the owner's session used it.

### 1.3 Path P3 — the chat ladder (GUI chat, simple/conversation answers)

- `harness/chat.py:1296 chat_ladder(settings)`: head (tier1/judge/first panel member) followed by **every panel_pool member in order**, plus the escalation pool when `allow_escalation` (default-on with a paid key, §1.0).
- Consumed by `harness/conversation_lifecycle.py:288` and `harness/simple_answer_lifecycle.py:332`: a GUI chat answer advances down this ladder on failure (`chat_ladder_advance`, conversation_lifecycle.py:381). Gemini is a rung in a default session for the same composition reason as P1.

### 1.4 Path P4 — judge fallback inside the panel

- `harness/panel.py:619-622, ~655`: when the judge seat fails (reasoning-only, truncated, unparseable, HTTP error), the judge rotates to fallback candidates drawn from the panel pool (`_judge_fallback_candidates(panel_pool, ...)`). A pool member — including gemini — can therefore be dispatched a second time in the judge seat of the same run. (The preflight reserve for this rotation is free-only by policy, panel.py:41-47; the runtime rotation is not restricted to free members in the code I read — the reserve is an accounting bound, not a dispatch fence.)

### 1.5 Paths that do NOT reach the model (checked, excluded)

- **Apply lane**: apply pools (free, paid, combined) contain no gemini (§1.0).
- **Specialist/convergence lane**: specialist pools contain no gemini; the convergence model defaults to the judge (gemma-free / glm-5.3-flash).
- **Escalation ladders**: neither `ESCALATION_POOL_FREE` nor `ESCALATION_POOL_PAID` contains gemini; the frontier rung is `DEFAULT_FRONTIER_PAID = qwen/qwen3.8-max-0902` (config.py:454-456, bound via `sliding_scale.resolve_frontier_model`, waist.py:845).
- **Tier routing** (`routing_table.get_tier_route`, task classes specialist/judge/plan → TIER_2, whose shortlist contains gemini at routing_table.py:55 and in the snapshot): its only consumer is `jev_policy.evaluate_economics_route` (jev_policy.py:2875), which is **advisory by its own docstring and has no caller in any dispatch path** (grep-verified). It cannot dispatch anything today; it is a latent path, not a live one.
- **Router / dynamic allocation** (`router.py:143 rank_models_dynamically`, used by `session.py`): not on the GUI chat/verify path; its price spec matters for budget sizing, see §3.

---

## 2. Fence + receipt audit (per path, at the pin)

**(a) Price/multiplier/budget check before dispatch?**
- P1 panel: ONE check exists — `governor.preflight(prompt, calls)` (panel.py:~340) prices the **whole pool's worst case** (every member, every retry slot, judge + fallback reserves) against the governor ceiling and refuses the RUN if the aggregate exceeds it. It is model-blind: no per-model price, multiplier, or tier test. Measured (§5): at live-catalog-class prices the combined pool's worst case for a short prompt is **$0.131372 — above the default `max_cost` of $0.05** (config.py:211), so at factory defaults this panel refuses outright; under any raised ceiling that lets the panel run at all, the same check passes gemini's seat without distinguishing it from a $0 seat. The per-rung escalation caps (`ESCALATION_RUNG_CAPS`) are documented in config as advisory; `TIER_MAX_PRICE` (routing_table.py) is **defined and never applied anywhere** (grep-verified: no caller passes `max_price` into dispatch).
- P2 hourglass: per-call preflight only — a single call's estimate vs the remaining ceiling. A single gemini call at live prices (≤ ~$0.034 at an 8192-token output allocation) passes under the default $0.05 ceiling that blocks the whole panel. No multiplier test.
- P3 chat ladder: the conversation/simple lanes preflight per attempt through the same governor; no multiplier test found in either lifecycle.
- P4: no additional check; the judge fallback inherits P1's aggregate preflight (whose reserve for fallbacks is free-only, §1.4 — an accounting bound the runtime rotation does not enforce as a fence).

**(b) Approval required or verified for above-baseline selection?** **No — on every path.** There is no approval concept in the dispatch code at the pin: no multiplier is ever computed at dispatch, no approval record is consulted, and the owner's tier fence (>1x needs oversight approval + recorded justification; >5x forbidden without his override) exists nowhere in `harness/` outside the unrelated MCP decision tool (`lucas_gate.py`, a judgment tool, not a dispatch gate). `allow_escalation` — the closest switch — defaults ON with a paid key and governs only the escalation pool, which does not contain this model.

**(c) Ledger row with model + multiplier + receipt id + approver?**
- P1: the panel books itself into the governor (`governor.record_actual`, panel.py:142 and the vote loop) and writes a `model_result` ledger row per seat. **Replicated row for gemini (§5), complete key set:** `seq, ts, event, task_id, prev_hash, event_note, model, task_type, json_expected, json_ok, status, cost, retries, hash` — model and cost are present; **multiplier: absent; receipt id: absent** (the row's own chain `hash` exists but is not a receipt reference and names no approval); **approver: absent**.
- P2: the hourglass books into the governor (`record_actual`, hourglass_lifecycle.py:465) but writes **no `model_result` ledger row for its attempts** — its only ledger append in the loop is `brief_built` on the request ledger (hourglass_lifecycle.py:198). On this path the model choice leaves no per-call ledger record at all.
- P3: the conversation/simple lanes book into the governor (conversation_lifecycle.py:360, simple_answer_lifecycle.py:180); same row-shape limitation as P1 where rows are written.
- Background from #1086, verified first-hand here: the panel, hourglass, and conversation lanes are **self-booking lanes** (they preflight and `record_actual` themselves). The un-owned surface #1086 named — direct `chat()`/`chat_routed()` library callers — is not a GUI path. **Cure-line difference (c31b9ee): none for this defect.** The dogfood cure line carries the identical `DEFAULT_PANEL_PAID` (config.py:860 there), the identical routing-table T2 list, the identical dynamic-allocation spec, and no receipt fields in panel.py; the #1086 metering cure lives on PR #1098's separate branch and, by its own design, meters direct callers — it does not add a tier fence or receipt fields to any lane.

**Verdict for §2:** on every automatic path, an above-baseline model can be dispatched with (i) no per-model price/multiplier fence, (ii) no approval check of any kind, and (iii) no ledger receipt naming a multiplier or an approver. The only spend control is an aggregate dollar ceiling that cannot tell a $0 seat from a 16.7x seat.

---

## 3. Price table contradiction — full census for google/gemini-3.8-flash

| # | Source | Prompt / completion (per 1M) | Multiplier vs the 1x default (deepseek-v4.1-flash, same source) | Freshness | Consulted at runtime by |
|---|---|---|---|---|---|
| 1 | `packs/tiers.snapshot.json` price_table | **$0.75 / $3.75** | **16.7x / 7.5x** (verified arithmetically: 7.5e-07/4.5e-08, 3.75e-06/5.0e-07) | captured **2026-11-03**, max_age 14d → **37.6 days old** at audit (freshness check returns `ok:false` with the stale warning — measured, §5) | Ledger cost reports (`SNAPSHOT_PRICE_TABLE`, server `/api/economics`, cost_report by_lane) and `classify_model_tier` telemetry. **Not dispatch.** |
| 2 | `harness/dynamic_allocation.py:60` KNOWN_MODEL_SPECS | **$0.15 / $0.60** | **1.07x / 2.14x** (0.15/0.14, 0.60/0.28 — the issue's figures) | hardcoded; no date | Token-budget sizing (`token_budget.py:354 dynamic_run_token_budget`) and sliding-scale tier-ceiling math (`sliding_scale.py:360`). **Not dispatch pricing** — but it sizes budgets as if the model cost ~5.5x/6.9x less than the live catalog. |
| 3 | Live OpenRouter catalog (the governor's `fetch_pricing` source) | **$0.825 / $4.125** (committed catalog capture 2026-12-08, cure-line `packs/openrouter_catalog.snapshot.json` — the closest dated catalog read to the incident) | **16.4x / 8.6x** vs the same capture's v4.1-flash ($0.0503/$0.48) | live at call time | **The only price source dispatch actually consults**: panel preflight, hourglass per-call preflight, governor booking estimates. |
| 4 | `routing_table.TIER_MAX_PRICE` T2 caps | $1.50 / $5.00 ceiling | — | static | **Nothing.** Defined, never applied (§2a). The model's live price sits under these caps, so even if applied they would not refuse it. |
| 5 | `routing_table` T2 shortlist (snapshot + bootstrap fallback, routing_table.py:55) | tier membership only | classifies the model T2 (`classify_model_tier` → T2, measured §5) | snapshot 37.6d stale; bootstrap identical for this model | Advisory economics route only (§1.5); tier labels in reports. The wheel build excludes `packs/` (#1108, via #1064), so packaged installs run the bootstrap table — which carries the same T2 membership. |

**The contradiction, precisely:** the two committed tables disagree by ~15.6x on the prompt price ($0.75 vs $0.15) and 6.25x on completion ($3.75 vs $0.60). The live catalog (row 3) sides with the snapshot's class, not the dynamic table's: **the dynamic_allocation spec understates this model's real price by ~5.5x (prompt) / ~6.9x (completion)**. Under the owner's fence the two tables give opposite verdicts — snapshot: above the 5x hard line (forbidden without override); dynamic: above 1x only (approval class). And the freshness machinery cannot catch any of it: `check_tier_snapshot_freshness` is called only by read-only report surfaces (cli.py:1267/1278, mcp.py:1707, server.py:2621 `/api/economics`, site_export.py:495) — **nothing in a dispatch path ever reads it, and `load_tier_snapshot` does not check age at all.**

---

## 4. What the code proves vs what only the GUI logs can settle

**Proven at the pin (this audit):** the model is in the default panel pool of any key-connected GUI session; three automatic walkers (panel rotation, hourglass ladder, chat ladder) plus the panel's judge fallback can dispatch it; rotation demonstrably reaches it when cheaper members fail; no per-model fence, approval check, or receipt field exists on any of those paths; the ledger row a panel seat writes carries model+cost only; the two committed price tables contradict each other and the dynamic one understates the live price ~5.5–6.9x; the snapshot is 37.6 days old against a 14-day limit and nothing enforces freshness at dispatch.

**NOT provable from here (Buffy's FB-REQ 49 evidence):** which walker the owner's session actually used; his laptop's settings (in particular whether `max_cost` was raised above the $0.05 default — §5 shows the full panel cannot pass preflight at the default, so either his ceiling was raised, his pool was smaller, or his session took P2/P3, whose per-call preflight passes at the default); the candidate set and rate his session recorded; and whether any ledger row was written for it. The RCA's comparison figures (#1107: a Gemini panel call averaging $0.004885) are consistent with P1 but do not prove it.

---

## 5. Replication (zero spend — fake transport only, pin b1aacf53)

Script: `/tmp/repl1108.py` (run in the pristine worktree; a model-aware fake transport fails every panel vote except gemini's and answers judge synthesis; the TypeSafe/Jev route is never touched; no network).

**Part A — settings composition** (temp config dir containing only a dummy key file; `HARNESS_CONFIG_DIR` set before interpreter start — `tests/__init__` re-pins it, so settings were resolved before any test import):
- Default: `use_free=True`, `allow_escalation=True`, `max_cost=0.05`, `task_max_cost=0.10`, `max_panelists=3`, judge `google/gemma-4-31b-it:free`, **panel_pool = 12 models, gemini index 11**; `use_free=False` → panel_pool = `DEFAULT_PANEL_PAID`, gemini index 6. Apply pool: no gemini. Escalation pool (combined): no gemini.

**Part C — hourglass ladder composition** (the exact construction at hourglass_lifecycle.py:321-327 applied to Part A's settings): 17 models, **gemini index 11**.

**Part D — price census** (pin APIs): snapshot entry `{prompt 7.5e-07, completion 3.75e-06, tier T2}`; freshness `{ok: false, age_days: 37.568, max_age_days: 14}`; `classify_model_tier → T2`; dynamic spec `{0.15, 0.60}`; multipliers snapshot **16.67x/7.5x**, dynamic **1.07x/2.14x** — both exactly as #1108 states.

**Part B — panel dispatch** (`panel_judge` over Part A's real 12-model pool, judge = settings judge, `max_panelists=3`, governor ceiling $1.00, temp ledger):
- Dispatch order observed: the 5 free members, then deepseek-v4-flash, deepseek-v4.1-flash, ling-3.0-flash, gpt-4o-mini, gpt-5-mini, gpt-5.6-luna (all `:floor` variants, all failed by the fake), then **`google/gemini-3.8-flash:floor` — succeeded**.
- Result: `panel_results = [google/gemini-3.8-flash]` (the panel's only seat), 11 panel failures, governor spent **$0.004885** (the fake's gemini cost, set to the RCA's recorded average panel-call figure), judge synthesis completed on the free judge.
- The gemini `model_result` ledger row (verbatim keys): `cost, event, event_note, hash, json_expected, json_ok, model, prev_hash, retries, seq, status, task_id, task_type, ts` — **no multiplier, no receipt id, no approver** (asserted in the run: all three checks `false`).
- No approval hook fired or exists to fire: the run's only gate was the aggregate preflight.

**Part B′ — the same run at the DEFAULT ceiling** (`max_cost=0.05`, script variant `/tmp/repl1108_default.py`): preflight refuses before any dispatch — `HarnessError: worst-case estimate $0.131372 exceeds remaining ceiling $0.050000 … Refusing.` (spend.py:798). So the aggregate ceiling is a real fence against the whole panel at defaults, and simultaneously proof that the owner's panel — if P1 is his path — did not run at factory defaults.

**Replication limits:** P2/P3 were composed and code-traced, not executed end-to-end (agent scaffolding); P4's rotation was read, not separately driven. What would settle them: Buffy's GUI-log evidence for the session, or a full agent run under the same fake-transport discipline.

---

## 6. Cure shape — mapped to #1108's resolution shape (proposal only; NOT built, NOT gated here)

**(a) One price table of record, freshness-enforced.** Smallest form: make the **live catalog via `fetch_pricing`** the sole dispatch-price authority (it already is, de facto), strip the price fields' authority from `KNOWN_MODEL_SPECS` (keep context windows; resolve prices through the governor's pricing at the two consumers — `token_budget`, `sliding_scale`), and make `load_tier_snapshot` consumers that present prices (economics/report surfaces) hard-fail or visibly refuse on a stale snapshot instead of silently serving it; the snapshot itself becomes a report cache, refreshed by the existing CLI path. Files: `dynamic_allocation.py`, `token_budget.py`, `sliding_scale.py`, `routing_table.py` + tests. **Est. 120–200 LoC.**

**(b) Selection writes model + multiplier + receipt id + approver into the ledger row.** Smallest form: one helper that computes the multiplier (model price ÷ 1x-baseline price, from the table of record) and stamps `multiplier`, `receipt_id` (the row's own chain hash, back-referenced), and `approver` (`"automatic:<lane>"` when no human approval exists — the honest value) at the existing append sites: panel vote/judge rows, hourglass attempts (which need a row at all), conversation/simple ladder attempts. Files: `panel.py`, `hourglass_lifecycle.py`, `conversation_lifecycle.py`, `simple_answer_lifecycle.py`, `ledger.py` (schema tolerance) + tests. **Est. 80–130 LoC.**

**(c) Automatic dispatch above baseline with no verified approval refuses pre-spend.** Smallest form: a per-call multiplier check inside `SpendGovernor.preflight` — the one owner every lane already passes through — refusing when the model's multiplier exceeds the session's approved tier and no approval record (a ledger `approval` row or a settings allowlist entry carrying receipt id + approver + expiry) covers that model at that rate; fail closed on unknown/stale prices per Dot's second opinion on #1108. The owner's fence supplies the thresholds: >1x needs the approval record; >5x refuses unless the record is the owner's own override. Files: `spend.py`, `config.py` (approval surface), the four lanes' preflight call sites if signature changes + tests. **Est. 100–160 LoC.**

**(d) Owner-only higher tier tested separately.** Smallest form: an explicit `owner_tier` settings flag (default off) that alone unlocks >5x candidates in pool composition, plus a separate hermetic battery (fake-transport, this audit's Part B pattern) proving the flag's on/off behavior before any live use. Files: `config.py`, `panel.py`/composition sites + a new test module. **Est. 60–100 LoC.**

**Total cure estimate: ~360–590 LoC including tests.** Each of (a)–(d) gates separately before any build; this audit authorizes none of them.

---

## 7. Claim set (for the flush receipt filed beside this record)

1. Default GUI-session settings (key connected) place gemini-3.8-flash in the panel pool in both use_free modes — measured, §5 Part A.
2. Panel rotation reaches and seats the model when cheaper members fail, with no approval check — replicated, §5 Part B.
3. The panel's gemini ledger row carries model+cost and no multiplier/receipt/approver — replicated, §5 Part B.
4. At the default $0.05 ceiling the combined panel's preflight refuses the whole run ($0.131372 worst case) — replicated, §5 Part B′.
5. Hourglass and chat-ladder compositions include the model as a rung (indices measured); their fences are per-call preflight only — code-traced, §1.2/§1.3.
6. No per-model multiplier/tier fence or approval verification exists in any dispatch path at the pin; TIER_MAX_PRICE is never applied — grep + read verified, §2.
7. The two committed price tables contradict (16.7x/7.5x vs 1.07x/2.14x, both arithmetically verified) and the live catalog ($0.825/$4.125, 2026-12-08 capture) sides with the snapshot's class — §3.
8. The tiers snapshot is 37.6 days old vs a 14-day limit; freshness is checked only by read-only report surfaces, never at dispatch — measured + grep verified, §3.
9. The dogfood cure line (c31b9ee) differs in none of these respects — checked, §2c.
10. NOT CLAIMED: the owner's actual session path, settings, or log record — Buffy's FB-REQ 49 evidence, outstanding at filing.
