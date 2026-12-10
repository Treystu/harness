"""Update #965's containment census assertion to main's 2026-12-02 cure.

The fixture draws the warm control disc *and* a dark up-arrow glyph inside it.
`control_state` was cured on 2026-12-02 (commit in main before `38a5e129`): a
warm control box carrying an up-arrow is the send arrow whatever its colour,
because the warm count alone called every enabled send arrow a running turn.
The test's `"running"` was the pre-cure rule; the cured classifier answers
`("arrow", warm)` for this exact fixture.

The change keeps the warm-only reading assertion (that rule still answers the
default in `surface_reading` when no classifier answer is supplied) and adds the
agreement assertion, so the two can no longer disagree silently.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "tests" / "test_desktop_containment.py"
text = path.read_text(encoding="utf-8")

old = """        self.assertEqual(reading["control"], "running")
        self.assertEqual(control[0], "running")
        self.assertEqual(card_right, 1595)"""
new = """        self.assertEqual(reading["control"], "running")
        # Measured 2026-12-02: this theme paints the send control as a warm disc
        # with a black up-arrow inside it, and the fixture draws that arrow, so
        # the cured classifier names the send arrow rather than a running turn;
        # the warm count alone (this dict's no-classifier default, asserted
        # above) is the rule that called it running. Supplying the classifier's
        # own answer must agree with it.
        self.assertEqual(control[0], "arrow")
        self.assertEqual(surface_reading(frame, "", control=control[0])["control"], "arrow")
        self.assertEqual(card_right, 1595)"""

if old not in text:
    raise SystemExit("anchor not found")
if text.count(old) != 1:
    raise SystemExit("anchor ambiguous")
path.write_text(text.replace(old, new), encoding="utf-8")
print("updated", path)
