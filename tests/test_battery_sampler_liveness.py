import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import arm_battery_instruments


class BatterySamplerLivenessTests(unittest.TestCase):
    """This case was a module-level function taking pytest's `tmp_path`, so
    `unittest discover` never loaded it and CI reported a green suite that
    never ran it. One TestCase with its own temporary directory loads the
    case under both runners; the assertions are unchanged."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_reading_sampler_checks_liveness_without_sending_a_signal(self):
        output = Path(self._tmp.name) / "samples.jsonl"
        output.write_text('{"type":"sample","i":1,"ts":"sample-time"}\n', encoding="utf-8")

        with (
            patch.object(arm_battery_instruments.os, "kill", side_effect=AssertionError("unexpected signal")),
            patch.object(arm_battery_instruments, "pid_alive", return_value=True) as pid_alive,
        ):
            sample = arm_battery_instruments._read_sampler_sample({"pid": os.getpid()}, None, output)

        pid_alive.assert_called_once_with(os.getpid())
        self.assertIs(sample["alive"], True)
        self.assertEqual(sample["sequence"], 1)
