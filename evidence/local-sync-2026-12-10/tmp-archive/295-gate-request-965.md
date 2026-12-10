## GATE REQUEST — PR #965 (driver probes leave focus and tab selection alone)

Queue position: **item 4** of the ruled order (#966 → #957 → #953 → **#965** → #960). The other three are filed separately (c.7368323370, c.7368181830, c.7368335742); this filing claims only #965.

### What is being asked
Merge authorization for **PR #965** at head `dd0329f384e98d47ea85349da71e3f04b221bf64`, base `main` `38a5e129`.

- Diff against `origin/main`: **1 file, tests only** — `tests/test_desktop_containment.py` (+164 at the original head; net +171/−1 after the merge-forward).
- Test-only: no production code changes, no desktop entry point touched.

### The merge-forward found a real interaction, and it is fixed here
The branch was `BEHIND`. After merging current `main`, **every hermetic leg failed**, reproduced locally: `control_state(frame)` on the suite's own fixture returned `('arrow', 850)` while the test asserted `"running"`.

Cause, read from the tree, not guessed: the fixture draws the warm control disc **and** a dark up-arrow glyph inside it (`_fixture_frame` paints the glyph). `main` cured `control_state` on 2026-12-02 — a warm control box carrying an up-arrow is the **send arrow** whatever its colour, because the warm count alone called every enabled send arrow a running turn and refused surfaces holding a draft as `lane-in-turn`. The test still encoded the pre-cure answer, so the fixture is an arrow and `"running"` was the stale expectation.

The fix updates the assertion to the cured classification and **adds** an agreement assertion, so the two reads can no longer diverge silently:

- `surface_reading(frame, "")["control"] == "running"` — kept: that dict's no-classifier default is still the warm-count rule.
- `control_state(frame)[0] == "arrow"` — the cured classification for this fixture.
- `surface_reading(frame, "", control=control[0])["control"] == "arrow"` — new: the caller-supplied classifier answer must agree.

No assertion was relaxed; one was added. The tripwire assertions (`wire.hits == []`, the live-capture negative control) are unchanged.

### Exact-head evidence
- `python -m unittest tests.test_desktop_containment` — **3 tests, OK** at `dd0329f3`; `ruff check` clean.
- The failure reproduced at `f7fa8940` on every hermetic leg (`'arrow' != 'running'`) and is gone at `dd0329f3`.
- CircleCI at `dd0329f3`: statuses read individually per context on that exact commit — **see the rail on the PR**; the Actions rows are the billing lock.

### Bounds kept
No production code changed; no desktop action taken; no driver enable or watcher start.
