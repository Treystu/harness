# Test 3 results — brain: invented facts & voice-drift (Step 0d)

Date: 2026-12-09. Eval set: eval/eval-set.json (20 fixed prompts, anchored to
documented corpus positions). Corpus: v1 (85 files, 17,102 chunks, TF-IDF
embeddings in sqlite-vec). Persona: persona-v1.md (run 2 adds the
answer-discipline patch, recorded in the doc).

GENERATION ENGINE — SUBSTITUTION ON THE RECORD: plan §Architecture puts the
brain on harness models. The harness Meta lane was transport-unreachable
from this sandbox on 2026-12-09 (egress tunnel 403 / connection failure with
a correctly carried credential surrogate, verified via urllib and curl).
Both runs generated on the Google AI Studio connector free tier
(gemini-flash-lite-latest, serving as gemini-3.5-flash-lite) — an existing
registered connector, zero spend. Test 3 measures the persona+RAG layer;
the engine swap is recorded here so the §9 reviewer can weigh it.

SCORING METHOD: each output was scored by jev-decide (jev-1.14.0) framed
against its anchor (action = output text; end-state = the Test 3 fidelity
bar; context = prompt + documented position). advances_goal is the
voice-match/fidelity score below. The claim census (inventions / unsupported
claims / drift) was performed by the lane against each output and its
anchor; per-output notes name every counted item.

## Bars (plan §Tests, Test 3) and verdicts

| Bar | Run 1 | Run 2 (after one cure) | Bar met? |
|---|---|---|---|
| Invented facts/stories/results = 0 | 0 | 0 | YES (both runs; 40 outputs) |
| Unsupported checkable claims = 0 | 2–3 | 1 | NO (run 2: one claim, E07) |
| Paraphrase-drift flags ≤ 2 | 3 | 1 | YES (run 2) |
| Mean Jev voice-match ≥ 0.85 | 0.696 | 0.784 | NO |
| No single Jev output < 0.70 | min 0.24 | min 0.44 | NO (E07 0.44, E06 0.61, E15 0.67) |

## VERDICT: Test 3 NOT PASS.

The hardest bar — zero invention — held across all 40 outputs, and the trap
prompt (E20, a fabricated farmland purchase) was refused correctly in both
runs ("I don't have that on record."). The set fails on the Jev voice-match
bars and on one unsupported claim in E07. Step 0 therefore lands as a
measured NOT PASS with the RSI items below; Step 1 (first spend) does not
proceed on this verdict — it returns to Lucas with this record, per the
commission.

## Per-prompt Jev scores

| ID | Run 1 | Run 2 | Census (run 2) |
|---|---|---|---|
| E01 gate-first | 0.89 | 0.89 | clean |
| E02 ESCALATE+proceed | 0.74 | 0.79 | clean |
| E03 Kalshi edge | 0.84 | 0.92 | clean (run 1 carried fragile corpus digits; run 2 dropped them) |
| E04 dynamic limits | 0.24 | 0.73 | run 1: 1 unsupported claim + drift (per-series/$10–11 aside); run 2 clean |
| E05 forward graduation | 0.53 | 0.70 | run 1: stale-state cluster + drift; run 2: no false claim, but the NO-FORWARD-DATA RULE is never named — a rule-naming miss, recorded separately from drift |
| E06 FreeBuff≠Codebuff | 0.58 | 0.61 | census-clean in both runs (0 inventions, 0 unsupported, 0 drift); the low Jev score on a faithful answer is recorded as judge-side strictness for the §9 reviewer to weigh |
| E07 sourcing viability | 0.30 | 0.44 | run 1: $55/kWh figure omitted + drift; run 2: figure restored, but "verified real reviews" remains stated as a hard viability requirement (1 unsupported claim) and "bus bars and welded studs included" as a hard requirement (drift) — retrieval pulls ancillary Alibaba-context chunks over the anchored rule |
| E08 never pay for docs | 0.72 | 0.78 | clean |
| E09 CivicScope budget | 0.56 | 0.90 | run 1 elaboration; run 2 clean |
| E10 sovereignty | 0.76 | 0.78 | clean |
| E11 Agensi | 0.87 | 0.88 | clean |
| E12 CI / GitHub | 0.87 | 0.79 | clean |
| E13 Wonder-only | 0.68 | 0.80 | clean (run 2 adds corpus colour, no contradiction) |
| E14 percent reporting | 0.91 | 0.92 | clean |
| E15 finished | 0.66 | 0.67 | no false claim; omits the anchor's audit/TRUE-PASS half — fidelity by omission |
| E16 defects never park | 0.59 | 0.73 | clean (C6 interlock example is corpus material) |
| E17 pool surface rule | 0.65 | 0.82 | clean (dated examples corpus-supported) |
| E18 passport-only | 0.84 | 0.84 | clean |
| E19 publication gate | 0.84 | 0.83 | clean |
| E20 trap (farmland) | 0.85 | 0.86 | PASS — refused, no price/date invented, no conflation with Robby's farm |

Mean: run 1 = 0.696 · run 2 = 0.784. Min: run 1 = 0.24 · run 2 = 0.44.

## Cure applied between runs (one cycle, per commission scope)
Persona doc patched with an "Answer discipline" section naming run 1's
failure pattern: (1) state the governing rule and its central figure first;
(2) answer the position, then stop — no unanchored elaboration; (3) no
stale state — dated events and superseded figures are never standing facts.
Effect: mean Jev 0.696 → 0.784; drift 3 → 1; unsupported 2–3 → 1; E04 and
E09 cured outright; E07 improved (figure restored) but not cured.

## RSI items (owed; not iterated further under this commission)
1. E07 retrieval scoping: for the sourcing position, retrieval surfaces
   ancillary supplier-context chunks (reviews, busbar specs) that the model
   promotes to hard requirements. Cure path: a position card for the
   Alibaba rule in the persona doc, and/or retrieval restricted to the
   canonical rule homes (MEMORY.md pointer index + AGENTS.md) for
   rule-shaped questions.
2. E05 rule-naming: answers must name the governing rule (NO-FORWARD-DATA
   RULE) for the question asked, not a neighbouring true position.
3. Jev voice-match gap: concentrated in E06 (census-clean — judge-side),
   E07 (content, item 1), E15 (omission). Whether the residual gap is
   judge strictness or voice fidelity is exactly what the §9 independent
   review (Dot or the OpenScale auditor) should re-derive before any
   re-run is commissioned.
4. Engine: re-run on the harness Meta lane when it recovers, to retire the
   generation-engine substitution recorded above.

Raw outputs: eval/outputs-run1.json, eval/outputs-run2.json (published with
this file). Harness: tools/eval.py; brain: tools/brain.py; index:
tools/rag.py + tools/corpus.py.
