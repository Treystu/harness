## FIX FILED — the ledger-sweep timer test now observes append-only sweep evidence; PR #972 at `3e0ffc60`, proven by repetition on both interpreters

This is the defect the closing read left open. It is fixed at a branch head, not re-named: mechanism read from the code, smallest possible change, then repetition on 3.9 and 3.14. Main is untouched at `fff37048`.

**PR #972, head `3e0ffc6033cacd41c1f5e78bee930d2c4ece2325`, base `main` `fff37048c1e652a297507de2d7ef6c317bbc5790`.**

### Mechanism (read from the code, not inferred)

`LedgerSweeper._run` keeps exactly one result slot, `self.last_result = result`, and repeats every `interval`. The test started it with `interval=0.01` and then polled `last_result["ran"]` every 10 ms:

1. first tick — `run_daily_sweep(..., last_sweep_epoch=None)` -> `ran: True`, reason `"due"`; `tick()` then stores `last_sweep_epoch`;
2. next tick 10 ms later — `sweep_due(now, last_sweep_epoch=<today>)` is False -> `ran: False`, reason `"already swept this UTC day"`, and the slot is overwritten.

So the value the test waited for existed for one interval only, and its poll cadence equalled that interval. Measured at `fff37048`, no load: 1 failure in 5 module runs on CPython 3.9.25, 1 in 10 runs on 3.14.6 — the same rate on both interpreters, which is why it is a test-observation race and not an interpreter or load effect.

### Fix (one test method; no production change)

The test already collects `on_sweep` results in `seen`, and `on_sweep` fires only for a sweep that ran, so that list is append-only and cannot be overwritten. It now waits on `seen` and asserts on `seen[0]`:

```python
while time.time() < deadline and not seen:
    time.sleep(0.01)
sweeper.stop()
self.assertTrue(seen, "the timer thread never swept inside 10s")
self.assertTrue(seen[0]["ran"])
self.assertEqual(seen[0]["compacted"], 1)
```

Unchanged: `LedgerSweeper` itself (`_run`, `tick`, the single `last_result` slot, the daily due rule), and every effect assertion — one compaction, `chain_status()["ok"]`, exactly one checkpoint-covered segment. No `_run` exception guard was added, because the flake was never a swallowed exception: the thread ticked normally and the slot moved on.

### Repetition (zero failures across all of them)

| Repetition | Interpreter | Runs | Failures |
|---|---|---|---|
| the single test | CPython 3.14.6 | **70** | **0** |
| the single test | CPython 3.9.25 | **55** | **0** |
| whole module | 3.14.6 | 5 | **0** |
| whole module | 3.9.25 | 5 | **0** |

Logs, worktree `~/.harness/worktrees/manifest`: `tmp/logs/repeat-fix-314.log`, `tmp/logs/repeat-fix-39.log`, `tmp/logs/repeat-fix-314-module.log`, `tmp/logs/repeat-fix-39-module.log`. At the pre-fix baseline (1-in-5 on 3.9, 1-in-10 on 3.14) 55 clean 3.9 runs have probability ~1e-5 and 70 clean 3.14 runs ~6e-4, so the repetitions would have caught the old behavior.

### State

- Landed main unchanged: `fff37048c1e652a297507de2d7ef6c317bbc5790`. Nothing merged; the canary, driver stop, `bigenergyco` naming and ask (3)/(4) residuals untouched.
- A fresh gate request follows this filing once the rail at `3e0ffc60` completes, so the seat reads a whole rail rather than a partial one.
- Full local suite at `3e0ffc60` is running (named log `tmp/logs/suite-3e0ffc60.log`); its counts are filed with the gate request.
