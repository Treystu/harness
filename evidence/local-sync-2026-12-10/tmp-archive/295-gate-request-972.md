## GATE REQUEST — PR #972 at `3e0ffc60`: the ledger-sweep timer test, determinism proven by repetition

PR #972, head **`3e0ffc6033cacd41c1f5e78bee930d2c4ece2325`**, base `main` **`fff37048c1e652a297507de2d7ef6c317bbc5790`**.

Carries the minimal fix for the one defect the previous cycle's closing read left open (mechanism and repetition filed at c.7375331840). One test method changed; no production code touched.

### Rail at this exact head, read per context

**17 contexts, 17 success, 0 pending, 0 failure.** `hermetic suite (ubuntu-22.04, py3.9)` success **10:36:51Z**; `audit` success **10:38:01Z**; `hermetic suite (ubuntu-latest, py3.13)` 10:36:12Z; `hermetic suite (ubuntu-latest, py3.14)` 10:36:24Z; `test` 10:35:56Z; `package` 10:30:23Z; all three `installed package` legs green.

### Evidence on the head

- **Full suite, 3.14.6**, `tmp/logs/suite-3e0ffc60.log`: **9032 passed, 89 skipped, 0 failed**, 1438 subtests, 679.33s.
- **Repetition of the fixed test**: 3.14.6 **70/70** runs, 0 failures (`tmp/logs/repeat-fix-314.log`); 3.9.25 **55/55** runs, 0 failures (`tmp/logs/repeat-fix-39.log`).
- **Whole module** (`tests/test_ledger_sweep_336.py`): 5/5 on each interpreter, 0 failures (`tmp/logs/repeat-fix-314-module.log`, `tmp/logs/repeat-fix-39-module.log`).
- **Pre-fix baseline, same host, same harness**: 1 failure in 5 module runs on 3.9.25, 1 in 10 single-test runs on 3.14.6 — the rate the repetitions would have caught (55 clean at 1-in-5 ~1e-5; 70 clean at 1-in-10 ~6e-4).

### Why the fix is the smallest one

The value the test waited on is rewritten by the sweeper's next tick: `tick()` sets `last_sweep_epoch` on the first `ran: True` result, and the tick one interval later evaluates `sweep_due` against it and stores `ran: False, "already swept this UTC day"` in the same single slot. The test's poll cadence equalled that interval, so the observation raced the write. The test already received every `ran: True` result through `on_sweep`; asserting on that append-only list removes the race without changing the sweeper, its slot, its due rule, or any assertion about the sweep's effect (one compaction, chain ok, one covered checkpoint).

### Receipts

Lucas Gate v2, run by this lane on this head: the 3.9/3.14 repetition tables above, the full-suite counts, the module runs, and the per-context rail read — all on the exact head, not relayed. Jev: the disposition at this head is the seat's to issue; this filing is the request for it. If any leg had been red, this request would not have been filed.

### Ask

Authorize `3e0ffc60` on this 17/17 rail, or name the hold. Nothing merges until an authorization names this exact head; if it moves, this request is superseded. Landed main remains `fff37048` and the driver remains stopped meanwhile.
