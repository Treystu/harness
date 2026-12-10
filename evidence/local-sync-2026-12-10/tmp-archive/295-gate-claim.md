## GATE REQUEST — PR #979 at `66410b6f`: the claim-starvation cure, using the store's own designed lifecycle

PR #979, head **`66410b6f5c09cf50fce83725e61095eeda1404fa`**, base `main` **`89424d25`**. This is item c.7387727687.

### Rail at this exact head

**17 contexts, 17 success, 0 pending, 0 failure** (includes all six hermetic discover legs: ubuntu-latest py3.11/3.13/3.14, ubuntu-22.04 py3.9, macos-latest py3.11, windows-latest py3.11).

### The sanctioned mechanism existed; nothing called it

`scripts/driver_state_store.py` has carried the designed lifecycle since C1: `MAX_ATTEMPTS = 5`, `failed_attempt()` (backoff, then a terminal hold at the cap) and `retry_ready()`. Grep across `scripts/` and `driver_core/` finds **no caller for either**. So every park ran `store_outcome(..., "failed")` -> `ClaimGate.discharge()` -> a receipt and a release, counting nothing.

### The starvation evidence

- `state/claim/dyn-7266893401-315608d2.json`: `state: released`, **`attempts: 38`**, `dispatch: 7266893401`, `expires_at: 2026-12-03T19:33:50Z` — 38 claims against a cap of 5.
- attempt dirs `.../attempts/dyn-7266893401-315608d2-2026-12-03T190906Z`, `T191210Z`, `T191513Z`, `T191857Z` — four more runs of the retired `LAUNCH-ALL-2026-11-29-LANE1`, none of `LAUNCH-CANARY-2026-12-03-SCMA`.

### The fix, as the mechanism is written

- `store_outcome(..., "failed")` now counts through `store.failed_attempt(...)`: below the cap it writes the backoff (`next_attempt_at`) and a fresh TTL; at the cap it leaves the terminal hold and releases the spent lease, so the scan moves on.
- `store_claim()` asks `store.retry_ready(item)` first and refuses by name: `terminal HELD (<fingerprint>): 39/5 attempts spent`, or the backoff. A refused duty is skipped.
- `"deferred"` still is not a failed attempt; `"delivered"` still discharges.

### Verification at this head

- `tests/test_claim_exhaustion.py` (new, from that record and those attempt dirs): the measured 38-attempt record; the next failed park spends the cap (39 >= 5) and leaves the hold with the claim released; the exhausted duty is refused by name with `39/5`; a repeat of one cause is one hold; and the normal path — fresh duty claimed, deferred lease released with no hold, one failure backs off without a hold and gates the next claim, delivered duty claimable again, never-seen duty (the canary's shape) claimable.
- Focused suites (claim_exhaustion, freebuff_watch, driver_state_store, laptop_driver_ctl, reload_detector, composer_overlay_band, surface_preflight): **339 passed** on CPython 3.14.6; **339 tests OK** on 3.9.25. Driver-core census: **907 passed, 4 skipped, 189 subtests**.
- `ruff` over the CI's own scope: clean. Two earlier red rails were mine and are named: an unused-import lint failure, then a platform-dependent assertion in my own test (`_store_refusal` returns False where LOCALAPPDATA is absent) which reddened all six legs; both fixed at this head, and the assertion now reads the hold's own record.

### Ask

Authorize `66410b6f` on this 17/17 rail, or name the hold. A head move voids it.
