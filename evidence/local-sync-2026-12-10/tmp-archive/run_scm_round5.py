"""Re-run SCMessenger structured-claims audits with absolute --out paths.

Reads claims/source from the SCMessenger working tree (read-only) and writes
results under Harness/audits/scmessenger/round5/.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

HARNESS = r"C:\Users\SCM\Documents\GitHub\Harness"
SCM = r"C:\Users\SCM\Documents\GitHub\SCMessenger"
CLAIMS = os.path.join(SCM, "scmessenger_audit", "claims")
SOURCE = os.path.join(SCM, "scmessenger_audit", "source")
OUTDIR = os.path.join(HARNESS, "audits", "scmessenger", "round5")
PY = sys.executable or "python"


def main(only=None):
    os.makedirs(OUTDIR, exist_ok=True)
    names = sorted(f[:-5] for f in os.listdir(CLAIMS) if f.endswith(".json"))
    if only:
        names = [n for n in names if any(o in n for o in only)]
    summary = []
    for name in names:
        claims = os.path.join(CLAIMS, name + ".json")
        source = os.path.join(SOURCE, name + ".txt")
        out = os.path.join(OUTDIR, name + ".json")
        if not os.path.isfile(source):
            print(f"SKIP {name}: missing source")
            continue
        cmd = [
            PY, "-m", "harness.cli", "verify",
            "--claims-file", claims,
            "--source-file", source,
            "--converge",
            "--max-tokens", "4096",
            "--max-cost", "0.02",
            "--task-id", f"round5_{name}",
            "--out", out,
        ]
        print(f"=== {name} ===", flush=True)
        t0 = time.time()
        p = subprocess.run(cmd, cwd=HARNESS, capture_output=True, text=True, timeout=600)
        elapsed = time.time() - t0
        row = {
            "name": name,
            "returncode": p.returncode,
            "elapsed": round(elapsed, 1),
            "out_exists": os.path.isfile(out),
            "stderr_tail": (p.stderr or "")[-400:],
        }
        if os.path.isfile(out):
            try:
                with open(out, encoding="utf-8") as f:
                    d = json.load(f)
                conv = (d.get("convergence") or {}).get("specialist") or {}
                cons = d.get("consensus") or {}
                row.update({
                    "actual_cost": d.get("actual_cost"),
                    "verdict": str(d.get("verdict") or "")[:160],
                    "agreement": cons.get("agreement"),
                    "defer": cons.get("defer"),
                    "escalation": (conv.get("escalation") or {}).get("needed"),
                    "claims": {
                        k: (v.get("verdict"), v.get("converged"))
                        for k, v in (conv.get("claims") or {}).items()
                    },
                })
            except Exception as e:
                row["parse_error"] = str(e)
        summary.append(row)
        print(json.dumps({k: row[k] for k in row if k != "stderr_tail"},
                         ensure_ascii=False), flush=True)
    path = os.path.join(OUTDIR, "summary.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(f"WROTE {path} ({len(summary)} runs)")


if __name__ == "__main__":
    main(sys.argv[1:] or None)
