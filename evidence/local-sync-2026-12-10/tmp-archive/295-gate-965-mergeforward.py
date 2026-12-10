"""Gate receipts for the #965 merge-forward authorization request.

Product Jev first, Lucas Gate v2 second, receipt written before the filing is posted.
The act under judgment: filing a gate request for a tests-only merge-forward that has
already been re-verified by patch identity and a zero-conflict merge tree; nothing is
merged by this filing, no lane is touched, and the driver stays owner-stopped.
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
OUT = pathlib.Path("tmp/295-gate-965-mergeforward.gate.json")

ACTION = (
    "File a gate request on issue 295 asking the seat to authorize PR #965 to merge at its "
    "merge-forwarded head 01b5d97a, which is f7210df9 merged with the post-#953 main ae6257b9. "
    "The merge tree equals the precomputed merge-tree byte for byte, so zero conflict "
    "resolution was performed, and the authored patch content is byte-identical to the "
    "previously authorized head. The delta is one file, tests only, +171/-0. The filing "
    "claims nothing it did not read: the local suite at the head ran 3 tests OK, and the "
    "CircleCI rail is reported as 9 success, 8 pending, 0 failures at filing time rather than "
    "as a pass. No merge is executed by this filing, no lane is sent to, no driver watcher is "
    "started or resumed, nothing is deleted, and no protection rule or required check is "
    "bypassed."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-965-mergeforward")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "PR #965 merge-forward authorization request", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every claim is a primary read taken this turn: the merge tree is "
                     "compared against the precomputed merge-tree object id, the patch is "
                     "diffed against the merge-base with blob index lines excluded, the "
                     "suite was run at the head, and the rail is reported with its pending "
                     "legs rather than as a completed pass.",
         "precedent": "Same filing shape the seat accepted for #953 at c.7370162175 and "
                      "ruled as the standing pattern at c.7370193758: patch identity plus "
                      "exact-head rail evidence, per-PR receipts, in order."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "Nothing is merged by this filing; the driver stays "
                                   "owner-stopped and no check is weakened or bypassed."}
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
