## GATE REQUEST — PR #953 (bind Disk Audit from the app's own selection, not only a visible heading)

Queue position: **item 3** of the ruled order (#966 → #957 → **#953** → #965 → #960). #966 (c.7368323370) and #957 (c.7368181830) are filed separately; this filing claims only #953.

### What is being asked
Merge authorization for **PR #953** at head `7873b06d8b5dff7158a38bd25706e567ab5c4eb4`, base `main` `38a5e129`.

- The PR was `CONFLICTING` against current `main`; it is now merged forward. The conflicts were exactly the two the PR body predicted, because **#951 landed first** and touches the same Disk refusal line.
- Diff against `origin/main`: **2 files, +215/−30** — `scripts/windows_freebuff_dispatch.py`, `tests/test_freebuff_navigation.py`.

### The conflict reconcile, stated because it is a semantic merge
Both sides kept; nothing dropped, no assertion relaxed:
- #953's `_selection_proof` extraction stays the single proof path (heading-less exact title with no rival; bounded read-only highlight walk; fail-closed otherwise).
- #951's `_selection_reading` recording moved **inside** `_selection_proof`, so every proof attempt records the census that decided it — including `census: "unreadable"` for a roster that could not settle, which this branch's loop reaches before its bounded walk.
- The Disk refusal now names **both** readings: the live re-read (`routes=`, `census=`, `headings=`, `lane rows=`, `highlighted=`, `project=`) and the recorded proof reading (`proof reading: …`). #953's test asserts the first family, #951's three tests assert the second, so both stay live in one message.
- All eight tests across the two families are kept.

### Exact-head evidence
- `python -m unittest tests.test_freebuff_navigation` — **207 tests, OK** at `7873b06d`.
- `ruff check` on both changed files — All checks passed; `compileall` clean.
- CircleCI at `7873b06d`: **17/17 contexts success**, read individually per context on that exact commit (Actions rows are the billing lock).

### Bounds kept
No desktop action, no send attempted, no driver enable, no watcher start. The live question this PR's receipt answers — whether the window's selection is this lane — is not decided here; identity is still only ever read from the app's own selected row, and a failed bind is still a refusal that dispatches nothing.

### Requested disposition
Authorize merge at `7873b06d` under the standing lane rules (green rail at the exact head + non-destructive).
