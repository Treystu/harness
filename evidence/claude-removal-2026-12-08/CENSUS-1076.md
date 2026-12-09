# FB-REQ 30 / #1076 — CENSUS 1 (identity-first, whole system) — filed BEFORE any removal

- Host: ADAM, Windows 11, user `SCM`, one fixed volume `C:`.
- Run: 2026-12-09T07:22:35Z to 07:26:35Z (240.5 s), PowerShell 5.1.26100.10068.
- Script: `census.ps1` (in this bundle). Raw output: `census-1076/` (7 files).
- Scope: every path on `C:` whose name starts with `claude` or `.claude`, with `-Force` (hidden and system included) and reparse points excluded, plus each named surface: install dirs, managed runtime, version store, config, cache, credentials, credentials manager, PATH, npm globals, registry, services, scheduled tasks, Startup, Appx, processes.
- Nothing was removed before this note.

## Result in one line

**0 Claude Code binaries. 0 runtime copies. 0 install dirs. 0 config files. 0 credentials. 1 cache remnant: 376 empty probe directories in `%TEMP%\claude`. 643 unique name matches, every one classified below.**

## Surface by surface

| Surface | Check | Result |
|---|---|---|
| Whole `C:` walk | names `claude*` and `.claude*`, `-Force`, no reparse points | 642 + 192 raw hits, **643 unique paths** = 247 dirs + 396 files |
| Binary identity | names matching `^(claude|claude-code)(.exe/.cmd/.bat/.ps1/.js/.vbs/.msi)$` | **0** |
| Any executable among hits | extension `.exe .dll .msi .node .cmd .bat .ps1` | **0** |
| Freebuff Desktop managed runtime | `%LOCALAPPDATA%\Programs\@codebufffreebuff-desktop\resources\runtimes` | **absent** (no `claude` tree; desktop install itself intact) |
| Freebuff state runtimes | `C:\Users\SCM\.config\freebuff-desktop\runtimes` | holds `codex` and `harness-mcp` only — **no `claude`** |
| CLI version store | `C:\Users\SCM\.local\share\claude\versions` | **absent** |
| PATH bin | `C:\Users\SCM\.local\bin` (the only claude PATH entry that ever existed) | **no claude file** |
| User config | `~\.claude`, `~\.claude.json`, `.claude.json.backup`, `.claude\.credentials.json` | **all absent** |
| Desktop data | `AppData\Local\Claude-Data`, `claude-cli-nodejs`, `Local\Claude`, `Roaming\Claude` | **all absent** |
| npm globals | `%APPDATA%\npm\node_modules` + `npm ls -g` | 8 packages: copilot, higgsfield, bailian, freebuff, jq, npm, repomix, wrangler — **no `@anthropic-ai`** |
| Registry | uninstall keys (HKLM, HKCU, WOW6432), Run/RunOnce, App Paths, Software keys | **0 matches** |
| Services | name, display name or path | **0** |
| Scheduled tasks | name or action | **0** |
| Startup folders | both | `desktop.ini` and `Omada Viz.lnk` only (not touched) |
| Appx | name or publisher anthropic | **0** |
| Running processes | name `claude` / `anthropic` | **0** |
| Credential Manager | `cmdkey /list` for claude or anthropic | **0 entries** |

## The one in-class artifact — to be removed (item 1)

`C:\Users\SCM\AppData\Local\Temp\claude`

- 376 subdirectories `fswatch-probe-XXXXXX`, each with one file `probe` of 1 byte.
- Total **376 bytes** in **376 files**.
- First 2026-12-05T14:19:05-10:00, last 2026-12-08T12:47:33-10:00 (the minute the last `claude.exe` was removed).
- Identity: Claude Code file-watch probe temp dirs. Not in a git tree, not owned by another app, not on PATH, not referenced by any task or key.

Removal receipt will follow on this issue, then census 2.

## Out of class — reported, NOT removed (fence)

1. `C:\ProgramData\Claude\Logs\cowork-service.log` — 1,164,392 B, 2026-10-29. Claude **Desktop** cowork service log. Not Claude Code.
2. `C:\Users\SCM\AppData\Roaming\ai.opencode.desktop\claude` — empty dir with `locks\`. Opencode desktop's own data dir.
3. Four `@anthropic-ai` trees, all libraries, **no `claude-code` package**:
   - `C:\Users\SCM\.dsh\profiles\node_modules\@anthropic-ai\sdk`
   - `C:\Users\SCM\AppData\Roaming\kimi-desktop\daimon-bundle\app\daimon\node_modules\@anthropic-ai\sdk`
   - `C:\Users\SCM\Documents\antigravity\calm-rutherford\prime-agent\node_modules\@anthropic-ai\{sdk,sandbox-runtime}`
   - `…\prime-agent\packages\coding-agent\node_modules\@anthropic-ai\sdk`
4. **135 directories named `.claude`** — project config inside git working trees: `Documents\GitHub\*`, `~\.harness\worktrees\*` (23), `~\.freebuff\worktrees\*` (11), `Harness-install\*` (5), `Desktop\test\Harness\*` (8), 8 Temp audit clones (`ci-card-root`, `csaudit`, `harness-audit`, `harness-precure`, `jev1038-evidence` ×2, `maincheck`, `pin-a16`, `pin-d12`), plus `node_modules\resolve\.claude` and `node_modules\socks\.claude` test fixtures, `BugBounty\targets\mlflow\.claude`, `Downloads\civicscope…\.claude`. Removing any one changes a repo tree, which the fence forbids (“do not change any repo code”).
5. `C:\$Recycle.Bin\S-1-5-21-…-1005\$R5B695L` — 186 MB recycled checkout that contains `CLAUDE.md`, `docs\claude-context.md` and a `.claude` dir. Lucas's recycle bin; not emptied.
6. `C:\Users\SCM\Documents\GitHub\claude-evidence-wt\claude-preservation` — the preserved evidence tree (claude-projects.tar.gz parts, `.claude.json` copies, plugins marketplace). Kept as evidence by the owner's earlier call.
7. Pure text name hits: 61 unique `CLAUDE.md`, `claude-context.md`, seat-prompt markdown, `.claudeignore`. Documents, not software.

## Honest limits

- Identity is by name plus, for every candidate, size, SHA256, version resource and signature. A renamed binary with no “claude” in its filename would not be caught by this walk. No such file is known: the spawner path is gone and no process exists.
- “Zero” in census 2 means zero on every surface in the table above, with no new hit.

This note is filed before any removal, as control (1) of the issue requires.
