"""Measure warm control pixels on a captured frame.

Reports the calibrated 1800x1131 rectangle, the ratio-scaled rectangle, and a
coarse map of warm cells so the real control location is read, not guessed.
"""
import sys
from PIL import Image

path = sys.argv[1]
frame = Image.open(path).convert("RGB")
width, height = frame.size
print("size", width, height)


def warm_count(box):
    x0, y0, x1, y1 = box
    raw = frame.crop(box).tobytes()
    return sum(1 for i in range(0, len(raw), 3)
               if raw[i] - raw[i + 2] >= 40 and raw[i] >= 150 and raw[i + 1] < 140)


CAL = (1080, 1010, 1240, 1090)
sx, sy = width / 1800.0, height / 1131.0
SCALED = (round(CAL[0] * sx), round(CAL[1] * sy),
          round(CAL[2] * sx), round(CAL[3] * sy))
print("calibrated", CAL, "warm", warm_count(CAL))
print("scaled", SCALED, "warm", warm_count(SCALED))

# Coarse map: 40x40 cells across the bottom third, warm counts over 40.
cell = 40
rows = []
for y in range(int(height * 0.72) // cell * cell, height - cell, cell):
    for x in range(0, width - cell, cell):
        n = warm_count((x, y, x + cell, y + cell))
        if n >= 60:
            rows.append((n, x, y))
rows.sort(reverse=True)
print("top warm cells (count, x, y):")
for n, x, y in rows[:20]:
    print(f"  {n:5d}  ({x:4d},{y:4d})-({x + cell:4d},{y + cell:4d})")
