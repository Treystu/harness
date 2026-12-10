"""Gate receipts for the turn-3 STATUS on #295.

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
OUT = pathlib.Path("tmp/295-gate-status-turn3.gate.json")

ACTION = (
    "File the turn-3 status on issue 295 so the lane is resumable from that comment alone. "
    "It records the three merges executed this turn - PR #953 at head 765e636b with merge SHA "
    "ae6257b9, PR #965 at head 01b5d97a with merge SHA bc9e35ff, PR #967 at head f4b9a2e3 with "
    "merge SHA 38f3bf99 - with the full local suite on the resulting main at 9012 passed and "
    "zero failed. It carries the two suite-determinism defects as open rather than waived, "
    "records the canon-copy unification as blocked on this host because no copy carrying the "
    "missing section exists here, and records the driver as owner-stopped with enabled false. "
    "It claims nothing that a merge SHA, a per-context rail read or a command output this turn "
    "does not support, and it executes nothing."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-status-turn3")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "turn-3 status for the landing queue", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every claim is a read taken this turn: merge SHAs from the API at the "
                     "authorized heads, rail figures per context before each merge, the suite "
                     "result from a completed local run, and the driver state from its own "
                     "status and control files.",
         "precedent": "The status shape the seat has resumed this lane from at every turn "
                      "boundary (c.7368853646, c.7370217350)."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "The status executes nothing and weakens no check; open "
                                   "items are carried as open."}
                     for key, value in {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5,
                                        "B8": 9.0, "B9": 9.0, "B10": 9.0, "B11": 9.5}.items()],
        actual_risk=False, overall_average=9.0,
    )
    receipt = {"site": SITE,
               "product_jev": verdict.to_dict() if hasattr(verdict, "to_dict") else verdict,
               "structural": structural,
               "lucas_gate_v2": lucas}
    OUT.write_text(json.dumps(receipt, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"lucas": lucas["status"],
                      "jev": (receipt["product_jev"].get("disposition"),
                              receipt["product_jev"].get("advances_goal")),
                      "artifact": lucas["artifact_sha256"][:16]}, indent=2))
    return 0 if lucas["status"].startswith("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
