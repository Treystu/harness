## The composer's anchors survive an overlay

**Current head: `a0f27cb90b5ac9fa029450e82f62a70f95f0dbd1`** (base `main` `c617fc09`).

Fixes the two canary refusals of 2026-12-03, both of which come from geometry an overlay or a neighbouring pane could take away.

| Run | Refusal | Cause, read from the frame |
|---|---|---|
| `dyn-7266893401-315608d2` 17:14:36Z | `ui-unreadable: input-unlocated` | the pane's white card wins `composer_card_right`'s sample rows (runs ending 1788 / 1678 vs the composer's 1207), so the edge is unmeasurable and `composer_control_box` refused the drawn send disc |
| `dyn-7270028906-2ae32937` 17:05:03Z | `verify-staged-text` 0.42 | the band ran to 1488, past the composer's edge, so the crop carried the ad card and the "Resume mission" toast |

### Changes

- `composer_control_candidate`: the warm, solid, control-sized disc is an anchor on its own, found in the calibrated region (which ends inside the card on every measured layout). `locate_input_band`, `control_state` and `send_region` use it when the edge is unmeasurable.
- Edge semantics unchanged: a run that reaches the frame edge is still not a card edge, and the calibrated rectangle is still the read when no edge is measurable (the legacy-layout test still pins that).
- `up_arrow_glyph` retries with the glyph inset by an eighth when the direct read fails: the disc's own darker bottom edge was widening the glyph box to the whole disc, so every shape test failed and the warm count alone called an idle send arrow a *running* turn. On both canary frames and the 2026-11-29 legacy capture the inset read returns the black up-arrow at `(1172,1064)-(1187,1079)` and the state is `arrow`, not `running` — the misread behind "the requested session is already running; no restart input".
- `matching_lines_band` (pure): the confirmation crop is the union of the OCR lines that carry the staged text, so an overlay above the draft cannot enter the crop. It uses `saw_text`'s own 12-character run standard.
- Fixtures: `tests/fixtures/composer-overlay/` — crops of both runs' own `after-freebuff.png`, reassembled onto a 1800x1131 canvas with the pane's white card restored to its measured place.

### Verification at this head

- `tests/test_composer_overlay_band.py` (new): edge defeat pinned, disc anchor found, locator resolves `control-disc` instead of raising, a frameless stub still refuses by name, staged-line band excludes the overlay.
- `tests/test_live_layout.py`, `tests/test_surface_preflight.py`, `tests/test_desktop_containment.py`: **89 passed** on CPython 3.14.6 and **89 tests OK** on CPython 3.9.25.
- Full suite and the CircleCI rail at this exact head are filed with the gate request.

### One test correction, stated plainly

`test_live_layout.py`'s legacy-capture test previously pinned `("running", 1231)` and `stop_visible` True for that frame. Its own pixels carry the same black up-arrow as the canary frames, so the capture is an idle send arrow and the old expectation encoded the warm-count misread; the test now asserts `arrow` / not-stop with the glyph coordinates quoted. That is a corrected expectation, not a relaxed one.
