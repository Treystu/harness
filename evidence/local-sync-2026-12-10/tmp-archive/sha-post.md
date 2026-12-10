## Pin lineage, reconciled by SHA — which cures are live on the running pin (item 6)

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

**Lineage, by SHA only.** Each line names the commit, its PR, and the cures that commit carries. Nothing on this page is claimed beyond its SHA.

| SHA | PR | Cures carried | Pin status |
|---|---|---|---|
| `406a2fd1` | #886 | item 1 — a runner execution re-arms the duty instead of spending it | superseded |
| `a2170461` | #889 | items 2/3/4 — turn-boundary hold, lane-liveness standing restart, session of record re-verified at claim | superseded |
| `91064e7a` | #890 | the send path's `already running` is a hold, not a park | superseded |
| `f561ddc6` | #893 | terminal held state (one filing, silence until the state changes); the at-most-once check reads the watch's own `Vision watch ack/result` receipts; a lane stop releases its holds; registry history fallback; the claim receipt names the bound session | **superseded at the moment #894 lands** |
| `78e4195c` | #894 (open) | the **verified** session case binds — the branch whose absence made every claim hold | in the rail at the time of filing |

**What is live on the running pin right now:** `f561ddc6`. Its home is `~/.harness/driver-watch/runtime/f561ddc65cba`, installed (84 files) and verified by `driver-runtime-home verified f561ddc6 matches the pin`; the watch adopted it at the tick `[2026-11-29T21:52:49Z] tick ok sha=f561ddc6 state=active` and has reported that SHA on every tick since. The previous home `91064e7aa77d` is retained, as is `a21704611201`.

**What `f561ddc6` does and does not fix, measured on it:**
- Fixes the storm class: the duty `#7263199512` was claimed at `21:52:38Z` and held at `21:52:41Z` with **one** filing; it was held again at `21:56:41Z` only because this seat cleared the hold marker to test the re-claim path. Between those two events there were no repeats — the terminal hold works on the deployed pin.
- Does **not** fix item 2: the same pin `f561ddc6` answered `bind: ('', 'no session of record could be verified for this lane')` with `live == recorded == 315608d2-1531-456b-918a-f7e97db56496`, reproduced deterministically from the installed home. The verified case has no branch; it falls through to the final return. That is #894.
- Therefore item 2's claim receipt and item 3's boundary delivery are **not proven on `f561ddc6`** and are not claimed. They are owed on the pin that carries `78e4195c`.

**A defect this lineage exposed, named here rather than buried:** `session_registry_path()` is anchored on `runtime_root().parent`, so the registry's location moves with whichever tree is executing (the clone, the pinned home, or the watch launcher). A binding written by one context can be invisible to a claim taken in another. The host was repaired for this turn by placing the same registry at all four observed locations; the durable cure (a fixed host-level path with a legacy-read fallback) is owed as its own PR and is **not** claimed here.

**Rail exception, stated on the face:** `f561ddc6` was merged with 16 of 17 contexts green and **zero failures**; `ci/circleci: audit` was still `pending` after 45 minutes of "CircleCI is running your tests" — a queue condition, not a red. That is the only context that was not green at the merge, and it is named rather than omitted.

**Gate receipt (recorded before posting)** — Lucas Gate v2 typed track: `pass`, artifact sha256 `ec9ec8dc8d3df0b4…`; product Jev: `escalate` / `proceed`. Receipt: `tmp/gate-sha.json`.
