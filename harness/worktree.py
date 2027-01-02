"""Git-worktree isolation for parallel DAG execution (M3).

Partition rule (frontier consensus, 2026-09-17 — see
docs/hourglass-micro-requests.md): nodes executing CONCURRENTLY in a stage
each get an isolated ``git worktree`` + branch; nodes executing SERIALLY
share the working tree under the per-path mutex. Isolated branches merge
back in topological order (node-id tiebreak — the executor's stage order
is already topological, and within a stage ids sort deterministically);
on merge conflict the node's result becomes ``merge_conflict`` and its
changes are discarded, never force-merged. Before accepting, the
worktree's changes are audited against the node's declared target files:
undeclared writes reject the node (fail-closed), because declared
disjointness cannot establish independence when a model writes outside
its declaration. PR/forge creation is NOT here — branches stay local;
opt-in forge flow is a separate future concern.

Git is host tooling invoked via subprocess (stdlib only). When git or the
repo is unavailable, isolation degrades loudly to shared-tree mutex
execution — the caller decides whether that is acceptable; planning may
degrade, spending may not (no cost semantics live here).
"""
import os
import threading
import uuid

from .errors import HarnessError
from . import osal

GIT_TIMEOUT = 30

_MERGE_LOCKS = {}
_MERGE_LOCKS_GUARD = threading.Lock()


def _repo_merge_lock(repo):
    """One in-process merge lock per canonical repository path."""
    key = os.path.normcase(os.path.abspath(repo))
    with _MERGE_LOCKS_GUARD:
        lock = _MERGE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _MERGE_LOCKS[key] = lock
        return lock


def _declared_relpaths(declared, *roots):
    """Declared targets as paths relative to the worktree.

    Lanes differ: the agent's plan carries repo-relative targets while the
    MCP lane's planned nodes carry ABSOLUTE ones. Either form has to become a
    worktree-relative pathspec, or git rejects it as "outside repository" and
    the audit compares it against nothing -- flagging the node's own declared
    write as undeclared. Anything outside the tree is dropped (never a way to
    commit stray paths).
    """
    prefixes = [str(r).replace("\\", "/").rstrip("/") + "/"
                for r in roots if r]
    out = []
    for raw in declared or []:
        p = str(raw).replace("\\", "/")
        for prefix in prefixes:
            if p.startswith(prefix):
                p = p[len(prefix):]
                break
        if p.startswith("./"):
            p = p[2:]
        if p and p != "." and not p.startswith("../") and p != "..":
            out.append(p)
    return out


def _git(repo, *args):
    """One git subprocess in ``repo``; HarnessError on failure.

    osal.run is the only process launcher (PLAT-osal): argv list, no shell,
    so a repo path with a space or a backslash behaves the same everywhere.
    """
    result = osal.run(["git", "-C", repo, *args], timeout=GIT_TIMEOUT)
    if result.returncode != 0:
        raise HarnessError(
            f"git {' '.join(args[:2])} failed: "
            f"{(result.stderr or result.stdout).strip()[:300]}")
    return result.stdout


class WorktreeIsolation:
    """Create/audit/merge/discard per-node git worktrees (one per node)."""

    def __init__(self, repo=None):
        self.repo = os.path.abspath(repo or os.getcwd())

    def available(self):
        """True when the tree is a git repo and git runs at all."""
        try:
            _git(self.repo, "rev-parse", "--is-inside-work-tree")
            return True
        except HarnessError:
            return False

    def _declared(self, handle, declared):
        """This node's declared targets, worktree-relative (see
        :func:`_declared_relpaths`)."""
        return _declared_relpaths(declared, handle.get("path"), self.repo)

    def create(self, node_id):
        """Isolated worktree + branch for one node. Returns the handle
        (``base`` pins the branch point so the audit sees committed work
        relative to it, not just a post-commit-clean status).

        DF-AUDIT-2: node ids are caller-supplied and often reused across
        runs (e.g. the default DAG names its nodes ``task_1``, ``task_2``,
        ...), so the branch/path name carries a per-call unique suffix
        (pid + short uuid) on top of the node id. Two concurrent processes
        isolating a node with the same id -- concurrent audit/plan runs
        against the same repo -- then never collide on the same worktree
        path or branch name, and a crashed run's leftover branch never
        blocks a later run that reuses the same node id.
        """
        clean_id = "".join(c if c.isalnum() or c in "-_" else "-" for c in node_id)
        safe_id = f"{clean_id}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        branch = f"harness/{safe_id}"
        path = os.path.join(self.repo, ".harness", "wt", safe_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            _git(self.repo, "worktree", "remove", "--force", path)
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        base_tree = _git(self.repo, "rev-parse", f"{base}^{{tree}}").strip()
        _git(self.repo, "worktree", "add", "-b", branch, path)
        return {"node_id": node_id, "path": path, "branch": branch,
                "base": base, "base_tree": base_tree}

    def audit(self, handle, declared):
        """Undeclared changes in the worktree (paths relative to the repo
        root, forward-slash normalized): the branch's committed diff against
        its base PLUS uncommitted/untracked leftovers. Empty means the node
        wrote only what it declared."""
        changed = set()
        diff = _git(handle["path"], "diff", "--name-only", handle["base"], "HEAD")
        changed.update(line.strip().replace("\\", "/")
                       for line in diff.splitlines() if line.strip())
        por = _git(handle["path"], "status", "--porcelain", "-uall")
        for line in por.splitlines():
            if not line.strip():
                continue
            rel = line[3:].strip().strip('"').replace("\\", "/")
            if rel.startswith(".harness/"):
                continue
            changed.add(rel)
        declared_norm = set(self._declared(handle, declared))

        def generated_by_verification(path):
            # ``py_compile`` is the default Python gate. Its __pycache__ and
            # .pyc outputs are verification artifacts, not model writes; if
            # they enter the undeclared-write set, every isolated Python node
            # is rejected after its gate has actually passed.
            parts = path.split("/")
            return "__pycache__" in parts or path.endswith(".pyc")

        return sorted(c for c in changed
                      if not generated_by_verification(c)
                      and not any(c == d or c.startswith(d + "/")
                                  for d in declared_norm))

    def commit(self, handle, paths=None):
        """Commit the node's write INSIDE its worktree, so the branch
        actually carries it. Returns True when a commit was made.

        A worker writes files; a branch only carries what the worktree
        *committed*. Merging an uncommitted worktree reports "Already up to
        date": the node's edit silently never reaches the tree while the
        node still reports ok and its gate passed inside the worktree --
        exactly the fake success this lane exists to prevent. The audit has
        already run, so "declared paths" (or, when a caller names none,
        everything except the ``.harness/`` scaffolding) is precisely the
        node's declared work.
        """
        specs = self._declared(handle, paths)
        if not specs:
            specs = [".", ":(exclude).harness"]
        dirty = _git(handle["path"], "status", "--porcelain", "-uall",
                     "--", *specs)
        if not dirty.strip():
            return False
        # -f: a declared target may legitimately be ignored (e.g. tmp/x.py);
        # the audit already refused anything the node did not declare.
        _git(handle["path"], "add", "-A", "-f", "--", *specs)
        _git(handle["path"], "-c", "user.name=harness",
             "-c", "user.email=harness@local", "commit", "-q", "--no-verify",
             "-m", f"harness node {handle.get('node_id', '')} isolated work")
        return True

    def _head_identity(self):
        """Exact checked-out identity: symbolic ref target or detached HEAD."""
        result = osal.run(["git", "-C", self.repo, "symbolic-ref", "-q",
                           "HEAD"], timeout=GIT_TIMEOUT)
        if result.returncode == 0:
            return ("ref", result.stdout.strip())
        return ("detached", None)

    def _head_snapshot(self):
        commit = _git(self.repo, "rev-parse", "HEAD").strip()
        tree = _git(self.repo, "rev-parse", f"{commit}^{{tree}}").strip()
        return commit, tree, self._head_identity()

    def _capture_merge_base(self):
        """Capture exact commit id, tree, and checked-out ref identity."""
        commit, tree, identity = self._head_snapshot()
        return commit, tree, identity

    def _index_tree(self):
        return _git(self.repo, "write-tree").strip()

    def _tracked_clean(self):
        return osal.run(["git", "-C", self.repo, "diff", "--quiet"],
                        timeout=GIT_TIMEOUT).returncode == 0

    def merge(self, handle, paths=None):
        """Merge the node's branch into the starting tree by exact CAS.

        The merge tree is computed without touching the repository, a merge
        commit is built from the captured base commit, and the checked-out
        destination ref is advanced only if its exact full symbolic target
        (or detached identity) still resolves to the captured commit. If a
        detected external writer switches branches, moves HEAD, or changes
        the index/worktree, the merge is refused; detected external state is
        not overwritten. The lock is in-process only and the ref, index and
        worktree steps are not one transaction, so an uncoordinated writer can
        still race (docs/architecture.md); final actual HEAD/tree/worktree verified.
        """
        self.commit(handle, paths)
        branch = handle["branch"]
        with _repo_merge_lock(self.repo):
            branch_commit = _git(
                self.repo, "rev-parse", "--verify",
                f"refs/heads/{branch}").strip()
            base_commit, base_tree, identity = self._capture_merge_base()
            if branch_commit == base_commit:
                return
            ancestor = osal.run(
                ["git", "-C", self.repo, "merge-base", "--is-ancestor",
                 branch_commit, base_commit], timeout=GIT_TIMEOUT)
            if ancestor.returncode == 0:
                return
            try:
                merged = _git(
                    self.repo, "merge-tree", "--write-tree", "--no-messages",
                    base_commit, branch_commit)
            except HarnessError as exc:
                raise HarnessError(
                    f"merge conflict: branch {branch} overlaps base "
                    f"{base_commit}: {exc}") from exc
            lines = [line.strip() for line in merged.splitlines()
                     if line.strip()]
            if not lines:
                raise HarnessError(
                    f"merge conflict: git merge-tree returned no tree for "
                    f"{branch}")
            merged_tree = lines[0].split()[0]
            merge_commit = _git(
                self.repo, "-c", "user.name=harness", "-c",
                "user.email=harness@local", "commit-tree", merged_tree,
                "-p", base_commit, "-p", branch_commit, "-m",
                f"Merge branch '{branch}'").strip()

            # Refuse any destination drift before touching the checked-out
            # ref: same-base branch switches change the symbolic target even
            # though the oid CAS alone would still succeed.
            current_commit, current_tree, current_identity = \
                self._head_snapshot()
            if (current_commit != base_commit or current_tree != base_tree
                    or current_identity != identity):
                raise HarnessError(
                    f"merge conflict: HEAD moved from {base_commit} "
                    f"(tree {base_tree}, {identity[0]}) to {current_commit} "
                    f"(tree {current_tree}, {current_identity[0]}); "
                    f"refusing to overwrite")
            if self._index_tree() != base_tree or not self._tracked_clean():
                raise HarnessError(
                    f"merge conflict: index or worktree changed from "
                    f"captured base {base_commit} (tree {base_tree}); "
                    f"refusing to overwrite")

            destination = identity[1] if identity[0] == "ref" else "HEAD"
            updated = osal.run(
                ["git", "-C", self.repo, "update-ref", destination,
                 merge_commit, base_commit], timeout=GIT_TIMEOUT)
            if updated.returncode != 0:
                try:
                    current = _git(self.repo, "rev-parse", "HEAD").strip()
                except HarnessError:
                    current = "unknown"
                raise HarnessError(
                    f"merge conflict: branch moved during merge: HEAD moved "
                    f"from {base_commit} (tree {base_tree}) to {current}; "
                    f"refusing to overwrite") from None
            try:
                _git(self.repo, "read-tree", "-m", "-u", base_tree,
                     merged_tree)
            except HarnessError:
                # The ref CAS already committed the new head; restore only
                # if it is still ours, then report the failed tree update.
                now_commit, _, now_identity = self._head_snapshot()
                if (now_commit == merge_commit and now_identity == identity):
                    osal.run(["git", "-C", self.repo, "update-ref",
                              destination, base_commit, merge_commit],
                             timeout=GIT_TIMEOUT)
                raise

            # Verify the final actual ref, index and worktree. An external
            # commit/update-ref in the ref-to-read-tree window must not turn
            # into a false success or get overwritten.
            by_commit, by_tree, by_identity = self._head_snapshot()
            ours = by_commit == merge_commit and by_identity == identity
            if not ours:
                # Put our own staged/read-tree result back to the external
                # head's tree only if the index and worktree are still ours;
                # never overwrite an external writer's edits.
                try:
                    if (self._index_tree() == merged_tree
                            and self._tracked_clean()):
                        _git(self.repo, "read-tree", "-m", "-u",
                             merged_tree, by_tree)
                except HarnessError:
                    pass
                raise HarnessError(
                    f"merge conflict: HEAD moved after ref update from "
                    f"{base_commit} (tree {base_tree}) to {by_commit} "
                    f"(tree {by_tree}, {by_identity[0]}); refusing to "
                    f"overwrite")
            if (by_tree != merged_tree or self._index_tree() != merged_tree
                    or not self._tracked_clean()
                    or _git(self.repo, "ls-files", "-u").strip()):
                # If an external writer touched index/worktree, leave its
                # edits alone and only release our ref if still ours.
                if self._index_tree() == merged_tree and self._tracked_clean():
                    osal.run(["git", "-C", self.repo, "update-ref",
                              destination, base_commit, merge_commit],
                             timeout=GIT_TIMEOUT)
                    osal.run(["git", "-C", self.repo, "read-tree", "-m",
                              "-u", merged_tree, base_tree],
                             timeout=GIT_TIMEOUT)
                raise HarnessError(
                    f"merge conflict: index or worktree changed during "
                    f"merge at HEAD {merge_commit}; refusing to overwrite")

    def discard(self, handle):
        """Remove the worktree and its branch (best-effort cleanup)."""
        try:
            _git(self.repo, "worktree", "remove", "--force", handle["path"])
        except HarnessError:
            pass
        try:
            _git(self.repo, "branch", "-D", handle["branch"])
        except HarnessError:
            pass
