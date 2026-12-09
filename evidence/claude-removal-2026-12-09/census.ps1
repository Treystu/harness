$ErrorActionPreference = 'SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-09\census.txt'
$log = New-Object System.Collections.ArrayList

function W([string]$s) { [void]$log.Add($s); Write-Host $s }

W "CENSUS START $(Get-Date -Format o)  host=$env:COMPUTERNAME user=$env:USERNAME"
W ""

W "== 1. KNOWN PATH CHECKS =="
$paths = @(
  "$env:USERPROFILE\.claude",
  "$env:USERPROFILE\.claude.json",
  "$env:LOCALAPPDATA\Claude-Data",
  "$env:LOCALAPPDATA\Claude",
  "$env:LOCALAPPDATA\Claude-3p",
  "$env:LOCALAPPDATA\claude-cli-nodejs",
  "$env:APPDATA\Claude",
  "$env:APPDATA\claude-code",
  "$env:LOCALAPPDATA\Programs\claude",
  "$env:USERPROFILE\.local\bin\claude.exe",
  "$env:USERPROFILE\.local\share\claude",
  "$env:USERPROFILE\.config\freebuff-desktop\runtimes\claude",
  "$env:USERPROFILE\.claude\local",
  "$env:USERPROFILE\.claude\downloads",
  "$env:USERPROFILE\.claude\versions"
)
foreach ($p in $paths) {
  if (Test-Path -LiteralPath $p) {
    $i = Get-Item -LiteralPath $p -Force
    if ($i.PSIsContainer) {
      $sz = (Get-ChildItem -LiteralPath $p -Recurse -Force -File | Measure-Object -Property Length -Sum)
      $n  = (Get-ChildItem -LiteralPath $p -Recurse -Force -File | Measure-Object).Count
      W ("EXISTS DIR  {0}`n   size={1}  files={2}  created={3}  modified={4}" -f $p, $sz.Sum, $n, $i.CreationTime.ToString('o'), $i.LastWriteTime.ToString('o'))
    } else {
      W ("EXISTS FILE {0}`n   size={1}  created={2}  modified={3}" -f $p, $i.Length, $i.CreationTime.ToString('o'), $i.LastWriteTime.ToString('o'))
    }
  } else {
    W ("ABSENT      {0}" -f $p)
  }
}
W ""

W "== 2. RUNNING PROCESSES (name/path/cmdline) =="
$procs = Get-CimInstance Win32_Process | Where-Object {
  $_.Name -match 'claude' -or ($_.CommandLine -and $_.CommandLine -match 'claude')
}
if ($procs) {
  foreach ($p in $procs) { W ("PID {0}  name={1}`n   path={2}`n   cmd={3}`n   parent={4}" -f $p.ProcessId, $p.Name, $p.ExecutablePath, $p.CommandLine, $p.ParentProcessId) }
} else { W "NONE" }
W ""

W "== 3. PROGRAM FILES / DRIVE C SEARCH FOR claude*.exe =="
$scanFile = 'C:\Users\SCM\evidence\claude-removal-2026-12-09\drive_scan.txt'
if (Test-Path $scanFile) {
  W "drive scan result (from $scanFile):"
  Get-Content $scanFile | ForEach-Object { W "  $_" }
} else { W "drive scan still running or missing - see drive_scan.txt" }
W ""

W "== 4. NPM / BUN / PNPM GLOBALS =="
foreach ($cmd in @('npm','bun','pnpm')) {
  $exe = (Get-Command $cmd -ErrorAction SilentlyContinue).Source
  W "tool $cmd -> $exe"
  if ($exe) {
    $root = & $exe root -g 2>&1
    W "  root -g: $root"
    if ($root -and (Test-Path $root)) {
      Get-ChildItem -LiteralPath $root -Force | Where-Object { $_.Name -match 'claude|anthropic' } | ForEach-Object {
        W ("  GLOBAL PKG {0}" -f $_.FullName)
      }
      $pkg = Join-Path (Join-Path $root '@anthropic-ai') 'claude-code'
      if (Test-Path -LiteralPath $pkg) { W "  FOUND @anthropic-ai/claude-code at $pkg" }
    }
  }
}
W ""

W "== 5. SERVICES / TASKS / RUN KEYS / STARTUP =="
Get-Service | Where-Object { $_.Name -match 'claude' -or $_.DisplayName -match 'claude' } | ForEach-Object {
  W ("SERVICE {0} | {1} | {2} | {3}" -f $_.Name, $_.DisplayName, $_.Status, $_.StartType)
}
W "services with claude in name: listed above (blank = none)"
W ""
$tasks = Get-ScheduledTask | Where-Object {
  $_.TaskName -match 'claude' -or $_.TaskPath -match 'claude' -or
  ($_.Actions | Where-Object { $_.Execute -match 'claude' -or $_.Arguments -match 'claude' })
}
if ($tasks) { $tasks | ForEach-Object { W ("TASK {0}{1} state={2}" -f $_.TaskPath, $_.TaskName, $_.State) } } else { W "TASKS: none reference claude" }
W ("total tasks scanned: {0}" -f (Get-ScheduledTask | Measure-Object).Count)
W ""
foreach ($k in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run','HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce','HKLM:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\Microsoft\Windows\CurrentVersion\RunOnce','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run')) {
  W "KEY $k"
  $item = Get-Item -LiteralPath $k -ErrorAction SilentlyContinue
  if ($item) {
    $item.GetValueNames() | ForEach-Object {
      $v = $item.GetValue($_)
      $flag = if ("$v" -match 'claude') { ' <== CLAUDE' } else { '' }
      W ("  {0} = {1}{2}" -f $_, $v, $flag)
    }
  } else { W "  (missing)" }
}
W ""
foreach ($su in @("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup","$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup")) {
  W "STARTUP $su"
  Get-ChildItem -LiteralPath $su -Force | ForEach-Object { W ("  {0}  {1} bytes" -f $_.Name, $_.Length) }
}
W ""

W "== 6. FREEBUFF DESKTOP PROVIDER / RUNTIME STATE =="
$fb = "$env:USERPROFILE\.config\freebuff-desktop"
if (Test-Path $fb) {
  W "freebuff config dir: $fb"
  Get-ChildItem -LiteralPath $fb -Force | ForEach-Object {
    if ($_.PSIsContainer) {
      $s = (Get-ChildItem -LiteralPath $_.FullName -Recurse -Force -File | Measure-Object -Property Length -Sum).Sum
      W ("  DIR  {0}  {1} bytes  created={2}" -f $_.Name, $s, $_.CreationTime.ToString('o'))
    } else {
      W ("  FILE {0}  {1} bytes  modified={2}" -f $_.Name, $_.Length, $_.LastWriteTime.ToString('o'))
    }
  }
  foreach ($f in @('config.json','settings.json','state.json','app-state.json','preferences.json')) {
    $p = Join-Path $fb $f
    if (Test-Path $p) { W "--- content of $f ---"; Get-Content -LiteralPath $p -Raw | W }
  }
} else { W "freebuff config dir absent: $fb" }
W ""
W "CENSUS END $(Get-Date -Format o)"

$log -join "`r`n" | Out-File -FilePath $out -Encoding utf8
Write-Host "written: $out"
