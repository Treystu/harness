"""Restart reliability: the F10 module path and the owner's composer ruling.

F10: standing-20261129-061753-315608d2 parked with
``No module named 'scripts'`` because the phase helper inherited the Task
Scheduler's cwd. The phase child now carries the runtime home on PYTHONPATH and
runs from it, so cwd can never decide which code a restart imports.

The composer ruling (#295 c.7253161952) makes a foreign draft a Branch B event,
never a park: valid text is sent as-is, anything else is relayed, cleared and
replaced with the run's continuation text.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_runner as runner


class _FakeProcess:
    pid = 4242
    returncode = 0

    def communicate(self, timeout=None):
        return "Platform state: ok", ""


class ForeignCwdModulePathTests(unittest.TestCase):
    def test_the_runtime_home_is_first_on_the_child_module_path(self):
        env = runner.phase_child_env({})
        root = Path(runner.__file__).resolve().parent.parent
        self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], str(root))

    def test_the_dispatch_module_imports_from_a_foreign_cwd(self):
        env = runner.phase_child_env({"PYTHONPATH": ""})
        with tempfile.TemporaryDirectory() as tmp:
            probe = subprocess.run(
                [sys.executable, "-c",
                 "import importlib.util as u;"
                 "print(u.find_spec('scripts.windows_freebuff_dispatch').origin)"],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertTrue(probe.stdout.strip().endswith("windows_freebuff_dispatch.py"),
                        probe.stdout)

    def test_every_phase_child_runs_from_the_pinned_home(self):
        captured = {}

        class _Capturing(_FakeProcess):
            def __init__(self, *args, **kwargs):
                captured.update(kwargs)

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(runner.subprocess, "Popen", _Capturing):
            runner.run_phases(Path(tmp), "9ecc3453", Mock(),
                              phases=("send",), standing=True)
        root = str(Path(runner.__file__).resolve().parent.parent)
        self.assertEqual(captured["cwd"], root)
        self.assertEqual(captured["env"]["PYTHONPATH"].split(os.pathsep)[0], root)


class ComposerRulingTests(unittest.TestCase):
    def test_text_valid_for_the_lane_is_sent_as_is(self):
        self.assertEqual(dispatch.restart_composer_action("staged", True),
                         "send-as-is")

    def test_foreign_text_at_a_restart_is_replaced_not_parked(self):
        self.assertEqual(dispatch.restart_composer_action("foreign", True),
                         "replace-and-send")

    def test_a_one_shot_dispatch_keeps_the_preserve_refusal(self):
        self.assertEqual(dispatch.restart_composer_action("foreign", False),
                         "refuse")

    def test_the_restart_path_records_which_branch_fired(self):
        source = Path(dispatch.__file__).read_text(encoding="utf-8")
        self.assertIn('step_id="composer-foreign-replaced"', source)
        self.assertIn('branch="B"', source)
        # The superseded preserve-and-send handoff is gone from the restart path.
        self.assertNotIn('step_id="foreign-staged-send-only"', source)


if __name__ == "__main__":
    unittest.main()
