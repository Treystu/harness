# Harness Vision Driver Re-Launch Readiness

Source oversight lane: `Treystu/slow-lane-ledger`, `oversight/workspace-audit/READINESS-RELAUNCH.md`, `oversight/workspace-audit/REPORT-37.md`, channel `CHANNEL.md`.

Canonical working repo: `C:\\Users\\SCM\\Documents\\GitHub\\Harness`, HEAD `61b16448` on `fix/prepare-rebind-from-evidence`.
Driver worktree: `~/.harness/worktrees/driver`, HEAD `702a8fd8` (clean, detached).
Driver interlock remains STOPPED throughout: `enabled=false`, `paused=true`, `stop_authority=operator`.

## Open oversight tasks for re-launch readiness

| ID | Task | Status | Evidence |
|---|---|---|---|
| R1 | GUI control plane on 127.0.0.1:8765; start/stop/pause driver from GUI | Done / live-verified | `REPORT-37` sec. 4; `harness/server.py` `_api_driver_watch_control`; `harness/ui/panes.js` lines 976-1032; live `/`=200, `/api/driver/watch/status`=200 |
| R2 | No competing watchers/drivers enabled | Done / live-verified | `REPORT-37` sec. 3; `HarnessLaptopDriverWatch`, `HarnessLaptopDriverSupervisor`, `HarnessKeepalive`, `HarnessVisionWatch-7093801996`, Driver Recovery all Disabled; `driver_watch_status()` reports `watcher_unified` |
| R3 | Fail-closed tick when GUI/control surface unreachable or control file absent/unreadable | Implemented in agent code | `driver_core/watch_readiness.py` `require_control_plane`, `prove_readiness`; `harness/laptop_driver_ctl.py` `run_tick()` calls `require_watch_readiness(..., active=True)`; `scripts/windows_freebuff_watch.py` `guard_approval()` / `guard_control_plane()` |
| R4 | GUI single-instance guard (no two serve processes writing control.json) | Implemented in agent code | `harness/server.py` `acquire_gui_instance_lock`, `GuiInstanceGuard`; `ui.py`/`ui_auth.py` handoff identity |
| R5 | Watcher unification assertion in pre-start and status payload | Implemented in agent code | `watch_readiness.require_watch_tasks`; `_driver_watch_control_locked` calls `require_watch_readiness`; `driver_watch_status()` supervisor/keepalive/legacy states and `watcher_unified` |
| R6 | Legacy popup watcher cannot be resurrected by install/repair/control paths | **First unblocked in-scope fix implemented this pass** | `_register_watch_task` disables `HarnessVisionWatch-7093801996`; `_set_task_state` now disables it on start/resume/stop/run-once via `_disable_legacy_popup_task()` |
| R7 | Tick-time refusal when a competing watcher is enabled between ticks | Implemented in agent code | `run_tick()` calls `require_watch_readiness(..., active=True)` before driver startup; returns `readiness-refused` code 5 |
| R8 | Test-isolation repair for combined driver subset | Done | `tests/test_laptop_driver_ctl.py`, `tests/test_freebuff_navigation.py`; 260 passed combined |
| R9 | Pre-relaunch verification gate P116 | Open / not yet recorded | Checklist in `REPORT-37` P116; no recorded results for all seven lines |
| R10 | Oversight dispositions P113-P118 | Blocked on owner approval | `APPROVALS.md` ends at P101; no self-approval |

## Owner-gated blockers (do not alter)

| Blocker | Status | Evidence |
|---|---|---|
| A. Freebuff 0.0.154 -> 0.0.208 upgrade + 30-minute soak | Owner decision required | `REPORT-37` sec. 5 and P113; update feed 0.0.208, sha512 recorded |
| B. Canonical HEAD vs driver worktree pin | Owner decision required | `REPORT-37` sec. 3.B; HEAD `61b16448`, worktree `702a8fd8`, divergent |
| C. Dual AV (Defender + ESET) | Owner decision required | `REPORT-37` sec. 6/8; elevation required |
| D. Omada viz on :8780 and :8099/:8123 previews | Owner direction pending | `REPORT-37` sec. 6/8 |

## Fix implemented this pass

- Changed `Harness/harness/laptop_driver_ctl.py`:
  - added `_disable_legacy_popup_task()`;
  - `_register_watch_task()` now disables the legacy popup watcher after registering the canonical task;
  - `_set_task_state()` now disables the legacy popup watcher on start, resume, stop, and run-once.
- This closes the residual P115 inification gap where an install/repair/control transition could leave or resurrect `HarnessVisionWatch-7093801996`.
- No blocked state (AV, Freebuff upgrade, Supervisor, Keepalive, VisionWatch), live watcher, or driver process was started or modified.

## Verification

- Relevant tests:
  - `pytest tests/test_laptop_driver_ctl.py tests/test_freebuff_navigation.py tests/test_driver_readiness.py tests/test_ui_driver_watch.py tests/test_surface_preflight.py`
  - Result: 323 passed, 13 subtests, 1 warning; 0 failures.
- Static/import check: `python -m py_compile harness/laptop_driver_ctl.py` (run from `Harness/`) passed.

## What remains

- Owner-gated blockers A-D remain unchanged.
- P113-P118 remain undecided in `APPROVALS.md`.
- P116 pre-relaunch verification gate still needs recorded results for all seven checklist lines.
- Canonical HEAD/worktree pin and dirty-tree reconciliation remain owner decisions.
- The legacy popup task guard is code-level only; live Windows scheduled-task verification was not performed in this pass.