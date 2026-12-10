"""Operator experiment: can the verified focus + backspaces clear our own leftover draft?

Reads the live lane, focuses the editor the way prepare_draft does (placeholder
locate when readable, band centre otherwise), posts enough backspaces for the
draft's own length, and prints the read-back. Run once; it changes only the
draft this channel typed.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import windows_freebuff_dispatch as dispatch  # noqa: E402

out = Path("tmp/clear-leftover")
out.mkdir(parents=True, exist_ok=True)
d = dispatch.Dispatch(out, "operator-clear", thread=dispatch.THREAD, scoped_input=True)
frame = d.frame("clear-leftover")
located = d.locate_placeholder(frame)
band = d.input_text_region(frame, "clear-leftover")
print("placeholder located:", located)
print("band:", band)
before = d.read_lines("clear-leftover-before", frame, band)
print("before:", before)
if located is not None:
    point = located[0]
else:
    left, top, right, bottom = band
    point = [round((left + right) / 2), round((top + bottom) / 2)]
d.act("focus-verified-composer", dispatch.CLICK,
      {"control": f"{d.label} composer", "point": point, "size": list(frame.size)})
time.sleep(0.4)
hit = getattr(d, "composer_renderer", None)
print("composer_renderer:", hit)
if hit is None:
    hog = d.user.GetForegroundWindow()
    print("foreground:", hog, d.user.GetWindowText(hog) if hasattr(d.user, "GetWindowText") else "")
    hit = hog
for _ in range(900):
    d.user.PostMessageW(hit, 0x0100, 0x08, 1)
    d.user.PostMessageW(hit, 0x0101, 0x08, 0xC0000001)
    d.user.PostMessageW(hit, 0x0102, 0x08, 1)
time.sleep(0.6)
frame = d.frame("clear-leftover-after")
after = d.read_lines("clear-leftover-after", frame, band)
empty, text, matched = d.composer_empty_reading(after) if hasattr(d, "composer_empty_reading") else (None, " ".join(after), None)
print("after:", after)
print("empty:", empty, "reading:", text[:160], "placeholder:", matched)
