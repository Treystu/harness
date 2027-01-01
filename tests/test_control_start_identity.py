"""Native PowerShell state-machine regression with no process launches or ports."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "windows_harness_service.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")

NATIVE = r'''
param([string]$Source)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
# Extract only state-machine definitions. All OS/process/network calls are mocked.
foreach ($name in @('Test-ControlRetainedLive','Start-ControlEndpoint')) {
    $fn = $ast.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $true)
    if ($fn.Count -eq 1) { Invoke-Expression $fn[0].Extent.Text }
    elseif ($name -eq 'Start-ControlEndpoint') { throw 'missing start function' }
}
function Check($Condition, [string]$Label) { if (-not $Condition) { throw "FAIL $Label" }; Write-Output "PASS $Label" }
function Write-ServiceLog($Message) { $script:logs += $Message }
function Start-Sleep { param($Milliseconds) }
function Test-Path { param($LiteralPath,$PathType) return $true }
function Test-TcpPort { param($TargetPort,$TimeoutMs) return $script:ready }
function Get-ControlOwnership {
    if ($script:mode -eq 'foreign' -or ($script:mode -eq 'foreign_after' -and $script:starts -gt 0)) {
        return [pscustomobject]@{State='foreign'; Pid=9000; Identity=$null}
    }
    if ($script:ready) { return [pscustomobject]@{State='owned'; Pid=1001; Identity=$script:controlLaunchIdentity} }
    return [pscustomobject]@{State='absent'; Pid=0; Identity=$null}
}
function Get-CachedProcessIdentityState([int]$ProcessId,$Cached) {
    if ($script:mode -eq 'unknown') { return 'query_failed' }
    if ($script:mode -eq 'exited') { return 'gone' }
    return 'match'
}
function Get-ProcessIdentity($ProcessId) {
    if ($script:mode -eq 'no_identity') { return $null }
    return [pscustomobject]@{pid=$ProcessId;birth_ticks=133000000000000000L;image_path='synthetic'}
}
function Test-BirthTicksMatch($a,$b) { return $true }
function Stop-OwnedProcessSafe($ProcessId,$Identity) {
    if ($ProcessId -ne $script:controlLaunchIdentity.pid) { throw 'nonowned stop attempted' }
    $script:stops++
    return 'query_failed'
}
function New-Object([string]$TypeName) {
    if ($TypeName -eq 'System.Diagnostics.ProcessStartInfo') {
        return [pscustomobject]@{FileName='';Arguments='';WorkingDirectory='';UseShellExecute=$true;CreateNoWindow=$false;EnvironmentVariables=@{}}
    }
    if ($TypeName -ne 'System.Diagnostics.Process') { throw "unexpected object $TypeName" }
    $obj = [pscustomobject]@{StartInfo=$null;Id=0;StartTime=[DateTime]'2025-01-01';HasExited=$false}
    $obj | Add-Member ScriptMethod Start {
        $script:starts++
        if ($script:mode -eq 'broken') { throw 'synthetic start failure' }
        $this.Id = 1000 + $script:starts
        $this.HasExited = ($script:mode -eq 'exited')
        return $true
    }
    $obj | Add-Member ScriptMethod Dispose { $script:disposes++ }
    $obj | Add-Member ScriptMethod Kill { $script:kills++; throw 'unexpected kill' }
    return $obj
}
function Reset([string]$Mode) {
    $script:mode=$Mode; $script:starts=0; $script:disposes=0; $script:kills=0; $script:stops=0; $script:logs=@(); $script:ready=$false
    $script:controlProc=$null; $script:controlLaunchIdentity=$null; $script:controlListenIdentity=$null; $script:controlEndpointUp=$false
}
$ControlExe='synthetic.exe'; $PyExe=$ControlExe; $ControlPort=1; $Port=2; $SupervisorDir='synthetic'; $ConfigDir='synthetic'; $ControlRepo='synthetic'
Reset 'slow'
Check (-not (Start-ControlEndpoint)) 'slow launch not advertised'
Check ($script:starts -eq 1) 'slow launch no duplicate within retry loop'
Check ($script:controlLaunchIdentity.pid -eq 1001 -and $script:disposes -eq 0) 'slow launch identity and handle retained'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 1) 'later retry waits for existing launch'
$script:ready=$true
Check ((Start-ControlEndpoint) -and $script:starts -eq 1) 'same owned launch can become ready'
Reset 'unknown'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 1) 'unknown identity query defers retry'
Check ($script:controlLaunchIdentity.pid -eq 1001 -and $script:disposes -eq 0) 'unknown identity remains discoverable'
Reset 'no_identity'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 1) 'failed identity acquisition does not duplicate'
Check ($null -ne $script:controlProc -and $script:kills -eq 0 -and $script:disposes -eq 0) 'unverified process handle retained without kill'
Reset 'broken'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 3) 'confirmed start errors retain three retries'
Check (($script:logs -join "`n") -match 'CONTROL endpoint attempt=1 failed' -and ($script:logs -join "`n") -match 'CONTROL endpoint unavailable after 3 attempts') 'existing failure log contract retained'
Reset 'exited'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 3 -and $script:disposes -eq 2) 'proven exited launches permit three retries'
Reset 'foreign'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 0 -and $script:stops -eq 0) 'foreign listener refused without launch or stop'
Reset 'foreign_after'
Check (-not (Start-ControlEndpoint) -and $script:starts -eq 1 -and $script:stops -eq 1) 'foreign appearance retries no duplicate after unresolved owned stop'
Check ($script:controlLaunchIdentity.pid -eq 1001 -and $script:disposes -eq 0 -and $script:kills -eq 0) 'unresolved stop preserves exact owned handle'
'''


@unittest.skipUnless(os.name == "nt" and POWERSHELL, "platform: Native PowerShell required")
class NativeControlStartTests(unittest.TestCase):
    def test_control_retry_preserves_uncertain_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "probe.ps1"
            probe.write_text(NATIVE, encoding="utf-8")
            run = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe), "-Source", str(SCRIPT)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.count("PASS "), 15, run.stdout)
