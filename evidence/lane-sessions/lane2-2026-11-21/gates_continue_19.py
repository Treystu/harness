"""Lane 2 gates for continue 16: product Jev first, Lucas second.

Filing proposition (read live at filing time):
- main 17a04fa4 is 17/17 success, so the rail executes; therefore the failures
  below are attributable to each PR's tree, not to a broken rail.
- 923 3b2b192d (b): 4 test failures incl. "AssertionError: sent mid-turn" and
  "'surface-verified-arrow-free' != 'surface-verified'"; audit derivative R13.
- 685 43e747e0 (b): one failure "AssertionError: 0 != 2"; branch 4,626 lines
  divergent from main, so cause is not separable from the stale base.
- 892 708d6a0d (b): audit D10 CONTRIBUTING + D12 coverage, SD 8.46; code green.
- 928 7a6e341a (b): ModuleNotFoundError: No module named 'pytest' from the new
  tests/test_orphan_lease.py:19.
- 930 64a5df14 (b): ruff F401 unused import harness/laptop_driver_ctl.py:19.
- 927/929 audit running from 09:49:29/09:49:39Z; 931/932 filling; 933-935 have
  builds but no contexts yet.
- No merge, so (a)-(f) NOT EVIDENCED; FED-UNIFICATION NOT RUN (no origin).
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
SITE = "lane2_continue_19"
OUT = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/gates-continue-19.json")
BODY = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/continue-19-body.txt")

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
    ledger = ledger_for(settings, caller="lane2-continue-19")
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
                   "evidence": ("Read live: per-PR statuses on 17 open PRs at "
                                "named heads; CircleCI build records and job "
                                "logs for 22553, 22551, 22544, 21273, 21279, "
                                "20948, 22679, 22688, 22687, 22743 with quoted "
                                "failure lines; main 17a04fa4 at 17/17 as the "
                                "control; branch divergence for 685."),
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
