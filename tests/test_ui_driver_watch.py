"""Execute the watch control interactions against the real UI card under Node."""
import shutil
import subprocess
import unittest
from pathlib import Path


class UiDriverWatchTests(unittest.TestCase):
    def test_watch_controls_and_pending_stop(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("optional deps: Node.js is not installed")
        result = subprocess.run(
            [node, "--test", str(Path(__file__).with_name("ui_driver_watch.test.cjs"))],
            capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)
