"""D-TIMEOUT: a timeout that could not reap its tree must say so.

``drain_after_kill`` ended with

    try:
        process.wait(timeout=_DRAIN_SECONDS)
    except subprocess.TimeoutExpired:
        pass

so when the killed tree outlived the drain, ``run_tree`` returned the ordinary
``124`` with the ordinary message and nothing distinguished a clean stop from a
process still alive. The cure keeps the message byte-identical -- consumers match
on it -- and records the fact on the result.
"""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from harness import osal


class _FakeProcess:
    """A child that never gets reaped: every wait expires."""

    def __init__(self, pid=4242):
        self.pid = pid
        self.returncode = None
        self.stdout = None
        self.stderr = None
        self.killed = False

    def communicate(self, timeout=None):
        raise subprocess.TimeoutExpired("fake", timeout)

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired("fake", timeout)

    def kill(self):
        self.killed = True

    def poll(self):
        return None


class _ReapableProcess(_FakeProcess):
    """A child that dies as soon as it is killed."""

    def wait(self, timeout=None):
        return 0


class TimeoutReapVerdictTests(unittest.TestCase):
    def _run(self, process):
        with mock.patch.object(osal.subprocess, "Popen", return_value=process), \
                mock.patch.object(osal, "_kill_tree", return_value=True):
            return osal.run_tree(["x"], timeout=0.1)

    def test_a_timeout_that_cannot_reap_reports_not_reaped(self):
        result = self._run(_FakeProcess())
        self.assertEqual(result.returncode, 124)
        self.assertIs(result.reaped, False)

    def test_the_timeout_message_is_byte_identical(self):
        result = self._run(_FakeProcess())
        self.assertEqual(result.stdout,
                         "command timed out after 0.1s: x")

    def test_a_reaped_timeout_still_reports_124_and_reaped(self):
        result = self._run(_ReapableProcess())
        self.assertEqual(result.returncode, 124)
        self.assertIs(result.reaped, True)

    def test_existing_construction_sites_keep_their_meaning(self):
        self.assertIs(osal.CommandResult(0).reaped, True)
        self.assertIs(osal.CommandResult(124, "command timed out").reaped, True)


if __name__ == "__main__":
    unittest.main()
