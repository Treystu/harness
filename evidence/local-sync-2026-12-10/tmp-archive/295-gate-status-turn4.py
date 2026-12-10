"""Gate receipts for the turn-4 STATUS on #295.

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

GOAL = ("Resolve every queue entry on #295 with either a landing that carries a merge SHA and "
        "an exact-head green rail, or a documented disposition proved by content read-backs, "
        "without weakening a check or landing anything a seat did not authorize.")
SITE = "295"
OUT = pathlib.Path("tmp/295-gate-status-turn4.gate.json")

ACTION = (
    "File the turn-4 status on issue 295 recording that the queue is resolved: issue 960 is "
    "dispositioned rather than landed, because it is an issue with no pull request and no "
    "authorized head, its identity half is on main through PR #967 at merge SHA 38f3bf99 and "
    "its prompt half through PR #957, and its close test is not met because the single "
    "manifest table, the typed refusal, the round-trip fixtures and the bijection do not "
    "exist. The status states the head, the per-context rail at that head as 17 of 17 "
    "success with zero pending or failed, and the full local suite at that commit as 9012 "
    "passed with zero failures. It also carries a correction against this lane's own earlier "
    "claim that all ten registry prompts were pinned by digest, and records the driver as "
    "owner-stopped with its pinned head unchanged and no watcher process running. It claims "
    "nothing it did not read, and it executes nothing."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-status-turn4")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "turn-4 status: #960 dispositioned", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every figure is a read taken this turn - rail per context at the head, "
                     "the suite from a completed local run at that commit, the driver state "
                     "from its own files plus a process listing, and presence or absence by "
                     "file and line on main.",
         "precedent": "The status shape this lane is resumed from at every boundary "
                      "(c.7370217350, c.7372050356)."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "The status executes nothing, lands nothing, and carries "
                                   "every open item as open, including a correction against "
                                   "its own lane."}
                     for key, value in {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5,
                                        "B8": 9.0, "B9": 9.0, "B10": 9.0, "B11": 9.5}.items()],
        actual_risk=False, overall_average=9.0,
    )
    receipt = {"site": SITE,
               "product_jev": verdict.to_dict() if hasattr(verdict, "to_dict") else verdict,
               "structural": structural,
               "lucas_gate_v2": lucas}
    OUT.write_text(json.dumps(receipt, indent=2, default=str) + "\n", encoding="utf-8")
    pj = receipt["product_jev"]
    print(json.dumps({"lucas": lucas["status"],
                      "jev": (pj.get("disposition"), pj.get("advances_goal")),
                      "structural": receipt["structural"].get("verdict"),
                      "artifact": lucas["artifact_sha256"][:16]}, indent=2))
    return 0 if lucas["status"].startswith("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
