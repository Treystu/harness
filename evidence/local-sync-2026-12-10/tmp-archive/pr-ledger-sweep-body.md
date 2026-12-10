## What this fixes

`test_ledger_sweep_336.DailySweepTests.test_the_timer_thread_sweeps_a_quiet_ledger_without_rotation` flaked with no load at the merged head `fff37048`: 1 failure in 5 module runs on CPython 3.9.25, 1 in 10 runs on 3.14.6. It is a test/observation defect, not a product one.

**Current head: `3e0ffc6033cacd41c1f5e78bee930d2c4ece2325`** (base `main` `fff37048`).

## The mechanism

`LedgerSweeper._run` keeps one slot — `self.last_result = result` — and ticks every `interval`. The test passed `interval=0.01` and then polled `last_result["ran"]` every 10 ms:

- first tick: `run_daily_sweep(..., last_sweep_epoch=None)` -> `ran: True`, `"due"`, and the sweeper's `tick()` stores `last_sweep_epoch`;
- next tick 10 ms later: `sweep_due` now sees today's epoch -> `ran: False`, `"already swept this UTC day"`, and overwrites the slot.

So the poll waited for a value that is only present for one interval, and the assertion raced that window. The test already collects `on_sweep` results in `seen`; `on_sweep` fires only for a sweep that ran, so that list is append-only.

## The change

The test waits on `seen` and asserts on `seen[0]` (`ran` True, `compacted` 1). Everything else is untouched: the sweeper keeps its single `last_result` slot, `_run` is unchanged, and every assertion about the sweep's effect (one compaction, `chain_status().ok`, one checkpoint segment) still runs.

## Evidence at this head

| Repetition | Interpreter | Runs | Failures |
|---|---|---|---|
| single test | CPython 3.14.6 | 70 | **0** |
| single test | CPython 3.9.25 | 55 | **0** |
| whole module (`test_ledger_sweep_336.py`) | 3.14.6 | 5 | **0** |
| whole module | 3.9.25 | 5 | **0** |

Logs: `tmp/logs/repeat-fix-314.log`, `tmp/logs/repeat-fix-39.log`, `tmp/logs/repeat-fix-314-module.log`, `tmp/logs/repeat-fix-39-module.log` in the worktree.

At the pre-fix baseline the same runs failed at 1-in-5 (3.9) and 1-in-10 (3.14); 70 clean runs at that rate has probability ~6e-4, 55 clean at 1-in-5 ~1e-5.

## Scope

One test file, one test method, no production code touched. Nothing else in the tree changes; `fff37048` remains main.
