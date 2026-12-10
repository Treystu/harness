## GATE REQUEST — PR #977 at `c2fd75c6`: the reload/reopen cure, from the failing run's own frame

PR #977, head **`c2fd75c6e77ad154f46cc54e63fb9ce0e18563dc`**, base `main` **`94f1b3dc`**. This is item c.7386262690: the defect that parks every delivery after `#974`.

### Rail at this exact head

**17 contexts, 17 success, 0 pending, 0 failure.**

### The cause, measured from the run's own artifacts

Attempt `C:/Users/SCM/AppData/Local/harness-freebuff-runner/attempts/dyn-7266893401-315608d2-2026-12-03T184317Z/`:

- `deliver/prepare-reload-detect.png` (1800x1131): tab strip reads `Lane 1`, sidebar row `Lane 1` is the selected one, the lane's conversation is on screen, composer empty because prepare had not staged the draft. **The lane was open.**
- `deliver/driver.jsonl`: seq 15 that capture; seq 17 `escalation prepare-reload` ("the renderer reloaded onto a new chat"); seq 45 and seq 145 `unproven-selection` after clicking `Lane 1` twice; seq 150 the refusal everyone has been reading.

`reloaded()` read the composer's placeholder from `(640, 930)-(1300, 1000)`; the same run's audit measures the prompt line at y 971-1018 (seq 2/3/148), so that crop reaches the placeholder **every healthy window draws before a draft exists**. An empty composer was read as a reload; the reopen then needed a selection proof this theme never paints, and refused by name.

### The cure

- `reloaded()` reads only the app's new-chat greeting (`RELOAD_GREETING_REGION`). The placeholder is not reload evidence on any geometry.
- `reestablish_if_reloaded()` proves the open session from the transcript pane's own title (`open_tab_matches`) and re-anchors the draft when that lane is already open, instead of a pick that cannot be proven.
- The refusal is untouched for a genuine reload of a lane that is not open; the new test asserts that exact message, so this cannot hide the raise.

### Verification at this head

- `tests/test_reload_detector.py` (new, fixture-derived): the canary frame is not a reload; the retired crop provably overlaps the measured prompt band; the greeting still is a reload; an open lane re-anchors with no click; a closed lane is navigated; an unreachable lane raises the original message verbatim.
- Focused suites: **94 passed** on CPython 3.14.6, **94 tests OK** on CPython 3.9.25.
- Driver-core census package (`tests/test_driver_core`): **907 passed, 4 skipped, 189 subtests passed**.
- Full local suite at this head: log `~/.harness/worktrees/manifest/tmp/logs/suite-reload.log`.

### Why this now matters immediately

The bus gained a fresh duty at 18:56:29Z: **`LAUNCH-CANARY-2026-12-03-SCMA`** on #844 — deliver the STATUS-receipt line to SCMessenger Lane A. The driver is pinned at `dacff395`, claimed that duty, and will park on this exact defect until this cure lands. Authorizing `c2fd75c6` is what lets that delivery complete.

### Ask

Authorize `c2fd75c6` on this 17/17 rail, or name the hold. A head move voids it.
