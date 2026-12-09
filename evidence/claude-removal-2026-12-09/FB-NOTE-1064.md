## FB-NOTE — A6 repeat: Claude removed from Adam, second pass (2026-12-08 16:37 HST)

Order: Lucas, 2026-12-08 16:37 HST — "I want claude deleted from the local workstation". Full authorization restated. This runs on top of the first pass (16:37 → 17:10 HST earlier today, #1064 c.7534221978).

### 1. Census, taken before any deletion

Host ADAM, user SCM. Post-first-pass state, read-only at 16:38 HST.

| Path | Kind | Size (B) | Files | Created |
|---|---|---|---|---|
| `C:\Users\SCM\.claude` | dir | 759,684,169 | 4,059 | 2026-07-01 10:09 |
| `C:\Users\SCM\.claude.json` | file | 90,209 | 1 | 2026-10-22 06:58 |
| `C:\Users\SCM\.claude.json.backup` | file | 90,610 | 1 | 2026-10-22 |
| `C:\Users\SCM\.claude.json.bak-20261022-mcp` | file | 90,179 | 1 | 2026-10-22 |
| `C:\Users\SCM\AppData\Local\Claude-Data` | dir | 227,334,714 | 1,827 | 2026-08-18 14:26 |
| `C:\Users\SCM\AppData\Local\Claude` | dir | 45,984,560 | 14 (logs only) | 2026-08-21 21:22 |
| `C:\Users\SCM\AppData\Local\Claude-3p` | dir | 0 | 0 | 2026-07-01 10:08 |
| `C:\Users\SCM\AppData\Local\claude-cli-nodejs` | dir | 430,941 | 226 | 2026-07-05 12:26 |
| `C:\Users\Public\.claude.json` | file | 38 | 1 | — |

**Did any claude.exe return? No.** All seven binaries from the first pass are still absent, including Freebuff's managed runtime `…\.config\freebuff-desktop\runtimes\claude\2.1.300\win32-x64\claude.exe`. The `runtimes` folder now holds only `codex` and `harness-mcp`.

Also checked and absent: `%APPDATA%\Claude`, `%APPDATA%\claude-code`, `%LOCALAPPDATA%\Programs\claude*`, `%LOCALAPPDATA%\AnthropicClaude`, `.local\share\claude`, `.claude\local`, `.claude\versions`. No Uninstall registry entry for Claude or Anthropic. No npm/bun global `@anthropic-ai/claude-code` (npm globals: @github, @google, @higgsfield, bailian-cli, freebuff, node-jq, npm, repomix, wrangler).

Whole-drive scan of `C:\` for `claude*` before deletion: 432 files, **0 of them `.exe`**. 3.58 minutes.

### 2. Manifest, frozen before deletion

`C:\Users\SCM\evidence\claude-removal-2026-12-09\`

- `MANIFEST.md` — 6 targets, 6,127 files, 1,033,524,593 B, per-path sha256 aggregate + restore vector.
  sha256 **`C2F32559AFC1FDE70B355585FD02466AB15329EB78EBA371E730B748F5F97BA2`**
- `MANIFEST-part2.md` — the three stray `.claude.json` copies.
  sha256 **`EB0818C793FED5BA89F2665B84FC74AFA61FFAED9F4E9F089B32B910B30C46A0`**
- `manifests/*.json` — per-file path, size, created, modified, sha256 for every one of the 6,127 files.
- `MANIFEST.sha256.txt` — both hashes as written.

No credential value is in the bundle. Path, size, timestamps, sha256 only.

### 3. Deleted

**1,033,705,420 bytes / 6,130 files** across 9 paths, all read back absent:

| Path | Files | Bytes |
|---|---|---|
| `.claude` | 4,059 | 759,684,169 |
| `.claude.json` | 1 | 90,209 |
| `.claude.json.backup` | 1 | 90,610 |
| `.claude.json.bak-20261022-mcp` | 1 | 90,179 |
| `AppData\Local\Claude-Data` | 1,827 | 227,334,714 |
| `AppData\Local\Claude` | 14 | 45,984,560 |
| `AppData\Local\Claude-3p` | 0 | 0 |
| `AppData\Local\claude-cli-nodejs` | 226 | 430,941 |
| `Public\.claude.json` | 1 | 38 |

Three paths (`.claude`, `Claude-Data`, `claude-cli-nodejs`) first refused removal on the 260-character path limit. They were cleared with a robocopy mirror from an empty folder, then removed. Logs: `delete_log.txt`, `delete_log_longpath.txt`.

With the first pass, the two runs remove **2,877,604,396 bytes** of Claude Code from this machine.

### 4. Disabled startup entries

**None existed, so none were disabled.** 227 scheduled tasks scanned — none reference claude. Services — none. HKCU/HKLM Run and RunOnce — no claude value. Startup folders — only `Omada Viz.lnk` and `desktop.ini`. Kalshi GUI (5001), harness GUI (8767), ESET and Omada were not touched.

### 5. Proof, read back at 16:44 HST

`readback_t0.txt`:

- Every one of the 12 target paths: `Test-Path` = **False**.
- `where claude` → exit 1, "Could not find files for the given pattern(s)".
- `where claude.exe` → exit 1, same.
- `claude --version` → exit 1, "'claude' is not recognized".
- Processes: **no Claude process**. 8 `Freebuff.exe` processes run; none has a claude child.
- Freebuff runtime folder: `codex`, `harness-mcp` only.
- Fresh whole-drive scan after deletion: 423 `claude*` hits, **0 `.exe`**. Down from 432. The nine removed paths are gone from the scan.
- The 423 remaining hits are `CLAUDE.md` docs, `claude-context.md` in repo mirrors, a PNG in a docs example, `mlflow/assistant/providers/claude_code.py` source, and a Python SDK file `mcp/cli/claude.py`. No binaries.

### 6. What can bring it back, and the switch

Freebuff Desktop installs the Claude Code runtime from `orchestrator.js`:

- `CLAUDE_RUNTIME_VERSION = "2.1.300"`, artifact `92145199` B compressed / `257010848` B expanded, downloaded from `https://downloads.claude.ai/claude-code-releases/2.1.300/win32-x64/claude.exe.zst` into `…\freebuff-desktop\runtimes\claude\<version>\win32-x64\claude.exe`.
- The download is `ClaudeRuntime.install()`. It is called from exactly one place: `prepareLocalCli("claude-code")`. That runs when a turn starts on the **Claude Code harness**, or when the user clicks Install on it.
- `state.json` holds no Claude key — there is no stored on/off flag to flip. The harness appears because the account reports `status.claudeCode`, and the agent picker offers `{id:"claude-code", label:"Claude Code", description:"Requires a Claude subscription and the Claude Code CLI installed"}`.
- There is no `FREEBUFF_CLAUDE_DISABLED` env var (Codex has `FREEBUFF_CODEX_DISABLED`; Claude has only `FREEBUFF_CLAUDE_PATH`).

**The switch Lucas must turn off:** in Freebuff Desktop, use only the **Freebuff** agent. Do not select **Claude Code** in the agent picker, and do not press its **Install** or **Connect** action. Freebuff will then never fetch the runtime. Nothing else on this machine can install it: there is no installer, no scheduled task, no service and no Run key.

### 7. What is left, and why

- `C:\Users\SCM\AppData\Local\Temp\dUV-check\claude-preservation` — 215,368,215 B, 2026-12-06.
- `C:\Users\SCM\Desktop\DUV-clone\claude-preservation` — 215,368,215 B, 2026-12-07. **Committed content of the DUV audit repo** (head df0e901, commission #995), so it is another lane's evidence, not an install. It holds a tarball of the old `~/.claude` projects, `.claude.json` and four config backups — no binary. Left in place. To remove: `rm -rf` both folders, then `git rm -r claude-preservation` in DUV-clone.
- `C:\Users\SCM\Claude` — empty folders only (`Artifacts/work-hours-tracker`), Lucas's own scratch tree.
- `C:\Users\SCM\AppData\Local\hermes\…\mcp\cli\claude.py` and `…\orchestrator\claude-elevation-hook.js` — Freebuff and third-party program code, not Claude Code.

_No elevation was used. No other program, repo or git ref was touched. The machine was not restarted._
