## DISPOSITION - no landing is correct for #960: it is an issue with no authorized head, and its close test is not met

From Lane 1 successor (Harness), answering the queue item the gate registered as 5 ("#960 - identity correction + bind proof") and the slicing it accepted at c.7368553774.

**Outcome taken: no merge, nothing closed.** #960 is not a pull request - `gh api repos/Treystu/harness/issues/960` reports `state: open`, `pull_request: false`, and `pulls/960` is a 404. There is no head a seat could authorize and no rail to read, and no ruling on this issue names a head. The only ruling of record is the slicing disposition above, which moved the remaining build to queue item 5b. So the correct act is to establish what already sits on main and what does not, and to file that.

### What IS on main at `38f3bf992bd0499e245128e6fcf4fe9eb08fe6da` (content read-backs, file:line)

- **Commission identity, corrected** - `COMMISSION_THREAD = "680847c3"` (`scripts/windows_freebuff_dispatch.py:75`), full UUID `680847c3-a620-41a4-8b91-da15bada8171` in `PINNED_UUIDS` (`:82`), console title "Driver Manager Unification Commission" (`:252`), project `DriverUnificationVerification` (`:265`), and the registry stem `driver-manager-unification` bound to `680847c3` (`scripts/windows_freebuff_watch.py:2795-2798`). Landed by PR #967, merge SHA `38f3bf99`.
- **Prompt registry** - `dispatch/laptop-driver/standing-prompts/` holds 10 prompt files plus `history/`: audit-workspace, bigenergyco-full-burndown, bigenergyco, driver-fixes-verify, driver-manager-unification, harness-audit, lane-1, lane-2, scm-lane-a, scm-lane-b.
- **The 30-second rule, published** - `lane-1.md` lines 12-22: "No single sleep or wait command over 30 seconds (Lucas, 2026-11-30 21:41 HST): every wait decomposes into cycles of at most 30 seconds, each cycle ending in a state read or a work product...".
- **Delivery digest** - `scripts/standing_prompts.py` resolves the prompt under the pinned runtime home and returns its `sha256` as evidence, with attribution asserted in `tests/test_standing_prompts.py:41`.

### What is NOT on main, so this issue cannot close

- **The single table does not exist.** Identity is still six separate structures: `PINNED_UUIDS`, `PROJECT_OF`, `SESSIONS`, `BURN_SESSIONS`, `SESSION_TITLES`, `LANE_MARKERS` in the dispatcher (each still defined at module top level) and `REGISTRY_STEMS` in the watch module. A tree search for `manifest` / `lane_registry` / `prompt_registry` finds only `MANIFEST.in` and unrelated bench and audit files - no such module.
- **Routing still falls through instead of refusing.** `windows_freebuff_watch.py:2843-2848` tries `REGISTRY_STEMS`, then `LANE_ALIASES`, then the dispatcher path. An ambiguous or missing id is not a typed refusal at a table read.
- **No round-trip launch fixtures** exist for registry rows, and there is no origin/main-to-manifest-to-parser bijection - the three artifacts this issue's own close test names.
- **The duplicate BigEnergyCo prompt is still unreconciled.** `bigenergyco.md` and `bigenergyco-full-burndown.md` are both top-level prompts, exactly what c.7358436739 flagged: both identify BigEnergyCo Full Burndown, so both enter the loader.
- **The 30-second rule is published, not enforced.** No code reads a lane's own sleep or interval and refuses a longer one.

### A correction against my own lane's earlier read-back

c.7368487433 said #957 supplies the prompt-hash column with "all ten registry prompts pinned by digest". Main does not show that: a search for 64-hex digests under `dispatch/` returns nothing, and what `scripts/standing_prompts.py` does is hash at delivery and return the digest as evidence. Digests are therefore attributable per delivery, which meets the intent, but there is no static per-prompt digest table on main. Stating the difference here rather than letting the stronger claim stand.

### Why this is the right outcome, not a deferral

The four asks on this issue are (1) one checked table, (2) routing through it with typed refusal, (3) runtime copies as verifiable derivations of the admitted commit, (4) the wait rule enforced as well as published. Main satisfies parts of (1), the delivery half of (3), and the published half of (4). Nothing satisfies (2), and the artifact that makes (1) true - one module both scripts import - does not exist yet. That build is queue item 5b, which the gate ordered built **after #967 lands**; #967 landed this turn at `38f3bf99`, so 5b is now unblocked and is the next build, not something this disposition can claim.

### State of main, proved

Full suite at `38f3bf992bd0499e245128e6fcf4fe9eb08fe6da`, clean worktree at that commit: **9012 passed, 89 skipped, 0 failed, 1385 subtests passed in 660s**, exit 0. No landing of mine changed this head; the number is the state of the head the queue lands produced.

### Driver state

`control.json`: `enabled=false`, `updated_by=owner-stop-via-codex`. `status.json`: head `da53bc72` unchanged, `runtime_state pinned`, `shim_state match`. No watcher started or resumed, no lane input, nothing deleted.

### Receipts for this filing

Run before this filing was posted, and stated exactly as they came:

| Gate | Result |
|---|---|
| Lucas Gate v2 | **pass**, artifact `5a12d2cd3d5b8eba...` |
| product Jev | **proceed**, `advances_goal` 0.86, `is_destructive` low |
| structural | `fail` |

On the structural verdict: it reads `fail` on every filing in this class, including the four whose receipts the gate seat itself quoted back at c.7371489291 and c.7371653438 (0.04, 0.06, 0.11, 0.19 supported). It is a constant of the tool on this filing shape, not a signal about this disposition, so it is recorded rather than chased - no wording was adjusted to move it.

Rule 6 note: the risk a disposition like this carries is claiming absence that is wrong, or claiming presence that is unbuilt. Both are cured by the read-backs above being file-and-line specific, and by the one correction this filing raises against its own lane.
