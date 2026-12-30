"""#969: worktree merge is a compare-and-swap on the exact base it read.

Concurrent merge strides used to race on the shared repository index and HEAD.
One could compute its merge from a base that another stride had already
replaced, then fail noisily or leave the tree dirty / drop a concurrent file.
The cure serialises local merges and updates HEAD only if it still points at
the exact commit and tree captured for this merge attempt.
"""
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

from harness import worktree
from harness.errors import HarnessError
from harness.worktree import WorktreeIsolation

GIT = shutil.which("git") is not None


def _git(repo, *args):
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                            text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


@unittest.skipUnless(GIT, "optional deps: git not available")
class MergeCompareAndSwapTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@t")
        _git(self.repo, "config", "user.name", "t")
        with open(os.path.join(self.repo, "base.txt"), "w") as f:
            f.write("base\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.iso = WorktreeIsolation(repo=self.repo)

    def tearDown(self):
        wt_root = os.path.join(self.repo, ".harness", "wt")
        if os.path.isdir(wt_root):
            for name in os.listdir(wt_root):
                self.iso.discard({"path": os.path.join(wt_root, name),
                                  "branch": f"harness/{name}"})
        self.dir.cleanup()

    def _branch_with_change(self, name, filename, text):
        handle = self.iso.create(name)
        with open(os.path.join(handle["path"], filename), "w") as f:
            f.write(text)
        _git(handle["path"], "add", ".")
        _git(handle["path"], "commit", "-q", "-m", name)
        self.assertIn("base_tree", handle)
        return handle

    def _merge_concurrently(self, first, second):
        barrier = threading.Barrier(2)
        outcomes = {}

        def run(key, handle):
            barrier.wait()
            try:
                self.iso.merge(handle)
                outcomes[key] = "ok"
            except HarnessError as exc:
                outcomes[key] = f"conflict:{exc}"

        threads = [threading.Thread(target=run, args=("one", first)),
                   threading.Thread(target=run, args=("two", second))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return outcomes

    def test_concurrent_merges_of_different_files_both_land(self):
        first = self._branch_with_change("task_a", "a.txt", "from a\n")
        second = self._branch_with_change("task_b", "b.txt", "from b\n")
        outcomes = self._merge_concurrently(first, second)
        self.assertEqual(outcomes, {"one": "ok", "two": "ok"})
        with open(os.path.join(self.repo, "a.txt")) as f:
            self.assertEqual(f.read(), "from a\n")
        with open(os.path.join(self.repo, "b.txt")) as f:
            self.assertEqual(f.read(), "from b\n")
        # The tree is clean apart from the isolation scaffold.
        with open(os.path.join(self.repo, "base.txt")) as f:
            self.assertEqual(f.read(), "base\n")
        self.assertEqual(
            _git(self.repo, "status", "--porcelain").strip(), "?? .harness/")

    def test_concurrent_merges_of_same_file_conflict_cleanly(self):
        first = self._branch_with_change("task_same_a", "base.txt", "from a\n")
        second = self._branch_with_change("task_same_b", "base.txt", "from b\n")
        outcomes = self._merge_concurrently(first, second)
        oks = [value for value in outcomes.values() if value == "ok"]
        conflicts = [value for value in outcomes.values()
                     if value.startswith("conflict:")]
        self.assertEqual(len(oks), 1, outcomes)
        self.assertEqual(len(conflicts), 1, outcomes)
        self.assertIn("conflict", conflicts[0])
        with open(os.path.join(self.repo, "base.txt")) as f:
            winning = f.read()
        self.assertIn(winning, ("from a\n", "from b\n"))
        self.assertNotIn("<<<<<<<", winning)
        # A refused merge leaves no conflicted index or staged debris.
        self.assertEqual(
            _git(self.repo, "status", "--porcelain").strip(), "?? .harness/")

    def test_merge_refuses_when_head_moves_during_the_attempt(self):
        handle = self._branch_with_change("task_cas", "cas.txt", "branch\n")
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            if (not injected and repo == self.repo and args
                    and args[0] == "merge-tree"):
                injected.append(True)
                with open(os.path.join(self.repo, "concurrent.txt"), "w") as f:
                    f.write("landed concurrently\n")
                original(self.repo, "add", "concurrent.txt")
                original(self.repo, "commit", "-q", "-m", "concurrent commit")
            return original(repo, *args)

        worktree._git = racing_git
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree._git = original
        text = str(caught.exception).lower()
        self.assertIn("conflict", text)
        self.assertIn("moved", text)
        # The concurrent commit survives, and the stale branch was not merged.
        with open(os.path.join(self.repo, "concurrent.txt")) as f:
            self.assertEqual(f.read(), "landed concurrently\n")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))


if __name__ == "__main__":
    unittest.main()
