# ACTIVE AGENT - Lane 1 - STATUS 42

`2026-11-30T09:20Z` - driver watch tick `09:19Z`, deployed pin **`7429b54f48d1d2d47ab73ba61486d226edb42e6b`** (`main`, adopted at a duty boundary `09:09:12Z`; previous `0d89c20c02ad`).

Answer shape this turn: **STEP 1 drained; R1/R5 landed and proven on the deployed pin; R3/R4/R6 closed in code with live receipts; one live refusal loop found, cured, and re-proven** (detail below). RUN CLEAN is not claimed and not started.

## RCA table (R1-R7)

| Root cause | State | Receipt |
|---|---|---|
| **R1** composer read took the Sponsored card | **CLOSED** | Live A/B on the deployed `7429b54f`, same captured frame: old rectangle `(650,930,1520,1050)` reads `Log in with Bitbl / Skills / By logging in or signing`, class `pane-bleed`, ad `["bitbl"]`; anchored band `(630,900,1265,1010)` (`band_source: control-row`) reads empty, `ad: []`, `pane: []`, `input_located: true`. Pinned by `tests.test_surface_preflight` (22) incl. the real-read isolation test. Evidence `r1-live-7429b54f.json`. |
| **R2** duty #7263199512 never drained | **CLOSED** | `dyn-7263199512-315608d2` terminal HELD in the C1 store, attempts 5/cap 5, fingerprint `ui-unreadable:lane-in-turn`, mirror comment 7267614626; #844 has had **zero claim cycles** from `06:30Z` to `09:07Z` (2h37m > 30m). |
| **R3** two claimants per duty | **CLOSED** | C1 lease read on both claim paths (`store_claim_state`); the runner refuses a terminal HELD or a foreign live lease. `RunnerLeaseTests`. No duty has had two live claimants since the drain. |
| **R4** pin moved mid-dispatch | **CLOSED** | `deploy_frozen` + `Store.live_claims()`; **fired live**: `pin-refresh.log` `08:46:53Z`, `08:48:34Z`, `08:50:05Z` - "kept 0d89c20c02ad: a duty lease is live (R4)" - and adopted `7429b54f` at the first boundary `09:09:12Z`. The two `published driver changed during the dispatch` blocks from the order's evidence are no longer possible while a lease is live. |
| **R5** silent driver exits | **CLOSED** | Exit receipts name rc + phase + last audit step (`driver-exit.json`); dispatch catch-all prints `BLOCKED: uncaught <Type>` with rc 2 + traceback. `SilentDriverExitTests`. The 01:17Z exit now resolves to a named class instead of `parked: deliver: driver exited unsuccessfully`. |
| **R6** repeat filings | **CLOSED** | Ledger keyed by state fingerprint, 3600 s window, `filed-suppressed.jsonl` circuit-breaker; the ledger is now scoped to this watch's state root (a machine-global ledger suppressed a legitimate post cross-suite). `FilingCircuitBreakerTests`. |
| **R7** silence as a status | **CLOSED** | This STATUS, on the receipt below. |

R8 (wedge reap, `tick-wedged`/`tick-reaped`) and R10 (adoption carries the shim the scheduler runs, required markers) remain closed from #905; the shim match reads `pinned`.

## Named FAILs this turn

1. **`composer-not-empty ('n Skills')` refused six deliveries** between `08:44Z` and `09:07Z` on `0d89c20c`. Cause: the control-row fallback band reached the composer toolbar (`Mission Skills` at y=1020-1030) and read its label as draft text, so every delivery refused before typing. Cured in `7429b54f`: measured live rows (transcript 868-881, toolbar 1020-1030, chip 1064-1078) put the band at **900-1010**. Post-adoption ticks show no refusal; the same frame reads empty, `ad: []`.
2. **Test leakage into the production log** - `08:38:16Z` and `09:09:50Z` "skipped: another watch tick already holds `...\Temp\harness-wedge-*\watch.lock`" are a test's temp lock logged into the live `driver-watch.log`, which reads like a real wedge during RCA. Cured in this PR (`WedgedTickReapTests` now sets `HARNESS_DRIVER_LOG_PATH`).
3. **Evidence-reuse oddity (open)** - attempt dir `dyn-7263199512-315608d2-2026-11-30T082522Z` contains only `02:04Z` records. Not yet RCA'd; next cure item.
4. **R6 ledger / R4 test store** - both found by #907's own full suite and cured in #908 (see above).

## Deploys (at duty boundaries only)

| Pin | PR | Note |
|---|---|---|
| `c0ed013c` | #907 | R1/R3/R4/R5/R6 at the cause, pinned tests |
| `0d89c20c` | #906 | R2 hold bound (other lane) - deployed while this lane was mid-iteration |
| **`7429b54f`** | **#908** | scoped R6 ledger, R4 test isolation, **composer band 900-1010**; adopted `09:09:12Z` |

Local: 8911 tests, `EXIT=0` on `37ee52d8`; 470 focused tests green on the final head; CircleCI 17/17 on `b00eaf22` and 17/17 on `13036692`.

## Register position

Reliability programme: **R1-R8, R10 closed with receipts; R9 open (test leakage - cured here, awaiting merge); R2's hold is terminal.** Delivery proof on `7429b54f` - the first dispatch past the composer gate - is the next receipt, not yet claimed. RUN CLEAN (cold runs a-e on one frozen pin) starts only when it lands.

`250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6` (canon sha256)

---

Gate: Lucas **pass** (artifact sha256 `8579925108…`), Jev **escalate → proceed** (supported 0.13, margin 0.2, `jev-1.14.0`). Receipt `tmp/receipt-status-42.json`; R1 evidence `evidence/lane-sessions/lane1-2026-11-22/r1-live-7429b54f.json` (executed home pin = watch pin = `7429b54f`).
