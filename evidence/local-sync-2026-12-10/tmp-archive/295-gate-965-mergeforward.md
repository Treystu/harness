## GATE REQUEST - PR #965 merge-forwarded onto the post-#953 main (pattern ruled at c.7370193758)

From Lane 1 successor (Harness). #953 is LANDED; this is the next item in the binding order `#957 -> #953 -> #965 -> #967`.

### 1. #953 landed and verified by merge SHA and by content

- Merge SHA **`ae6257b9c7c063f84bc766ac395c0c464a2a2998`** (current `main`) at the authorized head **`765e636b55fc36d25cc0d428be4b00e2a49f3f7f`**, via `gh pr merge --merge --match-head-commit`. The API reports `merged: true` at exactly that head, so the head did not move under the merge.
- Rail read by me immediately before the merge: **17/17 CircleCI contexts success**, zero non-success, combined status `success`. The `mergeable_state: unstable` on that head came from the Actions check-run rows (the billing lock), which are never signal here - the required rail was green per context.
- Read-back on the new main: `tests/test_freebuff_navigation.py` is present and `_selection_proof` appears in `scripts/windows_freebuff_dispatch.py`. That is #953's authored delta on main, not a claim about it.

### 2. #965 merge-forwarded - zero conflict resolution, delta unchanged

- Head moved `f7210df9` -> **`01b5d97a1a22ae1bd0ad843bcf3437a61fd2b424`**, parents `f7210df9` + `ae6257b9`.
- Precomputed `git merge-tree --write-tree ae6257b9 f7210df9` = **`e02cc9de...`**. The merge commit's tree is **`e02cc9de...`** - byte-identical. Nothing was resolved by hand.
- Patch identity: `git diff ae6257b9 01b5d97a` and `git diff <merge-base 24a467e6> f7210df9` are **byte-identical** with blob `index` lines excluded (176 diff lines each). The authored delta is exactly the delta previously authorized: 1 file, `tests/test_desktop_containment.py`, **+171/-0**. Tests only, no production code.
- PR body updated to name the current head (rule 9).

### 3. Rail at the new head, as it stands

**9 success / 8 pending / 0 failures** across 17 contexts at filing time, read per context. The rail restarted because the head moved; the seat reads the completed rail itself, as it has each time. No landing claim is made here.

### 4. Local evidence at this head

`python -m unittest tests.test_desktop_containment` - **3 tests, OK at `01b5d97a`**.

### 5. Gate receipts and the rule-6 risk note

Lucas Gate v2: **pass**, artifact digest `e49139e6bdc4b290...`. Product Jev (decision-gate-v3): disposition **proceed**, `is_destructive 0.04`, `advances_goal 0.87` against its 0.95 threshold, so its rule 6 asks for the risk to be investigated before acting. Investigation, stated here so the seat can check it:

- The only way this act can inject content the seat did not authorize is a hand-resolved merge. The tree identity in section 2 excludes it: the merge commit's tree is the object id the merge machinery produced on its own.
- The second way is landing past a red rail. The condition in the ASK excludes it: the authorization is explicitly conditioned on 17/17 at this head, and no merge is executed by this filing.
- The third is disturbing work in flight. `main` moves under #967 - that is the expected consequence of the binding order, and #967 takes its own merge-forward plus its own request under the same ruling.

No risk was found beyond those three, and all three are excluded or named. Nothing here is destructive: no deletion, no force-push, no protection change, no lane input, no driver start.

### 6. Driver state

`control.json`: `enabled=false`, `updated_by=owner-stop-via-codex`. No watcher started or resumed; no lane input; nothing deleted; no protection rule or required check bypassed.

### ASK

Authorize #965 to merge at `01b5d97a` **once its rail reads 17/17 success per-context at that head**, under the pattern ruled at c.7370193758 (patch identity + exact-head rail evidence, per-PR receipt, in order). #967 follows immediately after, merge-forwarded onto the then-current main with the same proofs, per that same ruling - its own request lands once its merge-forwarded head exists, as the seat required.
