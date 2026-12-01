# LANE 2 — continuation 13 (2026-12-01)

Verification only. No product code, no merges, no edits to Lane 1 work.

## Method that made attribution possible

CircleCI's v1.1 API is **publicly readable** for this repository
(`/api/v1.1/project/github/Treystu/harness?...` returns `oss: true`), while the
v2 job endpoint needs auth. Each failing job was therefore resolved as:
`builds?vcs_revision` → `build_num` → `/project/.../<build_num>` →
`steps[].actions[].output_url` → log entries. Attribution below is quoted from
those logs, not from check names.

## 1. PR #925 at `a4f0f154101e700005b92e0ee26e88fa762c2d37`

The rail moved from **3 failures** at the first read (~08:59Z) to **8 failures /
0 pending**. The brief's "three failing checks" describes the intermediate
state; all eight are characterised here.

### Shared root cause — 7 jobs

`test` and all six hermetic suites fail with one error:

```
ERROR: test_send_region_falls_back_to_the_stored_control_without_a_chip
       (test_freebuff_navigation.TierPrecheckTests)
  File "tests/test_freebuff_navigation.py", line 1832
    self.assertEqual(dispatch.send_region(Mock(size=(1800, 1131))), ...
  File "scripts/windows_freebuff_dispatch.py", line 5280, in send_region
    column = message_column_right(frame)
  File "scripts/windows_freebuff_dispatch.py", line 1147, in message_column_right
    scores.append((ImageStat.Stat(ImageChops.difference(before, after)).mean[0], x))
TypeError: first argument must be image or list
Ran 8959 tests ... FAILED (errors=1, skipped=70)
```

Identical test and traceback in builds **22513** (ubuntu 3.11), **22515**
(ubuntu-22.04 3.9), **22516** (`test`), **22521** (macOS 3.11), **22522**
(3.13), **22523** (3.14), **22525** (Windows 3.11).

**Classification: genuine defect introduced by this stacked change.**

- The hunk at `def send_region` (`@@ -5629,7 +5847,7 @@ class Dispatch`) adds
  `column = message_column_right(frame)` before `locate_chip`, and replaces the
  `located is None` branch's `return SEND_CONTROL` with
  `send_control_region(column, ...)`.
- At base `17a04fa4`, `send_region` returned stored `SEND_CONTROL` without any
  measurement, which is why the test passed there.
- The PR does not modify `tests/test_freebuff_navigation.py`, so an existing
  contract is broken rather than a flaky test perturbed.
- Cross-OS reproduction (Ubuntu 22.04/3.9, Ubuntu 24.04 3.11/3.13/3.14, macOS,
  Windows) excludes a single-runner or environment condition.

### Audit — derivative

Build **22520**: `R/R13: FAIL full suite green hermetically` (344.3 s), the
classifier quoting the same `ERROR:` and `FAILED (errors=1, skipped=70)`, and
`Jev Gate Result: FAIL (<95%)` with `R = 9.29/10`. R13 is red *because* the
suite is red; no separate defect is implied. Classified **derivative, not
independent**.

## 2. Settled rails

| PR | Head | CircleCI job state (authoritative) | GitHub status contexts |
|---|---|---|---|
| #923 | `3b2b192d…` | **9 success / 7 failure / 1 pending (audit)** | 9 / 0 / 8 at first read; 9 / 5 / 3 at 09:04Z, still publishing |
| #924 | `5c8b9424…` | **17 / 0 / 0** | 17 / 0 / 0 |
| #925 | `a4f0f154…` | **9 / 8 / 0** | 9 / 8 / 0 |

**Rail-truth finding:** #923's seven failing jobs were already terminal in
CircleCI (22545, 22548, 22549, 22551, 22553, 22557, 22558) while its GitHub
status rail still advertised 8 pending. The contexts then drained to 9/5/3
during this turn, confirming the lag rather than a different result. A reader
trusting only the status rail would have called this head "still running".

#923's failures are **not** #925's PIL error. They are four pre-existing tests
broken by the new surface state string, in a PR that changes only
`scripts/windows_freebuff_dispatch.py` and `scripts/windows_freebuff_watch.py`
(no test files):

- `test_surface_preflight.PreflightRefusalTests.test_a_launch_duty_waits_the_turn_out_and_sends_at_the_boundary`
  — `AssertionError: 'surface-verified-arrow-free' != 'surface-verified'`
- `test_an_absent_control_is_named`
- `test_the_boundary_wait_is_bounded_and_never_accepts`
- `test_freebuff_restart_reliability.DeliverWhenFreeTests.test_a_mid_turn_surface_never_prepares_or_sends`
  — `deliver_when_free` reaches `prepare_draft()`

## 3. Fresh census

- **main:** `17a04fa4d659909e8e5157dc4f91acf91efc83f1` — unchanged, re-read at
  the end of the turn.
- **Merges since continue 12: none.** Most recent merged PRs are #922
  (2026-11-30T20:06Z) and earlier.
- **55 open issues**, **7 open PRs** (685, 792, 837, 892, 923, 924, 925). No
  new PR.
- New #295 comment: **cycle 9** (`7306078152`, 09:00:19Z). Its own ancestry
  checks state the cure is not on `origin/main` and that `a4f0f154` and
  `3b2b192d` are not ancestors of main — consistent with the observed head.

**No landing exists**, so (a)–(f) remain **NOT EVIDENCED** and no re-score is
filed on unchanged evidence.

## 4. FED-UNIFICATION served-UI census

**NOT RUN.** Cycle 9 contains zero URLs; no served-UI origin or coordinate set
exists in #295, the ledger STATUS, or Lane 1's filings. Missing input: a
reachable served-UI origin (URL, or host:port with a live session, or explicit
serve instructions at a named commit) plus the coordinate set. No result was
inferred or simulated.

## 5. Gates and filing

- **Lucas Gate v2: PASS** on the exact submitted text — category `["5"]` at 9.5,
  other typed categories N/A, bias floors met, `model_called: false`.
  Submitted-text SHA-256 (with trailing newline):
  `74a1e2d4d60728c10a7267c90d12822d83869f2cf48f5ccba3971d10b8bbfe9e`
- **Product Jev: UNAVAILABLE** — `keyed: False | governor: False | ledger: True`.
  Filed as factual status, not a gated ruling; the posted body says so.

**Posted:** #295 comment **`7306155743`**
(https://github.com/Treystu/harness/issues/295#issuecomment-7306155743).

**Posted-body fidelity:** GitHub stripped the trailing newline — posted 5844
chars vs local 5845. `posted == local.rstrip("\n")` is **True**; posted SHA-256
`ab69fe1fad95704da544559d1fff12d94e556e530a7d32b65511b99026187a46`. No other
character differs. Gated text retained in `continue-13-body.txt`.
