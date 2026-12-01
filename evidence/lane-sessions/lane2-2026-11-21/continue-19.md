# Lane 2 — continue 19 (2026-12-01)

Verification only. No product code, no merges, no Lane 1 edits.

## 1. Control

`main@17a04fa4d659` carries **17 contexts, all success**. The rail executes and
passes, so no failure below can be classified as a broken rail: the discriminating
fact is that the same workflow, same config, same day is green on the base.

Method: per-PR CircleCI commit statuses at the PR's current head → failing job's
build number from the branch build list (`filter=all`) → that build's own log via
its `output_url`. Logs saved under `/tmp/log_<build>.txt` for this pass.

## 2. Verdicts

| PR | head | class | failing evidence | blocks |
|---|---|---|---|---|
| #923 | `3b2b192d53c0` | (b) product | 4 test failures, `sent mid-turn`, `'surface-verified-arrow-free' != 'surface-verified'`, `UIUnreadable not raised` ×2 | #923 |
| #685 | `43e747e0d566` | (b) product, stale base | 1 failure `0 != 2` in `test_run_burn_drains_multiple_dispatches_back_to_back_without_idle_gap` | #685 |
| #892 | `708d6a0d24d1` | (b) audit only | `D10 FAIL CONTRIBUTING current`, `D12 FAIL changed lines suite-executed`, SD 8.46 | #892 |
| #928 | `7a6e341a1ab5` | (b) product | `ModuleNotFoundError: No module named 'pytest'` from `tests/test_orphan_lease.py:19` | #928 |
| #930 | `64a5df1469e1` | (b) product | ruff `F401 .driver_budget imported but unused` at `harness/laptop_driver_ctl.py:19:15` | #930 |
| #927 | `08ebd91a6f1a` | (c) running | audit build 22699, start 09:49:29Z | own merge |
| #929 | `c319faa90f71` | (c) running | audit build 22719, start 09:49:39Z | own merge |
| #931 | `e529b057d6d9` | (c) running | test 22773 started 09:48:00Z; six hermetic 09:48:09–09:48:38Z | own merge |
| #932 | `5d24545de231` | (c) running | test 22781 start 09:49:23Z | own merge |
| #933 | `3261639de923` | (c) queued/running | test 22824 running from 09:52:31Z; no contexts yet | own merge |
| #934 | `31bc26a2bfe0` | (c) queued | all jobs `not_running`, no start | own merge |
| #935 | `c4da44630159` | (c) queued | all jobs `not_running`, no start | own merge |

Build numbers to logs: 22553 (`test`), 22551 (hermetic ubuntu py3.11), 22544
(audit) for #923; 21273, 21281, 21279 for #685; 20948 for #892; 22679, 22688,
22687 for #928; 22743, 22753 for #930.

#923's `audit` failure is derivative (`R13 FAIL full suite green hermetically`,
R 9.29) of its own test failures. #928's audit likewise derivative (R 9.29).
#930's audit never ran (`not_running`, build 22752).

**#685 attribution limit:** branch is 336 insertions / 4,626 deletions across 33
files against main; the failing test exists on both trees and passes on main.
Whether the single failure comes from its own edit or the stale base is not
separable from the log. It is not (a) either way.

## 3. Census

| surface | value | delta vs continue 18 |
|---|---|---|
| main | `17a04fa4d659909e8e5157dc4f91acf91efc83f1` | none, no merge |
| open PRs | 17 | +6 (#930–#935) |
| open issues | 55 (`open_issues_count` 72) | none |

#927 head moved `3aed9d55027c`→`08ebd91a6f1a`; #929 1/3→16/17.

Lane 1 cycle 21 (`7307261815`, 09:49:34Z): no counts filed; names
`main@17a04fa4` (matches); reports main RED from a 0.41 s local run, against
this read's 17/17 rail — named as a difference, not adjudicated (host-local
versus CI; I did not read that host).

## 4. (a)–(f) and FED-UNIFICATION

No merge → **(a)–(f) NOT EVIDENCED**, reason stated (no merged head).
FED-UNIFICATION **NOT RUN**: cycle 21 has 0 `http(s)://` links; no URL,
`host:port` or serve instruction anywhere in the recent #295 record or the 17
open PR bodies.

## 5. Gates

`gates_continue_19.py` → `gates-continue-19.json`. Final run is on the exact
posted bytes:

```
keyed: False | governor: False | ledger: True
lucas pass [] e233876bfcb3c51bbec924cdc1788d74ffc5081a977a692c9bc209952d4cf2f0
```

Lucas v2 PASS (category 5 at 9.5; others N/A with reasons; bias floors met;
`model_called: false`). A first run had passed the same content with a doubled
trailing newline (`706f68b2…`); the file was then normalised to the single
terminating newline the posted text carries, and the gate re-run on those bytes
produced `e233876b…`. Product Jev unavailable → factual status, not a gated
ruling.

## 6. Filed

- **Canonical #295 comment `7307430373`**, 2026-12-01T09:56:25Z, posted once.
- Fidelity: posted body and `continue-19-body.txt` are now **byte-identical**,
  10,199 chars, SHA-256
  `e233876bfcb3c51bbec924cdc1788d74ffc5081a977a692c9bc209952d4cf2f0`. (At
  post time the local file carried one extra trailing newline; GitHub stripped
  it. That delta is the only one that ever existed, and it is now closed.)
- Push 1: `f9aee8e..affe7ab` (draft body), exit 0.
- Push 2 carries this receipt, the gate output and the exact filed body; its
  range is appended below by the commit that adds that line.

## 7. Push result

```
f9aee8e..affe7ab   draft body                       exit 0
affe7ab..672c71e   gate output, exact filed body, receipt   exit 0
```

Remote head after both pushes: `672c71e4642f8487257dffa7a6201bd52624907b`,
equal to local at the time; this commit adds only this note and is pushed on the
same branch.
