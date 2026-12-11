# PORT MAP — ADAM

**Read `docs/LANE_CONTEXT.md` first.** Every lane starts there before this file.

Written 2026-12-10 16:24 HST from the code and the live sockets. Updated by the
port-map canon series (branch `lane/port-map-canon`), which changed the numbers
this file now records. Same text in Harness and in Kalshi-Trader. No listener
was started, stopped or moved to make these numbers true.

**Rule: one number, one owner. No new listener is added on this box without a
row in this table, and every row cites the line that sets its port.**

## Roles first

1. Harness GUI — the web control plane of the Harness service.
2. Harness driver / perception service — browser perception and watch. It runs
   inside the Harness GUI process.
3. Harness MCP surface — stdio only. It binds no port.
4. Harness CLI — runs and exits. It binds no port.
5. Media service — image and video generation, a separate program.
6. Kalshi trader GUI — the control surface of the trader.
7. Kalshi single-run GUI — the one-screen paper run surface.
8. Kalshi HYPE shadow status — read-only `/status` for a running shadow.
9. Omada syslog receiver — UDP syslog input through the LAN.
10. Omada Viz — firewall log web UI.

The trader itself, `kalshi_trader.py`, binds no port. It imports `socket` only
for `gethostname()` and `getpid()` (`kalshi_trader.py:6416`, `:6420`).

## The table — 8 listening rows

| Port | Role | Process that must hold it | Repo file:line that sets it | Bind | Starts it | Stops it | State |
|---|---|---|---|---|---|---|---|
| 8765 tcp | Harness GUI | `harness.exe serve`, pid 12700 | `harness/config.py:39` `DEFAULT_UI_PORT = 8765`; the supervisor pins it at `C:/Users/SCM/.harness/supervisor/harness-supervisor.ps1:16` and passes it at `:110` | 127.0.0.1 | task `Harness-Gui-Supervisor` | `C:/Users/SCM/.harness/supervisor/stop-supervisor.ps1` | held by the right process |
| 8769 tcp | Media service | `media serve` | `harness/media_client.py:47` `DEFAULT_BASE` (override: `MEDIA_BASE_URL`, `media.json`, args) | 127.0.0.1 | `media serve` | its own console | free |
| 8791 tcp | Harness driver | inside `harness.exe serve`, pid 12700 | `driver_core/config.py:55`, `:57` `DEFAULT_PORT = 8791`; started at `harness/server.py:1046-1049` | 127.0.0.1 | the same `serve` start as 8765 | the same stop as 8765 | held by the right process |
| 5000 tcp | Kalshi trader GUI | `python web_gui/app.py` | `web_gui/app.py:209` `KALSHI_GUI_PORT` default `"5000"`; bind at `:5384` | 127.0.0.1 (`KALSHI_GUI_HOST`); a non-loopback bind is refused without `KALSHI_GUI_ALLOW_REMOTE=1` plus a token | `web_gui/run_windows.bat` | Ctrl+C in its console window | free |
| 5001 tcp | Kalshi single-run GUI | `python web_gui/single_run/app.py` | `web_gui/single_run/app.py:5013` `SR_PORT` default `"5001"`; launcher `web_gui/single_run/run_single_run_windows.bat:13` | 127.0.0.1 (single-instance bind probe at `:5016`) | `run_single_run_windows.bat` | Ctrl+C or close its window | free |
| 5002 tcp | Kalshi HYPE shadow status | `python live_executor.py --mode shadow`, pid 19372 | `seed-sim/hype_spinoff_work/composed_target/glue/shadow_status_port.py` `DEFAULT_STATUS_PORT = 5002`; one default, one home | 127.0.0.1 (`COMPOSED_SHADOW_STATUS_HOST`) | `launcher/run_shadow_windows.bat`, which sets no port | close the window, or Ctrl+C | held by the right process |
| 8780 tcp | Omada Viz | `pythonw.exe`, pid 15776 | `test7/omada_viz.py:44` `DEFAULT_HOST = "127.0.0.1"`, `:45` `DEFAULT_PORT = 8780` | 127.0.0.1 | startup shortcut `Omada Viz.lnk` | exit the process | held by the right process |
| 514 udp | Omada syslog receiver | `pythonw.exe`, pid 3972 | `test7/omada_syslog.py:52` `DEFAULT_BIND = "0.0.0.0"`, `:53` `DEFAULT_PORT = 514`; bind at `:318` | 0.0.0.0 — exposed to the LAN on purpose | task `Omada Syslog Receiver` | `schtasks /End /TN "Omada Syslog Receiver"` | held by the right process |

Other listening sockets on this box belong to Windows or the Freebuff desktop:
135, 139, 445, 5040, 5354, 5357, 7680, 27015, 49664, 49665, 49666, 49671,
49672, 49679, 50128, 42050, 55050, 63561, 63562, 63563.

## What the series changed

| Item | Before | Now | Files |
|---|---|---|---|
| C1 | code default 8767, live 8765, supervisor pinning 8765 | code default 8765; the pin and the code agree | `harness/config.py`, the supervisor comment, every doc and test that said 8767 |
| C2 | media and GUI both defaulted to 8765 | media is 8769, overridable; no row uses 8769 | `harness/media_client.py`, `docs/media.md`, `docs/ui-acceptance.md`, `README.md` |
| C4 | 5002 was a literal in launchers and a hand-set env value | 5002 is one named constant with one rule; a taken port is a refusal by name | `glue/shadow_status_port.py`, `glue/shadow_entry.py`, `launcher/run_shadow_windows.bat` |
| C5 | Kalshi docs named only 5000 | 5000, 5001 and 5002 are all named, in simple words | `README.md`, `OPERATOR_RUNBOOK.md` |
| C6 | the cloud line said `run_cloud.sh` serves `0.0.0.0:5000` as if free | it names the three settings that a non-loopback bind requires | `OPERATOR_RUNBOOK.md` |

Why 8769 cannot collide: it is not used by any row here, it is not a port any
program on this box listens on, 8766 is retired and forbidden by a doc test, and
8768 is already the documented example for a second UI instance. `8767` stays
free and unused.

## Conflicts, named and settled

- **C1 — resolved.** One number for the Harness GUI: 8765. A start with no pin
  now lands where the owner's saved link points.
- **C2 — resolved.** Media owns 8769. The media adapter still refuses to talk to
  a Harness UI that answers at the media address (`MediaEndpointMismatch`).
- **C3 — corrected, no code change.** "5001 is the trader port" was wrong. 5001
  is the single-run GUI (`web_gui/single_run/app.py:5013`); the trader GUI is
  5000 (`web_gui/app.py:209`).
- **C4 — resolved.** 5002 has one home in code. Two forward shadows cannot share
  it: the second refuses with `launch_refused_status_port_unavailable` and names
  the port it wanted. It never binds a different number.
- **C5, C6 — resolved** by the docs change above.
- **C7 — open by nature.** 8780 and 514 live in `test7/`, outside both repos.
  They are in this table so no new listener takes them.
- **C8 — corrected.** 5000, 5001 and 8767 are free. 8767 is free and unused by
  design now, not the UI default.
- **C9 — open by nature.** 8770 appears only in shell history as a one-off
  `harness.cli desktop --port 8770`. It is not a service and has no row.

## Answer to the owner's question

- **The trader's port is 5000.** It is the Kalshi trader GUI
  (`web_gui/app.py:209`). The trader process itself holds no port.
- **The shadow's port is 5002.** It is the read-only status page of a running
  shadow, and it is one named constant now.
- **5001 is the single-run GUI**, a different program from the trader.
- **5000 is free. 5002 is busy with the running shadow.** The Harness GUI is
  8765, and media is 8769.

## Start and stop, one command each

| Service | Start | Stop |
|---|---|---|
| Harness GUI (8765, with driver 8791) | `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\SCM\.harness\supervisor\start-supervisor.ps1` | `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\SCM\.harness\supervisor\stop-supervisor.ps1` |
| Media service (8769) | `media serve` | Ctrl+C in its console |
| Kalshi trader GUI (5000) | `web_gui\run_windows.bat` | Ctrl+C in its window |
| Kalshi single-run GUI (5001) | `web_gui\single_run\run_single_run_windows.bat` | Ctrl+C in its window |
| HYPE shadow (5002) | `launcher\run_shadow_windows.bat` | close its window, or Ctrl+C |
| Omada Viz (8780) | shortcut `Omada Viz.lnk` | exit the process |
| Omada syslog (514 udp) | `schtasks /Run /TN "Omada Syslog Receiver"` | `schtasks /End /TN "Omada Syslog Receiver"` |

## Filing note

This file is **new in the branch**, in both repos. The filing at
c.7607616418 said the text was "committed in both repos"; it was not. It was
written to both working trees and left untracked. This commit is the first time
it is tracked.
