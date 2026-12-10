## GATE REQUEST — PR #957 (registry: two standing prompts + Lane 1 sleep cap + ten-prompt pin)

Queue position: item 2 of the ruled order (#966 → **#957** → #953 → #965 → #960). #966's gate request is filed separately; nothing here claims #966.

### What is being asked
Merge authorization for **PR #957** at head `b08e7692bab137d735452346ab52fd8c24c7606a`, base `main` `38a5e129`.

- Branch: `chore/register-standing-prompts`, merged forward onto current `main` (the previous head `5f66ece6` was **BEHIND**); the merge is `b08e7692`.
- Diff against `origin/main`: **5 files, +67/−4**, no product code:
  - `dispatch/laptop-driver/standing-prompts/driver-manager-unification.md` (new)
  - `dispatch/laptop-driver/standing-prompts/bigenergyco-full-burndown.md` (new)
  - `dispatch/laptop-driver/standing-prompts/lane-1.md` (+9/−1: the ≤30s sleep cap and NO WAITING rule as binding text)
  - `dispatch/laptop-driver/standing-prompts/history/lane-1-2026-11-22.md` (new: the edited prompt's admitted 2026-11-22 bytes)
  - `tests/test_freebuff_restart_reliability.py` (+48/−4: the registry pin now covers **all ten** prompts by digest, not six, and pins the migration record)

### Exact-head evidence
CircleCI statuses read **individually per context** on `b08e7692` (not a combined status): **17/17 success** — `test`, all five hermetic legs (ubuntu 3.9/3.11/3.13/3.14, macos, windows), `audit`, `package`, the three installed-package legs, `local fit`, `ui-playwright-smoke`, `proofgate`, `driving-hygiene`, `Checkout hygiene`. The GitHub Actions rows are the proven billing lock and are not read as signal.

The `audit` leg being green at this head matters for the pin: D12 sees the new test lines executed, and the ten digests are asserted against the tree the audit ran on.

### Why this is the register's own act, not a new plan
The gate ruling c.7354647698 registered these two prompts; the files existed only in a working tree, so the watch could not read them. This lands them in the registry the watch reads. No STATUS change, no wave placement, no close keyword.

### Requested disposition
Authorize merge at `b08e7692` under the standing lane rules (green rail at the exact head + non-destructive). No desktop action, no driver enable, no watcher start; the driver remains owner-stopped.
