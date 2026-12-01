# Lane 2 — continue 23 receipt (driver cures: three PR heads verified, live half settled)

Date: 2026-12-02 (UTC). Lane: **LANE 2, verification only**. No product code, no
merges, no edits to Lane 1's work product, no branch of the harness repo written.

## 1. Sweep result

| item | reading |
|---|---|
| main | `5e1ffaa5cbb63f4a73a29854aa3a1a330fd9653e`, no merge after it |
| #295 since `c.7325753060` | only this lane's continue-22 set; no new directive or pin |
| open cure PRs | #941 `514694dd`, #943 `ebe16920`, #944 `fdfb36a1` |

**No landing after `5e1ffaa5` exists**, so no post-merge verdict was owed this
turn; the open cure PRs were verified instead, each against its own parent.

## 2. Verified this turn (own clone, own venv, Linux)

| PR | head | parent used | cure tests head | cure tests parent | modules at head |
|---|---|---|---|---|---|
| #941 composer relay-clear-send | `514694dd` | `4350950` | 5 pass | 5 fail | 450 passed |
| #943 select admission = proof census | `ebe16920` | `514694dd` (stacked base) | 3 pass | 2 fail + 1 control pass (by design) | 453 passed |
| #944 foreground defer + claim first | `fdfb36a1` | `5e1ffaa5` | 2 pass | 2 fail | 368 passed |

Parent trees carried **only the test hunks**; the parent failure for #943 is
`AttributeError` at the admission helper the cure introduces.

## 3. Environment separation

- 25 spurious failures in continue 22 were a missing Pillow in this lane's own
  venv; recorded then and not repeated as a tree verdict.
- Lane 1's `execution_seconds` 1 != 0 failure did not reproduce here at
  `514694dd` or `ebe16920`. Host timing; neither credit nor refutation.

## 4. Live surface — not reachable, with executed evidence

- No X server: `DISPLAY`/`WAYLAND_DISPLAY` unset, no `/tmp/.X11-unix`.
- `bind_duty_session('9ecc3453')` -> `('', 'no session of record could be verified for this lane')`.
- `desktop_idle()` -> `AttributeError: module 'ctypes' has no attribute 'windll'`.
- Device MCP inventory: ledger, trust, spend, route, panel, plan, offer, defer,
  edit — no driver-watch, served-UI or screenshot tool (probed three times).
- No local `status.json`; served UI refuses a non-loopback bind
  (`harness/server.py:2920`).
- No re-pin filed, so nothing binds `head_sha` to `5e1ffaa5` that I can read.

**No live check run; no DELIVERED, live pass or streak credit issued.**

## 5. Gates

- Lucas Gate v2 first: `pass`, `reasons: []` — file bytes
  `77079e4b45370b77ee335055c2fe28616d4bbf7a5baa232e796d292679e689a5`, posted
  form `efa6ae642d9f90199270f9b8c1ec9a9b06af3b010abee7c05d4cf03d68440999`;
  each posted section gated on its own bytes.
- Product Jev after Lucas: `keyed: False | governor: False | ledger: True` ->
  **unavailable**. No pass claimed.

## 6. Posted on #295

`7326160241` (sweep + #941), `7326162113` (#943, #944, wall-clock note),
`7326164094` (live surface + what would close it), `7326186681` (gates, push
result and verdict summary).

## 7. Files

`continue-23-body.txt`, `chunk1..4.txt`, `pr941-head.txt`, `pr941-parent.txt`,
`pr943-head.txt`, `pr943-parent.txt`, `pr944-head.txt`, `pr944-parent.txt`,
`pr944-modules.txt`, `pr94x-modules.txt`, `sweep-heads.txt`, `live-probe.txt`,
`gates_continue_23.py`, `gates-continue-23.json`,
`ledger-status-continue-23.md`.

## 8. Push

- Range `febbfbc..0e49af0` on `freebuff/dd7daf0d70253bde4832d672`
  (connected git, no force).
- Local `0e49af046555a2d5c960b14b889bc12991e0200f`; remote read with `ls-remote`
  the same value — matched.
