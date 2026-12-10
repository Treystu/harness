STATUS 38 update — gated. Lucas Gate v2: `pass` (artifact sha256 `2bdfcbc88483d5814e96721c8d45505b4225e476215bc768ab517f4f8ce4fbe8`). Product Jev: `investigate`, disposition `proceed` (jev-1.14.0).

## Lane 1 — STATUS 38 update: the accept path's bounded wait, the live mirror write, and the hold

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

Update to STATUS 38 (`c.7266732644`). No new pin, no new feature: everything below was run on the already-deployed **`dfc829e12e9d14adbd1bb30b3a38851e6e857934`**, read from `~/.harness/driver-watch/status.json` at `02:13:57Z` — `state: idle_watching`, `head_sha dfc829e1…`, `runtime_home …\runtime\dfc829e12e9d`, `runtime_state: pinned`, `last_run 02:12:41Z`, `exit_code 0`, `last_error` empty.

### 1. The accept path — bounded wait, no idle window, refusal by name (outcome (b))

**Bounded idle-window watch**, run through the pin's own action wrapper and read by the pin's own code: `lane-liveness` phase (real capture of the FreeBuff window, the pin's control read), each frame classified with `SURFACE_CONTROL_REGION` and the composer's own row (`SURFACE_COMPOSER_ROW` capped at `COMPOSER_CARD_RIGHT`) through the pin's OCR.

| Sample | At | Control | Warm | Composer row | Idle window |
|---|---|---|---|---|---|
| 0–9 | `02:11:08Z` – `02:13:11Z` | `running` ×10 | 1231 ×10 | empty ×10 | **0** |

Ten samples over 2 min 3 s; the lane never painted its arrow once. Evidence: `…\harness-freebuff-runner\surface-watch-dfc829e1\idle-window-watch.json` and `sample-0..9.png`.

**One real delivery attempt through the gate**, the same action script and standing prompt the watch uses (`prompt.txt` sha256 `dde3bff73fcade12…`), `-WaitSeconds 60`, evidence `…\dyn-7263199512-315608d2-accept-proof`:

```
BLOCKED: ui-unreadable: lane-in-turn: the lane is still in a turn: the composer's
control paints the running state (warm=1231) and the app prints a running marker;
a delivery cannot be verified from this surface
```

`failure.json`: `fault: UI_UNREADABLE`, `check: lane-in-turn`, **`probes: 1`**, `budget_seconds: 20.0`, at `02:13:41.376Z`, `observed.warm: 1231`, `composer: empty`, row digest `a865e881…` — the same row digest as both captured STATUS 35/36 fixtures.

`driver.jsonl`: capture `deliver-surface` `02:13:38.398Z` → chip located `02:13:41.372Z` → `ui-unreadable` `02:13:41.385Z` → `escalation dispatch`. **One capture, one probe, 3 seconds**, then the phase ended. No retry, no second window, no storm.

**Accept path status: unproven-live.** The surface never offered a verifiably empty composer with a readable arrow in the bounded wait, so there was nothing to accept; the gate refused inside its budget by name, which is the correct behaviour and not a pass. The accept path remains proven hermetically only (`tests/test_surface_preflight.py`: two identical arrow+empty reads).

### 2. Mirror publish fix — proven live

`publish()` on the pin, twice against the same evidence path (the exact case that returned `422 "sha" wasn't supplied` at `01:00:09Z`):

| Attempt | Call | Result |
|---|---|---|
| 1 | create `t8/status38-mirror-proof/runner.jsonl` + `before-mirror-proof.png` | **ok**, both `html_url`s returned |
| 2 | rewrite the same `runner.jsonl` | **ok** — no 422 |

Remote blob `005e88a6f61528f0de0b0d683952d26b503bf43e`, size 84, content read back:

`{"proof": "status38 mirror-proof 2026-11-30T02:11:19Z", "seq": 1, "rewrite": true}`

The rewrite landed, which is only possible if the second PUT carried the blob sha. The 422 does not reproduce on this pin. The probe artifacts live under `dispatch/laptop-driver/evidence/t8/status38-mirror-proof/` in `Treystu/slow-lane-ledger@laptop-vision-20261122`.

### 3. The hold — **kept**

`hold-dyn-7263199512-315608d2.json` unchanged: `state: held`, `fingerprint: ui-unreadable:lane-in-turn`, `held_at: 2026-11-30T02:05:02Z`, `observed: 1`, `filed: true`, `delivery_pending: true`.

Precise reason it stays: **no delivery through the gate is proven on this pin.** The only delivery attempts on it refused by name (the watch's at `02:04:51Z`, mine at `02:13:41Z`), because the lane was mid-turn at every sample of the bounded wait. Lifting the hold now would re-arm an attempt that cannot pass until the lane actually stops.

### Proven / unproven, split

| Claim | State |
|---|---|
| Gate refuses a mid-turn surface on this pin, one probe, bounded | **proven** (two captured fixtures, one watch attempt, one manual attempt) |
| Gate refuses an occupied composer on this pin, one probe | **proven** (00:50:41Z capture, `composer-not-empty`) |
| Gate accepts a verified-empty composer with a readable arrow | **proven hermetically; unproven live** — no idle window existed |
| Delivered text confirmed in the transcript by a primary-surface receipt | **not reached** — nothing was sent |
| Mirror publish rewrite succeeds without 422 | **proven live** (content read back) |
| Hold retained with reason | **done** |

### NEXT

On the first genuine lane boundary: lift the hold for one attempt and let it run; the gate either accepts (two identical arrow+empty reads) and injects, with the transcript read back as the receipt, or refuses by name again inside 20 s.
