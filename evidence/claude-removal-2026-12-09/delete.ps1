$ErrorActionPreference = 'SilentlyContinue'
$root = 'C:\Users\SCM\evidence\claude-removal-2026-12-09'
$logPath = Join-Path $root 'delete_log.txt'
$lines = New-Object System.Collections.ArrayList
function W([string]$s) { [void]$lines.Add($s); Write-Host $s }

W "DELETE RUN $(Get-Date -Format o)"

$targets = @(
  'C:\Users\SCM\.claude',
  'C:\Users\SCM\.claude.json',
  'C:\Users\SCM\.claude.json.backup',
  'C:\Users\SCM\.claude.json.bak-20261022-mcp',
  'C:\Users\SCM\AppData\Local\Claude-Data',
  'C:\Users\SCM\AppData\Local\Claude',
  'C:\Users\SCM\AppData\Local\Claude-3p',
  'C:\Users\SCM\AppData\Local\claude-cli-nodejs',
  'C:\Users\Public\.claude.json'
)

foreach ($p in $targets) {
  if (-not (Test-Path -LiteralPath $p)) { W "SKIP (absent) $p"; continue }
  $sz = 0; $n = 0
  $it = Get-Item -LiteralPath $p -Force
  if ($it.PSIsContainer) {
    $m = Get-ChildItem -LiteralPath $p -Recurse -Force -File | Measure-Object -Property Length -Sum
    $sz = $m.Sum; $n = $m.Count
  } else { $sz = $it.Length; $n = 1 }
  $ok = $false
  for ($i = 1; $i -le 4; $i++) {
    Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath $p)) { $ok = $true; break }
    Start-Sleep -Milliseconds 400
  }
  $still = Test-Path -LiteralPath $p
  W ("{0}  path={1}  files={2}  bytes={3}  attempt-deleted={4}  stillPresent={5}" -f $(if ($ok) {'DELETED'} else {'FAILED'}), $p, $n, $sz, $ok, $still)
  if ($still) {
    # list what survived so the report is exact
    Get-ChildItem -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue | Select-Object -First 20 | ForEach-Object { W ("   LEFT " + $_.FullName) }
  }
}

# remove the now-empty claude runtime parent, only if empty
foreach ($d in @('C:\Users\SCM\.config\freebuff-desktop\runtimes\claude','C:\Users\SCM\.local\share\claude')) {
  if (Test-Path -LiteralPath $d) {
    $c = (Get-ChildItem -LiteralPath $d -Recurse -Force | Measure-Object).Count
    if ($c -eq 0) { Remove-Item -LiteralPath $d -Force -Recurse; W "REMOVED empty dir $d" } else { W "KEPT non-empty $d ($c entries)" }
  }
}

W "DELETE END $(Get-Date -Format o)"
$lines -join "`r`n" | Out-File -FilePath $logPath -Encoding utf8
Write-Host "log: $logPath"
