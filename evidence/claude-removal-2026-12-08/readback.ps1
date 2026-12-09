param([string]$Tag = 't0')
$ErrorActionPreference='SilentlyContinue'
$out = "C:\Users\SCM\evidence\claude-removal-2026-12-08\readback\11_readback_$Tag.txt"
New-Item -ItemType Directory -Force -Path (Split-Path $out) | Out-Null
$log = @()
function W($t) { $script:log += $t }

W "=== READ BACK ($Tag) $(Get-Date -Format o) ==="
W ""
W "== 1. each deleted path: lookup now =="
$paths = @(
  'C:\Users\SCM\.local\bin\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e\claude.exe',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe'
)
foreach ($p in $paths) {
  W ("PATH   : {0}" -f $p)
  W ("Test-Path      -> {0}" -f (Test-Path -LiteralPath $p))
  W ("Get-Item       -> {0}" -f (Get-Item -LiteralPath $p -ErrorAction SilentlyContinue).FullName)
  $d = & cmd /c "dir /a `"$p`" 2>&1"
  W ("cmd dir        -> {0}" -f ($d -join ' / '))
  W ""
}

W "== 2. PATH =="
$u = [Environment]::GetEnvironmentVariable('Path','User')
$m = [Environment]::GetEnvironmentVariable('Path','Machine')
$entries = ($m + ';' + $u) -split ';' | Where-Object { $_ }
W ("user PATH entry count = {0}; machine = {1}" -f ($u -split ';').Count, ($m -split ';').Count)
W ("entries that literally mention 'claude': {0}" -f (($entries | Where-Object { $_ -match 'claude' }) -join ' | '))
W "the one entry that used to resolve claude, kept because 14 other tools live there:"
W ("  C:\Users\SCM\.local\bin present = {0}; files now = {1}" -f (Test-Path 'C:\Users\SCM\.local\bin'), (@(Get-ChildItem 'C:\Users\SCM\.local\bin' -Force).Count))
W "any claude*.exe left in ANY PATH directory:"
$hits = @()
foreach ($e in $entries) { $hits += (Get-ChildItem -LiteralPath $e -Filter 'claude*.exe' -File -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }) }
W ("  -> {0}" -f $(if ($hits.Count -eq 0) { 'NONE' } else { $hits -join ' ; ' }))
W ""
W "== 3. resolution in a fresh shell =="
$c1 = & cmd /c "where claude 2>&1"
W ("cmd /c where claude        -> exit=$LASTEXITCODE :: " + ($c1 -join ' / '))
$c2 = & cmd /c "where claude.exe 2>&1"
W ("cmd /c where claude.exe    -> exit=$LASTEXITCODE :: " + ($c2 -join ' / '))
$c3 = & cmd /c "claude --version 2>&1"
W ("cmd /c claude --version    -> exit=$LASTEXITCODE :: " + (($c3 | Select-Object -First 2) -join ' / '))
W ""

W "== 4. whole-profile re-scan for a claude binary =="
$scan = Get-ChildItem -Path 'C:\Users\SCM' -Recurse -File -Filter 'claude.exe' -Force -ErrorAction SilentlyContinue
W ("claude.exe under C:\Users\SCM : {0}" -f $(if (@($scan).Count -eq 0) { 'NONE' } else { ($scan | ForEach-Object { $_.FullName }) -join ' ; ' }))
$scan2 = foreach ($r in @('C:\Program Files','C:\Program Files (x86)','C:\ProgramData')) {
  Get-ChildItem -Path $r -Recurse -File -Filter 'claude.exe' -Force -ErrorAction SilentlyContinue
}
W ("claude.exe under Program Files / ProgramData : {0}" -f $(if (@($scan2).Count -eq 0) { 'NONE' } else { ($scan2 | ForEach-Object { $_.FullName }) -join ' ; ' }))
W ""

W "== 5. autostart surfaces, re-read =="
$rk = @()
foreach ($k in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run','HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce')) {
  $props = Get-ItemProperty $k -ErrorAction SilentlyContinue
  if ($props) { $props.PSObject.Properties | Where-Object { $_.Name -notmatch '^PS' -and "$($_.Name) $($_.Value)" -match 'claude' } | ForEach-Object { $rk += "$k :: $($_.Name) = $($_.Value)" } }
}
W ("Run/RunOnce values mentioning claude : {0}" -f $(if ($rk.Count -eq 0) { 'NONE' } else { $rk -join ' ; ' }))
$st = @()
foreach ($d in @("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup","$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup")) {
  $st += Get-ChildItem $d -Force | Where-Object { $_.Name -match 'claude' } | ForEach-Object { $_.FullName }
}
W ("Startup folder items mentioning claude : {0}" -f $(if ($st.Count -eq 0) { 'NONE' } else { $st -join ' ; ' }))
$tk = @()
foreach ($t in (Get-ScheduledTask)) {
  $acts = ($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' | '
  if (("$($t.TaskName) $($t.TaskPath) $acts") -match 'claude') { $tk += "$($t.TaskPath)$($t.TaskName)" }
}
W ("scheduled tasks mentioning claude : {0}" -f $(if ($tk.Count -eq 0) { 'NONE' } else { $tk -join ' ; ' }))
$sv = Get-CimInstance Win32_Service | Where-Object { $_.Name -match 'claude' -or $_.DisplayName -match 'claude' -or $_.PathName -match 'claude' }
W ("services mentioning claude : {0}" -f $(if ($sv) { ($sv | ForEach-Object { $_.Name }) -join ' ; ' } else { 'NONE' }))
W ""

W "== 6. running claude processes =="
$pr = Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'claude.exe' }
W ("claude.exe processes now : {0}" -f $(if ($pr) { ($pr | ForEach-Object { "pid=$($_.ProcessId) $($_.CommandLine)" }) -join ' ; ' } else { 'NONE' }))
$pr2 = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'claude\.exe' }
W ("processes whose command line mentions claude.exe : {0}" -f $(if ($pr2) { ($pr2 | ForEach-Object { "pid=$($_.ProcessId) $($_.Name) :: $($_.CommandLine)" }) -join ' ; ' } else { 'NONE' }))
W ""

W "== 7. spawner watch =="
$w = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'watcher[45]?\.ps1' }
W ("spawn watcher running : {0}" -f $(if ($w) { ($w | ForEach-Object { "pid=$($_.ProcessId) $($_.Name)" }) -join ' ; ' } else { 'NONE' }))
$sl = 'C:\Users\SCM\Documents\GitHub\process-watch-work\spawn-log.jsonl'
W ("watcher log rows now : {0}" -f (Get-Content $sl | Measure-Object -Line).Lines)
$last = Select-String -Path $sl -Pattern '"parent_image":"claude\.exe"' | Select-Object -Last 1
W ("last watcher row with parent claude.exe : {0}" -f $(if ($last) { $last.Line.Substring(0, [Math]::Min(220, $last.Line.Length)) } else { 'NONE' }))
W ""

W "== 8. what Claude Code material still exists (not deleted, by instruction) =="
foreach ($p in @('C:\Users\SCM\.claude','C:\Users\SCM\.claude\.credentials.json','C:\Users\SCM\.claude.json','C:\Users\SCM\AppData\Local\Claude-Data','C:\Users\SCM\AppData\Local\claude-cli-nodejs','C:\Users\SCM\AppData\Local\Claude')) {
  if (Test-Path $p) {
    $i = Get-Item -Force $p
    W ("STILL PRESENT {0} | dir={1} | size={2}" -f $i.FullName, $i.PSIsContainer, $i.Length)
  } else { W ("ABSENT {0}" -f $p) }
}

$log | Set-Content -Path $out -Encoding UTF8
$log | ForEach-Object { Write-Output $_ }
