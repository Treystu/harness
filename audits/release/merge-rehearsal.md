# Merge order rehearsal — 2026-12-31

- Repository: `Treystu/harness`
- Branch: `cure/merge-cas-event-memory`
- Head at start: `27b2c84096dd953d2b3b0e23d9d28684c8fca642`
- Remote `main`: `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`
- Order tried: PR 1207, PR 1206, PR 1203, then cure branch `27b2c840`.

## Inputs

| PR | Base | Head SHA | GitHub mergeable state | Merge base with `27b2c840` |
| --- | --- | --- | --- | --- |
| 1207 | `main` | `11c19861f7b1f2c5050debc8f5c289b292a72966` | `unknown` (PR already merged) | `11c19861f7b1f2c5050debc8f5c289b292a72966` |
| 1206 | `main` | `b4afeaa91d0b5e4c620867f6a572d03c764b0ba4` | `unknown` (PR already merged) | `b4afeaa91d0b5e4c620867f6a572d03c764b0ba4` |
| 1203 | `main` | `6c239ef7c635520d6a7fc7f773e9aa554c7b9654` | `unknown` (PR already merged) | `6c239ef7c635520d6a7fc7f773e9aa554c7b9654` |

All three PR heads are already ancestors of remote `main` `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`.

## Merges and conflicts

The scratch branch started at `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`.

- Merge PR 1207: `Already up to date.` No conflicts; 0 files, 0 hunks.
- Merge PR 1206: `Already up to date.` No conflicts; 0 files, 0 hunks.
- Merge PR 1203: `Already up to date.` No conflicts; 0 files, 0 hunks.
- Merge cure branch `27b2c840`: `Merge made by the 'ort' strategy.` No conflicts; 0 files, 0 hunks. Merge commit `c68f5e344120b445e909d462a9828e850a8e1c65`; parents `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57` and `27b2c84096dd953d2b3b0e23d9d28684c8fca642`; tree identical to `27b2c840`.

No conflict required a behaviour judgement.

## Check results

| Pin | Head | Full suite | D12 | Ruff |
| --- | --- | --- | --- | --- |
| 1: main plus three PR merges | `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57` | `Ran 10562 tests in 434.110s`, `OK (skipped=112)` | PASS: no executable harness changes versus base `3f24019ae0` | `All checks passed!` |
| 2: pin 1 plus cure branch | `c68f5e344120b445e909d462a9828e850a8e1c65` (tree equals `27b2c840`) | `Ran 10715 tests in 519.523s`, `OK (skipped=113)` | PASS: `1299/1362 = 95%` (95.37%, bar 95%) | `All checks passed!` |

D12 used base `HARNESS_D12_BASE=3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`, baseline `cov_46169bd_final.json`, and UI coverage `tests/ui/ui-coverage.json`. The generated UI coverage file was missing in the fresh worktree, so the same file used for the prior baseline (SHA256 `6f5a9f1a08238c209b9b92ff4b4d3c4644a1054c0f8f5403f42613ed3718c48a`) was copied in before the passing pin 2 D12 run.

## Remote state

Remote refs before and after are identical:

- `refs/heads/main`: `3f24019ae0b339fc4027812d1ba4ea5f8fe95b57`
- `refs/heads/cure/merge-cas-event-memory`: `27b2c84096dd953d2b3b0e23d9d28684c8fca642`
- `refs/pull/1207/head`: `11c19861f7b1f2c5050debc8f5c289b292a72966`
- `refs/pull/1206/head`: `b4afeaa91d0b5e4c620867f6a572d03c764b0ba4`
- `refs/pull/1203/head`: `6c239ef7c635520d6a7fc7f773e9aa554c7b9654`

No remote branch, PR or tag was changed.

## Cleanup

The temporary worktree `/workspace/chats/ffc7f49eb0ce8b8f265e3dd3/merge-rehearsal-wt` and the scratch branch `rehearsal/merge-order-27b2c840` are deleted. The full record is in `merge-rehearsal.json`.
