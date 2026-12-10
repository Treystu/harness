"""AUDIT PROBE (read-only w.r.t. the repo): run the two plan lanes the agent
lane's e2e has not covered -- the real CLI (`harness plan --execute`) and the
real MCP tool (`plan_and_execute`) -- against temp git repos, with isolation
on, and check that the node writes actually land.

Only the LLM HTTP boundary is faked; every harness object is production code.
"""
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CFG = pathlib.Path(tempfile.mkdtemp(prefix="harness-lanes-cfg-"))
os.environ["HARNESS_CONFIG_DIR"] = str(CFG)
os.environ["OPENROUTER_API_KEY"] = "sk-test"
for k in list(os.environ):
    if k.startswith("HARNESS_") and k != "HARNESS_CONFIG_DIR":
        os.environ.pop(k)

from tests._fake import FakeTransport, comp, m  # noqa: E402
from harness.config import (  # noqa: E402
    DEFAULT_APPLY_POOL_PAID, DEFAULT_JUDGE_PAID, DEFAULT_PANEL_PAID,
    ESCALATION_POOL_FREE, ESCALATION_POOL_PAID, FREE_APPLY_POOL, FREE_JUDGE,
    FREE_PANEL_POOL, load_settings,
)
from harness.sliding_scale import resolve_frontier_model  # noqa: E402
import harness._http as http_mod  # noqa: E402

ORIGINAL = "x = 1\n"
CHANGED = '"""Module doc."""\n\nx = 1\n'
FREE_IDS = {FREE_JUDGE, *FREE_APPLY_POOL, *FREE_PANEL_POOL, *ESCALATION_POOL_FREE}
ALL_IDS = (FREE_IDS | set(ESCALATION_POOL_PAID) | set(DEFAULT_APPLY_POOL_PAID)
           | set(DEFAULT_JUDGE_PAID) | set(DEFAULT_PANEL_PAID)
           | {resolve_frontier_model(None, use_free=False),
              resolve_frontier_model(None, use_free=True)})


class LaneTransport(FakeTransport):
    def answer(self, text):
        if "plan-confirmation gate" in text:
            return comp(json.dumps({"verdict": "approve", "reason": "scoped",
                                    "evidence": "brief: one node per file"}))
        if "independent verifier in a coding harness" in text:
            return comp(json.dumps({"verdict": "allow", "reason": "docstring"}))
        if "independent contractor in a work market" in text:
            return comp(json.dumps({"decision": "accept", "reason": "aligned",
                                    "redirect_model": None,
                                    "scope_suggestion": None}))
        if "single, scoped code change" in text or "UNIFIED DIFF" in text:
            return comp(CHANGED)
        if "decomposing a development task" in text:
            return comp(json.dumps({"nodes": [
                {"node_id": "task_1", "instruction": "Add a module docstring",
                 "target_files": ["a.py"], "dependencies": []}]}))
        raise AssertionError("unexpected LLM call:\n" + text[:1200])

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append(("POST", url, payload))
        text = "\n".join(str(msg.get("content") or "")
                         for msg in payload.get("messages", []))
        return 200, self.answer(text)


TRANSPORT = LaneTransport(models=[
    {"id": i, "pricing": {"prompt": "0", "completion": "0"}}
    if (i in FREE_IDS or i.endswith(":free")) else m(i)
    for i in sorted(ALL_IDS)])
http_mod.HttpTransport = lambda *a, **kw: TRANSPORT
for _mod in list(sys.modules.values()):
    if (getattr(_mod, "__name__", "").startswith("harness")
            and getattr(_mod, "HttpTransport", None) is not None):
        setattr(_mod, "HttpTransport", lambda *a, **kw: TRANSPORT)

failures = []


def check(label, condition, detail=""):
    print(f"  [{'PASS' if condition else 'FAIL'}] {label}"
          + (f"  -- {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def fresh_repo(files):
    repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-lanes-repo-"))
    for name in files:
        (repo / name).write_text(ORIGINAL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=p@x", "-c", "user.name=p",
                    "commit", "-qm", "seed"], cwd=repo, check=True)
    return repo


cwd0 = os.getcwd()

print("=" * 72 + "\nAUDIT: CLI lane -- `harness plan --goal ... --file a.py"
      " --file b.py --execute`\n" + "=" * 72)
repo = fresh_repo(["a.py", "b.py"])
os.chdir(repo)
from harness import cli  # noqa: E402

buf = io.StringIO()
try:
    with redirect_stdout(buf):
        rc = cli.main(["plan", "--goal", "Add a module docstring to a.py and "
                                         "b.py", "--file", "a.py",
                       "--file", "b.py", "--execute"])
finally:
    os.chdir(cwd0)
out = buf.getvalue().strip()
print("  exit code:", rc)
print("  envelope (head):", out.replace("\n", " ")[:500])
try:
    env = json.loads(out)
except json.JSONDecodeError:
    env = {}
files = {n: (repo / n).read_text(encoding="utf-8") == CHANGED
         for n in ("a.py", "b.py")}
print("  files landed:", files)
print("  git status:", repr(subprocess.run(["git", "status", "--porcelain"],
                                            cwd=repo, capture_output=True,
                                            text=True).stdout.strip()))
print("  git log:", subprocess.run(["git", "log", "--oneline"], cwd=repo,
                                   capture_output=True, text=True).stdout.split())
check("CLI exit code 0", rc == 0, f"rc={rc}")
check("CLI reports ok", env.get("status") == "ok", str(env.get("status")))
check("CLI completed every node",
      env.get("completed_nodes") == env.get("total_nodes"),
      f"{env.get('completed_nodes')}/{env.get('total_nodes')}")
check("CLI node writes landed on disk", all(files.values()), str(files))

print("\n" + "=" * 72 + "\nAUDIT: MCP tool `plan_and_execute` (allow_write)\n"
      + "=" * 72)
repo2 = fresh_repo(["a.py", "b.py"])
os.chdir(repo2)
from harness.mcp import McpServer  # noqa: E402
from harness.session import (engine_for, governor_for, ledger_for,  # noqa: E402
                             router_for)

settings = load_settings()
api_key, gov = governor_for(settings)
engine = engine_for(settings, api_key, gov, ledger_for(settings, "mcp"),
                    router_for(settings))
server = McpServer(transport=TRANSPORT, api_key=api_key, governor=gov,
                   ledger=ledger_for(settings, "mcp"),
                   router=router_for(settings), engine=engine,
                   allow_write=True, allow_verify=True)
try:
    res = server._invoke("plan_and_execute", {
        "goal": "Add a module docstring to a.py and b.py",
        "file": [str(repo2 / "a.py"), str(repo2 / "b.py")],
        "execute": True, "allow_write": True})
finally:
    os.chdir(cwd0)
print("  status:", res.get("status"), "nodes:", res.get("completed_nodes"),
      "/", res.get("total_nodes"))
for r in res.get("results", []):
    print("   ", {k: r.get(k) for k in ("node_id", "status", "file", "changed",
                                        "error")})
files2 = {n: (repo2 / n).read_text(encoding="utf-8") == CHANGED
          for n in ("a.py", "b.py")}
print("  files landed:", files2)
print("  git status:", repr(subprocess.run(["git", "status", "--porcelain"],
                                            cwd=repo2, capture_output=True,
                                            text=True).stdout.strip()))
check("MCP reports ok", res.get("status") == "ok", str(res.get("status")))
check("MCP completed every node",
      res.get("completed_nodes") == res.get("total_nodes"),
      f"{res.get('completed_nodes')}/{res.get('total_nodes')}")
check("MCP node writes landed on disk (absolute targets)",
      all(files2.values()), str(files2))

print("\nAUDIT PROBE RESULT: failed", len(failures), failures)
