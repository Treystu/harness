"""Mock-only PowerShell uncertainty regression."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
PROBE = r"""
param($Source,$Scratch)
$ErrorActionPreference='Continue'
$t=$null;$e=$null;$a=[System.Management.Automation.Language.Parser]::ParseFile($Source,[ref]$t,[ref]$e)
foreach($n in @('Remove-DrainSignal','Get-DrainHoldIdentity','Test-DrainHoldIdentityMalformed','Get-DrainHoldTargetState','Get-CachedProcessIdentityState')){
 $f=$a.FindAll({param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $x.Name -eq $n},$true)
 if($f.Count -ne 1){throw "missing $n"}
 Invoke-Expression $f[0].Extent.Text
}
function Check($ok,$label){if(-not $ok){throw "FAIL $label"};Write-Output "PASS $label"}
$SupervisorDir=$Scratch
$script:mode='access';$script:deleted=$false
function Get-Item {
 [CmdletBinding()] param([string]$LiteralPath,[switch]$Force)
 if($script:mode -eq 'access' -or ($script:mode -eq 'post_error' -and $script:deleted)){ Write-Error 'synthetic query denied';return }
 if($script:mode -eq 'absent' -or ($script:mode -eq 'normal' -and $script:deleted)){ throw [System.Management.Automation.ItemNotFoundException]::new('synthetic missing') }
 if($script:mode -eq 'directory'){ return [System.IO.DirectoryInfo]::new($LiteralPath) }
 return [System.IO.FileInfo]::new($LiteralPath)
}
function Remove-Item {
 [CmdletBinding()] param([string]$LiteralPath,[switch]$Force)
 if($script:mode -eq 'remove_error'){ Write-Error 'synthetic delete denied';return }
 $script:deleted=$true
}
function Test-Path { [CmdletBinding()]param([string]$LiteralPath);Write-Error 'synthetic path access failure';return $false }
Check (-not(Remove-DrainSignal)) 'query failure never proves removal'
$script:mode='remove_error';Check (-not(Remove-DrainSignal)) 'remove failure remains unresolved'
$script:mode='post_error';$script:deleted=$false;Check (-not(Remove-DrainSignal)) 'unreadable after removal remains unresolved'
$script:mode='absent';Check (Remove-DrainSignal) 'positively absent path cleared'
$script:mode='normal';$script:deleted=$false;Check (Remove-DrainSignal) 'successful removal verified by absence'
$script:mode='directory';$script:deleted=$false;Check (-not(Remove-DrainSignal) -and -not $script:deleted) 'directory never removed'
# A fake native identity class provides deterministic status codes, not OS calls.
Add-Type -TypeDefinition @"
public static class HarnessNativeStop {
 public static int Status = -1;
 public static long Birth = 100;
 public static string Image = "fixture.exe";
 public static int InspectIdentity(int pid, ref long birth, ref string image) { birth=Birth; image=Image; return Status; }
}
"@
$script:native=$true;$script:osIdentity=$null
function Initialize-HarnessNative { return $script:native }
function Get-ProcessIdentity { return $script:osIdentity }
function Test-BirthTicksMatch($a,$b){return $a -eq $b}
$legacy=[pscustomobject]@{target_pid=42}
$cache=[pscustomobject]@{pid=42;birth_ticks=100;image_path='fixture.exe'}
Check ((Get-DrainHoldTargetState $legacy) -eq 'uncertain') 'legacy denied query uncertain'
[HarnessNativeStop]::Status=0
Check ((Get-DrainHoldTargetState $legacy) -eq 'gone') 'legacy positively gone resolved'
[HarnessNativeStop]::Status=1
Check ((Get-DrainHoldTargetState $legacy) -eq 'uncertain') 'legacy live identity not resolved'
Check ((Get-CachedProcessIdentityState 42 $cache) -eq 'match') 'exact identity matches'
[HarnessNativeStop]::Birth=200
Check ((Get-CachedProcessIdentityState 42 $cache) -eq 'mismatch') 'positive different birth is mismatch'
[HarnessNativeStop]::Status=-1
Check ((Get-CachedProcessIdentityState 42 $cache) -eq 'query_failed') 'native denial remains unknown'
Check ((Get-CachedProcessIdentityState 42 ([pscustomobject]@{pid=42;birth_ticks='bad';image_path='fixture.exe'})) -eq 'query_failed') 'bad cache remains unknown'
$script:native=$false
Check ((Get-DrainHoldTargetState $legacy) -eq 'uncertain') 'legacy fallback null remains unknown'
Check ((Get-CachedProcessIdentityState 42 $cache) -eq 'query_failed') 'fallback null remains unknown'
$script:native=$true
[HarnessNativeStop]::Status=1
[HarnessNativeStop]::Birth=222
$coherent=[pscustomobject]@{target_pid=42;target_birth_ticks=111;target_image_path='fixture.exe';generation='42-111'}
Check ((Get-DrainHoldTargetState $coherent) -eq 'mismatch') 'coherent old generation proves mismatch'
$coherent.target_birth_ticks=222L;$coherent.generation='42-222'
Check ((Get-DrainHoldTargetState $coherent) -eq 'match') 'coherent current generation retains'
$coherent.target_birth_ticks=111L
Check ((Get-DrainHoldTargetState $coherent) -eq 'uncertain') 'contradictory generation never proves mismatch'
$coherent.generation='bad'
Check ((Get-DrainHoldTargetState $coherent) -eq 'uncertain') 'malformed generation never proves mismatch'
$coherent.generation='42-111';$coherent.target_birth_ticks=111.5
Check ((Get-DrainHoldTargetState $coherent) -eq 'uncertain') 'fractional birth never proves mismatch'

"""

@unittest.skipUnless(os.name == "nt" and PS, "platform: Native PowerShell required")
class DefensiveUncertaintyTests(unittest.TestCase):
    def test_removal_and_identity_uncertainty(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "probe.ps1"
            probe.write_text(PROBE, encoding="utf-8")
            run = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-File", str(probe), "-Source", str(ROOT/"scripts/windows_harness_service.ps1"), "-Scratch", folder], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout+run.stderr)
            self.assertEqual(run.stdout.count("PASS "), 20, run.stdout+run.stderr)
