"""Lane 2 gates for continue 22 (driver cure verification, census paused).

Filing proposition (produced by this lane's own runs at filing time):
- PR #942 merge 5e1ffaa5 vs pre-cure parent 4350950.
- The four cure tests FAIL on the parent with only the test hunks applied
  (TypeError on the missing deadline kwarg; 'released' != 'blocked-unbound')
  and PASS at 5e1ffaa5.
- Three touched modules: 4 failed / 448 passed on the parent, 452 passed at the
  cured head.
- 25 spurious failures on the first run were a missing Pillow in this lane's
  own environment, quoted and fixed, not a tree verdict.
- The live-surface half is NOT verified and is stated as unverified, with the
  three reasons and the exact read-back ask.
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

GOAL = ("Keep the harness driver verified as it deploys: every cure backed by "
        "evidence at the exact head, no unfounded live or delivery claims.")
SITE = "lane2_continue_22_driver_cures"
BASE = pathlib.Path("evidence/lane-sessions/lane2-2026-12-01/driver-cures")
OUT = BASE / "gates-continue-22.json"
BODY = BASE / "continue-22-body.txt"

ACTION = BODY.read_text(encoding="utf-8")

BIAS = {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5, "B8": 9.5,
        "B9": 9.0, "B10": 9.0, "B11": 9.5}
NA = {
    "1": "No decision or product change is proposed; a verification filing only.",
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
    ledger = ledger_for(settings, caller="lane2-continue-22")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor),
          "| ledger:", bool(ledger))
    jev = None
    if policy.keyed and governor and ledger:
        before = len(ledger.tail(200000))
        verdict, structural = policy.evaluate_decision(
            ACTION, GOAL, "Lane 2 continue 22 driver cure verification",
            site=SITE)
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
                   "evidence": ("Executed at exact heads on this lane's own "
                                "clone: the four cure tests fail on the "
                                "pre-cure parent with quoted causes and pass at "
                                "the merged head 5e1ffaa5; three touched "
                                "modules 448 passed on the parent (four "
                                "deselected) and 452 passed at the cured head. "
                                "Environment causes named (missing Pillow, 25 "
                                "spurious failures) and the unverified live "
                                "half declared unverified with the read-back "
                                "ask."),
                   "precedent": ("Same disposition shape as continues 11-21: "
                                 "observed values only, heads named, absence of "
                                 "evidence stated as absent.")}]
    for cid, reason in NA.items():
        categories.append({"id": cid, "applicable": False,
                           "not_applicable_reason": reason})
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": k, "score": v,
                      "rationale": "Claims limited to what my own runs printed."}
                     for k, v in BIAS.items()],
        actual_risk=False, overall_average=9.5)
    out = {"product_jev": jev,
           "lucas": {"status": lucas["status"], "track": lucas["track"],
                     "reasons": lucas["reasons"],
                     "failing_categories": lucas.get("failing_categories"),
                     "failing_bias_checks": lucas.get("failing_bias_checks"),
                     "model_called": lucas.get("model_called"),
                     "artifact_sha256": lucas["artifact_sha256"]},
           "posted_comments": [7326024554, 7326026449, 7326028075, 7326030110],
           "_meta": {"site": SITE,
                     "jevs": "unavailable" if jev is None else "run",
                     "cured_head": "5e1ffaa5cbb63f4a73a29854aa3a1a330fd9653e",
                     "parent": "4350950cd174e7064cbfaf87fc50b1f4a97021e1",
                     "live_surface": "not verified"}}
    OUT.write_text(json.dumps(out, indent=2).replace("\r\n", "\n"),
                   encoding="utf-8")
    print("lucas", lucas["status"], lucas["reasons"],
          lucas["artifact_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
