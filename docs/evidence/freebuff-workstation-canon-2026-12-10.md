# Freebuff workstation canon — Adam, 2026-12-10 12:26–12:45 HST

Read-only pass. Nothing installed, written, started, armed or stopped. No token or key
value appears in this file; lengths only.

Purpose: one canonical picture of the Freebuff workstation, so that no event on the
machine is unknown to the seat. The owner's complaint (a live trade window appeared, a
window vanished) is answered by section 2.

---

## 1. Canonical inventory — 30 rows

Every row was read from the primary surface during this pass. "Verified" means read
first-hand today, not copied from an earlier filing. Command column = the one command
that proves the row again.

| # | Piece | Where it lives | Pin / version | Prove in one command | Verified | Owner of next act |
|---|---|---|---|---|---|---|
| 1 | Desktop app binary | `%LOCALAPPDATA%\Programs\@codebufffreebuff-desktop\Freebuff.exe` | FileVersion **0.0.211** | `(Get-Item <path>).VersionInfo.FileVersion` | yes | — |
| 2 | Desktop update prompt state | `%APPDATA%\Freebuff\update-state.json` | `promptedVersion 0.0.154` (stale, not the installed version) | `cat "%APPDATA%\Freebuff\update-state.json"` | yes | Muse: amend or delete this stale record |
| 3 | Orchestrator bundle in force | `%APPDATA%\Freebuff\orchestrator-bundles\0.0.211-b1339.1` | **0.0.211-b1339.1**, builtAt `2026-12-10T08:21:23.868Z`, `manifest.sig` present | `cat .../state.json` | yes | — |
| 4 | Bundle rollback list | `%APPDATA%\Freebuff\orchestrator-bundles\state.json` | current b1339.1; bad = 0.0.203-b11.1, b12.1, b13.1, 0.0.204-b15.1 | same file | yes | — |
| 5 | Orchestrator process | `127.0.0.1:55050`, bun, pid 19176 | bundle 3 | `Get-NetTCPConnection -LocalPort 55050` | yes | — |
| 6 | Desktop app processes | 6 × `Freebuff` pid 2176/5264/8128/19544/19864/20252 | app 0.0.211 | `Get-Process Freebuff` | yes | — |
| 7 | Session cap | `orchestrator-bundles/0.0.211-b1339.1/orchestrator.js` | `MAX_SESSIONS = 256` | `grep -ao "MAX_SESSIONS = [0-9]*" orchestrator.js` | yes | — |
| 8 | Concurrency cap per account | **not on disk** — server-side | UNKNOWN | `grep -c concurrencyLimit orchestrator.js` = 2, neither is a machine number | **no** | Lucas: read it in the app UI, or accept UNKNOWN |
| 9 | Model catalog | `orchestrator.js` | 20+ ids incl. `anthropic/claude-opus-5`, `openai/gpt-6.1-sol`, `deepseek/deepseek-v4-pro`, `z-ai/glm-5.3-flash` | `grep -aoE '"(anthropic|openai|deepseek)/[a-z0-9.-]+"' orchestrator.js \| sort -u` | yes (catalog) | — |
| 10 | Model tier each lane actually ran on | Harness lanes: `~/.config/harness/config.json`. Freebuff desktop lane: **no on-disk record** | apply `deepseek/deepseek-v4.1-flash`, judge `z-ai/glm-5.3-flash`, panel 4 ids, escalation 5 ids; desktop lane UNKNOWN | `python -c "import json;print(json.load(open(r'C:/Users/SCM/.config/harness/config.json')))"` | Harness yes / desktop **no** | Lucas: name the desktop tier, or accept UNKNOWN |
| 11 | Companion (character) state | `%APPDATA%\Freebuff\companion.json` | `enabled:false`, character buffy, reactions true, sound false | `cat companion.json` | yes | — |
| 12 | Companion usage today | `%APPDATA%\Freebuff\companion-usage.json` | day 2026-12-10, visibleMs 0 | same | yes | — |
| 13 | Harness MCP approval record | `~/.freebuff/mcp.json` (key `servers`, not `mcpServers`) | server `5ce6a561…`, generation **2**, `allowedTools` **12**, `approvedManifest` 12, manifestHash `sha256:fa6a434b…` | shape dump of that file | yes (mtime Sep 28, unchanged today) | — |
| 14 | Live connector `harness-oc` | app hosted config, **not a file on disk** | entry text UNKNOWN from disk; original ssh entry preserved at `~/.harness/local-fix-2026-12-10/mcp-entry.md` + `mcp.json.bak-20261210-122805` (written 12:28:05) | `harness-oc` tools are present in this session's tool namespace, so the connector answered at session start; **no tool was called through it in this pass** | partial (listed, not exercised) / entry text **no** | other lane (replacement in progress); Muse rules remote-vs-local |
| 15 | Local MCP server binary | `<repo>\.venv\Scripts\harness-mcp.exe` | harness 0.5.1; other lane reported initialize OK, 33 tools (not re-probed here) | `harness-mcp.exe` stdio `initialize` | **no** (claimed only) | next pass: re-probe or accept the other lane's read |
| 16 | Harness GUI server | `127.0.0.1:8765`, pid 9696 (child of 10972), `harness.exe serve --host 127.0.0.1 --port 8765` | harness **0.5.1**, launched from `<repo>\.venv`; **the commit the running process loaded is not verified** (it started 09:50 today; HEAD is `bed11c9b` now, which is not the same fact) | `curl -s -o NUL -w "%{http_code}" http://127.0.0.1:8765/` → **200, 11,666 bytes** | yes for 0.5.1 and the 200; **no** for the loaded commit | next pass: record the loaded commit at start, or restart from a named head |
| 17 | GUI owner token | `~/.config/harness/desktop_token` | 32-byte token, value never printed | `ls -l ~/.config/harness/desktop_token` | yes | — |
| 18 | GUI recovery shortcut | `~/.config/harness/gui-open.url` | `URL=http://127.0.0.1:8765/#<32-char fragment>` | `sed 's/#.*/#<redacted>/' gui-open.url` | yes | — |
| 19 | GUI recovery text | `~/.config/harness/gui-auth-handoff.txt` | names `gui-open.url` and `harness serve --open` | `cat` | yes | — |
| 20 | GUI lock file | `~/.harness/gui-server.lock` | 26 bytes, **held under an exclusive lock by the live server** (`open()` gives `PermissionError`), so the content is not readable while 8765 runs | `python -c "open(r'C:\Users\SCM\.harness\gui-server.lock','rb').read()"` → PermissionError | **no** (by design while live) | Muse: rule whether the lock is read at start or regenerated |
| 21 | Harness CLI | `<repo>\.venv\Scripts\harness.exe` | **harness 0.5.1**, `C:\Users\SCM\Documents\GitHub\Harness` | `.\harness.exe --version` | yes | — |
| 22 | Pinned runtime install | `~/Harness-install/b1aacf53` (paths `scripts`, `driver_core`, `registry`) | `.runtime-pin.json` sha **b1aacf53a62d61e8…**, installed `2026-12-10T01:42:21Z`, source = the repo | `cat ~/Harness-install/b1aacf53/.runtime-pin.json \| head` | yes | — |
| 23 | Pin declared to the gate | `~/.harness/.runtime-pin.json` | **absent** | `ls ~/.harness/.runtime-pin.json` → No such file | yes (absent) | Muse: rule where the declared pin lives |
| 24 | `control.json` driver root | `~/.harness/driver-watch/control.json` → `C:/Users/SCM/Harness-install/22132f80/tree` | dir is **empty**; `head_sha 22132f80` | `ls ~/Harness-install/22132f80/tree` → nothing | yes (empty) | Muse: rule repair or retarget |
| 25 | Driver watch state | `~/.harness/driver-watch/status.json` | `stopped`, `enabled:false`, last run `2026-12-07T17:10:30Z`, head `da1d663c` | `cat status.json` | yes | — |
| 26 | Jev key route | `~/.config/harness/jev.env` → `HARNESS_JEV_KEY` (108 chars) | precedence: scmorc file → harness file → env var | `python -c "from harness import config;print(bool(config.resolve_jev_key()))"` → True | yes | — |
| 27 | Scheduled Harness tasks | `HarnessKeepalive`, `HarnessLaptopDriverSupervisor`, `HarnessLaptopDriverWatch`, `HarnessVisionWatch-7093801996` | all four **Disabled** | `Get-ScheduledTask -TaskName Harness*` | yes | Lucas: keep disabled or re-enable, one ruling |
| 28 | Other start triggers | HKCU Run: OneDrive, Spotify, Firefox, Freenet, Edge. Startup folder: `Omada Viz.lnk`. Non-MS tasks: DiskHygiene (Disabled, next 12:41), Wake-Alarm (Ready, no next, Temp script), Omada Syslog Receiver (Running, pid 15776, port 8780), Omada Watchdog (every 10 min) | — | `Get-ItemProperty HKCU:\...\Run`; `Get-ScheduledTask` | yes | — |
| 29 | Detached Kalshi processes | 3 live: `hype_collector.py` pid 14428 (05:48, nohup), `launch_shadow.py` pid 16208 → `live_executor.py --mode shadow` pid 19372 (06:12, port **5002**), `paper_study_runner.py` pid 18920 → 2 × `kalshi_trader.py --paper` pid 7468/13772 (11:49) | no scheduler entry; parent is a `bash.exe -c` that already exited | `Get-CimInstance Win32_Process \| ? {$_.CommandLine -match kalshi}` | yes | Lucas: keep or stop (his money, his window) |
| 30 | Registered worktrees | `git worktree list` | 35 entries; 31 are stale feature trees, 1 is this evidence branch's parent | `git worktree list` | yes | Muse: rule a prune (not performed) |

**Row count 30. Verified first-hand: 24. Partial or unverified: 6 — row 8 (concurrency
cap), row 10 (desktop-lane tier), row 14 (listed but not exercised; entry text not on
disk), row 15 (other lane's read only), row 16 (the commit the running server loaded),
row 20 (lock content held by the live server).**

**Limit of this pass, stated on the face:** the reads below are process-table, port,
file, and code reads. They do not prove what the running processes will do next, and they
do not prove any GUI screen. A row marked partial is not closed by this pass.

---

## 2. Surprise list — 10 ways this machine makes an event nobody asked for

| # | Trigger | How it happened / can happen | The check that would have told us first |
|---|---|---|---|
| S1 | **A lane starts a long job with `&` or `nohup` inside a foreground bash call.** The bash exits; the child survives with no console, no scheduler entry, no note. | Today: `paper_study_runner.py` (11:49), `launch_shadow.py` (06:12), `hype_collector.py` (05:48). All three still running; none is in a task, a lock file, or a status file. | At the end of any pass that spawns work: list `Win32_Process` with `CreationDate` newer than the pass start. A launcher that records its own PID is the durable fix. |
| S2 | **`launch_shadow.py` binds port 5002** through `live_executor.py --mode shadow`. The file name says "live"; the mode says "shadow". | Port 5002 is listening now under pid 19372. Nobody declared a server. | `Get-NetTCPConnection -State Listen` diffed against a declared port list (8765, 8780, 55050, 63561-3). |
| S3 | **The GUI on 8765 is held alive by a console window** titled `Harness GUI 8765 - close this window to stop Harness`. A person or a window-cleaner closes it and the GUI vanishes; the stale lock then blocks the next start. | The current server runs from a `cmd` wrapper, not a task or a service. `gui-server.lock` held a dead pid before. | `gui-control.json` pid vs `Get-Process`; port 8765; lock content vs live pid. |
| S4 | **A Disabled task still reports a `NextRunTime` in the next few minutes.** `HarnessKeepalive` (Disabled) shows next 12:28, `DiskHygiene` (Disabled) shows 12:41. | Read as "something is about to fire" when nothing can. | Always read `State` with `NextRunTime`; a single row that shows both. |
| S5 | **The app retries a dead MCP connector on its own** and logs a failure each time. | `orchestrator-stderr.log` today: `[local-mcp] connection failed: The operation was aborted`, then two `timed out`. | `tail %APPDATA%\Freebuff\logs\orchestrator-stderr.log`; a connector that returns non-zero should raise, not retry silently. |
| S6 | **The `harness-oc` entry was an ssh call to `13.217.204.112`** (a host that times out). While that entry is in force, the app can hang on connect for the ssh timeout. | Original entry preserved by the other lane at 12:28:05; replacement to the local exe in progress. | Read the entry text in app settings (it is not a file on disk); time one connect. |
| S7 | **The Desktop updates its own orchestrator bundle** and quarantines bad ones (`state.json` → `bad`). Behaviour can change with no person and no install step. | b1178.1 → b1339.1 landed 03:53 today. | `state.json` + `manifest.json.builtAt` + `manifest.sig`; pin the bundle id in the canon. |
| S8 | **`nohup` collectors outlive the session that started them** and keep writing (firewall.log, hype data). | `hype_collector.py` is a `nohup` child whose parent is gone. | Parent-pid check: any process whose parent is `<gone>` and whose start predates the session. |
| S9 | **A Ready task points at a script in `%TEMP%`** that Windows may have cleaned. `Harness-Wake-Alarm-20261007-0510-HST` is Ready, has no next run, and runs `C:\Users\SCM\AppData\Local\Temp\Harness-Wake-Alarm.ps1`. | Either it never fires, or it fires and errors with no window. | `Test-Path` the action target of every Ready task. |
| S10 | **The companion layer reacts on its own** (reactions true, celebrate true, badge true) and Discord presence is written by the app. | A celebration or presence change appears with no request. | `companion.json` + `companion-usage.json`; treat UI events as client-side, not as work. |

**Two most important: S1** (three detached jobs are running now, started by a bash that
already exited — this is the "window appeared" class, and nothing on disk declares them)
and **S3** (the GUI is one closed console window away from vanishing, and the lock it
leaves behind is what makes the loss look like a broken machine — this is the "window
vanished" class).

---

## 3. Alignment package — what Dot must accept or amend

Each item is a falsifiable claim. "Refuted by" is the observation that would kill it.
Decision column is what Dot must do: ACCEPT, AMEND, or HAND TO LUCAS.

| ID | Claim | Refuted by | Decision |
|---|---|---|---|
| A1 | The app in force is 0.0.211 with bundle 0.0.211-b1339.1, signature present. | A different FileVersion or a bundle id other than b1339.1 in `state.json`. | ACCEPT |
| A2 | `~/.freebuff/mcp.json` is the Harness approval record (12 tools, generation 2), **not** the app's connector config. Two different schemas (`servers` vs `mcpServers`). | Finding 12 `allowedTools` in the app's own connector store too, or finding `mcpServers` in `~/.freebuff/mcp.json`. | ACCEPT (name the confusion on the record) |
| A3 | The live `harness-oc` entry text is not readable on disk; only the app settings hold it. | A file under `%APPDATA%\Freebuff` containing `"harness-oc"` as config rather than cache. | AMEND if Dot holds a different path |
| A4 | Six of 30 rows are not verified first-hand, and each is named. | A row marked verified whose proof command fails on re-run. | ACCEPT |
| A5 | The console on 8765 is the only thing holding the GUI up; there is no service and no enabled task behind it. | An enabled task or service that restarts 8765. | ACCEPT |
| A6 | Three detached Kalshi jobs run now, none declared by a scheduler, none in a status file. | A scheduler entry or lock file that names any of pid 14428, 16208, 19372, 18920. | ACCEPT; the keep/stop ruling is Lucas's |
| A7 | `control.json` points at an empty tree (`22132f80/tree`) and there is no declared pin at `~/.harness/.runtime-pin.json`. | A non-empty tree at that path, or a pin file that exists there. | AMEND the row if Dot's read differs; repair is a proposed act |
| A8 | The four Harness scheduled tasks are Disabled, so no Harness act can fire without a person today. | Any of the four in state Ready/Running. | ACCEPT |
| A9 | The model tier the desktop lane ran on is not recorded on disk; only the catalog is. | A session record naming the model for today's desktop sessions. | AMEND — Dot may hold the thread-side record |

---

## 4. Receipts

Lucas Gate v2 (deterministic scorecard) and product Jev receipts are recorded on the two
filings, not in this file, so that the receipt sits on the surface Dot reads.
Nothing in this pass is applied. Every repair named above is a **proposed act** for
Muse's ruling: ledger lock (row 20), driver root (row 24), declared pin (row 23), the
worktree prune (row 30), the stale update record (row 2).
