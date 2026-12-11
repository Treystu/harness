"""Tests for the act boundary: entry check, same-process recheck, invalidation.

The boundary has three parts, and every test here fails while one is missing:

1. ``require_act_identity`` -- the entry check. It verifies the runtime and
   records a receipt for this process.
2. ``recheck_act_identity`` -- the same-process recheck immediately before the
   mutation. A runtime replaced after the entry check is refused
   (``RUNTIME_REPLACED``) and the receipt is invalidated, so nothing later in
   this process passes.
3. The bindings. ``scripts.windows_freebuff_watch.main`` -- the one function
   every tick entry path ends in -- refuses an unpinned runtime, and a direct
   CLI run (no verifying launcher, so no declared pin) refuses too, with no
   mutation. ``driver_core.watch_readiness.require_watch_readiness(active=True)``
   refuses before a tick is admitted.

The negatives assert both halves: the refusal by name, and that the act did
not run (no checkpoint, no comment, no lease release, no burn).
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from driver_core import runtime_identity
from driver_core.runtime_identity import (
    IdentityRefused,
    Pin,
    digest_of,
    manifest_digest,
)

SHA = "59a822113a02c22cbb678c44e01c60832c98ec16"
VERSION = "0.5.1"


def make_runtime(root: Path, *, version: str = VERSION) -> Path:
    """A minimal runtime home: the code dirs the gate hashes."""
    (root / "harness").mkdir(parents=True, exist_ok=True)
    (root / "harness" / "__init__.py").write_text(
        f"__version__ = '{version}'\n", encoding="utf-8")
    (root / "harness" / "mcp.py").write_text("# mcp\n", encoding="utf-8")
    (root / "driver_core").mkdir(parents=True, exist_ok=True)
    (root / "driver_core" / "__init__.py").write_text("# core\n", encoding="utf-8")
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "windows_freebuff_watch.py").write_text(
        "# watch\n", encoding="utf-8")
    return root


class ActBoundaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_runtime(self.tmp / "home")
        self.pin = Pin(sha=SHA, manifest_digest=manifest_digest(self.root),
                       package="sovereign-harness", version=VERSION,
                       code_root=str(self.root), verified_by="install-record")
        runtime_identity.declare_pin(self.pin, authority="test")

    def tearDown(self):
        runtime_identity.clear_declared_pin()
        self._tmp.cleanup()

    # -- 1: the entry check and the recheck -------------------------------

    def test_bytes_changed_between_the_check_and_the_act_refuse_the_act(self):
        """The test the ruling asks for: the bytes change, the act does not run."""
        runtime_identity.require_act_identity()
        act = {"ran": False}

        def guarded_act():
            runtime_identity.recheck_act_identity()
            act["ran"] = True

        (self.root / "harness" / "mcp.py").write_text(
            "# replaced after the entry check\n", encoding="utf-8")
        with self.assertRaises(IdentityRefused) as caught:
            guarded_act()

        self.assertEqual(caught.exception.code, "RUNTIME_REPLACED")
        self.assertIn("entry check", str(caught.exception))
        self.assertFalse(act["ran"], "the act ran on replaced bytes")

    def test_the_receipt_stays_invalidated_when_the_original_bytes_return(self):
        """Restoring the bytes does not revive a process that ran beside them."""
        runtime_identity.require_act_identity()
        original = (self.root / "harness" / "mcp.py").read_text(encoding="utf-8")
        (self.root / "harness" / "mcp.py").write_text("# replaced\n", encoding="utf-8")
        with self.assertRaises(IdentityRefused):
            runtime_identity.recheck_act_identity()
        (self.root / "harness" / "mcp.py").write_text(original, encoding="utf-8")
        with self.assertRaises(IdentityRefused) as caught:
            runtime_identity.recheck_act_identity()
        self.assertEqual(caught.exception.code, "RUNTIME_REPLACED")
        self.assertTrue(runtime_identity.act_identity_state()["invalidated"])

    def test_a_recheck_without_an_entry_check_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            runtime_identity.recheck_act_identity()
        self.assertEqual(caught.exception.code, "ACT_UNVERIFIED")

    def test_the_pinned_positive_passes_both_boundaries(self):
        receipt = runtime_identity.require_act_identity()
        again = runtime_identity.recheck_act_identity()
        self.assertEqual(receipt["sha"], SHA)
        self.assertEqual(receipt["source_verified_by"], "install-record")
        self.assertEqual(again["manifest_digest"], receipt["manifest_digest"])
        self.assertIn("rechecked_at", again)

    def test_a_non_pin_runtime_refuses_at_the_entry_check(self):
        other = Pin(sha=SHA, manifest_digest="0" * 64,
                    package="sovereign-harness", version=VERSION,
                    code_root=str(self.root), verified_by="install-record")
        runtime_identity.declare_pin(other)
        with self.assertRaises(IdentityRefused) as caught:
            runtime_identity.require_act_identity()
        self.assertEqual(caught.exception.code, "MANIFEST_MISMATCH")

    def test_the_install_record_folds_only_the_code_paths(self):
        record = {"sha": SHA, "manifest": {
            "harness/__init__.py": "a" * 64,
            "harness/mcp.py": "b" * 64,
            "driver_core/__init__.py": "c" * 64,
            "registry/prompts/lane.md": "d" * 64,
        }}
        pin = runtime_identity.pin_from_install_record(record, self.root)
        self.assertEqual(pin.sha, SHA)
        self.assertEqual(pin.verified_by, "install-record")
        self.assertEqual(pin.version, VERSION)
        self.assertEqual(pin.manifest_digest, digest_of(runtime_identity.code_entries(record)))
        self.assertNotEqual(pin.manifest_digest, digest_of(record["manifest"]))

    def test_an_install_record_without_a_manifest_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            runtime_identity.pin_from_install_record({"sha": SHA}, self.root)
        self.assertEqual(caught.exception.code, "PIN_UNREADABLE")

    # -- 2: the watch act, bound at main() --------------------------------

    def _watch(self):
        from scripts import windows_freebuff_watch as watch
        return watch

    def test_direct_cli_run_of_the_watch_refuses_with_no_mutation(self):
        """The direct CLI negative: no verifying launcher, so no declared pin."""
        watch = self._watch()
        runtime_identity.clear_declared_pin()
        with mock.patch.object(watch, "_scheduler_runs_the_pin", return_value=True), \
             mock.patch.dict(os.environ, {runtime_identity.PIN_ENV: ""}), \
             mock.patch.object(watch, "checkpoint") as checkpoint, \
             mock.patch.object(watch, "issue_comment") as comment, \
             mock.patch.object(watch, "release_orphan_leases") as leases, \
             mock.patch.object(watch, "run_burn") as burn:
            code = watch.main()
        self.assertEqual(code, watch.IDENTITY_REFUSED_EXIT)
        self.assertEqual(code, 8)
        checkpoint.assert_not_called()
        comment.assert_not_called()
        leases.assert_not_called()
        burn.assert_not_called()

    def test_watch_refuses_when_the_bytes_change_between_check_and_act(self):
        watch = self._watch()
        changed = {"done": False}

        def head_hook(refresh=False):
            if not changed["done"]:
                (self.root / "harness" / "mcp.py").write_text(
                    "# replaced mid-tick\n", encoding="utf-8")
                changed["done"] = True
            return SHA

        known = {"armed.json", f"parked-{watch.CENSUS}.json"}
        with mock.patch.object(watch, "_scheduler_runs_the_pin", return_value=True), \
             mock.patch.object(watch, "local_control_state",
                               return_value={"enabled": True, "paused": False}), \
             mock.patch.object(watch, "worktree_head", side_effect=head_hook), \
             mock.patch.object(watch, "checkpoints", return_value=known), \
             mock.patch.object(watch, "tick_envelope"), \
             mock.patch.object(watch, "boot_self_check"), \
             mock.patch.object(watch, "pause_requested", return_value=None), \
             mock.patch.object(watch, "refresh_runtime_pin"), \
             mock.patch.object(watch, "validate_receipts", return_value={}), \
             mock.patch.object(watch, "checkpoint") as checkpoint, \
             mock.patch.object(watch, "issue_comment") as comment, \
             mock.patch.object(watch, "release_orphan_leases") as leases, \
             mock.patch.object(watch, "run_restoration") as restore, \
             mock.patch.object(watch, "run_burn") as burn:
            code = watch.main()

        self.assertEqual(code, watch.IDENTITY_REFUSED_EXIT)
        self.assertTrue(changed["done"], "the test did not replace the bytes")
        checkpoint.assert_not_called()
        comment.assert_not_called()
        leases.assert_not_called()
        restore.assert_not_called()
        burn.assert_not_called()

    def test_no_third_path_calls_the_watch_act(self):
        """The convergence claim, enforced: only these two callers reach it.

        ``run_tick`` (the scheduled launcher) and the module's own ``__main__``
        are the only producers of the tick act, and both end in the one
        function that now gates. A new caller breaks this assertion, so a new
        entry path has to be bound (or proved to converge) on purpose.
        """
        root = Path(__file__).resolve().parent.parent
        callers = set()
        for folder in ("harness", "driver_core", "scripts", "tools"):
            for path in (root / folder).rglob("*.py"):
                if "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if ("windows_freebuff_watch.main(" in text
                        or "windows_freebuff_watch import main" in text):
                    callers.add(path.relative_to(root).as_posix())
        # The act module reaches its own main() by bare name from ``_cli``,
        # so a dotted caller exists only for the launcher.
        self.assertEqual(callers, {"harness/laptop_driver_ctl.py"})
        source = (root / "scripts" / "windows_freebuff_watch.py").read_text(
            encoding="utf-8", errors="replace")
        self.assertIn("return main()", source)  # the module's own CLI verb path
        self.assertIn("if not _identity_bound():\n        return IDENTITY_REFUSED_EXIT", source)

    # -- 3: the readiness route ------------------------------------------

    def test_active_readiness_refuses_before_a_tick_is_admitted(self):
        from driver_core import watch_readiness

        runtime_identity.clear_declared_pin()
        with mock.patch.dict(os.environ, {runtime_identity.PIN_ENV: ""}):
            with self.assertRaises(IdentityRefused) as caught:
                watch_readiness.require_watch_readiness(
                    self.tmp / "control.json", self.tmp / "watch-hidden.vbs",
                    active=True)
        self.assertEqual(caught.exception.code, "NO_PIN")

    def test_active_readiness_passes_on_the_pinned_runtime(self):
        from driver_core import watch_readiness

        with mock.patch.object(watch_readiness, "require_watch_tasks",
                               return_value=[]), \
             mock.patch.object(watch_readiness, "require_control_plane"):
            readiness = watch_readiness.require_watch_readiness(
                self.tmp / "control.json", self.tmp / "watch-hidden.vbs",
                active=True)
        self.assertIn("checked_at", readiness)

    def test_passive_readiness_does_not_require_the_gate(self):
        from driver_core import watch_readiness

        runtime_identity.clear_declared_pin()
        with mock.patch.dict(os.environ, {runtime_identity.PIN_ENV: ""}), \
             mock.patch.object(watch_readiness, "require_watch_tasks",
                               return_value=[]), \
             mock.patch.object(watch_readiness, "require_control_plane"):
            readiness = watch_readiness.require_watch_readiness(
                self.tmp / "control.json", self.tmp / "watch-hidden.vbs")
        self.assertIn("checked_at", readiness)


if __name__ == "__main__":
    unittest.main()
