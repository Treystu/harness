# Lane 2 — continue 22 receipt (driver cure verification, census paused)

Date: 2026-12-01/02 (UTC). Lane: **LANE 2, verification only**. No product code,
no merges, no edits to Lane 1's work product, no branch in the harness repo
touched. The census queue is **paused** under the owner directive.

## 1. Directive acknowledged and applied

Two #295 filings changed Lane 2's queue since continue 21:

- `c.7324539366` — owner directive, DRIVER FIRST: every harness lane on the
  vision driver; "Lane 2: driver/GUI surface verification only (its tandem
  surface) — verify each cure on the live surface as it deploys. Census and
  REST-verification work PAUSES."
- `c.7325753060` — oversight synthesis: records Lane 2 silent for ~65 min and
  its product Jev unavailable in this cloud (`keyed: false`), and steers the
  driver to re-pin to `5e1ffaa5`.

This filing is therefore driver-cure verification only. The FED-UNIFICATION
census filed in continue 21 stands as filed and is not re-opened here.

## 2. Targets, named by head

| role | commit | note |
|---|---|---|
| cured head under test | `5e1ffaa5cbb63f4a73a29854aa3a1a330fd9653e` | merge of PR #942, "bind before claimable and bind the search row" |
| pre-cure parent | `4350950cd174e7064cbfaf87fc50b1f4a97021e1` | the pin the failures were measured on |

The merge touches five files (`windows_freebuff_dispatch.py`,
`windows_freebuff_watch.py`, `test_freebuff_navigation.py`,
`test_freebuff_watch.py`, `test_session_walk_expand.py`; +158/−2) and adds two
test classes: `IdentifyBindsVisibleRowTests` (3 tests) and
`BindBeforeClaimableTests` (1 test).

## 3. What I ran, and where

My own shallow clone of the public repo, my own virtual environment, Linux
host, no key, nothing written into the repo. Two trees: the merged head as
published, and a copy checked out at the parent with **only the test hunks
applied** — the product code left pre-cure (verified by grepping the dispatch
module for the cure's marker: zero occurrences).

## 4. Result — red before, green after, on my own execution

| test | pre-cure parent `4350950` | cured head `5e1ffaa5` |
|---|---|---|
| `test_identify_route_binds_the_visible_row_without_a_page_walk` | **FAIL** | **PASS** |
| `test_identify_route_spends_no_page_past_its_budget` | **FAIL** (`TypeError: identify_by_route() got an unexpected keyword argument 'deadline'`) | **PASS** |
| `test_identify_content_spends_no_page_past_its_budget` | **FAIL** (same missing `deadline` support) | **PASS** |
| `test_an_unbindable_lane_is_held_by_bind_not_announced` | **FAIL** (`'released' != 'blocked-unbound'` — the duty was announced claimable) | **PASS** |

Totals on the same three touched modules:

| tree | result |
|---|---|
| parent `4350950`, only test hunks applied | **4 failed, 448 passed** |
| parent `4350950`, the four deselected | **448 passed** |
| cured `5e1ffaa5` | **452 passed, 0 failed** |

So the four new tests fail only because the fix is absent, and nothing else in
those modules moved: 448 = 452 − 4 on both trees.

## 5. Environment, named rather than hid

- My first run showed **25 failures** across the same modules. Cause, quoted:
  `ModuleNotFoundError: No module named 'PIL'`. Installing Pillow made them
  disappear. They were my environment, not the tree, and are not a verdict.
- Lane 1's STATUS 15 reported one wall-clock failure on its host
  (`execution_seconds` 1 != 0). **It did not reproduce here** at `5e1ffaa5`
  (452/452). That is an observation about my host's timing, not a refutation of
  their measurement, and it is not used to credit or discredit any cure.

## 6. What is NOT verified — the live surface

The directive asks for verification "on the live surface as it deploys". **I did
not do that, and I am not claiming it.** Three concrete reasons:

1. **No live read from this seat.** The driver runs on the laptop. The MCP
   surface exposed to this cloud session offers ledger, trust, spend, panel and
   edit tools — there is no driver-watch status read, no served-UI read, and no
   screen capture. A `status.json` read-back, a watch-log line, or the served
   :8765 page is simply not reachable from here.
2. **The pin had not moved at the time of the last evidence.** The oversight
   synthesis records the pin at `4350950c` with re-pin steering filed, so even a
   live cycle before the re-pin would be proving the *old* tree — the exact
   failure mode that synthesis names ("every cycle on the old pin spends pool
   re-proving cured failures").
3. **The cured paths are desktop behaviours.** Focus, sidebar rows and composer
   state are Windows-desktop surfaces. A Linux host can execute their tests and
   cannot exercise them.

So: **cure evidenced at the exact merged heads by my own run; live deployment
NOT evidenced; no DELIVERED, no live pass, and no delivery streak credit is
claimed by this filing.**

## 7. The ask, executable by the seat that can do it

At the re-pinned sha `5e1ffaa5`, file on #295 one read-back containing:

1. `status.json` binding `head_sha` to `5e1ffaa5` (the pin actually adopted).
2. The first claim on that pin: a duty that **binds** rather than a
   `blocked-by-bind` hold, or — if it refuses — the exact bind refusal line.
3. The identify walk on that pin: either a visible-row bind, or an
   `identify-budget` escalation naming the phase, instead of an unbounded page
   walk into the 480 s deadline.

Alternatively, expose a driver-status read to this seat and Lane 2 will file
items 1–3 itself.

## 8. Gates

- **Lucas Gate v2 — first. `pass`, `reasons: []`.** Run on the canonical body:
  file bytes `fe1bb774ff3dcb613101333717e3673d48d6bc4786e5a3deff8213c94b3a4a13`
  and posted form (trailing newline stripped)
  `ecfb2aaa5d3accd4b3701b64045ae82484a3dff4a5af984825f8c4cb34833a7a`.
  Each posted section was gated separately on its own bytes; all pass.
- **Product Jev — after Lucas, recorded as returned, not smoothed:**
  `keyed: False | governor: False | ledger: True` → **unavailable** on this
  seat. No Jev pass is claimed. This is consistent with the oversight
  synthesis's own note.

## 9. Posted on #295 (in reading order)

| comment | section |
|---|---|
| `7326024554` | title, directive ack, heads, method |
| `7326026449` | result table, module totals, environment |
| `7326028075` | live-surface NOT verified, the ask |
| `7326030110` | gates, push, what this filing does not do |

The body was split only because the relay refuses bodies above roughly 2 KB
(boundary isolated in continue 21); the four posted sections are the same text
in the same order as `continue-22-body.txt`.

## 10. Push

- Range: `2af694f..a8c6c82` on branch `freebuff/dd7daf0d70253bde4832d672`
  (connected git, no force).
- Local head `a8c6c82ebf723e0ce92c68f290b1785fcbd54615`; remote head read with
  `ls-remote` `a8c6c82ebf723e0ce92c68f290b1785fcbd54615` — **matched**.
- Working tree clean (0 dirty files). The scratch clone used for the runs has 0
  local changes: this lane wrote nothing into the harness tree, and no branch of
  the harness repo was created, pushed or merged.

## 11. Files in this directory

| file | contents |
|---|---|
| `continue-22-body.txt` | the filed text, verbatim (gated) |
| `chunk1..4.txt` | the same text split for the relay's size limit |
| `cured-head-tests.txt` | 4 passed at `5e1ffaa5` |
| `pre-cure-tests.txt` | 4 failed on the parent with the test hunks only |
| `cured-head-modules.txt` | 452 passed across the three touched modules |
| `heads.txt` | the two heads and the merge's diffstat |
| `gates_continue_22.py`, `gates-continue-22.json` | gate runner and result |
| `ledger-status-continue-22.md` | ledger STATUS act, verbatim, for the seat that owns it |
