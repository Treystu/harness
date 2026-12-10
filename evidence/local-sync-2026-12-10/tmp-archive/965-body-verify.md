## What this adds

The lane's own probes (status, census, composer measurement) are the only desktop-adjacent code the running work touches. This suite tripwires the desktop entry points those probe families could reach â€” focus activation, window enumeration, capture, input/tab selection and browser hand-off â€” and runs the three probe families against local files and PIL fixtures only:

- `windows_focus.activate_exact`
- `Dispatch.click` / `type_literal` / `open_tab_matches`
- `FreeBuffWindow.discover` / `candidates` / `_visible`
- `WindowsWindowScreen.capture` / `capture_isolated`
- `osal.open_url` and `webbrowser.open`

A probe that switched focus, enumerated a window, captured a frame or picked a tab fails by name; the tripwire's own liveness is asserted so silence means something. The fixture assertions state the exact classification (`surface_reading` â†’ `running`, `control_state` â†’ `running`, card edge 1595, band `(1415, 1032, 1587, 1089)`).

## Evidence

- `python -m unittest tests.test_desktop_containment` â€” **3 tests, OK** at `7cbf31df`.
- CircleCI on `7cbf31df`: **17/17 success** (Actions rows are the billing lock).
- ruff clean; compileall clean.

No production code changes; tests only. No desktop action was taken.

## Head and evidence at this head

Head SHA: `01b5d97a1a22ae1bd0ad843bcf3437a61fd2b424` (base `main` `ae6257b9`, the post-#953 main; merge-forwarded from `f7210df9`).

- Merge-forward: merge tree `e02cc9de` equals the precomputed `git merge-tree ae6257b9 f7210df9` — zero conflict resolution. Authored patch content byte-identical to `f7210df9`'s (176 diff lines, `index` lines excluded).
- `python -m unittest tests.test_desktop_containment` — **3 tests, OK at `01b5d97a`** (re-run at this head).
- CircleCI at `01b5d97a`: the rail restarted at the new head; the per-context read is taken and recorded before any landing.
- Delta: 1 file, `tests/test_desktop_containment.py`, +171/-0. Tests only; no production code.


