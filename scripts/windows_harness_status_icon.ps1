param(
    [string]$ConfigDir = '',
    [string]$SupervisorDir = '',
    [string]$Repo = '',
    [int]$Port = 8765,
    [int]$ProbeTimeoutMs = 1500,
    [string]$OpenUrl = '',
    [string]$StartScript = '',
    [string]$StopScript = '',
    [switch]$SnapshotJson,
    [switch]$OpenTargetPath,
    [switch]$StopAction
)

$ErrorActionPreference = 'Continue'

# Harness Windows status icon.
# Reads the supervisor state and live loopback port, opens the tokenized
# gui-open.url shortcut, and waits for the supported start/stop scripts before
# refreshing the icon. The non-UI switches run the same helpers for tests.
if (-not $ConfigDir) { $ConfigDir = Join-Path $env:USERPROFILE '.config\harness' }
if (-not $SupervisorDir) { $SupervisorDir = Join-Path $env:USERPROFILE '.harness\supervisor' }
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
if (-not $OpenUrl) { $OpenUrl = Join-Path $ConfigDir 'gui-open.url' }
if (-not $StartScript) { $StartScript = Join-Path $SupervisorDir 'start-supervisor.ps1' }
if (-not $StopScript) { $StopScript = Join-Path $SupervisorDir 'stop-supervisor.ps1' }

$State = Join-Path $SupervisorDir 'state.json'
$TrayLog = Join-Path $SupervisorDir 'tray.log'
$HarnessExe = Join-Path $Repo '.venv\Scripts\harness.exe'
$StateMaxAgeSeconds = 120
$TaskName = 'Harness-Gui-Supervisor'

function Write-TrayLog([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $msg)
    try {
        if ((Test-Path -LiteralPath $TrayLog) -and ((Get-Item -LiteralPath $TrayLog).Length -gt 1MB)) {
            Move-Item -Force -LiteralPath $TrayLog -Destination ($TrayLog + '.1')
        }
        Add-Content -LiteralPath $TrayLog -Value $line -Encoding utf8
    } catch { }
}

function Test-GuiPort {
    $client = $null
    try {
        $client = New-Object Net.Sockets.TcpClient
        $task = $client.ConnectAsync('127.0.0.1', $Port)
        if (-not $task.Wait($ProbeTimeoutMs)) { return $false }
        return [bool]$client.Connected
    } catch {
        return $false
    } finally {
        if ($client) {
            try { $client.Close() } catch { }
        }
    }
}

function Read-State {
    # Supervisor writes state.json every cycle. Retry a partial read instead of
    # flipping the MCP dot red on a transient parse.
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

function Invoke-HiddenScript([string]$scriptPath, [int]$timeoutMs = 20000) {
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
        $psi.Arguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $scriptPath)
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

function Get-Snapshot {
    $state = Read-State
    $gui = Test-GuiPort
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
    $cli = Test-Path -LiteralPath $HarnessExe -PathType Leaf
    $taskState = 'absent'
    try {
        $taskState = [string](Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop).State
    } catch { }
    $commit = ''
    if ($gui -and $state -and $state.served_commit) { $commit = [string]$state.served_commit }
    return [pscustomobject]@{
        running = [bool]$gui
        gui = [bool]$gui
        mcp = $mcp
        tools = $tools
        cli = [bool]$cli
        task = $taskState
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

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\HarnessStatusTray', [ref]$created)
if (-not $created) { exit 0 }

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
foreach ($item in @($itemState, $itemAddr, $itemGui, $itemMcp, $itemCli)) {
    $item.Enabled = $false
}
$menu.Items.Add('-') | Out-Null
$itemOpen = $menu.Items.Add('Open Harness GUI')
$itemStart = $menu.Items.Add('Start service')
$itemStop = $menu.Items.Add('Stop service')
$menu.Items.Add('-') | Out-Null
$itemExit = $menu.Items.Add('Exit indicator')

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.ContextMenuStrip = $menu
$tray.Icon = New-Icon $false $false $false

$script:busy = $false
$script:lastKey = ''
$script:paint = {
    $snapshot = Get-Snapshot
    $key = '{0}|{1}|{2}|{3}|{4}|{5}' -f $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.task, $snapshot.commit, $snapshot.state_fresh
    if ($key -eq $script:lastKey) { return }
    $script:lastKey = $key
    $stateText = if ($snapshot.running) { 'running' } else { 'stopped' }
    $plain = { param($ok) if ($ok) { 'on (green)' } else { 'off (red)' } }
    $itemState.Text = 'Harness: ' + $stateText
    $itemGui.Text = 'GUI: ' + (& $plain $snapshot.gui)
    $itemMcp.Text = 'MCP: ' + (& $plain $snapshot.mcp) + ' - ' + $snapshot.tools + ' tools'
    $itemCli.Text = 'CLI: ' + (& $plain $snapshot.cli)
    $tray.Text = ('Harness {0} | 127.0.0.1:{1} | GUI {2} MCP {3} CLI {4}' -f `
        $stateText,
        $Port,
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.gui),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.mcp),
        (& { param($ok) if ($ok) { 'on' } else { 'off' } } $snapshot.cli))
    $tray.Icon = New-Icon $snapshot.gui $snapshot.mcp $snapshot.cli
    Write-TrayLog ('STATE running={0} gui={1} mcp={2} cli={3} tools={4} task={5} commit={6} fresh={7}' -f `
        $snapshot.running, $snapshot.gui, $snapshot.mcp, $snapshot.cli,
        $snapshot.tools, $snapshot.task, $snapshot.commit, $snapshot.state_fresh)
}

$itemOpen.add_Click({
    try {
        $target = Get-OpenTarget
        Start-Process -FilePath $target
        Write-TrayLog ('OPEN gui shortcut=' + (Split-Path $target -Leaf))
    } catch {
        Write-TrayLog ('OPEN failed: ' + $_.Exception.Message)
    }
})

$itemStart.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStart.Text = 'Starting service...'
        $itemStop.Enabled = $false
        [System.Windows.Forms.Application]::DoEvents()
        $result = Invoke-HiddenScript -scriptPath $StartScript -timeoutMs 40000
        Write-TrayLog ('START action ok={0} exit={1} ms={2} timed_out={3} error={4}' -f `
            $result.ok, $result.exit_code, $result.elapsed_ms, $result.timed_out, $result.error)
    } finally {
        $itemStart.Text = 'Start service'
        $itemStop.Enabled = $true
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemStop.add_Click({
    if ($script:busy) { return }
    $script:busy = $true
    try {
        $itemStop.Text = 'Stopping service...'
        $itemStart.Enabled = $false
        [System.Windows.Forms.Application]::DoEvents()
        $result = Invoke-HiddenScript -scriptPath $StopScript -timeoutMs 20000
        Write-TrayLog ('STOP action ok={0} exit={1} ms={2} timed_out={3} error={4}' -f `
            $result.ok, $result.exit_code, $result.elapsed_ms, $result.timed_out, $result.error)
    } finally {
        $itemStop.Text = 'Stop service'
        $itemStart.Enabled = $true
        $script:busy = $false
        $script:lastKey = ''
        try { & $script:paint } catch { }
    }
})

$itemExit.add_Click({
    $tray.Visible = $false
    $tray.Dispose()
    Write-TrayLog 'EXIT by menu'
    [System.Windows.Forms.Application]::Exit()
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 5000
$timer.add_Tick({
    try { & $script:paint } catch { Write-TrayLog ('paint error: ' + $_.Exception.Message) }
})
$timer.Start()

Write-TrayLog ('TRAY up pid={0} port={1} repo={2}' -f $PID, $Port, $Repo)
$tray.Text = 'Harness: starting'
$tray.Visible = $true
& $script:paint
[System.Windows.Forms.Application]::Run()
