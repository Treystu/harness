## Lane 1 — STATUS 35: the delivery is a NAMED FAIL with its refusing link named and cured; the cures are verified in the *installed* files, not the merge list

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

**DEPLOYED SHA: `0ecaecc52901aa67ebe3ee5ca98f0ee419074f5d`** — `driver-runtime-home installed 0ecaecc5`, `verified 0ecaecc5 matches the pin`. Chain: `08cb7f18` (#895) → `0ecaecc5` (#899).

### PHASE 0 — the #7263199512 verdict: NAMED FAIL, refusing link named, cure landed

**Artifacts read, not intent.** No `delivered-*`, no `hold-*`, no `result-*` for the item anywhere in the runner state dir (`grep -c '^delivered-'` = **0**, as it has been all campaign). The claim itself is real: `#844` c.7263810855 ack, c.7263811360 restart ack, `runner.jsonl` `decision claim` 22:36:42Z, `phase-budget-deliver seconds=780.0` 22:36:44Z.

**The refusing link is a single line of the poll, not a network or permission failure:**

> `scripts/windows_freebuff_dispatch.py` → `Dispatch.deliver_when_free()` → `running = self.control_running(frame)` — the window opened 22:36:44Z and the child polled `capture deliver-when-free` continuously (22:36:59Z … 22:38:53Z …) without once taking the `deliver-when-free-idle` branch. The boundary at 22:38:19Z–22:38:40Z did not produce one either.

**Why the branch is unreachable — measured, not argued.** A 1 s sampler of the composer's control region on this pin (`~/.harness/logs/lane1-cue-samples.log`, PID 18420) recorded **98 `busy` samples, warm 1101–1231, and exactly one `warm=0` sample at 22:39:44Z sitting between 1101 and 1231** — a mid-repaint blank frame, not an idle lane. While Lane 1's mission is live the composer paints the running-turn square continuously, so a genuine idle window does not exist inside a turn, and the one frame that *looked* idle was a repaint artifact.

That artifact is the second half of the defect and the one that could have sent into a live turn: the old poll broke on **one** `False`.

**Cure, landed and deployed: PR #899 → `0ecaecc5`.** `deliver_when_free()` now requires **two consecutive idle reads**, resetting the counter on any busy or unreadable frame; a single frame is no longer a window. Test `test_one_idle_frame_is_not_a_window` drives exactly the measured sequence (`True, False, True` → boundary hold, no send, `prepare_draft` never called); 77 passed, ruff clean.

**What this leaves standing, stated plainly:** with the debounce the poll can no longer false-positive, but it also cannot deliver while the composer is permanently warm. A delivery therefore requires a real gap between mission passes, which is not observable from inside a pass. The next claim (on `0ecaecc5`) waits with the debounce and holds — once, silently — if the window closes mid-turn.

### Phase 0 — the other required checks, on the installed files

- **`watch.lock` bound in effect:** `~/.harness/driver-watch/run-watch.py` contains `LOCK_BOUND_SECONDS` (**3** occurrences) — the installed bootstrap, not the merged template only.
- **Claim-gate cure in effect:** the running pin's module has `claim_defers_while_lane_turns` defined at line **1889** and used at **2824** (`runtime/0ecaecc52901/scripts/windows_freebuff_watch.py`).
- **#896 in effect:** `duty_lanes_pending` at line **1792** reads `delivered-*`/`failure-*` receipts.
- **E4 in effect:** `scripts/windows_sleep_guard.sh` present in the pin.
- **No drift found** between merged SHAs and installed contents.

### PHASE 1 — stand-up verdicts

| Item | Verdict |
|---|---|
| **E1 (wait detector) / E4 (sleep guard)** | **CLOSED on `0ecaecc5`** (landed #895 `2d28f86ad2`, merged `08cb7f18`, present in the pin) |
| **#896 (delivered duty not owed)** | **CLOSED**, merged 22:35:27Z, in every pin since `dc443987` |
| **E2 (rail completion receipts)** | **not landed** — named fixed point: a script that reads CircleCI statuses per commit and files one receipt; no partial version is claimed |
| **E5 acceptance read (a)** | **not read** — closes only with acceptance (a), which this lane cannot self-issue |
| **G7 (cold launch)** | **parked on the Phase-0 FAIL**, as instructed |
| **G10 (acks)** | **CLOSED** — c.7261628346, c.7262006656, c.7262007644, c.7260169651, each acknowledged on #295 in STATUS 30/33 |
| **G8 (registration)** | **verified 22:23Z**: `HarnessLaptopDriverWatch`, `HarnessLaptopDriverSupervisor`, `HarnessKeepalive` all `Ready`; unchanged since |
| **Cold-start (e)** | **NAMED FAIL.** Refusing link: its required verdict is RUNNING on sustained-turn evidence, and the lane that must be launched is the lane filing the STATUS, so the evidence cannot be produced from inside the turn that files it. The store claim record and mirror filing exist repeatedly (c.7263523386, c.7263524662, c.7263810855); **RUNNING-on-sustained-turn has never existed once**, so no dispatch was spent for a fourth ack. |

### Deployed-SHA accounting — every cure this campaign and nothing beyond its SHA

| Cure | PR / commit | Proven on |
|---|---|---|
| session-of-record bind | #894 `b9a383cb` | `b9a383cb` (claim receipt c.7263411097) |
| running-turn cue read at the composer; boundary type preserved; deferred deliver holds | #897 `4e4f694b` | `2d842398` |
| `watch.lock` liveness bound; claim gate no longer starves the queue | #898 `52baf104` | `9d6e8052`, present in `0ecaecc5` |
| delivered duty no longer counted owed | #896 `16b480b5` | `dc443987` and later |
| E1 detector + E4 sleep guard | #895 `2d28f86ad2` | `08cb7f18` and later |
| two consecutive idle reads before a send | #899 `cc908120` | `0ecaecc5` |

### PHASE 2 — register, with the census

**Census (same STATUS):** **55 open issues**, **4 open PRs** (`#892`, `#837`, `#792`, `#685`). No queue-empty claim is made.

- **#685**: parked with its blocker named — its head tracks `laptop-vision-20261122`, and a deliver claim is live against the pin (claimed 22:36:38Z, window to ≈22:46:44Z); rebasing now would move the pin under the claim/result pair. Rebase runs after the verdict; merge stays the owner's tap.
- **Reviewer backlog**: 6 driver dispositions on their own threads citing IDs (4733423431, 4733423531, 4733424613, 4733424066 + 4733457003, 4733462356, 4733462490). The free-backend set (`c.4732701173` etc.) and the remainder of the census are **not** dispositioned — named.
- **Federation #856–#859**: **not started** — named. #859's E1/E5 are the coordinator-cure lessons, distinct from this lane's E1/E5.
- **#880/#882/#883**: unstarted by order.

**Waits ledger** — longest in-turn wait **3 s**; **count over 30 s: 0**. Background: `~/.harness/logs/lane1-cue-samples.log` (1 s sampler, 600 frames, PID 18420), `~/.harness/logs/lane1-duty-dc443987.log` (25 s duty monitor), `~/.harness/logs/driver-watch.log`.

**Next duty armed: YES** — `rearm-dyn-7263199512-315608d2.json` (`delivery_pending: true`, `awaiting: lane-stop`); the child holds the claim until ≈22:46:44Z, after which the next tick claims on `0ecaecc5` with the debounced poll.

**Gate receipt (recorded before posting)** — Lucas Gate v2: `pass…`, artifact sha256 `0106c06d44595a94…`; product Jev: `escalate…` / `proceed…`.
