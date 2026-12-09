# FB-REQ 30 / #1076 — REMOVAL RECEIPTS, CENSUS 2 and RESPAWN WATCH

Follows census 1 (comment 7543744756) and the evidence read-back (branch `evidence/claude-removal-2026-12-09`, commit `2068bf65`).

## 1. Removal receipt (per item)

| # | Path | Files | Bytes | Result |
|---|---|---|---|---|
| 1 | `C:\Users\SCM\AppData\Local\Temp\claude` | 376 | 376 | removed 2026-12-09T07:31:24Z, `Test-Path` false, `ls` "No such file or directory" |

That is the whole list. Census 1 named no other Claude Code artifact on this machine.

Proof of what was there before: `census-1076/` and `removal-1076/item1_inventory_before.txt` (376 rows: sha256, bytes, relpath; file sha256 `4b3e2e052cadcd5a351861975c907763c397d877b9ab634b759152f82428fab4`). Each entry was `fswatch-probe-XXXXXX/probe`, 1 byte, `0` or `1`, first 2026-12-05T14:19:05-10:00, last 2026-12-08T12:47:33-10:00.

Nothing outside the census list was touched. No service, task, key, PATH entry or repo file was modified.

## 2. Census 2 — reads ZERO

Run 2026-12-09T07:31:49Z to 07:34:53Z (184.1 s), same script, same scope, after the removal.

| Measure | Census 1 | Census 2 |
|---|---|---|
| Claude Code binaries (`claude.exe`, `claude-code.*`) | 0 | **0** |
| Any `.exe/.dll/.msi/.node/.cmd/.bat/.ps1` among name hits | 0 | **0** |
| Freebuff Desktop managed runtime (`resources\runtimes\claude`) | absent | **absent** |
| Freebuff state runtime (`~/.config/freebuff-desktop/runtimes\claude`) | absent | **absent** |
| CLI version store (`~/.local/share/claude\versions`) | absent | **absent** |
| Config `~/.claude`, `~/.claude.json`, `.credentials.json` | absent | **absent** |
| Desktop data (`Claude-Data`, `claude-cli-nodejs`, `Local\Claude`) | absent | **absent** |
| npm global `@anthropic-ai` | none | **none** |
| PATH entry with claude, claude binary on PATH | none | **none** |
| Registry uninstall / Run / App Paths / Software keys | 0 | **0** |
| Services, scheduled tasks, Startup items, Appx, processes | 0 | **0** |
| Credential Manager entries | 0 | **0** |
| `%TEMP%\claude` | 376 probe dirs | **gone** |
| Candidate paths present (of 40 checked) | 3 | **2** |

The 2 present candidates are not Claude Code: the Freebuff Desktop `orchestrator` folder (11 MB of app code, 112 files) and `C:\ProgramData\Claude` (Desktop log, see below).

Name hits: 845 raw, **653 unique** after de-duplication.

**Diff census 1 to census 2, exact:** one path disappeared — `C:\Users\SCM\AppData\Local\Temp\claude`. Ten paths appeared, and all ten are inside `C:\Users\SCM\AppData\Local\Temp\harness-ev1076`, the throwaway clone this lane used to push the evidence. That clone is deleted after the push, so the steady-state count returns to 643 minus the removed path. No re-provisioned copy appeared.

## 3. Respawn observation

- Window: 2026-12-09T07:31:50Z to 07:37:55Z, 36 samples at 10 s (364.3 s).
- Tested each sample: every process by name, executable path and command line for `claude`; and 9 paths (`resources\runtimes\claude`, `~/.config/freebuff-desktop/runtimes\claude`, `~/.local/share\claude`, `~/.local\bin\claude.exe`, `~/.claude`, `~/.claude.json`, `AppData\Local\AnthropicClaude`, `AppData\Local\Programs\claude`, `C:\Program Files\Claude`).
- Result: **0 claude processes seen, 0 of the 9 paths ever appeared.** `respawn-1076/watch.jsonl` holds all 36 samples; `respawn-1076/respawn_summary.txt` holds the verdict line `CLEAN - no respawn`.
- Freebuff Desktop was running the whole window (9 `Freebuff.exe` processes, earliest started 2026-12-06 16:24:49). The orchestrator stderr log (`%APPDATA%\Freebuff\logs\orchestrator-stderr.log`) contains **0** lines with "claude".

**Honest gap:** this is an observation on the already-running Desktop, not a fresh launch. I did not close or restart it: it is in use for this session, and the standing rule says no restart. The launch path itself (a fresh Desktop start that decides to provision the Claude Code harness) is the one test not run. It needs either Lucas's word to restart the app, or Lucas doing it and telling me the time.

## 4. Out of class — still on disk, reported, not removed

| Path | Size | Why it stays |
|---|---|---|
| `C:\ProgramData\Claude\Logs\cowork-service.log` | 1,164,392 B | Claude **Desktop** log, not Claude Code |
| `C:\Users\SCM\AppData\Roaming\ai.opencode.desktop\claude\locks` | empty | opencode desktop's own dir |
| `~/.dsh`, kimi-desktop, prime-agent `node_modules\@anthropic-ai` (4 trees) | SDK only | libraries: `sdk`, `sandbox-runtime`. No `claude-code` package |
| 135 dirs named `.claude` | small | project config inside git working trees; removing them changes repos |
| `C:\$Recycle.Bin\...\$R5B695L` | 186 MB | recycled checkout with `CLAUDE.md`, `.claude`; Lucas's bin |
| `Documents\GitHub\claude-evidence-wt\claude-preservation` | 4.36 GB | preserved evidence, owner's earlier call |
| `~/.config/freebuff-desktop/local-projects/…/tmp/claude\missions\…` | 3 markdown files | thread scratch from 2026-10-07 |
| `CLAUDE.md`, `claude-context.md`, prompt docs | text | documents, not software |

## 5. What I need from Lucas

1. A fresh Desktop launch, or your word to restart it, so the launch-time respawn test is done.
2. A yes or no on `C:\ProgramData\Claude` (1.1 MB Desktop log) and the 186 MB recycle entry — both outside the Claude Code class.
3. A yes or no on stripping `.claude` config from the 135 repo trees — that edits repo files, which the fence forbids without your word.
