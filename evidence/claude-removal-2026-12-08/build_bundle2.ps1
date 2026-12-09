$ErrorActionPreference='SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-08'

# ---- config / credential metadata (NO contents, NO secret values) ----
$rows = @()
$targets = @(
  'C:\Users\SCM\.claude\.credentials.json',
  'C:\Users\SCM\.claude\.claude.json',
  'C:\Users\SCM\.claude\settings.json',
  'C:\Users\SCM\.claude\settings.local.json',
  'C:\Users\SCM\.claude\.last-update-result.json',
  'C:\Users\SCM\.claude\history.jsonl',
  'C:\Users\SCM\.claude.json',
  'C:\Users\SCM\.claude.json.backup',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\ant-device-registry.json',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\ant-did',
  'C:\Users\SCM\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\buddy-tokens.json',
  'C:\Users\SCM\AppData\Local\claude-cli-nodejs',
  'C:\Users\SCM\AppData\Local\Claude',
  'C:\Users\SCM\AppData\Roaming\Claude'
)
foreach ($t in $targets) {
  if (Test-Path $t) {
    $i = Get-Item -Force $t
    $rows += ("{0} | exists={1} | isDir={2} | size={3} | modified_utc={4} | created_utc={5}" -f $i.FullName, $true, $i.PSIsContainer, $i.Length, $i.LastWriteTimeUtc.ToString('o'), $i.CreationTimeUtc.ToString('o'))
  } else {
    $rows += ("{0} | exists=False" -f $t)
  }
}
$hdr = @()
$hdr += "CONFIG / CREDENTIAL METADATA  captured $(Get-Date -Format o)"
$hdr += "Contents are NOT recorded. Only path, size and timestamps. No secret value was read out."
$hdr += ""
$hdr += $rows
$hdr += ""
$hdr += "== directory totals =="
foreach ($d in @('C:\Users\SCM\.claude','C:\Users\SCM\AppData\Local\Claude-Data','C:\Users\SCM\AppData\Local\claude-cli-nodejs')) {
  if (Test-Path $d) {
    $s = (Get-ChildItem $d -Recurse -File -Force | Measure-Object -Property Length -Sum)
    $hdr += ("{0} | files={1} | bytes={2}" -f $d, $s.Count, $s.Sum)
  }
}
$hdr += ""
$hdr += "== credential state, from the file's own fields (no token values) =="
$c = Get-Content 'C:\Users\SCM\.claude\.credentials.json' -Raw -ErrorAction SilentlyContinue
if ($c) {
  $o = $c | ConvertFrom-Json
  $o.claudeAiOauth.PSObject.Properties | ForEach-Object {
    if ($_.Name -match 'Token|Key|Secret') { "claudeAiOauth.$($_.Name) = <redacted, present>" }
    else { "claudeAiOauth.$($_.Name) = $($_.Value)" }
  }
} else { "credentials file unreadable" }
$hdr | Set-Content -Path (Join-Path $out '07_config_metadata.txt') -Encoding UTF8

# ---- copy small source documents ----
Copy-Item 'C:\Users\SCM\Documents\GitHub\CLAUDE-AUDIT-2026-12-04.md' (Join-Path $out '08_CLAUDE-AUDIT-2026-12-04.md') -Force
# one spawn record showing the live parent chain (2026-12-08 04:38 HST)
$rec = Select-String -Path 'C:\Users\SCM\Documents\GitHub\process-watch-work\spawn-log.jsonl' -Pattern '"parent_image":"claude\.exe"' | Select-Object -Last 3
($rec.Line) | Set-Content -Path (Join-Path $out '09_spawn_records_sample.jsonl') -Encoding UTF8
# resolver code excerpt from the spawner
$lines = @()
$lines += "SPAWNER CODE EXCERPT -- C:\Users\SCM\AppData\Local\Programs\@codebufffreebuff-desktop\resources\orchestrator\orchestrator.js"
$lines += "CLAUDE_RUNTIME_VERSION = 2.1.300 ; managed path = dirname(desktopStatePath)\runtimes\claude\<ver>\win32-x64\claude.exe"
$lines += "desktopStatePath = C:\Users\SCM\.config\freebuff-desktop\state.json (from FREEBUFF_DESKTOP_STATE_PATH)"
$lines += "resolution order: FREEBUFF_CLAUDE_PATH -> installedManagedClaudeExecutable() -> installedClaudeCandidates() (PATH dirs, ~/.local/bin) filtered to version 2.1.300"
$lines += "spawn: Claude Agent SDK spawnClaudeCodeProcess, option pathToClaudeCodeExecutable = resolved path"
$lines += "provider gate: connectedNow() returns Boolean(status.claudeCode); credentials from POST /claude-code/access"
$lines += ""
$lines += (Get-Content (Join-Path $out '05_spawner_resolver_excerpt.js') -ErrorAction SilentlyContinue)
$lines | Set-Content -Path (Join-Path $out '05_spawner_excerpt.txt') -Encoding UTF8
Remove-Item (Join-Path $out '05_spawner_resolver_excerpt.js') -Force -ErrorAction SilentlyContinue

"written"
