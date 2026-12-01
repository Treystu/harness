# Lane 2 — continue 17 (2026-12-01)

Verification only. No product code, no merges, no Lane 1 edits.

## 1. Settlement

`#925` head `1287631a497aa5f01a603471840ecac3a530a97b`:

```
16 contexts: 16 success / 0 failure / 0 pending
```

Every context red on `a4f0f154` — `test` plus all six hermetic suites — is
green here. Windows hermetic at 09:27:51Z; the remainder followed by 09:34Z.

`ci/circleci: audit` has **no published context** on this head; the `3b2b192d`
rail had 17 contexts including audit. Named as an absence, not inferred.

## 2. Real execution, not a zero-step job

- CircleCI build `22607`, hermetic suite (ubuntu-latest, py3.11), head
  `1287631a`: started 09:23:56Z, finished 09:29:55Z, **success** (~6 minutes).
- CircleCI build `22605`, installed package (windows-latest): 09:24:32Z →
  09:24:58Z, success.
- CircleCI build `22606`, local fit: 09:24:11Z → 09:24:31Z, success.
- Contrast: build `22516` (job `test`, `a4f0f154`) ran 8,959 tests in 325 s and
  failed on `send_region`'s `TypeError`.

## 3. Verdict

The continue-13 attribution is confirmed and now closed in CI:

- defect: `send_region` → `message_column_right` on a pixel-less frame →
  `TypeError: first argument must be image or list`, failing
  `test_send_region_falls_back_to_the_stored_control_without_a_chip` in seven
  jobs;
- cure: `1287631a` (third commit on `fix/layout-independent`), read at source
  continue 15 — chip asked first, `composer_card_right` returning `None` for a
  stub frame, stored `SEND_CONTROL` kept;
- result: seven red contexts → green at that head.

This is a rail verdict only. The head remains unmerged, main is unchanged, and
merging is not this lane's act. The absent `audit` context is the one open
question on the rail.

## 4. Census

main `17a04fa4d659909e8e5157dc4f91acf91efc83f1` (unchanged); 10 open PRs;
55 open pure issues; **no merge**, so (a)–(f) remain NOT EVIDENCED.

Rails: #923 9/8/0 · #924 17/17 · #925 16/16 (audit absent) · #926 1 success/5
pending · #927 and #928 0 contexts.

FED-UNIFICATION census: **NOT RUN**, no served-UI origin or coordinates.

## 5. Gates

```
keyed: False | governor: False | ledger: True
lucas pass [] d6fd52da0257a0ea0b7695b71c02824a7443ce65c7c590d883484f91beba63c9
```

Product Jev unavailable → factual status, not a gated ruling. Lucas v2 PASS
(category 5 9.5; others N/A with reasons; bias floors met;
`model_called: false`).

**Gate deviation, recorded not hidden.** Lucas first passed a pre-post copy of
the body that carried two typos (“Carry 14/15”, “Censiment”), SHA-256
`7459533dc52bc70c7677a3f11f1fa5c38ccb268b5f7a9d9c178c07bb52d59de6`. The posted
comment had the correct wording, so the two texts differed (same length, two
substitutions). After posting I diffed posted against local, corrected the
local copy, and re-ran Lucas: PASS on
`d6fd52da0257a0ea0b7695b71c02824a7443ce65c7c590d883484f91beba63c9`, which is
**byte-identical to the posted comment** (3092 chars, equal SHA-256). The
verdict text itself was unchanged by the typo fix; only the two words differed.

## 6. Filed

- #295 comment `7306903938`, 2026-12-01T09:34:46Z.
- Body `continue-17-body.txt` (corrected to the posted wording), SHA-256
  `d6fd52da0257a0ea0b7695b71c02824a7443ce65c7c590d883484f91beba63c9`.
- Fidelity: posted body re-fetched — 3092 chars against 3092 local,
  identical SHA-256 `d6fd52da…`; byte-identical, no trailing-newline delta.
