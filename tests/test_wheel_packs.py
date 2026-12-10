"""The wheel must carry ``packs/``, because the readers open it by path.

Every pack reader resolves ``<package parent>/packs`` --
``routing_table.PACKS_DIR``, ``endpoint_pricing``, ``cli._DEFAULT_ROUTE_PACK``,
``jev_packs``, ``agent_eval``, ``mcp_surface`` -- so a wheel that omits the
directory installs a runtime that silently runs on the bootstrap tier table
with no price data, and drops the Fireworks ids from the direct pool with a
warning. These tests build the real wheel and read the archive, so they fail on
the packaging, not on a declaration someone can edit to look right.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKS = ROOT / "packs"

_WHEEL = None


def built_wheel() -> Path:
    """Build the wheel once per module, from the tree under test."""
    global _WHEEL
    if _WHEEL is not None:
        return _WHEEL
    try:
        import setuptools
        import setuptools.build_meta as backend
    except ImportError:  # pragma: no cover - the build backend in pyproject
        raise unittest.SkipTest("setuptools is not installed")
    if int(setuptools.__version__.split(".")[0]) < 77:
        raise unittest.SkipTest(
            "setuptools>=77 is not installed (have %s)" % setuptools.__version__)
    out = Path(tempfile.mkdtemp(prefix="harness-wheel-"))
    # Call the declared backend directly: no isolated env, so the test needs
    # no network, and the wheel comes from the same backend the build uses.
    # The backend writes build/ and <name>.egg-info/ into the tree; remove the
    # ones this test created, so the run leaves no build junk behind.
    litter = [ROOT / "build", ROOT / "sovereign_harness.egg-info"]
    existed = {path: path.exists() for path in litter}
    here = os.getcwd()
    os.chdir(str(ROOT))
    try:
        name = backend.build_wheel(str(out))
    finally:
        os.chdir(here)
        for path, was_there in existed.items():
            if not was_there and path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    _WHEEL = out / name
    return _WHEEL


def pack_files() -> list:
    """Every file the source tree keeps under ``packs/``, as wheel names."""
    return sorted(p.relative_to(ROOT).as_posix()
                  for p in PACKS.rglob("*") if p.is_file())


class WheelPacksTest(unittest.TestCase):
    def setUp(self):
        self.wheel = built_wheel()
        with zipfile.ZipFile(self.wheel) as archive:
            self.names = set(archive.namelist())

    def test_wheel_carries_every_pack_file(self):
        expected = pack_files()
        self.assertTrue(expected, "the source tree has no packs/ files")
        missing = [name for name in expected if name not in self.names]
        self.assertEqual(
            [], missing,
            "the wheel omits %d of %d packs/ files, so an installed runtime "
            "cannot read them: %s" % (len(missing), len(expected), missing))

    def test_wheel_carries_the_price_snapshot(self):
        name = "packs/tiers.snapshot.json"
        self.assertIn(name, self.names)
        with zipfile.ZipFile(self.wheel) as archive:
            payload = json.loads(archive.read(name).decode("utf-8"))
        # The snapshot is the price data: a wheel that carries an empty one
        # would pass a presence check and still route on nothing.
        self.assertTrue(payload.get("price_table"),
                        "the shipped snapshot has no price_table")
        self.assertTrue(payload.get("captured_at"))

    def test_reader_finds_the_packs_directory(self):
        from harness import routing_table
        self.assertTrue(
            routing_table.PACKS_DIR.replace("\\", "/").endswith("/packs"),
            routing_table.PACKS_DIR)
        snapshot = routing_table.load_tier_snapshot()
        # "snapshot" is the reader's own word for "I opened the real file".
        self.assertEqual("snapshot", snapshot["source"])
        self.assertTrue(snapshot["price_table"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
