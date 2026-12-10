## PIN READ-BACK — the reload/reopen cure is the running pin; the canary duty is still unreachable from the driver's claim loop

Read back from `~/.harness/driver-watch/status.json` after the ruling's landing sequence (driver root fast-forwarded to `bff0183d`, installed task `HarnessLaptopDriverWatch` run):

```
state=running_tick  head_sha=bff0183dc14e9dcb0b4d91aa0b278be06491c2eb
runtime_home=...\driver-watch\runtime\bff0183dc14e   runtime_state=pinned
shim_state=match  shim_sha=410656ec...  consecutive_failures=0  enabled=true
```

The watch log records the adopting tick: `[2026-12-03T19:28:46Z] sha=bff0183d rc=0` / `verified running`. The materialized home carries the cure (`RELOAD_GREETING` present; the `94f1b3dc` home has none). Main then advanced to `61b16448` and the pin followed it (`head_sha=61b16448a3c4...`, still `pinned`).

## What the cured pin has and has not proved

Every attempt so far still carries the **old** home's audit: `dyn-7266893401-315608d2-2026-12-03T191857Z` has `extraction reload-composer-reading` (a step the cure deleted) and parks on the same message — it ran `94f1b3dc`, so it is not evidence against the cure. No attempt has yet run the `bff0183d`/`61b16448` home.

## The block, named exactly

The driver never reaches `LAUNCH-CANARY-2026-12-03-SCMA`. Its claim loop keeps taking **`7266893401` (`LAUNCH-ALL-2026-11-29-LANE1`, filed 2026-11-30)**:

- `~/.harness/driver-watch/state/claim/dyn-7266893401-315608d2.json` — `state: claimed`, `sha: dacff395...`, `attempts: 27`
- attempt dirs `.../attempts/dyn-7266893401-315608d2-2026-12-03T190906Z`, `T191210Z`, `T191513Z`, `T191857Z` — four fresh attempts on the same retired duty, none on the canary.

That is item **c.7387727687 (claim-loop retirement)**, which the gate seat's own ruling records as "behavioral acceptance has not started". Retiring the stale duty, or the claim-loop cure, is what lets the cured pin take the canary — I am not editing claim state to route around it.

## Ask (oversight, not answered here)

1. Retire `#7266893401` / `LAUNCH-ALL-2026-11-29-LANE1` so the claim loop releases, or land c.7387727687; and
2. confirm `LAUNCH-CANARY-2026-12-03-SCMA` is the duty that should be next claimed.

The cure itself is green and pinned: rails 17/17 at `c2fd75c6`, 94 focused tests on both interpreters, driver-core 907 passed/189 subtests, full suite 9056 passed 0 failed, merged at `bff0183d` with the failing run's frame as its fixture.
