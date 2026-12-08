param(
    [int]$Minutes = 90,
    [int]$IntervalSeconds = 5,
    [string]$Out = "C:\Users\SCM\Documents\GitHub\process-watch-work\battery9-cp-sampler.jsonl",
    [string]$Stop = "C:\Users\SCM\Documents\GitHub\process-watch-work\battery9-cp-sampler.stop"
)
# Battery #9 control-plane sampler (v5 protocol-conformant).
#
# Each iteration MEASURES the live pinned control-plane pair:
#   * control.json head_sha and driver enabled state
#   * runtime\<head[:12]>\.runtime-pin.json head_sha, compared to control.json
#   * gui-control.json origin / identity pid / identity process_identity
#   * whether that GUI pid is actually alive, and its real start time
#   * whether the handoff port is actually in the live TCP listener table
# Every record carries those measurements plus this iteration's own work time.
# Per-iteration work is .NET file/process/socket reads only (no WMI), so it stays
# well under one second and the sample spacing tracks -IntervalSeconds.
#
# Record format matches the armer's reader: armed / sample (i, ts) / stopped.
$ErrorActionPreference = 'Continue'
$controlFile = 'C:\Users\SCM\.harness\driver-watch\control.json'
$guiFile = 'C:\Users\SCM\.config\harness\gui-control.json'

function Get-Iso { (Get-Date).ToUniversalTime().ToString('o') }

function Read-Json([string]$path) {
    try {
        $raw = Get-Content -LiteralPath $path -Raw -ErrorAction Stop
        if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
        return $raw | ConvertFrom-Json
    } catch { return $null }
}

function Write-Line([hashtable]$row) {
    ($row | ConvertTo-Json -Compress -Depth 6) | Out-File -LiteralPath $Out -Encoding utf8 -Append
}

$selfPath = $PSCommandPath
$selfHash = $null
try { $selfHash = (Get-FileHash -LiteralPath $selfPath -Algorithm SHA256).Hash.ToLowerInvariant() } catch { }

$deadline = (Get-Date).AddMinutes($Minutes)
$ctl0 = Read-Json $controlFile
$head0 = if ($ctl0) { [string]$ctl0.head_sha } else { $null }

Write-Line @{
    type = 'armed'; ts = Get-Iso; pid = $PID; interval_s = $IntervalSeconds; minutes = $Minutes
    sampler_artifact = $selfPath; sampler_sha256 = $selfHash
    control_file = $controlFile; control_head_sha = $head0
}

$i = 0
while ((Get-Date) -lt $deadline) {
    if (Test-Path -LiteralPath $Stop) { break }
    $iterStart = Get-Date
    $i++

    $ctl = Read-Json $controlFile
    $head = if ($ctl) { [string]$ctl.head_sha } else { $null }
    $enabled = if ($ctl) { [bool]$ctl.enabled } else { $null }

    $pinPath = $null; $pinSha = $null
    if ($head -and $head.Length -ge 12) {
        $pinPath = "C:\Users\SCM\.harness\driver-watch\runtime\$($head.Substring(0,12))\.runtime-pin.json"
        $pin = Read-Json $pinPath
        if ($pin) {
            if ($pin.PSObject.Properties.Name -contains 'head_sha') { $pinSha = [string]$pin.head_sha }
            elseif ($pin.PSObject.Properties.Name -contains 'sha') { $pinSha = [string]$pin.sha }
            elseif ($pin.PSObject.Properties.Name -contains 'pin') { $pinSha = [string]$pin.pin }
        }
    }

    $gui = Read-Json $guiFile
    $origin = $null; $guiPid = $null; $guiToken = $null; $port = $null
    if ($gui) {
        $origin = [string]$gui.origin
        if ($gui.identity) {
            $guiPid = $gui.identity.pid
            $guiToken = [string]$gui.identity.process_identity
        }
        if ($origin -match ':(\d+)') { $port = [int]$matches[1] }
    }

    $guiAlive = $false; $guiStart = $null; $guiTokenNow = $null
    if ($guiPid) {
        try {
            $proc = [System.Diagnostics.Process]::GetProcessById([int]$guiPid)
            if (-not $proc.HasExited) {
                $guiAlive = $true
                try { $guiStart = $proc.StartTime.ToUniversalTime().ToString('o') } catch { }
            }
        } catch { $guiAlive = $false }
    }

    $listening = $false
    if ($port) {
        try {
            $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
            foreach ($ep in $listeners) { if ($ep.Port -eq $port) { $listening = $true; break } }
        } catch { }
    }

    $workMs = [int](((Get-Date) - $iterStart).TotalMilliseconds)
    Write-Line @{
        type = 'sample'; i = $i; ts = Get-Iso
        control_head = $head; driver_enabled = $enabled
        runtime_pin_path = $pinPath; runtime_pin = $pinSha
        pair_equal = ($head -and $pinSha -and ($head -eq $pinSha))
        gui_origin = $origin; gui_pid = $guiPid; gui_alive = $guiAlive
        gui_start = $guiStart; gui_port = $port; port_listening = $listening
        work_ms = $workMs
    }

    $spent = [int](((Get-Date) - $iterStart).TotalMilliseconds)
    $wait = ($IntervalSeconds * 1000) - $spent
    if ($wait -gt 0) { Start-Sleep -Milliseconds $wait }
}

$final = @{ type = 'stopped'; ts = Get-Iso; samples = $i }
Write-Line $final
