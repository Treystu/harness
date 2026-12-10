"""Convene the Harness Board via the ONE verify owner (service.run_verify).

The CLI `verify --panel` flag is currently dead (DF-CLI-2), so the Board seats
its 5 panelists through the library entry point the CLI/MCP/web share.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.getcwd())
os.environ["HARNESS_USE_FREE"] = "false"

from harness.config import load_settings  # noqa: E402
from harness.service import run_verify  # noqa: E402

PANEL = ["deepseek/deepseek-v4.1-flash", "inclusionai/ling-3.0-flash",
         "openai/gpt-5-mini", "google/gemini-3.8-flash", "openai/gpt-4o-mini"]
JUDGE = "z-ai/glm-5.3-flash"
here = os.path.join("tmp", "claude", "bod")
settings = load_settings()
summary = []
for i in range(1, 7):
    prompt = open(os.path.join(here, f"r{i}.txt"), encoding="utf-8").read()
    res = run_verify(settings, prompt=prompt, panel=list(PANEL), max_panelists=5,
                     judge=JUDGE, max_cost=0.10, task_id=f"bod-2026-09-22-r{i}")
    with open(os.path.join(here, f"board-r{i}.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=2, default=str)
    votes = []
    for p in res.get("panel_results", []):
        m = re.search(r"VOTE:\s*(APPROVE|REJECT)", p.get("content", ""), re.I)
        votes.append({"model": p.get("model"), "vote": m.group(1).upper() if m else "UNKNOWN",
                      "reason": p.get("content", "")[:240]})
    js = str(res.get("judge_synthesis", ""))
    head = js[:240]
    judge = "REJECT" if re.search(r"REJECT", head, re.I) else ("APPROVE" if re.search(r"APPROVE", head, re.I) else "UNKNOWN")
    n = len(votes)
    approve = sum(v["vote"] == "APPROVE" for v in votes)
    if n < 5 or any(v["vote"] == "UNKNOWN" for v in votes):
        outcome = "DEFERRED"
    elif approve == 5 and judge == "APPROVE":
        outcome = "APPROVED"
    else:
        outcome = "REJECTED"
    cost = sum(float(p.get("cost") or 0) for p in res.get("panel_results", []))
    summary.append({"r": i, "outcome": outcome, "votes": f"{approve}/{n}", "judge": judge,
                    "panel_cost_usd": round(cost, 6), "failures": len(res.get("panel_failures", [])),
                    "dissent": [v for v in votes if v["vote"] != "APPROVE"]})
    print(json.dumps(summary[-1]))
json.dump(summary, open(os.path.join(here, "board-summary.json"), "w", encoding="utf-8"), indent=2)
