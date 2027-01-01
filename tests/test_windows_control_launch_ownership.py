"""Control endpoint launch ownership: no duplicate start while unresolved.

Extracts Start-ControlEndpoint and Ensure-ControlEndpoint from the real service
script and drives them with a Python stand-in for the control daemon. The
stand-in never binds the control port, so ownership must be held across the
retry boundary.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

PROBE = r'''
param([string]$Source, [string]$Python, [string]$ControlRepo, [string]$Mode)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Start-ControlEndpoint','Ensure-ControlEndpoint')) {
    $fn = $ast.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $true)
    if ($fn.Count -ne 1) { throw "missing function $name" }
    Invoke-Expression $fn[0].Extent.Text
}
function Assert([bool]$Condition, [string]$Label) {
    if (-not $Condition) { throw "FAIL $Label" }
    Write-Output "PASS $Label"
}
$ControlExe = $Python
$PyExe = $Python
$ControlPort = 18765
$Port = 18764
$SupervisorDir = Join-Path $ControlRepo 'supervisor'
$ConfigDir = Join-Path $ControlRepo 'config'
[IO.Directory]::CreateDirectory($SupervisorDir) | Out-Null
[IO.Directory]::CreateDirectory($ConfigDir) | Out-Null
$script:controlProc = $null
$script:controlLaunchIdentity = $null
$script:controlListenIdentity = $null
$script:controlEndpointUp = $false
$script:lastControlStartAttempt = [DateTime]::MinValue
$script:logs = @()
$script:launchedPids = @()
function Write-ServiceLog([string]$Message) { $script:logs += $Message }
function Get-ControlOwnership { return [pscustomobject]@{ State='absent'; Pid=0; Identity=$null } }
function Test-TcpPort { param([int]$TargetPort,[int]$TimeoutMs=0); return $false }
function Get-ProcessIdentity([int]$ProcessId) {
    if ($script:launchedPids -notcontains $ProcessId) { $script:launchedPids += $ProcessId }
    return [pscustomobject]@{ pid=$ProcessId; birth_ticks=133000000000000000L; image_path='synthetic.exe' }
}
function Test-BirthTicksMatch([long]$ActualFileTime,[long]$StoredTicks) { return $true }
function Get-CachedProcessIdentityState([int]$ProcessId,$Cached) {
    try { $null = Get-Process -Id $ProcessId -ErrorAction Stop; return 'match' } catch { return 'gone' }
}
function Test-CachedProcessIdentity([int]$ProcessId,$Cached) {
    return ((Get-CachedProcessIdentityState $ProcessId $Cached) -eq 'match')
}
function Test-ProcessDescendsFrom([int]$ProcessId,[int]$AncestorPid,$AncestorIdentity) { return $false }
function Stop-OwnedProcessSafe([int]$ProcessId,$Identity) {
    try { Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue } catch { }
    return 'terminated'
}
try {
    if ($Mode -eq 'sleep') {
        $started = Get-Date
        $ok = Start-ControlEndpoint
        $elapsed = ((Get-Date) - $started).TotalSeconds
        $logText = ($script:logs -join "`n")
        Assert (-not $ok) 'unverified live launch returns false'
        Assert ($script:launchedPids.Count -eq 1) ("exactly one launch while identity unresolved: {0}" -f $script:launchedPids.Count)
        Assert ($logText -match 'awaiting owned launch; identity=match') 'held launch ownership logged'
        Assert ($logText -notmatch 'attempt=2') 'no second launch attempt while unresolved'
        Assert ($null -ne $script:controlLaunchIdentity) 'launch identity retained'
        Assert ($elapsed -ge 2.5) ("waited the existing verification window: {0:N1}s" -f $elapsed)
        Assert (((Get-Date) - $script:lastControlStartAttempt).TotalSeconds -lt 30) '30 second retry window set'
        $again = Ensure-ControlEndpoint
        Assert (-not $again) 'ensure refuses rapid retry inside 30s'
        Assert ($script:launchedPids.Count -eq 1) 'no rapid duplicate start inside 30s'
        $script:lastControlStartAttempt = (Get-Date).AddSeconds(-31)
        $retry = Ensure-ControlEndpoint
        Assert (-not $retry) 'retry after 30s still refuses duplicate while launch alive'
        Assert ($script:launchedPids.Count -eq 1) 'no duplicate start after 30s while launch alive'
        Assert (@($script:logs | Where-Object { $_ -match 'awaiting owned launch' }).Count -ge 2) 'held ownership refused the retry'
        Write-Output 'PASS sleep scenario'
    } elseif ($Mode -eq 'exit') {
        $ok = Start-ControlEndpoint
        $logText = ($script:logs -join "`n")
        Assert (-not $ok) 'conclusively exited launches return false'
        Assert ($script:launchedPids.Count -eq 3) ("three bounded attempts when each launch exited: {0}" -f $script:launchedPids.Count)
        Assert ($logText -match 'CONTROL endpoint attempt=1 failed') 'attempt 1 logged'
        Assert ($logText -match 'CONTROL endpoint attempt=2 failed') 'attempt 2 logged'
        Assert ($logText -match 'CONTROL endpoint attempt=3 failed') 'attempt 3 logged'
        Assert ($logText -match 'CONTROL endpoint unavailable after 3 attempts') 'three-attempt exhaustion logged'
        Write-Output 'PASS exit scenario'
    } else {
        throw "unknown mode $Mode"
    }
} finally {
    foreach ($childPid in $script:launchedPids) {
        try { Stop-Process -Id $childPid -Force -ErrorAction SilentlyContinue } catch { }
    }
}
'''

FAKE_CONTROL = r'''
import os
import time

here = os.path.dirname(__file__)
with open(os.path.join(here, "mode.txt"), encoding="utf-8") as handle:
    mode = handle.read().strip()
if mode == "sleep":
    time.sleep(120)
else:
    time.sleep(0.4)
'''


@unittest.skipUnless(os.name == "nt" and POWERSHELL,
                     "Windows PowerShell required")
class ControlLaunchOwnershipTests(unittest.TestCase):
    def test_launch_ownership_held_until_conclusive_exit_and_three_attempt_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            control_repo = base / "controlrepo"
            package = control_repo / "harness"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "service_control.py").write_text(FAKE_CONTROL, encoding="utf-8")
            probe = base / "probe.ps1"
            probe.write_text(PROBE, encoding="utf-8")
            for mode in ("sleep", "exit"):
                (package / "mode.txt").write_text(mode, encoding="utf-8")
                result = subprocess.run(
                    [POWERSHELL, "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-File", str(probe),
                     "-Source", str(SCRIPT), "-Python", sys.executable,
                     "-ControlRepo", str(control_repo), "-Mode", mode],
                    capture_output=True, text=True, timeout=90)
                self.assertEqual(
                    result.returncode, 0,
                    mode + ": " + result.stdout + result.stderr)
                self.assertIn("PASS " + mode + " scenario", result.stdout)


if __name__ == "__main__":
    unittest.main()
