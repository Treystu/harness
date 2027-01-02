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
import sys
import tempfile
import threading
import time
import unittest

from harness import worktree
from harness.errors import HarnessError
from harness.worktree import WorktreeIsolation

GIT = shutil.which("git") is not None


def _git(repo, *args):
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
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
                self.iso.discard({"path": os.path.join(wt_root, name), "branch": f"harness/{name}"})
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

        threads = [
            threading.Thread(target=run, args=("one", first)),
            threading.Thread(target=run, args=("two", second)),
        ]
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
        self.assertEqual(_git(self.repo, "status", "--porcelain").strip(), "?? .harness/")

    def test_concurrent_merges_of_same_file_conflict_cleanly(self):
        first = self._branch_with_change("task_same_a", "base.txt", "from a\n")
        second = self._branch_with_change("task_same_b", "base.txt", "from b\n")
        outcomes = self._merge_concurrently(first, second)
        oks = [value for value in outcomes.values() if value == "ok"]
        conflicts = [value for value in outcomes.values() if value.startswith("conflict:")]
        self.assertEqual(len(oks), 1, outcomes)
        self.assertEqual(len(conflicts), 1, outcomes)
        self.assertIn("conflict", conflicts[0])
        with open(os.path.join(self.repo, "base.txt")) as f:
            winning = f.read()
        self.assertIn(winning, ("from a\n", "from b\n"))
        self.assertNotIn("<<<<<<<", winning)
        # A refused merge leaves no conflicted index or staged debris.
        self.assertEqual(_git(self.repo, "status", "--porcelain").strip(), "?? .harness/")

    def test_merge_refuses_when_head_moves_during_the_attempt(self):
        handle = self._branch_with_change("task_cas", "cas.txt", "branch\n")
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            if not injected and repo == self.repo and args and args[0] == "merge-tree":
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

    def test_merge_refuses_same_base_branch_switch_during_attempt(self):
        """#969 P1: an oid CAS alone binds no symbolic ref identity."""
        handle = self._branch_with_change("task_switch", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            if not injected and repo == self.repo and args and args[0] == "merge-tree":
                injected.append(True)
                original(self.repo, "branch", "other", base)
                original(self.repo, "symbolic-ref", "HEAD", "refs/heads/other")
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
        # Neither the original branch nor the unrelated branch received it.
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD").strip(), base)
        self.assertEqual(_git(self.repo, "rev-parse", "refs/heads/other").strip(), base)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))

    def test_merge_refuses_external_head_after_ref_update(self):
        """#969 P1: external commit in the ref-to-read-tree window wins."""
        handle = self._branch_with_change("task_window", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        base_tree = _git(self.repo, "rev-parse", "HEAD^{tree}").strip()
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            if not injected and repo == self.repo and args and args[0] == "read-tree":
                injected.append(True)
                current = original(repo, "rev-parse", "HEAD").strip()
                external = original(
                    repo,
                    "-c",
                    "user.name=outside",
                    "-c",
                    "user.email=outside@local",
                    "commit-tree",
                    base_tree,
                    "-p",
                    base,
                    "-m",
                    "external commit",
                ).strip()
                original(repo, "update-ref", "HEAD", external, current)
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
        # The external commit survives; no false success or staged debris.
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^{tree}").strip(), base_tree)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))
        self.assertEqual(_git(self.repo, "status", "--porcelain").strip(), "?? .harness/")

    def test_merge_refuses_dirty_base_before_ref_update(self):
        handle = self._branch_with_change("task_dirty", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        with open(os.path.join(self.repo, "base.txt"), "w") as f:
            f.write("external edit\n")
        with self.assertRaises(HarnessError) as caught:
            self.iso.merge(handle)
        self.assertIn("index or worktree changed", str(caught.exception).lower())
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD").strip(), base)
        with open(os.path.join(self.repo, "base.txt")) as f:
            self.assertEqual(f.read(), "external edit\n")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))

    def test_merge_refuses_failed_ref_cas(self):
        handle = self._branch_with_change("task_casfail", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        original_run = worktree.osal.run
        injected = []

        def failing_run(argv, **kwargs):
            if not injected and "update-ref" in argv:
                injected.append(True)
                return subprocess.CompletedProcess(argv, 1, "", "synthetic CAS failure")
            return original_run(argv, **kwargs)

        worktree.osal.run = failing_run
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree.osal.run = original_run
        text = str(caught.exception).lower()
        self.assertIn("conflict", text)
        self.assertIn("moved", text)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD").strip(), base)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))

    def test_merge_restores_ref_when_read_tree_fails(self):
        handle = self._branch_with_change("task_treefail", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        original = worktree._git

        def failing_read_tree(repo, *args):
            if args and args[0] == "read-tree":
                raise HarnessError("synthetic read-tree failure")
            return original(repo, *args)

        worktree._git = failing_read_tree
        try:
            with self.assertRaises(HarnessError):
                self.iso.merge(handle)
        finally:
            worktree._git = original
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD").strip(), base)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))

    def test_merge_refuses_external_worktree_edit_after_read_tree(self):
        handle = self._branch_with_change("task_edit", "cas.txt", "branch\n")
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            result = original(repo, *args)
            if not injected and repo == self.repo and args and args[0] == "read-tree":
                injected.append(True)
                with open(os.path.join(self.repo, "base.txt"), "a") as f:
                    f.write("external after read-tree\n")
            return result

        worktree._git = racing_git
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree._git = original
        self.assertIn("index or worktree changed", str(caught.exception).lower())
        with open(os.path.join(self.repo, "base.txt")) as f:
            self.assertIn("external after read-tree", f.read())

    def test_merge_reports_unknown_head_on_failed_ref_cas(self):
        handle = self._branch_with_change("task_unknownhead", "cas.txt", "branch\n")
        original_run = worktree.osal.run
        original_git = worktree._git
        cas_failed = []

        def failing_run(argv, **kwargs):
            if "update-ref" in argv:
                cas_failed.append(True)
                return subprocess.CompletedProcess(argv, 1, "", "synthetic CAS failure")
            return original_run(argv, **kwargs)

        def failing_head(repo, *args):
            if cas_failed and args and args[0] == "rev-parse":
                raise HarnessError("synthetic rev-parse failure")
            return original_git(repo, *args)

        worktree.osal.run = failing_run
        worktree._git = failing_head
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree.osal.run = original_run
            worktree._git = original_git
        text = str(caught.exception).lower()
        self.assertIn("conflict", text)
        self.assertIn("unknown", text)

    def test_merge_rolls_back_when_index_reports_unmerged_entries(self):
        handle = self._branch_with_change("task_unmerged", "cas.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        original = worktree._git

        def fake_ls_files(repo, *args):
            if args and args[0] == "ls-files":
                return "100644 0000000000000000000000000000000000000000 1\tbase.txt\n"
            return original(repo, *args)

        worktree._git = fake_ls_files
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree._git = original
        self.assertIn("index or worktree changed", str(caught.exception).lower())
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD").strip(), base)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cas.txt")))

    def test_second_process_ref_drift_is_refused_and_preserved(self):
        handle = self._branch_with_change(
            "task_second_process", "branch.txt", "branch\n")
        base = _git(self.repo, "rev-parse", "HEAD").strip()
        control = os.path.join(self.repo, ".harness", "second_process")
        os.makedirs(control, exist_ok=True)
        go = os.path.join(control, "go")
        done = os.path.join(control, "done")
        script = (
            "import os, subprocess, sys, time\n"
            "repo, go, done = sys.argv[1:4]\n"
            "deadline = time.time() + 15\n"
            "while not os.path.exists(go):\n"
            "    if time.time() > deadline:\n"
            "        raise SystemExit(2)\n"
            "    time.sleep(0.01)\n"
            "with open(os.path.join(repo, 'external.txt'), 'w',\n"
            "          encoding='utf-8') as fh:\n"
            "    fh.write('second process\\n')\n"
            "subprocess.run(['git', '-C', repo, 'add', 'external.txt'],\n"
            "               check=True)\n"
            "subprocess.run(['git', '-C', repo, '-c', 'user.name=outside',\n"
            "                '-c', 'user.email=outside@local', 'commit',\n"
            "                '-q', '-m', 'external process commit'], check=True)\n"
            "with open(done, 'w', encoding='utf-8') as fh:\n"
            "    fh.write('done')\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script, self.repo, go, done],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        original = worktree._git
        injected = []

        def racing_git(repo, *args):
            if (not injected and repo == self.repo and args
                    and args[0] == "merge-tree"):
                injected.append(True)
                with open(go, "w", encoding="utf-8") as fh:
                    fh.write("go")
                deadline = time.time() + 15
                while not os.path.exists(done):
                    if proc.poll() is not None or time.time() > deadline:
                        break
                    time.sleep(0.01)
                out, err = proc.communicate(timeout=15)
                self.assertEqual(proc.returncode, 0, out + err)
            return original(repo, *args)

        worktree._git = racing_git
        try:
            with self.assertRaises(HarnessError) as caught:
                self.iso.merge(handle)
        finally:
            worktree._git = original
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.assertTrue(injected)
        text = str(caught.exception).lower()
        self.assertIn("conflict", text)
        self.assertIn("moved", text)
        with open(os.path.join(self.repo, "external.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "second process\n")
        self.assertNotEqual(
            _git(self.repo, "rev-parse", "HEAD").strip(), base)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "branch.txt")))
        self.assertEqual(_git(self.repo, "status", "--porcelain").strip(),
                         "?? .harness/")


if __name__ == "__main__":
    unittest.main()
