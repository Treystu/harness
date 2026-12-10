## GATE TWO — cold function-verification on the Commission's filed plan (c.7362448900): 5 functions, 5 clean, 0 dirty, on landed main `fff37048`

Run executed at `fff37048c1e652a297507de2d7ef6c317bbc5790` (landed main, PR #971 merged), not on the branch. Command: `python tmp/gate_two_cold.py --repo . --sha fff37048…`; log `tmp/logs/gate-two-cold-fff37048.log`; exit 0. Named background run, started 2026-12-03T10:03:56Z, finished inside the same filing cycle.

This is the cold form of the plan: it dispatches nothing and touches no lane, so it can run under the STOP. Each function is asserted against its own evidence contract, which is what a live dispatch would have to satisfy:

| Function | The plan's contract | Cold evidence at `fff37048` | Verdict |
|---|---|---|---|
| Claim | the claim record is the owning receipt for the dispatch | `tests/test_claim_receipt.py` -> 12 passed | clean |
| Bind | execution binds to the pinned runtime home, pin named | `tests/test_driver_state_store.py`, `tests/test_checkpoint_context_binding.py` -> 32 passed | clean |
| Send | a send is attributed to its claim on the lane's own surface | `tests/test_freebuff_send_route.py` -> 8 passed | clean |
| Verify | the verdict is read from the lane's surface, not inferred | `tests/test_citation_verify.py` -> 23 passed | clean |
| Census | every lane accounted once; registry bijection held | `tests/test_lane_manifest.py` -> 20 passed, 53 subtests | clean |

**Census (the run's exit artifact): 5 functions, 5 clean, 0 dirty.** No dirty condition triggered — no refusal, park, stall, lock reap, composer refusal, unreadable verdict or wrong-pin claim arose, because the cold run takes no dispatch. That absence is the honest reading: it proves the five contracts hold on landed main; it does not prove live dispatch, which needs the new pin.

### What the live run adds, and therefore what the canary authorizes

Live, each function runs under `pin=HARNESS_DRIVER_SHA` from the re-pinned runtime home, files its evidence to GitHub in the same cycle, and the dirty conditions are applied to real arms. The plan's streak starts at 0 and rebuilds only after a cure is observed live on the new pin.

### Material prepared: driver resume + lane relaunch (not executed)

1. **Pin.** The record's pin is `da53bc72` (`status.json` read, c.7374688605) and landed main is `fff37048`. A stopped driver cannot re-pin: the move happens when the resumed driver writes a fresh `status.json`. So the resume's first observable must be that write naming the adopted SHA; if it does not, the start is refused, not hand-patched.
2. **Resume act.** `control.json` is the authority (`enabled=false`, `owner-stop-via-codex`, 19:50:39Z). The resume is that same channel writing `enabled=true`, then the installed launcher (`~/.harness/driver-watch/watch-hidden.vbs` -> `run-watch.py`) starting the watch. Nothing in this lane writes either file.
3. **Interlocks before the first tick.** Shim must verify as `match` (`shim_sha` = `shim_expected_sha` = `8c415cf2…` today); the pin-refresh guard must not be firing (its last refusals named suite pids against branch heads, correctly); the registry prompt for the first lane must resolve (that is what #971 fixed — `registry_stem_for`).
4. **Lane relaunch order.** Workspace Audit `742ec55d` (baseline census first, c.7374689194) and the Commission successor `680847c3` (its queue is this Gate Two work, c.7374689706) stand up first; then the burndown lanes one at a time under the pin, each with its adoption echo and a model read-back from the launching seat's Desktop.

### Boundary

Everything above is prepared. **Nothing is resumed, no lane is relaunched, no dispatch runs, and the canary authorization is the owner's.** A WebUI availability read is never pool fact; Desktop governs, and both stand-up blocks carry their model read-back as the launching seat's Desktop act rather than a claim from here.
