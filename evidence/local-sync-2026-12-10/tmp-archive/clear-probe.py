"""Operator probe: does a character reach the live editor, and does Backspace delete?

Posts one 'X' after the verified focus click, reads back, then posts the
backspace key triple ten times and reads again. It touches only the draft this
channel typed (a single character at the caret end).
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import windows_freebuff_dispatch as dispatch  # noqa: E402

out = Path("tmp/clear-probe")
out.mkdir(parents=True, exist_ok=True)
d = dispatch.Dispatch(out, "operator-probe", thread=dispatch.THREAD, scoped_input=True)
frame = d.frame("probe")
band = d.input_text_region(frame, "probe")
left, top, right, bottom = band
point = [round((left + right) / 2), round((top + top + 60) / 2)]
d.act("focus-verified-composer", dispatch.CLICK,
      {"control": f"{d.label} composer", "point": [round((left + right) / 2), top + 30],
       "size": list(frame.size)})
time.sleep(0.4)
hit = d.composer_renderer
print("renderer:", hit, "band:", band)
print("before:", d.read_lines("probe-before", d.frame("probe2"), band))
d.user.PostMessageW(hit, 0x0102, ord("X"), 1)
time.sleep(0.6)
after_x = d.read_lines("probe-x", d.frame("probe3"), band)
print("after X:", after_x)
for _ in range(10):
    d.user.PostMessageW(hit, 0x0100, 0x08, 1)
    d.user.PostMessageW(hit, 0x0101, 0x08, 0xC0000001)
    d.user.PostMessageW(hit, 0x0102, 0x08, 1)
time.sleep(0.6)
print("after backspaces:", d.read_lines("probe-bs", d.frame("probe4"), band))
