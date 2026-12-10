"""Loop the two-round isolated lane; dump full node detail on any failure."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CFG = pathlib.Path(tempfile.mkdtemp(prefix="harness-loop-"))
os.environ["HARNESS_CONFIG_DIR"] = str(CFG)
os.environ["OPENROUTER_API_KEY"] = "sk-test"
for k in list(os.environ):
    if k.startswith("HARNESS_") and k != "HARNESS_CONFIG_DIR":
        os.environ.pop(k)

from tests._fake import FakeTransport, comp, m  # noqa: E402
from harness.config import (  # noqa: E402
    DEFAULT_APPLY_POOL_PAID, ESCALATION_POOL_FREE, ESCALATION_POOL_PAID,
    FREE_APPLY_POOL, FREE_JUDGE, FREE_PANEL_POOL,
)
import harness._http as http_mod  # noqa: E402
import harness.agent as agent_mod  # noqa: E402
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

DAG_ONE = json.dumps({"nodes": [{"node_id": "n1", "instruction": "Add a module "
                                 "docstring to a.py",
                                 "target_files": ["a.py"], "dependencies": []}]})
DAG_TWO = json.dumps({"nodes": [
    {"node_id": "n1", "instruction": "Add a module docstring to b.py",
     "target_files": ["b.py"], "dependencies": []},
    {"node_id": "n2", "instruction": "Add a module docstring to c.py",
     "target_files": ["c.py"], "dependencies": []}]})
JUDGE = [json.dumps({"complete": False, "remaining": "b.py and c.py",
                     "reason": "only a.py touched"}),
         json.dumps({"complete": True, "remaining": "", "reason": "done"})]

DAGS = []
JUG = []


def seam(self, gov=None):
    def chat(prompt):
        if "decomposing a development task" in prompt:
            return DAGS.pop(0)
        if "completion judge" in prompt:
            return JUG.pop(0)
        raise AssertionError("unscripted:\n" + prompt[:400])
    return chat


agent_mod.AutonomousAgent._orchestrator_chat_fn = seam

failures = 0
for run in range(8):
    DAGS[:] = [DAG_ONE, DAG_TWO]
    JUG[:] = list(JUDGE)
    repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-loop-repo-"))
    for name in ("a.py", "b.py", "c.py"):
        (repo / name).write_text(ORIGINAL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=l@x", "-c", "user.name=l",
                    "commit", "-qm", "seed"], cwd=repo, check=True)
    res = server.run_chat_task("loop", {"prompt": "Add a module docstring to a.py",
                                        "root_dir": str(repo),
                                        "auto_apply": True}, lambda: False)
    files = {n: (repo / n).read_text(encoding="utf-8") == CHANGED
             for n in ("a.py", "b.py", "c.py")}
    statuses = [r.get("status") for r in res.get("results", [])]
    ok = res.get("status") == "ok" and all(files.values())
    print(f"run {run}: status={res.get('status')} node_statuses={statuses}"
          f" files_landed={files}")
    if not ok:
        failures += 1
        for r in res.get("results", []):
            if r.get("status") != "ok":
                print(json.dumps(r, indent=2, default=str)[:2000])
print("FAILURES:", failures)
