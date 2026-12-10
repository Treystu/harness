"""Live proof of gate ownership in the plan lanes.

Real lanes end to end (parser -> compose_plan -> PlanExecutor -> real
ApplyEngine -> real verification gate as a subprocess); only the LLM HTTP
boundary is substituted (the repo's own tests._fake transport) and the
ledger path is redirected into the temp repo so the probe cannot touch the
operator's ledger.

Run: python tmp/gate_owner_probe.py
"""
import json
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch

REPO = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, REPO)

from harness.session import ledger_for  # noqa: E402
from tests._fake import FakeTransport, comp, consent, m  # noqa: E402

ORIGINAL = "def add(a, b):\n    return a + b\n"
CHANGED = "def add(a, b):\n    return a + b + 0\n"

FAILURES = []
CHECKS = [0]


def check(label, ok, detail=""):
    CHECKS[0] += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}{(' -- ' + str(detail)) if detail else ''}")
    if not ok:
        FAILURES.append(label)


def make_repo(names=("util.py",)):
    d = tempfile.mkdtemp(prefix="gate_owner_")

    def run(*a):
        return subprocess.run(list(a), cwd=d, check=True, capture_output=True)

    run("git", "init", "-q")
    run("git", "config", "user.email", "probe@example.invalid")
    run("git", "config", "user.name", "probe")
    for name in names:
        with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
            fh.write(ORIGINAL)
    run("git", "add", "-A")
    run("git", "commit", "-qm", "init")
    return d


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def models():
    ids = {"google/gemma-4-31b-it:free", "z-ai/glm-5.3-flash",
           "deepseek/deepseek-chat", "inclusionai/ling-2.6-flash"}
    return [m(i) for i in sorted(ids)]


class SpyEngine:
    """Observe the verify_cmd each node write carries, then delegate."""

    def __init__(self, engine):
        self._engine = engine
        self.gates = []

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def apply_edit(self, **kwargs):
        self.gates.append(kwargs.get("verify_cmd"))
        return self._engine.apply_edit(**kwargs)


def settings_for(ledger_path):
    from harness.config import load_settings
    s = load_settings()
    s.ledger_path = ledger_path
    s.use_free = True
    s.hourglass_confirm = False
    s.hourglass_require_attestation = False
    return s


def run_cli(repo, argv, posts):
    """Drive the real cli.main in `repo` with a scripted LLM boundary."""
    from harness import cli, session

    out = os.path.join(repo, "out.json")
    settings = settings_for(os.path.join(repo, "ledger.jsonl"))
    fake = FakeTransport(models=models(), posts=posts)
    real_session = session.apply_session
    spy = SpyEngine(real_session(settings))

    with patch.object(cli, "load_settings", return_value=settings), \
         patch.object(session, "HttpTransport", return_value=fake), \
         patch.object(session, "resolve_api_key", return_value="sk-test"), \
         patch.object(cli, "HttpTransport", return_value=fake), \
         patch.object(cli, "_session", return_value=spy):
        cwd = os.getcwd()
        os.chdir(repo)
        try:
            code = cli.main(list(argv) + ["--out", out])
        except SystemExit as exc:
            code = exc.code
        finally:
            os.chdir(cwd)
    envelope = json.loads(read(out)) if os.path.exists(out) else {}
    return code, envelope, spy


def cli_single_lane():
    print("\n=== CLI lane: `harness plan --execute` (single node, real cli.main) ===")
    repo = make_repo()
    code, envelope, spy = run_cli(
        repo, ["plan", "--goal", "add +0 to the add function", "--file", "util.py",
               "--execute", "--no-confirm", "--no-attestation"],
        [comp(CHANGED) for _ in range(6)])
    node = (envelope.get("results") or [{}])[0]
    gate = (spy.gates or [None])[0]
    print("  exit:", code, "status:", envelope.get("status"), "gate:", gate)
    check("CLI lane ran to completion", code in (0, None), code)
    check("CLI reported ok", envelope.get("status") == "ok", envelope.get("status"))
    check("the file on disk really changed",
          read(os.path.join(repo, "util.py")) == CHANGED)
    check("the write carried a verification gate", bool(gate), gate)
    check("the gate ran and passed",
          (node.get("verify") or {}).get("passed") is True, node.get("verify"))


def cli_parallel_lane():
    """Two independent nodes -> worktree isolation -> the gate must follow the
    node into its own worktree (the plan's root would compile the unedited
    copy, which passes and proves nothing)."""
    print("\n=== CLI lane, parallel isolated: gate re-rooted into the worktree ===")
    repo = make_repo(("a.py", "b.py"))
    decomposition = json.dumps({"nodes": [
        {"node_id": "n1", "instruction": "add +0 to the add function",
         "target_files": ["a.py"], "dependencies": []},
        {"node_id": "n2", "instruction": "add +0 to the add function",
         "target_files": ["b.py"], "dependencies": []}]})
    code, envelope, spy = run_cli(
        repo, ["plan", "--goal", "add +0 in both modules", "--file", "a.py",
               "--file", "b.py", "--execute", "--no-confirm", "--no-attestation",
               "--decompose-llm"],
        [comp(decomposition), comp(CHANGED), comp(CHANGED)])
    print("  exit:", code, "status:", envelope.get("status"))
    for g in spy.gates:
        print("  gate:", g)
    check("CLI parallel lane reported ok", envelope.get("status") == "ok",
          envelope.get("status"))
    check("both nodes completed", envelope.get("completed_nodes") == 2,
          envelope.get("completed_nodes"))
    check("both files changed on disk",
          read(os.path.join(repo, "a.py")) == CHANGED
          and read(os.path.join(repo, "b.py")) == CHANGED)
    check("every node write carried a gate", all(spy.gates), spy.gates)
    check("both gates passed",
          all((r.get("verify") or {}).get("passed") is True
              for r in envelope.get("results", [])),
          [r.get("verify") for r in envelope.get("results", [])])
    check("each gate names the WORKTREE the node wrote in, not the repo copy",
          bool(spy.gates) and all(os.path.join(".harness", "wt") in str(g)
                                  for g in spy.gates), spy.gates)


def mcp_lane():
    print("\n=== MCP lane: `mcp plan_and_execute` (real McpServer._invoke) ===")
    repo = make_repo()
    settings = settings_for(os.path.join(repo, "ledger.jsonl"))
    fake = FakeTransport(models=models(),
                         posts=[consent("accept", "fits"), comp(CHANGED),
                                comp(CHANGED), comp(CHANGED)])
    from harness import session
    from harness.mcp import McpServer

    spy = SpyEngine(session.apply_session(settings))
    cwd = os.getcwd()
    os.chdir(repo)
    try:
        server = McpServer(
            transport=fake, api_key="sk-test", governor=spy._engine.governor,
            ledger=ledger_for(settings, caller="mcp-probe"),
            router=spy._engine.router, engine=spy, allow_write=True,
            allow_verify=True, use_free=True,
            hourglass={"confirm": False, "isolate": True, "parallel": True,
                       "require_diff_authorization": False})
        envelope = server._invoke("plan_and_execute", {
            "goal": "add +0 to the add function", "file": ["util.py"],
            "execute": True, "allow_write": True, "confirm": False,
            "require_diff_authorization": False})
    finally:
        os.chdir(cwd)

    node = (envelope.get("results") or [{}])[0]
    gate = (spy.gates or [None])[0]
    print("  status:", envelope.get("status"), "node:", node.get("status"),
          "gate:", gate)
    if node.get("status") != "ok":
        print("  NODE:", json.dumps(node, indent=2)[:1500])
    check("MCP lane reported ok", envelope.get("status") == "ok", envelope.get("status"))
    check("MCP completed its node", envelope.get("completed_nodes") == 1,
          envelope.get("completed_nodes"))
    check("the MCP write really changed the file",
          read(os.path.join(repo, "util.py")) == CHANGED)
    check("the MCP write carried a verification gate", bool(gate), gate)
    check("the MCP gate ran and passed",
          (node.get("verify") or {}).get("passed") is True, node.get("verify"))


if __name__ == "__main__":
    cli_single_lane()
    cli_parallel_lane()
    mcp_lane()
    print(f"\n{CHECKS[0] - len(FAILURES)}/{CHECKS[0]} checks passed")
    if FAILURES:
        print("FAILED:", FAILURES)
        sys.exit(1)
