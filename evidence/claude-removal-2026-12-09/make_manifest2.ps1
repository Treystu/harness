$ErrorActionPreference = 'SilentlyContinue'
$root = 'C:\Users\SCM\evidence\claude-removal-2026-12-09'
$mdir = Join-Path $root 'manifests'
New-Item -ItemType Directory -Force -Path $mdir | Out-Null

$targets = @(
  @{ p = 'C:\Users\SCM\.claude.json.backup';          label = 'user-claude-json-backup' },
  @{ p = 'C:\Users\SCM\.claude.json.bak-20261022-mcp'; label = 'user-claude-json-bak-mcp' },
  @{ p = 'C:\Users\Public\.claude.json';             label = 'public-claude-json' }
)

$index = New-Object System.Collections.ArrayList
[void]$index.Add("# MANIFEST part 2 - stray Claude config copies")
[void]$index.Add("")
[void]$index.Add("Written: $((Get-Date).ToString('o'))  BEFORE deletion.")
[void]$index.Add("Restore vector for all three: Claude Code CLI writes its config on first run; the backups are manual copies and are not recreated automatically.")
[void]$index.Add("")

foreach ($t in $targets) {
  $p = $t.p
  if (-not (Test-Path -LiteralPath $p)) { [void]$index.Add("- ``$p`` : ABSENT"); continue }
  $i = Get-Item -LiteralPath $p -Force
  $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash
  $obj = [pscustomobject]@{
    target = $p; label = $t.label; kind = if ($i.PSIsContainer) {'DIR'} else {'FILE'}
    size = if ($i.PSIsContainer) { (Get-ChildItem -LiteralPath $p -Recurse -Force -File | Measure-Object -Property Length -Sum).Sum } else { $i.Length }
    created = $i.CreationTime.ToString('o'); modified = $i.LastWriteTime.ToString('o'); sha256 = $h
  }
  $obj | ConvertTo-Json | Out-File -FilePath (Join-Path $mdir ($t.label + '.json')) -Encoding utf8
  [void]$index.Add("- Path: ``$p``")
  [void]$index.Add("- Kind: $($obj.kind)  Size: $($obj.size) bytes")
  [void]$index.Add("- Created: $($obj.created)")
  [void]$index.Add("- Modified: $($obj.modified)")
  [void]$index.Add("- sha256: ``$h``")
  [void]$index.Add("")
  Write-Host "$p $($obj.size) $h"
}

$indexPath = Join-Path $root 'MANIFEST-part2.md'
$index -join "`r`n" | Out-File -FilePath $indexPath -Encoding utf8
Write-Host "written $indexPath"
