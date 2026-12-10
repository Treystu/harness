## What this adds

The provider-side console settle (2026-12-02, #295 c.7357126120) resolved **680847c3** to "Driver Manager Unification Commission" under `DriverUnificationVerification`, and 2ae32937 to SCMessenger's session. Until now the Commission had **no pin, project, title or registry stem anywhere in code**, so a duty naming `driver-manager-unification.md` could only resolve through filed evidence.

This PR adds exactly that identity, one entry per table:

- `scripts/windows_freebuff_dispatch.py`: `COMMISSION_THREAD = "680847c3"`, its full UUID in `PINNED_UUIDS`, `PROJECT_OF`, and the console title in `SESSIONS`.
- `scripts/windows_freebuff_watch.py`: `REGISTRY_STEMS["driver-manager-unification"] = COMMISSION_THREAD`.
- `tests/test_commission_identity.py`: pins the UUID/project/title/stem.

It deliberately does **not** relabel 2ae32937: the local roster the dispatcher has driven since 2026-12-01 still reads "Driver Manager UnV" under `DriverUnificationVerification`, which contradicts the console. That relabel needs a known-present bind proof, so it stays on the #960 list rather than being guessed here.

## Evidence

Head SHA: `180ea0c1c6e9c6af746bca83c9672c4bdb5d858a` (base `main` `08ff63aa`; merge-forwarded from `1faa91b0`).

- `python -m unittest tests.test_commission_identity tests.test_freebuff_navigation` — **204 tests (2 identity + 202 navigation), OK at `180ea0c1`** — re-run at this head, not carried over.
- CircleCI on `180ea0c1`: **17/17 success**, read individually per context by me, zero non-success.
- Delta: 3 files, +48/-1.
- `tests.test_freebuff_watch` has one local failure (`test_a_refused_tick_files_the_reason_instead_of_going_silent`) that reproduces on a clean `origin/main` worktree; not caused by this change.
- ruff clean on both changed files and the new test.

No desktop action, no merge, no pin write. The owner stop is unchanged.


