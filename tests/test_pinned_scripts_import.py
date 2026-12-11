"""The driver imports ``scripts`` from the tree that owns it, never by accident.

Measured 2026-12-11: ``laptop_driver_ctl`` reached ``scripts.freebuff_queue``
and the tick reached ``scripts.windows_freebuff_watch`` with a bare package
import. That resolves only when a checkout happens to be on ``sys.path``, and
then it may be another tree: an ambient ``PYTHONPATH`` loads a foreign
``scripts`` first, and the tick runs code that no pin installed while every
surface reads the pinned head.

Each import experiment runs in its own interpreter: the cure replaces a
``scripts`` module object, and doing that inside the shared pytest process
would change what sibling suites patched. A subprocess is also the true shape,
because the scheduled task runs the ctl as its own process.
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from harness import laptop_driver_ctl as ctl

REPO_ROOT = Path(ctl.__file__).resolve().parent.parent


def _tree(root: Path, marker: str) -> Path:
    package = root / "scripts"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "windows_freebuff_watch.py").write_text(
        f"MARKER = {marker!r}\n", encoding="utf-8")
    (package / "freebuff_queue.py").write_text(
        f"MARKER = {marker!r}\n\n\nclass QueueStateMissing(Exception):\n    pass\n\n\n"
        "def queue_id():\n    raise QueueStateMissing('no state file')\n",
        encoding="utf-8")
    return package


def _run(body: str, extra_env: dict) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env.update(extra_env)
    completed = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(body)],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120)
    if completed.returncode != 0:
        raise AssertionError(f"child failed: {completed.stderr[-2000:]}")
    return json.loads(completed.stdout.strip().splitlines()[-1])


class PinnedScriptsImportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_the_named_tree_wins_over_a_loaded_foreign_tree(self):
        ambient = self.base / "ambient"
        pinned = self.base / "pinned"
        _tree(ambient, "ambient")
        _tree(pinned, "pinned")
        result = _run(
            f'''
            import importlib, json, sys
            from pathlib import Path
            from harness import laptop_driver_ctl as ctl
            sys.path.insert(0, {str(ambient)!r})
            first = importlib.import_module("scripts.windows_freebuff_watch")
            module = ctl._scripts_import("windows_freebuff_watch", root={str(pinned)!r})
            print(json.dumps({{"before": first.MARKER, "after": module.MARKER,
                              "root": str(Path(module.__file__).resolve().parent.parent)}}))
            ''', {})
        self.assertEqual(result["before"], "ambient")
        self.assertEqual(result["after"], "pinned")
        self.assertEqual(Path(result["root"]).resolve(), pinned.resolve())

    def test_a_root_without_the_package_is_named_in_the_refusal(self):
        empty = self.base / "empty"
        empty.mkdir()
        with self.assertRaises(ModuleNotFoundError) as caught:
            ctl._scripts_import("freebuff_queue", root=str(empty))
        self.assertIn(str(empty), str(caught.exception))
        self.assertIn("no scripts/__init__.py", str(caught.exception))

    def test_dispatch_issue_resolves_without_the_checkout_on_sys_path(self):
        """The status and alert paths must not need cwd or PYTHONPATH luck."""
        state = self.base / "queue.json"
        result = _run(
            '''
            import json, sys
            from pathlib import Path
            from harness import laptop_driver_ctl as ctl
            repo = str(Path(ctl.__file__).resolve().parent.parent)
            sys.path[:] = [p for p in sys.path
                           if Path(p or ".").resolve() != Path(repo)]
            for key in [k for k in list(sys.modules)
                        if k == "scripts" or k.startswith("scripts.")]:
                del sys.modules[key]
            print(json.dumps({"dispatch": ctl.dispatch_issue({})}))
            ''',
            {"HARNESS_DRIVER_RUNTIME_ROOT": "",
             "HARNESS_FREEBUFF_QUEUE_STATE": str(state)})
        self.assertEqual(result["dispatch"], "")

    def test_the_emitted_launcher_drops_a_foreign_scripts_before_the_tick_import(self):
        source = ctl._RUN_WATCH_PY
        guard = source.index("del sys.modules[_stale]")
        tick_import = source.index("from scripts import windows_freebuff_watch")
        self.assertLess(guard, tick_import)
        self.assertIn('k == "scripts" or k.startswith("scripts.")', source)


if __name__ == "__main__":
    unittest.main()
