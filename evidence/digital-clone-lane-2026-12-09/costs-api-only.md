# Costs API-only — re-derivation under the owner's $0-fixed ruling (2026-12-09)

**This file supersedes plan-v2.md §Costs for all pricing purposes.** The plan's
architecture, tests, capture specs, and build sequence stand; only its money
model is replaced here.

**The ruling** (Lucas, lessons thread, 2026-12-09 12:50 HST): "No monthly
costs, harness style means API driven for lowest cost." Effect: every
subscription tier in plan-v2 (ElevenLabs Creator $22/mo, HeyGen Pro / credit
tiers, and the HeyGen MCP-spends-plan-credits route that depended on holding a
plan) is OFF the table. What remains: pay-per-use vendor APIs and per-job
rented GPU for self-hosted components, $0 fixed monthly, harness-orchestrated.

**Price basis:** ~/workspace/digital-clone-research/prices-current.md (Step R,
read 2026-12-09) — every vendor figure below is taken from that file, not
re-derived. One fresh public read was added today (2026-12-09) for ElevenLabs
PAYG mechanics, which prices-current.md priced but did not describe
operationally; it is cited where used. Render-speed figures for the open
models appear in neither source file and are carried as labelled ASSUMPTIONS
(register at the end), to be replaced by measured rates in the first rented
session.

## Volumes and factors (unchanged from plan-v2)

- PILOT: 32 finished video min/mo + ~150 finished voice-only min/mo.
- STEADY: 96 finished video min/mo + ~150 finished voice-only min/mo.
- Retake factors (plan-v2): video narration voice 1.5× finished minutes;
  voice-only 1.25×. Rendered voice load: PILOT 48 + 187.5 = **235.5 min/mo**;
  STEADY 144 + 187.5 = **331.5 min/mo**.
- Face retakes were handled by composition under plan credits; under
  per-minute API/GPU billing they cost real money, so face totals are shown
  at 1.0× finished minutes with a 1.25× sensitivity (ASSUMPTION F1, below).

## VOICE — routes under $0 fixed

| Route | Per rendered min | PILOT $/mo | STEADY $/mo | Licence / training flag |
|---|---|---|---|---|
| ElevenLabs API PAYG — hero on v4 ($0.072/min), voice-only on Flash ($0.036/min) | $0.072 / $0.036 (prices-current rows 5–6, CONFIRMED) | **$10.21** (48×0.072 + 187.5×0.036) | **$17.12** (144×0.072 + 187.5×0.036) | **HOSTED — grant taken.** Perpetual, irrevocable, royalty-free, worldwide, sublicensable licence over input AND voice models; survives deletion. Training ON by default; opt-out is a per-user toggle, PROSPECTIVE ONLY (exercise before first upload). Zero Retention is Enterprise-only and never covers voice clones. Voice data retained up to 3 years after last interaction. (prices-current, Vendor terms §ElevenLabs) |
| — bounds: all-Flash floor / all-v4 ceiling | $0.036 / $0.072 | $8.48 / $16.96 | $11.93 / $23.87 | Same as above. |
| Chatterbox self-hosted, rented RTX 4090 (RunPod Community $0.34/hr; Vast.ai median $0.47/hr — prices-current rows 20–21) | ≈ $0.002–0.006 (GPU-time basis, ASSUMPTIONS A-V1/A-V2) | **≈ $0.50** (bound at real-time render: $1.51) | **≈ $0.81** (bound: $2.22) | **SELF-HOSTED — no grant taken.** Code + weights MIT (prices-current row 23); the reference audio and the model live only on GPU we rent and destroy per job; no vendor holds either. Chatterbox is RETIRED research (Aug 2026) — frozen asset, no upstream fixes. Built-in PerTh watermark in every clip (a disclosure feature under the plan's misuse fence). |
| Qwen3-TTS self-hosted (Apache 2.0, Jan 2026 — phase1 §3.1) | Same GPU math as Chatterbox (same assumptions) | ≈ $0.50 | ≈ $0.81 | **SELF-HOSTED — no grant taken.** Apache-2.0, actively maintained — the maintained-engine alternate on identical cost math. Not yet panel-tested in the roundups phase1 read [reported]. |
| Hosted-OSS middle path (Replicate/Fal per-run) | $0.01–0.10 per run [reported, phase1 §3.2] | Not derived | Not derived | Hosted by a third party per run; terms vary by platform. Per-minute cost depends on run chunking (≈471 runs at 30-s chunks for pilot voice → $4.71–47.10 — too wide to price responsibly) and direct GPU rental dominates it at our volumes. Recorded, not carried into totals. |

**Feasibility flag on the ElevenLabs clone route (material):** the per-minute
PAYG rates above are plan-independent and PAYG billing itself is real —
prepaid balance, $5 minimum top-up, no monthly commitment (fresh read
2026-12-09: stork.ai and ai-atlas-tools reads of elevenlabs.io/pricing,
Nov 2026). BUT creating a Professional Voice Clone is documented as a
**Creator-tier feature ($22/mo)** in every dated read (prices-current row 3;
forasoft, Nov 2026; stork.ai, Nov 2026), and Instant Voice Cloning is gated
to Starter ($6/mo). Whether a $0-plan account holding only a PAYG balance can
create a PVC could **not be verified from public pages** — it is carried in
the unverified register below. If the gate is real, the ElevenLabs *clone*
route breaches $0-fixed at the creation step even though its *rendering* is
pure PAYG; only stock-voice TTS is unconditionally pay-per-use. The opt-out
toggle must also be exercised before any upload if this route is ever used.

## FACE — routes under $0 fixed

| Route | Per finished video min | PILOT $/mo | STEADY $/mo | Licence / training flag |
|---|---|---|---|---|
| HeyGen API wallet — plan composition 26 IV + 6 III (pilot) / 80% IV + 20% III (steady); Avatar IV twin $4.83/min, Avatar III twin $0.60/min (prices-current row 16, CONFIRMED, API sheet 2026-11-09) | $4.04 (pilot comp) / $3.98 (steady comp) at 1.0× | **$129.18** at 1.0×; $161.48 at 1.25× | **$382.46** at 1.0×; $478.08 at 1.25× | **HOSTED — grant taken.** Content licence royalty-free, transferable, sublicensable, worldwide, IRREVOCABLE, explicitly includes training/improving HeyGen's models, survives termination. Training on uploaded input below Enterprise; opt-out by EMAIL only, no toggle. Deletion ~72h, backups purge at 60 days; on termination HeyGen "may, but is not obligated to" delete. (prices-current, Vendor terms §HeyGen) |
| — bounds: all-Avatar-IV | $4.83 | $154.56 | $463.68 | Same as above. (Avatar V API is $7.20/min, row 16 — dearer; not carried.) |
| MuseTalk self-hosted lip-sync onto real footage, rented 4090 (MIT, weights explicitly commercial-OK — phase1 §3.2) | ≈ $0.018 (GPU-time basis, ASSUMPTIONS A-F1/A-F3) | **≈ $0.57** (RunPod; $0.78 Vast) | **≈ $1.70** (RunPod; $2.35 Vast) | **SELF-HOSTED — no grant taken.** Model and footage stay on GPU we rent and destroy per job. Workflow cost instead of licence: lip-sync needs base performance footage of Lucas for each video (or looped footage) — the Step 2 capture spec still applies, plus a base take per video; HeyGen generates the performance from audio alone. Quality tier below HeyGen (256px face region; softness shows on large screens — phase1 §3.2). |
| LatentSync self-hosted (sensitivity) | RTF 3.0 (ASSUMPTION A-F2) | ≈ $1.02 | ≈ $3.06 | **SELF-HOSTED — no grant taken**, but an OSS-side licence caveat of its own: code is Apache-2.0, yet it depends on InsightFace (non-commercial licence) for alignment — to be cured before any commercial use (phase1 §3.2). Highest OSS lip-sync fidelity (512px). |

**What the ruling does to face:** the superseded plan-credit route rendered
Avatar IV at an effective $1.52/min (prices-current row 18). The API wallet
is $4.83/min — ~3.2× — so under $0-fixed the hosted face becomes the single
most expensive line in the stack, dearer than the entire superseded
subscription model. The self-host route collapses face cash cost to ~$1–2/mo
and takes no licence grant, paid for in fidelity and in the base-footage
workflow above. That trade is now the Step 2 decision; it is priced here, not
decided here.

## BRAIN — unchanged shape, already API-driven

Harness inference (persona + RAG, cheap draft → strong final pass → Jev gate)
is pay-per-call by construction: $0 fixed. Carried at the plan's internal
usage estimate — **$10–30/mo pilot, $30–60/mo steady** (prices-current row 24:
an internal estimate, NOT a vendor figure; nothing public to verify against).
Basis: pilot = 4 video scripts + ~19 voice-only script-equivalents
(150 min ≈ 19 × 8-min pieces); steady = 12 video scripts + the same
voice-only load. No new licence grant is specific to the clone: scripts and
retrieved corpus pass through the same harness model connectors the
programme already runs.

## STACK TOTALS — every voice × face combination ($0 fixed throughout)

Face at 1.0× finished minutes; brain range included. $/finished video minute
loads the voice-only minutes onto video output, per plan-v2's stated basis.

| Stack (voice × face) | PILOT $/mo | PILOT $/fin. video min | STEADY $/mo | STEADY $/fin. video min |
|---|---|---|---|---|
| ElevenLabs PAYG × HeyGen API | $149–169 | $4.67–5.29 | $430–460 | $4.47–4.79 |
| ElevenLabs PAYG × self-host lip-sync | $21–41 | $0.65–1.27 | $49–79 | $0.51–0.82 |
| Chatterbox × HeyGen API | $140–160 | $4.37–4.99 | $413–443 | $4.30–4.62 |
| **Chatterbox × self-host lip-sync** | **$11–31** | **$0.35–0.97** | **$33–63** | **$0.34–0.65** |

For scale: the superseded subscription model totalled ≈ $90–110/mo pilot and
≈ $209–239/mo steady (Step R corrected figures, prices-current). Under
$0-fixed, any stack containing the HeyGen API costs MORE than the
subscription model it replaces; any fully self-hosted stack costs a third to
a sixth of it. The ruling inverts the plan's cost ranking: self-host is now
the cheapest route on cash for both layers, not the fallback.

**Voice-only variant (Job B alone, 187.5 rendered min/mo):** ElevenLabs
Flash PAYG $6.75/mo (licence flag as above) vs Chatterbox ≈ $0.44/mo of
rented GPU (no grant). Job B is provable for single-digit dollars either way.

## STEP 1 (VOICE) — RECOMMENDATION under the ruling

**Run Step 1 Chatterbox-first, self-hosted on per-job rented GPU, with
Qwen3-TTS as the second synthetic arm.** On cost it is not close: ≈ $0.50/mo
at pilot voice load vs $10.21/mo for ElevenLabs PAYG — and on the licence
axis it is the only clone route that takes no grant over Lucas's voice at
all: no irrevocable licence, no training-by-default, nothing to opt out of,
nothing that survives deletion, because no vendor ever holds the voice.
ElevenLabs also carries the unresolved feasibility flag above (PVC creation
documented as Creator-gated) — under a strict $0-fixed reading its clone may
not be purchasable at all without the very subscription the ruling removes.
Where self-host loses, named plainly: Chatterbox is retired/unmaintained
(frozen weights, no upstream fixes), its "preferred over ElevenLabs" evidence
is a vendor-run eval treated as a lead, and PVC remains the proven quality
anchor we have not heard side-by-side. That is exactly what Test 1 measures.

- **First spend, in dollars:** one per-job RunPod RTX 4090 rental at
  $0.34/hr (Community). Test 1's full synthetic render load fits inside
  ≈ $0.34 of GPU time (see below). There is no monthly anything. If the
  ElevenLabs arm is ever run, its first spend is a $5 prepaid PAYG top-up
  (not a subscription) + $0.72 of renders — and only after the PVC-creation
  question resolves.
- **Capture session (re-specified for zero-shot engines):** Chatterbox and
  Qwen3-TTS clone zero-shot from seconds of reference (Chatterbox ~10 s,
  phase1 §3.1), so the plan's ~2 h PVC training corpus is no longer a
  minimum. Recommended session: one ~45–60 min block yielding 20–30 min of
  clean audio across registers (read scripts + spontaneous answers), from
  which the best 1–3 min reference segments are selected per render. The
  plan's gear rules carry over unchanged — one mic for all material, quiet
  room, no music, no other speakers, no processing, WAV, continuous takes —
  and the existing-recordings qualification rule in plan-v2 Step 1 still
  governs what counts. More qualifying audio still helps (reference choice,
  future fine-tune headroom); it is no longer a gate on starting.
- **Test 1 cost, end to end:** Test 1 as written runs 10 scripts × 3 sources
  (real / ElevenLabs PVC / Chatterbox). The ElevenLabs arm is blocked on the
  unverified PVC-creation condition, so the recommended re-arm keeps the
  test's structure and bars identical and swaps the second synthetic arm to
  Qwen3-TTS (real / Chatterbox / Qwen3-TTS, 30 clips, same panel, same PASS
  bars in plan-v2 §Tests). Synthetic render load ≈ 20 min of audio
  (ASSUMPTION A-T1: test scripts ≈ 1 min each) → ≈ $0.35 of rented GPU for
  both arms together; brain drafting + Jev gating of 10 scripts ≈ $2–5
  (labelled estimate, prorated from the brain line above); the real-Lucas
  arm is capture-session time only; panel time is the panellists'. **Total
  cash to a Test 1 verdict: under ~$6.** If Test 1 later wants the
  ElevenLabs arm as a challenger, it can be added for the $5 top-up + $0.72
  above if PVC creation proves PAYG-accessible.

## ASSUMPTIONS REGISTER (labelled; none of these is a vendor figure)

- **A-V1** — Chatterbox/Qwen3-TTS effective render speed RTF 0.25 (4×
  real-time) on an RTX 4090, batched generation including per-clip overhead.
  Basis: phase1 §3.1 states only "faster than real-time." A real-time
  (RTF 1.0) bound is carried beside every Chatterbox figure; the route wins
  at either speed.
- **A-V2** — Session overhead 0.25 GPU-hour per render session (spin-up,
  model load, QA); 2 sessions/mo pilot, 4/mo steady for voice.
- **A-F1** — MuseTalk lip-sync pass at RTF 1.0 (real-time) on a 4090.
  Basis: phase1 §3.2 reports real-time 30fps on modest GPUs.
- **A-F2** — LatentSync at RTF 3.0 (sensitivity only). Basis: phase1 §3.2
  "minutes per clip," offline.
- **A-F3** — Face session overhead 0.25 GPU-hour per finished video
  (spin-up, load, QA): 4 videos pilot, 12 steady.
- **F1** — Face retake sensitivity 1.25× finished minutes, shown beside the
  1.0× face figures. Plan-v2 set no face retake multiplier; 1.0× is the
  derivation basis.
- **A-T1** — Test 1 scripts ≈ 1 min each (plan-v2 does not state a length).

## UNVERIFIED REGISTER (named; not guessed)

1. **PVC creation on a PAYG-only ElevenLabs account** — unverified. All
   dated public reads gate PVC creation to the Creator plan ($22/mo); PAYG
   is documented as a billing mechanism (prepaid, $5 min top-up), not as a
   feature unlock. This is the one open condition on the ElevenLabs clone
   route; it must be resolved before any Step 1 spend is pointed at
   ElevenLabs.
2. **HeyGen API digital-twin creation-flow billing** — Step R priced
   per-minute renders from the API sheet; whether twin *creation* via API
   carries its own fee or a web-plan precondition is not in any read. Owed
   before Step 2 spend.
3. **All open-model render speeds** — no RTF figure exists in phase1 or
   prices-current for Chatterbox, Qwen3-TTS, MuseTalk, or LatentSync; the
   GPU math rests on ASSUMPTIONS A-V1/A-F1/A-F2, to be replaced by measured
   rates from the first rented session.
4. **Brain $/mo** — the plan's internal usage estimate (prices-current
   row 24), not a vendor-verified figure; it stands as an estimate.
5. **Replicate/Fal per-run range** — [reported] in phase1 §3.2,
   chunking-dependent; recorded, not derived.
