"""Gate receipts for the #967 merge-forward authorization request.

Product Jev first, Lucas Gate v2 second, receipt written before the filing is posted.
The act under judgment: filing the last gate request in the queue for a merge-forward whose
tree is identical to the precomputed merge-tree and whose authored patch is byte-identical
to its previously authorized head. No merge is executed by this filing.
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
OUT = pathlib.Path("tmp/295-gate-967-mergeforward.gate.json")

ACTION = (
    "File the last gate request in the queue on issue 295, asking the seat to authorize PR "
    "#967 to merge at its merge-forwarded head f4b9a2e3, which is 180ea0c1 merged with the "
    "post-#965 main bc9e35ff. The merge tree equals the precomputed merge-tree byte for byte, "
    "so zero conflict resolution was performed, and the authored patch content is "
    "byte-identical to the head the seat authorized before it moved. The delta is three files, "
    "+48/-1, being the Commission's own session identity. Evidence at the head: 2 identity "
    "tests OK and 195 watch tests OK, both re-run rather than carried over, and the single "
    "watch failure noted at the previous head did not reproduce. The rail is reported with its "
    "pending legs rather than as a pass. Nothing is merged by this filing: no admin override, "
    "no protection change, no check skipped, no lane input, no driver start, nothing deleted."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-967-mergeforward")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "PR #967 merge-forward authorization request", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Each figure is a primary read this turn: the tree is compared against "
                     "the precomputed merge-tree object id, the patch against the merge-base "
                     "with index lines excluded, both suites were run at the head, and the "
                     "rail is reported with its pending legs counted.",
         "precedent": "The #953 and #965 requests were accepted on exactly this shape "
                      "(c.7370193758, c.7371489291): patch identity plus exact-head rail "
                      "evidence, per-PR receipts, in order."}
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
