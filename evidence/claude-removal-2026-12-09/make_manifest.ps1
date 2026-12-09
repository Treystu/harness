$ErrorActionPreference = 'SilentlyContinue'
$root = 'C:\Users\SCM\evidence\claude-removal-2026-12-09'
$mdir = Join-Path $root 'manifests'
New-Item -ItemType Directory -Force -Path $mdir | Out-Null

# path, label, restore vector
$targets = @(
  @{ p = 'C:\Users\SCM\.claude';                                    label = 'user-claude-dir';   restore = 'Claude Code CLI recreates it on first run (settings, history, credentials). No installer present; recreatable only by re-running an installer or reverting this deletion.' },
  @{ p = 'C:\Users\SCM\.claude.json';                               label = 'user-claude-json';  restore = 'Claude Code CLI writes it on first run.' },
  @{ p = 'C:\Users\SCM\AppData\Local\Claude-Data';                  label = 'claude-data';       restore = 'Written by Claude Code / Claude desktop runtime; recreated on next run of any Claude binary.' },
  @{ p = 'C:\Users\SCM\AppData\Local\Claude';                       label = 'claude-desktop-logs'; restore = 'Claude desktop app log folder; recreated when the Claude desktop app starts.' },
  @{ p = 'C:\Users\SCM\AppData\Local\Claude-3p';                    label = 'claude-3p';         restore = 'Empty shell of a Claude third-party profile; recreated when a Claude client starts.' },
  @{ p = 'C:\Users\SCM\AppData\Local\claude-cli-nodejs';            label = 'claude-cli-nodejs'; restore = 'Node CLI cache for claude, recreated by the npm claude launcher on next run.' }
)

$index = New-Object System.Collections.ArrayList
[void]$index.Add("# MANIFEST - Claude artifacts removed 2026-12-08 (HST)")
[void]$index.Add("")
[void]$index.Add("Host: ADAM  User: SCM  Written: $((Get-Date).ToString('o'))")
[void]$index.Add("Frozen BEFORE deletion. Every sha256 below was computed from the live file.")
[void]$index.Add("")

foreach ($t in $targets) {
  $p = $t.p
  Write-Host "hashing $p ..."
  $rows = New-Object System.Collections.ArrayList
  if (Test-Path -LiteralPath $p) {
    $item = Get-Item -LiteralPath $p -Force
    if ($item.PSIsContainer) {
      $files = Get-ChildItem -LiteralPath $p -Recurse -Force -File -ErrorAction SilentlyContinue
      foreach ($f in $files) {
        $h = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256 -ErrorAction SilentlyContinue).Hash
        [void]$rows.Add([pscustomobject]@{
          path = $f.FullName; size = $f.Length;
          created = $f.CreationTime.ToString('o'); modified = $f.LastWriteTime.ToString('o');
          sha256 = $h
        })
      }
      $exists = 'DIR'; $created = $item.CreationTime.ToString('o'); $modified = $item.LastWriteTime.ToString('o')
    } else {
      $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256 -ErrorAction SilentlyContinue).Hash
      [void]$rows.Add([pscustomobject]@{
        path = $p; size = $item.Length;
        created = $item.CreationTime.ToString('o'); modified = $item.LastWriteTime.ToString('o');
        sha256 = $h
      })
      $exists = 'FILE'; $created = $item.CreationTime.ToString('o'); $modified = $item.LastWriteTime.ToString('o')
    }
  } else {
    $exists = 'ABSENT-ALREADY'; $created = ''; $modified = ''
  }

  $total = ($rows | Measure-Object -Property size -Sum).Sum
  if (-not $total) { $total = 0 }
  $count = $rows.Count

  $obj = [pscustomobject]@{
    target = $p; label = $t.label; kind = $exists;
    created = $created; modified = $modified;
    fileCount = $count; totalBytes = $total;
    restoreVector = $t.restore;
    files = $rows
  }
  $json = Join-Path $mdir ($t.label + '.json')
  $obj | ConvertTo-Json -Depth 6 | Out-File -FilePath $json -Encoding utf8

  # aggregate hash over the sorted record lines
  $lines = $rows | Sort-Object path | ForEach-Object { "$($_.path)|$($_.size)|$($_.modified)|$($_.sha256)" }
  $joined = ($lines -join "`n")
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $agg = ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($joined)) | ForEach-Object { $_.ToString('x2') }) -join ''

  [void]$index.Add("## $($t.label)")
  [void]$index.Add("")
  [void]$index.Add("- Path: ``$p``")
  [void]$index.Add("- Kind at census: $exists")
  [void]$index.Add("- Created: $created")
  [void]$index.Add("- Modified: $modified")
  [void]$index.Add("- Files: $count")
  [void]$index.Add("- Total bytes: $total")
  [void]$index.Add("- Aggregate sha256 of the per-file record list: ``$agg``")
  [void]$index.Add("- Per-file manifest: ``manifests/$($t.label).json``")
  [void]$index.Add("- Restore vector: $($t.restore)")
  [void]$index.Add("")

  Write-Host ("  {0} files, {1} bytes, agg {2}" -f $count, $total, $agg)
}

[void]$index.Add("## Totals")
[void]$index.Add("")
$allBytes = 0; $allFiles = 0
foreach ($t in $targets) {
  $j = Get-Content -LiteralPath (Join-Path $mdir ($t.label + '.json')) -Raw | ConvertFrom-Json
  $allBytes += [int64]$j.totalBytes; $allFiles += [int]$j.fileCount
}
[void]$index.Add("- Targets: $($targets.Count)")
[void]$index.Add("- Files total: $allFiles")
[void]$index.Add("- Bytes total: $allBytes")
[void]$index.Add("")
[void]$index.Add("No credential value is recorded here. Only path, size, timestamps and sha256.")

$indexPath = Join-Path $root 'MANIFEST.md'
$index -join "`r`n" | Out-File -FilePath $indexPath -Encoding utf8
Write-Host "INDEX written: $indexPath"
Write-Host "TOTAL FILES=$allFiles BYTES=$allBytes"
