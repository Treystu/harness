## #960 read-back — what the queue has already covered, and what is still unbuilt

Queue item 5 ("#960 — identity correction + bind proof"), reported as a read-back of the tree rather than a claim of completion. Nothing below is marked done that is not readable in a landed commit or a green PR head.

### The issue's four asks, against current state

**(1) One checked table of project, exact full thread UUID, display name, registry filename and prompt hash.**
- **Partly covered.** PR #967 (`1faa91b0`, 17/17 green, `MERGEABLE`, currently **BEHIND** `main`) gives the Commission its own identity everywhere it must resolve: `COMMISSION_THREAD = "680847c3"`, its full UUID in `PINNED_UUIDS`, `PROJECT_OF`, the console title in `SESSIONS`, and `REGISTRY_STEMS["driver-manager-unification"]`, each pinned by `tests/test_commission_identity.py`. It deliberately does not relabel `2ae32937`, which stays SCMessenger's session.
- PR #957 (`b08e7692`, 17/17 green) supplies the **prompt-hash column**: all ten registry prompts are pinned by digest, and `lane-1.md`'s admitted 2026-11-22 bytes are preserved and pinned as history.
- **Not built:** the *single* table. Identity is still four tables across two modules (`PINNED_UUIDS` / `PROJECT_OF` / `SESSIONS` in the dispatcher; `REGISTRY_STEMS` / `LANE_ALIASES` in the watch). The Lane 2-versus-Desktop-title and BigEnergyCo/Harness-Audit filename reconciliations are not recorded anywhere readable, and cold/unregistered lane decisions are still implicit in the fallback order.

**(2) Route dispatch parsing, session resolution, replacement binding and runtime installation through that table.**
- **Not built.** Resolution today runs through three separate paths in `scripts/windows_freebuff_watch.py`: `REGISTRY_STEMS` (three stems, with the Commission added by #967), `LANE_ALIASES`, then `_lane_thread_from_dispatch`. Ambiguous or missing IDs are not rejected by a table read; they fall through.

**(3) Runtime prompt copies as verifiable derivations from the admitted immutable commit.**
- **Partly covered** for one prompt: #957 pins admitted bytes and creates the migration record. There is no general check that a runtime copy derives from the admitted commit, so a mutable worktree copy can still diverge from `main` without a failing test.

**(4) The owner's 30-second wait rule in the right lane prompts, enforced at runtime.**
- **Published, not enforced.** `dispatch/laptop-driver/standing-prompts/lane-1.md` carries the rule as binding text via #957. No runtime check enforces it: nothing reads a lane's own sleep/interval and refuses a longer one.

### What this means for the close test
The issue closes with an origin/main-to-manifest-to-parser bijection, round-trip launch fixtures and hashes in one dispatch receipt. None of those three artifacts exists yet. What the queue has produced is the identity half (#967) and the prompt-hash half (#957); the bijection and the parser unification are the remaining build.

### Proposed next slice (for the gate seat to rule, not assumed)
Land #967 (identity) and #957 (prompt hashes) first, then one PR that (a) replaces the four tables with one manifest module both scripts import, (b) makes ambiguous/missing IDs a typed refusal, and (c) adds round-trip launch fixtures for each row. That is one owner, one PR, and it is where #960's close test can actually be met.

No code was written for #960 in this turn; this is a state read, not a completion claim.
