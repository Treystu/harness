"""Fail-closed drain hold reading for the Windows supervisor.

A drain hold keeps new work closed for the exact target process. An
unreadable or malformed ``drain.json`` must keep the hold and keep
admissions closed. The in-memory drain state clears only when the file is
confirmed absent. A present but malformed birth identity must stay
uncertain and must never release the hold.

The native PowerShell probe runs on Windows. Static contract checks run on
every host so a regression to the old fail-open shape is caught here too.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "windows_harness_service.ps1"
MIRROR = ROOT / "windows_service" / "windows_harness_service.ps1"
POWERSHELL = (shutil.which("powershell.exe") or shutil.which("powershell")
              or shutil.which("pwsh"))

NATIVE = r'''
param([string]$Source, [string]$Scratch)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Read-DrainHoldReading','Read-DrainHold','Get-DrainHoldIdentity',
                    'Test-DrainHoldIdentityMalformed','Get-DrainHoldTargetState',
                    'Complete-DrainHold','Resolve-DrainHold','Restore-DrainHold')) {
    $fn = $ast.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $true)
    if ($fn.Count -ne 1) { throw "missing function $name" }
    Invoke-Expression $fn[0].Extent.Text
}
function Check($Condition, [string]$Label) { if (-not $Condition) { throw "FAIL $Label" }; Write-Output "PASS $Label" }
function Write-ServiceLog($Message) { $script:lastLog = $Message }
function Write-DrainAudit { param($Event, $Reason, $Hold, $SuccessorPid, $SuccessorGeneration, $Detail) }
function Remove-DrainSignal { param() Remove-Item -LiteralPath (Join-Path $SupervisorDir 'drain.json') -Force -ErrorAction SilentlyContinue; return $true }
function Get-OwnedListenerIdentity([int]$ProcessId) { return $null }
function Test-BirthTicksMatch([long]$A, [long]$B) { return ($A -eq $B) }
$SupervisorDir = $Scratch
$script:draining = $true
$script:drainPid = 4242
$script:drainGeneration = '4242-100'
$script:drainReason = 'test'
$script:drainTargetIdentity = $null
$script:boundDrainSince = [DateTime]::MinValue
$script:drainActiveCount = 0
$script:drainActiveIds = @()
$script:drainLastCarryKey = ''
$path = Join-Path $Scratch 'drain.json'

# Malformed JSON: not absent, hold stays, admissions stay closed.
[IO.File]::WriteAllText($path, '{broken')
$r = Read-DrainHoldReading
Check ($r.state -eq 'unknown') 'malformed JSON is unknown, not absent'
Check ((Resolve-DrainHold -Healthy $false) -eq $null -and $script:draining) 'Resolve keeps drain on malformed JSON'
Check (-not (Complete-DrainHold 'test')) 'Complete refuses release on malformed JSON'
Check ($script:draining) 'malformed JSON keeps admissions closed'

# Present but malformed birth identity: uncertain, never a release.
[IO.File]::WriteAllText($path, '{"target_pid":4242,"target_birth_ticks":"not-a-number","target_image_path":"synthetic"}')
$r = Read-DrainHoldReading
Check ($r.state -eq 'valid') 'readable hold with malformed identity is read'
$hold = $r.hold
Check ((Get-DrainHoldTargetState $hold) -eq 'uncertain') 'malformed birth identity is uncertain'
$script:draining = $true
Check (-not (Complete-DrainHold 'test')) 'malformed birth identity cannot release the hold'
Check ($script:draining) 'malformed birth identity keeps admissions closed'

# A fractional PID cannot be silently rounded to a valid target.
[IO.File]::WriteAllText($path, '{"target_pid":4242.5}')
$r = Read-DrainHoldReading
Check ($r.state -eq 'unknown') 'fractional PID is unknown'

# Confirm absence: only now may the in-memory state clear.
Remove-Item -LiteralPath $path -Force
$r = Read-DrainHoldReading
Check ($r.state -eq 'absent') 'missing drain.json is confirmed absent'
Resolve-DrainHold -Healthy $false
Check (-not $script:draining) 'confirmed absence clears the drain state'

# A directory at drain.json is not a request file and must not become a hold
# that changes the stop path.
New-Item -ItemType Directory -Path $path | Out-Null
$script:draining = $false
$r = Read-DrainHoldReading
Check ($r.state -eq 'not_file') 'directory at drain.json path is not a hold'
Check ($null -eq (Read-DrainHold)) 'directory yields no drain hold'
Check (-not (Restore-DrainHold 'startup_restore')) 'restore ignores a directory at drain.json'
Check (-not $script:draining) 'directory does not set the drain state'
Remove-Item -LiteralPath $path -Force

# A repeated Test-Path fixture that always returns $false must not read a
# present hold as absent or clear the drain state.
function Test-Path { return $false }
$script:draining = $true
[IO.File]::WriteAllText($path, '{broken')
for ($i = 0; $i -lt 3; $i++) {
    $r = Read-DrainHoldReading
    Resolve-DrainHold -Healthy $false
    Check ($r.state -eq 'unknown') "repeated false Test-Path keeps malformed file unknown ($i)"
    Check ($script:draining) "repeated false Test-Path keeps draining ($i)"
}
Remove-Item -LiteralPath $path -Force

# Legacy hold with no identity fields needs conclusive native absence.
$script:draining = $true
[IO.File]::WriteAllText($path, '{"target_pid":4242}')
function Initialize-HarnessNative { return $false }
function Get-ProcessIdentity([int]$ProcessId) { return $null }
$r = Read-DrainHoldReading
Check ($r.state -eq 'valid') 'legacy hold is readable'
Check ((Get-DrainHoldTargetState $r.hold) -eq 'uncertain') 'legacy hold with unavailable identity is uncertain'
'''


class DrainHoldScriptContractTests(unittest.TestCase):
    def test_mirror_is_byte_identical(self):
        self.assertEqual(SCRIPT.read_bytes(), MIRROR.read_bytes())

    def test_clear_requires_confirmed_absence_and_rejects_malformed_identity(self):
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("function Read-DrainHoldReading", script)
        self.assertIn("state = 'absent'", script)
        self.assertIn("state = 'unknown'", script)
        self.assertIn("state = 'not_file'", script)
        self.assertIn("$reading.state -eq 'not_file'", script)
        start = script.index("function Read-DrainHoldReading")
        end = script.find("\nfunction ", start + 1)
        reader = script[start:end if end > 0 else len(script)]
        self.assertIn("Get-Item -LiteralPath $path -Force", reader)
        self.assertNotIn("(Test-Path", reader)
        self.assertIn("function Test-DrainHoldIdentityMalformed", script)
        self.assertIn("if (Test-DrainHoldIdentityMalformed $Hold) { return 'uncertain' }",
                      script)
        for name in ("Complete-DrainHold", "Resolve-DrainHold"):
            start = script.index(f"function {name}")
            end = script.find("\nfunction ", start + 1)
            body = script[start:end if end > 0 else len(script)]
            self.assertIn("if ($reading.state -eq 'absent')", body, name)
            self.assertNotIn("$hold = Read-DrainHold", body, name)


@unittest.skipUnless(POWERSHELL and os.name == "nt",
                     "Windows PowerShell required")
class DrainHoldNativeTests(unittest.TestCase):
    def test_unreadable_and_malformed_holds_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "drain_probe.ps1"
            probe.write_text(NATIVE, encoding="utf-8")
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-File", str(probe),
                 "-Source", str(SCRIPT), "-Scratch", folder],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            self.assertGreaterEqual(result.stdout.count("PASS "), 12,
                                    result.stdout)


if __name__ == "__main__":
    unittest.main()
