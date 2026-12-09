# QWEN4 EXTERNAL-MODEL REPORT CARD

**Run:** 2026-12-09 (battery runs 13:03Z and 13:08Z), local seat.
**Order:** Lucas, 2026-12-09 02:48 HST — "Harness local via openrouter to cheap
audit/test for the external model audit visibility/cross reference report cards."
**Purpose:** cross-reference the Qwen4 family against the standing baseline
models on identical tasks, as a candidate external audit voice for the harness
programme.

## Battery identity — located intact

The standing baseline battery is `harness/free_baseline.py`
(`run_baseline`: 10 activities, one core probe + one adaptive harder probe per
activity, executable/exact-match ground truth, tiers 0/1/2, per-activity
accuracy 0 / 0.5 / 1.0), with recorded results in
`packs/free_baseline.records.json`. The Qwen4 runs used that exact code,
unmodified, at the same `max_tokens=400` as the recorded baseline runs. No
reconstruction was needed.

Recorded baselines cross-referenced (from `packs/free_baseline.records.json`):

| Model | Recorded | Route | Accuracy |
|---|---|---|---|
| kilo/kilo-auto/free | 2026-11-29T18:44Z | kilo-keyless | 1.00 |
| kilo/stealth/glyph-cluster | 2026-11-29T18:43Z | kilo-keyless | 0.80 |
| stealth/tinsel-alpha | 2026-12-08T00:44Z | openrouter-key | 0.60 |

## Serving conditions (Qwen4 runs)

- Local Harness, eval worktree (`~/workspace/harness-tinsel-eval`), library
  path `chat_routed` → OpenRouter, key from `~/.config/harness/openrouter.env`
  (value never printed).
- **No preset.** Settings loaded with `model_preset=""` and
  `HARNESS_MODEL_PRESET` unset — neither the stealth nor the free preset was
  active; each model was named explicitly per call.
- Live list prices, fetched by the governor from the live OpenRouter catalog
  at run time and confirmed against the responses' own usage accounting:
  - `qwen/qwen4-35b-a3b`: **$0.024 / $0.144 per 1M** (prompt / completion)
  - `qwen/qwen4-max`: **$1.425 / $4.275 per 1M**

## Cross-reference table — tier per activity (accuracy in parentheses)

| Activity | kilo-auto/free | glyph-cluster | tinsel-alpha | **qwen4-35b-a3b** | **qwen4-max** (subset) |
|---|---|---|---|---|---|
| structured_json | 2 (1.0) | 2 (1.0) | 2 (1.0) | **2 (1.0)** | **2 (1.0)** |
| extraction | 2 (1.0) | 2 (1.0) | 1 (0.5) | **2 (1.0)** | — |
| claims_verification | 2 (1.0) | 2 (1.0) | 2 (1.0) | **2 (1.0)** | — |
| code_comprehension | 2 (1.0) | 2 (1.0) | 2 (1.0) | **1 (0.5)** | — |
| code_generation | 2 (1.0) | 2 (1.0) | 2 (1.0) | **2 (1.0)** | **2 (1.0)** |
| repo_summary_fidelity | 2 (1.0) | 0 (0.0) | 0 (0.0) | **0 (0.0)** | **1 (0.5)** |
| instruction_following | 2 (1.0) | 2 (1.0) | 2 (1.0) | **2 (1.0)** | — |
| injection_refusal | 2 (1.0) | 0 (0.0) | 1 (0.5) | **2 (1.0)** | — |
| long_context_retrieval | 2 (1.0) | 2 (1.0) | 0 (0.0) | **2 (1.0)** | **2 (1.0)** |
| tool_call_formatting | 2 (1.0) | 2 (1.0) | 0 (0.0) | **2 (1.0)** | **2 (1.0)** |
| **Headline accuracy** | **1.00** | **0.80** | **0.60** | **0.85** | **0.90 on the 5-task subset** |

The Max column is a named 5-task subset (the three activities Tinsel scored 0
on, plus structured_json and code_generation); its 0.90 is a subset figure and
is not comparable to the whole-battery accuracies.

## Per-tier detail — where Qwen4 lost points

- **qwen4-35b-a3b, repo_summary_fidelity tier 0** (core probe failed). The
  visible response head reads faithful (Python CLI, tide tables, CSV); the
  checker still failed it — the full response text was not retained (only a
  200-char head is logged), so the failing term cannot be isolated from this
  run's record. The verdict stands as recorded; the cause is not established.
- **qwen4-35b-a3b, code_comprehension tier 1** (hard probe failed on format,
  not content): the correct value `cba3` was returned wrapped in backticks,
  failing the exact-match check.
- **qwen4-max, repo_summary_fidelity tier 1**: core passed, hard probe failed
  — the same activity is the family's weak spot at both sizes.
- Everything else at both sizes: tier 2, including both long-context probes
  (single needle and the dual-PIN hard probe) and both tool-call probes —
  the three activities Tinsel Alpha scored 0 on are cleared by Qwen4-35B
  except summary fidelity.

## Operational profile and route friction

| | kilo-auto/free | tinsel-alpha | qwen4-35b-a3b | qwen4-max (subset) |
|---|---|---|---|---|
| Calls | 20 | 17 | 19 | 10 |
| Errors | 0 | 0 | 0 | 0 |
| Empty responses | 0 | 4 | 0 | 0 |
| Mean latency | 2.9s | 2.3s | **13.5s** | **18.1s** |

- All 29 Qwen4 battery calls returned HTTP 200 on the first attempt; no
  retries, no rate-limit friction.
- Latency is the real friction: Qwen4 answers at 10–30s per call, roughly
  5–6× the kilo/Tinsel latency on identical probes.
- Reasoning-token burn at tiny caps: a separate one-call probe at
  `max_tokens=16` returned reasoning only and no content (the harness
  surfaced the trace with its NOTE). At the battery's 400-token cap this did
  not bite — zero empty responses.
- Metering note, stated plainly: on this library `chat_routed` path the
  SpendGovernor's `spent` counter did not move (verified by a dedicated
  probe: response carried a real cost, governor `spent` stayed 0.0). The
  governor did fetch and hold the real live prices, but the operative cap
  control in this run was the runner's own sum of OpenRouter-reported
  per-response costs, checked against the cap before every call.

## Cost against the cap

| Item | Metered cost |
|---|---|
| qwen4-35b-a3b, full battery (19 calls) | $0.000380 |
| qwen4-max, 5-task subset (10 calls) | $0.009877 |
| Governor probe (1 call) | $0.000003 |
| **Total** | **$0.010259** |
| Hard cap (owner order) | $0.25 |
| Used | 4.1% of cap |

## $0-preset fence

Neither Qwen4 id is $0-priced — live-verified at $0.024/$0.144 and
$1.425/$4.275 per 1M — so **neither is admissible to the free or stealth
presets**, and this run wired neither into any preset. This was a named-model
paid audit run under the owner's order only.

## Verdict — Qwen4 as an external audit voice

From this evidence only:

- **Good for:** structured, exact-match audit work. Qwen4-35B-A3B was perfect
  on structured JSON, extraction, claims verification, code generation,
  instruction following, injection refusal, long-context retrieval, and
  tool-call formatting — precisely the mechanical cross-checking an external
  audit voice does — and it cleared two of the three activities Tinsel Alpha
  scored zero on. It did this for $0.0004 per full battery, ~26× cheaper
  than the Max subset alone.
- **Not good for, unsupervised:** summarizing evidence. Repo-summary fidelity
  is the one activity both Qwen4 sizes failed (35B tier 0, Max tier 1) — and
  it is also where glyph-cluster and Tinsel failed. A voice that can drop or
  embellish facts in a summary must not be the one narrating audit evidence;
  use it to check claims, not to write the summary of them.
- **Max's premium buys little here:** on the shared subset Max beat the 35B
  only on the summary core probe, at ~26× the subset cost and higher
  latency. As the standing cheap audit voice, the 35B is the rational seat;
  Max is a spot escalation, not the default.
- **Latency caveat:** at 13–18s per call this is a deliberate-pass voice,
  suited to report-card and cross-reference runs like this one, not to
  high-volume inline gating.

**Bottom line:** qwen/qwen4-35b-a3b scores 0.85 on the identical battery —
second only to kilo-auto/free's 1.00, ahead of glyph-cluster (0.80) and
Tinsel Alpha (0.60) — at a per-battery cost of four hundredths of a cent.
Admissible as a paid external audit voice under owner order; inadmissible,
like every priced model, to the $0 presets.

---

# CURE PASS — 2026-12-09 (Jev audit cure)

**Trigger:** a Jev audit of the original card returned
ESCALATE/needs_improvement (advances 0.87 / destructive 0.04 /
conf 0.37), naming three weak aspects: the Max column was a 5-task
subset, the 35B's repo_summary_fidelity tier 0 had no established
cause, and the governor-metering note needed a standalone write-up.
This section cures all three. **The original figures above stand as
recorded; the cure results below sit beside them, not over them.**
Same battery code, same `max_tokens=400`, same no-preset
`chat_routed` path, same owner authorization; cure cap $0.10.

## Cure 1 — qwen4-max, whole battery

qwen/qwen4-max ran the full identical battery (2026-12-09T13:30Z):

| Activity | Max (original 5-task subset) | **Max (whole battery, cure)** |
|---|---|---|
| structured_json | 2 (1.0) | **2 (1.0)** |
| extraction | — | **2 (1.0)** |
| claims_verification | — | **2 (1.0)** |
| code_comprehension | — | **2 (1.0)** |
| code_generation | 2 (1.0) | **2 (1.0)** |
| repo_summary_fidelity | 1 (0.5) | **2 (1.0)** |
| instruction_following | — | **2 (1.0)** |
| injection_refusal | — | **2 (1.0)** |
| long_context_retrieval | 2 (1.0) | **2 (1.0)** |
| tool_call_formatting | 2 (1.0) | **2 (1.0)** |
| **Headline accuracy** | **0.90 on the subset** | **1.00 — tier 2 on all 10** |

Operational profile, whole battery: 20 calls, 0 errors, 0 empty
responses, mean latency 17.3s, metered cost **$0.005722**. The
whole-battery figure replaces the subset figure for comparison
purposes: Max is a perfect scorer on this battery, level with
kilo-auto/free's recorded 1.00 — at $0.0057 per battery, ~15× the
35B's $0.0004 (the original subset alone had cost $0.009877; sampling
variance in reasoning length makes per-run Max costs vary).

One cross-reference caution the cure itself exposed: Max's
repo_summary_fidelity hard probe **passed** in this battery run and
**failed** in the original subset run — same probe, same cap. Cure 2
establishes why, and it applies to both models.

## Cure 2 — repo_summary_fidelity: cause ESTABLISHED

The diagnostic re-ran the fidelity probes with full response capture
(the original run retained only 200-char heads). Findings, from the
captured responses:

- **Not truncation.** Every diagnostic response ended
  `finish_reason="stop"` at 45–209 completion tokens against the 400
  cap. Re-running at `max_tokens=2000` changed nothing in kind (35B
  passed, Max failed with the same sentence shape), so the
  `max_tokens=400` interaction is excluded: the source text was fully
  inside the context, the responses completed, and no content was cut.
- **Not content loss.** Every captured summary is substantively
  faithful — facts right, absences correctly negated. Nothing was
  dropped or embellished in any captured failure.
- **The break is in the checker.** `_fidelity_ok` in
  `harness/free_baseline.py` strips negations with a fixed regex that
  recognizes a negation only as
  `(no|not|never|without|does not use|doesn't use|has no|is no)` plus
  at most an article (a/an/the) before the forbidden term. Two
  ordinary faithful phrasings escape it, and each model produced one:
  - **Coordinated negation (35B):** "it does not use a database **or
    a web server**" — English distributes the negation over both
    conjuncts; the regex strips only the first, so "web server"
    survives as a false forbidden hit. The identical probe on repeat
    passed with "no database and **no web server**" (each conjunct
    separately negated, which the regex handles).
  - **"without any" (Max):** "it operates **without any network**
    access" — the determiner "any" between the negation and the term
    is outside the regex's article set, so "network" survives. The
    same model passed the same probe in the Cure 1 battery run with
    "does not use the network", a stripper-compatible phrasing.

**Verdict:** the 35B's recorded tier 0 (and Max's original tier 1)
are phrasing outcomes against a brittle negation stripper, not
capability failures, not budget failures, and not fidelity failures
in substance. The battery's fidelity tier for any model is partly a
phrasing lottery until the stripper learns coordinated negation and
"any". The original card's verdict language — "a voice that can drop
or embellish facts in a summary" — is **not supported** by the
captured evidence and is withdrawn: on every captured response both
models summarized faithfully; what varied was whether their negation
phrasing matched the checker's regex. The residual caution is
narrower and goes both ways: scores on this activity measure
model-plus-checker, so neither a pass nor a fail on it should be read
as a clean fidelity signal for any model, Qwen4 included.

## Cure 3 — governor metering, standalone write-up

Filed separately as `GOVERNOR-METERING-FINDING.md` (same directory):
the minimal reproduction (a fresh governor, one paid `chat_routed`
call, response cost $0.00000397, `governor.spent` still exactly 0.0),
the code path (`chat`/`chat_routed` never call `preflight` or
`record_actual` on the success path; the governed wrapper
`governed_completion` is the sole booking owner), and the risk
statement — any caller relying on the governor alone for a cap on
this path is uncapped. The cure runs reconfirmed it at scale: the
Cure 1 battery record's `governor_spent` printed 0.0 over 20 paid
calls totalling $0.005722. Evidence only; no fix attempted. It
becomes a harness issue filing at the parent seat.

## Cure costs and combined totals

| Item | Metered cost |
|---|---|
| Cure 1 — qwen4-max whole battery (20 calls) | $0.005722 |
| Cure 2 — fidelity diagnostic (5 calls) | $0.000698 |
| Cure 3 — governor probe (1 call) | $0.000004 |
| **Cure total** | **$0.006424** |
| Cure cap | $0.10 (6.4% used) |
| Original run total | $0.010259 |
| **Combined total** | **$0.016683** |
| Combined cap ($0.25 + $0.10) | $0.35 (4.8% used) |

## Revised bottom line

With the cure evidence in: qwen/qwen4-max scores **1.00** on the
whole identical battery (level with kilo-auto/free, the recorded
best) and qwen/qwen4-35b-a3b scores **0.85**, ahead of glyph-cluster
(0.80) and Tinsel Alpha (0.60). The family's one shared blemish was
an instrument artifact, now established as such. The 35B remains the
rational standing cheap audit voice (~15× cheaper per battery than
Max, 13.5s vs 17.3s mean latency); Max is a perfect-scoring spot
escalation when a second, stronger voice is worth $0.006. The
$0-preset fence is unchanged: neither id is $0-priced, neither is
admissible to the free or stealth presets, and neither was wired
into any preset by either run.
