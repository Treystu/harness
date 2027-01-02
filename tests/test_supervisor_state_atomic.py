"""Native state/marker regression without launching or stopping any supervisor."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")

NATIVE = r'''
param([string]$Source, [string]$Scratch)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
# Extract only named functions: never dot-source the supervisor or its actions.
foreach ($name in @('Get-ActiveRunState','Write-AtomicJsonFile','Save-UnifiedState')) {
    $fn = $ast.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $true)
    if ($fn.Count -ne 1) { throw "missing function $name" }
    Invoke-Expression $fn[0].Extent.Text
}
function Check($Condition, [string]$Label) { if (-not $Condition) { throw "FAIL $Label" }; Write-Output "PASS $Label" }
$SupervisorDir = $Scratch
$State = Join-Path $Scratch 'state.json'
$marker = Join-Path $Scratch 'active_runs.json'
function Test-GuiAlive { return $false }
function Get-GuiPid { return 0 }
function Get-BoundMb { return [pscustomobject]@{Bound=512;Free=1024;Total=2048} }
function Get-HardRssLimit($Bound) { return $Bound * 2 }
function Get-CriticalFreeLimit { return 256 }
function Get-FreeDiskMb([string]$Path) { return 4096 }
function Get-OwnedListenerIdentity([int]$ProcessId) { return $null }
function Get-WorkingSetMb([int]$ProcessId) { return 0 }
function Normalize-BirthTicks([long]$Ticks) { return $Ticks }
function Get-ControlOwnership { return [pscustomobject]@{State='absent';Pid=0;Identity=$null} }
function Test-TcpPort { return $false }
function Get-ProcessIdentity($ProcessId) { return [pscustomobject]@{pid=$ProcessId;birth_ticks=133000000000000000L;image_path='synthetic'} }
function Write-ServiceLog($Message) { $script:lastLog = $Message }
$script:starts = 0
$script:lastStateSave = [DateTime]'2026-01-01T00:00:00Z'
$previous = $script:lastStateSave
[IO.Directory]::CreateDirectory($State) | Out-Null
Check (-not (Save-UnifiedState)) 'directory rejected by actual Save-UnifiedState'
Check ($script:lastStateSave -eq $previous) 'failed state write does not advance success timestamp'
Check ($script:lastLog -match 'STATE write_failed') 'failed state write recorded'
Check (@([IO.Directory]::GetFileSystemEntries($State)).Count -eq 0) 'directory remains empty, no moved temporary'
[IO.Directory]::Delete($State)
Check (Save-UnifiedState) 'normal State save creates canonical file'
Check ($script:lastStateSave -gt $previous) 'successful timestamp advances'
$good = [IO.File]::ReadAllText($State)
$previous = $script:lastStateSave
$held = [IO.File]::Open($State, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
try {
    # Windows reader denies delete/rename. POSIX sharing semantics can differ.
    if ($env:OS -eq 'Windows_NT') {
        Check (-not (Save-UnifiedState)) 'held reader refuses replacement'
        Check ($script:lastStateSave -eq $previous) 'held-reader does not advance state freshness'
        Check ([IO.File]::ReadAllText($State) -ceq $good) 'held reader preserves prior exact bytes'
    }
} finally { $held.Dispose() }
Check (Save-UnifiedState) ("retry after reader release succeeds: " + $script:lastLog)
Check (@([IO.Directory]::GetFiles($Scratch, '*.tmp')).Count -eq 0) 'no orphan state temporaries'
$currentPid = 43210
$now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0
$birth = [long](($now - 3600) * 10000000.0) + 116444736000000000L
$generation = ('{0}-{1}' -f $currentPid,$birth)
function Read-Marker($Payload) {
    [IO.File]::WriteAllText($marker, ($Payload | ConvertTo-Json -Depth 4 -Compress))
    return Get-ActiveRunState -CurrentPid $currentPid -CurrentBirthTicks $birth
}
function Unknown($Payload, [string]$Label) {
    $r = Read-Marker $Payload
    Check ($r.Unknown -and -not $r.Fresh -and $r.Count -eq -1) $Label
}
$base = @{pid=$currentPid;generation=$generation;updated_at=$now;count=0;run_ids=@()}
$r = Get-ActiveRunState -CurrentPid $currentPid -CurrentBirthTicks $birth
Check ($r.Unknown -and $r.Count -eq -1) 'absent marker unknown'
$r = Read-Marker $base
Check ($r.Fresh -and -not $r.Unknown -and $r.Count -eq 0) 'valid exact-birth fresh zero'
$payload = $base.Clone(); $payload.count=1; $payload.run_ids=@('live')
$r = Read-Marker $payload
Check ($r.Fresh -and $r.Count -eq 1 -and $r.RunIds[0] -eq 'live') 'valid exact-birth active run'
$payload = $base.Clone(); $payload.Remove('generation'); Unknown $payload 'missing generation unknown'
$payload = $base.Clone(); $payload.generation='43210-not-a-generation'; Unknown $payload 'malformed generation unknown'
$payload = $base.Clone(); $payload.generation=('43210-{0}' -f ($birth - 10000000)); Unknown $payload 'same-PID old birth unknown'
$payload = $base.Clone(); $payload.pid=99999; $payload.generation=('99999-{0}' -f $birth); Unknown $payload 'foreign PID unknown'
$payload = $base.Clone(); $payload.updated_at=$now+2; Unknown $payload 'future timestamp unknown'
$payload = $base.Clone(); $payload.updated_at=$now-90; Unknown $payload 'stale zero unknown'
$payload = $base.Clone(); $payload.updated_at=$now-7200; Unknown $payload 'pre-birth timestamp unknown'
$payload = $base.Clone(); $payload.count=0.49; Unknown $payload 'fractional count unknown'
$payload = $base.Clone(); $payload.count=$false; Unknown $payload 'boolean count unknown'
$payload = $base.Clone(); $payload.Remove('run_ids'); Unknown $payload 'missing ids unknown'
$payload = $base.Clone(); $payload.run_ids=''; Unknown $payload 'scalar ids unknown'
[IO.File]::WriteAllText($marker, '{broken')
$r = Get-ActiveRunState -CurrentPid $currentPid -CurrentBirthTicks $birth
Check ($r.Unknown -and $r.Count -eq -1) 'malformed JSON unknown'
'''


@unittest.skipUnless(POWERSHELL and os.name == "nt", "Windows PowerShell required")
class NativeStateTests(unittest.TestCase):
    def test_atomic_state_and_exact_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            test = Path(folder) / "probe.ps1"
            test.write_text(NATIVE, encoding="utf-8")
            result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive",
                                     "-ExecutionPolicy", "Bypass", "-File", str(test),
                                     "-Source", str(SCRIPT), "-Scratch", folder],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertGreaterEqual(result.stdout.count("PASS "), 24, result.stdout)


if __name__ == "__main__":
    unittest.main()
