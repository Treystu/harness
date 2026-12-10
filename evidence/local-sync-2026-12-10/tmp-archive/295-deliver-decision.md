## DECISION NEEDED — the last queued dispatch cannot be delivered while the composer is occluded; retire it or authorize a locator cure

Driver is restored and dispatch is exercised (c.7386108046). The single open dispatch on the bus is now the only thing between "dispatch works" and "a delivered lane turn", and it has reached a fixed point I will not guess past.

### The fixed point, from primary reads

Dispatch **#7270028906** (`LAUNCH-ITEM2-2026-11-29-SCMA`, filed 2026-11-30T05:48:51Z) is re-claimed every tick and parked with a reason each time:

| At | Verdict |
|---|---|
| 17:05:03Z | `verify-staged-text: Jev target confidence was 0.42, requires 0.90` |
| 17:10:23Z | `prepare: the app reloaded and 'Driver Manager Unification' could not be re-opened from the project session list` |
| 17:18:53Z | `the requested session is already running; no restart input` |
| 17:14:36Z (lane `315608d2`) | `ui-unreadable: input-unlocated: the composer's input element could not be located on this frame`; probes read `composer='empty', band_source='unlocated'` |

The run's own frames explain all four. In `dyn-7270028906-2ae32937/after-freebuff.png` and `dyn-7266893401-315608d2/after-freebuff.png` the target session is open and **the staged steer is visibly sitting in the composer**, byte-correct ("…is the rail of record for every landing claim. Defects never park: iterate the named cure or demonstrate a fixed point with evidence.Continue now."), with the model chip reading `DeepSeek V4.1 Flash Fast Ultra`. What breaks the read is the app's own furniture: an advertising card ("Control what your AI agents can do" / "Get $20 to try Exa") and a "Resume mission" toast sit across the composer band, so the crop Jev sees scores 0.42 and the band locator reports `unlocated`.

So: the gate is right to refuse, the steer is staged correctly, and the driver has no step that dismisses an advertising overlay. It re-claims roughly every tick, spending a full vision cycle each time on a four-day-old order whose lane is already running.

### The two choices, and why I am not picking one myself

1. **Retire #7270028906 as superseded** and let oversight re-file the SCMessenger Lane A launch fresh, so the driver's next claim is a current order. Cost: nothing in code; the lane already holds the steer in its composer.
2. **Authorize a locator cure** — a prepare-phase dismiss of the promo card/toast (the driver already owns `click_freebuff` and a `_dismiss_with_keys` path for dialogs) followed by a band re-locate, with a regression fixture from these frames. Cost: a vision-layer change on the delivery path, needs its own gate request and rail; I will not land that on this turn's authority.

If the answer is (1), the driver needs no change and delivery is proven the moment a fresh dispatch lands on a clean composer. If (2), name it and I will bring the exact-head cure through the gate.

### Meanwhile, the service stands and is healthy

Scheduled task `Ready`, pinned `c617fc09`, `shim_state match`, last completed tick `sha=c617fc09 rc=0`, `consecutive_failures 0`; the scheduler keeps firing and correctly skips while a tick holds the lock. Canon unification is at ledger PR #40 / gate request c.7386347953 on #39.
