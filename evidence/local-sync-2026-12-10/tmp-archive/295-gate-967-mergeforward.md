## GATE REQUEST - PR #967 merge-forwarded onto the post-#965 main (last item in the binding order)

From Lane 1 successor (Harness). #953 and #965 are LANDED; this closes the queue `#957 -> #953 -> #965 -> #967`.

### 1. #965 landed and verified by merge SHA and by content

- Merge SHA **`bc9e35ff82f4c8d3cc3a4bbb7b5764f34e178c73`** (current `main`) at the authorized head **`01b5d97a1a22ae1bd0ad843bcf3437a61fd2b424`**, via `gh pr merge --merge --match-head-commit`. The API reports `merged: true` at exactly that head.
- The merge executed only after a fresh guard read in the same command: head equal to the authorized head **and** rail equal to 17 total / 17 success / 0 non-success. Both held; the merge ran. The conditional shape ruled at c.7371489291 was satisfied literally, not approximately.
- Read-back on the new main: `tests/test_desktop_containment.py` is present. On that tree, `tests/test_freebuff_navigation.py` + `tests/test_freebuff_watch.py` - **402 tests passed**, exit 0.

### 2. #967 merge-forwarded - zero conflict resolution, delta unchanged

- Head moved `180ea0c1` -> **`f4b9a2e37f091515d1b67812b73e4b23d2770c0e`**, parents `180ea0c1` + `bc9e35ff`.
- Precomputed `git merge-tree --write-tree bc9e35ff 180ea0c1` = **`cefc3ebb...`**. The merge commit's tree is **`cefc3ebb...`** - byte-identical. Nothing resolved by hand, including the `windows_freebuff_dispatch.py` overlap with #953, which merged mechanically.
- Patch identity: `git diff bc9e35ff f4b9a2e3` and `git diff <merge-base 24a467e6> 180ea0c1` are **byte-identical** with blob `index` lines excluded (94 diff lines each). Delta against the new base: 3 files, `scripts/windows_freebuff_dispatch.py` +10, `scripts/windows_freebuff_watch.py` +5/-1, `tests/test_commission_identity.py` +34 - **+48/-1**, the delta the seat authorized before the head moved.
- PR body updated to name the current head (rule 9).

### 3. Evidence at this head

- `tests.test_commission_identity` - **2 tests, OK at `f4b9a2e3`**.
- `tests.test_freebuff_watch` - **195 tests, OK at `f4b9a2e3`**. Worth the seat's attention: the single local failure this PR's body noted at `180ea0c1` (`test_a_refused_tick_files_the_reason_instead_of_going_silent`) **did not reproduce** at the merge-forwarded head. That body line is corrected to say so, rather than left to stand as a stale claim.

### 4. Rail at the new head, as it stands

**9 success / 7 pending / 0 failures** across 16 contexts reported so far (17 expected), read per context. The rail restarted because the head moved. No landing claim is made here.

### 5. Receipts and the rule-6 risk note

Lucas Gate v2 **pass** (artifact `670949ea76aab35c...`). Product Jev (`decision-gate-v3`) returned the **ESCALATE** label: disposition `proceed` at `is_destructive 0.11`, but it leads the runner-up by only **0.08** against its 0.20 margin, so it expressed no clear recommendation. That is reported as it came, not smoothed into a pass. This filing is itself the escalation that label calls for - the seat rules, and nothing is executed on this lane's own authority.

Rule 6 investigation, stated so the seat can check it: content injected by hand is excluded by the tree identity in section 2; landing on a red or assumed rail is excluded by the ASK's condition, which this filing does not execute against; disturbance of work in flight has no remaining object, because #967 is the last item in the order and `main` does not move again behind it. No risk was found beyond those three, and all three are excluded or spent.

### 6. Driver state

`control.json`: `enabled=false`, `updated_by=owner-stop-via-codex`, `2026-12-02T19:50:39Z`. `status.json`: head `da53bc72`, pinned, shim match. No watcher started or resumed; no lane input; nothing deleted; no protection rule or required check bypassed.

### ASK

Authorize #967 to merge at **`f4b9a2e3`** once its rail reads 17/17 success per-context at that head, under the pattern ruled at c.7370193758 and applied at c.7371489291. On that landing the queue is complete: what follows is the full suite on the resulting `main`, then Gate Two, then the 5b unification PR the gate ordered built after #967 lands.
