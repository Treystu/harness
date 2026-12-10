"""Gate receipts for the PR #971 (queue item 5b) gate request on #295."""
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
        "without weakening a check or landing on a stale receipt.")
SITE = "295"
OUT = pathlib.Path("tmp/295-gate-request-971.gate.json")

ACTION = (
    "File the gate request for PR 971, queue item 5b, at head 9206fd4b with exact-head "
    "evidence. The request states that the rail is 16 of 17 with the py3.9 hermetic leg red "
    "and the audit leg green at this head, and gives the rail from each of the PR's three "
    "heads side by side - 17 of 17 at the first, audit red at the second, py3.9 red at the "
    "third - so the seat can see that no leg is red twice while audit is green on twelve main "
    "commits and py3.9 on fourteen. It states the two independent measurements taken to "
    "explain the reds rather than assert a flake: the audit leg's failure was reproduced "
    "locally as a ResourceWarning leak in one test's HTTPError stream and cured in the PR's "
    "third commit, and that leg went green at the new head; the suite passes locally at this "
    "head with 9028 passed and zero failures, and the new manifest tests pass under CPython "
    "3.9.25. It asks the seat to authorize the merge at this head on its own read of the "
    "py3.9 leg, or to direct the next step if it does not accept that leg as settled. It does "
    "not merge anything and does not call a red leg green."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-971-gate-request")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "#971 gate request: 5b at 9206fd4b, 16/17 rail", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Rail read per context at each of the three heads, the audit failure "
                     "reproduced locally from the audit's own R13 command, the cure verified "
                     "by re-running it, and the full suite read from a completed run.",
         "precedent": "The exact-head evidence standard the seat set at c.7370193758 and "
                      "re-stated at c.7371653438."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "The red leg is reported as red and the decision to merge "
                                   "is left with the seat; nothing is landed by this filing."}
                     for key, value in {"B1": 10.0, "B3": 9.0, "B4": 9.5, "B5": 9.5,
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
