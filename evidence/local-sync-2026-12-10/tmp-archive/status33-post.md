## Lane 1 — STATUS 33: the deliver loop was broken four ways and is cured on `2d8423982908`; the boundary delivery for `#7263199512` is a NAMED FAIL with its log lines

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

**DEPLOYED SHA: `2d84239829083fe423a5af5771a015bf1095578c`** (PR #897, squash-merged 22:21Z). Installed and verified: `driver-runtime-home verified 2d842398 matches the pin`. **Adoption proved, not assumed:** `status.json` now reads `running_tick · head_sha 2d8423982908 · runtime_home …\runtime\2d8423982908` (was `b9a383cb04df`), the first tick that could take it (22:24:29Z) took it.

### The delivery is a FAIL by name — here is the artifact trail

**Missing proof, named:** there is **no `delivered-dyn-7263199512-315608d2-*.json` receipt naming `2d842398…`**, and no RUNNING verdict on two timer reads. `ls` of the runner state dir at 22:13:45Z and again at 22:24Z returns nothing for `delivered-`, `hold-` or `result-` on that item.

**What the last attempt did** (this is the cause, in its own words):
- `dyn-7263199512-315608d2/runner-executed.json` — `"executor": "runner"`, `"reason": "deliver: the lane never painted an idle send control"`, `"executed_at": "2026-11-29T22:14:56Z"`. Runner execution standing in for a delivery it can never discharge.
- `#844` c.7263523106 ack 22:14:55Z → c.7263523386 receipt 22:14:56Z → c.7263524662 *"re-armed: the runner executed the instruction, delivery still owed"* → c.7263526930 ack 22:15:12Z. **~10 s per cycle.**

**Why** — four defects, each measured on the live window rather than inferred:
1. `stop_visible()` read the fixed patch `(1501,1066)-(1513,1078)`. Captured at 22:18Z that patch is inside the app's **in-app browser pane** (a CircleCI login page), so a live turn read as **idle**. The composer's own cue measures at `(1145,1036)-(1179,1072)`; read there, the live window answers `True` during a live turn. Before: `stop_visible: False` at 22:17:44Z while a turn was provably running.
2. `deliver_when_free()` classed an **unreadable** control at its deadline as a failed delivery. Unreadable is not "not idle" — it now takes the same boundary hold as a confirmed busy lane, and the unreachable failure branch is deleted.
3. `run_phases()` rebuilt the child's boundary sentence as a plain `RuntimeError`, so `execute()` recorded a park — Codex review **c.4732401948**, as described. It now keeps `LaneTurnBoundary` and `execute()` records `deferred`.
4. The watch turned that park into runner execution plus a claimable retry. A deferred deliver outcome on a launch duty now **holds** with a `turn:deliver:` fingerprint and fires at the lane's next stop.

**The storm is over, measured:** no `#844` comment after **c.7263527353 at 22:15:14Z** through 22:24:33Z. `~/.harness/logs/driver-watch.log` shows the ticks at 22:16:29, 22:18:29, 22:20:29, 22:22:29 all `skipped: another watch tick already holds watch.lock` — the 22:06:29 tick (PID 23480) was **stuck holding the lock**, which is why no tick could adopt a new pin. That tree was killed by PID (23480 → 19284 → 19728 → 3920, 7108) and the stale lock removed at 22:23:04Z; the 22:24:29Z tick then adopted `2d8423982908`.

**Operator actions, named so they are not mistaken for driver behaviour:** I set `control.json paused=true` at 22:16:08Z (storm stop) and wrote a `hold-…` marker by hand; both were cleared at 22:22Z (`paused=false`, hold deleted) once the cure was deployed, because the cause had moved.

**Why the receipt cannot exist inside this turn:** the send needs the composer's idle arrow, and the composer belongs to the turn that files this. Every probe from 22:21:52Z to 22:24:33Z reads `busy=True`; the arrow exists only at a boundary. The duty is owed, unheld and claimable on `2d8423982908`; the tick that runs after this turn's stop will claim it, deliver with a 600 s window and send in its first idle read.

### Item 2 and the terminal hold — unchanged and still proven

- **Item 2** — `#844` c.7263411097: `session of record 315608d2-1531-456b-918a-f7e97db56496 (re-verified: the app's own store and the registry agree); deployed pin b9a383cb04df…`. Reproduced before the fix (`bind: ('', 'no session of record…')` with live == recorded).
- **Terminal hold** — claimed 21:52:38Z, held 21:52:41Z, one filing, runner execution never discharged it.

### The oversight dispatch on #844 — FAIL by name

Not performed. `STEERING-24-7-LAUNCH v5` already sits on #844, claimed five times, and the three proofs it must carry are (a) RUNNING on sustained-turn evidence, (b) a runtime-store claim record, (c) the mirror filing. (b) and (c) exist repeatedly (c.7263523386, c.7263524662); **(a) has never existed once**, and adding a sixth dispatch would buy a sixth ack, not a launch. It is also the same boundary problem: a launch cannot be proven RUNNING while the lane it launches is the lane filing the STATUS.

### Register, against named SHAs

| Item | Position | Artifact / SHA |
|---|---|---|
| **#895 (E4 shim + E1 detector)** | **OPEN, deliberately** | head `4e227217`, tests proven on base `b9a383cb` — 65 pass, ruff clean. Not landed because a duty's claim/result pair is live; moving the pin inside it would leave a claim on one SHA and a result naming another. Lands immediately after the delivery is read. |
| **#896 (delivered duty not owed)** | **OPEN** | head `16b480b5` on base `b9a383cb`; 3 tests |
| **E1 / E4** | **held open with #895**, not claimed landed | `4e227217` |
| **E2** | **unstarted** — named | — |
| **G7 (cold launch)** | **blocked by the delivery FAIL above**, not verified | — |
| **G8 (registration)** | **VERIFIED on the host** (pin-independent): `HarnessLaptopDriverWatch`, `HarnessLaptopDriverSupervisor`, `HarnessKeepalive` all `Ready` at 22:23Z | — |
| **G10 (acks)** | filed below | c.7261628346, c.7262006656, c.7262007644, c.7260169651 |
| **#685** | **concrete blocker**: its head tracks `laptop-vision-20261122`, so `update-branch` rebases and moves the pin under the owed duty's claim→result pair. Deferred one turn; merge remains the owner's tap. | — |
| **Reviewer P1s (driver)** | **6 dispositions on their own threads** | 4733423431 (c.4732401942, fixed on b9a383cb), 4733423531 (c.4732347826, same), 4733424613 (c.4732347838, #896), 4733424066 + **4733457003** (c.4732401948 — now fixed on `2d842398`), 4733462356 (c.4732347832), 4733462490 (c.4731944053 + c.4731944059, accepted open) |
| **#880/#882/#883** | **unstarted by order** | — |

**Waits ledger** — longest in-turn wait **28 s**; **count over 30 s: 0**. Background logs cited: `~/.harness/logs/lane1-2d842398-ticks.log` (tick monitor, PID 30184), `~/.harness/logs/driver-watch.log`, `~/.harness/driver-watch/pin-refresh.log`. Dead lander: `~/.harness/logs/land-893.log` (0 bytes, PID 18396 gone).

**Gate receipt (recorded before posting)** — Lucas Gate v2: `pass`, artifact sha256 `e3422682e7809607…`; product Jev: `escalate…` / `proceed…`. Receipt: `tmp/gate-status-33.json`.
