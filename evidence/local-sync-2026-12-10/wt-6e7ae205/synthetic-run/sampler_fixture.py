#!/usr/bin/env python3
"""SYNTHETIC sampler fixture — emits its own armed record and advancing samples.

This is test instrumentation, not the host sampler: it exists only to give the
battery opener a live, self-reporting sampler whose output advances.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

outdir = sys.argv[1]
interval = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
pid = os.getpid()
os.makedirs(outdir, exist_ok=True)
out = os.path.join(outdir, "%d-sampler.jsonl" % pid)

with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps({"type": "armed", "pid": pid, "interval_s": interval}) + "\n")
    f.flush()
    i = 0
    while True:
        i += 1
        ts = datetime.now(timezone.utc).isoformat()
        f.write(json.dumps({"type": "sample", "i": i, "ts": ts, "synthetic": True}) + "\n")
        f.flush()
        time.sleep(interval)
