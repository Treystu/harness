"""Tests for the driver_core canon check (Segmentation RCA, 2026-12-05).

The canon check replaces the retired drift check: driver_core/'s home
is this repository, the standalone Treystu/driver-core is retired at
its recorded final commit, and the marker's version mirrors the
version's single owner (driver_core/__init__.py).
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts.check_driver_core_canon import (
    DEFAULT_MARKER, DEFAULT_PACKAGE, CanonError, check_canon, main,
    version_from_text,
)

MARKER = {
    "home": {"repository": "Treystu/harness", "path": "driver_core/"},
    "version": "3.6.0",
    "retired_upstream": {
        "repository": "Treystu/driver-core",
        "final_commit": "2bdff61",
    },
}
PACKAGE = '__version__ = "3.6.0"\n'


class CanonFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / "driver_core" / "__init__.py"
        self.package.parent.mkdir()
        self.package.write_text(PACKAGE, encoding="utf-8")
        self.marker = self.root / "driver_core" / "UPSTREAM.json"
        self.write_marker(MARKER)

    def write_marker(self, payload):
        self.marker.write_text(json.dumps(payload), encoding="utf-8")

    def check(self, **kwargs):
        return check_canon(marker_path=self.marker,
                           package_path=self.package, **kwargs)


class VersionParsingTests(unittest.TestCase):
    def test_reads_single_and_double_quoted_versions(self):
        self.assertEqual(version_from_text('__version__ = "3.6.0"'), "3.6.0")
        self.assertEqual(version_from_text("__version__ = '3.6.0'"), "3.6.0")

    def test_missing_version_is_a_named_error(self):
        with self.assertRaises(CanonError):
            version_from_text("VERSION = '3.6.0'", "fixture")


class CheckTests(CanonFixture):
    def test_the_shipping_marker_satisfies_the_canon(self):
        result = check_canon()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["package_version"], "3.6.0")
        self.assertEqual(result["marker_version"], "3.6.0")
        self.assertEqual(result["retired_upstream"]["final_commit"],
                         "2bdff61")

    def test_a_home_elsewhere_fails(self):
        self.write_marker({**MARKER, "home": {
            "repository": "Treystu/driver-core", "path": "driver_core/"}})
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertIn("home repository", " ".join(result["failures"]))

    def test_a_missing_final_commit_fails(self):
        self.write_marker({**MARKER, "retired_upstream": {
            "repository": "Treystu/driver-core"}})
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertIn("final_commit", " ".join(result["failures"]))

    def test_the_retired_pin_shape_fails_when_it_returns(self):
        self.write_marker({**MARKER,
                           "repository": "Treystu/driver-core",
                           "source": "https://example.invalid/x.py"})
        result = self.check()
        self.assertFalse(result["ok"])
        failures = " ".join(result["failures"])
        self.assertIn("'repository'", failures)
        self.assertIn("'source'", failures)

    def test_a_version_mirror_mismatch_fails(self):
        self.write_marker({**MARKER, "version": "3.5.0"})
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertIn("marker declares 3.5.0",
                      " ".join(result["failures"]))

    def test_a_package_version_move_without_the_marker_fails(self):
        self.package.write_text('__version__ = "3.7.0"\n',
                                encoding="utf-8")
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertIn("package driver_core is 3.7.0",
                      " ".join(result["failures"]))

    def test_malformed_marker_fails_closed(self):
        self.marker.write_text("not json", encoding="utf-8")
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertIn("not valid JSON", " ".join(result["failures"]))

    def test_cli_exit_codes_and_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([
                "--marker", str(self.marker),
                "--package", str(self.package), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["ok"], True)
        self.write_marker({**MARKER, "version": "3.5.0"})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "--marker", str(self.marker),
                "--package", str(self.package)]), 1)

    def test_shipping_docs_and_ci_name_the_canon_check(self):
        root = DEFAULT_MARKER.parents[1]
        docs = (root / "docs" / "driver.md").read_text(encoding="utf-8")
        workflow = (root / ".github" / "workflows"
                    / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/check_driver_core_canon.py", docs)
        self.assertNotIn("check_driver_core_drift", docs)
        # The workflow still names the retired path: this seat's API
        # token cannot write workflow files, so the step runs the
        # delegating shim of that name (see the shim's docstring). The
        # canon check is the only implementation either way.
        self.assertIn("scripts/check_driver_core_drift.py", workflow)
        self.assertEqual(DEFAULT_PACKAGE.name, "__init__.py")

    def test_the_retired_name_is_a_shim_that_delegates(self):
        from scripts import check_driver_core_drift as shim
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = shim.main(["--remote", "--marker", str(self.marker),
                              "--package", str(self.package), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["ok"], True)
        self.write_marker({**MARKER, "version": "3.5.0"})
        with contextlib.redirect_stdout(io.StringIO()):
            code = shim.main(["--marker", str(self.marker),
                              "--package", str(self.package)])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
