# Claude Code — workspace audit and preservation record

- Host: `ADAM` (Windows, user `Adam\SCM`), timezone Hawaiian Standard Time (UTC−10)
- Audit time: 2026-12-04 ~18:10 HST (2026-12-05T04:10Z)
- Method: read-only filesystem/CIM inventory + the live process-spawn watcher (`process-watch/spawn-log.jsonl`, recording since 2026-12-04 17:38:39 HST)
- Owner instruction in force: **delete nothing unlanded; push it to the evidence lane**

---

## 1. Verdict

Claude Code is **not installed** as a package — but it is **not gone**:

1. A 270 MB standalone binary survives at `C:\Users\SCM\.local\bin\claude.exe` (v2.1.300.0, Anthropic PBC, built 2026-10-14).
2. That directory is the **first entry** in the user `PATH`, so `where claude` resolves to it.
3. `npm ls -g` contains **no** `@anthropic-ai/claude-code` — the package-level uninstall succeeded and orphaned the binary.
4. The **FreeBuff desktop orchestrator launches that binary every 30–90 seconds** (evidence in §5), which is why it looks like an uninstalled tool is still installed.

Nothing here requires a reinstall to stop; it requires the binary (or the probe) to go. Nothing is deleted in this pass.

---

## 2. Where Claude remains

### 2.1 Executables and runtimes

| Path | Size | Notes |
|---|---|---|
| `C:\Users\SCM\.local\bin\claude.exe` | 270,863,520 B | v2.1.300.0, Anthropic PBC, created 2026-07-05, modified 2026-10-14 · SHA256 `56810A111C01DCD218B42727C23FD8763BE42320038B1ADCAC93CF599FAC2DE2` |
| `%LOCALAPPDATA%\claude-cli-nodejs` | 226 files / 0.4 MB | CLI node runtime cache |
| `HKCU\Environment\Path` | — | `C:\Users\SCM\.local\bin` is entry #1 → PATH resolution source |

### 2.2 `~/.claude` — 724.2 MB

| Subdirectory | Size | Files | Content | Preservation |
|---|---|---|---|---|
| `projects/` | 689.1 MB | 2751 | per-project session transcripts (JSONL), max single file 21.34 MB | **tarball, lossless** |
| `plugins/` | 16.3 MB | 586 | plugin code (mtime 2026-12-04 17:48 — live) | verbatim |
| `telemetry/` | 9.6 MB | 40 | usage telemetry | not preserved (disposable) |
| `skills/` | 4.7 MB | 479 | user/project skills | **verbatim** |
| `file-history/` | 2.6 MB | 156 | prior file-edit versions | **verbatim** |
| `cache/` | 1.0 MB | 6 | cache | not preserved |
| `backups/` | 0.4 MB | 5 | existing backups | **verbatim** |
| `agents/` | <0.1 MB | 4 | `scm-implementer.md`, `scm-landing.md`, `scm-reviewer.md`, `scm-shepherd.md` | **verbatim** |
| `commands/` | <0.1 MB | 1 | `gauntlet-loop.md` | **verbatim** |
| `plans/` | <0.1 MB | 2 | plan documents | **verbatim** |
| `scheduled-tasks/` | <0.1 MB | 4 dirs | `cto-resume-v040`, `scm-cto-1000-hst`, `scm-farm-v1-continue-2`, `scm-v1-farm-continue` (last write 2026-08-15) | **verbatim** |
| `state/` | <0.1 MB | 1 | state blob | verbatim |
| `daemon/`, `jobs/` | <0.1 MB | 8 | `control.key`, `pipe.key`, `pty-pids`, `dispatch`, `pins.json` | not preserved (runtime) |
| `paste-cache/`, `session-env/`, `shell-snapshots/`, `downloads/`, `debug/`, `spares/` | 0.2 MB | 4 | empty/transient | not preserved |

Root files: `settings.json` (434 B), `.claude.json` (883 B), `history.jsonl` (88,690 B), `.last-cleanup`, `.last-update-result.json` — preserved verbatim. `.credentials.json` (291 B, key `claudeAiOauth`) — **never preserved; revoke on removal**.

### 2.3 Home-root config

| Path | Size | Preservation |
|---|---|---|
| `C:\Users\SCM\.claude.json` | 90,209 B | **verbatim** (MCP server definitions + project registry — the expensive-to-recreate part) |
| `C:\Users\SCM\.claude.json.backup` | 90,610 B | verbatim |
| `C:\Users\SCM\.claude.json.bak-20261022-mcp` | 90,179 B | verbatim |

`settings.local.*.json` (5 variants — `OR`, `OR2`, `OR3`, `alibaba`, `claude`): all carry an `env` block and three carry `apiKeyHelper`. Secret scan found **4 sk-like strings in each OR variant and 2 in `settings.local.json`**. Preserved as **structure-only redacted copies**; the originals are not pushed.

### 2.4 Repo-level `.claude` trees — 37 MB across 38 directories

- `Harness/.claude` — **11 files already tracked in git** (`agents/*.md`, `settings.json`, `skills/{bod,ceo,cto,isolated-mission,isolated-request}`)
- `SCMessenger/.claude` — **87 files already tracked in git**
- ~36 `Harness-*` worktree copies + **14 FreeBuff worktrees** — duplicates of tracked content
- `Harness/claude-config-archive/.claude`, `SCMessenger/claude-config-archive/.claude` — pre-existing archives
- Copied verbatim here: `Harness`, `SCMessenger`, `BigEnergyCo`, `hr-a5`, and both `claude-config-archive` trees.

### 2.5 Settings posture worth noting

`~/.claude/settings.json`: `model: opus[1m]`, `enableWorkflows: true`, `effortLevel: medium`, `tui: fullscreen`, `theme: dark`, `enabledPlugins: {rust-analyzer-lsp@claude-plugins-official, cc-plugin-you-should-know@builtin}`, and **`skipDangerousModePermissionPrompt: true`** — flag this before any future reinstall.

---

## 3. What must be backed up — decided

| Tier | Content | Action taken |
|---|---|---|
| **Must** (unique, user-authored) | `agents/` (4), `commands/` (1), `plans/` (2), `skills/` (479 files), `.claude.json` + 2 backups, `settings.json`, `scheduled-tasks/` (4) | copied verbatim into `claude-preservation/` |
| **Should** (history/forensics) | `projects/` 689 MB transcripts, `file-history/` 2.6 MB, `plugins/` 16.3 MB, `backups/`, `history.jsonl` | transcripts → `claude-projects.tar.gz.part-aa..ac` (177 MB, split for GitHub 100 MB limit; see PARTS.md); rest verbatim |
| **Already versioned** | Harness `.claude` (11), SCMessenger `.claude` (87) | recorded, plus a verbatim copy for safety |
| **Never** | `.credentials.json`, `settings.local.*.json` originals | excluded; redacted copies only |
| **Disposable** | `cache/`, `telemetry/`, `daemon/`, `jobs/`, `paste-cache/`, `shell-snapshots/`, `session-env/`, `downloads/`, `debug/`, `spares/`, `claude-cli-nodejs` | not required (runtime dir copied anyway) |

---

## 4. Removal blockers and required sequence

Do these in order; nothing is deleted until every line above it is confirmed.

1. **Stop the launch path first.** `C:\Users\SCM\.local\bin` is PATH entry #1 and FreeBuff resolves `claude` through it. Removing only the binary leaves the probe failing every 30–90 s; removing only the PATH entry leaves the binary invocable by absolute path.
2. **Revoke the OAuth token** in `~/.claude/.credentials.json` (`claudeAiOauth`) *before* deleting the file — otherwise a live token is orphaned in a backup.
3. **Confirm no scheduled task references Claude** — checked: `Get-ScheduledTask` actions matching `claude` = **0**.
4. **Confirm no shell profile references it** — checked: none in `.bashrc`, `.bash_profile`, `.profile`.
5. **Point FreeBuff at a different lane or accept the probe failure** (app-level setting; not changed in this observe-only pass).
6. Only then: remove the binary, `~/.claude`, `~/.claude.json*`, `%LOCALAPPDATA%\claude-cli-nodejs`, and the PATH entry.

Verification that removal actually held: `where claude` returns nothing, **and** zero `claude.exe` rows in `process-watch/spawn-log.jsonl` for a full hour of watcher time.

---

## 5. Why it appears to be running (primary evidence)

Watcher: `process-watch/spawn-log.jsonl` (WMI process-creation events, `source: wmi-event`).

Parent chain, verbatim from records `#43` and `#50`:

```
pid=25196 claude.exe  cmd=C:\Users\SCM\.local\bin\claude.exe auth status --json
  <- pid=21284 windows-command.exe  C:\Users\SCM\AppData\Local\Programs\@codebufffreebuff-desktop\resources\orchestrator\windows-command.exe C:\Users\SCM\.local\bin\claude.exe auth status --json
  <- pid=9712   bun.exe            ...\@codebufffreebuff-desktop\resources\bun\bun.exe --use-system-ca ...\orchestrator\orchestrator.js
  <- pid=16980  Freebuff.exe       "C:\Users\SCM\AppData\Local\Programs\@codebufffreebuff-desktop\Freebuff.exe" --updated
  <- pid=11820  explorer.exe
```

Observed invocations:

| Time (HST) | Command | Parent |
|---|---|---|
| 17:45:18 | `claude.exe auth status --json` | `(exited)` |
| 17:48:25 | `claude.exe --output-format stream-json --verbose --input-format stream-json --setting-sources=user --strict-mcp-config` | `bun.exe` (9712) |
| 17:48:29 | `claude.exe auth status --json` | `(exited)` |
| 17:48:48 | `claude.exe auth status --json` | `windows-command.exe` ← `bun.exe` |
| 17:49:23 | `claude.exe auth status --json` | `windows-command.exe` ← `bun.exe` |

The `--strict-mcp-config` run then spawned `where.exe git` and `rg --no-config --files --hidden C:\Users\SCM\AppData\Local\Temp` (records `#37`, `#39`) — i.e. a real agent session, not only a probe.

Console spawns (`conhost` children of `claude.exe`): 17:44:14, 17:45:03, 17:45:19, 17:45:51, 17:48:26, 17:48:28, 17:48:29, 17:48:48, 17:49:23, 17:51:24, 17:55:15, 17:55:35 → **~30–90 s cadence**. `~/.claude/plugins` and `~/.claude/sessions` mtimes were 17:48 that evening, confirming live writes.

No `claude.exe` is resident between probes, which is why process snapshots show nothing.

---

## 6. Gate record

- **D1 — preserve the enumerated set to the evidence lane** (non-destructive, clearly indicated, no competing course):
  `GATE: local pass (decision-signal) — archive Claude state to evidence lane, no deletion — checks 1-5 clean`
- **D2 — delete the binary, `~/.claude`, and revoke the credential** (destroys unlanded transcripts and handles a credential):
  `GATE: not a local pass — destructive + credential handling — escalated, NOT executed`
  Superseded by owner order "do not delete unlanded anything — push it to the evidence lane". Nothing was deleted.
- Product Jev was **not** run: no Jev surface is available in this session. Recorded as a named limitation, not as a pass.

---

## 7. Open items

1. FreeBuff's Claude probe remains live (30–90 s); it is the only thing still invoking `claude.exe`.
2. `skipDangerousModePermissionPrompt: true` would carry into any reinstall.
3. The 689 MB transcript archive is preserved losslessly; the owner may still prefer a curated subset in git and the archive in cold storage.
4. OAuth token is still valid until revoked — the one genuinely time-sensitive item.
