"""Throwaway: print executor isolation results payloads."""
import os
import subprocess
import tempfile

from harness.dag import DAGNode, TaskDAG
from harness.executor import ConcurrentExecutor
from harness.worktree import WorktreeIsolation

def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if p.returncode:
        print(f"GIT FAIL {args}: {p.stderr[:150]}")
    return p

repo = tempfile.mkdtemp()
_git(repo, "init", "-q"); _git(repo, "config", "user.email", "t@t")
_git(repo, "config", "user.name", "t")
with open(os.path.join(repo, "base.txt"), "w") as f:
    f.write("base\n")
_git(repo, "add", "."); _git(repo, "commit", "-q", "-m", "base")
iso = WorktreeIsolation(repo=repo)
print("available:", iso.available())

n1 = DAGNode(node_id="task_1", instruction="a", target_files=("a.txt",))
n2 = DAGNode(node_id="task_2", instruction="b", target_files=("b.txt",))
dag = TaskDAG(nodes={"task_1": n1, "task_2": n2})

def worker(node, gate_cwd=None):
    base = gate_cwd or repo
    with open(os.path.join(base, node.target_files[0]), "w") as f:
        f.write(f"{node.node_id}\n")
    if gate_cwd:
        _git(gate_cwd, "add", ".")
        _git(gate_cwd, "commit", "-q", "-m", node.node_id)
    return {"status": "ok", "cost": 0.0}

results = ConcurrentExecutor(max_workers=2).execute_dag(dag, worker, isolator=iso)
for k, v in results.items():
    print(k, "->", v)
