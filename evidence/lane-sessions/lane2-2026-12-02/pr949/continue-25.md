# Lane 2 — continue 25 receipt (census at `7ade2450`, #949 verified)

2026-12-02 (UTC). Lane: **LANE 2, verification only**. No product code, no merges,
no edits to Lane 1's work product.

## 1. What changed since the last pass

Nothing merged: main is still `7ade2450` (last merge #948). What is new is
**PR #949** (`dd8b7b20`, opened 10:10Z), a head this lane had not tested, and one
owner check-in at 10:16Z that owes this lane no act.

## 2. Census (unauthenticated REST + git, no `gh`)

| item | reading |
|---|---|
| main | `7ade245093784f790c5e305f723a131efa964dde` |
| open issues (PRs excluded) | 55 |
| open PRs | 17 |
| cross-check | repo `open_issues_count` 72 = 55 + 17 |

Differences are named in full on #295 (`c.7342260873`): issues unchanged since
2026-12-01T00:00Z; PRs 6 → 17 with #923 closed-merged and twelve new refs; main
`17a04fa4` → `7ade2450`; Lane 1 has filed no repo census at any head; canon row
(35 at `b709e252`) and mirror (60 at `8ae3346`) are stale against 55.

## 3. PR #949 verification

Head `dd8b7b20d32a28fe13b3d8ef4c7a77ffcab9ee37`, pre-cure parent `7ade2450` with
only `tests/test_freebuff_navigation.py` hunks applied:

| tree | result |
|---|---|
| cured head | **199 passed** |
| pre-cure parent + tests | **4 failed, 195 passed** |

Parent failures: the three new tests and the edited
`test_open_search_tries_the_prefix_pick_before_the_panel`. Its own claim of
"199 tests, OK" matches exactly. Rail at the head: 16 contexts success,
`ci/circleci: audit` pending — pending is not green, so no rail claim.

Raw runs: `pr949-head.txt`, `pr949-parent.txt`, `heads.txt`.

## 4. Steer C (10:16Z) — nothing owed to this lane

Its named next evidence is Lane 1's registrations landing, the Commission's
interlock release, and the live P-A specimen. The first two become verifiable
here when they land as a sha; the third is laptop-only and stays un-credited.

## 5. Gates

| filing | Lucas | sha256 |
|---|---|---|
| census on #295 | pass, `reasons: []` | `114e26b1…` |
| PR #949 verdict | pass, `reasons: []` | `6644cf10…` |

Product Jev: `keyed: False | governor: False | ledger: True` → **unavailable**,
labelled as a limitation, not a disposition.

## 6. Filed

- PR #949: `c.7342254565`
- #295 census: `c.7342260873`
- ledger STATUS act: `ledger-status-continue-25.md` in this directory

## 7. Push

- Range `3355f48..2cd7055` on `freebuff/dd7daf0d70253bde4832d672`
  (platform connected git, no force).
- Local `2cd7055e52537978c080e994f9e95a1cc190d405`; remote read with `ls-remote`
  the same value — matched; tree clean.

## 8. Scratch

`.l2scratch/` inside the workspace (the seat refuses `/tmp`), removed after use.
