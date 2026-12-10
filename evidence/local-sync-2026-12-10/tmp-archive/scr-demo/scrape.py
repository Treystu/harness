from harness import web
from harness.conversation_lifecycle import named_target_hosts
p = web.gather_web_context("audit www.freeoffgridcalculator.com", named_hosts=named_target_hosts("audit www.freeoffgridcalculator.com"))
print(p[0]["kind"], p[0]["ok"], len(p[0].get("text","")), p[0].get("title","")[:50])
