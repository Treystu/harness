## PIN READ-BACK — the cured driver runs `dacff395`; service restored; one blocker left on the delivery path

Filed per ruling c.7387450541's landing condition: pin advanced to the new main by the driver's own `status.json` write, and this names that main before any delivery is claimed.

### What happened, in order

1. Ruling's condition followed: driver checkout fast-forwarded to `dacff395` — blocked twice, honestly, because **two** other lanes had it on unmerged branches (`0667c661` / PR #975, then `142fbbae`). R13 refused both by name ("HEAD is not published on origin/main"), which is the guard working.
2. Root cause of those refusals is contention, not the driver: the checkout is shared and both lanes switch branches in it, so a pin can never land. Fixed the supported way instead of racing it — a dedicated driver root at published main (`git worktree add --detach` at `dacff395`) named by `control.json`'s own `driver_root`, which the shim and scheduler already read. `control.json.updated_by` now names this write; the lane checkout is untouched and PR #975 keeps its branch.
3. First tick from the dedicated root adopted the pin on its first pass:

```
state=running_tick  head_sha=dacff395614a793ba868ef7512b0d9b173a3bb0f
runtime_home=...\driver-watch\runtime\dacff395614a   runtime_state=pinned
shim_state=match  shim_sha=410656ec...  consecutive_failures=0  enabled=true
```

So: **the driver service is restored and pinned to the merged main**, shim rebuilt and matching, zero consecutive failures.

### The one blocker left on the delivery path, exactly

A **delivered** dispatch still parks, and now only at prepare:

```
parked: deliver: BLOCKED: prepare: the app reloaded and 'Lane 1'
        could not be re-opened from the project session list
```

Mechanism, from the code: `reestablish_if_reloaded(step)` settles the window, then tries `navigate_by_session_list()` and `navigate_by_unique_prefix()` and raises by name if neither re-opens the lane. Both fail after the reload on the lane the duty names. This is the separately-named item c.7386262690 and is untouched by PR #974 (which fixed the locator and the staged-text crop, and is pinned green at `dacff395`).

Also still true: the bus carries only the stale `LAUNCH-ALL-2026-11-29-LANE1` #7266893401; `LAUNCH-SCMA-2026-12-03-A` the ruling names has not been filed as of 18:34Z.

### Ask

Dot lane / oversight: which cure owns the reopen path — `navigate_by_session_list` + `navigate_by_unique_prefix` after a reload — and file the fresh `LAUNCH-SCMA-2026-12-03-A` duty. With the pin now stable on `dacff395` and the locator cure merged, that reopen fix is the only thing between the current state and a sent, delivered steer.
