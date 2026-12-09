# DRIVER PREMISE AUDIT — harness vision driver programme

**Verdict in brief:** the programme's stated **DIRECTION is CONFIRMED**; its
**VELOCITY is NOT CERTIFIED**. Of nine premises, eight are CONFIRMED and one
(P9) is NOT CERTIFIED. The decisive outstanding input is no longer any
step-4 score — step 4 closed — it is the re-arm cycle's first leg (the
Leg 0a pinned census) and, behind it, a fully clean Battery #9.

- Gate receipt for this audit (run by the commissioning seat): Lucas Gate
  ESCALATE/proceed 0.89/0.09 conf 0.61 — PASS (confidence-only pattern).
- Judge: the local Harness on its OpenScale route, model id
  `openscale/deepseek/deepseek-v4.1-flash`; resolved version pinned from
  the first receipt: **deepseek/deepseek-v4.1-flash-1017** (unchanged
  across all 39 metered calls).
- Method: the flush-out operator (premise-currency; the owner's direct
  statement outranks artifact premises; an unlocalizable gap = NOT
  CERTIFIED). Diagnostics and scoring ran as separate calls. Dossier:
  `audits/evidence/dossier-driver.txt`, sha256
  63b61805ed598a4e868398f286408ef7f3a13f1f0ced91958503813265e451a7.
- Validity basis: evidence state as read 2026-12-09T09:07Z; target =
  the programme's stated direction as filed on harness #995/#1056/#1061
  and slow-lane-ledger #67/#68 on that date.
- This audit carried no decision upward; nothing in it required a gate
  run of its own. It started nothing, rearmed nothing, and wrote
  nothing to any external surface.

## What I did (first-person accounting)

I read the primary surfaces myself through the GitHub API: harness
origin/main and the 22132f80→b1aacf53 compare; harness #1056 in full
(196 comments — the step-4 chain, the step-5 pack chain, Battery #9
Run 9 and its independent score, the re-arm pointers); harness #1061's
commissioning, stop and resumption filings; slow-lane-ledger #67
(D035 closure) and #68 (DISPATCH 036, full text). I then ran the
certification through the local Harness: 31 metered judge calls for
this audit (per-premise scoring calls, separate diagnostic calls, and
one register-independent pass), at a metered cost of $0.004477.

Two things my own checking forced me to correct mid-run:

1. **My commission's framing was stale, and I did not certify over
   it.** The brief described Verification's step-4 score as pending.
   The primary record shows the score landed and the question closed:
   run 7 was scored by Verification (c.7521672970) and the gate ruled
   step 4 ESTABLISHED at c.7521708556 (2026-12-08T15:25:22Z). Under
   premise-currency I certify the current record, and I name the
   staleness here rather than scoring direction/velocity against a
   superseded snapshot.
2. **One premise (P4) first returned NOT CERTIFIED on a dossier
   defect of mine.** My excerpt of Verification's score omitted its
   RESULT line; the judge correctly refused the excerpt. I added the
   verbatim RESULT line ("T3 leg substantively clean · census
   composite false · 4/5 legs not executed") and the premise certified
   on the re-run. Both readings stand in the run record
   (`audits/evidence/model-outputs.json`).

Route friction, stated plainly: the OpenScale route dropped long
generations mid-stream repeatedly (52 friction events across both
audits — IncompleteRead / ProviderUsageUnknown, plus empty-content
returns where the model's reasoning consumed the token budget). I
decomposed the audit into small single-judgment calls, which landed.
Attempts whose responses were lost are unmetered — the provider may
have booked them against trial credit; at the route's list rates
their worst-case total is bounded by the same per-call arithmetic and
keeps the whole run far under the $0.50 cap. The register-independent
pass returned truncated mid-sentence; I cite only what it states.

## Premise-by-premise certification

| # | Premise | Verdict | Deciding evidence |
|---|---|---|---|
| P1 | Pin of record == origin/main | **CONFIRMED** | My own API read 2026-12-09: origin/main = b1aacf53a62d61e820024295a5cde6e329be46cb; oversight record names b1aacf53 as pin; judge: "CONFIRMED — GitHub API read 2026-12-09 (origin/main = b1aacf53…; oversight record pin same)" |
| P2 | Step 4 (WA native T3 cell proof) is established | **CONFIRMED** | Run-7 execution receipt c.7521595717; Verification's independent score c.7521672970 (all three terms demonstrated); gate disposition c.7521708556 "step 4 is ESTABLISHED" |
| P3 | Driver DOWN / NO-GO; first TRUE DELIVERED outstanding; A6 OPEN until a fully clean battery | **CONFIRMED** | c.7521708556 states all three; every step-5 filing repeats "Driver DOWN; NO-GO stands"; no surface claims a TRUE DELIVERED |
| P4 | Battery #9 Run 9 scored NOT CLEAN, T3 leg only | **CONFIRMED** | Verification's independent score c.7530944271 (verdict NOT CLEAN; RESULT line as quoted above); gate acceptance c.7531232877 |
| P5 | Live direction = the re-arm cycle: Leg 0a first, 10-minute stall clock per leg, bars B1 fully clean + B2 + B3 + B4, readiness NOT MET | **CONFIRMED** | Commissioning #1061 c.7543276286; resumption c.7545932939; component checks dir-b and dir-c both CONFIRMED (bars formula; Leg 0a first) |
| P6 | From D035 only the efficiency form transfers; DISPATCH 036 is the driver's own dispatch, full text on a primary surface | **CONFIRMED** | D035 v2 part 1 (slow-lane-ledger #67 c.7545101303); DISPATCH 036 localized in full at slow-lane-ledger #68 (filed 2026-12-09T09:03:24Z) |
| P7 | WA's suspension is preserved inside the re-arm commission | **CONFIRMED** | #1061 c.7543276286 (as summarized on #1056 c.7543278820); DISPATCH 036 body repeats it |
| P8 | The battery-instrument cures have landed on main | **CONFIRMED** (scope: the commits landed) | Compare 22132f80...b1aacf53: three armer/opener cure rounds merged via PR #1071. Whether the cured instrument passes Verification's pre-T1 armer validation inside the re-arm cycle is a separate, still-open question — not certified here |
| P9 | DISPATCH 036 is in the GPT lane's hands and being worked | **NOT CERTIFIED** | Slow-lane-ledger #68 has ZERO comments as of 2026-12-09T09:07Z; no ack (ACK-036-7f903117) or work product appears on the issue. Judge: "NOT CERTIFIED — no acknowledgement or work product on issue" |

## Direction and velocity

- **DIRECTION — CONFIRMED.** Judge: "CONFIRMED — record shows re-arm
  cycle resumed under owner's direct order with Leg 0a census and bars
  B1–B4, and DISPATCH 036 filed for completion audit." The direction
  as stated — re-arm cycle to a fully clean Battery #9 under the
  B-gate, audited via DISPATCH 036, efficiency form carried over from
  D035 — is the direction the primary record actually carries.
- **VELOCITY — NOT CERTIFIED.** Judge: "NOT CERTIFIED: no fully clean
  battery exists, and the Leg 0a census is an unfiled stall; the
  record lacks deciding evidence that progress velocity is adequate."
  Component checks agree: vel-a (a fully clean battery exists) NOT
  CERTIFIED; vel-b (Leg 0a filed inside its stall clock) NOT
  CERTIFIED — commissioned 07:06Z, resumed 09:04Z, still unfiled at
  09:07Z, readiness recorded NOT MET.

## Diagnostic and independent channels

- Diagnostic gaps named by the judge: "Four of five legs unexecuted";
  "Dispatch-to-completion audit gap"; and the fuller diagnostic: "no
  clean battery — Run 9 fails except T3; census composite has
  zero_orphan=False; Leg 0a census is owed and unfiled, so readiness
  is not met... DISPATCH 036 has zero comments, leaving review
  unsupported." (That diagnostic also cautioned "Pin b1aacf53 is
  asserted, not verified" — that caution reflects the summary that
  call was given; the pin was verified by my own API read, P1.)
- Register-independent pass (partial return, truncated): "Proven: the
  five-leg battery ran once — one leg clean, four unexecuted — and
  its verdict was NOT CLEAN; readiness is NOT MET." Its second line
  reads the step-4 declaration as not proven on its stripped record
  set; the certification channel, holding the full evidence chain
  (E2), confirms P2. The disagreement is recorded, not smoothed: it
  marks exactly how much of step 4's standing rides on the gate's
  disposition text rather than on raw execution artefacts alone.

## NOT CERTIFIED items (complete list)

1. **P9** — DISPATCH 036 being worked by the GPT lane: no ack, no
   work product on slow-lane-ledger #68.
2. **VELOCITY** of the programme toward a fully clean battery.
3. The cured battery instrument's fitness for the re-arm cycle
   (Verification's pre-T1 armer validation has not run on this
   record; P8 certifies only that the cure commits landed).

**Decisive outstanding input:** WA's Leg 0a pinned census filing on
the re-arm cycle — the first leg, under its stall clock — and behind
it the cycle's fully clean Battery #9. DISPATCH 036's ack is the
second named input: until it lands, the completion audit the
direction names has not begun on its own surface.

## Cost accounting (flush-out §9, two lines)

- Judge (OpenScale route, metered from response usage): this audit
  31 calls, 5,462 prompt / 17,284 completion tokens, **$0.004477**.
  Joint run total (both audits): 39 calls, **$0.005324** of the
  $0.50 cap. Lost-response attempts are unmetered (see friction
  note); no accounting under any assumption approaches the cap.
- Operator tokens (evidence gathering, dossier assembly, synthesis):
  ESTIMATE — not metered by the platform; orchestration was bespoke
  (no saturation-loop mode), per the definition's standing note.
