# Prices current — Step R re-verification of plan-v2 §Costs

Read date: **2026-12-09** (all reads this date unless a source's own read date is
stated). Companion to ~/workspace/digital-clone-research/plan-v2.md §Costs.
Every figure in §Costs is dispositioned below as CONFIRMED, REPLACED, or
UNVERIFIED, with source. Method note: a direct fetch of elevenlabs.io/pricing
was blocked by this environment's browser policy; ElevenLabs figures rest on
multiple independent dated reads of that official page (Oct–Nov 2026) that agree
with each other. HeyGen figures rest on HeyGen's own help-center credit page
(crawled within hours of this read) plus dated reads of heygen.com/pricing and
the Nov 9 2026 API price sheet.

## ElevenLabs (voice)

| # | Plan figure (§Costs / §3.1) | Disposition | Current read |
|---|---|---|---|
| 1 | Creator $22/mo | CONFIRMED | $22/mo monthly billing ($18.33 annual-equivalent); first month $11 promo. Sources: dev.to pricing explainer (official page, Oct 2026); revoyant (verified vs elevenlabs.io/pricing 2026-11-20); droidcrunch (2026). |
| 2 | Creator = 121k credits ≈ 121 min | CONFIRMED | 121,000 credits/mo. Same sources. |
| 3 | PVC included on Creator | CONFIRMED | Professional Voice Cloning starts at Creator (1 PVC slot); Instant VC from Starter. PVC trains on 30+ min, best ~2h. Same sources. |
| 4 | Pro $99/mo = 600k credits ≈ 600 min, 44.1kHz PCM via API | CONFIRMED | $99/mo, 600,000 credits, 192kbps + 44.1kHz PCM via API. Same sources. |
| 5 | API PAYG v4 ≈ $0.072/min ($0.08/1k chars) | CONFIRMED | API speech priced $0.04–0.08 per 1,000 chars (revoyant, Nov 2026); v4 sits at the top of that range per phase1 §3.1. ≈1,000 chars ≈ 1 min. |
| 6 | API PAYG Flash/Turbo ≈ $0.036/min ($0.04/1k chars) | CONFIRMED | Bottom of the same $0.04–0.08/1k-char range. |
| 7 | TTS model versions "v4 / Flash" | CONFIRMED | Eleven v4 and v4 Turbo released 2026-09-28 (current flagship line); Flash/Turbo is the low-latency tier. Plan prices unchanged at the release. Source: TechPilot.ai (Oct 2026) + TechCrunch as cited there. |
| 8 | Free tier 10k credits, no commercial use, no PVC | CONFIRMED | $0, 10,000 credits, non-commercial, attribution required. Context only. |

## HeyGen (face)

| # | Plan figure (§Costs / §3.2) | Disposition | Current read |
|---|---|---|---|
| 9 | Creator $29/mo = 600 credits/mo | CONFIRMED | $29/mo ($24 annual), 600 credits. Source: HeyGen help center "How to Use Credits on HeyGen" (current crawl). |
| 10 | Pro from $49/mo = 1,000 credits | CONFIRMED | Pro starts at 1,000 credits/mo, $49/mo. Same source. |
| 11 | Steady tier "~3,100-credit Pro tier, $149–199/mo" | **REPLACED** | No 3,100-credit tier exists. Current Pro ladder (Dec 2026): 1,000=$49 · 1,500=$74 · 2,000=$99 · **3,000=$149** · 5,000=$240 · 100,000=$4,300. The steady tier is **3,000 credits at $149/mo**. Source: Dodo Payments HeyGen pricing breakdown (from HeyGen pricing page + help center, Dec 2026); ladder endpoints corroborated by humva + tavus.io reads. |
| 12 | Avatar IV video look burns 31 credits/min | CONFIRMED | 31 credits/min (help-center credit table, current). Photo look 16/min CONFIRMED. |
| 13 | Avatar III burns 4 credits/min | CONFIRMED | Video look 4/min; photo look 7/min (help-center table). |
| 14 | Avatar V burns 48 credits/min | CONFIRMED | 48/min, both looks (help-center table). |
| 15 | "Avatar IV" = current flagship version assumption | **REPLACED** | Avatar IV is no longer the newest model. Avatar V shipped April 2026 and now renders Digital Twins; **Avatar 6 (VI)** is the newest model — Turbo 20 cr/min (720p/1080p), 35 at 2K; Pro 40 cr/min, 58 at 2K; Creator includes Turbo only, Pro includes both. Avatar IV remains available at the rates in rows 12–13. Sources: HeyGen help center (Avatar 6 rates); HeyGen blog avatar comparison (Avatar V, Apr 2026). |
| 16 | API wallet: Avatar IV digital twin $4.83/min | CONFIRMED | $4.83/min digital twin/studio; photo avatar $2.31/min CONFIRMED; Avatar III $0.60/min (digital twin) / $0.99 (photo) CONFIRMED — HeyGen API price sheet updated 2026-11-09, via HeyGen's own blog + forasoft + enrichlabs reads. Avatar V API = $7.20/min (new, context). |
| 17 | MCP spends plan credits (avoids API wallet) | CONFIRMED | HeyGen's own MCP page: remote MCP uses OAuth on the web plan; "Video generation uses the premium credits included in your existing HeyGen plan. There are no separate API charges"; available on all plans. |
| 18 | Effective Avatar IV $/min: pilot $1.52; steady band $1.49–1.99 | CONFIRMED (recomputed) | Pilot: 31 × ($49 ÷ 1,000) = **$1.52/min**. Steady at the corrected 3,000-credit tier: 31 × ($149 ÷ 3,000) = **$1.54/min** — inside the plan's band. |
| 19 | Steady credit need 2,458; headroom ~640 | **REPLACED** (arithmetic) | Need unchanged: 76.8 IV-min × 31 + 19.2 III-min × 4 = 2,458 credits. Against the real 3,000-credit tier, headroom = **542 credits** (was ~640 against the assumed 3,100). All-IV steady = 2,976 credits — still inside the same tier. |

**Vendor-source conflict, flagged unresolved:** HeyGen's own avatar-comparison
blog (Dec 2026) states Digital Twin renders on Avatar IV and Avatar V cost
20 credits/min on web plans. That conflicts with HeyGen's help-center credit
table (31/min IV video look; 48/min V), which is the operational rate card and
the table every independent pricing read reproduces. This file treats the
help-center table as governing; the 20/min blog figure is recorded as a
conflicting vendor claim, not used in any derivation. If the blog figure were
the real twin rate, face costs would fall ~35% — worth one clarifying read
against a live account before Step 2 spend (no account exists yet; zero-spend
fence).

## GPU rental (self-host / A/B time)

| # | Plan figure | Disposition | Current read |
|---|---|---|---|
| 20 | RTX 4090 RunPod Community $0.34/hr | CONFIRMED | $0.34/hr Community Cloud (Secure $0.89). RunPod list read Oct 2026, re-published 2026-12-03 (askgpu). |
| 21 | RTX 4090 Vast.ai ~$0.47/hr median | CONFIRMED | Median $0.47/hr, lowest offers from $0.14 (Vast.ai public data, 2026-12-02, via askgpu). |
| 22 | A100 80GB $1.19–1.49 RunPod / ~$0.80 Vast (phase1 §3.2, context) | CONFIRMED | RunPod Community A100 PCIe $1.19; Vast median $0.80 (Dec 2026 reads). Context only — not in §Costs derivations. |

## Other §Costs figures

| # | Plan figure | Disposition | Note |
|---|---|---|---|
| 23 | Chatterbox licence MIT (voice fallback premise) | CONFIRMED — with a new material fact | Licence is MIT for both code (GitHub LICENSE) and weights (HF model cards). **NEW: as of August 2026 Chatterbox is retired research — Resemble AI states in the repo README that it is no longer maintained, no support/updates; code and weights remain available under MIT.** The fallback is a frozen asset, not an evolving one. Sources: resemble-ai/chatterbox README (current crawl); Resemble AI model pages. |
| 24 | Brain inference ~$10–30/mo pilot, ~$30–60 steady | NOT A VENDOR FIGURE | Internal usage estimate; nothing public to re-verify against. Stands as an estimate. |
| 25 | LoRA experiments ~$10–40/run (one-time, optional) | UNVERIFIED | Not re-read in this pass; no public price page governs it (it derives from row 22 GPU rates × assumed hours). Low materiality; flagged, not guessed. |
| 26 | First Movers $15K/$40K offers | NOT RE-VERIFIED | Context in §Costs ("no First Movers product is bought"); not load-bearing for any derivation. |

## Re-derived totals (corrected inputs only; all other inputs confirmed)

- PILOT: HeyGen Pro $49 + ElevenLabs ≈$26 + brain ~$10–30 + GPU ~$5 →
  **≈ $90–110/mo** (unchanged; $2.81–3.44 per finished video minute).
- STEADY: HeyGen **$149** (3,000-credit tier; was $149–199) + ElevenLabs ≈$30 +
  brain ~$30–60 → **≈ $209–239/mo** (was $209–289), ≈ **$2.18–2.49 per finished
  video minute** (was $2.18–3.01).
- VOICE-ONLY variant: **≈ $24/mo** (unchanged); Chatterbox-wins variant
  ≈ $5–15/mo GPU (unchanged; see row 23's retirement note).
- FULLY SELF-HOSTED: ≈ $20–60/mo GPU (unchanged; rows 20–21 confirmed).

## Step R decision rules — outcomes

- **(i) Avatar IV effective $/min moved >25% from the $1.49–1.99 band?**
  NO — $1.52/min pilot, $1.54/min steady, both inside the band.
  **NOT TRIGGERED.** No managed-vs-self-host face re-run required.
- **(ii) PVC moved off Creator, or its price moved >25%?**
  NO — PVC remains a Creator-tier feature at $22/mo.
  **NOT TRIGGERED.** Voice tier decision (Creator+PAYG) stands.
- **(iii) Chatterbox licence no longer MIT?**
  NO — MIT confirmed for code and weights. **NOT TRIGGERED.** (The August 2026
  retirement is a separate material fact for Step 1 planning, recorded in
  row 23; it does not trip this rule, which is keyed to licence only.)
- **(iv) Any burn-rate change requiring §Costs re-derivation?**
  NO burn-rate change: Avatar IV 31/min, Avatar III 4/min confirmed as read.
  **NOT TRIGGERED.** The §Costs totals were still re-derived above for the
  row-11 tier correction (3,100→3,000 credits) — a tier-existence correction,
  not a burn-rate change.

## Vendor terms — retention / deletion / training (Step R §Consent checks)

### ElevenLabs
- (a) RETENTION: privacy policy — data generated about your voice is kept no
  longer than 3 years after your last interaction (legal exceptions aside).
  Terms: ElevenLabs may delete content after 180 days of account inactivity,
  with no obligation to do so.
- (b) DELETION: voice models and account data are deletable through account
  tools / deletion request. **Material caveat:** the Terms grant ElevenLabs a
  perpetual, irrevocable, royalty-free, worldwide, sublicensable license to
  user input and user voice models; deleting the model does not unwind that
  license grant.
- (c) TRAINING: ON BY DEFAULT on every self-serve plan. Opt-out is a per-user
  toggle (profile → Terms and privacy → Data use) and is PROSPECTIVE ONLY —
  data already provided is not recalled. Enterprise is excluded by default;
  Zero Retention Mode is Enterprise-only and never covers voice clones.
  Sources: ElevenLabs help centre + DPA as surveyed by jazz.security
  (Nov 2026); privacy-policy lines via Agent Trust Hub; terms survey by
  thesmartaistack (Sep–Nov 2026 captures).

### HeyGen
- (a) RETENTION: content is retained while the account is active; on
  termination HeyGen "may, but is not obligated to," delete your content.
  After an account-deletion request, backups retain personal data for 60 days,
  then it is automatically and permanently erased. Avatar biometrics
  (face geometry / voiceprint): verification-only data deleted typically
  within minutes; for EEA/UK/CH users, avatar biometrics destroyed within
  60 days of avatar deletion or account termination (biometric notice).
- (b) DELETION: account deletion available in settings; deletion requests
  processed within ~72 hours per the privacy policy. **Material caveat:** the
  Terms' content license is royalty-free, transferable, sublicensable,
  worldwide and IRREVOCABLE, explicitly includes training/improving HeyGen's
  AI models, and survives termination.
- (c) TRAINING: below Enterprise, uploaded input (text, voice, scripts,
  images, video) may be used to train/improve models. Opt-out exists but is
  by contacting HeyGen (email) — there is no in-product toggle. Biometric
  training use is consent-based (creating an avatar does not itself grant it).
  Enterprise data is excluded by default.
  Sources: HeyGen Terms + Privacy Policy + Biometric Notice as surveyed by
  professionalstoolkit and thesmartaistack (Oct–Nov 2026 reads).

### Terms assessment — FLAGGED, not decided here
The plan's exit path assumes: delete the vendor-held model, confirm deletion,
re-render on fallbacks. Step R's read shows deletion of the model/asset is
available at both vendors, but at BOTH vendors the license granted over the
uploaded material is irrevocable and survives deletion/termination — deletion
removes the working asset, it does not revoke the grant. Whether that is
acceptable under the plan's own test ("if Step R finds a vendor's
retention/deletion terms unacceptable, that vendor's layer does not get
built") is a decision for the parent seat / Lucas at Step 1–2 time; this file
records the facts and takes no position. The ElevenLabs training opt-out and
the HeyGen email opt-out should both be exercised BEFORE any capture upload
if either layer proceeds — that sequencing note is recorded here for Step 1.
