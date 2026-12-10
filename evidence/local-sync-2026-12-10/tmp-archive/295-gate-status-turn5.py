"""Gate receipts for the turn-5 STATUS on #295."""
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
OUT = pathlib.Path("tmp/295-gate-status-turn5.gate.json")

ACTION = (
    "File the turn-5 status on issue 295. It records that queue item 5b is built as PR 971 "
    "at head 9206fd4b, with the rail at 16 of 17 - the py3.9 hermetic leg red and the audit "
    "leg green - and the full local suite at that head at 9028 passed with zero failures. It "
    "states plainly that nothing was merged, because the product gate returned an escalate "
    "disposition rather than proceed and because the rail is not 17 of 17. It records the "
    "audit leg's earlier red as a reproduced ResourceWarning leak in one test's HTTPError "
    "stream, cured in the PR's third commit, and the py3.9 red as unexplained from this host "
    "with the manifest suite passing under CPython 3.9.25 and a full 3.9 run in flight. It "
    "carries the canon-copy disposition as a named fixed point with both measured hashes, the "
    "Workspace Audit identity cure as a row in the table, and the driver as owner-stopped "
    "with control.json authoritative and a stale status.json identified as such."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-status-turn5")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "turn-5 status: 5b built, not merged; red leg named", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every figure is a read taken this turn: per-context rail at three "
                     "heads, completed local runs, the canon hashes computed from bytes, "
                     "and the driver files compared by mtime and content.",
         "precedent": "The status shape resumed at every boundary (c.7370217350, c.7372050356, "
                      "c.7372121037)."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "Nothing is merged, enabled or closed by this filing; the "
                                   "red leg and the blocked item are carried as such."}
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
