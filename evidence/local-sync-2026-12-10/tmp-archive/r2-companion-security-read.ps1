# R2 COMPANION SCRIPT - READ-ONLY Security event log companion
# Prepared per gate ruling #995 c.7460292163 (Lucas Gate proceed 0.90/0.18; Jev proceed 0.92/0.12 - PASS).
# Read-only: NO elevation, NO process act, NO task change, NO deletion.
# Companion to elevated-collect.ps1 (staged separately by the gate).
# Authorizing ruling: #995 c.7460292163. Owner: gate seat. Date: 2026-12-06.

$ErrorActionPreference = 'Continue'
$ts = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
Write-Host "=== R2 COMPANION SECURITY LOG READ (read-only) ==="
Write-Host "Timestamp: $ts"
Write-Host "Host: $env:COMPUTERNAME  User: $env:USERNAME"
Write-Host ""

# 1. wevtutil gli Security - log metadata (record count, oldest record, etc.)
Write-Host "=== 1. wevtutil gli Security (log info) ==="
try {
    $gli = wevtutil gli Security 2>&1
    $gli | ForEach-Object { Write-Host $_ }
} catch {
    Write-Host "ERROR: wevtutil gli Security failed: $($_.Exception.Message)"
}
Write-Host ""

# 2. Record count and oldest record via Get-WinEvent
Write-Host "=== 2. Security log record count + oldest record ==="
try {
    $count = (Get-WinEvent -LogName Security -ErrorAction Stop | Measure-Object).Count
    Write-Host "Total Security records: $count"
    $oldest = Get-WinEvent -LogName Security -Oldest -MaxEvents 1 -ErrorAction Stop
    Write-Host "Oldest record: Id=$($oldest.Id) TimeCreated=$($oldest.TimeCreated) Provider=$($oldest.ProviderName)"
    $newest = Get-WinEvent -LogName Security -MaxEvents 1 -ErrorAction Stop
    Write-Host "Newest record: Id=$($newest.Id) TimeCreated=$($newest.TimeCreated) Provider=$($newest.ProviderName)"
} catch {
    Write-Host "ERROR: Get-WinEvent Security failed: $($_.Exception.Message)"
    Write-Host "Note: non-elevated read of Security log may be restricted. Elevated read required for full content."
}
Write-Host ""

# 3. Event ID 4688 - process creation (incl. -EncodedCommand spawns)
Write-Host "=== 3. Event ID 4688 - process creation (all, with command lines) ==="
try {
    $ev4688 = Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4688} -ErrorAction Stop
    Write-Host "Total 4688 events: $($ev4688.Count)"
    $encoded = $ev4688 | Where-Object { $_.Message -match '-EncodedCommand|-enc\s' }
    Write-Host "4688 events with -EncodedCommand/-enc: $($encoded.Count)"
    if ($encoded.Count -gt 0) {
        Write-Host "--- Encoded-command process creations ---"
        foreach ($e in $encoded) {
            Write-Host "Time=$($e.TimeCreated) Id=$($e.Id)"
            $xml = [xml]$e.ToXml()
            $data = $xml.Event.EventData.Data
            foreach ($d in $data) {
                if ($d.Name -in @('NewProcessName','CommandLine','SubjectUserName','SubjectDomainName','ParentProcessName','TokenElevationType')) {
                    Write-Host "  $($d.Name) = $($d.'#text')"
                }
            }
            Write-Host ""
        }
    }
    Write-Host "--- All 4688 summary (process + parent) ---"
    foreach ($e in $ev4688) {
        $xml = [xml]$e.ToXml()
        $data = $xml.Event.EventData.Data
        $proc = ($data | Where-Object { $_.Name -eq 'NewProcessName' }).'#text'
        $cmd  = ($data | Where-Object { $_.Name -eq 'CommandLine' }).'#text'
        $parent = ($data | Where-Object { $_.Name -eq 'ParentProcessName' }).'#text'
        $user = ($data | Where-Object { $_.Name -eq 'SubjectUserName' }).'#text'
        Write-Host "$($e.TimeCreated) | user=$user | proc=$proc | parent=$parent | cmd=$cmd"
    }
} catch {
    Write-Host "ERROR: Get-WinEvent 4688 failed: $($_.Exception.Message)"
}
Write-Host ""

# 4. Event ID 4624 - logon events (consent/UAC context)
Write-Host "=== 4. Event ID 4624 - logon events ==="
try {
    $ev4624 = Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4624} -ErrorAction Stop
    Write-Host "Total 4624 events: $($ev4624.Count)"
    foreach ($e in $ev4624) {
        $xml = [xml]$e.ToXml()
        $data = $xml.Event.EventData.Data
        $logonType = ($data | Where-Object { $_.Name -eq 'LogonType' }).'#text'
        $user = ($data | Where-Object { $_.Name -eq 'TargetUserName' }).'#text'
        $domain = ($data | Where-Object { $_.Name -eq 'TargetDomainName' }).'#text'
        $srcIp = ($data | Where-Object { $_.Name -eq 'IpAddress' }).'#text'
        Write-Host "$($e.TimeCreated) | user=$domain\$user | logonType=$logonType | srcIp=$srcIp"
    }
} catch {
    Write-Host "ERROR: Get-WinEvent 4624 failed: $($_.Exception.Message)"
}
Write-Host ""

# 5. Event ID 4648 - explicit credential logon (consent elevation context)
Write-Host "=== 5. Event ID 4648 - explicit credential logon ==="
try {
    $ev4648 = Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4648} -ErrorAction Stop
    Write-Host "Total 4648 events: $($ev4648.Count)"
    foreach ($e in $ev4648) {
        $xml = [xml]$e.ToXml()
        $data = $xml.Event.EventData.Data
        $user = ($data | Where-Object { $_.Name -eq 'TargetUserName' }).'#text'
        $domain = ($data | Where-Object { $_.Name -eq 'TargetDomainName' }).'#text'
        $srcUser = ($data | Where-Object { $_.Name -eq 'SubjectUserName' }).'#text'
        $proc = ($data | Where-Object { $_.Name -eq 'ProcessName' }).'#text'
        Write-Host "$($e.TimeCreated) | subject=$srcUser | target=$domain\$user | process=$proc"
    }
} catch {
    Write-Host "ERROR: Get-WinEvent 4648 failed: $($_.Exception.Message)"
}
Write-Host ""

# 6. wevtutil qe Security - raw query (alternative read path)
Write-Host "=== 6. wevtutil qe Security (raw, count + oldest) ==="
try {
    $qe = wevtutil qe Security /f:text /c:5 2>&1
    $qe | ForEach-Object { Write-Host $_ }
    Write-Host "(showing first 5 records only; full export requires elevated wevtutil /elevated-collect.ps1)"
} catch {
    Write-Host "ERROR: wevtutil qe Security failed: $($_.Exception.Message)"
}
Write-Host ""

# 7. UAC consent.exe process creations (4688 filtered)
Write-Host "=== 7. UAC consent.exe process creations (4688 filtered) ==="
try {
    $consent = $ev4688 | Where-Object { $_.Message -match 'consent\.exe' }
    Write-Host "consent.exe 4688 events: $($consent.Count)"
    foreach ($e in $consent) {
        $xml = [xml]$e.ToXml()
        $data = $xml.Event.EventData.Data
        $proc = ($data | Where-Object { $_.Name -eq 'NewProcessName' }).'#text'
        $cmd  = ($data | Where-Object { $_.Name -eq 'CommandLine' }).'#text'
        $parent = ($data | Where-Object { $_.Name -eq 'ParentProcessName' }).'#text'
        $user = ($data | Where-Object { $_.Name -eq 'SubjectUserName' }).'#text'
        $elev = ($data | Where-Object { $_.Name -eq 'TokenElevationType' }).'#text'
        Write-Host "$($e.TimeCreated) | user=$user | proc=$proc | parent=$parent | elevType=$elev | cmd=$cmd"
    }
} catch {
    Write-Host "ERROR: consent.exe filter failed: $($_.Exception.Message)"
}
Write-Host ""

Write-Host "=== END R2 COMPANION (read-only, no elevation performed) ==="
Write-Host "Items requiring elevation (NOT performed here):"
Write-Host "  - Full Security log read (Get-WinEvent may be restricted for non-admin)"
Write-Host "  - wevtutil export-log (full .evtx export)"
Write-Host "  - Scheduled task history (Microsoft-Windows-TaskScheduler/Operational)"
Write-Host "These are staged in elevated-collect.ps1 (gate-presented) per #995 c.7460292163."
