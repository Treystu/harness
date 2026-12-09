import os
from unittest.mock import patch

from scripts import arm_battery_instruments


def test_reading_sampler_checks_liveness_without_sending_a_signal(tmp_path):
    output = tmp_path / "samples.jsonl"
    output.write_text('{"type":"sample","i":1,"ts":"sample-time"}\n', encoding="utf-8")

    with (
        patch.object(arm_battery_instruments.os, "kill", side_effect=AssertionError("unexpected signal")),
        patch.object(arm_battery_instruments, "pid_alive", return_value=True) as pid_alive,
    ):
        sample = arm_battery_instruments._read_sampler_sample({"pid": os.getpid()}, None, output)

    pid_alive.assert_called_once_with(os.getpid())
    assert sample["alive"] is True
    assert sample["sequence"] == 1
