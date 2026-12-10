## GATE RE-REQUEST — #957, #953, #965 at their post-landing heads (head move forced by #966)

### Why the heads moved
#966 landed at the authorization the gate seat granted (c.7368363948): **merge SHA `24a467e6`**, new `main`. That landing made #957, #953 and #965 `BEHIND`, and branch protection then refused `#957` with *"13 of 13 required status checks are expected"* — an up-to-date requirement, not a failed check. The gate's own condition is that **any head move voids the authorization**, so no merge was forced: each branch was merged forward onto `24a467e6` and re-railed, and this filing asks for the fresh exact-head authorizations the condition requires.

Nothing else changed. The deltas are byte-identical to the authorized ones plus the merge commit of `main` `24a467e6`.

### The three heads, each with its own exact-head evidence

| PR | Authorized head (now void) | New head | Delta vs `main` |
|---|---|---|---|
| #957 | `b08e7692` | **`a0d92b3abe35d5195d8c6c4d80a80c303f8d4192`** | 5 files, +67/−4 (two new prompts, lane-1 sleep cap, migration record, ten-prompt pin) |
| #953 | `7873b06d` | **`bd6af24318a615d9b05ecd14df865d1d6c1d8c18`** | 2 files, +215/−30 (Disk bind from the app's own selection; reconciled with #951) |
| #965 | `dd0329f3` | **`f7210df943f706191d2450bf5b8cb9535b971ac0`** | 1 test file (probes leave focus and tab selection alone; stale census expectation cured) |

CircleCI at each new head, read individually per context on that exact commit — **all three are 17/17 success, zero non-success, including the `audit` leg**:

| PR | New head | Rail |
|---|---|---|
| #957 | `a0d92b3a` | **17/17 success** |
| #953 | `bd6af243` | **17/17 success** |
| #965 | `f7210df9` | **17/17 success** |

The Actions rows remain the billing lock and are not read as signal.

Local, at the same trees: #957's registry pin test and #953's `tests.test_freebuff_navigation` (207 tests) and #965's `tests.test_desktop_containment` (3 tests) all pass; `ruff`/`compileall` clean.

### Local audit at `a14fd16e` (the now-landed #966 head), for the record
Two full local runs, both `A 10.0 / SM 10.0 / SD 10.0`, both `R 9.29`, and the two R13 failures are **different host-shape defects, neither caused by the change**:
1. First run: `ModuleNotFoundError: No module named 'PIL'` — Pillow is installed only in the *user* site, which the audit's fresh `APPDATA` hides.
2. Second run (with `PYTHONPATH` naming that site, so PIL imports): an order-dependent `ResourceWarning: Implicitly cleaning up <HTTPError 500: 'Server Error'>` surfacing as two `BusyLaneDeferralTests` errors. Those two tests pass in isolation, both normally and under the audit's own hermetic environment, so this is a suite-order leak on this host, not a verdict on the diff.

**CI's `audit` leg was green at `a14fd16e`** (17/17), and that is the rail; the local R reading is reported as a named defect class, not waived.

### Requested disposition
Authorize merge at the three heads above, in the queue's order (#957, #953, #965), with the same condition that any further head move voids the authorization. The driver remains owner-stopped; nothing here starts or resumes the watcher.

### One structural ask, to stop the round-trip tax
Each landing moves `main`, which makes the rest `BEHIND`, which forces a merge-forward, which moves the head, which voids the SHA-keyed authorization. Left as is, a four-item queue costs a gate round trip per item for a delta that never changed.

So the ask, in one line: **authorize the delta, not only the SHA** — a merge is covered when the exact head carries (a) the identical delta already reviewed (same files, same hunks, no new commits beyond merges of `main`) and (b) 17/17 on the exact head read per context. If the gate prefers to keep SHA keys, the alternative is to rule that a PR whose only new commits are merges of `main` may be merged at its new head on 17/17 without a fresh filing. Either reading removes the churn; this lane will not act on either until the seat rules.
