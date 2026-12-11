# Canonicality Census — Treystu/harness

Census date: 2026-12-10 (HST). Census base: pristine main pin
`b1aacf53a62d61e820024295a5cde6e329be46cb` (worktree `~/workspace/harness-rsi-epoch1`,
HEAD verified). Cure-line divergences are noted per concept (cure line =
`~/workspace/harness-tinsel-eval`, branch `cure/stealth-jev-dogfood` @ c31b9ee plus
uncommitted OpenScale wiring). Commissioned by the owner's order of 2026-12-10
14:33 HST: "ensure that everything is canonical across the entire repo and that
nothing is legacy or duplicated or stale." Census + strike list only; cure
builds are gated separately. The sibling #1108 audit owns the GUI routing-path
deep-dive; this census covers the pricing/tier homes it touches at inventory
level and cross-references it.

## Counts

- Concepts censused: **17**
- CONTRADICTION findings: **6**
- STALE findings: **3**
- DEAD/LEGACY findings: **0 proven dead** (1 tests-only tooling class named, not struck)
- Guarded duplicates (in agreement today, drift risk): **3**
- Two-home GitHub scopes: **3** (each with a surviving home named)
- GATE-DECISION items: **2**
- Strikes prepared: **10** (S1–S10)

## Per-concept groups

### 1. Model pricing — CONTRADICTION (the #1108 core, generalized)

Homes found (pin):
- `harness/routing_table.py` `SNAPSHOT_PRICE_TABLE`, loaded from
  `packs/tiers.snapshot.json` `price_table` (captured 2026-11-03). Consulted at
  runtime by `harness/fireworks.py:86`, `harness/server.py:2593` (GUI
  economics), `harness/ledger_analytics.py` (savings math), `harness/site_export.py`.
- `harness/dynamic_allocation.py:49` `KNOWN_MODEL_SPECS` (hand-curated
  `ModelContextSpec` per model). Consulted for token budgets / spec resolution.
- `harness/spend.py:610` `SpendGovernor.fetch_pricing` — the runtime spend
  path. It consults NONE of the two tables above for OpenRouter models: it
  fetches the **live OpenRouter catalog**; Fireworks models price from
  `packs/fireworks.endpoints.json` via `endpoint_pricing.load_fireworks_endpoints`;
  Meta ids from `harness/meta.py` `META_OFFERS`; Groq/Cerebras ids from
  `harness/direct_compat.py` `GROQ_OFFERS`/`CEREBRAS_OFFERS`;
  `FREE_ROUTER_MODEL_IDS` (spend.py:36) hardcodes (0.0, 0.0).
- `docs/MODEL_SELECTION_HANDOFF_2026-09-13.md:98` — a doc home:
  gemini-3.8-flash at "0.750/3.750".

Verbatim comparison, USD per 1M tokens (in/out), models priced in BOTH tables:

| model | tiers.snapshot | dynamic_allocation | ratio |
|---|---|---|---|
| google/gemini-3.8-flash | 0.7500/3.7500 | 0.1500/0.6000 | **5.00x / 6.25x** |
| deepseek/deepseek-v4.1-flash | 0.0450/0.5000 | 0.1400/0.2800 | 0.32x / 1.79x |
| deepseek/deepseek-v4-flash | 0.0910/0.1820 | 0.1400/0.2800 | 0.65x / 0.65x |
| openai/gpt-4o-mini | 0.1500/0.6000 | 0.1500/0.6000 | 1.00x / 1.00x |
| openai/gpt-5.6-sol | 4.0000/20.0000 | 5.0000/20.0000 | 0.80x / 1.00x |
| openai/gpt-4.1 | 2.0000/8.0000 | 2.5000/10.0000 | 0.80x / 0.80x |
| z-ai/glm-5.3-flash | 0.1500/0.5000 | 0.2000/0.4000 | 0.75x / 1.25x |
| qwen/qwen3.8-max-0902 | 2.0000/6.0000 | 1.6000/6.4000 | 1.25x / 0.94x |
| deepseek/deepseek-v4-pro | 1.6000/3.2000 | 0.5500/2.1900 | 2.91x / 1.46x |
| inclusionai/ling-3.0-flash | 0.0210/0.0630 | 0.0700/0.0700 | 0.30x / 0.90x |

**9 of 10 shared models disagree; only gpt-4o-mini agrees.** The doc home
agrees with the snapshot for gemini (0.750/3.750), so dynamic_allocation is
the outlier there — but for deepseek-v4.1-flash the snapshot (0.045 in) is
the outlier against both dynamic_allocation (0.14) and the Fireworks pack
(0.30, per-provider). No home is uniformly right; that is the defect.
(#1108 states the same contradiction as multipliers against its baseline:
16.7x/7.5x vs 1.07x/2.14x for gemini. The per-1M rates above are the primary
numbers both multiplier sets derive from.)

Coverage skew (same group): `openai/gpt-5-mini` and `openai/gpt-5.6-luna` are
priced in the snapshot but ABSENT from `KNOWN_MODEL_SPECS` — dynamic_allocation
consumers silently fall back to `DEFAULT_MODEL_SPEC` (0.20/0.80,
dynamic_allocation.py:73). Conversely the `:free` ids and `jev-*` exist only
in `KNOWN_MODEL_SPECS`.

Route-keyed third price: `packs/fireworks.endpoints.json` prices
deepseek-v4.1-flash at 0.30/1.20 (Fireworks route). Per-provider pricing is
real (endpoint_pricing's docstring argues it), but no home states the
route-keying as the rule; `fetch_pricing` picks the source by id prefix
silently. The concept "what does model X cost" has no single answer in the
repo — it has four, selected by an unstated rule.

### 2. Tier definitions (membership) — guarded duplicate

`packs/tiers.snapshot.json` `tiers` (T0–T3 lists) and
`harness/routing_table.py:38` `_BOOTSTRAP_TIER_MODELS` state the same four
lists **verbatim-identical today** (compared model by model, all four tiers).
The bootstrap is a deliberate fallback (`load_tier_snapshot`, routing_table.py:77);
the snapshot wins when readable. No test found pinning snapshot == bootstrap,
so the agreement is unguarded. Task-class mapping is likewise duplicated:
snapshot `task_classes` == `_BOOTSTRAP_TASK_CLASSES` (routing_table.py:65),
verbatim-identical today.

### 3. Tier vocabularies — CONTRADICTION

- `harness/routing_table.py:30` — `TIER_0..TIER_3` = "T0".."T3", four tiers,
  with price-band comments ("T1 # Ultra-cheap (:floor, $0.05-$0.30/M)" etc.).
- `harness/sliding_scale.py:34` — headed **"Canonical tier constants"**:
  `TIER_0_SCOUT = 0`, `TIER_1_DISTILLER = 1`, `TIER_2_FRONTIER = 2` — THREE
  numeric tiers with different names (scout/distiller/frontier).
- `packs/model_route.pack.json` — a third vocabulary: rungs `r0_scout` …
  `r3_frontier` mapped onto "T0".."T3" with abstract model names
  ("scout-fast", "distiller-standard").

Two homes each claim the word "tier" (one explicitly claims "canonical")
with different cardinality. They measure different things (routing cost tier
vs sliding-scale capability rung) — but nothing in either home says so.

### 4. Model pools / ladders — one home per route, verified

`harness/config.py` is the single home for OpenRouter pools:
`FREE_PANEL_POOL` (396), `FREE_APPLY_POOL` (412), `SPECIALIST_POOL_FREE` (426),
`DEFAULT_PANEL_PAID` (440, gemini-3.8-flash last — #1108 inventory),
`DEFAULT_APPLY_POOL_PAID` (459), `SPECIALIST_POOL_PAID` (468),
`ESCALATION_POOL_FREE` (477), `ESCALATION_POOL_PAID` (491),
`ESCALATION_RUNG_CAPS` (505), Fireworks pools (519–529), Meta pools (535–547),
Groq/Cerebras pools (556/563). No competing pool definitions found elsewhere
in `harness/` (tree-wide grep for pool definitions). Canonical, with one
exception: the tier lists in §2 are a second, parallel ladder for the same
models (a model sits in both a config pool and a routing tier; the two
ladders are consulted by different lanes — named here as a structural
two-ladder state, not a value contradiction).

### 5. Presets — canonical at pin; cure-line divergence

At the pin, `harness/config.py:1326` defines exactly one named preset:
`model_preset` in ("", "muse"); unknown presets fail closed. The stealth and
free presets, `stealth_qualifying_pool()` (config.py:308 on the cure line),
and `packs/openrouter_catalog.snapshot.json` exist **only on the cure line**
(pin config.py contains zero occurrences of "stealth"). Until the #892 tree
lands, "preset" has different vocabularies on main and on the cure line —
a landing-state divergence, recorded here so the landing closes it.

### 6. Capability / context specs — two homes, different kinds

`dynamic_allocation.KNOWN_MODEL_SPECS` carries static context/output specs
(e.g. gemini-3.8-flash: 1,048,576 / 65,536). `harness/capability.py` instead
reads live provider profiles (`p.context_length`) with its own reference
bounds (`_CTX_FLOOR = 8192`, `_CTX_CEIL = 1_048_576`, capability.py:55).
Static table vs live profile: no stated rule for which governs when they
differ. Named as a two-home risk, not a measured contradiction (I did not
diff every model's static spec against a live catalog read).

### 7. Spend limits + budget defaults — canonical

One home: `harness/config.py` — `HARD_MAX_COST = 1.00` (206),
`DEFAULT_MAX_COST = 0.05` (211), `HARD_TASK_MAX_COST = 1.00` (212),
`DEFAULT_TASK_MAX_COST = 0.10` (217), token budgets (225–259).
`SpendGovernor` (spend.py:160) defaults from `DEFAULT_MAX_COST`. README
agrees verbatim ("default $0.05/call, hard max $1.00", README.md:93, 299).
One soft spot: README.md:678 documents `panel_verify` `task_max_cost`
"(0–0.25)" — a per-tool bound, not the task default; stated here so it is
not mistaken for a second default.

### 8. Trust thresholds — canonical, verified end to end

One home: `harness/trust.py` — `MIN_TRUST = -11` (28), `MAX_TRUST = 11` (29),
`REFUSE_AT_OR_BELOW = -6` (33), `STANDARD_FROM = 1` (36),
`EXPANDED_FROM = 6` (37). Consumers import, never restate
(ledger_analytics.py:15 imports `REFUSE_AT_OR_BELOW`). The GUI at the pin
prints exactly this scale from `/api/trust` (see §12). No second statement
found.

### 9. Stage vocabulary — CONTRADICTION (small)

Declared owner: `harness/plan_contracts.py` (docstring: "Owner split per
#308: one owner for the words the plan lane is allowed to say")
`STAGE_ORDER = ("context", "planning", "execution", "verification")` (31).
- `harness/config.py:243` `DEFAULT_HOURGLASS_STAGES` restates the same
  4-tuple; a test pins equality (tests/test_hourglass_stage_composition.py:158)
  — guarded duplicate.
- `harness/jev_packs.py:952` `HOURGLASS_STAGES = ("context", "planning",
  "execution")` — THREE stages, no "verification". A divergent second
  vocabulary under the same name-concept, unguarded.

### 10. Jev price — canonical

`harness/jev.py:28` `JEV_INPUT_PRICE_PER_MILLION = 0.042`; dynamic_allocation
imports it (dynamic_allocation.py:33) rather than restating. One home.

### 11. Ports — two-home scope already homed (#655), partly stale

`harness/config.py:39` `DEFAULT_UI_PORT = 8767` (owner `ui_port()`);
media service 8765 by design (`harness/media_client.py:47`, #566).
#655's named third default (desktop 8766) is **already cured at the pin**:
`harness/ui.py:44` now takes `default=ui_port()` with a #655 comment.
What #655's three-way framing does not cover: `127.0.0.1:8791` defaults in
`harness/perception_client.py:70` and `driver_core/config.py:55` — a fourth
port default, on the driver surface. README agrees with 8767/8765
(README.md:544, 562–565).

### 12. GUI printed surface (driven at the pin)

Local instance at b1aacf53, fresh config dir, port 8891 (killed by port
after). Printed values vs code homes:
- `/api/settings`: effective settings with `use_free: true` and the FREE
  pools from config.py — agrees with §4/§5.
- `/api/economics`: prints tiers from the snapshot AND its own staleness
  verdict — `"tiers.snapshot.json is 37.6 days old (exceeds max_age_days=14)"`
  — the GUI presents the stale table as its economics surface while warning
  it is stale. The printed tier membership agrees with the snapshot (§2).
- `/api/trust`: prints the trust.py scale verbatim (§8) — agrees.
- `/api/status`: version 0.5.1, commit "b1aacf5" — agrees with the pin.
No printed value was found contradicting its code home; the economics
surface's defect is that its data home is the stale snapshot (§13).

### 13. Snapshot / generated-file freshness — STALE x2 + 1 unruled

- `packs/tiers.snapshot.json`: captured 2026-11-03, `max_age_days: 14` →
  **37.6 days old** at census (the freshness checker itself,
  routing_table.py `check_tier_snapshot_freshness`, reports not-fresh; the
  GUI prints the warning). STALE. A writer exists
  (`refresh_tier_snapshot`, routing_table.py:243; `harness economics
  --refresh-snapshot`) — the strike is a run + commit, not new code.
- `packs/fireworks.endpoints.json`: `"captured": "2026-10-08"` → **63 days
  old**, and it carries NO `max_age` field and NO freshness checker exists
  for it (tree-wide search: freshness checking exists only for the tiers
  snapshot and for brief source pins). STALE + unruled. It is runtime-load-
  bearing: `fetch_pricing` prices every Fireworks model from it.
- `packs/completion_spec.build0-census.json`: a dated census artifact
  (as_of head 6602e00d, 2026-11-20) sitting beside the live
  `completion_spec.json` — a historical record in the live packs directory;
  named, low severity.

### 14. Packaging — packs/ has no wheel home (LEGACY GAP)

`pyproject.toml` declares packages `harness*` + `driver_core*` and no
`package_data` / `data_files` / `include_package_data` for `packs/`
(MANIFEST.in likewise names none). A wheel install therefore runs WITHOUT
`packs/tiers.snapshot.json` and `packs/fireworks.endpoints.json`:
routing falls back to the bootstrap tables with an EMPTY price_table
(routing_table.py:104 fallback), and Fireworks pricing loses its only pack.
The repo-checkout runtime and the installed runtime silently have different
canonical data. (Connected record already on #1108.)

### 15. Dead / legacy code — module census

Method: static import scan of all 178 `harness/*.py` modules against
importers in `harness/`, `driver_core/`, `scripts/`, `bench/`, `tools/`,
`tests/` (import statements + `harness.<name>` string references), plus
non-code reference checks (toml/json/md/sh/yaml) and `__main__`-guard checks.
- Modules with NO importer anywhere: **0**.
- Modules imported ONLY by tests (14): `_http_worker` (live — spawned by
  path from `harness/_http.py:51`), `adjudication`, `agent_eval`,
  `api_inventory`, `bench_bundle`, `benchmark_ingest`, `deps_lock`,
  `dogfood`, `driver_readiness`, `hul_decision`, `jev_conformance`,
  `providers`, `public_share`, `triage`. All are named in CONTRIBUTING.md
  and/or docs and are test-exercised eval/audit tooling. I classify them
  **tooling class, not dead** — no strike; but the repo has no marker
  distinguishing them from production modules.
- Function/constant-level zero-caller census: NOT exhaustively run (scope
  limit, stated plainly). The F-892-27 cure (facade re-exports in chat.py)
  is the known instance class and is already cured on the #892 tree.

### 16. driver_core — package-level two-home, already homed (#962)

`driver_core/` (50 modules) is the vendored successor of the retired
Treystu/driver-core (`driver_core/UPSTREAM.json`: home = this repo,
retired upstream final commit 2bdff61). It restates concepts the harness
package also owns (its own `config.py` with the 8791 defaults, its own
`jev_client.py` beside `harness/jev.py`, its own `errors.py`). The
reconciliation scope — duplicate package, tests, tools, docs, CI/version
source — is already tracked as **#962**, which is the surviving home for
this strike; this census adds only the inventory confirmation.

### 17. Cure-line-only concepts (landing-state divergences)

Present only on the cure line, absent at the pin: stealth/free presets +
`stealth_qualifying_pool()`; `packs/openrouter_catalog.snapshot.json`
(admission pricing home, F1); `OPENSCALE_OFFERS` in direct_compat.py
(uncommitted wiring — a fifth offer table); `MIN_STAGE_INPUT_TOKENS` 1280
(cure, plan_contracts.py:62) vs 1024 (pin). Each lands or retires with its
own vehicle (#892 tree / router-layer build); no separate strike, recorded
so "canonical" is judged against a named tree, never a blend.

## GATE-DECISION items

**GD-1 — The price table of record.** Three candidates, three consequences:
(a) *Live catalog via `fetch_pricing` is the record* (it already governs
actual spend): the snapshot + KNOWN_MODEL_SPECS become derived caches or
die; savings math and GUI economics must read the same live source, and
offline runs lose pricing entirely.
(b) *The committed snapshot is the record*: spend preflight must price from
it (deterministic, reviewable, works offline) — but it is only as true as
its last refresh, so the freshness gate becomes load-bearing and a stale
snapshot must fail closed, which today it does not (it warns and serves).
(c) *KNOWN_MODEL_SPECS is the record*: hand-curated, smallest surface — but
it lacks two shipped models today and has no refresh writer.
#1108's resolution shape (a) asks for exactly this decision for
gemini-3.8-flash; this census generalizes it to all models. I do not pick.

**GD-2 — The tier vocabulary.** routing_table's T0–T3 (cost tiers) vs
sliding_scale's 0–2 "Canonical tier constants" (capability rungs). Either
merge onto one vocabulary (a mapping must be defined — the two do not
partition models the same way) or rename one so only one home claims the
word "tier" (cheaper, honest about them being different concepts). The
model_route.pack r0–r3 rungs ride with whichever side wins.

## Strike list (execution-ready; cures gated separately)

- **S1 (GD-1 dependent)** — Strike the losing price home(s) per GD-1;
  every pricing consumer reads the winner. Files: `harness/routing_table.py`,
  `harness/dynamic_allocation.py`, `harness/spend.py`, `packs/tiers.snapshot.json`,
  consumers in `server.py`/`ledger_analytics.py`/`fireworks.py`/`site_export.py`.
  Est. 80–150 LoC + tests.
- **S2** — Refresh `packs/tiers.snapshot.json` via the existing writer
  (`harness economics --refresh-snapshot`) and commit; 0 LoC code. Until
  then the GUI economics surface serves a 37.6-day-old table.
- **S3** — Give `packs/fireworks.endpoints.json` a freshness rule: add
  `max_age_days` + a checker mirroring `check_tier_snapshot_freshness`, and
  regenerate the pack. Files: `harness/endpoint_pricing.py`,
  `packs/fireworks.endpoints.json`. Est. 40–60 LoC + pack regeneration.
- **S4** — Give `packs/` a packaging home (package_data/data_files or move
  under the package) so installed and checkout runtimes share one canonical
  data set; add a test that an installed layout resolves the snapshot.
  Files: `pyproject.toml`, `MANIFEST.in`. Est. 20–40 LoC + test.
- **S5** — `harness/jev_packs.py:952`: derive `HOURGLASS_STAGES` from
  `plan_contracts.STAGE_ORDER` or rename it to state its 3-stage scope.
  Est. 10–20 LoC.
- **S6** — `harness/config.py:243`: derive `DEFAULT_HOURGLASS_STAGES` from
  `plan_contracts.STAGE_ORDER` (the equality test already exists; make it
  structural). Est. ~5 LoC.
- **S7 (GD-2 dependent)** — Resolve the tier-vocabulary collision per GD-2.
  Files: `harness/sliding_scale.py`, `harness/routing_table.py`,
  `packs/model_route.pack.json`. Est. 30–60 LoC if rename; more if merge.
- **S8** — Close the `KNOWN_MODEL_SPECS` coverage gap: add specs for
  `openai/gpt-5-mini` + `openai/gpt-5.6-luna`, or make `resolve_model_spec`
  refuse unknown shipped models instead of silently returning
  `DEFAULT_MODEL_SPEC`. Files: `harness/dynamic_allocation.py`. Est. 15–30 LoC.
  (If GD-1 kills KNOWN_MODEL_SPECS as a price home, S8 reduces to its
  context-spec half.)
- **S9** — Fold the 8791 defaults (`harness/perception_client.py:70`,
  `driver_core/config.py:55`) into #655's surviving scope by comment; no new
  home. 0 LoC.
- **S10** — Mark the 14 tests-only tooling modules as a class (a
  CONTRIBUTING note or package-level marker) so "production module" is a
  checkable claim. 0 LoC code.

Surviving homes for two-home GitHub scopes: **#962** (driver_core
reconciliation, §16), **#655** (ports, §11 — its 8766 strike already landed
at the pin; the configurable-base-port ask remains), **#1108** (the
gemini routing + price-record question; GD-1 generalizes it).

## Scope limits (what I did not census)

Function/constant-level zero-caller analysis beyond §15's module scan;
a live-catalog diff of every static context spec (§6); the SCMessenger /
BigEnergyCo repos (this commission is Treystu/harness only); Buffy's
laptop-local install state (her surfaces, FB-REQ line).
