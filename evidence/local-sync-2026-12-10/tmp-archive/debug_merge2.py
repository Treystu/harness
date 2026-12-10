"""Throwaway: exact test-sequence replication for the conflict test."""
import os
import subprocess
import tempfile

def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    print(f"$ {' '.join(args[:3])} -> {p.returncode} {p.stderr.strip()[:120]}")
    return p

repo = tempfile.mkdtemp()
git(repo, "init", "-q")
git(repo, "config", "user.email", "t@t")
git(repo, "config", "user.name", "t")
with open(os.path.join(repo, "base.txt"), "w") as f:
    f.write("base\n")
git(repo, "add", ".")
git(repo, "commit", "-q", "-m", "base")

from harness.worktree import WorktreeIsolation
iso = WorktreeIsolation(repo=repo)

h1 = iso.create("task_4a")
with open(os.path.join(h1["path"], "base.txt"), "a") as f:
    f.write("from a\n")
git(h1["path"], "add", ".")
git(h1["path"], "commit", "-q", "-m", "a")
iso.merge(h1)

h2 = iso.create("task_4b")
with open(os.path.join(h2["path"], "base.txt"), "w") as f:
    f.write("base conflict\n")
git(h2["path"], "add", ".")
git(h2["path"], "commit", "-q", "-m", "b")
try:
    iso.merge(h2)
    print("MERGE SUCCEEDED (no conflict) -- INVESTIGATE")
except Exception as exc:
    print("merge raised:", str(exc)[:150])
