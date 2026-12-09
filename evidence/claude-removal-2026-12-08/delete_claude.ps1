$ErrorActionPreference='SilentlyContinue'
$log = 'C:\Users\SCM\evidence\claude-removal-2026-12-08\readback\10_delete_log.txt'
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
function W($t) { $t | Tee-Object -FilePath $log -Append }

W "=== DELETE START $(Get-Date -Format o) ==="
W "elevation check: running as admin = " + ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# 1. stop any running claude.exe
$p = Get-Process -Name claude -ErrorAction SilentlyContinue
if ($p) {
  foreach ($x in $p) { W ("STOP pid={0} path={1}" -f $x.Id, $x.Path); Stop-Process -Id $x.Id -Force }
  Start-Sleep -Seconds 2
} else { W "STOP: no claude.exe process was running at delete time" }

$targets = @(
  'C:\Users\SCM\.local\bin\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf\claude.exe',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e\claude.exe',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe'
)

foreach ($t in $targets) {
  $ok = $false
  for ($i = 1; $i -le 5; $i++) {
    if (-not (Test-Path $t)) { $ok = $true; W ("DELETE {0} -> not present before attempt {1}" -f $t, $i); break }
    Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path $t)) { $ok = $true; W ("DELETE {0} -> removed on attempt {1}" -f $t, $i); break }
    W ("DELETE {0} -> attempt {1} failed: {2}" -f $t, $i, $Error[0].Exception.Message)
    Start-Sleep -Seconds 2
  }
  if (-not $ok) { W ("DELETE {0} -> STILL PRESENT" -f $t) }
}

# sidecar marker files next to the freebuff managed runtime copy
foreach ($f in @(
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe.verified.json'
)) { if (Test-Path $f) { Remove-Item -LiteralPath $f -Force; W "DELETE sidecar $f -> removed" } }

# 2. remove directories that are now empty (and only those)
$dirs = @(
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.300\win32-x64',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.300',
  'C:\Users\SCM\.config\freebuff-desktop\runtimes\claude'
)
foreach ($d in $dirs) {
  if (Test-Path $d) {
    $left = @(Get-ChildItem -LiteralPath $d -Force)
    if ($left.Count -eq 0) { Remove-Item -LiteralPath $d -Force; W "RMDIR $d -> empty, removed" }
    else { W ("RMDIR {0} -> KEPT, it holds {1} item(s): {2}" -f $d, $left.Count, (($left | ForEach-Object { $_.Name }) -join ', ')) }
  } else { W "RMDIR $d -> already absent" }
}

# 3. PATH: .local\bin holds other tools, so it stays. Confirm it still exists.
W "PATH: 'C:\Users\SCM\.local\bin' is the only claude-related entry. It is a shared tool directory, kept."
W "PATH: other files now in that directory: " + ((Get-ChildItem 'C:\Users\SCM\.local\bin' -Force | ForEach-Object { $_.Name }) -join ', ')

W "=== DELETE END $(Get-Date -Format o) ==="
W "NOTE for the 10-minute window: Freebuff Desktop may re-download a managed runtime to C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.300\win32-x64\claude.exe if its Claude Code provider is still on. That download is the respawn to test for."
