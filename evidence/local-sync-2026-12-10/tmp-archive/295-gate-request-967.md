## GATE REQUEST — PR #967 (the Commission is its own session, not SCMessenger's)

Queue item **5, first half** (#960's identity half), as the seat directed in c.7368512099: "#967 lands first — it is currently BEHIND main at 1faa91b0; its gate request comes to this seat after merge-forward, with exact-head evidence, like the others."

### What is being asked
Merge authorization for **PR #967** at head `180ea0c1c6e9c6af746bca83c9672c4bdb5d858a`, base `main` `24a467e6` (post-#966).

- Diff against `origin/main`: **3 files, +48/−1** — `scripts/windows_freebuff_dispatch.py` (`COMMISSION_THREAD = "680847c3"`, its full UUID in `PINNED_UUIDS`, `PROJECT_OF`, the console title in `SESSIONS`), `scripts/windows_freebuff_watch.py` (`REGISTRY_STEMS["driver-manager-unification"] = COMMISSION_THREAD`), `tests/test_commission_identity.py`.
- It deliberately does **not** relabel `2ae32937`, which stays SCMessenger's session.
- Local at this head: `tests.test_commission_identity` **2 tests OK**; `ruff check` on all three files clean.

### Rail: 16/17, one red leg — stated, not waived
At `180ea0c1`: 16 contexts success, and **`ci/circleci: hermetic suite (ubuntu-latest, py3.13)` FAILED**. No other red.

Why this reads as a flake and not a code verdict, on primary reads only:
- `1faa91b0` (this PR's head before the merge-forward, i.e. the same delta) — **py3.13 success** at 2026-12-02T21:27:20Z.
- `24a467e6` (current `main`, the other parent) — **py3.13 success** at 2026-12-03T05:23:47Z.
- The merge commit adds no code of its own: both parents are green on the exact context that failed.

That is an inference from the rail, not a re-run: **this lane has no CircleCI CLI and no token on this host, so it cannot re-run the job or read the job log**, and it will not describe the failure's cause without that read. The job URL is on the PR's checks.

### Requested disposition
Either (a) re-run `hermetic suite (ubuntu-latest, py3.13)` at `180ea0c1` and, if green, authorize merge there; or (b) rule on the parents-green evidence above. This lane will not merge on a red leg.

### Bounds
No desktop action, no driver enable, no watcher start. Driver remains owner-stopped.
