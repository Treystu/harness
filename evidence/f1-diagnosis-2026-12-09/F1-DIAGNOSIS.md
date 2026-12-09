# F1 DIAGNOSIS — RSI Epoch 1 greenfield restart-guard refusal (issue #1088)

Diagnosis only; no fix written. Executed 2026-12-09 (HST) by the local seat's
diagnosis subagent. All runs were local fresh-home Harness instances on copies
of the two trees; no GitHub writes; model spend $0.00 in every run (Jev only:
$0.000018 total, on the one completing run).

## Verdict

**(a) SAME DEFECT — for the refusal Epoch 1 filed as F1.** The restart-guard
refusal that terminated both Epoch 1 greenfield attempts is exactly the class
the F13 hunk cures, proven by ablation and by transplant (below). One stacked
sibling rides underneath it and must be named with it: the planning stage's
`no_evidence_cited` refusal on greenfield requests, cured in the same cure
commit by the **F4** hunk (`request_source`), not by F13. At the pin the two
refusals stack on the same leg; the restart-guard refusal is the one that
surfaced as the run's terminal confirmation in Epoch 1 (and in my pin
reproduction), and the planning refusal surfaces only once F13 removes the
first. The leg goes green at the pin only with both hunks — both are in the
c31b9ee cure set.

**The consent-renewal half is NOT a separate mechanism.** It is a second
reason appended by the same `validate_restart_request` call when the Jev
consent signal reads stale (`consent_fresh is False`). It becomes a refusal
only because the caller refuses on any non-None restart target; it neither
caused the not-earlier target nor is it needed for the refusal, and it
disappears with the target (see code path).

## The finding, as filed (Epoch 1, pin b1aacf53)

Greenfield create leg, fresh-home instance, request "Create hello.py that
prints exactly: hello from tinsel" (auto_apply), refused twice
deterministically — attempt 1 on `nvidia/nemotron-3-ultra-550b-a55b:free`,
attempt 2 on `nvidia/nemotron-3.5-lightning:free` — both ending
`status: "refused"` with confirmation, verbatim:

> verdict "refused", model "restart-guard", reason: "validated restart to
> execution requires a resumable stage runner: restart target execution is
> not earlier than the current stage execution; consent no longer covers
> this assignment and must be renewed before any dispatch"

No `hello.py` written in either attempt.

## Code path that produces both halves (pin tree, read first-hand)

1. `harness/execution_stages.py`, `ExecutionStageMixin._restart_decision`:
   the Jev `restart_target` stage dimension is asked for a target; a Jev
   answer naming a stage is taken as the recommendation (a fallback derives
   the stage *before* execution when Jev gives no answer — that derived
   target can never be "execution" itself). Undeclared targets are discarded.
2. `harness/jev_packs.py`, `validate_restart_request(current, target,
   completed_stages, consent_fresh)` — ONE function appends BOTH reasons:
   - `HOURGLASS_STAGE_ORDER[target] >= HOURGLASS_STAGE_ORDER[current]` →
     "restart target {target} is not earlier than the current stage
     {current}" (jev_packs.py:1225–1230 at the pin);
   - `consent_fresh is False` → "consent no longer covers this assignment
     and must be renewed before any dispatch" (jev_packs.py:1234–1238),
     and sets `consent_renewal_required`.
   The guard is always called with `current = STAGE_EXECUTION`, so a Jev
   recommendation of "execution" is not-earlier by construction.
3. `harness/execution_stages.py`, `_plan_round` (pin lines ~401–419): if the
   restart decision's `target` is not None, the plan is marked refused with
   model "restart-guard" and reason "validated restart to {target} requires
   a resumable stage runner: {reasons joined}". The refusal keys on the
   target's presence, not on which reasons ride with it.

Epoch's own checkpoints (both attempts, read from the epoch fresh-home)
record the decision identically:

```json
{"allowed": false, "target": "execution", "current_stage": "execution",
 "consent_renewal_required": true,
 "reasons": ["restart target execution is not earlier than the current stage execution",
             "consent no longer covers this assignment and must be renewed before any dispatch"],
 "recommendation_source": "jev"}
```

`recommendation_source: "jev"` settles the origin: the "execution" target
came from the Jev restart_target dimension, not from the derived walk-back
(which names the stage before execution and would have been legal).

## The F13 hunk (cure commit c31b9ee, branch cure/stealth-jev-dogfood)

In `harness/execution_stages.py`, `_restart_decision`, immediately after the
undeclared-target discard, plus the `HOURGLASS_STAGE_ORDER` import:

```python
if recommendation is not None and (
        HOURGLASS_STAGE_ORDER.get(recommendation, -1)
        >= HOURGLASS_STAGE_ORDER[STAGE_EXECUTION]):
    recommendation, source = None, "not_earlier_discarded"
```

With the recommendation discarded, `validate_restart_request` is called with
target None and early-returns target None; `_plan_round`'s refusal branch
never fires. The consent reason is never appended on that path either — it
exists only inside a validation that a surviving target triggers.

## The four runs (identical leg, identical env pattern as Epoch 1 Bar 2)

Setup for every run: fresh home (OpenRouter key + TypeSafe-surrogate Jev key),
`HARNESS_USE_FREE=true`, every model seat pinned to
`nvidia/nemotron-3-ultra-550b-a55b:free` (live-probed before the runs: exact
"OK", cost 0; still listed $0/$0 in the live catalog, 426 models / 11
zero-priced, matching the epoch's own catalog check), one chat request,
auto_apply, fresh workspace. Histories preserved in
`~/workspace/f1-diagnosis/logs/` (pin / cured / abl / pinf13).

| Run | Tree | Result |
|---|---|---|
| A | pin b1aacf53 (copy) | **REFUSED, verbatim** — model "restart-guard", the exact Epoch 1 reason string, no file, 96.7 s, cost 0.0. Restart decision field-for-field identical to the epoch's, `recommendation_source: "jev"`. |
| B | cured c31b9ee (copy) | **OK** — complete after 1 round, completion judge confirmed, `hello.py` written with `print("hello from tinsel")` (prints exactly `hello from tinsel`), 159.0 s, total cost $0.000018 (Jev only). Restart decision: `recommendation_source: "not_earlier_discarded"`, target null. |
| C | cured **minus the F13 hunk only** | **REFUSED, verbatim** — the exact Epoch 1 confirmation returns, both reasons, no file, 83.9 s. Restart decision again field-for-field the epoch's. |
| D | pin **plus the F13 hunk only** | Restart-guard refusal **gone** — restart decision flips to `not_earlier_discarded`, target null. The leg still refuses, on the stacked sibling: confirmation model "planning-outcome", reason `no_evidence_cited`, rounds 0, no file, 125.6 s. |

Run C is the necessity proof: removing only the F13 hunk (import + discard
block) from the otherwise-complete cure set restores the Epoch 1 refusal
byte-for-byte. Run D is the sufficiency proof for the refusal as filed: the
hunk transplants onto the pin line unchanged (the surrounding region is
byte-identical between the two lines) and removes exactly that refusal.

## The stacked sibling (F4, named so F1's fix is not under-scoped)

At the pin, `harness/waist.py:1387` sets the planning outcome reason
`no_evidence_cited` when a plan cites no evidence sources. A greenfield
request in an empty workspace has no existing files to cite, so planning
defers on exactly the legs F1 is about — Epoch 1's attempt-2 checkpoint
already showed planning deferred with this reason underneath the
restart-guard refusal. The cure is the F4 hunk in the same commit c31b9ee:
`waist.run_planning` gains `request_source` (pins the request's own sha256
as a source when no sources exist) and `_plan_round` passes
`request_source=True` (`execution_stages.py:398` in the cured tree; comment:
"when triage implicates no existing file, the request itself may stand as
the planning source"). Run D's history contains `no_evidence_cited`; Run
B's does not. Consequence for the fix queue: landing F13 alone on main
removes the F1 refusal but leaves the greenfield leg refused at planning;
F1's leg goes green only with F13 + F4 together (both already in the cure
set, both already gated in their series).

## What this diagnosis does not claim

- It does not re-try Epoch 1's simple-answer legs (finding F2, a different
  defect — inspect-stage churn/RecursionError).
- The Jev consent signal read stale in 3 of my 4 runs and in both epoch
  attempts; whether it *should* read stale for a first-run greenfield
  assignment is a judgment-quality question this diagnosis did not take up —
  it is not load-bearing for F1, because the refusal stands on the
  not-earlier target alone.
- One completing run (B) is one observation of the cured leg, matching the
  earlier dogfood greens on the same cure set (rsi-green14/15); it is not a
  fresh reliability claim about the cured tree.
