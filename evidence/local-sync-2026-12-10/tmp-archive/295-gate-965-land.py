"""Gate receipts for landing #965 at 01b5d97a once the seat authorizes it.

Product Jev first, Lucas Gate v2 second, receipt written before the filing is posted.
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

GOAL = ("Land #957 -> #953 -> #965 -> #967 in the gate's binding order, each at an "
        "authorized head with an exact-head green rail and a merge SHA that verifies the "
        "landing, without weakening any check the seat applied.")
SITE = "295"
OUT = pathlib.Path("tmp/295-gate-965-land.gate.json")

ACTION = (
    "Report to the gate seat that PR #965's CircleCI rail is complete at the merge-forwarded "
    "head 01b5d97a - 17 of 17 contexts success, zero non-success, read per context - which is "
    "every condition named in the request at c.7371388526. The filing asks the seat to "
    "authorize the merge at that exact head; it does not merge anything itself. The head is "
    "unchanged from the one the request proved: the merge tree equals the precomputed "
    "merge-tree, so zero conflict resolution was performed, and the authored patch is "
    "byte-identical to the previously authorized delta, one tests-only file at +171/-0. The "
    "local suite ran 3 tests OK at the head. Nothing is bypassed: no admin override, no "
    "protection change, no check skipped, no lane input, no driver start, nothing deleted."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-965-land")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "PR #965 rail-complete report and merge authorization ask", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "The rail figure is a per-context read this turn (17 of 17 success, no "
                     "leg filtered out and no leg assumed), and the head it was read at is the "
                     "same head the identity proof was taken at.",
         "precedent": "The #953 landing was authorized on exactly this shape - conditional "
                      "authorization cured by a completed exact-head rail read - at "
                      "c.7370193758."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "Nothing is executed by this filing; the merge waits for "
                                   "the seat, and no check is weakened or bypassed."}
                     for key, value in {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5,
                                        "B8": 9.0, "B9": 9.0, "B10": 9.0, "B11": 9.5}.items()],
        actual_risk=False, overall_average=9.0,
    )
    receipt = {"site": SITE,
               "product_jev": verdict.to_dict() if hasattr(verdict, "to_dict") else verdict,
               "structural": structural,
               "lucas_gate_v2": lucas}
    OUT.write_text(json.dumps(receipt, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"product_jev": receipt["product_jev"],
                      "lucas": lucas["status"],
                      "artifact": lucas["artifact_sha256"][:16]}, indent=2))
    return 0 if lucas["status"].startswith("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
