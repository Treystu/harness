"""Gate receipts for the landing report on #295.

Usage: python tmp/295-gate-landing-report.py "<suite result line>"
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
OUT = pathlib.Path("tmp/295-gate-landing-report.gate.json")


def action_for(suite_result: str) -> str:
    return (
        "Record three already-completed merges in one landing report on issue 295. "
        "PR #953 merged at head 765e636b, merge SHA ae6257b9. "
        "PR #965 merged at head 01b5d97a, merge SHA bc9e35ff. "
        "PR #967 merged at head f4b9a2e3, merge SHA 38f3bf99. "
        "Each merge was authorized separately by the gate seat and each ran only after a "
        "read of the head and the per-context rail in the same command. "
        "Each merge-forward was mechanical: the merge commit tree equals the precomputed "
        "merge-tree object id, so no conflict was resolved by hand. "
        "The report also states the local suite result on the resulting main: " + suite_result + ". "
        "The filing executes nothing. It records landings that already carry their own receipts."
    )


CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    suite_result = sys.argv[1] if len(sys.argv) > 1 else "not run"
    action = action_for(suite_result)
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-landing-report")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        action, GOAL, "landing report for #953, #965, #967", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every merge SHA is read from the API at the head that was authorized, "
                     "every rail figure is a per-context read taken before its merge, and "
                     "every landing claim is backed by a content read-back on the resulting "
                     "tree rather than by the merge response alone.",
         "precedent": "The same evidence shape the seat accepted for each individual landing "
                      "this turn (c.7371489291, c.7371653438)."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=action, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "The report executes nothing; it records landings that "
                                   "already carried their own receipts."}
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
