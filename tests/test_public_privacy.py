"""Public-surface guards: the laptop driver control carries no owner path."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from harness import laptop_driver_ctl
from harness.errors import HarnessError

USER_PATH = (
    r"[A-Za-z]:\\+Users\\+",
    r"[A-Za-z]:/+Users/+",
    r"/home/[a-z_][a-z0-9_-]*/",
)
DRIVE_PATH = (r"[A-Za-z]:\\+Python3", r"[A-Za-z]:/+Python3")


class NoOwnerPathTests(unittest.TestCase):
    def test_the_module_source_carries_no_user_or_drive_path(self):
        source = Path(laptop_driver_ctl.__file__).read_text(encoding="utf-8")
        for pattern in USER_PATH + DRIVE_PATH:
            self.assertNotRegex(source, pattern, f"module source matches {pattern}")

    def test_the_generated_runner_carries_no_user_or_drive_path(self):
        for pattern in USER_PATH + DRIVE_PATH:
            self.assertNotRegex(laptop_driver_ctl._RUN_WATCH_PY, pattern, pattern)

    def test_the_default_root_is_an_empty_placeholder(self):
        self.assertEqual(laptop_driver_ctl.DEFAULT_DRIVER_ROOT, "")
        self.assertEqual(laptop_driver_ctl.DRIVER_ROOT_UNSET, "")


class RefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-public-privacy-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": str(Path(self.tmp) / "driver-watch"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env.start()
        self.addCleanup(env.stop)

    def test_install_without_a_root_refuses(self):
        with self.assertRaises(HarnessError) as caught:
            laptop_driver_ctl.install_laptop_watch()
        self.assertIn("driver_root", str(caught.exception))

    def test_start_without_a_root_refuses(self):
        watch = Path(self.tmp) / "driver-watch"
        watch.mkdir(parents=True, exist_ok=True)
        (watch / "control.json").write_text(
            '{"enabled": false, "paused": false}', encoding="utf-8")
        with mock.patch.object(laptop_driver_ctl.watch_readiness,
                               "require_watch_readiness", return_value={}):
            with self.assertRaises(HarnessError) as caught:
                laptop_driver_ctl.driver_watch_control("start", by="test")
        self.assertIn("driver_root", str(caught.exception))
