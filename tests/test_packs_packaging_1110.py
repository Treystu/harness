"""#1110 S4: packs/ has a packaging home.

Before this strike pyproject declared no home for packs/, so a wheel
install ran WITHOUT packs/tiers.snapshot.json (the price table of
record) and packs/fireworks.endpoints.json: routing fell back to the
bootstrap tables with an EMPTY price table -- the installed runtime and
the repo checkout silently ran different canonical data.

Two pins:
- the packaging declaration ships packs as a package with its JSON data;
- an installed layout (harness/ and packs/ as siblings, the platlib
  shape that declaration produces) resolves the snapshot and the
  fireworks pack from the packs directory, not the bootstrap fallback.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: the repo's deps_lock pattern
    import tomli as tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PacksPackagingDeclarationTests(unittest.TestCase):
    def test_pyproject_ships_the_packs_package_and_its_data(self):
        with open(os.path.join(ROOT, "pyproject.toml"), "rb") as fh:
            project = tomllib.load(fh)
        setuptools_cfg = project["tool"]["setuptools"]
        includes = setuptools_cfg["packages"]["find"]["include"]
        self.assertTrue(
            any(str(pat).startswith("packs") for pat in includes),
            f"no packs package in packages.find include: {includes}")
        pack_data = setuptools_cfg["package-data"].get("packs", [])
        self.assertIn("*.json", pack_data)
        with open(os.path.join(ROOT, "MANIFEST.in"), encoding="utf-8") as fh:
            self.assertIn("recursive-include packs", fh.read())


class InstalledLayoutResolutionTests(unittest.TestCase):
    def test_an_installed_layout_resolves_the_snapshot(self):
        with tempfile.TemporaryDirectory() as layout:
            for name in ("harness", "packs"):
                shutil.copytree(
                    os.path.join(ROOT, name), os.path.join(layout, name),
                    ignore=shutil.ignore_patterns("__pycache__"))
            probe = (
                "import json\n"
                "from harness.routing_table import load_tier_snapshot\n"
                "from harness.endpoint_pricing import load_fireworks_endpoints\n"
                "snap = load_tier_snapshot()\n"
                "fw = load_fireworks_endpoints()\n"
                "print(json.dumps({'source': snap['source'],\n"
                "                  'prices': len(snap['price_table']),\n"
                "                  'fireworks': len(fw['endpoints'])}))\n"
            )
            env = dict(os.environ, PYTHONPATH=layout)
            out = subprocess.run(
                [sys.executable, "-c", probe], cwd=layout, env=env,
                capture_output=True, text=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            result = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertEqual(result["source"], "snapshot")
            self.assertGreater(result["prices"], 0)
            self.assertGreater(result["fireworks"], 0)


if __name__ == "__main__":
    unittest.main()
