param([string]$Source)
$ErrorActionPreference='Stop'
$tokens=$null;$errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile($Source,[ref]$tokens,[ref]$errors)
if($errors.Count){throw ($errors|Out-String)}
$names=@('Get-ControlOwnership','Start-ControlEndpoint','Ensure-ControlEndpoint','Stop-ControlEndpoint')
foreach($name in $names){
 $fn=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
 if(-not $fn){throw "missing $name"}
 . ([scriptblock]::Create($fn.Extent.Text))
}
$script:checks=0
function Assert($condition,[string]$label){if(-not $condition){throw "FAIL $label"};$script:checks++;Write-Output "PASS $label"}
function Id([int]$p,[long]$birth){[pscustomobject]@{pid=$p;birth_ticks=$birth;image_path='synthetic.exe'}}
$ControlPort=9999;$script:controlProc=$null;$script:lastControlStartAttempt=[DateTime]::MinValue
$script:logs=@();$script:signals=@();$script:tcp=$true;$script:listener=0;$script:identities=@{};$script:parent=@{}
function Write-ServiceLog($msg){$script:logs+= $msg}
function Get-ControlListenerPid {return $script:listener}
function Get-ProcessIdentity([int]$ProcessId){return $script:identities[$ProcessId]}
function Get-CachedProcessIdentityState([int]$ProcessId,$cached){
 if(-not $script:identities.ContainsKey($ProcessId)){return 'gone'}
 if($script:identities[$ProcessId].birth_ticks -eq $cached.birth_ticks -and $cached.pid -eq $ProcessId){return 'match'}
 return 'mismatch'
}
function Test-CachedProcessIdentity([int]$ProcessId,$cached){return ((Get-CachedProcessIdentityState $ProcessId $cached)-eq 'match')}
function Test-ProcessDescendsFrom([int]$ProcessId,[int]$AncestorPid,$AncestorIdentity){return ($script:parent[$ProcessId] -eq $AncestorPid)}
function Test-TcpPort {param([int]$TargetPort,[int]$TimeoutMs);return $script:tcp}
function Stop-OwnedProcessSafe([int]$ProcessId,$identity){$script:signals+= $ProcessId;$script:identities.Remove($ProcessId);if($script:listener -eq $ProcessId){$script:listener=0};return 'stopped'}
$script:controlLaunchIdentity=Id 10 100;$script:identities[10]=Id 10 100;$script:identities[11]=Id 11 110;$script:parent[11]=10;$script:listener=11;$script:controlListenIdentity=$null
$o=Get-ControlOwnership;Assert ($o.State -eq 'owned' -and $o.Pid -eq 11) 'owned descendant proven and cached'
$script:identities.Remove(10)
Assert ((Get-ControlOwnership).State -eq 'owned') 'surviving owned listener survives launcher exit'
Assert (Ensure-ControlEndpoint) 'ensure reuses surviving listener no new launch'
$script:tcp=$false
Assert (-not (Ensure-ControlEndpoint)) 'existing owned unreachable does not start duplicate'
$script:tcp=$true
Assert (Start-ControlEndpoint) 'start reuses exact existing listener'
Stop-ControlEndpoint
Assert ($script:signals.Count -eq 1 -and $script:signals[0] -eq 11 -and $script:listener -eq 0) 'owned child stopped independently when launcher gone'
$script:controlLaunchIdentity=$null;$script:controlListenIdentity=$null;$script:listener=20;$script:identities[20]=Id 20 200
Assert ((Get-ControlOwnership).State -eq 'foreign') 'foreign listener detected'
Assert (-not (Start-ControlEndpoint)) 'foreign bound port refuses before any process launch'
Stop-ControlEndpoint
Assert ($script:signals.Count -eq 1 -and $script:listener -eq 20) 'foreign listener never signaled'
$script:listener=-1
Assert ((Get-ControlOwnership).State -eq 'unknown') 'failed listener query unknown'
Assert (-not (Start-ControlEndpoint)) 'failed query refuses launch'
$script:listener=21;$script:identities[21]=Id 21 220;$script:controlListenIdentity=Id 21 210
Assert ((Get-ControlOwnership).State -eq 'foreign') 'PID reused with different birth refuses'
Stop-ControlEndpoint
Assert ($script:signals.Count -eq 1 -and $script:listener -eq 21) 'reused PID never signaled'
$script:listener=0;$script:controlLaunchIdentity=Id 30 300;$script:identities[30]=Id 30 300
Assert (-not (Start-ControlEndpoint)) 'existing alive launch without listener prevents duplicate'
Assert ($script:signals.Count -eq 1) 'no extra signal in missing-listener path'
$script:controlLaunchIdentity=$null
$script:controlProc=[pscustomobject]@{HasExited=$false}
Assert (-not (Start-ControlEndpoint)) 'live launch with unresolved identity prevents duplicate'
$script:controlProc=$null
# Compile only the native type and query an OS-selected disposable loopback
# listener owned by this test PowerShell process. No production ports.
foreach($name in @('Initialize-HarnessNative','Get-ControlListenerPid')){
 $fn=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
 . ([scriptblock]::Create($fn.Extent.Text))
}
Assert (Initialize-HarnessNative) 'native source compiles'
$testListener=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
try {
 $testListener.Start()
 $ControlPort=([Net.IPEndPoint]$testListener.LocalEndpoint).Port
 Assert ($ControlPort -notin @(5000,8770,8765,8766)) 'ephemeral test port distinct'
 $err=0
 $native=[HarnessNativeStop]::LoopbackListenerPid($ControlPort,[ref]$err)
 Assert ($err -eq 0 -and $native -eq $PID) 'actual native query returns exact test-process listener PID'
 Assert ((Get-ControlListenerPid) -eq $PID) 'actual wrapper returns exact test-process listener PID'
} finally { $testListener.Stop() }
Assert ((Get-ControlListenerPid) -eq 0) 'actual native query confirms absent after test-only close'
Write-Output "PASS $script:checks / $script:checks synthetic ownership assertions"
