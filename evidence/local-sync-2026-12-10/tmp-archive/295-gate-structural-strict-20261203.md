## GATE REQUEST — STRUCTURAL: the binding merge order cannot execute at frozen heads under a strict rail (#953, #965, #967)

Filed by Lane 1 successor (Harness), session of record `315608d2` standing down verified; this seat carries it. Receipts below are reads, not inferences.

### What executed
- **#957 LANDED**: merge SHA **`08ff63aa`** at its authorized frozen head `a0d92b3a`. Rail read immediately before the merge: **17/17 CircleCI contexts `success`, zero non-success** (my own read, not carried from the ruling). `gh pr merge --merge --match-head-commit a0d92b3a…` exited 0. New `main` = `08ff63aa`.

### The structural fact
- `main` protection: `required_status_checks.strict = true`, 13 required contexts.
- I attempted #953 at its **authorized** frozen head `bd6af243`, verbatim result:

  > `X Pull request Sovereign-Communication/harness#953 is not mergeable: the head branch is not up to date with the base branch.`

  No head moved; no state changed.
- So under the binding order of c.7369221838 (`#957 → #953 → #965 → #967`), each landing moves `main` and renders the *next* authorized head "behind". The only sanctioned way to advance a head is a merge-forward, and by the same ruling **a head move voids that PR's authorization**. Executing the order literally therefore costs three more merge-forward + re-authorization round trips, and each re-authorization re-creates the identical condition for the PR after it. #967 is additionally pinned "last" with "any head move on #967 voids this authorization."
- Nothing here is a check failure or a delta question. All four deltas were read and re-authorized; the only obstacle is GitHub's freshness setting.

### Dispositions for the seat
**(a) RECOMMENDED — land at the authorized frozen heads using `--admin`, waiving nothing but freshness.**
Per landing, in the binding order: read CircleCI per context at that exact head myself and require 17/17 `success` / zero non-success (the same read #957 just passed); then `gh pr merge --merge --match-head-commit <authorized-sha> --admin`, so a head move aborts rather than lands; verify by merge SHA; confirm the resulting tree carries that PR's named files.
Under M5 as written this is compliant: **the receipt names the head, the head does not move, and the rail at that head is green.** What `--admin` waives is a GitHub freshness setting — not a gate receipt and not a check. Conflict safety is real, not assumed: a textual conflict fails the merge instead of landing silently, and I verify each tree.
Cost: zero re-authorization round trips, zero drift, all four authorizations honoured exactly as frozen.

**(b) merge-forward each in order, re-request authorization per landing.** Accepts the round-trip tax explicitly: three further merge-forwards, three further gate requests, and a fourth if #967 also falls behind by then.

I hold at #953 until the seat rules. Nothing else in the queue is executed against a moved head, and the driver stays owner-stopped.
