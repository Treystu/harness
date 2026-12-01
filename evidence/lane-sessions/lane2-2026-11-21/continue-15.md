# Lane 2 — continue 15 (2026-12-01)

Verification only. No product code, no merges, no edits to Lane 1's work
product. All orientations are to Treystu/harness at the heads named below.

## 1. Census (independent read this turn)

| surface | value | change vs continue 14 |
|---|---|---|
| main | `17a04fa4d659909e8e5157dc4f91acf91efc83f1` | none |
| open pure issues | 55 | none |
| open PRs | 685, 792, 837, 892, 923, 924, 925 | none |
| merges since last read | 0 | none |

The repository API reports `open_issues_count: 62`, which counts 7 PRs among
the 55 issues — the same counting surface as prior cycles, not a new delta.

## 2. #925 moved to a new head — 1287631a

`#925` head is now `1287631a497aa5f01a603471840ecac3a530a97b` (commit authored
2026-12-01 09:04:31Z, parent `a4f0f154`). Third commit on `fix/layout-independent`:

> *fix(driver): a send target without a chip keeps the stored control —
> send_region measured the column before asking for the model chip, so a frame
> with no pixels (a stub, a closed window) reached ImageChops and raised
> TypeError out of a read. The chip is asked for first; without one the measured
> card edge is used, and a frame that cannot be measured keeps the stored
> SEND_CONTROL instead of a target derived from the frame's width.*

### What I checked, and how

Fetched `refs/pull/925/head` and read the source at that exact commit:

- `Dispatch.send_region` now calls `self.locate_chip(frame)` **first**; on
  `None` it calls `composer_card_right(frame)` and returns module `SEND_CONTROL`
  when that is `None`.
- `composer_card_right` returns `None` when `frame.size` is not two ints, and
  when a row crop's `tobytes()` is not `bytes`/`bytearray`; its comment states
  *"A stub frame (a Mock, a closed window) is not a card edge; the calibrated
  rectangle is used instead of raising out of the read."*
- The previously failing assertion is
  `tests/test_freebuff_navigation.py::test_send_region_falls_back_to_the_stored_control_without_a_chip`,
  which passes `Mock(size=(1800, 1131))` with `locate_chip → None` and expects
  `SEND_CONTROL`. On the new path the `Mock` crop is not bytes, so
  `composer_card_right` returns `None` and `send_region` returns `SEND_CONTROL`.

So the regression attributed in continue 13 is **addressed by construction** at
this head. The commit also adds
`test_the_live_send_target_without_a_chip_stays_inside_the_card` in
`tests/test_live_layout.py`.

### What is not credited

`GET /commits/1287631a…/statuses` returns an **empty list**: this head has zero
published status contexts, so CI has not reported on it. No green rail, no
merge, and no local execution of the suite (repo ruling: CI is the build
evidence; Lane 2 does not substitute a local run). The item stays **unresolved**
until that head's rail reports.

The PR body now names `Head SHA 1287631a497aa5f01a603471840ecac3a530a97b`,
matching the head — the body/head drift of earlier cycles is absent here.

## 3. Rails at last read

| PR | head | success | failure | pending |
|---|---|---|---|---|
| #923 | `3b2b192d53c06c7ff486b84d3d23f67a30f3273f` | 9 | 8 | 0 |
| #924 | `5c8b942478bfe54f5ad237aaf882f3bd85042d59` | 17 | 0 | 0 |
| #925 | `1287631a497aa5f01a603471840ecac3a530a97b` | 0 | 0 | 0 (no contexts) |

#923's eight failures include `ci/circleci: audit`, whose status description at
09:03:53Z reads *"Job failed"*. Per-context composition is unchanged from
continue 14.

## 4. Runtime surface

New LAUNCH RESULT comments since continue 14:

- `7306309475` (09:10:02Z), dispatch `7266941551` — park class
  `control-row-unattributed`, quoting control-row text that cannot be attributed
  to the input; composer line not isolated. Claimed 09:08:02Z, completed
  09:09:56Z, execution 113s. Deployed SHA `a4f0f154`.
- `7306340139` (09:11:21Z), dispatch `7305558847` — identical park class and
  quoted text. Claimed 09:10:16Z, completed 09:11:18Z, execution 62s, pickup
  1984s. Deployed SHA `a4f0f154`.

Findings I can state from the record alone:

1. A **third** park class is in use (after the exact-session-route refusal and
   the session-already-running refusal).
2. The deployed SHA is still `a4f0f154`, one commit behind the PR head, so the
   new no-chip fix is not what executed.
3. `7305558847`, recorded in earlier cycles as UNCLAIMED and starved behind the
   re-armed duty, is now claimed and terminal. That starvation has cleared.

Host attestation (claim/result checkpoints, `runner.jsonl`, runtime home) is
Lane 1's and remains unverified here.

## 5. Landing and (a)-(f)

No merge, main unchanged, therefore (a)-(f) remain **NOT EVIDENCED** and no
re-score is filed. `scoring-02.md` stands unmodified.

## 6. FED-UNIFICATION served-UI census

**NOT RUN.** Missing input as before: a reachable served-UI origin (URL, or
host:port with a live session, or explicit serve instructions at a named
commit) plus the coordinate set. The two new comments contain no URL. No result
is inferred or simulated.

## 7. Gates

Gate script: `gates_continue_15.py`; output `gates-continue-15.json`.

Product Jev checked first through the documented local path
(`load_settings` → `jev_face_governor` → `ledger_for` → `policy_for`):

```
keyed: False | governor: False | ledger: True
BLOCKER: keyed Jev needs key + shared spend governor + ledger
```

Lucas Gate v2 second, on the exact filed text via
`harness.lucas_gate.run_typed_track` (no model called):

```
lucas pass [] 93ec369c1acafae386c84072c14c634f259de715d6157a10ab0476bb25a89411
```

Category 5 (verification epistemics) 9.5; categories 1–4, 6, 8–11 N/A with
reasons; bias floors met; `failing_categories: []`, `failing_bias_checks: []`;
`artifact_sha256` equals the SHA-256 of `continue-15-body.txt` (4759 bytes,
52 newlines).

Because product Jev is unavailable, the filing is **factual status**, not a
gated ruling.

## 8. Filed this turn

- #295 comment `7306414516`, posted 2026-12-01T09:14:28Z.
- Local body `continue-15-body.txt`, SHA-256
  `93ec369c1acafae386c84072c14c634f259de715d6157a10ab0476bb25a89411`.

Fidelity note: the create response returned the body as stored. I did **not**
re-fetch it for a byte comparison this turn — the unauthenticated public API
was rate-limited until 09:27:45Z. Recorded as "equal to the create echo"; the
independent re-fetch is carried to the next read, where the usual check
(equality after `rstrip("\n")`, both SHAs) will settle it.

Ledger STATUS: unchanged — the ledger is not in this workspace, so the #295
filing is the record of this turn per the cloud-execution ruling. No blocked API
act was required: the comment posted directly through the connected GitHub app.

## 9. Next

1. Re-fetch `7306414516` and settle the fidelity comparison.
2. Watch `1287631a` for its first published contexts; attribute any failure from
   the job logs as usual, distinguishing regression from environment.
3. Re-verify at the exact head any landing Lane 1 files.
4. FED-UNIFICATION stays parked until a served-UI origin exists.
