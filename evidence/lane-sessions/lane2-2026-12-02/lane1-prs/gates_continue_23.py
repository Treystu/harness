"""Lane 2 gates for continue 23 (driver cure verification brought current).

Filing proposition (produced by this lane's own runs this turn):
- main is still 5e1ffaa5; no merge after it; nothing filed on #295 after the
  oversight synthesis except this lane's own continue-22 set.
- Three open cure PRs verified at their own heads against their own parents with
  only the test hunks applied: #941 514694dd (5/5 pass vs 5 fail, modules 450),
  #943 ebe16920 (3/3 pass vs 2 fail + 1 control, modules 453), #944 fdfb36a1
  (2/2 pass vs 2 fail, modules 368).
- The wall-clock failure reported by Lane 1 did not reproduce on this host; it
  is recorded as a host-timing observation, not a credit or a refutation.
- The live surface is settled as not reachable with executed evidence: no X
  server, the bind gate's exact refusal, desktop_idle raising on ctypes.windll,
  no driver-status MCP tool, no local status.json, loopback-only served UI.
- No DELIVERED, live pass or streak credit is issued.
This filing makes no decision and proposes no product change.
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

GOAL = ("Keep the harness driver verified as it deploys: every cure backed by "
        "evidence at the exact head, no unfounded live or delivery claims.")
SITE = "lane2_continue_23_lane1_prs"
BASE = pathlib.Path("evidence/lane-sessions/lane2-2026-12-02/lane1-prs")
OUT = BASE / "gates-continue-23.json"
BODY = BASE / "continue-23-body.txt"

ACTION = BODY.read_text(encoding="utf-8")

BIAS = {"B1": 10.0, "B3": 9.5, "B4": 9.5, "B5": 9.5, "B8": 9.5,
        "B9": 9.0, "B10": 9.0, "B11": 9.5}
NA = {
    "1": "No decision or product change is proposed; a verification filing only.",
    "2": "No merge, release or irreversible act is proposed.",
    "3": "No cost, spend or resource commitment is proposed.",
    "4": "No dependency, licence or third-party surface is touched.",
    "6": "No agent behaviour or prompt surface is changed.",
    "8": "No data, schema or migration is touched.",
    "9": "No user-facing surface or interface is changed.",
    "10": "No security, credentials or permission boundary is changed.",
    "11": "No rollback or recovery plan is required by a read-only filing.",
}


def main():
    settings = load_settings()
    governor = jev_face_governor(settings)
    ledger = ledger_for(settings, caller="lane2-continue-23")
    policy = policy_for(settings, governor=governor, ledger=ledger)
    print("keyed:", policy.keyed, "| governor:", bool(governor),
          "| ledger:", bool(ledger))
    jev = None
    if policy.keyed and governor and ledger:
        before = len(ledger.tail(200000))
        verdict, structural = policy.evaluate_decision(
            ACTION, GOAL, "Lane 2 continue 23 driver cure verification",
            site=SITE)
        jev = {"verdict": verdict.get("verdict"),
               "disposition": verdict.get("disposition"),
               "margin": verdict.get("margin"),
               "advanced": verdict.get("advanced"),
               "supported": structural.get("supported"),
               "cost": structural.get("cost"),
               "model": structural.get("model"),
               "ledger_rows_added": len(ledger.tail(200000)) - before}
        print("jev", jev["verdict"], jev["disposition"])
    else:
        print("BLOCKER: keyed Jev needs key + shared spend governor + ledger")

    categories = [{"id": "5", "applicable": True, "score": 9.5,
                   "category_average": 9.5,
                   "evidence": ("Own clone and env: each PR head run against "
                                "its own parent with only test hunks applied "
                                "(#941 5/5 vs 5 fail, #943 3/3 vs 2 fail plus "
                                "its control, #944 2/2 vs 2 fail), module totals "
                                "450/453/368 matching the PRs' own claims; live "
                                "half settled by executing the bind gate and the "
                                "desktop probe and quoting their outputs."),
                   "precedent": ("Same disposition shape as continues 11-22: "
                                 "observed values only, heads named, absence of "
                                 "evidence stated as absent.")}]
    for cid, reason in NA.items():
        categories.append({"id": cid, "applicable": False,
                           "not_applicable_reason": reason})
    lucas = run_typed_track(
        track="typed", artifact_text=ACTION, category_scores=categories,
        bias_checks=[{"id": k, "score": v,
                      "rationale": "Claims limited to what my own runs printed."}
                     for k, v in BIAS.items()],
        actual_risk=False, overall_average=9.5)
    out = {"product_jev": jev,
           "lucas": {"status": lucas["status"], "track": lucas["track"],
                     "reasons": lucas["reasons"],
                     "failing_categories": lucas.get("failing_categories"),
                     "failing_bias_checks": lucas.get("failing_bias_checks"),
                     "model_called": lucas.get("model_called"),
                     "artifact_sha256": lucas["artifact_sha256"]},
           "verified_heads": {"pr941": "514694ddf491b8656f405c8b0086dfe9adbee342",
                              "pr943": "ebe1692093664532711c907095a6c89a0452c4f2",
                              "pr944": "fdfb36a17d871091155f1680550fb6961368c590",
                              "main": "5e1ffaa5cbb63f4a73a29854aa3a1a330fd9653e"},
           "_meta": {"site": SITE,
                     "jevs": "unavailable" if jev is None else "run",
                     "live_surface": "not reachable - see live-probe.txt"}}
    OUT.write_text(json.dumps(out, indent=2).replace("\r\n", "\n"),
                   encoding="utf-8")
    print("lucas", lucas["status"], lucas["reasons"],
          lucas["artifact_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
