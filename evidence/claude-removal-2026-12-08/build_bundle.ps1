$ErrorActionPreference = 'SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-08'

# ---- A. PATH export (machine + user, raw) ----
$lines = @()
$lines += "TEXT-ONLY PATH EXPORT  captured $(Get-Date -Format o)  host=$env:COMPUTERNAME user=$env:USERNAME"
$lines += ""
$lines += "[MACHINE] HKCU/HKLM-independent, from [Environment]::GetEnvironmentVariable('Path','Machine')"
$i = 0
foreach ($e in ([Environment]::GetEnvironmentVariable('Path','Machine') -split ';')) { $i++; $lines += ("M{0:D2} = {1}" -f $i, $e) }
$lines += ""
$lines += "[USER] from [Environment]::GetEnvironmentVariable('Path','User')"
$i = 0
foreach ($e in ([Environment]::GetEnvironmentVariable('Path','User') -split ';')) { $i++; $lines += ("U{0:D2} = {1}" -f $i, $e) }
$lines += ""
$lines += "NOTE: U01 = C:\Users\SCM\.local\bin is the directory that held claude.exe. It also holds 11 other tools (gh.exe, jq.exe, python3*.exe, entire.exe, agy, scmessenger-cli.exe, git-remote-entire.exe). Removing the entry would break them, so the entry is kept and only claude.exe is removed from it."
$lines += ""
$lines += "ALTERNATIVE SOURCE (registry, verbatim):"
$lines += (Get-ItemProperty 'HKCU:\Environment' -Name Path | Select-Object -ExpandProperty Path)
$lines | Set-Content -Path (Join-Path $out '02_PATH_export.txt') -Encoding UTF8

# ---- B. autostart dump ----
$a = @()
$a += "AUTOSTART SURFACES  captured $(Get-Date -Format o)"
$a += ""
$a += "== HKCU\Software\Microsoft\Windows\CurrentVersion\Run =="
$a += (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' | Select-Object * -ExcludeProperty PS* | Format-List | Out-String)
$a += "== HKLM\Software\Microsoft\Windows\CurrentVersion\Run =="
$a += (Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' | Select-Object * -ExcludeProperty PS* | Format-List | Out-String)
$a += "== HKLM\Software\WOW6432Node\...\Run =="
$a += (Get-ItemProperty 'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run' | Format-List | Out-String)
$a += "== HKCU RunOnce =="
$a += (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce' | Select-Object * -ExcludeProperty PS* | Format-List | Out-String)
$a += "== Startup folder (user) =="
$a += (Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" -Force | Select-Object Name,Length,LastWriteTime | Format-Table -AutoSize | Out-String)
$a += "== Startup folder (all users) =="
$a += (Get-ChildItem "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup" -Force | Select-Object Name,Length,LastWriteTime | Format-Table -AutoSize | Out-String)
$a += "== Scheduled tasks whose name/action mentions claude =="
$hit = @()
foreach ($t in (Get-ScheduledTask)) {
  $acts = ($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' | '
  if (("$($t.TaskName) $($t.TaskPath) $acts") -match 'claude') { $hit += "$($t.TaskPath)$($t.TaskName) :: $acts" }
}
$a += if ($hit.Count -eq 0) { "NONE (0 tasks matched 'claude' across $((Get-ScheduledTask).Count) tasks)" } else { $hit }
$a += "== Services whose name/displayname/imagepath mentions claude =="
$svc = Get-CimInstance Win32_Service | Where-Object { $_.Name -match 'claude' -or $_.DisplayName -match 'claude' -or $_.PathName -match 'claude' }
$a += if ($svc) { $svc | Select-Object Name,State,StartMode,PathName | Format-List | Out-String } else { "NONE" }
$a += "== Claude Code's own task folder ~/.claude/scheduled-tasks (inert without the binary) =="
$a += (Get-ChildItem 'C:\Users\SCM\.claude\scheduled-tasks' -Directory | Select-Object Name,LastWriteTime | Format-Table -AutoSize | Out-String)
$a += "== Shell profile references to claude =="
$p = @()
foreach ($f in @("$env:USERPROFILE\.bashrc","$env:USERPROFILE\.bash_profile","$env:USERPROFILE\.profile")) {
  if (Test-Path $f) { $m = Select-String -Path $f -Pattern 'claude' -SimpleMatch; if ($m) { $p += "$f :: $($m.Line)" } }
}
$a += if ($p) { $p } else { "NONE in .bashrc/.bash_profile/.profile" }
$a | Set-Content -Path (Join-Path $out '03_autostart_dump.txt') -Encoding UTF8

# ---- C. artifact metadata table (JSON, computed live, no secret values) ----
$arts = @()
$pathDirs = ([Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')) -split ';'
$targets = @(
  'C:\Users\SCM\.local\bin\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e\claude.exe',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe'
)
foreach ($t in $targets) {
  if (Test-Path $t) {
    $f = Get-Item -Force $t
    $dir = Split-Path $t -Parent
    $arts += [pscustomobject]@{
      path = $t
      kind = 'executable'
      size = $f.Length
      sha256 = (Get-FileHash -Algorithm SHA256 -Path $t).Hash
      created_utc = $f.CreationTimeUtc.ToString('o')
      modified_utc = $f.LastWriteTimeUtc.ToString('o')
      on_path = [bool]($pathDirs | Where-Object { $_ -and ($t.ToLower().StartsWith(($_.TrimEnd('\') + '\').ToLower())) })
      dir_other_files = @(Get-ChildItem $dir -File | Where-Object { $_.Name -ne 'claude.exe' }).Count
    }
  }
}
$total = ($arts | Measure-Object -Property size -Sum).Sum
$tbl = [pscustomobject]@{ captured = (Get-Date -Format o); copies = $arts.Count; total_bytes = $total; artifacts = $arts }
$tbl | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $out '04_artifact_table.json') -Encoding UTF8

Write-Output "bundle files written"
Get-ChildItem $out | Select-Object Name,Length | Format-Table -AutoSize | Out-String | Write-Output
