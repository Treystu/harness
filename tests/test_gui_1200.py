"""#1200 (D-R7-3): no duplicate gui_down LAUNCH after a successful start.

A single 400 ms TCP miss while the server was alive or starting made the
supervisor auto-start a second server, which then exited 1 on the owned port.
The cure confirms liveness with the listener PID and a second probe before
reporting the GUI down or launching, and Start-HarnessServer refuses to launch
while the port is already owned.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"


class GuiDownDuplicateLaunchTests(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding="utf-8")

    def test_liveness_is_confirmed_before_auto_start_or_down_report(self):
        self.assertIn("function Test-GuiAlive", self.script)
        self.assertIn("if ((Get-GuiPid) -gt 0) { return $true }", self.script)
        self.assertIn("if (Test-GuiPort -TimeoutMs 800) { return $true }",
                      self.script)
        # Both the supervisor cycle and Save-UnifiedState use the confirmed
        # liveness probe, so a transient miss cannot read as down.
        self.assertGreaterEqual(self.script.count("$portUp = Test-GuiAlive"),
                                2)
        self.assertNotIn("$portUp = Test-GuiPort -TimeoutMs 400",
                         self.script)

    def test_start_refuses_while_the_port_is_owned(self):
        self.assertIn(
            "if ((Get-GuiPid) -gt 0 -or (Test-GuiPort -TimeoutMs 400)) {",
            self.script)
        self.assertIn("note=port_{1}_already_listening", self.script)
        self.assertIn("return $false\n    }\n    try {", self.script)

    def test_successful_start_resets_the_auto_start_cooldown(self):
        marker = ("$script:pendingStartReason = ''\n"
                  "            $script:lastAutoStartAttempt = Get-Date\n"
                  "            $script:lastMcpProbeAt = [DateTime]::MinValue")
        self.assertIn(marker, self.script)


if __name__ == "__main__":
    unittest.main()
