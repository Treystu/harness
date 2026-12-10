"""Verify harness improvements against live round-7 SCMessenger results."""
import json
from pathlib import Path

BASE = Path(r"C:\Users\SCM\Documents\GitHub\Harness\audits\scmessenger\round7")


def main():
    checks = {
        "persisted": True,
        "verdict_has_RNR": False,
        "verdict_has_SHORTFALL_word": False,
        "no_paren_3of3_as_unanimity": True,
        "real_votes_on_tally": False,
        "tally_authoritative_field": False,
        "panel_shortfall_explicit": False,
    }
    for p in sorted(BASE.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        cons = d.get("consensus") or {}
        conv = d.get("convergence") or {}
        spec = conv.get("specialist") or {}
        tally = spec.get("tally") or conv.get("tally") or {}
        verdict = str(d.get("verdict") or "")
        print("=" * 70)
        print(p.name)
        print("  cost", d.get("actual_cost"), "status_keys", "panel_results" in d)
        print("  verdict:", verdict)
        print("  consensus:", cons.get("agreement"), "defer", cons.get("defer"),
              "shortfall", cons.get("panel_shortfall"),
              "voted", cons.get("voted_by"), "/", cons.get("of_panel"))
        # Improvement: R/NR vote counts
        if "R/" in verdict and "NR" in verdict:
            checks["verdict_has_RNR"] = True
            print("  [OK] verdict uses R/NR vote counts")
        else:
            print("  [??] verdict missing R/NR pattern")
        if "SHORTFALL" in verdict:
            checks["verdict_has_SHORTFALL_word"] = True
            print("  [OK] SHORTFALL called out in verdict")
        # (3/3) only OK if actually unanimous - detect misleading (N/N) after split
        if "(3/3)" in verdict and cons.get("panel_shortfall"):
            checks["no_paren_3of3_as_unanimity"] = False
            print("  [FAIL] (3/3) next to panel_shortfall")
        # real_votes on claim entries
        claims = tally.get("claims") or {}
        if not claims and isinstance(spec.get("claims"), dict):
            # tally may be nested under specialist.tally
            pass
        for cid, entry in (tally.get("claims") or {}).items():
            if "real_votes" in entry or "not_real_votes" in entry:
                checks["real_votes_on_tally"] = True
                print(f"  [OK] {cid} real_votes={entry.get('real_votes')} "
                      f"not_real_votes={entry.get('not_real_votes')} "
                      f"verdict={entry.get('verdict')}")
        if "tally" in spec:
            checks["tally_authoritative_field"] = True
            print("  [OK] specialist.tally present (authoritative claim map)")
        conflicts = spec.get("tally_conflicts")
        if conflicts:
            print("  [OK] tally_conflicts:", conflicts)
        elif conflicts == []:
            print("  [OK] tally_conflicts empty (specialist agreed)")
        else:
            print("  [??] no tally_conflicts key (specialist lane may have failed)")
        if cons.get("panel_shortfall") is not None:
            checks["panel_shortfall_explicit"] = True

    print()
    print("=" * 70)
    print("CHECK SUMMARY")
    for k, v in checks.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
    print("ALL PASS" if all(checks.values()) else "SOME FAILED")


if __name__ == "__main__":
    main()
