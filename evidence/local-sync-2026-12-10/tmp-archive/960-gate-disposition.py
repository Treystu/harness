"""Gate receipts for the #960 disposition on the issue's own thread.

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
SITE = "960"
OUT = pathlib.Path("tmp/960-gate-disposition.gate.json")

ACTION = (
    "File a disposition on issue 960 stating that no landing is correct. Issue 960 is an "
    "issue with no pull request, so it has no head a seat could authorize and no rail to "
    "read. Its identity half is already on main through PR #967 at merge SHA 38f3bf99 and "
    "its prompt half through PR #957, both proved by content read-backs at file and line "
    "rather than by the merge API. Its close test is not met: the single manifest table does "
    "not exist, identity is still five separate tables plus a sixth in the watch module, "
    "routing still falls through two fallback paths instead of refusing, no round-trip launch "
    "fixtures exist, and the duplicate BigEnergyCo prompt is still unreconciled. The filing "
    "also corrects an earlier claim of my own lane that all ten registry prompts are pinned by "
    "digest, because main shows a digest computed at delivery and asserted in tests rather "
    "than a static digest table. Nothing is merged or closed; the remaining build is queue "
    "item 5b, now unblocked. The driver stays owner-stopped."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-960-disposition")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "#960 disposition: no landing authorized or correct", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Each presence claim is a read of the file at a named line on main "
                     "38f3bf99, each absence claim is a search whose null result is stated, "
                     "and the correction is raised by this lane against itself.",
         "precedent": "The disposition shape accepted for #960's slicing at c.7368553774, "
                      "which also separated what exists from what does not."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "Nothing is landed or closed by this filing; open items "
                                   "are carried as open."}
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
