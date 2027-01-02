import json, pathlib, sys, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import h01_env

key = h01_env.read_openrouter_key()
req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                             headers={"Authorization": "Bearer " + key})
with urllib.request.urlopen(req, timeout=20) as r:
    body = json.loads(r.read().decode("utf-8"))
d = body.get("data", {})
safe = {k: d.get(k) for k in ("label", "limit", "limit_remaining", "usage",
                              "limit_reset", "byok_usage", "is_free_tier")}
out = HERE.parent / sys.argv[1]
out.write_text(json.dumps(safe, indent=2), encoding="utf-8")
print(sys.argv[1], "limit_remaining=", safe.get("limit_remaining"), "usage=", safe.get("usage"), "limit=", safe.get("limit"))
