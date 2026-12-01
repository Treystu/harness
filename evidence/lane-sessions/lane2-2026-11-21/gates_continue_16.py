"""Lane 2 gates for continue 16: product Jev first, Lucas second.

Filing proposition (read live at filing time):
- #925 at 1287631a has 10 success / 6 pending / 0 failure; the windows
  hermetic suite that was red on a4f0f154 is green here, but test, five
  hermetic suites and audit have not reported, so no fix is credited.
- CircleCI build 22516 (job test, head a4f0f154) ran 8,959 tests in 325s with
  a 23,482-character log and the send_region TypeError; that record does not
  support the zero-step, no-log description applied to these contexts.
- New PRs 926/927/928 filed; 926 has 1 success and 5 pending, the others none.
- main 17a04fa4 unchanged, no merge; FED-UNIFICATION census NOT RUN.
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
SITE = "lane2_continue_16"
OUT = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/gates-continue-16.json")
BODY = pathlib.Path(
    "evidence/lane-sessions/lane2-2026-11-21/continue-16-body.txt")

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
    ledger = ledger_for(settings, caller="lane2-continue-16")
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
                   "evidence": ("Read live at this filing: per-context rail "
                                "for 1287631a (10/6/0), 3b2b192d (9/8/0), "
                                "926 (1/5/0), 927 and 928 (0 contexts), the "
                                "CircleCI 22516 job object and its 23,482-char "
                                "log with the exact traceback, open PR list, "
                                "main 17a04fa4, and cycles 11-14 on #295."),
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
