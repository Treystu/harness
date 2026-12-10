## GATE REQUEST — PR #974 at `7f219d72`: the locator cure for the two canary refusals

PR #974, head **`7f219d72e51bbba390368af1e0108a3ac1ec0b35`**, base `main` **`be7b23f0`** (merged forward from `a0f27cb9` when PR #973 landed; the gate request names the head that exists now, not the one that did).

Implements the cure the seat commissioned at c.7386501110, with both runs' own frames as the regression fixture.

### Rail at this exact head, read per context

**17 contexts, 17 success, 0 pending, 0 failure.**

### What the cure does, from the frames' own pixels

- `ui-unreadable: input-unlocated` (dyn-7266893401-315608d2, 17:14:36Z): the adjacent pane's white card wins `composer_card_right`'s sample rows (runs ending 1788 / 1678 against the composer's 1207), so the edge is unmeasurable and `composer_control_box` — which requires it — refused the send disc the app had drawn. The disc is now an anchor on its own (`composer_control_candidate`), and `locate_input_band`, `control_state` and `send_region` use it. Edge semantics are unchanged: a run reaching the frame edge is still not a card edge, and the calibrated rectangle remains the read when no edge is measurable (the legacy-layout test still pins it).
- `verify-staged-text` 0.42 (dyn-7270028906-2ae32937, 17:05:03Z): the located band ran to 1488, past the composer's edge, so the crop carried the ad card and the "Resume mission" toast. The confirmation is now asked about the union of the OCR lines that carry the staged text (`matching_lines_band`, pure, `saw_text`'s own 12-character run standard), so the crop is anchored on the text the driver staged.
- Idle send arrow read as a running turn: the disc's own darker bottom edge widened the glyph box to the whole disc, so every shape test failed and warm count alone decided. `up_arrow_glyph` now retries inset by an eighth; on both canary frames and the 2026-11-29 legacy capture it reads the black up-arrow at `(1172,1064)-(1187,1079)` and `control_state` returns `arrow`. That misread is what parked duties with "the requested session is already running; no restart input".

### Verification at this head

- Focused suites (`test_composer_overlay_band` new, `test_live_layout`, `test_surface_preflight`, `test_desktop_containment`): **89 passed** on CPython 3.14.6; **89 tests OK** on CPython 3.9.25.
- Fixtures: `tests/fixtures/composer-overlay/` — crops of both runs' own `after-freebuff.png`, reassembled on a 1800x1131 canvas with the pane's white card restored to its measured place.
- Full local suite at this head: log `~/.harness/worktrees/manifest/tmp/logs/suite-overlay-cure-2.log` (running when this was filed; the rail above is the merge evidence).

### One corrected expectation, stated plainly

`test_live_layout.py`'s legacy-capture test previously pinned `("running", 1231)` and `stop_visible` True. That capture carries the same black up-arrow as the canary frames, so it is an idle send arrow and the old expectation encoded the warm-count misread; the test now asserts `arrow` / not-stop with the glyph coordinates quoted. Corrected, not relaxed.

### Ask

Authorize `7f219d72` on this 17/17 rail, or name the hold. If the head moves, this request is superseded.

### Still open after this landing, named so it is not smuggled in

A **delivered** dispatch still needs (a) oversight's fresh SCMessenger Lane A dispatch on the bus — not present as of 17:46Z, the bus still carrying the retired #7270028906 and the stale LAUNCH-ALL #7266893401 — and (b) the separately-named prepare-logic item (c.7386262690): the driver currently parks with `prepare: the app reloaded and 'Lane 1' could not be re-opened from the project session list`, which this cure does not touch.
