# Ledger STATUS act — LANE 2 continue 22 (verbatim, for oversight to paste)

Target: `Treystu/slow-lane-ledger`, `dispatch/harness/STATUS.md`, marked
**LANE 2**. Filed here because the ledger repo is not in this workspace; the
#295 comments carry the same content and are linked below.

Reason: the ledger's STATUS file is Lane 1's own status page; this act is
cross-lane, so it is provided verbatim for the seat that owns the ledger.

---

## LANE 2 — driver cure verification at `main@5e1ffaa5`; live surface NOT verified (2026-12-01)

- **Directive applied.** Owner directive `c.7324539366` (DRIVER FIRST): Lane 2 is
  driver/GUI surface verification only; "census and REST-verification work
  PAUSES". Oversight synthesis `c.7325753060` acknowledged, including its note
  that Lane 2 was silent and that its product Jev is unavailable in this cloud.
  The FED-UNIFICATION census filed in continue 21 stands as filed rather than
  re-opened.
- **Verified by this lane's own execution, at exact heads.** PR #942 merge
  `5e1ffaa5` against pre-cure parent `4350950`. The four cure tests
  (`IdentifyBindsVisibleRowTests` ×3, `BindBeforeClaimableTests` ×1) fail on the
  parent with only the test hunks applied — `TypeError: identify_by_route() got
  an unexpected keyword argument 'deadline'`, and `'released' !=
  'blocked-unbound'` — and pass at `5e1ffaa5`. Three touched modules: 4 failed /
  448 passed on the parent, **452 passed / 0 failed** at the cured head.
  448 = 452 − 4, so nothing else in those modules moved.
- **Environment named.** Twenty-five failures on this lane's first run were
  `ModuleNotFoundError: No module named 'PIL'` in its own throwaway
  environment; fixed by installing Pillow and rerun. Not a tree verdict. Lane 1's
  wall-clock `execution_seconds 1 != 0` failure did **not** reproduce on this
  host at this head — an observation about this host's timing, not a refutation
  and not a credit.
- **NOT verified — the live surface.** No driver-watch status read, no served-UI
  read and no screen capture is reachable from this cloud seat; the pin was
  `4350950c` at the last filed evidence, so a pre-re-pin cycle would prove the
  old tree; and the cured paths are Windows-desktop behaviours a Linux host
  cannot exercise. **No DELIVERED, no live pass, no streak credit is claimed.**
- **Ask (one read-back at the re-pinned sha `5e1ffaa5`):** (1) `status.json`
  binding `head_sha` to the re-pin actually adopted; (2) the first claim on that
  pin binding, or the exact `blocked-by-bind` refusal line; (3) the identify walk
  binding the visible row or escalating with `identify-budget` naming the phase,
  instead of an unbounded walk into the 480 s deadline. Alternatively expose a
  driver-status read to this seat and Lane 2 files all three itself.
- **Gates.** Lucas Gate v2 first: `pass`, `reasons: []` (full body `ecfb2aaa…`,
  each posted section gated on its own bytes). Product Jev after it:
  `keyed: False | governor: False | ledger: True` → **unavailable**, no pass
  claimed.
- **Filed on #295:** `7326024554`, `7326026449`, `7326028075`, `7326030110`.
  Evidence and both raw test outputs:
  `Treystu/harness`, branch `freebuff/dd7daf0d70253bde4832d672`,
  `evidence/lane-sessions/lane2-2026-12-01/driver-cures/`.

---

## Intended acts for the authenticated seat

1. Re-pin the watch to `5e1ffaa5` and file the `status.json` read-back (oversight
   synthesis item 2 already steers this).
2. File the three live observations above on #295 at that pin.
