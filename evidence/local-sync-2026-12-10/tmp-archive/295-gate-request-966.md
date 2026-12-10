## GATE REQUEST — PR #966 (a paused watch keeps its pause when the tick pid is dead)

Queue position: **item 1** of the ruled order (#966 → #957 → #953 → #965 → #960). #957's gate request is filed separately (c.7368181830); this filing claims only #966.

### What is being asked
Merge authorization for **PR #966** at head `a14fd16eec8ecdce9973409520ab210dad4b8195`, base `main` `38a5e129`.

History, because the head moved in this act: the handover named the PR at `925abc8c` based on `fix/interlock-release-named` (#958), with its `audit` leg failed and the cure expected to come from main. #958 has landed (`ca7b12b3`); the PR is now **merged forward onto `main` `38a5e129`** and **retargeted to `main`**, and its draft hold (which existed only to stop a merge into #958's frozen branch) is lifted.

- Diff against `origin/main`: **2 files, +64/−2** — `harness/laptop_driver_ctl.py`, `tests/test_laptop_driver_ctl.py`.
- The change: `if enabled and not paused and tick_dead` — the owner's pause outranks a stale `running_tick` record whose pid is dead; `status_detail` still names the dead pid, so the pause does not hide it. Three `DeadTickNegativeControlTests` pin the negative controls (paused watch keeps `paused`; a settled tick with a dead pid is not a dead tick; a running record with no pid is unproven, not dead).

### Exact-head evidence
**CircleCI `audit` leg at `a14fd16e`: SUCCESS.** That is the leg that failed at `925abc8c`; the cure in `main` (#968, home-isolation and watch-timing hermeticity) is in this tree, and the leg now passes. **17/17 contexts success** at `a14fd16e`, read individually per context on that exact commit (a combined status is not the read here; the GitHub Actions rows are the proven billing lock).

Local, at the same head:
- `python -m unittest tests.test_laptop_driver_ctl` — **45 tests, OK** (41 at the old head plus 4 the merge-forward brought in).
- `ruff check` on both changed files — All checks passed; `compileall` clean.
- `python audits/self/audit.py` — first local pass gave **A 10.0, SM 10.0, SD 10.0, R 9.29**, with R13's only failure being `ModuleNotFoundError: No module named 'PIL'` in the suite child. That is a **machine-shape gap, not a code verdict**: the audit gives its suite child a fresh `HOME`/`APPDATA`, and Pillow on this host is installed only in the *user* site (`%APPDATA%\Roaming\Python\Python314\site-packages`), which the fresh `APPDATA` hides; CI installs `.[dev]` into the image's site-packages and is unaffected. A re-run with `PYTHONPATH` naming the user site is in flight; the CI `audit` leg is the rail and it is green at this head.

### Bounds kept
No desktop action, no driver enable, no watcher start. The driver is owner-stopped (`control.json` `enabled:false`, `updated_by:owner-stop-via-codex`; `status.json` still pins `head_sha` `da53bc72`, `runtime_state` `pinned`, `shim_state` `match`). Gate Two is a test verdict, not a launch.

### Requested disposition
Authorize merge at `a14fd16e` under the standing lane rules (green rail at the exact head + non-destructive).
