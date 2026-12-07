# Battery #9 fence — predeclared

Pin of record: `5a692da011b6cf64846cb3ac927dea31255f9da4` (PR #1046 landed; T3 cure on `main`).
T3 cure head: `23e36baf97c2db0e1c962656ea59abd4170f161b`.
K7 cure head (pending gate): `4641901bc5c145532f58ab65c79e6e59e7b0fe4c`.

## Two classes

- **Class A — act-failure-halts.** The central leg is **T3** (save-dialog binding for system-hosted pickers). Its class is named in advance: *act-failure-halts* — a failed act halts the run; no retry, no fallback past the fence.
- **Class B — evidence legs.** All other legs collect evidence; a failure is recorded, not retried, and the run continues to the next leg unless the halt rule fires.

## Leg order

`T1 → T3 → T4 → T5 → R1 → R2 → P`

## Halt rule

The run halts immediately if any of the following holds:

1. A Class A leg (T3) reports an act failure — the act did not persist/commit as evidenced.
2. A leg's evidence is unreadable or ambiguous where the fence requires a named verdict.
3. The arming receipt is stale or an instrument is unproven at run open.

On halt: no further legs execute; teardown runs; the partial evidence is handed to Verification.

## Leg specifications

### T1 — launch / open
- **Expected evidence:** application launches and a window is located by identity (process evidence triple), foreground confirmed.
- **Fail-closed:** no launch evidence → halt before T3; no input sent.

### T3 — save-dialog binding (central, Class A: act-failure-halts)
- **Expected evidence:** save dialog bound by owner evidence (target or verified system host); filename typed; Save control activated by evidenced rectangle; file verified on disk at the dispatch path (contents compared when text was typed).
- **Fail-closed:** dialog not bound, Save control not evidenced, or file not persisted → halt; gesture "ok" is never evidence of persistence.

### T4 — focus evidence
- **Expected evidence:** foreground process re-evidenced against the target identity before each input step.
- **Fail-closed:** foreground is a different process or unidentified → `VERDICT_FOCUS_NOT_ON_TARGET`, zero further input.

### T5 — commit evidence
- **Expected evidence:** commit act (Save activation) is its own evidenced act, separate from typing; re-bind keys on the typed filename, not geometry.
- **Fail-closed:** re-bind without the filename in the dialog field, or unreadable field → refuse commit.

### R1 — in-window refusal capture
- **Context:** runs inside an enabled-control window against a live control plane.
- **Expected evidence:** the refusal itself is captured as its own artifact (named verdict + zero side effects).
- **Fail-closed:** refusal not captured as artifact, or any side effect observed → leg fails.

### R2 — enabled-control window dispatch
- **Context:** inside an enabled-control window.
- **Expected evidence:** a battery-owned dispatch executes, then STOP. No further action after STOP.
- **Fail-closed:** dispatch not battery-owned, or any action after STOP → leg fails and run halts.

### P — canonical form
- **Expected evidence:** final persisted artifact in canonical form (path + contents match dispatch spec).
- **Fail-closed:** non-canonical output → leg fails; evidence handed to Verification for scoring.

## Per-leg fail-closed summary

| Leg | Class | Halt on failure? | Evidence required |
|-----|-------|------------------|-------------------|
| T1 | B | no (record) | launch + window identity |
| T3 | A | yes | dialog bind + commit + persisted file |
| T4 | B | no (record) | foreground re-evidence |
| T5 | B | no (record) | commit act + filename re-bind |
| R1 | B | no (record) | refusal as artifact |
| R2 | B | yes (STOP breach) | battery-owned dispatch + STOP |
| P  | B | no (record) | canonical persisted artifact |
