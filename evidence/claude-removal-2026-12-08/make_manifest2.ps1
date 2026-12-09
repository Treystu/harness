$ErrorActionPreference='SilentlyContinue'
$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-08'
$m = Join-Path $out 'MANIFEST-FINAL.md'
$L = @()

$L += "# Claude Code removal - Adam - final evidence bundle"
$L += ""
$L += "| | |"
$L += "|---|---|"
$L += "| Request | FB-REQ 21, A6 of the commission I was given (the #1064 body numbers the claude.exe receipts **A8**) |"
$L += "| Surfaces | Treystu/harness#1064 (filing), #1060 (claude removal + disarm commissions), #1056 (oversight seat) |"
$L += "| Host | Adam, Windows 11, user SCM |"
$L += "| Authorisation | Lucas, 2026-12-08 12:34 HST: 'claude code remove asap, full authorization' |"
$L += "| Capture window | 2026-12-08 12:35 HST to end of the 10-minute read-back |"
$L += "| Bundle | ``$out`` |"
$L += "| Manifest (pre-deletion, frozen) | MANIFEST.md, sha256 86CD797364CCB4D161477CEDB70EB79F4914DFD3C55EDB296F2A92EC7E34D31A |"
$L += ""
$L += "## Copies of claude.exe found and removed (7 files, 1,843,898,976 bytes)"
$L += ""
$L += "| # | Path | Bytes | SHA256 | On PATH | Read-back |"
$L += "|---|---|---|---|---|---|"
$L += "| 1 | C:\Users\SCM\.local\bin\claude.exe | 270,863,520 | 56810A111C01DCD218B42727C23FD8763BE42320038B1ADCAC93CF599FAC2DE2 | yes | gone, Test-Path False, 'File Not Found' |"
$L += "| 2 | ...\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.299\f0584be0fbaf\claude.exe | 269,231,264 | 295B49EC092F31A7DE9C6FF286D9D8F120A4F029B9AD9A5AC0B12C35CBF4DF2B | no | gone, 'File Not Found' |"
$L += "| 3 | ...\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.304\aed62990b91e\claude.exe | 293,227,168 | 019E5174D5D954585EDB1A946FE280E44A973050B4897034ADF0E16306F85FDD | no | gone, 'File Not Found' |"
$L += "| 4 | C:\Users\SCM\.config\freebuff-desktop\runtimes\claude\2.1.280\win32-x64\claude.exe | 237,100,192 | 0E4195524B73EB77EFBDF3E2B36DE5322A29F0CA575DFD2D9B4F946B1D425469 | no | gone, 'system cannot find the path' |"
$L += "| 5 | C:\Users\SCM\.local\share\claude\versions\2.1.289 | 249,522,848 | BCC6D9117AEC30AD9414490302A25414359C871F5647E32E49B055C92BF84E0B | no | gone |"
$L += "| 6 | C:\Users\SCM\.local\share\claude\versions\2.1.290 | 253,090,464 | 467D3DFF9D6BBB26AB765284490A200DD713EE5778C55662007240E7E86386B2 | no | gone |"
$L += "| 7 | C:\Users\SCM\.local\share\claude\versions\2.1.300 | 270,863,520 | 56810A111C01DCD218B42727C23FD8763BE42320038B1ADCAC93CF599FAC2DE2 | no | gone |"
$L += ""
$L += "Copies 5-7 are extensionless files in Claude Code's native version store. An inventory filtered on 'claude*' and '*.exe' misses them; the #1064 A8 receipt named the store, and it was checked again on that pointer."
$L += ""
$L += "## Directories removed because they held nothing else"
$L += ""
$L += "- ``.config\freebuff-desktop\runtimes\claude`` and all of its version subdirectories"
$L += "- ``.local\share\claude\versions``, then ``.local\share\claude``"
$L += "- Kept, because they hold sidecar files and not only the binary: ``Claude-Data\...\claude-code\2.1.299\f0584be0fbaf`` and ``...\2.1.304\aed62990b91e`` each still hold ``.payload`` and ``.verified``; ``.local\bin`` still holds 14 other tools."
$L += ""
$L += "## The spawner, named"
$L += ""
$L += "**Freebuff Desktop's Claude Code provider.** The orchestrator process (``bun.exe ... orchestrator-loader.mjs``, child of ``Freebuff.exe``) resolves a claude executable and launches it through the Claude Agent SDK's ``spawnClaudeCodeProcess`` with ``pathToClaudeCodeExecutable`` set. Resolution order: ``FREEBUFF_CLAUDE_PATH``, then the Freebuff-managed runtime (``.config\freebuff-desktop\runtimes\claude\2.1.300\win32-x64\claude.exe``, absent), then PATH and ``~/.local/bin`` filtered to version 2.1.300. The provider gate is ``status.claudeCode``, credentials from ``POST /claude-code/access``. This is a product setting in the Freebuff Desktop app, not a file I can edit on Lucas's behalf."
$L += ""
$L += "## What was NOT deleted, and why"
$L += ""
$L += "- ``~/.claude`` (4,059 files, 759,684,169 B), ``~/.claude.json``, ``.credentials.json``, ``Claude-Data``, ``claude-cli-nodejs``: configuration and history, not program copies. The deletion list in the commission did not include them. Already preserved to the evidence lane by the 2026-12-04 audit."
$L += "- The credential is dead: ``expiresAt: 0``, ``accessToken`` and ``refreshToken`` are zero-length strings. Nothing live to revoke."
$L += "- ``.local\bin`` stays on PATH: it holds gh, jq, python3, entire, agy and other tools. Removing the entry would break them. Only claude.exe was removed from it."
$L += ""
$L += "## Files in this bundle"
$L += ""
$L += "| File | Bytes | SHA256 |"
$L += "|---|---|---|"
$all = Get-ChildItem $out -Recurse -File | Where-Object { $_.Name -ne 'MANIFEST-FINAL.md' } | Sort-Object FullName
foreach ($f in $all) {
  $rel = $f.FullName.Substring($out.Length + 1)
  $h = (Get-FileHash -Algorithm SHA256 -Path $f.FullName).Hash
  $L += ("| {0} | {1} | {2} |" -f $rel, $f.Length, $h)
}
$L | Set-Content -Path $m -Encoding UTF8
$mh = (Get-FileHash -Algorithm SHA256 -Path $m).Hash
"MANIFEST-FINAL: $m"
"MANIFEST-FINAL_SHA256: $mh"
"MANIFEST-FINAL_BYTES: " + (Get-Item $m).Length
"files covered: " + $all.Count
$mh | Set-Content -Path (Join-Path $out 'MANIFEST-FINAL.sha256.txt') -Encoding UTF8
