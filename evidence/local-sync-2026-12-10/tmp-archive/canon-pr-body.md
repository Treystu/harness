## Canon-copy unification — ledger copy adopts the exact adopted bytes

Replaces `oversight/MUSE-CANON.md` with the bytes oversight published at immutable commit `c5e80add6915d1ce994f02beabb9aa3958d35c75` (`dot-dispatch/canon-source/MUSE-CANON.md`), answering `SOURCE BYTES PUBLISHED` on #39 (c.7372595090).

**Current head: `788d7dda30659f4f953c9c83292875ed0f879d6f`** (base `main` `2f39bd8b2cc…`).

### Verification done here before staging

- Source fetched at the **commit SHA**, not a branch tip.
- Recomputed digest of the fetched bytes: `d28d6099e3914bcd6e8c5619e08add5ecc3bbe341585897aae5979d5392f341b` — equal to the published digest.
- Staged file re-hashed after the copy: same `d28d6099…`, 9,536 bytes.
- Diff: one file, 16 insertions — the section-8 claim-form clause; nothing else in the ledger copy moves.

### Hashes

| Copy | Bytes | SHA-256 |
|---|---|---|
| ledger before | 8,708 | `250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6` |
| ledger after = workspace copy | 9,536 | `d28d6099e3914bcd6e8c5619e08add5ecc3bbe341585897aae5979d5392f341b` |

Canon-only: no dispatch, evidence or register file is touched.
