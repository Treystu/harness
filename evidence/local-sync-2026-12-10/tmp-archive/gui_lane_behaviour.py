"""Behavioural verification of the reservation fix through the LIVE GUI lane.

Every object under test is the production one (agent, waist.compose_plan,
PlanExecutor, NodeReserver, SpendGovernor, ApplyEngine, worktree isolation,
the real py_compile gate).  Only the LLM HTTP boundary and the
orchestration-ladder seam are substituted.

  A. a two-round, multi-node, parallel, isolated run: every node dispatches,
     each free node reserves $0.00, reservations are released after every
     round, every edit REACHES the tree, and the spend arithmetic is truthful.
  B. a node whose declared ceiling genuinely cannot fit the run ceiling
     refuses at dispatch (fail-closed), nothing is written, and the run
     reports honest failure instead of crashing.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORK = pathlib.Path(tempfile.mkdtemp(prefix="harness-behaviour-"))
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
from harness.sliding_scale import resolve_frontier_model  # noqa: E402
import harness._http as http_mod  # noqa: E402
import harness.agent as agent_mod  # noqa: E402
import harness.executor as executor_mod  # noqa: E402
import harness.session as session_mod  # noqa: E402
from harness import server  # noqa: E402

ORIGINAL = "x = 1\n"
CHANGED = '"""Module doc."""\n\nx = 1\n'

FREE_IDS = {FREE_JUDGE, *FREE_APPLY_POOL, *FREE_PANEL_POOL, *ESCALATION_POOL_FREE}
ALL_IDS = (FREE_IDS | set(ESCALATION_POOL_PAID) | set(DEFAULT_APPLY_POOL_PAID)
           | set(DEFAULT_JUDGE_PAID) | set(DEFAULT_PANEL_PAID)
           | {resolve_frontier_model(None, use_free=False),
              resolve_frontier_model(None, use_free=True)})


def model_entries():
    rows = []
    for mid in sorted(ALL_IDS):
        if mid in FREE_IDS or mid.endswith(":free"):
            rows.append({"id": mid,
                         "pricing": {"prompt": "0", "completion": "0"}})
        else:
            rows.append(m(mid))
    return rows


class LaneTransport(FakeTransport):
    def answer(self, text):
        if "plan-confirmation gate" in text:
            return comp(json.dumps({"verdict": "approve", "reason": "scoped",
                                    "evidence": "brief: one file per node"}))
        if "independent verifier in a coding harness" in text:
            return comp(json.dumps({"verdict": "allow", "reason": "docstring"}))
        if "independent contractor in a work market" in text:
            return comp(json.dumps({"decision": "accept", "reason": "aligned",
                                    "redirect_model": None,
                                    "scope_suggestion": None}))
        if "single, scoped code change" in text or "UNIFIED DIFF" in text:
            return comp(CHANGED)
        raise AssertionError("unexpected LLM call:\n" + text[:1200])

    def post(self, url, api_key, payload, timeout=45):
        self.calls.append(("POST", url, payload))
        text = "\n".join(str(msg.get("content") or "")
                         for msg in payload.get("messages", []))
        return 200, self.answer(text)


TRANSPORT = LaneTransport(models=model_entries())
http_mod.HttpTransport = lambda *a, **kw: TRANSPORT
for _mod in list(sys.modules.values()):
    if (getattr(_mod, "__name__", "").startswith("harness")
            and getattr(_mod, "HttpTransport", None) is not None):
        setattr(_mod, "HttpTransport", lambda *a, **kw: TRANSPORT)

# Instrumentation keeps the production implementations underneath.
RESERVATIONS = []
EXECUTORS = []
GOVERNORS = []
PLANS = []

_RealReserver = executor_mod.NodeReserver


class RecordingReserver(_RealReserver):
    def reserve(self, node):
        token = super().reserve(node)
        RESERVATIONS.append((node.node_id, token[1], self.run_ceiling))
        return token


executor_mod.NodeReserver = RecordingReserver


class RecordingExecutor(executor_mod.PlanExecutor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        EXECUTORS.append(self)


agent_mod.PlanExecutor = RecordingExecutor

_RealEngineFor = session_mod.engine_for


def recording_engine_for(settings, api_key, gov, ledger, router):
    GOVERNORS.append(gov)
    return _RealEngineFor(settings, api_key, gov, ledger, router)


session_mod.engine_for = recording_engine_for

_RealPlanRound = agent_mod.AutonomousAgent._plan_round


def spy_plan_round(self, goal, candidate_files, gov, confirm=None):
    plan = _RealPlanRound(self, goal, candidate_files, gov, confirm=confirm)
    PLANS.append([(n["node_id"], n.get("target_files"),
                   (n.get("route") or {}).get("cost_ceiling"))
                  for n in plan.get("nodes", [])])
    return plan


agent_mod.AutonomousAgent._plan_round = spy_plan_round

DAGS = []
JUDGE = []


def orchestrator_chat_fn(self, gov=None):
    def chat_fn(prompt_text):
        if "decomposing a development task" in prompt_text:
            return DAGS.pop(0)
        if "completion judge" in prompt_text:
            return JUDGE.pop(0)
        if "file-triage pass" in prompt_text:
            return json.dumps({"files": ["a.py"]})
        raise AssertionError("unscripted orchestrator prompt:\n"
                             + prompt_text[:600])
    return chat_fn


agent_mod.AutonomousAgent._orchestrator_chat_fn = orchestrator_chat_fn


def dag(files):
    return json.dumps({"nodes": [
        {"node_id": f"n{i}", "instruction": f"Add a module docstring to {f}",
         "target_files": [f], "dependencies": []}
        for i, f in enumerate(files, 1)]})


def fresh_repo(files):
    repo = pathlib.Path(tempfile.mkdtemp(prefix="harness-behaviour-repo-"))
    for name in files:
        (repo / name).write_text(ORIGINAL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=b@x", "-c", "user.name=b",
                    "commit", "-qm", "seed"], cwd=repo, check=True)
    return repo


def banner(text):
    print("\n" + "=" * 72 + f"\n{text}\n" + "=" * 72)


failures = []


def check(label, condition, detail=""):
    print(f"  [{'PASS' if condition else 'FAIL'}] {label}"
          + (f"  -- {detail}" if detail else ""))
    if not condition:
        failures.append(label)


# ----------------------------------------------------- A: two-round free run
banner("A. live GUI lane: 2 orchestration rounds, parallel, isolated, free")
RESERVATIONS.clear()
EXECUTORS.clear()
GOVERNORS.clear()
PLANS.clear()
DAGS[:] = [dag(["a.py"]), dag(["b.py", "c.py"])]
JUDGE[:] = [
    json.dumps({"complete": False, "remaining": "b.py and c.py need docstrings",
                "reason": "only a.py was touched"}),
    json.dumps({"complete": True, "remaining": "", "reason": "all three done"}),
]
repo = fresh_repo(["a.py", "b.py", "c.py"])
result = server.run_chat_task(
    "behaviour-A",
    {"prompt": "Add a module docstring to a.py", "root_dir": str(repo),
     "auto_apply": True},
    lambda: False)

nodes = [r for r in result.get("results", []) if isinstance(r, dict)]
print(f"  status={result.get('status')!r} rounds={result.get('orchestrator_rounds')}"
      f" results={len(nodes)} envelope_cost=${result.get('cost')}")
print(f"  node statuses: {[r.get('status') for r in nodes]}")
print(f"  plans: {PLANS}")
print(f"  reservations: {RESERVATIONS}")
print(f"  executors: {[(e.workers, e.isolator is not None) for e in EXECUTORS]}")
gov = GOVERNORS[-1]
print(f"  governor: ceiling=${gov.max_cost:.6f} spent=${gov.spent:.6f}"
      f" outstanding=${gov.outstanding:.6f} remaining=${gov.remaining():.6f}"
      f" gate_cost=${(result.get('confirmation') or {}).get('cost')}")
for name in ("a.py", "b.py", "c.py"):
    body = (repo / name).read_text(encoding="utf-8")
    print(f"  {name}: {'modified' if body != ORIGINAL else 'UNCHANGED'}")
print("  git status: "
      + repr(subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                            capture_output=True, text=True).stdout.strip()))

check("both rounds ran", result.get("orchestrator_rounds") == 2)
check("all 3 nodes dispatched across the two rounds",
      len(RESERVATIONS) == 3 and len(nodes) == 3,
      f"{len(RESERVATIONS)} reservations, {len(nodes)} results")
check("every node succeeded",
      all(r.get("status") == "ok" for r in nodes),
      str([r.get("status") for r in nodes]))
check("a fresh executor per round", len(EXECUTORS) == 2)
check("parallel workers and isolation engaged",
      all(e.workers == 4 and e.isolator is not None for e in EXECUTORS))
check("every free node reserved $0.00",
      all(amount == 0.0 for _, amount, _ in RESERVATIONS), str(RESERVATIONS))
check("the lane passed its real run ceiling",
      all(abs(ceiling - gov.max_cost) < 1e-12 for _, _, ceiling in RESERVATIONS))
check("reservations released (no leak into round 2)", gov.outstanding == 0.0,
      f"outstanding=${gov.outstanding}")
check("ALL THREE edits reached the tree",
      all((repo / n).read_text(encoding="utf-8") == CHANGED
          for n in ("a.py", "b.py", "c.py")),
      repr({n: (repo / n).read_text(encoding="utf-8")
            for n in ("a.py", "b.py", "c.py")}))
check("envelope cost is the sum of the node results it reports",
      abs(round(sum(float(r.get("cost") or 0.0) for r in nodes), 6)
          - float(result.get("cost") or 0.0)) < 1e-9,
      f"nodes=${round(sum(float(r.get('cost') or 0.0) for r in nodes), 6)}"
      f" envelope=${result.get('cost')}")
check("the governor's spend covers the envelope plus the gate",
      gov.spent >= float(result.get("cost") or 0.0)
      and abs(gov.remaining() - (gov.max_cost - gov.spent)) < 1e-12,
      f"spent=${gov.spent} envelope=${result.get('cost')}"
      f" gate=${(result.get('confirmation') or {}).get('cost')}")
check("status ok", result.get("status") == "ok")

# ------------------------------------- B: a node that genuinely cannot fit
banner("B. live GUI lane: ceiling $0.005 is under every paid tier ceiling")
os.environ["HARNESS_MAX_COST"] = "0.005"
os.environ["HARNESS_USE_FREE"] = "0"
RESERVATIONS.clear()
EXECUTORS.clear()
GOVERNORS.clear()
PLANS.clear()
DAGS[:] = [dag(["a.py"])] * 4
JUDGE[:] = [json.dumps({"complete": False, "remaining": "still missing",
                        "reason": "node failed"})] * 4
repo2 = fresh_repo(["a.py"])
result2 = server.run_chat_task(
    "behaviour-B",
    {"prompt": "Add a module docstring to a.py", "root_dir": str(repo2),
     "auto_apply": True},
    lambda: False)
nodes2 = [r for r in result2.get("results", []) if isinstance(r, dict)]
errors = [str(r.get("error", "")) for r in nodes2]
print(f"  settings: max_cost={load_settings().max_cost}"
      f" use_free={load_settings().use_free}")
print(f"  planned routes (node, targets, ceiling): {PLANS}")
print(f"  status={result2.get('status')!r} results={len(nodes2)}"
      f" rounds={result2.get('orchestrator_rounds')}")
print(f"  node statuses: {[r.get('status') for r in nodes2]}")
print(f"  first error: {errors[0][:240] if errors else '(none)'}")
print(f"  reservations attempted: {RESERVATIONS}")
gov2 = GOVERNORS[-1] if GOVERNORS else None
if gov2 is not None:
    print(f"  governor: ceiling=${gov2.max_cost:.6f} spent=${gov2.spent:.6f}"
          f" outstanding=${gov2.outstanding:.6f}")
print(f"  a.py unchanged: "
      f"{(repo2 / 'a.py').read_text(encoding='utf-8') == ORIGINAL}")

check("the run reported honest failure, not a crash",
      result2.get("status") == "failed", str(result2.get("status")))
check("the refusal names the remaining budget and the ceiling",
      any("can still afford" in e for e in errors), str(errors[:1]))
check("nothing was written",
      (repo2 / "a.py").read_text(encoding="utf-8") == ORIGINAL)
check("no liability left behind",
      gov2 is not None and gov2.outstanding == 0.0,
      f"outstanding={gov2.outstanding if gov2 else '?'}")
check("the honest remainder is reported",
      "still missing" in str(result2.get("remaining_scope")),
      str(result2.get("remaining_scope")))

banner("RESULT")
print(f"  checks failed: {len(failures)} {failures}")
sys.exit(1 if failures else 0)
