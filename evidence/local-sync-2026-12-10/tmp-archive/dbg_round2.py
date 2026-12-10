"""Diagnose round 2 of the multi-round GUI lane: node reports ok but the
target file is unchanged?"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CFG = pathlib.Path(tempfile.mkdtemp(prefix="harness-dbg-"))
os.environ["HARNESS_CONFIG_DIR"] = str(CFG)
os.environ["OPENROUTER_API_KEY"] = "sk-test"
for k in list(os.environ):
    if k.startswith("HARNESS_") and k != "HARNESS_CONFIG_DIR":
        os.environ.pop(k)

from tests._fake import FakeTransport, comp, m  # noqa: E402
from harness.config import (  # noqa: E402
    DEFAULT_APPLY_POOL_PAID, DEFAULT_JUDGE_PAID, DEFAULT_PANEL_PAID,
    ESCALATION_POOL_FREE, ESCALATION_POOL_PAID, FREE_APPLY_POOL, FREE_JUDGE,
    FREE_PANEL_POOL,
)
import harness._http as http_mod  # noqa: E402
import harness.agent as agent_mod  # noqa: E402
import harness.executor as executor_mod  # noqa: E402
from harness import server  # noqa: E402

ORIGINAL = "x = 1\n"
CHANGED = '"""Module doc."""\n\nx = 1\n'
FREE_IDS = {FREE_JUDGE, *FREE_APPLY_POOL, *FREE_PANEL_POOL, *ESCALATION_POOL_FREE}
ALL_IDS = FREE_IDS | set(ESCALATION_POOL_PAID) | set(DEFAULT_APPLY_POOL_PAID)


class T(FakeTransport):
    def post(self, url, api_key, payload, timeout=45):
        self.calls.append(("POST", url, payload))
        text = "\n".join(str(x.get("content") or "")
                         for x in payload.get("messages", []))
        if "plan-confirmation gate" in text:
            return 200, comp(json.dumps({"verdict": "approve", "reason": "ok",
                                         "evidence": "brief"}))
        if "independent verifier in a coding harness" in text:
            return 200, comp(json.dumps({"verdict": "allow", "reason": "ok"}))
        if "independent contractor in a work market" in text:
            return 200, comp(json.dumps({"decision": "accept", "reason": "ok",
                                         "redirect_model": None,
                                         "scope_suggestion": None}))
        if "single, scoped code change" in text or "UNIFIED DIFF" in text:
            return 200, comp(CHANGED)
        raise AssertionError("unexpected:\n" + text[:800])


T_ = T(models=[{"id": i, "pricing": {"prompt": "0", "completion": "0"}}
               if (i in FREE_IDS or i.endswith(":free")) else m(i)
               for i in sorted(ALL_IDS)])
http_mod.HttpTransport = lambda *a, **kw: T_
for mod in list(sys.modules.values()):
    if (getattr(mod, "__name__", "").startswith("harness")
            and getattr(mod, "HttpTransport", None) is not None):
        setattr(mod, "HttpTransport", lambda *a, **kw: T_)

DAGS = [json.dumps({"nodes": [{"node_id": "n1", "instruction": "Add a module "
                              "docstring to a.py",
                              "target_files": ["a.py"], "dependencies": []}]}),
        json.dumps({"nodes": [
            {"node_id": "n1", "instruction": "Add a module docstring to b.py",
             "target_files": ["b.py"], "dependencies": []},
            {"node_id": "n2", "instruction": "Add a module docstring to c.py",
             "target_files": ["c.py"], "dependencies": []}]})]
JUDGE = [json.dumps({"complete": False, "remaining": "b.py and c.py",
                     "reason": "only a.py touched"}),
         json.dumps({"complete": True, "remaining": "", "reason": "done"})]

PLANS = []
_real_plan_round = agent_mod.AutonomousAgent._plan_round


def spy_plan_round(self, goal, candidate_files, gov, confirm=None):
    plan = _real_plan_round(self, goal, candidate_files, gov, confirm=confirm)
    PLANS.append({"goal": goal, "nodes": [
        {"id": n["node_id"], "targets": n.get("target_files"),
         "route_ceiling": (n.get("route") or {}).get("cost_ceiling")}
        for n in plan.get("nodes", [])]})
    return plan


agent_mod.AutonomousAgent._plan_round = spy_plan_round


def seam(self, gov=None):
    def chat(prompt):
        if "decomposing a development task" in prompt:
            return DAGS.pop(0)
        if "completion judge" in prompt:
            return JUDGE.pop(0)
        raise AssertionError("unscripted:\n" + prompt[:400])
    return chat


agent_mod.AutonomousAgent._orchestrator_chat_fn = seam

repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-dbg-repo-"))
for name in ("a.py", "b.py", "c.py"):
    (repo / name).write_text(ORIGINAL, encoding="utf-8")
subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
subprocess.run(["git", "-c", "user.email=d@x", "-c", "user.name=d",
                "commit", "-qm", "seed"], cwd=repo, check=True)

res = server.run_chat_task("dbg", {"prompt": "Add a module docstring to a.py",
                                   "root_dir": str(repo),
                                   "auto_apply": True}, lambda: False)
print("status:", res.get("status"), "rounds:", res.get("orchestrator_rounds"))
print("plans per round:")
print(json.dumps(PLANS, indent=2))
print("node results:")
for r in res.get("results", []):
    print(json.dumps({k: r.get(k) for k in
                      ("node_id", "status", "file", "changed", "verify",
                       "diff", "error", "cost")}, indent=2, default=str))
for name in ("a.py", "b.py", "c.py"):
    print(name, repr((repo / name).read_text(encoding="utf-8")))
print("git status:",
      repr(subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                          capture_output=True, text=True).stdout))
print("worktrees:",
      subprocess.run(["git", "worktree", "list"], cwd=repo,
                     capture_output=True, text=True).stdout)
print("run meta:", res.get("remaining_scope"))
