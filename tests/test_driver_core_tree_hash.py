"""Segmentation Step 5: launch-time install tree-hash verification.

The laptop shadow copy was possible because nothing compared the installed
tree against the pin it claimed to be. These tests pin the cure's shape:

- the tree hash is a deterministic fold of per-file SHA-256 over
  repo-relative paths + raw contents - identical trees fold identically
  from any root, and a one-byte change, a rename, or an extra file each
  fold differently with the differing file named;
- the pin record carries the folded hash as its one ``driver_core_tree_hash``
  field, derived from the record's own manifest at write time;
- the launch comparison is ANCHORED to the pinned archive byte set (the
  follow-on cure): the expectation is the fold of the ``git archive`` of
  the pin's commit, read from the source the pin names - never from the
  destination's own record or bytes - so a wholesale-consistent local
  rewrite (record, manifest, and field all regenerated over changed
  bytes) refuses, and a stale destination-only file refuses, both
  against the independent expectation;
- an expectation that cannot be anchored is reported unavailable, and
  the enforced launcher routes a missing, raising, or unavailable
  verifier - across reuse, fresh install, held home, and missing
  verifier - to the named ``verifier-unavailable`` refusal with zero
  worker start and no checkout fallback. The one retained legacy path
  (a producer predating the check) launches recorded "unchecked" and is
  named outside Step 5 credit;
- the launcher refuses on a mismatch and starts nothing (no re-copy: the
  tampered home is left exactly as found), and proceeds on a match with
  the comparison written to the launch record;
- the watch's pin adoption refuses the same shapes by name.

Hermetic throughout: every tree, home, and checkout is a temp fixture,
and every pin is written by the real producer over a real git archive.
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


def build_source(root: Path, files: dict[str, str] | None = None) -> tuple[Path, str]:
    """A real git checkout carrying ``files`` in one commit: (source, sha)."""
    if shutil.which("git") is None:
        raise unittest.SkipTest("deps: git is required for the anchored fixtures")
    build_tree(root, BASE_FILES if files is None else files)
    for args in (("init", "-q"), ("add", "-A"),
                 ("-c", "user.email=ci@example.invalid", "-c", "user.name=ci",
                  "commit", "-qm", "base")):
        subprocess.run(["git", "-C", str(root), *args], check=True,
                       capture_output=True, text=True)
    sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                         check=True, capture_output=True, text=True).stdout.strip()
    return root, sha


def install_home(source: Path, sha: str, home: Path) -> Path:
    """A runtime home the real producer installed from the archive at ``sha``."""
    driver_runtime_home.install(source, home, sha=sha)
    return home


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
    """The comparison level, over homes the real producer installed."""

    def _installed(self, tmp: str) -> tuple[Path, Path, str]:
        source, sha = build_source(Path(tmp) / "dev")
        home = install_home(source, sha, Path(tmp) / "home")
        return source, home, sha

    def test_the_field_round_trips_through_the_pin_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            pin = driver_runtime_home.read_pin(home)
            self.assertIn(tree_hash.PIN_FIELD, pin)
            self.assertEqual(pin["sha"], sha)
            self.assertEqual(pin["source"], str(source))
            expected = tree_hash.fold(
                tree_hash.manifest_subset(pin["manifest"]))
            self.assertEqual(pin[tree_hash.PIN_FIELD], expected)
            self.assertEqual(pin[tree_hash.PIN_FIELD], tree_hash.tree_hash(home))
            anchor, _ = driver_runtime_home.archive_tree_hash(source, sha)
            self.assertEqual(pin[tree_hash.PIN_FIELD], anchor)

    def test_a_verifying_home_passes_the_launch_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertTrue(check["ok"], check)
            self.assertEqual(check["defect"], "")
            self.assertFalse(check["unavailable"])
            self.assertEqual(check["pin"], sha)
            self.assertEqual(check["expected"], check["computed"])
            self.assertEqual(check["expected"], check["anchor"])
            self.assertEqual(check["differing_files"], [])

    def test_a_tampered_byte_refuses_and_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertNotEqual(check["expected"], check["computed"])
            self.assertEqual(check["differing_files"], ["driver_core/mod.py"])

    def test_a_stale_pin_without_the_field_refuses_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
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

    def test_a_field_disagreeing_with_the_archive_refuses(self):
        # The silent-disagreement pin: disk bytes and manifest agree with
        # each other, but the folded field was carried from another tree.
        # The anchor is outside the record, so the field must agree with
        # the pinned archive - not merely with its own manifest.
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            other = build_tree(Path(tmp) / "other",
                               {"driver_core/__init__.py": "# other core\n"})
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin[tree_hash.PIN_FIELD] = tree_hash.tree_hash(other)
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertIn("disagrees with the pinned archive", check["detail"])

    def test_a_regenerated_manifest_over_tampered_bytes_still_refuses(self):
        # The shadow-copy shape: the tree was changed and the pin's
        # per-file manifest regenerated over the new bytes, so the old
        # manifest verify passes - but the manifest no longer folds to
        # the pinned archive, and the launch comparison refuses, naming
        # the differing file against the archive's per-file record.
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin["manifest"] = driver_runtime_home.manifest(home)
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            self.assertEqual(driver_runtime_home.verify(home), (True, "matches the pin"))
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertIn("manifest disagrees with the pinned archive",
                          check["detail"])
            self.assertEqual(check["differing_files"], ["driver_core/mod.py"])


class AnchoredExpectationTests(unittest.TestCase):
    """The follow-on cure (a): the expectation lives in the archive."""

    def _installed(self, tmp: str) -> tuple[Path, Path, str]:
        source, sha = build_source(Path(tmp) / "dev")
        home = install_home(source, sha, Path(tmp) / "home")
        return source, home, sha

    def test_a_consistent_local_record_rewrite_is_refused(self):
        # The self-referential hole, closed: the bytes change and the
        # producer's own write_pin regenerates manifest AND field over
        # them, so the record is fully consistent with itself and the old
        # manifest verify passes. The archive did not move, so the
        # anchored comparison refuses - against the independent
        # expectation, with the file named.
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            driver_runtime_home.write_pin(home, sha, source=str(source))
            self.assertEqual(driver_runtime_home.verify(home),
                             (True, "matches the pin"))
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertFalse(check["unavailable"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertEqual(check["differing_files"], ["driver_core/mod.py"])
            anchor, _ = driver_runtime_home.archive_tree_hash(source, sha)
            self.assertEqual(check["expected"], anchor)
            self.assertNotEqual(check["expected"], check["computed"])

    def test_a_stale_destination_only_file_is_refused(self):
        # A file that exists only in the destination - absent from the
        # pinned archive byte set - changes the installed fold, and the
        # anchored comparison refuses it by name.
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            (home / "driver_core" / "stale.py").write_bytes(b"STALE = 1\n")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertEqual(check["defect"], "install_tree_hash_mismatch")
            self.assertEqual(check["differing_files"], ["driver_core/stale.py"])

    def test_install_establishes_the_absence_of_stale_files(self):
        # Extraction into an existing home cannot leave destination-only
        # code behind: the installer removes the managed code trees
        # before laying the archive down, so the installed tree IS the
        # archive byte set.
        with tempfile.TemporaryDirectory() as tmp:
            source, sha = build_source(Path(tmp) / "dev")
            home = Path(tmp) / "home"
            build_tree(home, {"driver_core/stale.py": "STALE = 1\n",
                              "scripts/stale.py": "# stale\n",
                              "driver_core/mod.py": "VALUE = 99\n"})
            install_home(source, sha, home)
            self.assertFalse((home / "driver_core" / "stale.py").exists())
            self.assertFalse((home / "scripts" / "stale.py").exists())
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertTrue(check["ok"], check)

    def test_an_unreadable_archive_is_unavailable_not_a_pass(self):
        # The pin names a source that cannot produce the archive: there
        # is no independent expectation, and the comparison says so -
        # ok False, no defect named, unavailable set. Enforced launch
        # paths refuse on this record (see the launcher tests).
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin["source"] = str(Path(tmp) / "no-such-checkout")
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertTrue(check["unavailable"])
            self.assertEqual(check["defect"], "")
            self.assertEqual(check["expected"], "")
            self.assertIn("expectation is unavailable", check["detail"])

    def test_a_pin_naming_no_source_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, home, sha = self._installed(tmp)
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin["source"] = ""
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            check = driver_runtime_home.verify_tree_hash(home)
            self.assertFalse(check["ok"])
            self.assertTrue(check["unavailable"])
            self.assertIn("names no source archive", check["detail"])

    def test_refresh_registry_rederives_from_the_archive_not_the_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, sha = build_source(Path(tmp) / "dev")
            ledger = Path(tmp) / "ledger"
            ledger.mkdir()
            (ledger / "lane-1.md").write_bytes(b"registered steer\n")
            home = Path(tmp) / "home"
            driver_runtime_home.install(source, home, sha=sha, registry=ledger)
            anchor, _ = driver_runtime_home.archive_tree_hash(source, sha)
            (ledger / "lane-2.md").write_bytes(b"second steer\n")
            refreshed = driver_runtime_home.refresh_registry(home, ledger)
            self.assertEqual(refreshed["sha"], sha)
            self.assertEqual(refreshed[tree_hash.PIN_FIELD], anchor)
            self.assertEqual(driver_runtime_home.verify(home),
                             (True, "matches the pin"))

    def test_refresh_registry_refuses_over_drifted_code_bytes(self):
        # A refresh must not launder drift: with a code byte changed in
        # the home, refresh raises and the pin record is left untouched.
        with tempfile.TemporaryDirectory() as tmp:
            source, sha = build_source(Path(tmp) / "dev")
            ledger = Path(tmp) / "ledger"
            ledger.mkdir()
            (ledger / "lane-1.md").write_bytes(b"registered steer\n")
            home = Path(tmp) / "home"
            driver_runtime_home.install(source, home, sha=sha, registry=ledger)
            (home / "driver_core" / "mod.py").write_bytes(b"VALUE = 2\n")
            pin_bytes = (home / driver_runtime_home.PIN_NAME).read_bytes()
            with self.assertRaises(RuntimeError):
                driver_runtime_home.refresh_registry(home, ledger)
            self.assertEqual(
                (home / driver_runtime_home.PIN_NAME).read_bytes(), pin_bytes)


class LauncherGateTests(unittest.TestCase):
    """The launcher boundary: the run-watch namespace over a real producer."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="step5-launcher-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # The driver is a real git checkout carrying the real producer,
        # so the pins it installs are anchored to its own archive.
        self.driver = Path(self.tmp) / "driver"
        scripts = self.driver / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "__init__.py").write_text("", encoding="utf-8")
        for name in ("driver_runtime_home.py", "driver_core_tree_hash.py"):
            shutil.copy(REPO / "scripts" / name, scripts / name)
        self.driver, self.sha = build_source(self.driver)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir(parents=True)
        self.home_root = Path(self.tmp) / "homes"
        self.home_root.mkdir(parents=True)
        self.home = install_home(self.driver, self.sha,
                                 self.home_root / self.sha[:12])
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
        namespace["_git_head"] = lambda root: self.sha
        namespace["_head_published"] = lambda root, sha: True
        return namespace

    def _poisoned_namespace(self):
        """A namespace whose producer's verifier raises when called."""
        namespace = self._namespace()
        original = namespace["_runtime_home_module"]

        def poisoned(root):
            module = original(root)

            def raising(home, pin=None):
                raise RuntimeError("verifier exploded")

            module.verify_tree_hash = raising
            return module

        namespace["_runtime_home_module"] = poisoned
        return namespace

    def test_a_verifying_home_launches_with_the_comparison_recorded(self):
        namespace = self._namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "pinned")
        self.assertEqual(root, str(self.home))
        check = namespace["_LAST_TREE_HASH_CHECK"]
        self.assertEqual(check["state"], "match")
        self.assertEqual(check["expected"], check["computed"])
        self.assertEqual(check["expected"], check["anchor"])
        self.assertEqual(check["pin"], self.sha)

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
        # The refusal lands on the anchor leg: the regenerated manifest
        # no longer folds to the pinned archive, and the differing file
        # is named against the archive's own per-file record.
        self.assertIn("manifest disagrees with the pinned archive", detail)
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
        self.assertEqual(status["tree_hash_differing_files"], ["driver_core/mod.py"])
        self.assertNotEqual(status["tree_hash_expected"], status["tree_hash_computed"])
        self.assertEqual(status["tree_hash_expected"], status["tree_hash_anchor"])
        self.assertEqual(status["tree_hash_pin"], self.sha)


class EnforcedRefusalTests(LauncherGateTests):
    """The follow-on cure (b): enforced mode refuses, never falls back."""

    def test_a_raising_verifier_on_reuse_refuses_by_name(self):
        namespace = self._poisoned_namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "verifier-unavailable")
        self.assertEqual(root, str(self.driver))
        self.assertIn("verifier raised", detail)
        check = namespace["_LAST_TREE_HASH_CHECK"]
        self.assertEqual(check["state"], "unavailable")

    def test_a_raising_verifier_on_fresh_install_refuses_by_name(self):
        # No home exists yet: the install itself runs, the gate raises,
        # and the refusal - not a launch from the fresh home - is the
        # outcome.
        shutil.rmtree(self.home)
        namespace = self._poisoned_namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "verifier-unavailable")
        self.assertTrue((self.home / driver_runtime_home.PIN_NAME).is_file())

    def test_a_raising_verifier_on_a_held_home_refuses_by_name(self):
        # HEAD unpublished, a verified home recorded to hold: the gate
        # raising on the held home routes to the named refusal - it does
        # not propagate, does not hold, and does not launch.
        (self.watch_dir / "status.json").write_text(json.dumps(
            {"runtime_home": str(self.home), "head_sha": self.sha}),
            encoding="utf-8")
        namespace = self._poisoned_namespace()
        namespace["_head_published"] = lambda root, sha: False
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "verifier-unavailable")
        self.assertIn("held home", detail)

    def test_a_missing_verifier_refuses_by_name(self):
        bare = Path(self.tmp) / "bare-driver"
        (bare / "scripts").mkdir(parents=True)
        (bare / "scripts" / "__init__.py").write_text("", encoding="utf-8")
        namespace = self._namespace()
        root, state, detail, sha = namespace["pinned_runtime_root"](str(bare))
        self.assertEqual(state, "verifier-unavailable")
        self.assertIn("verifier is missing", detail)

    def test_the_tick_refuses_on_an_unavailable_verifier_and_starts_nothing(self):
        (self.watch_dir / "control.json").write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": str(self.driver),
        }), encoding="utf-8")
        namespace = self._poisoned_namespace()
        self.assertEqual(namespace["run_tick"](force=True), 7)
        status = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["runtime_state"], "verifier-unavailable")
        self.assertEqual(status["exit_code"], 7)
        self.assertEqual(status["tree_hash_state"], "unavailable")
        self.assertIn("verifier-unavailable", status["last_error"])
        self.assertNotIn("runtime_home", status)

    def test_a_legacy_producer_launches_unchecked_outside_step5_credit(self):
        # The retained legacy path: a producer module with no
        # verify_tree_hash launches exactly as before, recorded
        # "unchecked" - and the record names it as outside Step 5 credit,
        # never as a verification.
        namespace = self._namespace()
        original = namespace["_runtime_home_module"]

        def legacy(root):
            module = original(root)
            if module is not None and hasattr(module, "verify_tree_hash"):
                del module.verify_tree_hash
            return module

        namespace["_runtime_home_module"] = legacy
        root, state, detail, sha = namespace["pinned_runtime_root"](str(self.driver))
        self.assertEqual(state, "pinned")
        self.assertEqual(root, str(self.home))
        check = namespace["_LAST_TREE_HASH_CHECK"]
        self.assertEqual(check["state"], "unchecked")
        self.assertIn("outside Step 5 credit", check["detail"])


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
            home = install_home(source, sha, homes / sha[:12])
            current = homes / "current"
            current.mkdir(parents=True)
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(current)}):
                self.assertEqual(watch.resolve_pinned_home(source), home)
                # Shadow shape: bytes changed, manifest regenerated to
                # match them, folded field left from the claimed tree.
                (home / "driver_core" / "__init__.py").write_bytes(b"# shadow\n")
                pin_path = home / driver_runtime_home.PIN_NAME
                pin = json.loads(pin_path.read_text(encoding="utf-8"))
                pin["manifest"] = driver_runtime_home.manifest(home)
                pin_path.write_text(json.dumps(pin), encoding="utf-8")
                self.assertIsNone(watch.resolve_pinned_home(source))
            log = (tmp / "pin-refresh.log").read_text(encoding="utf-8")
            self.assertIn("install_tree_hash_mismatch", log)
            self.assertIn(sha[:12], log)

    def test_adoption_refuses_an_unanchorable_home_and_records_it(self):
        from scripts import windows_freebuff_watch as watch
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source, sha = self._checkout(tmp)
            homes = tmp / "homes"
            home = install_home(source, sha, homes / sha[:12])
            current = homes / "current"
            current.mkdir(parents=True)
            pin_path = home / driver_runtime_home.PIN_NAME
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            pin["source"] = str(tmp / "no-such-checkout")
            pin_path.write_text(json.dumps(pin), encoding="utf-8")
            with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": str(current)}):
                self.assertIsNone(watch.resolve_pinned_home(source))
            log = (tmp / "pin-refresh.log").read_text(encoding="utf-8")
            self.assertIn("step5_verifier_unavailable", log)
            self.assertIn(sha[:12], log)


class DriverRootBindLegTests(unittest.TestCase):
    """A driver_root with no readable HEAD is a BIND refusal, under its own name.

    Measured 2026-12-10 (harness #1064 c.7579271168; #1102 c.7579271168 section
    4): the live control record bound an empty non-repository directory, and the
    launch record said ``verifier-unavailable`` although the Step 5 verifier was
    never reached. That name sends a repairer to the wrong file. The bind is
    three legs - path, HEAD, manifest - and the HEAD leg has its own refusal.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bind-leg-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = Path(self.tmp) / "driver-watch"
        self.watch_dir.mkdir()
        # The measured shape: a directory that exists and is not a repository.
        self.root = Path(self.tmp) / "empty-install-tree"
        self.root.mkdir()
        patcher = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch_dir),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "driver-watch.log"),
            "HARNESS_DRIVER_RUNTIME_HOME": str(Path(self.tmp) / "homes"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
            "HARNESS_DRIVER_WATCH_NO_ALERT": "1",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _namespace(self):
        namespace = {"__name__": "run_watch_bind_leg_probe"}
        exec(compile(laptop_driver_ctl._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
        return namespace

    def test_a_root_with_no_head_refuses_under_its_own_name(self):
        root, state, detail, sha = self._namespace()["pinned_runtime_root"](str(self.root))
        self.assertEqual(state, "driver_root_no_head")
        self.assertIn("driver_root_no_head", detail)
        self.assertIn(str(self.root), detail)
        self.assertEqual(sha, "")

    def test_the_tick_refuses_a_no_head_root_and_starts_nothing(self):
        (self.watch_dir / "control.json").write_text(json.dumps({
            "enabled": True, "paused": False, "driver_root": str(self.root),
        }), encoding="utf-8")
        namespace = self._namespace()
        self.assertEqual(namespace["run_tick"](force=True), 8)
        status = json.loads((self.watch_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["runtime_state"], "driver_root_no_head")
        self.assertEqual(status["head_sha"], "")
        self.assertIn("driver_root_no_head", status["last_error"])
        self.assertNotIn("verifier-unavailable", status["last_error"])
        self.assertNotIn("runtime_home", status)
    def test_the_watch_records_a_no_head_root_on_the_pin_refresh_surface(self):
        # The watch's adoption path returned None before reading a home and left
        # no record: the same silence the pin-refresh surface exists to prevent.
        from scripts import windows_freebuff_watch as watch
        runtime = Path(self.tmp) / "watch" / "runtime" / "home"
        runtime.mkdir(parents=True)
        with patch.dict(os.environ, {"HARNESS_DRIVER_RUNTIME_ROOT": str(runtime)}):
            self.assertIsNone(watch.resolve_pinned_home(self.root))
        log = (Path(self.tmp) / "watch" / "pin-refresh.log").read_text(encoding="utf-8")
        self.assertIn("driver_root_no_head", log)
        self.assertIn(str(self.root), log)


if __name__ == "__main__":
    unittest.main()
