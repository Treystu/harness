param([string]$Tag = 't0')
$ErrorActionPreference = 'SilentlyContinue'
$root = 'C:\Users\SCM\evidence\claude-removal-2026-12-09'
$out = Join-Path $root "readback_$Tag.txt"
$lines = New-Object System.Collections.ArrayList
function W([string]$s) { [void]$lines.Add($s); Write-Host $s }

W "READ-BACK $Tag  $(Get-Date -Format o)  host=$env:COMPUTERNAME user=$env:USERNAME"
W ""

W "== A. EVERY TARGET PATH =="
foreach ($p in @(
  'C:\Users\SCM\.claude','C:\Users\SCM\.claude.json','C:\Users\SCM\.claude.json.backup','C:\Users\SCM\.claude.json.bak-20261022-mcp',
  'C:\Users\SCM\AppData\Local\Claude-Data','C:\Users\SCM\AppData\Local\Claude','C:\Users\SCM\AppData\Local\Claude-3p',
  'C:\Users\SCM\AppData\Local\claude-cli-nodejs','C:\Users\Public\.claude.json',
  'C:\Users\SCM\.local\bin\claude.exe','C:\Users\SCM\.local\share\claude',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude')) {
  W ("{0,-6} {1}" -f (Test-Path -LiteralPath $p), $p)
}
W ""

W "== B. RESOLUTION =="
$w = & cmd /c "where claude 2>&1"
W ("where claude -> exit {0} : {1}" -f $LASTEXITCODE, ($w -join ' | '))
$w2 = & cmd /c "where claude.exe 2>&1"
W ("where claude.exe -> exit {0} : {1}" -f $LASTEXITCODE, ($w2 -join ' | '))
$v = & cmd /c "claude --version 2>&1"
W ("claude --version -> exit {0} : {1}" -f $LASTEXITCODE, ($v -join ' | '))
W ""

W "== C. PROCESSES =="
$procs = Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'claude' -or ($_.CommandLine -and $_.CommandLine -match 'claude') }
if ($procs) { foreach ($p in $procs) { W ("PID {0} {1} :: {2}" -f $p.ProcessId, $p.Name, $p.CommandLine) } } else { W "NONE" }
W ("Freebuff.exe running: {0}" -f ((Get-Process Freebuff -ErrorAction SilentlyContinue | Measure-Object).Count))
W ""

W "== D. STARTUP SURFACES =="
Get-Service | Where-Object { $_.Name -match 'claude' -or $_.DisplayName -match 'claude' } | ForEach-Object { W ("SERVICE {0} {1} {2}" -f $_.Name, $_.Status, $_.StartType) }
W "services matching claude: (blank above = none)"
$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -match 'claude' -or ($_.Actions | Where-Object { $_.Execute -match 'claude' -or $_.Arguments -match 'claude' }) }
if ($tasks) { $tasks | ForEach-Object { W ("TASK {0}{1} {2}" -f $_.TaskPath, $_.TaskName, $_.State) } } else { W "TASKS: none" }
foreach ($k in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run','HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce','HKLM:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\Microsoft\Windows\CurrentVersion\RunOnce','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run')) {
  $item = Get-Item -LiteralPath $k -ErrorAction SilentlyContinue
  if ($item) { foreach ($n in $item.GetValueNames()) { if ("$($item.GetValue($n))" -match 'claude') { W "RUNKEY $k :: $n = $($item.GetValue($n))" } } }
}
W "run keys with claude: (blank above = none)"
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" -Force | ForEach-Object { if ($_.Name -match 'claude') { W "STARTUP $($_.Name)" } }
W "startup shortcuts matching claude: (blank = none)"
W ""

W "== E. FREEBUFF RUNTIME DIR =="
$rt = 'C:\Users\SCM\.config\freebuff-desktop\runtimes'
Get-ChildItem -LiteralPath $rt -Force | ForEach-Object { W ("  " + $_.Name) }
W ""

W "== F. WHOLE-DRIVE SCAN RESULTS =="
foreach ($name in @('drive_scan.txt','drive_scan_after.txt')) {
  $scan = Join-Path $root $name
  W "--- $name ---"
  if (Test-Path $scan) {
    Get-Content $scan | Where-Object { $_ -match 'SCAN|COUNT' } | ForEach-Object { W $_ }
    $exe = Get-Content $scan | Where-Object { $_ -match '\.exe' }
    if ($exe) { W "EXE ROWS:"; $exe | ForEach-Object { W ("  " + $_) } } else { W "NO .exe ROW IN SCAN" }
  } else { W "missing" }
}
W ""

W "== G. ANY REMAINING claude-DIRECTORY UNDER THE PROFILE =="
Get-ChildItem -LiteralPath 'C:\Users\SCM' -Force -Directory | Where-Object { $_.Name -match 'claude' } | ForEach-Object { W ("Dir: " + $_.FullName) }
Get-ChildItem -LiteralPath 'C:\Users\SCM\AppData\Local','C:\Users\SCM\AppData\Roaming' -Force -Directory | Where-Object { $_.Name -match 'claude|anthropic' } | ForEach-Object { W ("Dir: " + $_.FullName) }
W "(blank above = none)"
W ""

$lines -join "`r`n" | Out-File -FilePath $out -Encoding utf8
Write-Host "written $out"
