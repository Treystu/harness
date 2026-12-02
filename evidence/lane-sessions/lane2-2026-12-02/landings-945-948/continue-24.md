# Lane 2 — continue 24 receipt (PR verdicts filed in place; #945–#948 verified; laptop-free scope stated)

Date: 2026-12-02 (UTC). Lane: **LANE 2, verification only**. No product code, no
merges, no edits to Lane 1's work product, no branch of the harness repo written.

## 1. What the owner asked, and what was done

Owner instruction carried in the fleet-launch relay (`c.7341621864`, quoting the
Lane 2 composer): post the independent verdicts for #941/#943/#944 on those PRs
so reviewers see head-green and parent-red in place, then state what Lane 2 can
still verify without the laptop seat.

| act | result |
|---|---|
| PR #941 verdict | `c.7341986084` |
| PR #943 verdict | `c.7341982912` |
| PR #944 verdict | `c.7341982930` |
| #295 landings filing | `c.7342147264` |
| #295 capability statement | `c.7342147237` |

## 2. Sweep correction (mine to own)

continue-23 filed main as `5e1ffaa5`. Main is now **`7ade2450`**. Merges after
`5e1ffaa5`, read from `git log --first-parent` at the fetched head:

```
7ade245 Merge #948: item-12, the send proves itself with a stamped receipt
576e029 Merge #947: read the probe verdict where the phase writes it
0c95bb7 Merge #946: store-only sensor hold is probed
1b259eb Merge #945: sensor hold releases on a fresh reading
728fe5d Merge #944: foreground defer and claim before desktop idle
```

#944 is merged (`728fe5d5`); #941 `514694dd` and #943 `ebe16920` remain open at
the heads this lane already verified, so those verdicts stand.

## 3. Landings verified this turn — post-merge verdicts owed

Pre-cure tree = each PR's own merge parent (`merge^1`) with only that PR's
`tests/` hunks applied. Own venv (pytest 9.2.0), own archive trees, no worktree.

| PR | head | pre-cure parent | cured head | pre-cure parent + tests |
|---|---|---|---|---|
| #945 | `c9a58c79` | `728fe5d5` | 367 passed | 6 failed (all six new tests) |
| #946 | `0485bf2e` | `1b259eb6` | 181 passed | 1 failed (the new test) |
| #947 | `d64ad92f` | `0c95bb7f` | 181 passed | 2 failed (the two edited tests) |
| #948 | `429f7c40` | `576e0297` | 196 passed | 9 failed (all nine new tests) |

Raw runs: `pr945-head.txt`, `pr945-parent.txt`, `pr946-head.txt`,
`pr946-parent.txt`, `pr947-head.txt`, `pr947-parent.txt`, `pr948-head.txt`,
`pr948-parent.txt`, `heads.txt`.

No test weakened, skipped or loosened; the parent trees carry the cured tests
only, so a pass there would have been a false green. Every cure in the current
pin is red before and green after on this host.

## 4. Capability statement (the ask's second half)

Can: exact-head verification of any pushed sha or PR against its own pre-cure
parent; suite regression; source-level claims (AST, diff, string absence); Lucas
Gate v2; census/register reads; static served-UI and MCP-schema audits.

Cannot: live `status.json` pin read-back (none exists on this seat); duty
claim/bind (`desktop_idle()` raises on `ctypes.windll`, no X server,
`bind_duty_session` refuses); live composer/select/send/hold-probe behaviour;
session persistence reads; console sign-in; therefore any DELIVERED verdict,
live pass or streak credit.

## 5. Gates

Lucas Gate v2 first on every filed text, each gated on its own bytes:

| filing | Lucas | sha256 |
|---|---|---|
| PR #941 comment | pass, `reasons: []` | `a14643c1…` |
| PR #943 comment | pass, `reasons: []` | `8909732b…` |
| PR #944 comment | pass, `reasons: []` | `c1fbdc65…` |
| #295 landings comment | pass, `reasons: []` | `b7de60f1…` |
| #295 capability comment | pass, `reasons: []` | `a5a166bd…` |

Product Jev after Lucas: `keyed: False | governor: False | ledger: True` →
**unavailable** on this seat. No pass claimed, no gated ruling made.

## 6. Not done, and why

- No live driver read: the surface is not on this seat (continue-23 §4 evidence
  unchanged; the device MCP inventory still offers no driver-status, served-UI or
  screenshot tool).
- No DELIVERED, no streak credit, no certification word: the pin's live behaviour
  is unobserved here.
- No comment on PR #948; it is merged and the owner asked for #941/#943/#944. Its
  verdict is filed on #295 and ready to mirror on request.

## 7. Scratch trees

Built at `.l2scratch/` inside the chat workspace (the seat refuses `/tmp`), used,
then removed; nothing from them is committed.
