param(
    [string]$ConfigDir = '',
    [string]$SupervisorDir = '',
    [string]$Repo = '',
    [int]$Port = 8765,
    [int]$ProbeTimeoutMs = 1500,
    [string]$OpenUrl = '',
    [string]$OpenScript = '',
    [string]$StartScript = '',
    [string]$StopScript = '',
    [string]$ServerExe = '',
    [string]$ServerArgumentsTemplate = 'serve --host 127.0.0.1 --port {port} --log-file "{log}"',
    [string]$ControlExe = '',
    [string]$ControlRepo = '',
    [int]$ControlPort = 0,
    [int]$MemoryBoundMb = 0,
    [int]$CycleSeconds = 30,
    [int]$RunForSeconds = 0,
    [switch]$SnapshotJson,
    [switch]$OpenTargetPath,
    [switch]$StopAction
)

$ErrorActionPreference = 'Continue'

# Harness Windows service: the one product that supervises the local GUI server
# and owns the status tray in the same process. One scheduled task starts this
# script; the tray is its control surface, not a second service.
if (-not $ConfigDir) { $ConfigDir = Join-Path $env:USERPROFILE '.config\harness' }
if (-not $SupervisorDir) { $SupervisorDir = Join-Path $env:USERPROFILE '.harness\supervisor' }
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
if (-not $OpenUrl) { $OpenUrl = Join-Path $ConfigDir 'gui-open.url' }
if (-not $StartScript) { $StartScript = Join-Path $SupervisorDir 'start-supervisor.ps1' }
if (-not $StopScript) { $StopScript = Join-Path $SupervisorDir 'stop-supervisor.ps1' }
if (-not $ServerExe) { $ServerExe = Join-Path $Repo '.venv\Scripts\harness.exe' }
if (-not $ControlRepo) { $ControlRepo = $Repo }
if ($ControlPort -le 0) { $ControlPort = $Port + 1 }

$State = Join-Path $SupervisorDir 'state.json'
$ServiceLog = Join-Path $SupervisorDir 'supervisor.log'
$TrayLog = Join-Path $SupervisorDir 'tray.log'
$ServeLog = Join-Path (Split-Path -Parent $SupervisorDir) 'logs\serve-8765.log'
$Probe = Join-Path $SupervisorDir 'mcp-probe.py'
$PyExe = Join-Path $Repo '.venv\Scripts\python.exe'
$HarnessExe = Join-Path $Repo '.venv\Scripts\harness.exe'
$StateMaxAgeSeconds = 120
$TaskName = 'Harness-Gui-Supervisor'
$McpProbeSeconds = 300

New-Item -ItemType Directory -Force -Path $SupervisorDir | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ServeLog) | Out-Null
$env:PYTHONPATH = $Repo
$env:HARNESS_UI_PORT = "$Port"
# The managed server and the control daemon must resolve the same supervisor
# folder this script was given (#1192 P2), not the operator default.
$env:HARNESS_SUPERVISOR_DIR = $SupervisorDir

function Write-ServiceLog([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $msg)
    try {
        if ((Test-Path -LiteralPath $ServiceLog) -and ((Get-Item -LiteralPath $ServiceLog).Length -gt 5MB)) {
            Move-Item -Force -LiteralPath $ServiceLog -Destination ($ServiceLog + '.1')
        }
        Add-Content -LiteralPath $ServiceLog -Value $line -Encoding utf8
    } catch { }
}

function Write-TrayLog([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $msg)
    try {
        if ((Test-Path -LiteralPath $TrayLog) -and ((Get-Item -LiteralPath $TrayLog).Length -gt 1MB)) {
            Move-Item -Force -LiteralPath $TrayLog -Destination ($TrayLog + '.1')
        }
        Add-Content -LiteralPath $TrayLog -Value $line -Encoding utf8
    } catch { }
}

function Get-FreeMb {
    $os = Get-CimInstance Win32_OperatingSystem
    return [pscustomobject]@{
        Free  = [int][math]::Round($os.FreePhysicalMemory / 1024)
        Total = [int][math]::Round($os.TotalVisibleMemorySize / 1024)
    }
}

function Get-BoundMb {
    # Bound: 35 percent of live free physical memory, never below 512 MB and never
    # above a quarter of total RAM. Recomputed every cycle. -MemoryBoundMb is a
    # deterministic test override; production leaves it at 0.
    $m = Get-FreeMb
    if ($MemoryBoundMb -gt 0) {
        return [pscustomobject]@{ Bound = $MemoryBoundMb; Free = $m.Free; Total = $m.Total }
    }
    $bound = [int][math]::Round($m.Free * 0.35)
    if ($bound -lt 512) { $bound = 512 }
    $ceiling = [int][math]::Round($m.Total * 0.25)
    if ($bound -gt $ceiling) { $bound = $ceiling }
    return [pscustomobject]@{ Bound = $bound; Free = $m.Free; Total = $m.Total }
}

function Get-ActiveRunCount {
    # #1199: the web server publishes active_runs.json while UI runs are in
    # flight. A fresh non-zero count means a memory-bound restart must drain
    # the run instead of killing it mid-flight. A stale or unreadable file
    # reads as zero so a dead server never blocks recovery.
    try {
        $path = Join-Path $SupervisorDir 'active_runs.json'
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return 0 }
        $age = ((Get-Date).ToUniversalTime() - (Get-Item -LiteralPath $path).LastWriteTimeUtc).TotalSeconds
        if ($age -gt 30) { return 0 }
        $data = Get-Content -LiteralPath $path -Raw -ErrorAction Stop | ConvertFrom-Json
        if (-not $data) { return 0 }
        return [int]$data.count
    } catch {
        return 0
    }
}

function Test-TcpPort {
    param([int]$TargetPort, [int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    $client = $null
    try {
        $client = New-Object Net.Sockets.TcpClient
        $task = $client.ConnectAsync('127.0.0.1', $TargetPort)
        if (-not $task.Wait($TimeoutMs)) { return $false }
        return [bool]$client.Connected
    } catch {
        return $false
    } finally {
        if ($client) {
            try { $client.Close() } catch { }
        }
    }
}

function Test-GuiPort {
    param([int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    return (Test-TcpPort -TargetPort $Port -TimeoutMs $TimeoutMs)
}

function Get-GuiPid {
    $conn = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return 0
}

function Test-GuiAlive {
    # #1200: one 400 ms TCP miss is not proof the GUI is down. Confirm with
    # the listener PID and a second probe so a transient miss never reports
    # running=False while 8765 is up or launches a duplicate server.
    if (Test-GuiPort -TimeoutMs 400) { return $true }
    if ((Get-GuiPid) -gt 0) { return $true }
    if (Test-GuiPort -TimeoutMs 800) { return $true }
    return $false
}

function Get-ServedCommit {
    # The live server names the commit it loaded in the X-Harness-Commit header.
    # Read over a raw loopback socket: Invoke-WebRequest depends on the session's
    # proxy settings and returns nothing inside a hidden task session.
    try {
        $c = New-Object Net.Sockets.TcpClient
        $c.ReceiveTimeout = 1000
        $c.SendTimeout = 1000
        if (-not $c.ConnectAsync('127.0.0.1', $Port).Wait(1000)) { $c.Close(); return '' }
        $s = $c.GetStream()
        $s.ReadTimeout = 1000
        $s.WriteTimeout = 1000
        $req = [Text.Encoding]::ASCII.GetBytes("GET / HTTP/1.1`r`nHost: 127.0.0.1`r`nConnection: close`r`n`r`n")
        $s.Write($req, 0, $req.Length)
        $s.Flush()
        $buf = New-Object byte[] 4096
        $read = $s.Read($buf, 0, $buf.Length)
        $c.Close()
        $text = [Text.Encoding]::ASCII.GetString($buf, 0, [math]::Max($read, 0))
        foreach ($line in ($text -split "`r`n")) {
            if ($line -match '^X-Harness-Commit:\s*(\S+)') { return $Matches[1].Trim() }
        }
    } catch { return '' }
    return ''
}

function Read-State {
    # Supervisor writes state.json every few seconds. Retry a partial read
    # instead of flipping the MCP dot red on a transient parse.
    for ($i = 0; $i -lt 3; $i++) {
        try {
            if (Test-Path -LiteralPath $State) {
                $raw = Get-Content -LiteralPath $State -Raw -ErrorAction Stop
                if ($raw) { return ($raw | ConvertFrom-Json) }
            }
        } catch { }
        Start-Sleep -Milliseconds 40
    }
    return $null
}

function Test-GuiServesPage {
    # A live TCP listener is not proof the user has a working page. Read the
    # HTTP status over a raw loopback socket (proxy-free) and require 200.
    param([int]$TimeoutMs = 1500)
    $c = $null
    try {
        $c = New-Object Net.Sockets.TcpClient
        if (-not $c.ConnectAsync('127.0.0.1', $Port).Wait($TimeoutMs)) { return $false }
        $s = $c.GetStream()
        $s.ReadTimeout = $TimeoutMs
        $s.WriteTimeout = $TimeoutMs
        $req = [Text.Encoding]::ASCII.GetBytes("GET / HTTP/1.1`r`nHost: 127.0.0.1`r`nConnection: close`r`n`r`n")
        $s.Write($req, 0, $req.Length)
        $s.Flush()
        $buf = New-Object byte[] 4096
        $read = $s.Read($buf, 0, $buf.Length)
        if ($read -le 0) { return $false }
        $text = [Text.Encoding]::ASCII.GetString($buf, 0, $read)
        return [bool]($text -match '^HTTP/1\.[01] 200\b')
    } catch {
        return $false
    } finally {
        if ($c) {
            try { $c.Close() } catch { }
        }
    }
}

function Get-OpenTarget {
    # Return the .url shortcut PATH, never its file text (the old implementation
    # passed the INI text to Start-Process, which silently failed).
    if (-not (Test-Path -LiteralPath $OpenUrl -PathType Leaf)) {
        throw "recovery shortcut not found: $OpenUrl"
    }
    $item = Get-Item -LiteralPath $OpenUrl -ErrorAction Stop
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "refusing symlinked recovery shortcut: $OpenUrl"
    }
    $url = $null
    foreach ($line in (Get-Content -LiteralPath $OpenUrl -ErrorAction Stop)) {
        if ($line -match '^\s*URL\s*=\s*(.+?)\s*$') {
            $url = $Matches[1]
            break
        }
    }
    if (-not $url) { throw "recovery shortcut has no URL line: $OpenUrl" }
    if ($url -notmatch '^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(?:/|$)') {
        throw "recovery shortcut URL is not loopback http: $OpenUrl"
    }
    return $OpenUrl
}

function Invoke-HiddenScript([string]$scriptPath, [int]$timeoutMs = 20000, [string]$ExtraArgs = '') {
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $result = [pscustomobject]@{
        ok = $false
        exit_code = -1
        elapsed_ms = 0
        timed_out = $false
        error = ''
    }
    try {
        if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            $result.error = "script not found: $scriptPath"
            return $result
        }
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = 'powershell.exe'
        $psi.Arguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" {1}' -f $scriptPath, $ExtraArgs)
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $psi
        if (-not $process.Start()) {
            $result.error = 'process did not start'
            return $result
        }
        if (-not $process.WaitForExit($timeoutMs)) {
            $result.timed_out = $true
            $result.error = "timed out after ${timeoutMs}ms"
            try { $process.Kill() } catch { }
        } else {
            $result.exit_code = $process.ExitCode
            $result.ok = ($process.ExitCode -eq 0)
        }
    } catch {
        $result.error = $_.Exception.Message
    } finally {
        $watch.Stop()
        $result.elapsed_ms = [int]$watch.ElapsedMilliseconds
    }
    return $result
}

function Invoke-OpenGui {
    # Open Harness GUI: one handler for the tray item and the web control
    # request. It opens the recovery .url shortcut itself, never its INI text.
    param([string]$Reason = 'menu')
    $target = Get-OpenTarget
    if ($OpenScript) {
        $argLine = '"{0}"' -f $target
        $result = Invoke-HiddenScript -scriptPath $OpenScript -timeoutMs 10000 -ExtraArgs $argLine
        if (-not $result.ok) { throw ('open helper failed: ' + $result.error) }
    } else {
        Start-Process -FilePath $target
    }
    Write-TrayLog ('OPEN gui shortcut=' + (Split-Path $target -Leaf) + ' reason=' + $Reason)
}

function Get-Snapshot {
    param([int]$TimeoutMs = 0)
    if ($TimeoutMs -le 0) { $TimeoutMs = $ProbeTimeoutMs }
    $state = Read-State
    $gui = Test-GuiPort -TimeoutMs $TimeoutMs
    $stateFresh = $false
    if ($state -and $state.updated_at) {
        try {
            $stamp = [DateTime]::Parse(
                [string]$state.updated_at,
                [System.Globalization.CultureInfo]::InvariantCulture,
                [System.Globalization.DateTimeStyles]::RoundtripKind
            ).ToUniversalTime()
            $age = ((Get-Date).ToUniversalTime() - $stamp).TotalSeconds
            if ($age -ge -30 -and $age -le $StateMaxAgeSeconds) { $stateFresh = $true }
        } catch { }
    }
    # A stopped (or stale) service must not show last cycle's green MCP dot.
    $mcp = [bool]($gui -and $stateFresh -and $state -and ($state.mcp_ok -eq $true))
    $tools = 0
    if ($mcp -and $null -ne $state.mcp_tools) { $tools = [int]$state.mcp_tools }
    # Parity with the web snapshot (#1195 defects 3 and 6): CLI checks the repo
    # venv exe or the PATH, and Supervisor uses the same state freshness rule.
    $cli = (Test-Path -LiteralPath $HarnessExe -PathType Leaf) -or
        [bool](Get-Command 'harness' -CommandType Application -ErrorAction SilentlyContinue)
    $supervisor = [bool]$stateFresh
    $commit = ''
    if ($gui -and $state -and $state.served_commit) { $commit = [string]$state.served_commit }
    return [pscustomobject]@{
        running = [bool]$gui
        gui = [bool]$gui
        mcp = $mcp
        tools = $tools
        cli = [bool]$cli
        supervisor = $supervisor
        commit = $commit
        state_fresh = $stateFresh
    }
}

if ($SnapshotJson) {
    (Get-Snapshot | ConvertTo-Json -Compress)
    exit 0
}

if ($OpenTargetPath) {
    try {
        $target = Get-OpenTarget
        Write-Output $target
        exit 0
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}

if ($StopAction) {
    $result = Invoke-HiddenScript -scriptPath $StopScript -timeoutMs 20000
    ($result | ConvertTo-Json -Compress)
    if ($result.ok) { exit 0 } else { exit 1 }
}

# --- Unified supervisor and tray runtime ---------------------------------

$created = $false
$mutex = New-Object System.Threading.Mutex($true, ('Local\HarnessGuiSupervisor_{0}' -f $Port), [ref]$created)
if (-not $created) { exit 0 }

$script:desiredRunning = $true
$script:serverProcess = $null
$script:pendingStartAt = $null
$script:pendingStartReason = ''
$script:launchPid = 0
$script:lastAutoStartAttempt = [DateTime]::MinValue
$script:cycle = 0
$script:lastSupervisorCycle = [DateTime]::MinValue
$script:lastStateSave = [DateTime]::MinValue
$script:starts = 0
$script:boundBreaches = 0
$script:lastCommit = ''
$script:codeFirstSeen = ''
$script:codeChangedAt = ''
$script:mcpOk = $null
$script:mcpTools = $null
$script:mcpAt = ''
$script:lastMcpProbeAt = [DateTime]::MinValue
$script:boundDrainSince = [DateTime]::MinValue
$script:boundDrainMaxSeconds = 120
$script:overruns = 0
$script:lastOverrunAt = ''
$script:lastOverrunWsMb = 0
$script:lastOverrunBoundMb = 0
$script:lastBoundAction = ''
$script:mcpProc = $null
$script:mcpProcStartedAt = $null

if (Test-Path -LiteralPath $State) {
    try {
        $prev = Get-Content -LiteralPath $State -Raw | ConvertFrom-Json
        if ($prev.starts_total) { $script:starts = [int]$prev.starts_total }
        if ($prev.bound_breaches_total) { $script:boundBreaches = [int]$prev.bound_breaches_total }
        if ($prev.overruns_total) { $script:overruns = [int]$prev.overruns_total }
        if ($prev.last_overrun_at) { $script:lastOverrunAt = [string]$prev.last_overrun_at }
        if ($prev.last_overrun_ws_mb) { $script:lastOverrunWsMb = [int]$prev.last_overrun_ws_mb }
        if ($prev.last_overrun_bound_mb) { $script:lastOverrunBoundMb = [int]$prev.last_overrun_bound_mb }
        if ($prev.last_bound_action) { $script:lastBoundAction = [string]$prev.last_bound_action }
        if ($prev.served_commit) { $script:lastCommit = [string]$prev.served_commit }
        if ($prev.code_first_seen) { $script:codeFirstSeen = [string]$prev.code_first_seen }
        if ($prev.code_changed_at) { $script:codeChangedAt = [string]$prev.code_changed_at }
    } catch { }
}

# Web GUI control channel (#1192): the local server writes control.json with
# action start|stop|restart; the supervisor consumes each seq once and runs the
# same handlers the tray menu runs. Seed the seq from the existing file so a
# request from a previous supervisor lifetime is never replayed on startup.
$ControlFile = Join-Path $SupervisorDir 'control.json'
$script:lastControlSeq = 0
$script:controlBusy = $false
$script:controlProc = $null
$script:controlEndpointUp = $false
$script:lastControlStartAttempt = [DateTime]::MinValue
$script:exitRequested = $false
$script:exitReason = ''
$script:tray = $null
if (Test-Path -LiteralPath $ControlFile) {
    try {
        $existingCtl = Get-Content -LiteralPath $ControlFile -Raw -ErrorAction Stop | ConvertFrom-Json
        if ($existingCtl -and $existingCtl.seq) { $script:lastControlSeq = [int]$existingCtl.seq }
    } catch { }
}

function Save-UnifiedState {
    $portUp = Test-GuiAlive
    $pidNow = 0
    if ($portUp) { $pidNow = Get-GuiPid }
    $wsNow = 0
    if ($pidNow -gt 0) {
        try { $wsNow = [int][math]::Round((Get-Process -Id $pidNow -ErrorAction Stop).WorkingSet64 / 1MB) } catch { }
    }
    $b = Get-BoundMb
    $mcpOut = $false
    $toolsOut = 0
    if ($portUp -and ($script:mcpOk -eq $true)) {
        $mcpOut = $true
        if ($null -ne $script:mcpTools) { $toolsOut = [int]$script:mcpTools }
    }
    $controlPortOut = $null
    $controlUp = $false
    if ($script:controlEndpointUp -and $script:controlProc) {
        try { $controlUp = (-not $script:controlProc.HasExited) } catch { $controlUp = $false }
    }
    if ($controlUp -and (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200)) {
        $controlPortOut = $ControlPort
    } else {
        $script:controlEndpointUp = $false
    }
    $obj = [pscustomobject]@{
        supervisor_pid = $PID
        service_pid = $PID
        unified = $true
        desired_running = [bool]$script:desiredRunning
        updated_at = (Get-Date).ToUniversalTime().ToString('o')
        cycle = $script:cycle
        gui_pid = $pidNow
        gui_ws_mb = $wsNow
        bound_mb = $b.Bound
        free_mb = $b.Free
        total_mb = $b.Total
        starts_total = $script:starts
        restarts_total = [math]::Max(0, $script:starts - 1)
        bound_breaches_total = $script:boundBreaches
        overruns_total = $script:overruns
        last_overrun_at = $script:lastOverrunAt
        last_overrun_ws_mb = $script:lastOverrunWsMb
        last_overrun_bound_mb = $script:lastOverrunBoundMb
        last_bound_action = $script:lastBoundAction
        served_commit = $script:lastCommit
        code_first_seen = $script:codeFirstSeen
        code_changed_at = $script:codeChangedAt
        mcp_ok = $mcpOut
        mcp_tools = $toolsOut
        mcp_checked_at = $script:mcpAt
        control_seq = $script:lastControlSeq
        control_port = $controlPortOut
        port = $Port
        canonical_path = $Repo
        task = $TaskName
    }
    try {
        $obj | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $State -Encoding utf8
    } catch { }
}

function Start-HarnessServer([string]$reason) {
    if ($script:pendingStartAt) { return $false }
    # #1200: never launch a second server while the port is already owned.
    if ((Get-GuiPid) -gt 0 -or (Test-GuiPort -TimeoutMs 400)) {
        Write-ServiceLog ('LAUNCH skip reason={0} note=port_{1}_already_listening' -f $reason, $Port)
        return $false
    }
    try {
        # Start-Process -WindowStyle Hidden is not enough on Adam: with Windows
        # Terminal as the default terminal, a hidden console app still gets a
        # Terminal pane. CreateNoWindow asks Windows for a console with no
        # window, so no pane exists and no window close can stop the service.
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $ServerExe
        $psi.Arguments = $ServerArgumentsTemplate.Replace('{port}', [string]$Port).Replace('{log}', $ServeLog).Replace('{repo}', $Repo)
        $psi.WorkingDirectory = $Repo
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        if (-not $p.Start()) { throw 'process did not start' }
        $script:serverProcess = $p
        $script:launchPid = $p.Id
        $script:pendingStartAt = Get-Date
        $script:pendingStartReason = $reason
        $script:lastAutoStartAttempt = Get-Date
        Write-ServiceLog ('LAUNCH gui pid={0} reason={1} port={2}' -f $p.Id, $reason, $Port)
        return $true
    } catch {
        Write-ServiceLog ('FAIL start pid=none reason={0} error={1}' -f $reason, $_.Exception.Message)
        $script:serverProcess = $null
        $script:pendingStartAt = $null
        $script:pendingStartReason = ''
        $script:lastAutoStartAttempt = Get-Date
        return $false
    }
}

function Stop-HarnessServer([string]$reason) {
    $guiPid = Get-GuiPid
    try {
        if ($guiPid -gt 0) {
            Stop-Process -Id $guiPid -Force -ErrorAction Stop
        }
    } catch {
        Write-ServiceLog ('STOP-REFUSED gui pid={0} reason={1} error={2}' -f $guiPid, $reason, $_.Exception.Message)
    }
    if ($script:serverProcess) {
        try {
            if (-not $script:serverProcess.HasExited) {
                Stop-Process -Id $script:serverProcess.Id -Force -ErrorAction SilentlyContinue
            }
        } catch { }
    }
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 250
        if (-not (Test-GuiPort -TimeoutMs 300)) { break }
    }
    $portUp = Test-GuiPort -TimeoutMs 300
    Write-ServiceLog ('STOP gui pid={0} reason={1} port_up={2}' -f $guiPid, $reason, $portUp)
    $script:serverProcess = $null
    $script:pendingStartAt = $null
    $script:pendingStartReason = ''
    $script:launchPid = 0
    $script:mcpOk = $false
    $script:mcpTools = 0
}

function Invoke-ControlRequest {
    # Web GUI parity (#1192): consume one control.json request written by the
    # local server (POST /api/service/start|stop|restart) and run the same
    # action as the tray menu item. Requests are consumed once by seq.
    if ($script:controlBusy -or $script:busy) { return }
    if (-not (Test-Path -LiteralPath $ControlFile -PathType Leaf)) { return }
    try {
        $req = Get-Content -LiteralPath $ControlFile -Raw -ErrorAction Stop | ConvertFrom-Json
    } catch { return }
    if (-not $req -or $null -eq $req.seq) { return }
    $seq = 0
    try { $seq = [int]$req.seq } catch { return }
    if ($seq -le $script:lastControlSeq) { return }
    $action = [string]$req.action
    $source = [string]$req.source
    $script:controlBusy = $true
    try {
        $script:lastControlSeq = $seq
        Write-ServiceLog ('CONTROL action={0} seq={1} source={2}' -f $action, $seq, $source)
        switch ($action) {
            'start' {
                $script:desiredRunning = $true
                $script:lastAutoStartAttempt = [DateTime]::MinValue
                if (-not (Test-GuiPort -TimeoutMs 400) -and -not $script:pendingStartAt) {
                    Start-HarnessServer 'web_start' | Out-Null
                }
                Write-ServiceLog 'CONTROL start handled'
            }
            'stop' {
                $script:desiredRunning = $false
                Stop-HarnessServer 'web_stop'
                Write-TrayLog 'STOP action ok=true reason=web_stop'
            }
            'restart' {
                $script:desiredRunning = $true
                Stop-HarnessServer 'web_restart'
                $script:lastAutoStartAttempt = [DateTime]::MinValue
                Start-HarnessServer 'web_restart' | Out-Null
                Write-TrayLog 'RESTART action ok=true reason=web_restart'
            }
            'open' {
                try {
                    Invoke-OpenGui 'web_open'
                    Write-ServiceLog 'CONTROL open handled'
                } catch {
                    Write-TrayLog ('OPEN failed: ' + $_.Exception.Message)
                    Write-ServiceLog ('CONTROL open failed: ' + $_.Exception.Message)
                }
            }
            'exit' {
                Invoke-ExitHarness 'web_exit'
                Write-ServiceLog 'CONTROL exit handled'
            }
            default {
                Write-ServiceLog ('CONTROL ignored action={0}' -f $action)
            }
        }
        Save-UnifiedState
    } finally {
        $script:controlBusy = $false
        $script:lastKey = ''
    }
}

function Start-ControlEndpoint {
    # Always-on control endpoint (#1192): a separate loopback process that
    # serves /api/service/* for the web GUI while the managed server is stopped,
    # so a web Stop keeps a reachable Start (parity with the tray icon).
    # Retries and proves the port is listening before state advertises it.
    $exe = $ControlExe
    if (-not $exe) { $exe = $PyExe }
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        Write-ServiceLog ('CONTROL endpoint missing exe: {0}' -f $exe)
        $script:controlEndpointUp = $false
        return $false
    }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $script:lastControlStartAttempt = Get-Date
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = $exe
            $psi.Arguments = ('-m harness.service_control --serve-control --host 127.0.0.1 --port {0} --managed-port {1} --supervisor-dir "{2}" --config-dir "{3}"' -f $ControlPort, $Port, $SupervisorDir, $ConfigDir)
            $psi.WorkingDirectory = $ControlRepo
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $psi.EnvironmentVariables['PYTHONPATH'] = $ControlRepo
            $psi.EnvironmentVariables['HARNESS_SUPERVISOR_DIR'] = $SupervisorDir
            $psi.EnvironmentVariables['HARNESS_CONFIG_DIR'] = $ConfigDir
            $p = New-Object System.Diagnostics.Process
            $p.StartInfo = $psi
            if (-not $p.Start()) { throw 'process did not start' }
            $ready = $false
            for ($i = 0; $i -lt 30; $i++) {
                if ($p.HasExited) { break }
                if (Test-TcpPort -TargetPort $ControlPort -TimeoutMs 200) { $ready = $true; break }
                Start-Sleep -Milliseconds 100
            }
            if ($ready) {
                $script:controlProc = $p
                $script:controlEndpointUp = $true
                Write-ServiceLog ('CONTROL endpoint up pid={0} port={1} attempt={2}' -f $p.Id, $ControlPort, $attempt)
                return $true
            }
            Write-ServiceLog ('CONTROL endpoint attempt={0} failed port={1} ready=false' -f $attempt, $ControlPort)
            try { if (-not $p.HasExited) { $p.Kill() } } catch { }
            try { $p.Dispose() } catch { }
        } catch {
            Write-ServiceLog ('CONTROL endpoint attempt={0} failed: {1}' -f $attempt, $_.Exception.Message)
        }
        if ($attempt -lt 3) { Start-Sleep -Milliseconds 250 }
    }
    $script:controlEndpointUp = $false
    Write-ServiceLog 'CONTROL endpoint unavailable after 3 attempts'
    return $false
}

function Ensure-ControlEndpoint {
    if ($script:controlEndpointUp) { return $true }
    if (((Get-Date) - $script:lastControlStartAttempt).TotalSeconds -lt 30) { return $false }
    return (Start-ControlEndpoint)
}

function Stop-ControlEndpoint {
    $script:controlEndpointUp = $false
    if ($script:controlProc) {
        try {
            if (-not $script:controlProc.HasExited) {
                Stop-Process -Id $script:controlProc.Id -Force -ErrorAction SilentlyContinue
            }
        } catch { }
        try { $script:controlProc.Dispose() } catch { }
        $script:controlProc = $null
    }
}

function Invoke-ExitHarness {
    # Exit Harness: one handler for the tray item and the web control request.
    # It stops the managed server, disposes the tray and ends the supervisor.
    param([string]$Reason = 'menu_exit')
    $script:desiredRunning = $false
    $script:exitReason = $Reason
    $script:exitRequested = $true
    try { Stop-HarnessServer $Reason } catch { }
    try { Save-UnifiedState } catch { }
    if ($script:tray) {
        try { $script:tray.Visible = $false } catch { }
        try { $script:tray.Dispose() } catch { }
    }
    Write-TrayLog ('EXIT by ' + $Reason)
    $appType = 'System.Windows.Forms.Application' -as [type]
    if ($appType) {
        try { [System.Windows.Forms.Application]::Exit() } catch { }
    }
}

function Start-McpProbeIfDue {
    if ($script:mcpProc) { return }
    $now = Get-Date
    if (($now - $script:lastMcpProbeAt).TotalSeconds -lt $McpProbeSeconds) { return }
    $script:lastMcpProbeAt = $now
    if (-not (Test-Path -LiteralPath $Probe -PathType Leaf)) {
        Write-ServiceLog 'MCP probe missing'
        return
    }
    if (-not (Test-Path -LiteralPath $PyExe -PathType Leaf)) {
        Write-ServiceLog ('MCP probe python missing: {0}' -f $PyExe)
        return
    }
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PyExe
        $psi.Arguments = ('"{0}"' -f $Probe)
        $psi.WorkingDirectory = $Repo
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        if (-not $p.Start()) {
            Write-ServiceLog 'MCP probe error=process did not start'
            return
        }
        $script:mcpProc = $p
        $script:mcpProcStartedAt = $now
    } catch {
        Write-ServiceLog ('MCP probe error={0}' -f $_.Exception.Message)
    }
}

function Complete-McpProbeIfDone {
    if (-not $script:mcpProc) { return }
    $p = $script:mcpProc
    if (-not $p.HasExited) {
        if ($script:mcpProcStartedAt -and (((Get-Date) - $script:mcpProcStartedAt).TotalSeconds -gt 60)) {
            try { $p.Kill() } catch { }
            try { $p.Dispose() } catch { }
            $script:mcpProc = $null
            $script:mcpOk = $false
            $script:mcpTools = 0
            $script:mcpAt = (Get-Date).ToUniversalTime().ToString('o')
            Write-ServiceLog 'MCP probe FAIL timeout=60s'
        }
        return
    }
    try {
        $raw = $p.StandardOutput.ReadToEnd()
        $err = $p.StandardError.ReadToEnd()
        $line = ($raw -split "`n" | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1)
        if (-not $line) {
            $script:mcpOk = $false
            $script:mcpTools = 0
            Write-ServiceLog ('MCP probe no-json output={0}' -f (($raw + ' ' + $err).Trim()))
        } else {
            $res = $line | ConvertFrom-Json
            if ($res -and $res.ok) {
                $script:mcpOk = $true
                $script:mcpTools = [int]$res.tools
                Write-ServiceLog ('MCP probe ok version={0} tools={1} ms={2}' -f $res.version, $res.tools, $res.ms)
            } else {
                $script:mcpOk = $false
                $script:mcpTools = 0
                Write-ServiceLog 'MCP probe FAIL (client spawns its own server; no daemon to restart)'
            }
        }
    } catch {
        Write-ServiceLog ('MCP probe error={0}' -f $_.Exception.Message)
        $script:mcpOk = $false
        $script:mcpTools = 0
    } finally {
        $script:mcpAt = (Get-Date).ToUniversalTime().ToString('o')
        try { $p.Dispose() } catch { }
        $script:mcpProc = $null
    }
}

function Invoke-SupervisorCycle {
    $now = Get-Date
    $null = Ensure-ControlEndpoint
    $portUp = Test-GuiAlive

    if ($script:pendingStartAt) {
        if ($portUp) {
            $script:starts++
            $listenPid = Get-GuiPid
            $wsMb = 0
            if ($listenPid -gt 0) {
                try { $wsMb = [int][math]::Round((Get-Process -Id $listenPid -ErrorAction Stop).WorkingSet64 / 1MB) } catch { }
            }
            Write-ServiceLog ('START gui launch_pid={0} listen_pid={1} port={2} ws={3}MB reason={4} log={5} window=none' -f $script:launchPid, $listenPid, $Port, $wsMb, $script:pendingStartReason, (Split-Path $ServeLog -Leaf))
            $script:pendingStartAt = $null
            $script:pendingStartReason = ''
            $script:lastAutoStartAttempt = Get-Date
            $script:lastMcpProbeAt = [DateTime]::MinValue
            $script:lastSupervisorCycle = [DateTime]::MinValue
            Save-UnifiedState
            $script:lastStateSave = Get-Date
        } else {
            $elapsed = ($now - $script:pendingStartAt).TotalSeconds
            $exited = $false
            if ($script:serverProcess) {
                try { $exited = $script:serverProcess.HasExited } catch { $exited = $true }
            }
            if ($exited -and $elapsed -gt 1.0) {
                $code = 'unknown'
                try { $code = $script:serverProcess.ExitCode } catch { }
                Write-ServiceLog ('FAIL start pid={0} exited={1} reason={2} log={3}' -f $script:launchPid, $code, $script:pendingStartReason, (Split-Path $ServeLog -Leaf))
                $script:serverProcess = $null
                $script:pendingStartAt = $null
                $script:pendingStartReason = ''
                $script:lastAutoStartAttempt = Get-Date
            } elseif ($elapsed -gt 30) {
                Write-ServiceLog ('FAIL start pid={0} port={1} not up after 30s reason={2}' -f $script:launchPid, $Port, $script:pendingStartReason)
                try { if ($script:serverProcess -and -not $script:serverProcess.HasExited) { Stop-Process -Id $script:serverProcess.Id -Force -ErrorAction SilentlyContinue } } catch { }
                $script:serverProcess = $null
                $script:pendingStartAt = $null
                $script:pendingStartReason = ''
                $script:lastAutoStartAttempt = Get-Date
            }
        }
    } elseif (-not $portUp) {
        if ($script:desiredRunning -and (($now - $script:lastAutoStartAttempt).TotalSeconds -ge 5)) {
            Start-HarnessServer 'gui_down' | Out-Null
        }
    }

    if (($now - $script:lastSupervisorCycle).TotalSeconds -ge $CycleSeconds) {
        $script:lastSupervisorCycle = $now
        $script:cycle++
        $guiPid = 0
        if ($portUp) { $guiPid = Get-GuiPid }
        if ($guiPid -gt 0 -and $portUp) {
            $wsMb = 0
            try { $wsMb = [int][math]::Round((Get-Process -Id $guiPid -ErrorAction Stop).WorkingSet64 / 1MB) } catch { }
            $b = Get-BoundMb
            if ($wsMb -gt $b.Bound) {
                $activeRuns = Get-ActiveRunCount
                if ($activeRuns -gt 0 -and ($script:boundDrainSince -eq [DateTime]::MinValue -or (($now - $script:boundDrainSince).TotalSeconds -lt $script:boundDrainMaxSeconds))) {
                    # #1199: a chat run in flight is allowed to finish (or fail)
                    # instead of being killed by a memory-bound restart. The
                    # wait is bounded by boundDrainMaxSeconds.
                    if ($script:boundDrainSince -eq [DateTime]::MinValue) { $script:boundDrainSince = $now }
                    Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} action=wait' -f $guiPid, $wsMb, $b.Bound, $activeRuns)
                } else {
                    $drainTimedOut = ($activeRuns -gt 0)
                    if ($drainTimedOut) {
                        Write-ServiceLog ('BOUND drain pid={0} ws={1}MB bound={2}MB active_runs={3} elapsed={4}s action=restart_timeout' -f $guiPid, $wsMb, $b.Bound, $activeRuns, [int](($now - $script:boundDrainSince).TotalSeconds))
                    }
                    $script:boundDrainSince = [DateTime]::MinValue
                    $pageUp = $false
                    if (-not $drainTimedOut) { $pageUp = Test-GuiServesPage -TimeoutMs 1200 }
                    if ($pageUp) {
                        # The bound is a watchdog, not a reason to kill a working
                        # page. Record the overrun and keep serving; only a
                        # non-answering GUI is recycled.
                        $script:overruns++
                        $script:lastOverrunAt = (Get-Date).ToUniversalTime().ToString('o')
                        $script:lastOverrunWsMb = $wsMb
                        $script:lastOverrunBoundMb = $b.Bound
                        $script:lastBoundAction = 'keep_serving'
                        Write-ServiceLog ('BOUND overrun pid={0} ws={1}MB bound={2}MB free={3}MB total={4}MB page=200 action=keep_serving overruns={5}' -f $guiPid, $wsMb, $b.Bound, $b.Free, $b.Total, $script:overruns)
                    } else {
                        $script:lastOverrunAt = (Get-Date).ToUniversalTime().ToString('o')
                        $script:lastOverrunWsMb = $wsMb
                        $script:lastOverrunBoundMb = $b.Bound
                        $script:boundBreaches++
                        $script:lastBoundAction = 'recycle'
                        Write-ServiceLog ('BOUND breach pid={0} ws={1}MB bound={2}MB free={3}MB total={4}MB action=restart' -f $guiPid, $wsMb, $b.Bound, $b.Free, $b.Total)
                        Stop-HarnessServer ('memory_bound ws={0}MB bound={1}MB' -f $wsMb, $b.Bound)
                        if (Test-GuiAlive) {
                            # Stop did not release the port; keep the surviving
                            # server serving instead of launching a duplicate.
                            $script:overruns++
                            $script:lastBoundAction = 'keep_serving_stop_failed'
                            Write-ServiceLog ('BOUND overrun pid={0} ws={1}MB bound={2}MB free={3}MB total={4}MB action=keep_serving_stop_failed overruns={5}' -f $guiPid, $wsMb, $b.Bound, $b.Free, $b.Total, $script:overruns)
                        } elseif ($script:desiredRunning) {
                            $recycleWatch = [System.Diagnostics.Stopwatch]::StartNew()
                            $launched = Start-HarnessServer 'memory_bound'
                            $recovered = $false
                            if ($launched) {
                                for ($ri = 0; $ri -lt 60; $ri++) {
                                    Start-Sleep -Milliseconds 200
                                    if (Test-GuiServesPage -TimeoutMs 400) { $recovered = $true; break }
                                }
                            }
                            $recycleWatch.Stop()
                            $newPid = Get-GuiPid
                            if ($recovered) {
                                $script:lastBoundAction = 'recycled'
                                Write-ServiceLog ('BOUND recycle pid={0} listen_pid={1} port={2} ms={3} page=200 action=recovered' -f $guiPid, $newPid, $Port, [int]$recycleWatch.ElapsedMilliseconds)
                            } else {
                                $script:lastBoundAction = 'recycle_pending'
                                Write-ServiceLog ('BOUND recycle pid={0} listen_pid={1} port={2} ms={3} page=down action=retry_pending' -f $guiPid, $newPid, $Port, [int]$recycleWatch.ElapsedMilliseconds)
                            }
                        }
                        $portUp = Test-GuiAlive
                    }
                }
            } else {
                $script:boundDrainSince = [DateTime]::MinValue
            }
        }
        if ($portUp) {
            $commit = Get-ServedCommit
            if ($commit) {
                if (-not $script:lastCommit) {
                    $script:lastCommit = $commit
                    $script:codeFirstSeen = (Get-Date).ToUniversalTime().ToString('o')
                    Write-ServiceLog ('CODE served={0} first_observation' -f $commit)
                } elseif ($commit -ne $script:lastCommit) {
                    Write-ServiceLog ('CODE served={0} previous={1} changed=true note=restart-after-checkout-change' -f $commit, $script:lastCommit)
                    $script:codeChangedAt = (Get-Date).ToUniversalTime().ToString('o')
                    $script:lastCommit = $commit
                    $script:codeFirstSeen = $script:codeChangedAt
                }
            }
        }
        if ($portUp -and $script:desiredRunning) { Start-McpProbeIfDue }
    }

    Complete-McpProbeIfDone

    $lastSave = $script:lastStateSave
    if (($now - $lastSave).TotalSeconds -ge 5) {
        Save-UnifiedState
        $script:lastStateSave = Get-Date
    }
}

Write-ServiceLog ('SUPERVISOR up pid={0} repo={1} port={2} unified=true' -f $PID, $Repo, $Port)

if ($RunForSeconds -gt 0) {
    # Headless supervisor exercise for tests: start the server, run cycles, stop
    # it cleanly. The real service adds the tray message loop below.
    Start-ControlEndpoint | Out-Null
    Start-HarnessServer 'startup' | Out-Null
    $deadline = (Get-Date).AddSeconds($RunForSeconds)
    while (((Get-Date) -lt $deadline) -and (-not $script:exitRequested)) {
        Invoke-ControlRequest
        if ($script:exitRequested) { break }
        Invoke-SupervisorCycle
        Start-Sleep -Milliseconds 200
    }
    $exitReason = 'test_end'
    if ($script:exitReason) { $exitReason = $script:exitReason }
    $script:desiredRunning = $false
    if ($script:exitRequested) { Start-Sleep -Milliseconds 200 }
    Stop-ControlEndpoint
    if (-not $script:exitRequested) {
        Stop-HarnessServer $exitReason
        Save-UnifiedState
    }
    Write-ServiceLog ('SUPERVISOR exit pid={0} reason={1}' -f $PID, $exitReason)
    exit 0
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function New-Icon([bool]$gui, [bool]$mcp, [bool]$cli) {
    $bitmap = New-Object System.Drawing.Bitmap 32, 32
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.Clear([System.Drawing.Color]::Transparent)
    $green = [System.Drawing.Color]::FromArgb(46, 160, 67)
    $red = [System.Drawing.Color]::FromArgb(200, 40, 40)
    $brushGreen = New-Object System.Drawing.SolidBrush $green
    $brushRed = New-Object System.Drawing.SolidBrush $red
    $pairs = @(@(2, $gui), @(12, $mcp), @(22, $cli))
    foreach ($pair in $pairs) {
        $brush = if ($pair[1]) { $brushGreen } else { $brushRed }
        $graphics.FillEllipse($brush, [int]$pair[0], 6, 9, 20)
    }
    $graphics.Dispose()
    $handle = $bitmap.GetHicon()
    $icon = [System.Drawing.Icon]::FromHandle($handle)
    $bitmap.Dispose()
    return $icon
}

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$itemState = $menu.Items.Add('Harness: unknown')
$itemAddr = $menu.Items.Add("Address: 127.0.0.1:$Port")
$itemGui = $menu.Items.Add('GUI: unknown')
$itemMcp = $menu.Items.Add('MCP: unknown')
$itemCli = $menu.Items.Add('CLI: unknown')
$itemSupervisor = $menu.Items.Add('Supervisor: unknown')
$itemCommit = $menu.Items.Add('Commit: -')
foreach ($item in @($itemState, $itemAddr, $itemGui, $itemMcp, $itemCli, $itemSupervisor, $itemCommit)) {
    $item.Enabled = $false
}
$menu.Items.Add('-') | Out-Null
$itemOpen = $menu.Items.Add('Open Harness GUI')
$itemStart = $menu.Items.Add('Start Harness')
$itemStop = $menu.Items.Add('Stop Harness')
$itemRestart = $menu.Items.Add('Restart Harness')
$menu.Items.Add('-') | Out-Null
$itemExit = $menu.Items.Add('Exit Harness')

$tray = New-Object System.Windows.Forms.NotifyIcon
$script:tray = $tray
$tray.ContextMenuStrip = $menu
$tray.Icon = New-Icon $false $false $false

$script:busy = $false
$script:lastKey = ''
$script:paint = {
    $snapshot = Get-Snapshot -TimeoutMs 400
    $key = '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.supervisor, $snapshot.commit, $snapshot.state_fresh, $script:busy
    if ($key -eq $script:lastKey) { return }
    $script:lastKey = $key
    $stateText = if ($snapshot.running) { 'running' } else { 'stopped' }
    $plain = { param($ok) if ($ok) { 'on (green)' } else { 'off (red)' } }
    $itemState.Text = 'Harness: ' + $stateText
    $itemGui.Text = 'GUI: ' + (& $plain $snapshot.gui)
    $itemMcp.Text = 'MCP: ' + (& $plain $snapshot.mcp) + ' - ' + $snapshot.tools + ' tools'
    $itemCli.Text = 'CLI: ' + (& $plain $snapshot.cli)
    $itemSupervisor.Text = 'Supervisor: ' + (& $plain $snapshot.supervisor)
    $commitText = if ($snapshot.commit) { $snapshot.commit } else { '-' }
    $itemCommit.Text = 'Commit: ' + $commitText
    $itemStart.Enabled = (-not $script:busy) -and (-not $snapshot.running)
    $itemStop.Enabled = (-not $script:busy) -and [bool]$snapshot.running
    $itemRestart.Enabled = (-not $script:busy) -and [bool]$snapshot.running
    $itemOpen.Enabled = -not $script:busy
    $itemExit.Enabled = -not $script:busy
    $tray.Text = ('Harness {0} | 127.0.0.1:{1} | GUI {2} MCP {3} CLI {4}' -f `
        $stateText,
        $Port,
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.gui),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.mcp),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.cli))
    $tray.Icon = New-Icon $snapshot.gui $snapshot.mcp $snapshot.cli
    Write-TrayLog ('STATE running={0} gui={1} mcp={2} cli={3} tools={4} supervisor={5} commit={6} fresh={7}' -f `
        $snapshot.running, $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.tools, $snapshot.supervisor, $snapshot.commit, $snapshot.state_fresh)
}

$openAction = {
    try {
        Invoke-OpenGui 'menu'
    } catch {
        Write-TrayLog ('OPEN failed: ' + $_.Exception.Message)
    }
}
$itemOpen.add_Click($openAction)
$tray.add_DoubleClick($openAction)

$itemStart.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStart.Text = 'Starting Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $true
        $script:lastAutoStartAttempt = [DateTime]::MinValue
        if (-not (Test-GuiPort -TimeoutMs 400) -and -not $script:pendingStartAt) {
            Start-HarnessServer 'menu_start' | Out-Null
        }
        Save-UnifiedState
        Write-TrayLog 'START action ok=true requested=menu_start'
    } finally {
        $itemStart.Text = 'Start Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemStop.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStop.Text = 'Stopping Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $false
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        Stop-HarnessServer 'menu_stop'
        Save-UnifiedState
        $watch.Stop()
        Write-TrayLog ('STOP action ok=true ms={0} reason=menu_stop' -f [int]$watch.ElapsedMilliseconds)
    } finally {
        $itemStop.Text = 'Stop Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemRestart.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemRestart.Text = 'Restarting Harness...'
        [System.Windows.Forms.Application]::DoEvents()
        $script:desiredRunning = $true
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        Stop-HarnessServer 'menu_restart'
        $script:lastAutoStartAttempt = [DateTime]::MinValue
        Start-HarnessServer 'menu_restart' | Out-Null
        Save-UnifiedState
        $watch.Stop()
        Write-TrayLog ('RESTART action ok=true ms={0} reason=menu_restart' -f [int]$watch.ElapsedMilliseconds)
    } finally {
        $itemRestart.Text = 'Restart Harness'
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemExit.add_Click({
    Invoke-ExitHarness 'menu_exit'
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 1000
$script:lastPaintAt = [DateTime]::MinValue
$timer.add_Tick({
    try {
        Invoke-ControlRequest
        if ($script:exitRequested) { return }
        Invoke-SupervisorCycle
        $now = Get-Date
        if (($now - $script:lastPaintAt).TotalSeconds -ge 2) {
            $script:lastPaintAt = $now
            & $script:paint
        }
    } catch {
        Write-TrayLog ('tick error: ' + $_.Exception.Message)
    }
})
$timer.Start()

Start-ControlEndpoint | Out-Null
Start-HarnessServer 'startup' | Out-Null
Invoke-SupervisorCycle
Save-UnifiedState
$script:lastStateSave = Get-Date
Write-TrayLog ('TRAY up pid={0} port={1} repo={2} unified=true' -f $PID, $Port, $Repo)
$tray.Text = 'Harness: starting'
$tray.Visible = $true
& $script:paint
[System.Windows.Forms.Application]::Run()
if ($script:exitRequested) { Start-Sleep -Milliseconds 200 }
Stop-ControlEndpoint
if ($script:exitRequested) {
    Write-ServiceLog ('SUPERVISOR exit pid={0} reason={1}' -f $PID, $script:exitReason)
    try { Stop-HarnessServer $script:exitReason } catch { }
    try { Save-UnifiedState } catch { }
}
