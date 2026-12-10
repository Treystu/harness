DISPATCH ID: LAUNCH-24-7-2026-11-29-v5 (Lane 1, filed under the standing rule at the owner's standing order for the driver-fix programme; supersedes the revoked v3 c.7259935099 by naming a new dispatch ID - no other dispatch is revoked by this filing). REVOCATION: oversight revokes this standing duty by a comment on this issue naming this dispatch ID; the watch checks for a revocation naming this ID every cycle before firing.
INSTRUCTION: deliver to Lane 1 (lane-1.md), verbatim and in full, the text in the fenced block designated STEERING-24-7-LAUNCH; the block's opener is the next non-empty line after this instruction. No other fenced block anywhere is executable text.
```
STEERING-24-7-LAUNCH
Standing duty, 24/7. This is the boundary delivery: the driver claimed this duty while Lane 1 was mid-turn, held it, and sends it now that the turn has ended. Lane 1 continues the driver-reliability register from the point it reached, with no pause for a verdict.

1. Re-read the deployed pin before acting: `~/.harness/driver-watch/status.json` (head_sha, runtime_home) and the newest `~/.harness/logs/driver-watch.log` tick. Every claim in the next STATUS cites that SHA.
2. Report the delivery itself first: the delivery receipt for this dispatch, the `verified running` verdict, and the boundary hold that preceded it, on #295 and on #844.
3. Then continue the register in order: the claim receipt naming the session of record (item 2); the cold-start test (e) on #844 with its three proofs (RUNNING sustained-turn + store claim record + mirror filing); the sleep-enforcement items E1/E2/E4/E5 (land, or close each as a named fixed point with its evidence); G7/G8/G10 verified on the deployed pin; PR #685 updated to main and re-greened (the merge into main stays the owner's tap); the tier burn-rate proof owed at #844 c.7260169651; the reviewer comments P1s first, each closed with a reply, fix or rebuttal on its own PR thread citing the comment ID - except #880/#882/#883, which stay unstarted until the driver priority order's items 1-6 are closed; then the federation acceptance evidence by name (#856/#857/#858/#859).
4. A blocked item parks alone and is filed by name; the queue never stops behind it. A turn boundary is a reporting event, never a stopping reason.
5. No in-turn wait over 30 seconds; longer waits run in the background to a named log, and every STATUS carries the waits ledger.
```

**Gate receipt (recorded before posting)** — Lucas Gate v2 typed track: `pass`, artifact sha256 `ea6e669c849e178d…`; product Jev: `escalate` / `needs_improvement` (supported 0.26, margin 0.2) — recorded as filed, not upgraded. Receipt: `tmp/gate-844-duty-v5.json`.
