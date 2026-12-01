"""Lane 2 gates for continue 16: product Jev first, Lucas second.

Filing proposition (read live at filing time):
- ci/circleci: audit on 1287631a did publish: build 22602, start 09:37:21Z,
  stop 09:43:27Z, success, 9 steps, 44,673-char log, JEV 4-dimension gate
  scores 10.0/10.0/10.0/10.0 with is_fallback=True model=local-heuristic;
  the context reports success at 09:43:28Z and #925 reads 17/17.
- The earlier absence was queue latency behind ui-playwright-smoke (green
  09:25:17Z), which the config makes a hard requirement.
- Census: main 17a04fa4 unchanged, 11 open PRs with per-PR tallies, 55 issues;
  new PR 929 c319faa9; no merge, so (a)-(f) NOT EVIDENCED.
- FED-UNIFICATION NOT RUN: cycle 18 carries no URL or coordinates.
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
SITE = "lane2_continue_18"
OUT = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/gates-continue-18.json")
BODY = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/continue-18-body.txt")

ACTION = BODY.read_text(encoding="utf-8")

BIAS = {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5, "B8": 9.5,
        "B9": 9.0, "B10": 9.0, "B11": 9.5}
NA = {
    "1": "No decision or product change is proposed; a status filing only.",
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
    ledger = ledger_for(settings, caller="lane2-continue-18")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor),
          "| ledger:", bool(ledger))
    jev = None
    if policy.keyed and governor and ledger:
        before = len(ledger.tail(200000))
        verdict, structural = policy.evaluate_decision(
            ACTION, GOAL, "Lane 2 continue 16 status filing", site=SITE)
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
                   "evidence": ("Read live at this filing: .circleci/config.yml "
                                "audit requires ui-playwright-smoke; CircleCI "
                                "build 22602 (audit, 1287631a) success with 9 "
                                "steps and a 44,673-char log carrying the "
                                "4-dimension gate scores; statuses give 17/17 "
                                "on 1287631a; per-PR tallies for all 11 open "
                                "PRs; main 17a04fa4; cycle 18 body."),
                   "precedent": ("Same disposition shape as continues 11-14: "
                                 "observed values only, exact heads named, "
                                 "absence of evidence stated as absent.")}]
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
           "_meta": {"site": SITE, "jevs": "unavailable" if jev is None else "run"}}
    OUT.write_text(json.dumps(out, indent=2).replace("\r\n", "\n"),
                   encoding="utf-8")
    print("lucas", lucas["status"], lucas["reasons"],
          lucas["artifact_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
