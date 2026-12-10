"""Compare round-5 vs round-6 escalated-claim audit results."""
import json
import re
from pathlib import Path


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def panel_votes(panel):
    votes = {}
    for p in panel:
        content = p.get("content") or ""
        body = None
        t = content.strip()
        if t.startswith("```"):
            t = re.sub(r"^```(?:json)?\n?|\n?```$", "", t.strip())
        try:
            body = json.loads(t)
        except Exception:
            m = re.search(r"\{.*\}", content, re.S)
            if m:
                try:
                    body = json.loads(m.group(0))
                except Exception:
                    pass
        if isinstance(body, dict):
            for cid, v in body.items():
                if isinstance(v, dict) and "real" in v:
                    votes.setdefault(cid, []).append(
                        (str(p.get("model", "?"))[:32], bool(v.get("real")))
                    )
    return votes


def summarize(d, label):
    cons = d.get("consensus") or {}
    conv = d.get("convergence") or {}
    spec = conv.get("specialist") or {}
    claims = spec.get("claims") or {}
    esc = cons.get("escalation")
    if esc is None:
        esc = spec.get("escalation") or {}
    panel = d.get("panel_results") or []
    print(f"--- {label} ---")
    print("  cost", d.get("actual_cost"), "panel_n", len(panel))
    print("  models", [p.get("model") for p in panel])
    print("  verdict", str(d.get("verdict"))[:220])
    print(
        "  agree", cons.get("agreement"),
        "defer", cons.get("defer"),
        "shortfall", cons.get("panel_shortfall"),
        "voted", cons.get("voted_by"), "/", cons.get("of_panel"),
    )
    print("  spec_conv", spec.get("converged"), "conf", spec.get("confidence"))
    if claims:
        print(
            "  claims",
            {
                k: (v.get("verdict"), v.get("converged"), v.get("confidence"))
                for k, v in claims.items()
            },
        )
    needed = esc.get("needed") if isinstance(esc, dict) else None
    reason = (esc.get("reason") or "")[:160] if isinstance(esc, dict) else ""
    print("  esc_needed", needed, reason)
    print("  panel_votes", panel_votes(panel))


def main():
    base5 = Path(r"C:\Users\SCM\Documents\GitHub\Harness\audits\scmessenger\_runs\round5")
    base6 = Path(r"C:\Users\SCM\Documents\GitHub\Harness\audits\scmessenger\round6")
    names = [
        "01_is_poison_circuit_listener",
        "12_initializeWifiDirect",
        "16_stopAdvertisingInternal",
    ]
    for n in names:
        print()
        print("=" * 70)
        print(n)
        p5 = base5 / f"{n}.json"
        p6 = base6 / f"{n}.json"
        if p5.exists():
            summarize(load(str(p5)), "R5")
        else:
            print("R5 missing")
        if p6.exists():
            summarize(load(str(p6)), "R6")
        else:
            print("R6 missing")


if __name__ == "__main__":
    main()
