from harness import web
from harness.conversation_lifecycle import named_target_hosts
p = "audit www.freeoffgridcalculator.com"
srcs = web.gather_web_context(p, named_hosts=named_target_hosts(p))
for s in srcs:
    print(s.get("kind"), s.get("ok"), str(s.get("note"))[:200], len(str(s.get("text") or "")))
