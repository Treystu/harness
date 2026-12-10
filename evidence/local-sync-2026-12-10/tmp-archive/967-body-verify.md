## What this adds

The provider-side console settle (2026-12-02, #295 c.7357126120) resolved **680847c3** to "Driver Manager Unification Commission" under `DriverUnificationVerification`, and 2ae32937 to SCMessenger's session. Until now the Commission had **no pin, project, title or registry stem anywhere in code**, so a duty naming `driver-manager-unification.md` could only resolve through filed evidence.

This PR adds exactly that identity, one entry per table:

- `scripts/windows_freebuff_dispatch.py`: `COMMISSION_THREAD = "680847c3"`, its full UUID in `PINNED_UUIDS`, `PROJECT_OF`, and the console title in `SESSIONS`.
- `scripts/windows_freebuff_watch.py`: `REGISTRY_STEMS["driver-manager-unification"] = COMMISSION_THREAD`.
- `tests/test_commission_identity.py`: pins the UUID/project/title/stem.

It deliberately does **not** relabel 2ae32937: the local roster the dispatcher has driven since 2026-12-01 still reads "Driver Manager UnV" under `DriverUnificationVerification`, which contradicts the console. That relabel needs a known-present bind proof, so it stays on the #960 list rather than being guessed here.

## Evidence

Head SHA: `f4b9a2e37f091515d1b67812b73e4b23d2770c0e` (base `main` `bc9e35ff`, the post-#965 main; merge-forwarded from `180ea0c1`).

- Merge-forward: merge tree `cefc3ebb` equals the precomputed `git merge-tree bc9e35ff 180ea0c1` — zero conflict resolution. Authored patch content byte-identical to `180ea0c1`'s (94 diff lines, `index` lines excluded).
- `python -m unittest tests.test_commission_identity` — **2 tests, OK at `f4b9a2e3`** — re-run at this head, not carried over.
- CircleCI on `f4b9a2e3`: the rail restarted at the new head; the per-context read is taken and recorded before any landing.
- Delta against the new base: 3 files, +48/-1.
- `python -m unittest tests.test_freebuff_watch` — **195 tests, OK at `f4b9a2e3`**. The single local failure noted at `180ea0c1` (`test_a_refused_tick_files_the_reason_instead_of_going_silent`) did not reproduce at this head.
- ruff clean on both changed files and the new test.

No desktop action, no merge, no pin write. The owner stop is unchanged.



