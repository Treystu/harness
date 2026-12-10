## What this PR cures

The governing order is #295 c.7266405738 (FRESH RCA + ITERATION ORDER). This PR closes R1, R3, R4, R5 and R6 at the cause, with pinned tests; R2's drain is verified (below), R7 is the STATUS this PR's merge enables, and R10 stays closed (shim adoption, #905).

**Head SHA:** `5ef5f591c0d0a9d936bdbfddad47bdf63e952b6f`

### STEP 1 - drain (verified, no code)
`dyn-7263199512-315608d2` is terminal HELD in the C1 store (`state/hold/…`: attempts 5, cap 5, fingerprint `ui-unreadable:lane-in-turn`, mirror comment 7267614626). Last claim/ack cycle on it: 02:05:09Z; terminal hold filed 03:07:59Z; nothing since. #844 has zero claim cycles since 06:30Z (11 comments in the window, all heartbeat/restart-log, `0 claimable`). Zero claim cycles for >5 h.

### R1 - ad-surface misread (the delivery blocker)
The live log at 00:55:16Z-01:01:53Z names it: `composer-clear-refused: … ('Log in with Bitbl Skills By logging in or signing')` - the client's Sponsored card read as composer text, which select-all+delete can never clear.
- The input read is now anchored: `locate_input_band` derives the band from the composer's own prompt line (or its control row when a draft hides it), clipped to the card's right edge, and it never grows above the anchor.
- Every composer read (surface preflight, composer-written, clear read-back, send identity, foreign-draft send) goes through `input_text_region`; the stored rectangle is only a card-clipped fallback, recorded as `source="unlocated"`.
- `AD_SURFACE` is its own refusal class (`refusal_class` on `UIUnreadable` and `failure.json`), distinct from `FOREIGN_TEXT` (`composer-not-empty`) and `PANEL_BLEED`; an unlocatable input refuses as `input-unlocated` / `MISREAD` instead of being sampled.
- Pinned tests: `tests/test_surface_preflight.py::AdSurfaceIsolationTests` (band never starts above the anchor; control-row fallback below the ad; stored rectangle clipped; ad copy classified `ad-surface`; the real `measure_surface` read never sees the ad row; unlocatable input refused) and `RefusalTaxonomyTests` (AD_SURFACE vs FOREIGN_TEXT).

### R3 - dual claimants
`windows_freebuff_runner.store_claim_state` reads the same C1 lease the watch takes: a terminal HELD or a live lease held by a different dispatch refuses the run, named in `runner.jsonl` (`store-claim-refused`). The watch path already gates on `ClaimGate.acquire`.

### R4 - pin churn mid-dispatch
`refresh_runtime_pin` now refuses to adopt a new pin while another duty's lease is live (`Store.live_claims`, `deploy_frozen`); the claim's own lease is excluded, so a tick may adopt at its own boundary. A freeze is recorded in `pin-refresh.log`.

### R5 - unRCA'd driver exit (01:17:26Z, pin 43e747e0)
Evidence: `attempts/dyn-7263199512-315608d2-2026-11-30T011740Z/runner.jsonl` - result `parked: deliver: driver exited unsuccessfully`; the child's `driver.jsonl` ends at `session-list-1-0` (01:17:24.98Z) and it exited ~1 s later with **empty stdout and stderr**. No Application Error/WER record for the window; the occurrence is unique across the attempts store.
- The silent exit is now named from rc + phase + the child's own last audit step, and filed as `driver-exit.json`.
- The dispatch's top-level handler catches anything outside its handled tuple, prints `BLOCKED: uncaught <Type>: …` on stdout and writes the traceback to stderr (rc 2), so no future instance can be silent.
- Pinned tests: `SilentDriverExitTests` (last step read, named message, receipt, missing audit named, uncaught class named).

### R6 - filing churn
`issue_comment` suppresses an identical filing inside the hour and counts it in `filed-suppressed.jsonl`; a failed post is never recorded, so nothing is suppressed as if it had been made.

## Verification

- `python -W error::ResourceWarning -m unittest tests.test_surface_preflight tests.test_freebuff_restart_reliability tests.test_freebuff_phase_budget`: **118 tests, OK**.
- `tests.test_freebuff_watch`: **170 tests, OK**; `tests.test_freebuff_navigation tests.test_freebuff_send_route tests.test_surface_preflight …`: **451 tests, OK**.
- Ruff clean on every touched file.
- Full suite (`unittest discover -s tests`) is running on this exact head; result will be posted as a comment before merge.
- The live proof (pre-fix refusal named, post-fix adoption on the deployed pin) lands after the boundary deploy, per the iteration order; this PR does not claim RUNNING or CONFIRMED.

Not claimed: no delivery attempt was made while R1 was unlanded. R7's STATUS is posted at the turn boundary after the deploy.
