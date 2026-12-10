"""Minimal reproduction: the isolation lane's merge contract.

The executor's workers (the real lanes' `apply_node`/`_apply_edit` -> the
engine's atomic write) write files INSIDE the worktree but never commit.
`git merge` of a branch with uncommitted work is "Already up to date", so the
node reports ok while its edit never reaches the tree.
"""
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.worktree import WorktreeIsolation, _git  # noqa: E402

repo = tempfile.mkdtemp(prefix="harness-iso-")
_git(repo, "init", "-q")
with open(os.path.join(repo, "target.py"), "w", encoding="utf-8") as f:
    f.write("x = 1\n")
_git(repo, "add", ".")
_git(repo, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q",
     "-m", "base")

iso = WorktreeIsolation(repo=repo)
h = iso.create("n1")
# Exactly what the production worker does: write the file, no commit.
with open(os.path.join(h["path"], "target.py"), "w", encoding="utf-8") as f:
    f.write('"""Doc."""\n\nx = 1\n')
print("worktree file:", repr(open(os.path.join(h["path"], "target.py"),
                                  encoding="utf-8").read()))
print("audit (declared target.py):", iso.audit(h, ["target.py"]))
status_before = subprocess.run(["git", "-C", repo, "show", "HEAD:target.py"],
                               capture_output=True, text=True).stdout
iso.merge(h)
main_after = open(os.path.join(repo, "target.py"), encoding="utf-8").read()
print("HEAD before merge:", repr(status_before))
print("main tree after merge:", repr(main_after))
print("WRITE LANDED:", main_after != "x = 1\n")
iso.discard(h)
