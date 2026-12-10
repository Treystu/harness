## What this is

The reduced delta from #963, carried on #958's cure. #958 has **landed** (`ca7b12b3`, merge of PR #958), so the hold this PR existed for is over: the branch is **merged forward onto current `main` `38a5e129`** (which also carries #968) and **retargeted from `fix/interlock-release-named` to `main`**.

- Previous head: `925abc8c` (base `fix/interlock-release-named`).
- **Current head: `a14fd16e`** — merge commit of `origin/main` `38a5e129` into `fix/dead-tick-paused`.
- Diff against `main` is unchanged in scope: 2 files, +64/−2.

## The defect

With `control.json` `{enabled: true, paused: true}` and a `status.json` `running_tick` record whose pid is dead, `driver_watch_status()` on the pre-fix tree returns `state="tick-died"` — the reader overrides the owner's pause. Reproduced before the fix (1 failure: `'tick-died' != 'paused'`).

## The delta

- `if enabled and not paused and tick_dead` — the pause outranks the tick record; `status_detail` still names the dead pid, so the pause does not hide it.
- Three tests in `DeadTickNegativeControlTests`:
  - a paused watch keeps `paused` and names the dead pid;
  - a settled (`done`) tick with a dead pid is not a dead tick (`tick_alive=None`);
  - a `running_tick` record with no pid is unproven, not dead (`tick_alive=None`).

## Verification at the current head

- `python -m unittest tests.test_laptop_driver_ctl` — **45 tests, OK** at `a14fd16e` (41 at the old head plus 4 the merge-forward brought in).
- `python -m ruff check` on both changed files — **All checks passed**; `compileall` clean.
- **`python audits/self/audit.py` — see the gate-request filing on #295 for the dimension result at this head.** The old head `925abc8c` failed the `audit` leg; the cure now in `main` (#968, home-isolation and watch-timing hermeticity) is in the tree at this head, which is the change expected to clear it.
- CircleCI at `a14fd16e`: see the statuses read individually on this exact commit — the combined status is not evidence, and the GitHub Actions rows are the billing lock.

## Bounds kept

No desktop action, no driver enable, no watcher start. The driver remains owner-stopped (`control.json` `enabled:false`, `updated_by:owner-stop-via-codex`).
