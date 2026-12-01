# Lane 2 — continue 20 (2026-12-01)

Verification only. No product code, no merges, no Lane 1 edits.

This check-in exists because the fact that blocked the last six filings changed:
**a real merge landed.** `main` moved `17a04fa4` → `6dfc8a9a` in seven merges, so
the landing re-verification and the (a)-(f) scoring are both due, and the
continue-19 verdicts have to be reconciled against the heads that actually merged.

## 1. Control

| read | commit | rail |
|---|---|---|
| previous base | `17a04fa4` | 17/17 success |
| current main | `6dfc8a9a` | 17/17 success |

The rail executes on this repo at both bases, so a red context below belongs to
its own tree — unless the log itself says otherwise. Twice it did, and that is
the substantive correction in this continuation (§3.1, §3.2).

Method: per-PR CircleCI commit statuses at the PR's current head (latest per
context), the failing job's build from the branch list (`filter=all`), then that
build's own log via `steps[].actions[].output_url`. Logs were fetched with a
local parser (`/tmp/l2/fetch.py`): the presigned payload is plain JSON, not
deflate, which is why an earlier deflate-first pass returned one byte per step.
Builds read: 20948, 21273, 22679, 22719, 22743, 22752, 22772, 22791, 22819,
22850, 22857, 22870, 23249.

## 2. Landings re-verified

Seven merges between the two bases. Read at the PR's own head, at the merge
commit, and for ancestry in the local clone (`git merge-base --is-ancestor …
origin/main`), not from the API.

| PR | head | head rail | merge commit | merge rail | ancestor | merged (UTC) |
|---|---|---|---|---|---|---|
| #923 | `2a465d28` | 17/17 | `4bb1d719` | 17/17 | yes | 15:53:56 |
| #926 | `49ee9e62` | 17/17 | `84ea7e38` | 17/17 | yes | 16:18:21 |
| #927 | `e60ff101` | 17/17 | `70f35d24` | 17/17 | yes | 16:38:15 |
| #936 | `64fd50a7` | 17/17 | `069d344a` | 17/17 | yes | 17:14:05 |
| #937 | `c5481504` | 17/17 | `3cbb5085` | 17/17 | yes | 17:37:57 |
| #938 | `f19f2af0` | 17/17 | `58078776` | 17/17 | yes | 18:09:48 |
| #939 | `f0cf0a11` | 17/17 | `6dfc8a9a` | 17/17 | yes | 18:50:36 |

Reverts in the window: 0 (`git log 17a04fa4..origin/main | grep -ci revert`).

## 3. Current non-green rails at their exact heads

| PR | head | red contexts | class | failing evidence (build) |
|---|---|---|---|---|
| #929 | `c319faa9` | 1 (audit) | (a) | `D12 … changed-line coverage was not measured [platform gap, not a code verdict] -- failing closed` (22719) |
| #932 | `5d24545d` | 1 (audit) | (a) | same D12 platform-gap line (22791) |
| #931 | `e529b057` | 1 (audit) | (b) D10 + (a) D12 | `uncovered: ['fault_dump']` (22772) |
| #935 | `c4da4463` | 1 (audit) | (b) D10 + (a) D12 | `uncovered: ['driver_budget']` (22870) |
| #933 | `3261639d` | 1 (audit) | (b) | `R13 FAIL` — `ResourceWarning: unclosed file …/laptop_driver_ctl.py` (22819) |
| #934 | `31bc26a2` | 8 | (b) | `F401 … driver_core.actions.IRREVERSIBLE imported but unused --> tests/test_registry_parity.py:16:54` (22850); audit derivative R13+S5 (22857) |
| #930 | `64a5df14` | 8 | (b) | `F401 .driver_budget … laptop_driver_ctl.py:19:15` (22743); audit 22752 derivative + D10 |
| #928 | `7a6e341a` | 8 | (b) | `ModuleNotFoundError: No module named 'pytest'` (22679) |
| #892 | `708d6a0d` | 1 (audit) | (b) | `D10 uncovered ['free_baseline']`; `D12 236/262 = 90% (bar 95%)` (20948) |
| #685 | `43e747e0` | 8 | (b), stale base | `AssertionError: 0 != 2` at `tests/test_freebuff_watch.py:1953` (21273) |

Green at exact heads: #924, #925 (now 17/17), #837 (17/17), #792 (16/16 draft).
#940 was 10 success / 7 pending (audit 23249 running from 19:37:16Z) at the first
snapshot and **17/17** at 19:47Z; it is green, not (c).

### 3.1 Why two audit failures are (a), not (b)

The D12 check on `c319faa9`, `5d24545d`, `e529b057` and `c4da4463` prints git's
own help text where a measurement belongs and then labels itself:

```
changed-line coverage was not measured [platform gap, not a code verdict] -- failing closed
```

No code failure is shown on those heads, so they cannot be (b). But the honest
limit is that D12 **does** measure on `main` (audit 17/17) and on `#892`'s older
run (`236/262 = 90%`), so the cause of the gap on those four heads is unresolved
from the logs. It is recorded as an unexplained measurement failure at that head,
not as a code defect and not as a pass.

### 3.2 Why #933 stays (b) with a limit

`R13` fails only in the audit's stricter run, on an unclosed read of
`harness/laptop_driver_ctl.py`; `test` and all six hermetic jobs pass on the same
head, and R13 is green on main. The log's R13 detail is truncated and does not
name the failing test, so the file is named, not the call site.

## 4. (a)-(f), scored on the real merge

| # | verdict |
|---|---|
| (a) | PARTIAL — seven landing turns carry the merge rung and its commit; non-landing turns are not enumerable here |
| (b) | NOT EVIDENCED — no starvation stop on record, but universality needs the turn log |
| (c) | NOT EVIDENCED — no WAIT-STATE line in the window to read |
| (d) | **EVIDENCED** — 17 open PRs → 15, with seven landings; 17 − 3 + 1 = 15 closes exactly |
| (e) | PARTIAL — the `steps=0` rail stop on `1ca70332` recovered (that head now 17/17) with no queued car missing; the restart mechanism is not observable |
| (f) | **EVIDENCED at the rail standard** — seven landings, 17/17 at head and at merge, all ancestors of main, zero reverts; "defective" = red-rail or reverted, not a code review |

## 5. Census

| surface | value | delta vs continue 19 |
|---|---|---|
| main | `6dfc8a9a2e76e8be8a624e1ff997f10be57277ba` | +23 commits, 7 merges |
| open PRs | 15 | −2 (#923/#926/#927 merged, #940 opened) |
| open issues | 55 | none (`open_issues_count` 70 = 55 + 15) |

Lane 1's newest check-in (`7322764295`, 19:24:23Z) files no counts; it names pin
`6dfc8a9a`, which matches, and its "CI 17/17" for #939 matches my read of
`f0cf0a11` and of the merge commit.

## 6. FED-UNIFICATION

NOT RUN. An origin string does now exist — PR #792 cites a live `:8765` GUI
proof, and Lane 1 reports `:8765` HTTP 200 — but it is a loopback service on the
operator's host, unreachable from this cloud seat. Searched: the 15 open PR
bodies, Lane 1's check-ins since continue 19, and the #295 record since
`7307430373`.

## 7. Gates, filing, push

```
keyed: False | governor: False | ledger: True
BLOCKER: keyed Jev needs key + shared spend governor + ledger
lucas pass [] a561f901f25029d6c05725a348286e08b368933af37ee935c9fab9180ebef6ac
```

Lucas Gate v2 first, on the exact filed bytes. Two byte variants were gated
because GitHub may strip the terminating newline the file carries:

| variant | chars | sha256 | Lucas |
|---|---|---|---|
| file as committed (one trailing newline) | 12,645 | `a561f901…ef6ac` | pass |
| posted form (newline stripped) | 12,644 | `00c25f12…0e3212` | pass |

Product Jev: `keyed: False | governor: False | ledger: True` — factual status,
not a gated ruling.

Filing: **#295 comment `7323460007`**, 2026-12-01T19:48:08Z, posted once.

Push through the platform's connected git, no force:

```
8544b5a..e5acd85   first draft of the body (range named in the filed text)   exit 0
```

This commit carries `continue-20.md`, `gates_continue_20.py` and
`gates-continue-20.json` on the same branch; its range is the one printed by the
push that follows it, and the branch head after that push equals local.
