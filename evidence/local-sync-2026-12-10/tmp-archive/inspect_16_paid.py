import json
import re
from pathlib import Path

d = json.loads(Path(
    r"C:\Users\SCM\Documents\GitHub\Harness\audits\scmessenger\round6\16_paid_confirm.json"
).read_text(encoding="utf-8"))
for p in d.get("panel_results") or []:
    c = p.get("content") or ""
    t = c.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\n?|\n?```$", "", t.strip())
    print("MODEL", p.get("model"))
    print(t[:600])
    print("---")

claims = json.loads(Path(
    r"C:\Users\SCM\Documents\GitHub\SCMessenger\scmessenger_audit\claims\16_stopAdvertisingInternal.json"
).read_text(encoding="utf-8"))
print("CLAIMS:")
print(json.dumps(claims, indent=2)[:2000])
