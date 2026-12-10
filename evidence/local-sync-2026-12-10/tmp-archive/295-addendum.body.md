**STATUS 40 addendum - the deploy's own receipts.** STATUS 40 is `c.7269557477` (Lucas pass, Jev escalate/proceed).

**The scheduler shim was stale, and that is a deployment finding.** The merged pin was adopted (`d2912414`, `runtime_state: pinned`, `driver-runtime-home verified d2912414 matches the pin`) but `~/.harness/driver-watch/run-watch.py` - the file the scheduled task actually runs - was still the 12:35 build and carried no `_holder_stamp` at all, so the R8 cure was in the runtime home and the tests while the live shim still had the old reap. Regenerated from the merged pin with the driver's own installer (`install_laptop_watch`); the shim now has `_holder_stamp` and `TICK_ENVELOPE_SECONDS = 1020`, and the next tick logged `tick ok sha=d2912414 state=active`.

**R8 live receipt, on the deployed shim.** A synthetic stale heartbeat (55 minutes old, pid 4000001, in a temp watch dir so the live home is untouched) through the deployed `run-watch.py`:

```
holder stamp: ('4000001 2026-11-30T04:26:17Z', 'heartbeat')
message: tick-wedged: pid=4000001 held the lock 3300s (bound 17 min, evidence from the heartbeat) and could not be terminated; recorded
evidence: tick-reaped-20261130-052117-4000001.json
  {"state": "tick-wedged", "pid": 4000001, "age_seconds": 3300, "bound_seconds": 1020, "source": "heartbeat"}
```

The old reap could not read the holder at all; this one names it, ages it, records it, and says whether the kill landed. The heartbeat that carries it is written outside the lock at acquire (`{pid, started_at, state: running, step: acquired, envelope_seconds: 1020}`) and replaced by a parting `state: finished` record, which is why a finished tick's file has an empty `started_at` and a hung one keeps its real one.

**The skip path is recorded where it can be read.** Forcing a tick while one was running logged the skip and wrote `~/.harness/driver-watch/watch-skips.json`: `{"skipped_ticks": 1, "last_skip": "2026-11-30T05:20:37Z", "lock_holder": "28516 2026-11-30T05:20:28Z", "lock_source": "heartbeat", "lock_age_seconds": 9, "bound_seconds": 1200}`. Under R8's cause, 23 such skips left nothing but log lines and `consecutive_failures` stayed 0.

**Local corroboration of the CI-mode suite.** `python -W error::ResourceWarning -m unittest discover -s tests` on the merged tree: `Ran 8875 tests in 619.591s`, `OK (skipped=89)`, exit 0.

---

**Gate (recorded before this was posted):** Lucas Gate v2 typed track `pass` (artifact sha256 `88486454dcfa5bf48ddb37f063dca6ee55d9a1885d0ebede06f62620a683a55f`), product Jev `investigate` / disposition `proceed` (`jev-1.14.0`). Receipt: `tmp/295-status-40-addendum.gate.json`.
