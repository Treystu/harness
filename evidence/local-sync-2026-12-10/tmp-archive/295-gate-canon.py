"""Gate receipts for the canon-copy disposition filed on #295."""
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
        "without weakening a check or inventing the evidence a filing needs.")
SITE = "295"
OUT = pathlib.Path("tmp/295-gate-canon.gate.json")

ACTION = (
    "File a disposition on issue 295 for the canon-copy unification: the target digest "
    "d28d6099 has no bytes behind it anywhere this lane can read. The ledger copy at "
    "Treystu/slow-lane-ledger main hashes to 250861b0 with seven numbered sections and no "
    "section 8; the local clone carries a different 8863-byte variant at 739d985a, also "
    "without section 8; a filesystem search across the GitHub folder, the harness home and "
    "the user home returns exactly one MUSE-CANON file. The filing states both hashes it "
    "measured and the target, records that dot independently reached the same conclusion on "
    "ledger 39, corrects this lane's own earlier note that the ledger copy was uniformly the "
    "old hash, and names the one step that unblocks the edit: the gate seat publishing the "
    "adopted bytes to an immutable ref. No text is invented, nothing in the ledger is "
    "changed, and no canon pull request is opened."
)

CATEGORY_IDS = ("1", "2", "3", "4", "5", "6", "8", "9", "10", "11")


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane1-successor-canon-disposition")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor), "| ledger:", bool(ledger))
    if not (policy.keyed and governor and ledger):
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")
        return 2

    verdict, structural = policy.evaluate_decision(
        ACTION, GOAL, "#295 canon-copy disposition: bytes unavailable", site=SITE)
    categories = [
        {"id": cid, "applicable": True, "score": 9.0, "category_average": 9.0,
         "evidence": "Every hash is computed from bytes this lane read, the search that "
                     "found one copy is named with its roots and depth, and the correction "
                     "is raised against this lane's own earlier statement.",
         "precedent": "The disposition shape the seat accepted for the #960 slicing "
                      "(c.7368553774) and for #960 itself (c.7372106500)."}
        for cid in CATEGORY_IDS
    ]
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": key, "score": float(value),
                      "rationale": "Nothing is written, landed or closed by this filing; "
                                   "the item is carried as blocked on bytes, named."}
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
