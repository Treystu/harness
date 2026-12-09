$ErrorActionPreference='SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-08'
$m = Join-Path $out 'MANIFEST.md'
$lines = @()
$lines += "# Claude Code removal evidence bundle - Adam"
$lines += ""
$lines += "- Bundle: ``$out``"
$lines += "- Request: FB-REQ 21 item A6, Treystu/harness#1064"
$lines += "- Host: ADAM (Windows 11), user SCM"
$lines += "- Authorisation: Lucas, 2026-12-08 12:34 HST"
$lines += "- Evidence captured: 2026-12-08 12:35 - 12:50 HST"
$lines += "- Manifest written: " + (Get-Date -Format o)
$lines += ""
$lines += "## What is in this bundle"
$lines += ""
$lines += "| File | What it holds |"
$lines += "|---|---|"
$lines += "| 00_collect.log | Full collection log (UTF-16), all sections |"
$lines += "| 00_collect.utf8.log | Same log in UTF-8 |"
$lines += "| 01_exec_counts.txt | Distinct claude.exe executions from the live watcher log |"
$lines += "| 02_PATH_export.txt | Machine and user PATH, entry by entry, plus the raw registry value |"
$lines += "| 03_autostart_dump.txt | Run keys, RunOnce, Startup folders, 230 scheduled tasks, services, shell profiles |"
$lines += "| 04_artifact_table.json | Every claude.exe copy: path, size, sha256, timestamps, on PATH, sibling files |"
$lines += "| 05_spawner_excerpt.txt | Resolver and spawn code from the Freebuff Desktop orchestrator |"
$lines += "| 06_runtime_state.txt | Freebuff state path, managed runtime check, claude.exe under AppData |"
$lines += "| 07_config_metadata.txt | Config and credential files: path, size, timestamps only. No secret values |"
$lines += "| 08_CLAUDE-AUDIT-2026-12-04.md | Prior audit, source of the earlier figures |"
$lines += "| 09_spawn_records_sample.jsonl | Three live spawn records with the full parent chain |"
$lines += "| collect.ps1, count_execs.py, build_bundle.ps1, build_bundle2.ps1, check_state.ps1, make_manifest.ps1 | The scripts that made this bundle, so it can be reproduced |"
$lines += ""
$lines += "## Headline findings, verified on this machine"
$lines += ""
$lines += "1. Four copies of claude.exe were found, not three. Total 1,070,422,144 bytes, not 1,044,340,352."
$lines += "2. The spawner is the Freebuff Desktop Claude Code provider. The orchestrator (bun.exe, child of Freebuff.exe) resolves claude.exe and spawns it through the Claude Agent SDK. Probe ``claude.exe auth status --json`` ran on a 30-90 s cadence. The last one before removal was 2026-12-08T12:43:57 HST."
$lines += "3. No Run key, Startup item, scheduled task or service references claude. There was no autostart surface to remove."
$lines += "4. The single PATH entry is ``C:\Users\SCM\.local\bin``, a directory that holds 14 other tools. Removing the entry would break them, so the entry stays and only claude.exe was removed from it."
$lines += "5. The credential is dead: ``expiresAt: 0``, accessToken and refreshToken are empty strings. Nothing live to revoke."
$lines += ""
$lines += "## File hashes"
$lines += ""
$lines += "| File | Bytes | SHA256 |"
$lines += "|---|---|---|"
Get-ChildItem $out -File | Where-Object { $_.Name -ne 'MANIFEST.md' } | Sort-Object Name | ForEach-Object {
  $h = (Get-FileHash -Algorithm SHA256 -Path $_.FullName).Hash
  $lines += ("| {0} | {1} | {2} |" -f $_.Name, $_.Length, $h)
}
$lines | Set-Content -Path $m -Encoding UTF8
$mh = (Get-FileHash -Algorithm SHA256 -Path $m).Hash
"MANIFEST: $m"
"MANIFEST_SHA256: $mh"
"MANIFEST_BYTES: " + (Get-Item $m).Length
$mh | Set-Content -Path (Join-Path $out 'MANIFEST.sha256.txt') -Encoding UTF8
