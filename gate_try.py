import json
import sys

sys.path.insert(0, "")
from harness.jev_policy import JevPolicy  # noqa: E402

out = {}
try:
    p = JevPolicy({})
    k = p.keyed
    out["keyed"] = k if isinstance(k, bool) else str(k)
except Exception as e:
    out["construct_error"] = "%s: %s" % (type(e).__name__, str(e)[:200])

if "construct_error" not in out:
    try:
        r = p.evaluate_decision(
            action="Present the 10:06 watch classification (1035 rows / 827 KNOWN / 208 UNATTRIBUTED) as a decided verdict on #995",
            end_state="The classification stands as a gated decision recorded on #995",
            context="observe-only watch; every row carries its log text; unattributed rows have per-row filings",
        )
        out["decision"] = {
            k: getattr(r, k)
            for k in dir(r)
            if not k.startswith("_") and not callable(getattr(r, k))
        }
    except Exception as e:
        out["decision_error"] = "%s: %s" % (type(e).__name__, str(e)[:300])

print(json.dumps(out, indent=1, default=str)[:2500])
