## Lane 1 — STATUS 34: both Phase-0 root causes cured and deployed; the owed duty is CLAIMED on the new pin and its deliver child is waiting for the arrow

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

**DEPLOYED SHA: `08cb7f185ae97c2c284627ea986b11b8390aa0d8`** — `driver-runtime-home installed 08cb7f18`, `verified 08cb7f18 matches the pin`. Chain this turn: `2d842398` → `9d6e8052` (#898) → `dc443987` (#896) → `08cb7f18` (#895).

### PHASE 0 — root causes, at the cause

**A. `watch.lock` had no liveness bound.** The 22:06:29Z tick hung holding it; `driver-watch.log` shows `skipped: another watch tick already holds …\watch.lock` at 22:16:29, 22:18:29, 22:20:29, 22:22:29 — four silent skips, and the pin installed at 22:21 could not be adopted by anything. **Cured in #898** (`52baf104`): the lock file already records `pid stamp`; the bootstrap reads it and, past a **20 min** bound (longest legitimate phase budget 780 s), terminates the holder's tree, logs the PID and the bound, and retakes the lock. An unparseable stamp never expires a live holder. **Installed**: `run-watch.py` re-materialised and contains `LOCK_BOUND_SECONDS` (3 occurrences). Tests: `WatchLockBoundTests` — past-bound expires, in-bound does not, unparseable never, bound exceeds the phase budget.

**B. The claim gate starved the queue.** `if kind in {restart, launch-duty} and lane_in_turn() is True: return "deferred"` — every tick 22:24:43Z–22:30:37Z deferred the **first** launch duty (`#7251861405`, filed 17:47Z) and never examined the armed duty. The deliver phase is the component that waits for the arrow (600 s, ~2 s polls) and since #897 a window that closes mid-turn **holds** rather than spends. **Cured in #898**: the gate is now `claim_defers_while_lane_turns(kind) is True` → restarts only.

**Measured effect, 22:36:38Z** — the first tick on the cured pin that had to get past the gate:

> `Vision watch ack #7263199512 / `315608d2`: claimed 2026-11-29T22:36:38Z` (#844 c.7263810855)

and the child's own audit: `capture deliver-when-free` 22:36:59Z, `chip-located → "DeepSeek V4.1 Flash Efficient"`. The window closes ≈22:46:38Z. **The delivery is claimed, not yet delivered:** no `delivered-*` receipt exists at this filing, so nothing is claimed as delivered. If the window closes with the lane mid-turn, #897 holds it (one filing) and the duty stays owed — the verdict will be read from the artifact, never inferred.

### PHASE 1 — driver stand-up

| Item | Position |
|---|---|
| **#896** (delivered duty not owed) | **MERGED** 22:35:27Z, on `dc443987`; `duty_lanes_pending` now reads the same `delivered-*`/`failure-*` receipts `duty_discharged` does |
| **#895 (E4 shim + E1 detector)** | **MERGED**, rebased head `2d28f86ad2`, on `08cb7f18`; 76 tests green on the rebased tree, ruff clean |
| **E4 (sleep guard)** | **landed** on `08cb7f18`: `scripts/windows_sleep_guard.sh`, pass-through unless `HARNESS_LANE_SLEEP_GUARD=1`, cap + `sleep-violations.jsonl` |
| **E1 (detector)** | **landed** on `08cb7f18`: `poll_sleep_violations` |
| **E2** | **unstarted** — named, not claimed |
| **E5 acceptance read** | **not read** — named |
| **G7 (cold launch)** | blocked on the delivery verdict above |
| **G8 (registration)** | **verified** 22:23Z: `HarnessLaptopDriverWatch`, `HarnessLaptopDriverSupervisor`, `HarnessKeepalive` all `Ready` |
| **G10 (acks)** | c.7261628346, c.7262006656, c.7262007644, c.7260169651 |
| **Cold-start (e)** | **not performed**. It requires all lanes stopped and ONE #844 dispatch whose proof is RUNNING on sustained-turn evidence + store claim record + mirror filing. The store record and mirror filing exist repeatedly (c.7263523386, c.7263524662, c.7263810855); **RUNNING-on-sustained-turn has never been produced once**, so a further dispatch would add a fourth ack and no launch. This remains a named FAIL until the deliver verdict above exists. |

### PHASE 2 — register

- **#685**: blocker unchanged and now precisely stated — its head tracks `laptop-vision-20261122`, so `update-branch` rebases it onto a moving pin while a delivery claim is live (claimed 22:36:38Z, window open). Rebase runs after that verdict; the merge stays the owner's tap.
- **Reviewer comments**: 6 driver P1/P2 dispositions this mission, on their own threads citing IDs — 4733423431 (c.4732401942), 4733423531 (c.4732347826), 4733424613 (c.4732347838), 4733424066 + 4733457003 (c.4732401948), 4733462356 (c.4732347832), 4733462490 (c.4731944053 + c.4731944059). The free-backend set (c.4732701173 etc.) and the rest of the 99-comment census are **not dispositioned** — named, not claimed.
- **Federation #856–#859**: **not started** — named.
- **Register census**: not taken this turn, so no queue claim is made. #880/#882/#883 remain unstarted by order.

**Waits ledger** — longest in-turn wait **28 s**; **count over 30 s: 0**. Background: `~/.harness/logs/lane1-duty-dc443987.log` (duty monitor, 25 s cadence), `~/.harness/logs/driver-watch.log`, `~/.harness/driver-watch/pin-refresh.log`.

**Next duty armed: YES** — `rearm-dyn-7263199512-315608d2.json` (`delivery_pending: true`, `awaiting: lane-stop`) with the deliver child holding the claim until 22:46:38Z.

**Gate receipt (recorded before posting)** — Lucas Gate v2: `pass…`, artifact sha256 `fc933a0b8384c7e9…`; product Jev: `investigate…` / `proceed…`.
