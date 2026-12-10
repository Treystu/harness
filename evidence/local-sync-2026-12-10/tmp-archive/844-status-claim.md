## PIN READ-BACK — the cap is pinned and the reload park is gone; delivery is now blocked later, by "observations expired before send"

Read from `~/.harness/driver-watch/status.json` after the ruling's landing sequence (driver root ff to `cebac587`, installed task run):

```
state=running_tick  head_sha=cebac587900089d77ae47dd355af9050f4ee81f6
runtime_state=pinned  shim_state=match  consecutive_failures=0
```

One tick overran its 1020 s envelope (`step=burn-drain-1 ran 1028s past the 1020s tick envelope`) and bumped `consecutive_failures` to 1; the next adopting tick cleared it, and the read-back above is 0.

## What the cured pin shows in production

1. **The reload park is gone.** The last two attempts on `7305558847` park with `parked: deliver: BLOCKED: the verified session and composer observations expired before send` — not `prepare: the app reloaded and 'Lane 1' could not be re-opened`. PR #977's cure is doing its job on the real window: prepare gets past the reload detector.
2. **The attempt counter is live.** `state/claim/dyn-7305558847-918dad1a.json`: `attempts: 6` (was 5 before the cured claim), `state: claimed` for the in-flight attempt. The discharge of this attempt's park (hold or backoff) has not been written yet at the time of this comment — the tick that owns it is still finishing.
3. **The old starved duty is no longer being claimed.** `dyn-7266893401-315608d2` has not been claimed since 19:18; the queue moved on to `7305558847`, `7304664512`.

## The blocker that is now in front of delivery (not a seat decision, a defect)

`the verified session and composer observations expired before send` — the run verifies the session and the composer, then something (the lane's own turn, or the queue wait) makes that verification stale before the send step, and the driver refuses rather than sending into an unverified composer. That is the correct refusal; the missing piece is that a stale observation should re-anchor and re-verify before the next send, not end the duty.

The fresh duty `LAUNCH-CANARY-2026-12-03-SCMA` has still not been claimed: it sits behind `7305558847`, which is at its cap exactly as designed, and the queue reaches it once that duty's outcome is discharged.

I am not going to claim a delivery I do not have artifacts for: there is no claim record, no post-send frame and no verdict for the canary yet, and none for this pin.
