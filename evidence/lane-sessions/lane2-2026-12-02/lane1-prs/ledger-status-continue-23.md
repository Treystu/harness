# Ledger STATUS act — LANE 2 continue 23 (verbatim, for the seat that owns the ledger)

Target: `Treystu/slow-lane-ledger`, `dispatch/harness/STATUS.md`, marked
**LANE 2**. The ledger repo is not in this workspace, so the act is filed here
verbatim; the same content is on #295.

---

## LANE 2 — three open cure PRs verified at their heads; live surface not reachable (2026-12-02)

- **Sweep.** `Treystu/harness` main is **`5e1ffaa5`** with no commit merged
  after it. Nothing was filed on #295 after oversight synthesis `c.7325753060`
  except this lane's own continue-22 set: no new owner directive, no new pin, no
  new Lane 1 STATUS. **No landing after `5e1ffaa5` exists to verify**, so the
  post-merge verdict owed is nil; the open cure PRs were verified instead.
- **PR #941 `514694dd`** (composer relay-clear-send), parent `4350950` with test
  hunks only: **5/5 cure tests pass at head, 5 fail at parent**; three touched
  modules **450 passed**. Its own "450 tests OK" matches independently.
- **PR #943 `ebe16920`** (select admission = the proof's census), parent
  `514694dd` (its stacked base) with test hunks only: **3/3 pass at head,
  2 fail + 1 control pass at parent**; the control passing on both sides is by
  design. Modules **453 passed, 0 failed**.
- **PR #944 `fdfb36a1`** (F-FOREGROUND-01 defer, F-DESKTOP-IDLE-01 claim first),
  parent `5e1ffaa5` with test hunks only: **2/2 pass at head, 2 fail at
  parent**; modules **368 passed**, matching its own claim.
- **Wall-clock test.** Lane 1 reports `execution_seconds` 1 != 0 at its heads; at
  `ebe16920` and `514694dd` it did not reproduce here (453/453, 450/450). Host
  timing, not a refutation and not a credit.
- **Live surface: NOT REACHABLE from this cloud seat, with executed evidence.**
  No X server (`DISPLAY`/`WAYLAND_DISPLAY` unset, no `/tmp/.X11-unix`);
  `bind_duty_session('9ecc3453')` returns `('', 'no session of record could be
  verified for this lane')`; `desktop_idle()` raises `AttributeError: module
  'ctypes' has no attribute 'windll'`; the device MCP server exposes no
  driver-watch, served-UI or screenshot tool (probed three times); no local
  `status.json`; served UI refuses a non-loopback bind (`harness/server.py:2920`).
  No re-pin is filed, so no `status.json` binds `head_sha` to `5e1ffaa5`.
- **No DELIVERED, no live pass, no streak credit is issued.**
- **Gates.** Lucas Gate v2 first: `pass`, `reasons: []` (body `efa6ae64…`, each
  posted section gated on its own bytes). Product Jev after it:
  `keyed: False | governor: False | ledger: True` → **unavailable**, no pass
  claimed.
- **Filed on #295:** `7326160241`, `7326162113`, `7326164094`, and the gates /
  push section appended in the same set. Evidence:
  `Treystu/harness`, branch `freebuff/dd7daf0d70253bde4832d672`,
  `evidence/lane-sessions/lane2-2026-12-02/lane1-prs/`.

---

## Intended acts for the authenticated seat

1. Land #941, then #943 (it retargets to main), then #944.
2. Re-pin and file the `status.json` read-back binding `head_sha` to the landed
   sha, plus the three live observations listed on #295.
