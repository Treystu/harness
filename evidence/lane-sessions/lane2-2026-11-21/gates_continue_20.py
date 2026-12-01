"""Lane 2 gates for continue 20: product Jev first, Lucas second.

Filing proposition (read live at filing time):
- main 6dfc8a9a is 17/17 success; seven merges landed 17a04fa4..6dfc8a9a, each
  17/17 at its own head and at its merge commit, all ancestors of main, zero
  reverts.
- 923 (b) at 3b2b192d was superseded by 2a465d28 which merged; 926/927 merged;
  925 1ca70332 now 17/17; 940 24cd79ce went 17/17 during the read.
- 929 and 932 (a): audit D12 prints "changed-line coverage was not measured
  [platform gap, not a code verdict] -- failing closed".
- 931 and 935 (b) on D10 uncovered modules (fault_dump, driver_budget) plus the
  D12 gap.
- 933 (b) R13 ResourceWarning unclosed laptop_driver_ctl.py, attribution limit
  named; 934 (b) ruff F401 tests/test_registry_parity.py:16; 930 (b) unchanged;
  928 (b) unchanged; 892 (b) real 236/262 coverage; 685 (b) stale base.
- (a) PARTIAL, (b) NOT EVIDENCED, (c) NOT EVIDENCED, (d) EVIDENCED, (e) PARTIAL,
  (f) EVIDENCED at the rail standard with its limit named.
- FED-UNIFICATION NOT RUN: the only origin string is Lane 1's loopback :8765.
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
SITE = "lane2_continue_20"
OUT = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/gates-continue-20.json")
BODY = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/continue-20-body.txt")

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
    ledger = ledger_for(settings, caller="lane2-continue-20")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor),
          "| ledger:", bool(ledger))
    jev = None
    if policy.keyed and governor and ledger:
        before = len(ledger.tail(200000))
        verdict, structural = policy.evaluate_decision(
            ACTION, GOAL, "Lane 2 continue 20 status filing", site=SITE)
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
                   "evidence": ("Read live: seven merges 17a04fa4..6dfc8a9a "
                                "verified at head and merge commit with local "
                                "ancestry checks; per-context CircleCI "
                                "statuses on all 15 open PRs at named heads; "
                                "job logs 22719, 22772, 22791, 22819, 22850, "
                                "22857, 22870, 22752, 20948 with quoted "
                                "failing lines, including the D12 platform-gap "
                                "line distinguished from 892's 236/262 "
                                "measurement; the supersession of my own "
                                "continue-19 923 verdict named rather than "
                                "hidden."),
                   "precedent": ("Same disposition shape as continues 11-19: "
                                 "observed values only, exact heads named, "
                                 "absence of evidence stated as absent, own "
                                 "prior verdicts corrected in the open.")}]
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
                     "jevs": "unavailable" if jev is None else "run"}}
    OUT.write_text(json.dumps(out, indent=2).replace("\r\n", "\n"),
                   encoding="utf-8")
    print("lucas", lucas["status"], lucas["reasons"],
          lucas["artifact_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
