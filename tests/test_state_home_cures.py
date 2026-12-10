"""State-home cures for the five defects filed on #1061 c.7579250903.

Each test names the defect it covers. All are hermetic: temp trees, a local
git repo, no network, no driver launch, no live bind.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import driver_runtime_home as home_mod
from scripts import driver_state_store as store_mod
from scripts import lane_manifest
from scripts import windows_freebuff_watch as watch


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _repo(tmp, name="dev"):
    """A committed checkout carrying the two code paths a home install copies."""
    source = Path(tmp) / name
    (source / "scripts").mkdir(parents=True)
    (source / "driver_core").mkdir(parents=True)
    (source / "scripts" / "windows_freebuff_watch.py").write_text("# watch\n", encoding="utf-8")
    (source / "driver_core" / "__init__.py").write_text("# core\n", encoding="utf-8")
    _git(source, "init", "-q")
    _git(source, "add", "-A")
    _git(source, "-c", "user.email=ci@example.invalid", "-c", "user.name=ci",
         "commit", "-qm", "base")
    return source, _git(source, "rev-parse", "HEAD")


def _clone(source, target):
    subprocess.run(["git", "clone", "-q", str(source), str(target)], check=True,
                   capture_output=True, text=True)
    return Path(target)


class PinAnchorSurvivesTheStagedPath(unittest.TestCase):
    """F1: the anchor is an unversioned staged path, so its loss refuses a home."""

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("deps: git is required to materialise a runtime home")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.checkout, self.sha = _repo(self.tmp)

    def test_a_pin_whose_staged_source_is_gone_still_anchors_on_the_checkout(self):
        staged = _clone(self.checkout, self.tmp / "staged")
        home = self.tmp / "home"
        home_mod.install(staged, home)
        pin = home_mod.read_pin(home)
        self.assertEqual(Path(pin["source"]), staged)

        # The staged tree is moved away, exactly as a clean-up would do it.
        staged.rename(self.tmp / "staged-moved")
        self.assertFalse(Path(pin["source"]).exists())

        bracketed = home_mod.verify_tree_hash(home, pin)
        self.assertTrue(bracketed["unavailable"])
        self.assertFalse(bracketed["ok"])

        check = home_mod.verify_tree_hash(home, pin, fallback_sources=(self.checkout,))
        self.assertFalse(check["unavailable"])
        self.assertTrue(check["ok"], check["detail"])
        self.assertEqual(check["anchor_source"], str(self.checkout))

    def test_a_registry_refresh_survives_the_deleted_staged_source(self):
        staged = _clone(self.checkout, self.tmp / "staged")
        registry = self.tmp / "prompts"
        registry.mkdir()
        (registry / "lane-1.md").write_text("continue in full\n", encoding="utf-8")
        home = self.tmp / "home"
        home_mod.install(staged, home, registry=registry)
        staged.rename(self.tmp / "staged-moved")

        with self.assertRaises(RuntimeError):
            home_mod.refresh_registry(home, registry)

        pin = home_mod.refresh_registry(home, registry,
                                        fallback_sources=(self.checkout,))
        self.assertEqual(pin["sha"], self.sha)
        self.assertEqual(home_mod.verify(home)[0], True)


class PinCarriersAreBound(unittest.TestCase):
    """F2: the status stamp and the executing home's pin had no one record."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _home(self, sha):
        home = self.tmp / "home"
        (home / "scripts").mkdir(parents=True)
        (home / "driver_core").mkdir(parents=True)
        (home / "scripts" / "windows_freebuff_watch.py").write_text("# watch\n", encoding="utf-8")
        (home / "driver_core" / "__init__.py").write_text("# core\n", encoding="utf-8")
        home_mod.write_pin(home, sha)
        return home

    def test_the_store_refuses_a_stamp_that_disagrees_with_the_executing_home(self):
        status = self.tmp / "status.json"
        status.write_text(json.dumps({"head_sha": "a" * 40}), encoding="utf-8")
        home = self._home("b" * 40)
        # tests/__init__.py pins HARNESS_DRIVER_SHA for the whole process; the
        # status carrier is the one under test here.
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HARNESS_DRIVER_SHA", None)

        with self.assertRaises(store_mod.PinCarrierDisagreement) as caught:
            _ = store_mod.Store(root=self.tmp / "state", status_path=status,
                                home=home).sha
        detail = str(caught.exception)
        self.assertIn("pin_carrier_disagreement", detail)
        self.assertIn("a" * 12, detail)
        self.assertIn("b" * 12, detail)

        status.write_text(json.dumps({"head_sha": "b" * 40}), encoding="utf-8")
        self.assertEqual(store_mod.Store(root=self.tmp / "state", status_path=status,
                                         home=home).sha, "b" * 40)

    def test_the_adoption_record_names_both_pin_carriers(self):
        status = self.tmp / "watch" / "status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"head_sha": "a" * 40}), encoding="utf-8")
        # A home lives at <watch>/runtime/<12>, which is where the pin-refresh
        # record is written; anything else would write outside the tree.
        home = self.tmp / "watch" / "runtime" / ("b" * 12)
        (home / "scripts").mkdir(parents=True)
        (home / "driver_core").mkdir(parents=True)
        (home / "scripts" / "windows_freebuff_watch.py").write_text("# watch\n", encoding="utf-8")
        (home / "driver_core" / "__init__.py").write_text("# core\n", encoding="utf-8")
        home_mod.write_pin(home, "b" * 40)
        env = {"HARNESS_DRIVER_WATCH_DIR": str(self.tmp / "watch"),
               "HARNESS_DRIVER_STATE_DIR": str(self.tmp / "watch" / "state"),
               "HARNESS_DRIVER_RUNTIME_ROOT": str(home)}
        with patch.dict(os.environ, env, clear=False):
            watch._record_pin_adoption(self.tmp / "runtime" / ("a" * 12), home)
        log = (self.tmp / "watch" / "pin-refresh.log").read_text(encoding="utf-8")
        self.assertIn(f"status_sha={'a' * 12}", log)
        self.assertIn(f"home_pin_sha={'b' * 12}", log)
        self.assertIn("carriers=disagree", log)


class RetiredRegistryIdsAreCleared(unittest.TestCase):
    """F3: a retired id is refused by name and never cleared from the text."""

    def test_the_registry_clearer_rewrites_a_retired_id_to_its_replacement(self):
        # Read from the table, never restated: the suite's own census refuses a
        # retired id written literally in a test that is not about retirement.
        retired, replacement = next(iter(lane_manifest.RETIRED_SESSIONS.items()))
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp)
            prompt = registry / "lane-1.md"
            prompt.write_text(f"Session {retired} continues in full\n", encoding="utf-8")
            (registry / "lane-2.md").write_text("continue in full\n", encoding="utf-8")

            self.assertEqual(lane_manifest.retired_ids_in(prompt.read_text(encoding="utf-8")),
                             [retired])
            changed = lane_manifest.clear_retired_ids(registry)

            self.assertEqual(changed, [("lane-1.md", 1)])
            text = prompt.read_text(encoding="utf-8")
            self.assertIn(replacement, text)
            self.assertEqual(lane_manifest.retired_ids_in(text), [])
            self.assertEqual(lane_manifest.clear_retired_ids(registry), [])


class StateHomesAreListed(unittest.TestCase):
    """F6: control.json and pin-refresh.log are state homes the RCA omitted."""

    def test_the_state_home_list_names_control_status_and_the_pin_log(self):
        names = dict(watch.STATE_HOMES)
        for expected in ("home-pin", "home-registry", "status", "control",
                         "c1-store", "pin-refresh-log"):
            self.assertIn(expected, names)
        with patch.dict(os.environ, {"HARNESS_DRIVER_WATCH_DIR": str(Path(tempfile.gettempdir()) / "hw"),
                                     "HARNESS_DRIVER_RUNTIME_ROOT": str(Path(tempfile.gettempdir()) / "hw" / "runtime" / ("c" * 12))},
                        clear=False):
            for name, resolve in watch.STATE_HOMES:
                self.assertIsInstance(resolve(), Path, name)
            self.assertEqual(watch.pin_refresh_log(),
                             Path(tempfile.gettempdir()) / "hw" / "pin-refresh.log")


if __name__ == "__main__":
    unittest.main()
