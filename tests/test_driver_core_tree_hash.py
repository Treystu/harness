"""Segmentation Step 5: launch-time install tree-hash verification.

The laptop shadow copy was possible because nothing compared the installed
tree against the pin it claimed to be. These tests pin the cure's shape:

- the tree hash is a deterministic fold of per-file SHA-256 over
  repo-relative paths + raw contents - identical trees fold identically
  from any root, and a one-byte change, a rename, or an extra file each
  fold differently with the differing file named;
- the pin record carries the folded hash as its one ``driver_core_tree_hash``
  field, derived from the record's own manifest at write time, and the
  launch comparison refuses - by the named defect
  ``install_tree_hash_mismatch`` - whenever the field, the manifest, and
  the installed bytes do not all three agree, so the record's two
  representations can never disagree silently;
- the launcher refuses on a mismatch and starts nothing (no re-copy: the
  tampered home is left exactly as found), and proceeds on a match with
  the comparison written to the launch record;
- the watch's pin adoption refuses the same mismatch by name.

Hermetic throughout: every tree, home, and checkout is a temp fixture.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import driver_core_tree_hash as tree_hash
from scripts import driver_runtime_home
import harness.laptop_driver_ctl as laptop_driver_ctl

REPO = Path(__file__).resolve().parent.parent
SHA = "c" * 40


def build_tree(root: Path, files: dict[str, str]) -> Path:
    """Materialize ``{repo-relative path: text}`` under ``root``."""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return root


BASE_FILES = {
    "driver_core/__init__.py": "# core\n",
    "driver_core/mod.py": "VALUE = 1\n",
    "driver_core/sub/deep.py": "DEEP = True\n",
    "scripts/windows_freebuff_watch.py": "# watch\n",
    "scripts/other.py": "# other\n",
}


def build_home(root: Path, files: dict[str, str] | None = None, sha: str = SHA) -> Path:
    """A runtime home whose pin the real producer wrote over ``files``."""
    build_tree(root, BASE_FILES if files is None else files)
    driver_runtime_home.write_pin(root, sha, source="test")
    return root


class TreeHashToolTests(unittest.TestCase):
    def test_identical_trees_hash_identically_across_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = build_tree(Path(tmp) / "one", BASE_FILES)
            two = build_tree(Path(tmp) / "two", BASE_FILES)
            self.assertEqual(tree_hash.tree_hash(one), tree_hash.tree_hash(two))
            self.assertEqual(tree_hash.file_hashes(one), tree_hash.file_hashes(two))

    def test_a_one_byte_change_mismatches_and_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp) / "tree", BASE_FILES)
            before = tree_hash.file_hashes(root)
            (root / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            after = tree_hash.file_hashes(root)
            self.assertNotEqual(tree_hash.fold(before), tree_hash.fold(after))
            self.assertEqual(tree_hash.differing_files(before, after),
                             ["driver_core/mod.py"])

    def test_a_renamed_file_mismatches_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp) / "tree", BASE_FILES)
            before = tree_hash.file_hashes(root)
            (root / "driver_core" / "mod.py").rename(root / "driver_core" / "renamed.py")
            after = tree_hash.file_hashes(root)
            self.assertNotEqual(tree_hash.fold(before), tree_hash.fold(after))
            self.assertEqual(tree_hash.differing_files(before, after),
                             ["driver_core/mod.py", "driver_core/renamed.py"])

    def test_an_extra_file_mismatches_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp) / "tree", BASE_FILES)
            before = tree_hash.file_hashes(root)
            (root / "driver_core" / "extra.py").write_bytes(b"EXTRA = 1\n")
            after = tree_hash.file_hashes(root)
            self.assertNotEqual(tree_hash.fold(before), tree_hash.fold(after))
            self.assertEqual(tree_hash.differing_files(before, after),
                             ["driver_core/extra.py"])

    def test_a_missing_file_mismatches_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp) / "tree", BASE_FILES)
            before = tree_hash.file_hashes(root)
            (root / "driver_core" / "sub" / "deep.py").unlink()
            after = tree_hash.file_hashes(root)
            self.assertEqual(tree_hash.differing_files(before, after),
                             ["driver_core/sub/deep.py"])

    def test_contents_are_hashed_raw_with_no_line_ending_translation(self):
        # A CRLF-translated copy of the same text is different bytes, and
        # the hash says so: byte-faithfulness is verified, never assumed.
        with tempfile.TemporaryDirectory() as tmp:
            lf = build_tree(Path(tmp) / "lf", {"driver_core/a.py": "x = 1\n"})
            crlf = build_tree(Path(tmp) / "crlf", {"driver_core/a.py": "x = 1\r\n"})
            self.assertNotEqual(tree_hash.tree_hash(lf), tree_hash.tree_hash(crlf))

    def test_the_fold_ignores_files_outside_driver_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp) / "tree", BASE_FILES)
            before = tree_hash.tree_hash(root)
            (root / "scripts" / "other.py").write_bytes(b"# changed\n")
            self.assertEqual(tree_hash.tree_hash(root), before)


class PinRecordTreeHashTests(unittest.TestCase):
    def test_the_field_round_trips_through_the_pin_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            pin = driver_runtime_home.read_pin(home)
            self.assertIn(tree_hash.PIN_FIELD, pin)
            expected = tree_hash.fold(
                tree_hash.manifest_subset(pin["manifest"]))
            self.assertEqual(pin[tree_hash.PIN_FIELD], expected)
            self.assertEqual(pin[tree_hash.PIN_FIELD], tree_hash.tree_hash(home))

    def test_a_verifying_home_passes_the_launch_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertTrue(check["ok"], check)
            self.assertEqual(check["defect"], "")
            self.assertEqual(check["pin"], SHA)
            self.assertEqual(check["expected"], check["computed"])
            self.assertEqual(check["differing_files"], [])

    def test_a_tampered_byte_refuses_and_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertNotEqual(check["expected"], check["computed"])
            self.assertEqual(check["differing_files"], ["driver_core/mod.py"])

    def test_a_stale_pin_without_the_field_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            del pin[tree_hash.PIN_FIELD]
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertIn("stale pin", check["detail"])

    def test_a_missing_pin_record_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_tree(Path(tmp) / "home", BASE_FILES)
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertIn("no pin record", check["detail"])

    def test_a_field_disagreeing_with_its_own_manifest_refuses(self):
        # The silent-disagreement pin: disk bytes and manifest agree with
        # each other, but the folded field was carried from another tree.
        # Without the record cross-check this record would pass on
        # computed == fold(disk) alone only if the field were recomputed -
        # it is not: the field is read, and it must agree with both.
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            other = build_tree(Path(tmp) / "other",
                               {"driver_core/__init__.py": "# other core\n"})
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin[tree_hash.PIN_FIELD] = tree_hash.tree_hash(other)
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertIn("disagrees with its own manifest", check["detail"])

    def test_a_regenerated_manifest_over_tampered_bytes_still_refuses(self):
        # The shadow-copy shape: the tree was changed and the pin's
        # per-file manifest regenerated over the new bytes, so the old
        # manifest verify passes - but the folded field was left behind
        # from the tree the pin claims, and the launch comparison refuses.
        with tempfile.TemporaryDirectory() as tmp:
            home = build_home(Path(tmp) / "home")
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin["manifest"] = driver_runtime_home.manifest(home)
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            self.assertEqual(driver_runtime_home.verify(home), (True, "matches the pin"))
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")


class LauncherGateTests(unittest.TestCase):
    """The launcher boundary: the run-watch namespace over a real producer."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="step5-launcher-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.driver = Path(self.tmp) / "driver"
        scripts = self.driver / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        for name in ("driver_runtime_home.py", "driver_core_tree_hash.py"):
            shutil.copy(REPO / "scripts" / name, scripts / name)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True)
        self.home_root = Path(self.tmp) / "homes"
        self.home_root.mkdir(parents=True)
        self.home = build_home(self.home_root / SHA[:12])
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "driver-watch.log"),
            "HARNESS_DRIVER_RUNTIME_HOME": str(self.home_root),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self):
        namespace = {"__name__": "run_watch_step5_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        namespace["_git_head"] = lambda root: SHA
        namespace["_head_published"] = lambda root, sha: True
        return namespace

    def test_a_verifying_home_launches_with_the_comparison_recorded(self):
        namespace = self._namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "pinned")
        self.assertEqual(root, str(self.home))
        check = namespace["_LAST_TREE_HASH_CHECK"]
        self.assertEqual(check["state"], "match")
        self.assertEqual(check["expected"], check["computed"])
        self.assertEqual(check["pin"], SHA)

    def _shadow_home(self):
        """Bytes changed + manifest regenerated over them, field left stale.

        The manifest verify accepts this home - it is the shape only the
        tree-hash gate can see, and the shape Step 5 exists to refuse.
        """
        target = self.home / "driver_core" / "mod.py"
        target.write_bytes(b"VALUE = 2\n")
        pin_path = self.home / driver_runtime_home.PIN_NAME
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
        pin["manifest"] = driver_runtime_home.manifest(self.home)
        pin_path.write_text(json.dumps(pin), encoding="utf-8")
        self.assertEqual(driver_runtime_home.verify(self.home),
                         (True, "matches the pin"))
        return target

    def test_a_shadow_home_is_refused_and_not_repaired(self):
        target = self._shadow_home()
        pin_bytes = (self.home / driver_runtime_home.PIN_NAME).read_bytes()
        namespace = self._namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "tree-hash-mismatch")
        self.assertIn("install_tree_hash_mismatch", detail)
        # The refusal lands on the record leg: the regenerated manifest no
        # longer folds to the record's field. (The differing file against
        # the claimed tree is not isolable from a fold - it exists only
        # inside the hash; the bytes leg names files where a per-file
        # record survives to compare against, as the comparison-level
        # tests show.)
        self.assertIn("disagrees with its own manifest", detail)
        # No self-healing: the tampered bytes and the pin are left as found.
        self.assertEqual(target.read_bytes(), b"VALUE = 2\n")
        self.assertEqual((self.home / driver_runtime_home.PIN_NAME).read_bytes(), pin_bytes)

    def test_a_stale_pin_is_refused_by_the_launcher(self):
        pin_path = self.home / driver_runtime_home.PIN_NAME
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
        del pin[tree_hash.PIN_FIELD]
        pin_path.write_text(json.dumps(pin), encoding="utf-8")
        namespace = self._namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "tree-hash-mismatch")
        self.assertIn("stale pin", detail)

    def test_the_tick_refuses_on_mismatch_and_starts_nothing(self):
        self._shadow_home()
        (self.watch_dir / "control.json").write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": str(self.driver),
        }), encoding="utf-8")
        namespace = self._namespace()
        self.assertEqual(namespace["run_tick"](force=True), 6)
        status = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["runtime_state"], "tree-hash-mismatch")
        self.assertEqual(status["exit_code"], 6)
        self.assertEqual(status["tree_hash_defect"], "install_tree_hash_mismatch")
        self.assertEqual(status["tree_hash_differing_files"], [])
        self.assertNotEqual(status["tree_hash_expected"], status["tree_hash_computed"])
        self.assertEqual(status["tree_hash_pin"], SHA)


class WatchAdoptionGateTests(unittest.TestCase):
    """The watch's adoption of a moved pin applies the same gate."""

    def _checkout(self, tmp: Path) -> tuple[Path, str]:
        if shutil.which("git") is None:
            self.skipTest("deps: git is required for the adoption fixture")
        source = tmp / "dev"
        (source / "scripts").mkdir(parents=True)
        (source / "driver_core").mkdir(parents=True)
        (source / "scripts" / "windows_freebuff_watch.py").write_text("# committed\n", encoding="utf-8")
        (source / "driver_core" / "__init__.py").write_text("# committed\n", encoding="utf-8")
        for args in (("init", "-q"), ("add", "-A"),
                     ("-c", "user.email=ci@example.invalid", "-c", "user.name=ci",
                      "commit", "-qm", "base")):
            subprocess.run(["git", "-C", str(source), *args], check=True,
                           capture_output=True, text=True)
        sha = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                             check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(source), "update-ref",
                        "refs/remotes/origin/main", sha], check=True,
                       capture_output=True, text=True)
        return source, sha

    def test_adoption_refuses_a_shadow_home_and_records_it(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source, sha = self._checkout(tmp)
            homes = tmp / "homes"
            home = build_home(homes / sha[:12],
                              {"scripts/windows_freebuff_watch.py": "# watch\n",
                               "driver_core/__init__.py": "# core\n",
                               "driver_core/mod.py": "VALUE = 1\n"}, sha=sha)
            current = homes / "current"
            current.mkdir(parents=True)
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(current)}):
                self.assertEqual(watch.resolve_pinned_home(source), home)
                # Shadow shape: bytes changed, manifest regenerated to
                # match them, folded field left from the claimed tree.
                (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
                pin_path = home / driver_runtime_home.PIN_NAME
                pin = json.loads(pin_path.read_text(encoding="utf-8"))
                pin["manifest"] = driver_runtime_home.manifest(home)
                pin_path.write_text(json.dumps(pin), encoding="utf-8")
                self.assertIsNone(watch.resolve_pinned_home(source))
            log = (tmp / "pin-refresh.log").read_text(encoding="utf-8")
            self.assertIn("install_tree_hash_mismatch", log)
            self.assertIn(sha[:12], log)


if __name__ == "__main__":
    unittest.main()
