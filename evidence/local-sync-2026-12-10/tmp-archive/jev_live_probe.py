import os, sys, json
sys.path.insert(0, r"C:\Users\SCM\Documents\GitHub\Harness")
from harness.config import resolve_jev_key, load_settings
from harness.jev import JevEvaluator
from harness._http import HttpTransport

key = resolve_jev_key()
print("key_resolved:", bool(key), "len:", len(key or ""))
settings = load_settings({})
print("settings.jev_api_key:", bool(settings.jev_api_key))
print("settings.jev_endpoint:", settings.jev_endpoint)
print("settings.min_confidence:", settings.min_confidence)

ev = JevEvaluator(settings=settings, transport=HttpTransport())
print("evaluator endpoint:", ev.endpoint)

state = {
    "diff": "--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-def f():\n+def f():\n    return 1\n",
    "instruction": "Add return value to f",
    "file_path": "foo.py",
}
questions = {
    "supported": {"type": "noul", "instructions": "Does the draft follow logically from the provided context?"},
    "syntax_clean": {"type": "noul", "instructions": "Is the code or diff syntactically valid and free of obvious defects?"},
    "confidence": {"type": "score", "instructions": "How confident is the evaluation?", "criteria": ["Hallucinated", "Uncertain", "Plausible", "Verified"]},
}
try:
    res = ev.evaluate(state, questions)
    print("verdict:", res.verdict)
    print("confidence:", res.confidence)
    print("supported:", res.supported)
    print("is_fallback:", res.is_fallback)
    print("cost:", res.cost)
    print("answers:", json.dumps(res.answers, default=str)[:800])
    print("reasons:", res.reasons)
    print("is_passing:", res.is_passing(settings.min_confidence))
except Exception as e:
    print("LIVE_PROBE_ERROR:", type(e).__name__, e)

try:
    plan = ev.evaluate_plan_requirements("Implement an iterative convergence loop over util.py", ["util.py"])
    print("plan_verdict:", plan.verdict, "is_fallback:", plan.is_fallback)
    print("plan_answers:", json.dumps(plan.answers, default=str)[:500])
except Exception as e:
    print("PLAN_PROBE_ERROR:", type(e).__name__, e)
