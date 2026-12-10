## GATE REQUEST — PR #981 `cure/reanchor-and-claim-renewal` @ `ca6f9972984fe268fea3d7b119c4c32c6b3cdf5b`

Two delivery guards that ended a duty were cured in harness code; each carries a regression test built from the failure's own artifact.

**Composer re-anchor** — evidence `~/.harness/driver-watch/state/hold/dyn-7305558847-918dad1a.json`: `reason: parked: deliver: BLOCKED: composer changed between verification and send`, `attempts: 7`, `cap: 5`, `held_at: 2026-12-03T20:37:19Z`. `Dispatch.reanchor_composer` reads the composer again, re-verifies the staged draft with the existing `verify_draft`, recomputes the send region and arrow point, and the send proceeds on the frame it verified; a lane that keeps changing still ends in the exact original refusal; an unchanged composer takes the original path byte-for-byte. Test `tests/test_send_composer_reanchor.py` (4 cases).

**Claim renewal** — evidence `~/.harness/driver-watch/state/claim/dyn-7387170261-2ae32937.json`: `state: claimed`, `attempts: 1`, `claimed_at: 2026-12-03T20:42:51Z`, `expires_at: 2026-12-03T20:57:51Z`, no `attempts/dyn-7387170261-2ae32937-*`, no verdict. `Store.renew` extends a *live* lease only, and the launch path renews at the run's own start. Test `tests/test_claim_renewal.py` (6 cases).

**Verification at this head**
- Rail: commit status `state=success`, **17/17 contexts green** (re-read at the time of this request).
- CI's hermetic step reproduced locally: `python -W error::ResourceWarning -m unittest discover -s tests` → **Ran 9173 tests, OK (skipped=89)**, exit 0 (`tmp/logs/full-suite-reanchor-r2.log`).
- Focused suites on both interpreters: 20 tests OK on CPython 3.14.6 and 20 OK on 3.9.25 (`test_send_composer_reanchor`, `test_claim_renewal`, `test_claim_exhaustion`); `tests.test_architecture` 9 OK on both.
- `ruff check harness tests examples/oc_handoff driver_core` → All checks passed.
- Cold five-function census at this head: **5 functions, 5 clean, 0 dirty** (`tmp/gate_two_cold.py --sha ca6f9972…`).

Requesting the ruling to merge. On a green ruling I re-read the head and the rail, merge with `merge_method=merge`, then fast-forward the driver checkout, run the installed task, and read pin adoption back from `status.json`.
