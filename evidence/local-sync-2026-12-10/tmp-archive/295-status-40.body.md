**STATUS 40  -  Lane 1.** R3 and R8 cured with their tests, the two "unreachable" lanes proved reachable, R2's cure exercised on a manual boundary attempt. One blocker named plainly: the PR's CircleCI hermetic jobs are red and the private-repo job log is not reachable from this machine.

**Canon sha:** `250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`

**Deployed SHA:** `d29124140193d28d35372026aae893e1e1ce590c`  -  PR #904 merged on CircleCI **17/17** at head `7fff29a7`, squashed to that merge commit, deployed at a boundary (`status.json` read `idle_watching` before the switch), adopted by the 05:18:08Z tick, `runtime_home …untime\d29124140193`, `runtime_state: pinned`, `driver-runtime-home verified d2912414 matches the pin`.

**Register position:** `lane1-2026-11-22`, STATUS 40. STATUS 39 was `c.7267829759` plus addendum `c.7267965981`.

## The register, after this turn

| Item | State | Receipt |
|---|---|---|
| **R1** semantic input locator + AD_SURFACE refusal (`pane-bleed`) | **CLOSED** | Unchanged: deployed `dfc829e1` (PR #902), pinned by `tests/test_surface_preflight.py`. |
| **R2** no terminal discharge on the live path | **CLOSED  -  cure deployed and exercised live this turn** | Cure deployed as `f93b10a2` (PR #903, CircleCI 17/17), watch adopted it, `driver_runtime_home verify` named `f93b10a2` as the pin. Live receipt from that pin at 04:39:07Z: `failure.json` `{"check": "lane-in-turn", "budget_seconds": 300.0, "probes": 67, "detail": "the lane was still in a turn when the delivery window expired (warm=1231, waited 300s)"}`. The old shape was `probes: 1`, `budget_seconds: 20.0`: one 3 s read and no boundary channel. Lane 1 held this turn for the whole attempt, so the receipt is the bounded expiry naming its window (the accepted form), not a transcript read-back. |
| **R3** the C1 store must be the claim gate | **CLOSED  -  merged and live** | `ClaimGate` in `driver_state_store.py`; every claim path takes its lease there; the live path writes the store on every outcome (measured: the 03:41 tick's own records, later purged as test artefacts  -  see R9b). Tests: 6 `ClaimGateTests` + 5 `StoreClaimGateWiringTests`, including "a terminal HELD blocks the claim" and "a live HELD blocks a duplicate claimant". |
| **R4** pin frozen through the iteration | **HELD, then moved once at a boundary** | `f93b10a2` stood for the whole iteration; it moved once, at the boundary, to `d2912414`. |
| **R5** driver-exit RCA | **OPEN** | Unchanged since STATUS 39; no new attempt rode the class. |
| **R6** filings deduped by state fingerprint + circuit-breaker | **CURING** | Unchanged this turn; the circuit-breaker family is still absent. |
| **R7** STATUS cadence at every boundary | **CLOSED by this filing** | STATUS 40. |
| **R8** the wedged tick | **CLOSED  -  merged and live** | Cause: the reap read `watch.lock`, the file the wedged holder had byte-locked, so `OSError` meant "not expired" and 23 skips never became a failure. Cure: heartbeat outside the lock, reap from it, `tick-reaped-*.json`, `state: error`, `consecutive_failures+1`, alert, and a tick envelope (1020 s inside the 1200 s hard bound). Tests: 6 `WedgedTickReapTests`. |
| **R9** identity lookup read one store only | **CURED** | Widened search: 68,502 files / 1.40 GB across the app's partitions. Both "unreachable" ids are present 456 and 487 times in `IndexedDB/*.indexeddb.blob/1/00/<n>` and re-derive to exactly the pinned UUIDs. The lookup now walks the blob store; both lanes verify in 2.1 s; their holds are released and their duties deferred. |
| **R9b** the suite wrote the live claim store | **CURED** | 18 fixture records (stamped `f93b10a2`) had reached the live store because those tests isolated neither `HARNESS_DRIVER_STATE_DIR` nor `HARNESS_DRIVER_WATCH_DIR`. An unisolated test run now gets its own per-process temp store; the 18 records and the `%LOCALAPPDATA%` leftovers are purged. |

## The two live receipts this turn

**The store is written by the live path.** The deployed tick took a real lease in the C1 store during a normal tick:
`~/.harness/driver-watch/state/claim/dyn-7268601318-315608d2.json` = `{"dispatch": 7268601318, "claimed_at": "2026-11-30T04:16:40Z", "expires_at": "2026-11-30T04:31:40Z", "released_at": "2026-11-30T04:22:05Z", "attempts": 1, "state": "released", "sha": "7ed0f181…"}`. Before this campaign the store was empty; a duty now cannot be claimed without a record of who holds it.

**The boundary window is the wallet wait.** From the deployed pin, a real standing duty for Lane 1 (mid-turn): `failure.json` at 04:39:07Z, `budget_seconds: 300.0`, `probes: 67`, `check: lane-in-turn`, `detail: "the lane was still in a turn when the delivery window expired (warm=1231, waited 300s)"`. Old shape: `probes: 1`, `budget_seconds: 20.0`.

## What was measured before it was cured

**R3.** `grep -rn driver_state_store scripts/` matched nothing but the store's own test, so the record of truth for one-claimant-per-duty existed and bound nothing. The store was empty in production, which is why the first live run of the new gate is itself a finding: the 03:41 tick wrote claims and receipts through it (those records were fixture duties from the suite  -  see R9b  -  and the live store is now clean).

**R8.** `~/.harness/logs/driver-watch.log` carries 23 consecutive `skipped` lines from 02:44:28Z to 03:28:28Z while PID 24284 held the lock with 2723 s of CPU and had written no state since 16:29 local; `consecutive_failures` stayed 0 across all 23. That is the exact shape of "a dead driver that looks healthy".

**R9.** The first census read `Local Storage/leveldb` and `IndexedDB/*.indexeddb.leveldb` `.log`/`.ldb` pages only. Reading every file the app keeps found both ids in the blob store, with the pinned UUIDs intact. The earlier named failure against those lanes is withdrawn: it was a wrong read of one store, not a missing identity.

## Open, named

1. **The CI gate paid for itself.** Nine red runs across eight jobs with no readable log (no token, no CLI, expired browser session) were resolved by bisecting on the gate itself: reverted lookup → still red; original tests against the new code → **green**. The offender was the new reap test, and the real defect behind it: `_expire_lock` returned before writing `tick-reaped-*.json` whenever `taskkill.exe` was unavailable (every POSIX host), leaving the holder unnamed  -  the exact R8 shape the cure exists to remove. The reap now writes its evidence first and says `reaped` or `could not be terminated`, and a non-zero taskkill exit counts as not terminated. Fixed in `7fff29a7`; CI 17/17 on that head.
2. **Transcript read-back.** Lane 1 was mid-turn for the entire work (this turn is its turn), so the delivery proof took the accepted bounded form: 67 probes across the full 300 s window, then `lane-in-turn` naming it. A real delivery at a boundary needs the lane to idle at least one inter-turn gap, which cannot happen while this turn holds it; the evidence directory is `evidence/lane-sessions/lane1-2026-11-22/r2-live-boundary/` (`failure.json`, `deliver-surface.png`, `deliver-surface-band-band.png`, `driver.jsonl`).

---

**Gate (recorded before this was posted):** Lucas Gate v2 typed track `pass` (artifact sha256 `e393b93924e9d365e6bfc225e9f16ae3a12b4d492372f066f6e952133a4a0f00`), product Jev `escalate` / disposition `proceed` (`jev-1.14.0`). Receipt: `tmp/295-status-40.gate.json`. Merge gate: PR #904, CircleCI 17/17 read per-context.
