Two delivery guards ended a duty instead of finishing it, both measured on the pinned driver on 2026-12-03.

**Composer re-anchor.** `state/hold/dyn-7305558847-918dad1a.json` records `reason: parked: deliver: BLOCKED: composer changed between verification and send`, `attempts: 7`, `cap: 5`, `held_at: 2026-12-03T20:37:19Z`. The pre-send guard is right to refuse a composer it has not verified; ending the duty there spent the whole cap on a staged, ours-only draft. The send step now re-anchors: bounded, it reads the composer again, re-verifies the staged draft on the fresh frame (`verify_draft`, the existing verification act), recomputes the send region and arrow point, and sends on the frame it verified. A lane that keeps changing still ends in the exact original refusal. An unchanged composer takes the original path unchanged.

**Claim renewal.** `state/claim/dyn-7387170261-2ae32937.json`: `state: claimed`, `attempts: 1`, `claimed_at: 2026-12-03T20:42:51Z`, `expires_at: 2026-12-03T20:57:51Z`, and no `attempts/dyn-7387170261-2ae32937-*` directory, no receipt, no verdict. The 900 s lease measured the ack and receipt writes in front of the run instead of the run. `Store.renew` extends a **live** lease from the moment it is renewed, and the launch path renews at the run's own start; a lapsed claim is not resurrected, so the at-most-once claim is never quietly re-issued.

Tests: `tests/test_send_composer_reanchor.py` (changed composer re-anchored and delivered; lane that keeps changing keeps the original refusal; the bound holds; unchanged composer unchanged) and `tests/test_claim_renewal.py` (renewal keeps the claim past the original TTL; without renewal the measured lapse repeats; a lapsed claim is not resurrected; the holder keeps the claim).

**Head SHA:** `ca6f9972984fe268fea3d7b119c4c32c6b3cdf5b`

**Verification at that head**
- Rail (CircleCI commit statuses, read individually at the exact head): **17/17 success**, zero non-success.
- Hermetic step reproduced locally: `python -W error::ResourceWarning -m unittest discover -s tests` → `Ran 9173 tests, OK (skipped=89)`, exit 0.
- Focused suites: `test_send_composer_reanchor`, `test_claim_renewal`, `test_claim_exhaustion` → 20 OK on CPython 3.14.6 and 20 OK on CPython 3.9.25; `tests.test_architecture` 9 OK on both.
- `ruff check harness tests examples/oc_handoff driver_core` → All checks passed.
- Cold five-function census at this head: 5 functions, 5 clean, 0 dirty.
