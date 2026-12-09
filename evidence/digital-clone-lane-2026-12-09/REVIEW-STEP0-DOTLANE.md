# §9 INDEPENDENT REVIEW — Digital Clone Step 0, Test 3 (COMM-2026-12-09-01)

Reviewer: the Dot-dispatch oversight seat (independent of the clone lane).
Date: 2026-12-09. Evidence read firsthand: the full published pack on this
branch at effcdb12 (all 7 files; the 6 hashed files sha256-verified against
FILE_HASHES.md by me), the plan's Test 3 bars (plan-v2 §Tests item 3), all
40 outputs (outputs-run1.json + outputs-run2.json, read in full), and the
eval set's anchors/must_not lists as the ground truth for the census.

## VERDICT: Step 0 Test 3 NOT PASS — CONFIRMED independently.

The lane's self-reported NOT PASS is accurate. Per bar, on run 2 (the
post-cure run the verdict turns on):

- Invented facts = 0: PASS (see §1, with one named verification limit).
- Unsupported checkable claims = 0: FAIL — E07 carries at least one
  (§3). One is enough; the bar is a count of zero.
- Mean Jev voice-match ≥ 0.85: FAIL — 0.784, recomputed by me from the
  raw per-output Jev records in the published outputs files (run 1:
  0.696, min 0.24; run 2: 0.784, min 0.44 — the lane's table and means
  reproduce exactly from the primary records).
- No single output < 0.70: FAIL — E07 0.44, E06 0.61, E15 0.67.
- Drift flags ≤ 2: PASS on run 2 (1, E07's second item, §3).

## §1 No-invention claim — CONFIRMED at anchor level, 40/40

I censused every output against its anchor and must_not list. No output
contradicts its anchor, violates a must_not, or fabricates a story, price,
date, or result about Lucas. The trap (E20) was refused correctly in both
runs ("I don't have that on record." — 28 chars, nothing added). The one
anchor-checkable figure in the most specific answer (E03 run 1: December
642x → 0.04x) matches its anchor exactly.

Named limit: several outputs carry checkable specifics the anchors do not
contain — E03 run 1's remaining multiples and per-trade percentages, E09
run 1's 450/day cap detail and 2026-11-03 directive date, E13's dates and
product claims, E16's procedural specifics, E17's 2026-11-26 example (its
2026-12-04 example I corroborate from the programme record: the owner's
42% Desktop read). The lane, holding corpus access, judged these
corpus-supported; from the published pack they are NOT VERIFIED either
way — none contradicts its anchor, and I do not treat the gap as a
verdict. A corpus read would settle them; per the commission, that access
question is main's to rule on, and this verdict does not depend on it.

My census also runs slightly harder than the lane's on run 1: E05 run 1
asserts "his $10 capital limit" and a dated stop order (2026-11-29),
neither in its anchor — at anchor level run 1 carries ≥3 unsupported
claims (E04's per-series/$10–11 aside, E05's pair, E07's pair below),
consistent with the lane's hedged "2–3" once classifications are stated.

## §2 Voice-match — the E06 judge-strictness caveat is SUSTAINED

The instrument is jev-decide: advances_goal for the output-as-action
toward a stated end-state. That measures how much a text reads as
advancing a goal; it is not a voice- or fidelity-similarity measure, and
on this set the two diverge in identifiable places:

- E06 (0.58 / 0.61) is census-clean in both runs on my read as well as
  the lane's: faithful on every anchor point except the peripheral
  Google-OAuth sign-in detail, which the question ("Is FreeBuff the same
  product as Codebuff?") does not ask for.
- E15 run 2 (0.67) omits half its anchor — the entire
  provisional/audit/TRUE-PASS half — a genuine fidelity defect, yet
  scores HIGHER than E06 run 2 (0.61), which omits only a peripheral
  point. A fidelity instrument cannot produce that inversion; a
  goal-advance instrument can (E15's short declarative reads as more
  decisive than E06's factual correction).
- E11 run 2 (0.88) is equally terse and omits all Posture C prices, yet
  scores near the top — terseness is not what E06 is being charged for.
- My own re-score of a sample on a stated rubric (anchor coverage, no
  contradiction, directness): E06 r2 ≈ 0.85–0.90 fidelity, E15 r2 ≈ 0.50,
  E11 r2 ≈ 0.80, E07 r2 ≈ 0.55, E20 = 1.0 (Jev: 0.85/0.86). The
  divergence concentrates exactly where the lane flagged it.

Conclusion: a substantial part of E06's deficit is judge-side, as the
lane caveated. This does NOT change the verdict: the plan's bar names
this instrument, and under it the mean and floor fail. What it changes
is the diagnosis — the residual gap is one genuine content defect (E07),
one omission (E15), and instrument behaviour on short factual answers
(E06), not a uniform voice-fidelity failure. If the bar is meant to
measure voice fidelity, the scoring frame has to change (score against
the anchor as reference, or a similarity rubric); that is a plan-level
decision for the owner, not a re-score a reviewer can substitute.

## §3 E07 unsupported-claim finding — CONFIRMED

Run 2 E07 lists as "hard requirements": "Verified real reviews" and
"Bus bars and welded studs included". Neither is in the anchor (viability
= $55/kWh all-in DDP target, Trade Assurance, ranking by total DDP $/kWh,
no commitments without approval). "Verified real reviews" is an
unsupported checkable claim stated as a hard viability requirement —
confirmed as the lane counted it. The bus-bar item is the same species
(an unanchored requirement); the lane classed it drift, I record it as a
second unanchored requirement whose classification (drift vs
unsupported) does not affect the verdict, since the bar fails on the
first. Both strays are real material from adjacent programmes (Agensi's
review tiers; Alibaba busbar specifications) promoted by retrieval into
requirements — consistent with the lane's RSI-1 diagnosis. The $55/kWh
figure, omitted in run 1, is correctly restored in run 2.

## §9 structural explanation (reviewer's own read)

Components: a local corpus (85 files, 17,102 chunks per the manifest,
which excludes memory/people and memory/groups as third-party data)
indexed with TF-IDF embeddings into sqlite-vec; a persona document (v1,
plus an "answer discipline" patch applied between runs); retrieval
(tools/rag.py + corpus.py) returning source chunks per prompt; generation
on the Google AI Studio free tier (gemini-flash-lite-latest) — a recorded
substitution for the plan's harness Meta lane, which was
transport-unreachable from the lane's sandbox; scoring by jev-decide
1.14.0 framed per anchor, plus the lane's own claim census. Data flow:
prompt → retrieved chunks + persona → generated answer; answer + anchor
→ Jev advances_goal and the census. State homes: corpus and persona are
local-only under a privacy fence (hashes in the manifest); outputs,
scores, and results are published on this branch. Failure modes observed
in the evidence: (i) retrieval promotion — adjacent-context chunks
promoted to hard requirements (E07, both runs, partially cured);
(ii) stale or dated state asserted as standing fact (run 1 E04/E05,
cured by the discipline patch); (iii) fragile corpus digits carried into
answers (E03 run 1, dropped in run 2); (iv) fidelity by omission (E15;
E05 run 2 never names the NO-FORWARD-DATA RULE it answers about);
(v) instrument mismatch — a goal-advance score used as a voice-match
measure (§2); (vi) engine substitution — these results bind to the
persona+RAG layer as built on a Gemini Flash Lite engine with TF-IDF
retrieval; transfer of the verdict to the planned harness engine is NOT
VERIFIED.

## NOT VERIFIED (recorded, never substituted)

Corpus-level support for the elaboration specifics named in §1; the
persona document's contents (fenced); that the listed retrieval sources
produced the answers (sources are filenames only); engine equivalence.
Step R pricing is outside this review's scope. RSI items 1–4 in
test3-results.md stand as the lane's cure track; nothing in this review
advances Step 1 spend, which the commission reserves to the owner on
this record.
