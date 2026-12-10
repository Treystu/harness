## What this is

Queue item **5b** of the #295 drive: #960's ask (1) and ask (2), built as the gate ordered at c.7368553774 — one manifest module both scripts import, ambiguous/missing ids as a typed refusal, and the bijection + round-trip fixtures the issue's own close test names.

**Current head: `db9ab1f1e5343ee8910842c5e95d723e2e89b36e`** (base `main` `38f3bf99`).

## Corrections at this head

The gate seat returned the previous head as a bounded cure item (c.7374437257): `test_citation_resolver.TransportEdgeCaseTests.test_a_stream_less_error_object_does_not_mask_the_failure` failed deterministically under CPython 3.9.25 in `addinfourl.close` (KeyError 'file' from tempfile's closer). The test now releases the stream and marks tempfile's closer closed instead of calling that close; it still asserts that a stream-less error does not mask the failure it wraps. Measured at this head: 25 passed on 3.14.6 and 25 tests OK on 3.9.25, both under `-W error::ResourceWarning`. No rework beyond that test was asked.

The PR's own review findings were also cured at this head, because one of them breaks the lane this manifest exists to stand up: prompts resolve by the registry stem (`Workspace Audit` -> `audit-workspace.md`, so `742ec55d` no longer parks as unregistered, and the SCMessenger lane no longer receives the Commission's prompt); a name inside a longer name is not a second lane; the banner, `Lane:` and opening-subject paths bind through the manifest resolver and park two-lane text as `ambiguous-lane`; three session checks use `PINNED_UUIDS` instead of literal UUIDs.

## The problem as main had it

Lane identity lived in six separate structures and nothing kept them agreeing:

| Surface | Structure | Rows |
|---|---|---|
| `scripts/windows_freebuff_dispatch.py` | `PINNED_UUIDS` | 8 |
| | `PROJECT_OF` | 12 |
| | `SESSIONS` | 12 |
| | `BURN_SESSIONS` | 7 |
| | `SESSION_TITLES` | 1 |
| | `LANE_MARKERS` | 1 |
| `scripts/windows_freebuff_watch.py` | `REGISTRY_STEMS` | 5 |
| | `LANE_ALIASES` | 12 |

A lane corrected in one table stayed wrong in the others, and resolution *fell through* `REGISTRY_STEMS` → `LANE_ALIASES` → the dispatcher path, so an ambiguous instruction line bound to whichever row sorted first.

## What this changes

`scripts/lane_manifest.py` is one table: **13 rows**, one per lane, each carrying key, short thread, full UUID, project, label, app title, registry stem, alias + alias rank, markers and the burn flag. Every structure in the table above is now **derived** from it (`_pinned_uuids()`, `_project_of()`, `_sessions()`, …), so no row is written twice and the two scripts cannot drift. The derived tables keep the exact shape and order their hand-written predecessors had, pinned by test.

Ask (2) is the refusal:

- `lane_for_thread` rejects a prefix (`315608` is not Lane 1), an unknown id, and an empty one — each with its own `reason` (`unknown-lane`, `no-thread`) on a typed `LaneIdentityError`.
- `lane_for_name` refuses a name that matches more than one row.
- `resolve` refuses a body naming two lanes (`ambiguous-lane`) instead of picking a winner, and `_launch_duty_lane` now parks such an instruction line rather than delivering it.

The prompt-hash column is deliberately **not** in the table: `scripts/standing_prompts.py` hashes the bytes at delivery and that digest travels with the delivery as its evidence, so a digest copied here would be a second, silently stale copy of the same fact. The registry filename — the registration that makes a lane continuable — is `Lane.stem`, and a row without one is addressable but not continuable.

## #960's close test

- **Bijection** — `tests/test_lane_manifest.py` walks the registry on `main`: every `*.md` there is either bound to exactly one row or named in `UNBOUND_REGISTRY_FILES`; every bound stem has a file and resolves back to its own row; no name is both bound and unbound. A prompt added without a decision, or a bound stem deleted, fails the suite.
- **Round-trip launch fixtures** — every one of the 13 rows is driven manifest → dispatcher tables → watch tables → back to its own thread.
- **Hashes** — carried per delivery by `standing_prompts`, not duplicated in the table (see above).

It also carries the **Workspace Audit lane's console session of record**. #295 c.7360793126 parked that stand-up because the lane's dispatch pin was `f90f01e9` — Disk Audit — while the console row carrying the audit mission opens `742ec55d-e098-4dcc-952b-36f1a8573013`. The park's stated cure was this table, so the row is in it: `audit-workspace.md` is no longer an unbound registry file, and a second same-titled 5-turn recovery session (`7c1ff2a7`) is why the UUID, not the title, is the binding.

The duplicate `bigenergyco.md` / `bigenergyco-full-burndown.md` pair (#960 c.7358436739) is recorded as **one lane with two files**: neither has a stem, both resolve to `0d7e2f37`, and collapsing them to one file is an owner naming decision, not a code edit. It stays a named residual.

## Evidence

- Focused: `tests/test_lane_manifest.py tests/test_commission_identity.py tests/test_civicscope_identity.py tests/test_freebuff_watch.py` → **217 passed, 51 subtests passed**.
- Full suite at this head (3.14.6): **9032 passed, 89 skipped, 0 failed**, 1438 subtests, 816.03s.
- Citation-resolver module under warnings-as-errors: 25 passed (3.14.6), 25 OK (CPython 3.9.25).
- Rail at this head: 17/17 per context, py3.9 green 10:00:37Z. Merged as `fff37048`.

Not in this PR (named residuals, per the slicing disposition): the general check that a *runtime* prompt copy derives from the admitted commit, and runtime enforcement of the 30-second wait rule. Both are ask (3)/(4) work, not ask (1)/(2).

