## The cap fired in production and the queue reached the fresh duty; the canary claim is live and has not yet run

Evidence from the cured pin, quoted by path and field.

**1. The designed cap engaged** — `~/.harness/driver-watch/state/hold/dyn-7305558847-918dad1a.json`:

```
state: held   attempts: 7   cap: 5   dispatch: 7305558847   thread: 918dad1a
fingerprint: a1f1ff754224d762
held_at: 2026-12-03T20:37:19Z
reason: parked: deliver: BLOCKED: composer changed between verification and send
```

and its claim `state/claim/dyn-7305558847-918dad1a.json` went `state: released` in the same act. Before this landing the same class sat at `attempts: 38` against `cap: 5` and was re-claimed every tick.

**2. The queue then moved to the fresh oversight duty** — `~/.harness/driver-watch/state/claim/dyn-7387170261-2ae32937.json`:

```
dispatch: 7387170261   thread: 2ae32937   state: claimed   attempts: 1
claimed_at: 2026-12-03T20:42:51Z   expires_at: 2026-12-03T20:57:51Z
sha: 702a8fd82f4971cc18e197a6b424ce74d12b0011
```

7387170261 is the `LAUNCH-SCMA-2026-12-03-A` comment on #844 — the duty the ruling names. The pinned driver status at that claim: `head_sha=702a8fd8…`, `runtime_state=pinned`, `shim_state=match`, `consecutive_failures=0`, and the tick log records `sha=702a8fd8 rc=0`.

**3. What does not exist yet, and I will not claim it.** No `attempts/dyn-7387170261-2ae32937-*` directory, therefore no claim receipt, no post-send frame and no verdict for the canary. The claim is live and the tick holding the watch lock is waiting before it runs (desk idle / lane quiet gate). It has been 11 minutes with no attempt directory.

**4. The defect now in front of the send**, from the park that spent `7305558847`'s last attempt: `composer changed between verification and send`. The driver verifies the composer, the composer re-renders, and the send is refused rather than typed into an unverified box — a correct refusal whose missing half is re-anchoring and re-verifying within the same send step instead of ending the duty.

Next report will be the canary's own artifacts (claim receipt, post-send frame with the steer text, verdict) or the named reason it did not run.
