import json, sys
from pathlib import Path
from PIL import Image
from scripts import windows_freebuff_dispatch as d

img = Image.open(sys.argv[1]).convert("RGB")
out = Path("tmp/r1-live-out-local")
disp = d.Dispatch(out, "proof-only", thread=d.THREAD)
lines = disp.read_line_boxes("r1-geometry", img, (600, 860, 1300, 1120), scale=3)
for line in lines:
    print(list(line["box"]), repr(line["text"]))
