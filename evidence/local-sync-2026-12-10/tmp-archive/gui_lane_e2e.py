"""End-to-end proof for the GUI lane (server.run_chat_task -> agent._handle_edit).

Real: the lane, planning (waist.compose_plan), the waist gate's spend
accounting, tier classification, the chunk policy, PlanExecutor (parallel
workers, per-node reservations through the shared governor, worktree
isolation, diff attestation), engine.apply_edit, the consent gate, the
escalation ladder, the verification gate (a real subprocess), and the spend
ceiling.

Faked: only the LLM HTTP boundary (there is no API key or network here) and
the orchestration-ladder seam the repo's own GUI-lane tests already script
(_orchestrator_chat_fn).  No harness module is stubbed.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="harness-e2e-"))
CFG = WORK / "config"
CFG.mkdir()

os.environ["HARNESS_CONFIG_DIR"] = str(CFG)
os.environ["OPENROUTER_API_KEY"] = "sk-test"
for key in list(os.environ):
    if key.startswith("HARNESS_") and key != "HARNESS_CONFIG_DIR":
        os.environ.pop(key)

from tests._fake import FakeTransport, comp, m  # noqa: E402
from harness.config import (  # noqa: E402
    DEFAULT_APPLY_POOL_PAID, DEFAULT_JUDGE_PAID, DEFAULT_PANEL_PAID,
    ESCALATION_POOL_FREE, ESCALATION_POOL_PAID, FREE_APPLY_POOL, FREE_JUDGE,
    FREE_PANEL_POOL, load_settings,
)
import harness._http as http_mod  # noqa: E402
import harness.agent as agent_mod  # noqa: E402
from harness import server  # noqa: E402
from harness.dag import DAGNode, plan_task  # noqa: E402
from harness.spend import NodeReserver, SpendGovernor  # noqa: E402

ORIGINAL = "def add(a, b):\n    return a + b\n"
CHANGED = '"""Small arithmetic helpers."""\n\ndef add(a, b):\n    return a + b\n'

FREE_IDS = {FREE_JUDGE, *FREE_APPLY_POOL, *FREE_PANEL_POOL, *ESCALATION_POOL_FREE}
ALL_IDS = (FREE_IDS | set(ESCALATION_POOL_PAID) | set(DEFAULT_APPLY_POOL_PAID)
           | set(DEFAULT_JUDGE_PAID) | set(DEFAULT_PANEL_PAID))

GATE_APPROVE = json.dumps({"verdict": "approve", "reason": "one scoped node",
                           "evidence": "brief: util.py, single file"})
ATTEST_ALLOW = json.dumps({"verdict": "allow", "reason": "docstring only"})
CONSENT_ACCEPT = json.dumps({"decision": "accept", "reason": "aligned",
                             "redirect_model": None, "scope_suggestion": None})
DAG_JSON = json.dumps({"nodes": [{
    "node_id": "n1", "instruction": "Add a module docstring to util.py",
    "target_files": ["util.py"], "dependencies": []}]})


def model_entries():
    rows = []
    for mid in sorted(ALL_IDS):
        if mid in FREE_IDS or mid.endswith(":free"):
            rows.append({"id": mid,
                         "pricing": {"prompt": "0", "completion": "0"}})
        else:
            rows.append(m(mid))
    return rows


def is_free_family(model_id):
    return model_id in FREE_IDS or model_id.endswith(":free")


class LaneTransport(FakeTransport):
    """Canned answers keyed on the real prompt text.

    ``escalate`` makes the free-family rungs emit the unchanged file (a
    vacuous, gate-failing result) so the engine's escalation ladder has to
    walk to a paid rung; without it the primary free rung makes the change.
    """

    def __init__(self, *, escalate=False, **kw):
        super().__init__(**kw)
        self.escalate = escalate

    def answer(self, text, model_id):
        if "plan-confirmation gate" in text:
            return comp(GATE_APPROVE)
        if "independent verifier in a coding harness" in text:
            return comp(ATTEST_ALLOW)
        if "independent contractor in a work market" in text:
            return comp(CONSENT_ACCEPT)
        if "single, scoped code change" in text:
            if self.escalate and is_free_family(model_id):
                return comp(ORIGINAL)
            return comp(CHANGED)
        raise AssertionError("unexpected LLM call:\n" + text[:1200])

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append(("POST", url, payload))
        text = "\n".join(str(msg.get("content") or "")
                         for msg in payload.get("messages", []))
        return 200, self.answer(text, str(payload.get("model") or ""))


TRANSPORT = LaneTransport(models=model_entries())

# The LLM boundary is the only thing replaced (every module's binding of it).
http_mod.HttpTransport = lambda *a, **kw: TRANSPORT
for mod in list(sys.modules.values()):
    if (getattr(mod, "__name__", "").startswith("harness")
            and getattr(mod, "HttpTransport", None) is not None):
        setattr(mod, "HttpTransport", lambda *a, **kw: TRANSPORT)


def orchestrator_chat_fn(self, gov=None):
    """The orchestration-ladder seam the repo's own GUI-lane tests script."""
    def chat_fn(prompt_text):
        if "decomposing a development task" in prompt_text:
            return DAG_JSON
        if "completion judge" in prompt_text:
            return json.dumps({"complete": True, "remaining": "",
                               "reason": "docstring landed, gate passed"})
        if "file-triage pass" in prompt_text:
            return json.dumps({"files": ["util.py"]})
        raise AssertionError("unscripted orchestrator prompt:\n"
                             + prompt_text[:800])
    return chat_fn


agent_mod.AutonomousAgent._orchestrator_chat_fn = orchestrator_chat_fn


def fresh_repo():
    repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-e2e-repo-"))
    (repo / "util.py").write_text(ORIGINAL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=e2e@x", "-c", "user.name=e2e",
                    "commit", "-qm", "seed"], cwd=repo, check=True)
    return repo


def run_lane(tag, escalate):
    global TRANSPORT
    TRANSPORT = LaneTransport(models=model_entries(), escalate=escalate)
    repo = fresh_repo()
    result = server.run_chat_task(
        tag, {"prompt": "Add a module docstring to util.py",
              "root_dir": str(repo), "auto_apply": True},
        lambda: False)
    return repo, result


settings = load_settings()
print("== default settings under test ==")
print(f"  max_cost=${settings.max_cost}  task_max_cost=${settings.task_max_cost}"
      f"  use_free={settings.use_free}"
      f"  allow_escalation={settings.allow_escalation}")
print(f"  hourglass: confirm={settings.hourglass_confirm}"
      f" parallel={settings.hourglass_parallel}"
      f" isolate={settings.hourglass_isolate}"
      f" attestation={settings.hourglass_require_attestation}")

# ------------------------------------------------- 1. the plain free edit run
repo, result = run_lane("e2e-lane", escalate=False)
print("\n== 1. GUI lane, default settings, hourglass on ==")
print(json.dumps({k: v for k, v in result.items()
                  if k not in ("dag", "history", "results", "diff")},
                 indent=2, default=str))
node = (result.get("results") or [{}])[0]
print(f"  node status={node.get('status')} changed={node.get('changed')}"
      f" verify={node.get('verify', {}).get('passed')}"
      f" backend={node.get('backend')}")
after = (repo / "util.py").read_text(encoding="utf-8")
print(f"  file changed on disk: {after != ORIGINAL}")
print(f"  content now: {after!r}")
print("  git status of the tree: "
      + repr(subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                            capture_output=True, text=True).stdout.strip()))
print(f"  cost=${result.get('cost')}  LLM calls={len(TRANSPORT.chat_posts())}")
print("  escalation labels present: "
      + repr(sorted(k for k in result if k.startswith("escalat"))))

# --------------------------------- 2. the same lane when escalation must walk
repo2, result2 = run_lane("e2e-escalate", escalate=True)
print("\n== 2. the same lane when the free rung fails and escalation walks ==")
print(json.dumps({k: v for k, v in result2.items()
                  if k not in ("dag", "history", "results", "diff")},
                 indent=2, default=str))
node2 = (result2.get("results") or [{}])[0]
print(f"  node status={node2.get('status')} backend={node2.get('backend')}"
      f" round statuses={[r.get('status') for r in node2.get('rounds', [])]}")
print(f"  escalated_from_defer present: "
      f"{'escalated_from_defer' in result2}")
after2 = (repo2 / "util.py").read_text(encoding="utf-8")
print(f"  file changed on disk: {after2 != ORIGINAL}")
print("  models the lane posted to: "
      + str([p[2].get("model") for p in TRANSPORT.chat_posts()]))

# ------------------------------------------------------- the reservation fix
print("\n== 3. the reservation the run makes (real governor, real plan route) ==")
real_plan = plan_task(goal="Add a module docstring",
                      candidate_files=["util.py"], use_free=True)
routes = {n["node_id"]: n for n in real_plan["nodes"]}
route = list(routes.values())[0]["route"]
print(f"  plan route: ladder {list(route['ladder'])[:2]}... "
      f"declared ceiling ${float(route['cost_ceiling']):.6f}")
gov = SpendGovernor(TRANSPORT, "sk-test", max_cost=settings.max_cost)
reserver = NodeReserver(gov, routes, settings.task_max_cost,
                        run_ceiling=settings.max_cost)
cheap = DAGNode(node_id=list(routes)[0], instruction="add a docstring")
print(f"  run ceiling ${gov.max_cost:.6f}; nominal task default "
      f"${settings.task_max_cost:.6f} -> fallback bound "
      f"${reserver.default_amount:.6f}")
print(f"  that free node reserves: ${reserver.reserve(cheap)[1]:.6f}"
      f"  remaining: ${gov.remaining():.6f}")
print("  (before the fix it reserved the $0.10 default: 'reservation "
      "$0.100000 would put spent+outstanding at $0.100000, over ceiling "
      "$0.050000' -- every node of the run refused)")

print("\n== 4. fail-closed is preserved ==")
tight = SpendGovernor(TRANSPORT, "sk-test", max_cost=0.05)
tight_reserver = NodeReserver(
    tight, {}, settings.task_max_cost,
    route_kwargs_fn=lambda d: {"task_max_cost": 0.10}, run_ceiling=0.05)
try:
    tight_reserver.reserve(DAGNode(node_id="expensive", instruction="x"))
    print("  BUG: a $0.10 node was dispatched under a $0.05 ceiling")
except Exception as exc:  # HarnessError
    print(f"  a node that genuinely cannot fit refuses: {exc}")
unit = SpendGovernor(TRANSPORT, "sk-test", max_cost=0.01)
unit_reserver = NodeReserver(unit, {}, 0.006, run_ceiling=0.01)
unit_reserver.reserve(DAGNode(node_id="first", instruction="x"))
try:
    unit_reserver.reserve(DAGNode(node_id="second", instruction="x"))
    print("  BUG: overcommitted a fully reserved ceiling")
except Exception as exc:
    print(f"  overcommit still refuses: {exc}")
