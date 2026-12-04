"""Native retained-handle termination without touching the production watch."""
import os
import subprocess
import sys
import unittest

from driver_core import process


@unittest.skipUnless(os.name == "nt", "Windows retained process handles")
class OwnedTerminationTests(unittest.TestCase):
    def test_wrong_creation_identity_never_signals_the_live_process(self):
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertFalse(process.terminate_owned(child.pid, "windows:1"))
            self.assertIsNone(child.poll())
            identity = process.process_identity(child.pid)
            self.assertTrue(process.terminate_owned(child.pid, identity))
            child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)

    def test_retained_handles_reject_an_unrelated_process_in_the_snapshot(self):
        children = [subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"],
                                     creationflags=subprocess.CREATE_NO_WINDOW) for _ in range(2)]
        root, sentinel = children
        try:
            identity = process.process_identity(root.pid)
            member = {"pid": sentinel.pid, "identity": process.process_identity(sentinel.pid)}
            self.assertFalse(process.terminate_owned(root.pid, identity, members=[member]))
            self.assertIsNone(root.poll())
            self.assertIsNone(sentinel.poll())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)
