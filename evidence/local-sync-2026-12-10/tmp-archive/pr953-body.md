## The park

Dispatch `7270029324` parked `deliver` three times with one sentence:

```
parked: deliver: BLOCKED: Disk Audit (f90f01e9) could not be bound to the active session
```

The lane's identity proof has one channel on this window: Chromium publishes no
accessibility route here (documented and re-measured 2026-11-24), so
`verify_lane` falls to `selected_exact_session` - the app's own highlighted
sidebar row. That proof required a **readable project heading above the row**:
a candidate only counted when `project_of_row(rows, candidate) == self.project`.

## Root cause: a code defect, not an absent session

The heading can be outside the frame while the selected row is visible. That is
already measured and already cured elsewhere in this file: `selected_label_matches`
carries `_no_rival_for_name` for exactly this shape (2026-11-27,
`dyn-7226817360`: the probe read `Ra Lane 2` with no heading, and the open lane
was refused twice). The Disk Audit branch never got that cure, so the same
reading refused a lane that was open and selected.

Reproduced hermetically from the recorded geometry (the measured 2026-11-23
sidebar in `tests/test_freebuff_navigation.py::live_sidebar`, which puts
`Disk Audit` under `B GitHub`; the dead route tree; the fixed solver):

| Case | Before | After |
|---|---|---|
| heading outside the frame, app selection is `Ra Disk Audit` | `BLOCKED: ... could not be bound to the active session` | bound, `source="heading outside the frame; no rival row carries this name"` |
| list scrolled away from the open lane | blocked | bound by one bounded read-only walk, `source="bounded highlight walk"` |
| no selection anywhere in the list | blocked | blocked, and the refusal names every reading |
| heading visible (control) | bound | bound |
| two same-named rows, no heading | blocked | blocked (rival refuses) |
| selection under another project | blocked | blocked |

The first row is the live string, byte for byte, before the change.

## The cure

`selected_exact_session` now proves the lane three ways, all of them the app's
own rendered selection and all fail-closed:

1. the lowest exact title under its project heading (unchanged);
2. a heading-less exact title, accepted only when no rival row in the frame
   carries the name - the measured rule `selected_label_matches` already uses;
3. when the in-frame census cannot see the selection at all, one bounded
   read-only walk of the project list (`find_highlighted_row`, already used by
   the open path). A walk that finds nothing refuses.

Identity is never inferred from the LevelDB UUID hit or from the word `Disk`;
those still only corroborate a selection that was positively read. A failed bind
is still a refusal, never a success, and no input is dispatched on it.

## The refusal now names its reading

`disk_bind_reading()` reads one settled census and states routes, census size,
headings, lane rows, the highlighted row and the project, and mirrors the same
reading into the audit trail. The live refusal becomes, for example:

```
Disk Audit (f90f01e9) could not be bound to the active session: routes=0, census=2 rows,
headings=['SCMessenger'], lane rows=[], highlighted=None, project='GitHub'
```

It never raises and never decides anything, so it can only make a refusal more
diagnostic, never change the verdict.

## Verification

- `tests.test_freebuff_navigation`: **204 tests OK** (5 new).
- `tests.test_freebuff_watch`, `test_civicscope_identity`, `test_bystander_tolerance`: **189 OK**.
- `tests.test_freebuff_send_route`, `test_meta_lane`, `test_surface_preflight`: **110 OK**.
- `ruff check` on both changed files: **All checks passed**.
- `compileall` on both changed files: clean.

Each new test was run against the weakened fix and each bites for its own
assertion (harness restored the file byte-for-byte afterwards, restored suite
`rc=0`):

| Weakening | Test | Result |
|---|---|---|
| heading-less rule disabled | `test_disk_audit_binds_its_open_lane_when_the_heading_is_out_of_frame` | fails (AssertionError) |
| bounded walk disabled | `test_disk_audit_bind_walks_to_the_selection_before_refusing` | fails (AssertionError) |
| rival check disabled | `test_a_heading_less_bind_with_a_rival_title_is_still_refused` | fails (AssertionError) |
| bare refusal message restored | `test_disk_audit_refusal_names_every_reading_and_sends_nothing` | fails (AssertionError) |
| heading comparison relaxed | `test_the_disk_selection_under_another_project_is_still_refused` | fails (AssertionError) |

## Bounds kept

- No desktop interaction and no active-session dependence: every reproduction
  and every test is hermetic.
- No send was attempted and none can be attempted from here; whether the live
  window's selection is this lane is exactly what the new receipt will name.
- `#950` and `#951` untouched. This branch is off published `main` (`596931af`).
  Note for whoever merges: if `#951` lands first, its `selection_reading()`
  instrumentation and this branch's `disk_bind_reading()` touch the same Disk
  refusal line; the second to land needs a one-line reconcile.
- Live pin: `596931af` (`runtime_state=pinned`, `shim_state=match`), unchanged by
  this branch.

## What is still open

The driver cannot reach `DELIVERED` from this environment: a real send needs the
interactive desktop, which this task forbids touching. What this PR does is
remove the false refusal and make any remaining refusal name the exact failed
reading, so the next live deliver either binds and sends or parks with a
diagnosis instead of `could not be bound`.

CI: 17/17 contexts success at `093c7c4e`, read individually on that commit
(`gh api .../statuses`, grouped by context) - not a combined status.

Head SHA: `765e636b55fc36d25cc0d428be4b00e2a49f3f7f` (merge-forwarded; base `main` `08ff63aa`)


## Update — merged forward onto current `main`, conflict reconciled

Head SHA: **`765e636b55fc36d25cc0d428be4b00e2a49f3f7f`** (base `main` `08ff63aa`).

The branch was **BEHIND** and `CONFLICTING` against `main` `38a5e129`. The merge-forward conflicted in exactly the two places this body predicted (`scripts/windows_freebuff_dispatch.py`, `tests/test_freebuff_navigation.py`), because #951 landed first and touches the same Disk refusal line.

**Reconcile, both sides kept, nothing dropped:**

- This branch's `_selection_proof` extraction is kept as the one proof path.
- #951's `_selection_reading` recording is kept and now lives **inside** `_selection_proof`, so the census that decided a proof is recorded for every attempt (including `census: "unreadable"` on a roster that could not settle, which this branch's loop reaches before its bounded walk).
- The Disk refusal now names **both** readings: the live re-read (`routes=`, `census=`, `headings=`, `lane rows=`, `highlighted=`, `project=`) and the recorded proof reading (`proof reading: ...`). Both test families assert into the same message, so neither can regress silently.
- All of #951's three tests and this branch's five tests are kept; none were relaxed.

**Verification at head `765e636b` (merge-forwarded onto #957's landing `08ff63aa`):**

- `python -m unittest tests.test_freebuff_navigation` — **OK at `765e636b`** (re-run on the merge-forwarded head, not carried over).
- Merge-forward needed **zero conflict resolution**: its tree is byte-identical to the tree `git merge-tree 08ff63aa bd6af243` produced before the merge, so the delta in this body is exactly the delta under review.
- `ruff check` on both changed files — All checks passed; `compileall` clean.
- CircleCI: 17/17 contexts success was read per context at `7873b06d`; the rail at `765e636b` is running (9 success / 8 pending / 0 failures at the time of this refresh) and the merge decision waits on its completed read.

Diff against `origin/main`: 2 files, +215/−30. No desktop action; no send attempted.


## Update — merge-forwarded onto `main` `08ff63aa` (#957's landing)

Head is now **`765e636b55fc36d25cc0d428be4b00e2a49f3f7f`**; parents `bd6af243` (the head the gate authorized) and `08ff63aa`. The merge was mechanical: result tree `f26e99fd` equals the tree a pre-computed `git merge-tree 08ff63aa bd6af243` produced beforehand, so this needed no reconcile and no line of this PR's delta changed. Only #957's already-landed content arrived with it.

Landing order for the remaining queue is binding (`#965` then `#967`); #953 goes first.
