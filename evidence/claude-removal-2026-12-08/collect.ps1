$ErrorActionPreference = 'SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-08'
$log = Join-Path $out '00_collect.log'
function W($t) { $t | Tee-Object -FilePath $log -Append }

W "=== COLLECT START $(Get-Date -Format o) ==="
W "host=$env:COMPUTERNAME user=$env:USERNAME"

W ""
W "=== 1. PATH (machine + user, raw) ==="
$mp = [Environment]::GetEnvironmentVariable('Path','Machine')
$up = [Environment]::GetEnvironmentVariable('Path','User')
W "--- MACHINE PATH ---"
$mp -split ';' | ForEach-Object { W "  [$_]" }
W "--- USER PATH ---"
$up -split ';' | ForEach-Object { W "  [$_]" }
W "--- MERGED PATH entries containing claude (case-insens) ---"
(([Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')) -split ';') | Where-Object { $_ -match 'claude' } | ForEach-Object { W "  HIT [$_]" }

W ""
W "=== 2. ALL claude*.exe copies in user profile dirs + common install roots ==="
$roots = @(
  'C:\Users\SCM\.local',
  'C:\Users\SCM\.claude',
  'C:\Users\SCM\AppData\Local',
  'C:\Users\SCM\AppData\Roaming',
  'C:\Users\SCM\AppData\Local\Programs',
  'C:\Users\SCM\AppData\Roaming\npm',
  'C:\Program Files',
  'C:\Program Files (x86)',
  'C:\ProgramData',
  'C:\Users\SCM\bin',
  'C:\Users\SCM\Documents'
)
$found = @()
foreach ($r in $roots) {
  if (Test-Path $r) {
    Get-ChildItem -Path $r -Recurse -File -Force -Filter 'claude*' -ErrorAction SilentlyContinue |
      Where-Object { $_.Extension -in '.exe','.cmd','.ps1','.bat','.js','.mjs','.cjs' -or $_.Name -match '^claude$' } |
      ForEach-Object { $found += $_ }
  }
}
$found = $found | Sort-Object FullName -Unique
W "--- candidate copies ---"
foreach ($f in $found) {
  $h = (Get-FileHash -Algorithm SHA256 -Path $f.FullName -ErrorAction SilentlyContinue)
  W ("PATH={0}`n  SIZE={1}`n  SHA256={2}`n  CREATED={3}`n  MODIFIED={4}`n  ACCESSED={5}`n  ATTR={6}" -f `
    $f.FullName, $f.Length, $h.Hash, $f.CreationTimeUtc.ToString('o'), $f.LastWriteTimeUtc.ToString('o'), $f.LastAccessTimeUtc.ToString('o'), $f.Attributes)
}
W "--- .exe only, with totals ---"
$exes = $found | Where-Object { $_.Extension -eq '.exe' }
$tot = 0
foreach ($e in $exes) { W ("  {0}  {1} bytes" -f $e.FullName, $e.Length); $tot += $e.Length }
W ("  COUNT={0}  TOTAL_BYTES={1}" -f @($exes).Count, $tot)

W ""
W "=== 3. where.exe resolution ==="
W (& cmd /c "where claude" 2>&1 | Out-String)
W (& cmd /c "where claude.exe" 2>&1 | Out-String)

W ""
W "=== 4. Config / credential files (metadata only, NO contents) ==="
$cfgTargets = @(
  'C:\Users\SCM\.claude.json',
  'C:\Users\SCM\.claude',
  'C:\Users\SCM\AppData\Roaming\Claude',
  'C:\Users\SCM\AppData\Local\Claude',
  'C:\Users\SCM\AppData\Roaming\claude-code',
  'C:\Users\SCM\AppData\Local\claude-code',
  'C:\Users\SCM\.config\claude',
  'C:\Users\SCM\.claude-code'
)
foreach ($t in $cfgTargets) {
  if (Test-Path $t) {
    $i = Get-Item -Force $t
    W ("EXISTS {0}  Dir={1}  Size={2}" -f $i.FullName, $i.PSIsContainer, $i.Length)
    if ($i.PSIsContainer) {
      Get-ChildItem -Path $t -Recurse -Force -File -ErrorAction SilentlyContinue | ForEach-Object {
        W ("   FILE {0}  {1} bytes  mtime={2}" -f $_.FullName, $_.Length, $_.LastWriteTimeUtc.ToString('o'))
      }
    }
  } else {
    W "ABSENT $t"
  }
}

W ""
W "=== 5. Running claude processes (with parent chain) ==="
$procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
$cl = $procs | Where-Object { $_.Name -match '^claude' -or $_.CommandLine -match 'claude' }
foreach ($p in $cl) {
  W ("PID={0} NAME={1} PPID={2} CREATED={3}" -f $p.ProcessId, $p.Name, $p.ParentProcessId, $p.CreationDate)
  W ("   EXE={0}" -f $p.ExecutablePath)
  W ("   CMD={0}" -f $p.CommandLine)
  $par = $procs | Where-Object { $_.ProcessId -eq $p.ParentProcessId }
  if ($par) {
    W ("   PARENT: PID={0} NAME={1} EXE={2}" -f $par.ProcessId, $par.Name, $par.ExecutablePath)
    W ("   PARENT CMD={0}" -f $par.CommandLine)
    $gp = $procs | Where-Object { $_.ProcessId -eq $par.ParentProcessId }
    if ($gp) { W ("   GRANDPARENT: PID={0} NAME={1} EXE={2}" -f $gp.ProcessId, $gp.Name, $gp.ExecutablePath); W ("   GRANDPARENT CMD={0}" -f $gp.CommandLine) }
  }
}

W ""
W "=== 6. Autostart surfaces ==="
W "--- HKCU Run ---"
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue | Format-List | Out-String | ForEach-Object { W $_ }
W "--- HKLM Run ---"
Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue | Format-List | Out-String | ForEach-Object { W $_ }
W "--- HKLM Run (WOW6432) ---"
Get-ItemProperty 'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue | Format-List | Out-String | ForEach-Object { W $_ }
W "--- HKCU RunOnce ---"
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce' -ErrorAction SilentlyContinue | Format-List | Out-String | ForEach-Object { W $_ }
W "--- Startup folders ---"
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" -Force -ErrorAction SilentlyContinue | ForEach-Object { W ("   USER-STARTUP {0}  {1} bytes  mtime={2}" -f $_.FullName, $_.Length, $_.LastWriteTimeUtc.ToString('o')) }
Get-ChildItem "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup" -Force -ErrorAction SilentlyContinue | ForEach-Object { W ("   ALLUSER-STARTUP {0}  {1} bytes  mtime={2}" -f $_.FullName, $_.Length, $_.LastWriteTimeUtc.ToString('o')) }
W "--- Scheduled tasks mentioning claude ---"
$tasks = Get-ScheduledTask -ErrorAction SilentlyContinue
foreach ($t in $tasks) {
  $acts = ($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' | '
  if (("$($t.TaskName) $($t.TaskPath) $acts") -match 'claude') {
    W ("   TASK {0}{1}  STATE={2}" -f $t.TaskPath, $t.TaskName, $t.State)
    W ("      ACTIONS={0}" -f $acts)
  }
}
W "--- Services mentioning claude ---"
Get-CimInstance Win32_Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'claude' -or $_.PathName -match 'claude' -or $_.DisplayName -match 'claude' } | ForEach-Object { W ("   SERVICE {0} state={1} startmode={2} path={3}" -f $_.Name, $_.State, $_.StartMode, $_.PathName) }
W "--- WMI/other autostart: HKLM RunServices + Explorer Run ---"
Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\RunServices' -ErrorAction SilentlyContinue | Format-List | Out-String | ForEach-Object { W $_ }

W ""
W "=== 7. Auth events / executions counters (source: local logs) ==="
$logdirs = @('C:\Users\SCM\.claude', 'C:\Users\SCM\AppData\Roaming\Claude', 'C:\Users\SCM\AppData\Local\Claude')
foreach ($d in $logdirs) {
  if (Test-Path $d) {
    Get-ChildItem $d -Recurse -File -Force -Include '*.log','*.jsonl','*.json' -ErrorAction SilentlyContinue | ForEach-Object {
      W ("   LOGFILE {0}  {1} bytes  mtime={2}" -f $_.FullName, $_.Length, $_.LastWriteTimeUtc.ToString('o'))
    }
  }
}

W ""
W "=== COLLECT END $(Get-Date -Format o) ==="
