"""Throwaway: why doesn't the conflicting merge conflict?"""
import os
import subprocess
import tempfile

def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    print(f"$ git -C {os.path.basename(repo)} {' '.join(args)} -> {p.returncode}")
    if p.stdout.strip():
        print("  out:", p.stdout.strip()[:200])
    if p.stderr.strip():
        print("  err:", p.stderr.strip()[:200])
    return p

repo = tempfile.mkdtemp()
git(repo, "init", "-q")
git(repo, "config", "user.email", "t@t")
git(repo, "config", "user.name", "t")
with open(os.path.join(repo, "base.txt"), "w") as f:
    f.write("base\n")
git(repo, "add", ".")
git(repo, "commit", "-q", "-m", "base")

wtA = os.path.join(repo, ".harness", "wt", "a")
wtB = os.path.join(repo, ".harness", "wt", "b")
git(repo, "worktree", "add", "-b", "harness/a", wtA)
git(repo, "worktree", "add", "-b", "harness/b", wtB)

with open(os.path.join(wtA, "base.txt"), "a") as f:
    f.write("from a\n")
git(wtA, "add", ".")
git(wtA, "commit", "-q", "-m", "a")
git(repo, "merge", "--no-ff", "--no-edit", "harness/a")

with open(os.path.join(wtB, "base.txt"), "w") as f:
    f.write("base conflict\n")
git(wtB, "add", ".")
git(wtB, "commit", "-q", "-m", "b")
git(wtB, "log", "--oneline", "-3")
git(repo, "merge", "--no-ff", "--no-edit", "harness/b")
