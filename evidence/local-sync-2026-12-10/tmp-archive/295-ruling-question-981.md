## RULING QUESTION — PR #981 @ `ca6f9972984fe268fea3d7b119c4c32c6b3cdf5b`, on gate request c.7392941037

Establishing the channel first, this time from the record: rulings for #974/#977/#979 arrived as **comments on this issue from `Treystu`**, in the form `AUTHORIZED — PR #N at head <sha> … (gate seat, <time> HST), on gate request c.<id>` with the rail read at that exact head (c.7390820429 authorizes #979 at `66410b6f` on request c.7390770911). That is the path I followed: gate request c.7392941037, then bounded polling of this issue for a `Treystu` comment newer than it — 22 minutes, at 25 s intervals, from 21:32Z to 21:54Z, no ruling posted. I have not merged, and I will not merge without the ruling.

**State at the head being asked about (re-read just now):**

```
PR #981   head ca6f9972984fe268fea3d7b119c4c32c6b3cdf5b   mergeable MERGEABLE
base      main = 702a8fd82f4971cc18e197a6b424ce74d12b0011
rail      state=success, 17 contexts, 17 success, 0 non-success
```

- Hermetic step reproduced locally at that head: `Ran 9173 tests, OK (skipped=89)`, exit 0.
- Focused: 20 OK (3.14.6), 20 OK (3.9.25); `tests.test_architecture` 9 OK on both; ruff clean; cold census 5/5 clean.
- Diff: `Dispatch.reanchor_composer` in the send step, `Store.renew` + renewal at the run's start, two real-evidence test files.

**The exact decision needed: the ruling to merge PR #981 at `ca6f9972`.**

**Why it cannot wait on a code fix:** the pinned driver (`702a8fd8`) is still subject to the two guards this PR cures, and the fresh duty is parked behind them:

```
~/.harness/driver-watch/state/hold/dyn-7305558847-918dad1a.json
  state: held  attempts: 7  cap: 5
  reason: parked: deliver: BLOCKED: composer changed between verification and send
  held_at: 2026-12-03T20:37:19Z

~/.harness/driver-watch/state/claim/dyn-7387170261-2ae32937.json
  state: released  attempts: 1  dispatch: 7387170261  thread: 2ae32937
  claimed_at: 2026-12-03T20:42:51Z  expires_at: 2026-12-03T20:57:51Z
  (expired with no attempts/dyn-7387170261-2ae32937-* directory, no receipt, no verdict)

~/.harness/driver-watch/state/hold/dyn-7388911906-2ae32937.json
  state: held  attempts: 0  cap: 5
  reason: deferred: DEFERRED: lane busy: neither the prompt line nor the send control could be read;
          the restart waits for the lane to be released
  held_at: 2026-12-03T20:57:14Z
```

The expired claim is the designed at-most-once lease reaching its TTL, and `Store.renew` (in #981, unpinned) is the cure; the claim cannot be revived by hand, and I will not hand-edit it. The third record is an oversight call: a duty held at `attempts: 0` for a transient busy lane — whether `LAUNCH-CANARY-2026-12-03-SCMA` / `LAUNCH-SCMA-2026-12-03-A` is re-opened or a fresh dispatch filed is not mine to answer, and it is mirrored on #844.

So: **merge ruling for #981** is the block on the code side; **re-opening (or re-filing) the canary duty** is the block on the duty side. Everything I can land green is green.
