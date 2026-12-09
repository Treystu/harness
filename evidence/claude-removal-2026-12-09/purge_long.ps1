$ErrorActionPreference = 'SilentlyContinue'
$root = 'C:\Users\SCM\evidence\claude-removal-2026-12-09'
$logPath = Join-Path $root 'delete_log_longpath.txt'
$lines = New-Object System.Collections.ArrayList
function W([string]$s) { [void]$lines.Add($s); Write-Host $s }

$empty = Join-Path $env:TEMP ('empty-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $empty | Out-Null

W "LONG-PATH PURGE $(Get-Date -Format o)"

$targets = @(
  'C:\Users\SCM\AppData\Local\Claude-Data',
  'C:\Users\SCM\AppData\Local\claude-cli-nodejs',
  'C:\Users\SCM\.claude',
  'C:\Users\SCM\AppData\Local\Claude'
)

foreach ($p in $targets) {
  if (-not (Test-Path -LiteralPath $p)) { W "SKIP (absent) $p"; continue }
  $before = (Get-ChildItem -LiteralPath $p -Recurse -Force -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum)
  W ("PURGE {0}  files={1}  bytes={2}" -f $p, $before.Count, $before.Sum)
  $rc = & robocopy $empty $p /MIR /R:1 /W:1 /NFL /NDL /NJH /NJS /NC /NS /NP 2>&1
  W ("  robocopy exit {0}" -f $LASTEXITCODE)
  Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue
  $still = Test-Path -LiteralPath $p
  W ("  stillPresent={0}" -f $still)
  if ($still) {
    Get-ChildItem -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue | Select-Object -First 10 | ForEach-Object { W ("   LEFT " + $_.FullName) }
  }
}

Remove-Item -LiteralPath $empty -Force -Recurse -ErrorAction SilentlyContinue
W "END $(Get-Date -Format o)"
$lines -join "`r`n" | Out-File -FilePath $logPath -Encoding utf8
Write-Host "log: $logPath"
