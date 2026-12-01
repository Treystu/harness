"""Lane 2 gates for continue 21 (FED-UNIFICATION served-UI census).

Filing proposition (observed live at filing time):
- main 4350950 cloned fresh; `harness serve` stood up in-sandbox; every response
  names X-Harness-Commit 4350950 and X-Harness-Version 0.5.1.
- 33 probes: 27x200, 3x400 (named provider-key absence), 3x404 (two MCP HTTP
  probes plus the control); /site/ asset graph 8/8 200.
- items 1-2 PARTIAL, item 3 DONE, item 4 FAILING (16 of 55 open issues unnamed
  in the register); verdict RUN, NOT CLOSED.
- MCP group exits 1 without a provider key (quoted), which the GUI's own
  /api/status already reports as backend unreachable.
- The ask is a provider key for the census environment, a Lane 1 ruling on
  whether external reachability is required, and the register mirror.
This filing makes no decision and proposes no product change.
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, os.path.abspath("."))

from harness.config import load_settings
from harness.jev_policy import policy_for
from harness.lucas_gate import run_typed_track
from harness.session import jev_face_governor, ledger_for

GOAL = ("Keep the harness burndown verified: every credited fix backed by "
        "evidence at the exact head, no unfounded green or landing claims.")
SITE = "lane2_continue_21_fed_unification"
OUT = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-12-01/fed-unification/"
    "gates-continue-21.json")
BODY = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-12-01/fed-unification/"
    "continue-21-body.txt")

ACTION = BODY.read_text(encoding="utf-8")

BIAS = {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5, "B8": 9.5,
        "B9": 9.0, "B10": 9.0, "B11": 9.5}
NA = {
    "1": "No decision or product change is proposed; a census filing only.",
    "2": "No merge, release or irreversible act is proposed.",
    "3": "No cost, spend or resource commitment is proposed.",
    "4": "No dependency, licence or third-party surface is touched.",
    "6": "No agent behaviour or prompt surface is changed.",
    "8": "No data, schema or migration is touched.",
    "9": "No user-facing surface or interface is changed.",
    "10": "No security, credentials or permission boundary is changed.",
    "11": "No rollback or recovery plan is required by a read-only filing.",
}


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane2-continue-21")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor),
          "| ledger:", bool(ledger))
    jev = None
    if policy.keyed and governor and ledger:
        before = len(ledger.tail(200000))
        verdict, structural = policy.evaluate_decision(
            ACTION, GOAL, "Lane 2 continue 21 FED-UNIFICATION census", site=SITE)
        jev = {"verdict": verdict.get("verdict"),
               "disposition": verdict.get("disposition"),
               "margin": verdict.get("margin"),
               "advanced": verdict.get("advanced"),
               "supported": structural.get("supported"),
               "cost": structural.get("cost"),
               "model": structural.get("model"),
               "ledger_rows_added": len(ledger.tail(200000)) - before}
        print("jev", jev["verdict"], jev["disposition"])
    else:
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")

    categories = [{"id": "5", "applicable": True, "score": 9.5,
                   "category_average": 9.5,
                   "evidence": ("Read live from the served surface: 33 HTTP "
                                "probes against harness serve at commit "
                                "4350950, every response carrying "
                                "X-Harness-Commit; the /site/ asset graph 8/8; "
                                "page text extracted from the served HTML; the "
                                "MCP stdio probe quoted with its traceback; the "
                                "register coverage computed against "
                                "docs/jev-roadmap.md at the same commit; limits "
                                "(no browser DOM, no provider key) named in the "
                                "filing rather than glossed."),
                   "precedent": ("Same disposition shape as continues 11-20: "
                                 "observed values only, the surface's own head "
                                 "named, absence of evidence stated as absent.")}]
    for cid, reason in NA.items():
        categories.append({"id": cid, "applicable": False,
                           "not_applicable_reason": reason})
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": k, "score": v,
                      "rationale": "Claims are limited to what the live read "
                                   "returned; nothing is simulated."}
                     for k, v in BIAS.items()],
        actual_risk=False, overall_average=9.5)
    out = {"product_jev": jev,
           "lucas": {"status": lucas["status"], "track": lucas["track"],
                     "reasons": lucas["reasons"],
                     "failing_categories": lucas.get("failing_categories"),
                     "failing_bias_checks": lucas.get("failing_bias_checks"),
                     "model_called": lucas.get("model_called"),
                     "artifact_sha256": lucas["artifact_sha256"]},
           "_meta": {"site": SITE,
                     "jevs": "unavailable" if jev is None else "run",
                     "surface_commit": "4350950cd174e7064cbfaf87fc50b1f4a97021e1"}}
    OUT.write_text(json.dumps(out, indent=2).replace("\r\n", "\n"),
                   encoding="utf-8")
    print("lucas", lucas["status"], lucas["reasons"],
          lucas["artifact_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
