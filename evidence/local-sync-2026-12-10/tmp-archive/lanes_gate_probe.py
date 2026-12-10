"""AUDIT PROBE: what exactly does each plan lane pass to engine.apply_edit?
Records verify_cmd / task_runner / require_diff_authorization per node call for
the CLI lane and the MCP tool, then reports why the MCP nodes are refused."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CFG = pathlib.Path(tempfile.mkdtemp(prefix="harness-gate-cfg-"))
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
import harness._http as http_mod  # noqa: E402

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
        raise AssertionError("unexpected:\n" + text[:600])


T_ = T(models=[{"id": i, "pricing": {"prompt": "0", "completion": "0"}}
               if (i in FREE_IDS or i.endswith(":free")) else m(i)
               for i in sorted(ALL_IDS)])
http_mod.HttpTransport = lambda *a, **kw: T_
for mod in list(sys.modules.values()):
    if (getattr(mod, "__name__", "").startswith("harness")
            and getattr(mod, "HttpTransport", None) is not None):
        setattr(mod, "HttpTransport", lambda *a, **kw: T_)

CALLS = []
import harness.apply as apply_mod  # noqa: E402

_real_apply = apply_mod.ApplyEngine.apply_edit


def spy(self, **kwargs):
    res = _real_apply(self, **kwargs)
    CALLS.append({
        "file": kwargs.get("file_path"),
        "verify_cmd": kwargs.get("verify_cmd"),
        "task_runner": kwargs.get("task_runner") is not None,
        "attest": kwargs.get("require_diff_authorization"),
        "status": res.get("status"),
        "changed": res.get("changed"),
    })
    return res


apply_mod.ApplyEngine.apply_edit = spy


def fresh_repo(files):
    repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-gate-repo-"))
    for name in files:
        (repo / name).write_text(ORIGINAL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=g@x", "-c", "user.name=g",
                    "commit", "-qm", "seed"], cwd=repo, check=True)
    return repo


cwd0 = os.getcwd()

# ---- CLI lane -------------------------------------------------------------
repo = fresh_repo(["a.py"])
os.chdir(repo)
CALLS.clear()
from harness import cli  # noqa: E402
try:
    cli.main(["plan", "--goal", "Add a module docstring to a.py",
              "--file", "a.py", "--execute"])
finally:
    os.chdir(cwd0)
print("CLI apply_edit calls:")
print(json.dumps(CALLS, indent=2))
print("CLI file after:", repr((repo / "a.py").read_text(encoding="utf-8")))

# ---- MCP lane -------------------------------------------------------------
repo2 = fresh_repo(["a.py"])
os.chdir(repo2)
CALLS.clear()
from harness.mcp import McpServer  # noqa: E402
from harness.session import (engine_for, governor_for, ledger_for,  # noqa: E402
                             router_for)

settings = load_settings()
api_key, gov = governor_for(settings)
server = McpServer(transport=T_, api_key=api_key, governor=gov,
                   ledger=ledger_for(settings, "mcp"),
                   router=router_for(settings),
                   engine=engine_for(settings, api_key, gov,
                                     ledger_for(settings, "mcp"),
                                     router_for(settings)),
                   allow_write=True, allow_verify=True)
try:
    res = server._invoke("plan_and_execute", {
        "goal": "Add a module docstring to a.py",
        "file": [str(repo2 / "a.py")], "execute": True, "allow_write": True})
finally:
    os.chdir(cwd0)
print("\nMCP status:", res.get("status"))
print("MCP apply_edit calls:")
print(json.dumps(CALLS, indent=2))
print("MCP file after:", repr((repo2 / "a.py").read_text(encoding="utf-8")))
print("MCP node error:", (res.get("results") or [{}])[0].get("error"))
