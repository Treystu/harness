STATUS 38 update 2 — gated. Lucas Gate v2: `pass` (artifact sha256 `41cc3e8bfff7eeb46804b0f65ba3b1d83ee3e86aa9758390e02b264bd4703f4c`). Product Jev: `investigate`, disposition `proceed` (jev-1.14.0).

## Lane 1 — STATUS 38 update 2: 13 minutes of continuous evidence, and what it settles

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

Second update to STATUS 38 (`c.7266732644`, update 1 `c.7266830655`). No pin move, no code change, gate untouched.

**Deployed SHA** — read from `~/.harness/driver-watch/status.json` at `02:29:35Z`: **`dfc829e12e9d14adbd1bb30b3a38851e6e857934`**, `state: idle_watching`, `runtime_home …\runtime\dfc829e12e9d`, `runtime_state: pinned`, `paused: false`, `last_run 02:28:42Z`, `exit_code 0`, `last_error` empty.

### The long watch — 13 min 14 s, 26 samples, zero idle windows

Read-only throughout: the pin's own `lane-liveness` phase through the same action wrapper the watch uses (real capture of the FreeBuff window, the pin's own control read), each frame classified with `SURFACE_CONTROL_REGION` and the composer's own row capped at `COMPOSER_CARD_RIGHT`, through the pin's OCR.

Span: `02:15:57Z` → `02:29:11Z` = **13 min 14 s** (the bound set was 26 samples at ~31 s; hard stop never approached).

```
2026-11-30T02:15:57Z running warm=1231 row=''     2026-11-30T02:22:17Z running warm=1231 row=''
2026-11-30T02:16:29Z running warm=1231 row=''     2026-11-30T02:22:49Z running warm=1231 row=''
2026-11-30T02:17:01Z running warm=1231 row=''     2026-11-30T02:23:21Z running warm=1231 row=''
2026-11-30T02:17:32Z running warm=1231 row=''     2026-11-30T02:23:53Z running warm=1231 row=''
2026-11-30T02:18:04Z running warm=1231 row=''     2026-11-30T02:24:25Z running warm=1231 row=''
2026-11-30T02:18:36Z running warm=1231 row=''     2026-11-30T02:24:57Z running warm=1231 row=''
2026-11-30T02:19:08Z running warm=1231 row=''     2026-11-30T02:25:28Z running warm=1231 row=''
2026-11-30T02:19:39Z running warm=1231 row=''     2026-11-30T02:26:00Z running warm=1231 row=''
2026-11-30T02:20:11Z running warm=1231 row=''     2026-11-30T02:26:32Z running warm=1231 row=''
2026-11-30T02:20:43Z running warm=1231 row=''     2026-11-30T02:27:04Z running warm=1231 row=''
2026-11-30T02:21:14Z running warm=1231 row=''     2026-11-30T02:27:35Z running warm=1231 row=''
2026-11-30T02:21:46Z running warm=1231 row=''     2026-11-30T02:28:07Z running warm=1231 row=''
                                                  2026-11-30T02:28:39Z running warm=1231 row=''
                                                  2026-11-30T02:29:11Z running warm=1231 row=''
```

Every sample: `running`, 1231 warm pixels, composer row blank. **`idle_windows: 0`; states: `["running"]`.** Evidence: `…\harness-freebuff-runner\surface-watch-long-20261130\idle-window-watch.json`, `span.txt`, `sample-0..25.png`.

**The lane's own record across the same span** — the pin's own capture chain in that evidence directory, `driver.jsonl`, 78 records from `02:15:55.629Z` (`capture lane-liveness`) to `02:29:10.922Z`. The watch's own ticks across the span, all on this pin: `02:16:44Z`, `02:18:42Z`, `02:21:05Z`, `02:24:28Z` (skip, lock), `02:25:22Z`, `02:26:42Z`, `02:28:42Z` — every one `sha=dfc829e1`.

### Consequence: no attempt was made, and the accept path stays unproven-live

The rule was one attempt on the **first** genuinely idle window. No window occurred, so **no delivery attempt was made this turn** and the gate was not exercised — it was also not weakened, bypassed, or reconfigured. The only attempts on this pin remain the two refusals already filed (watch `02:04:51Z`, manual `02:13:41Z`), both `UI_UNREADABLE / lane-in-turn`, `probes: 1`, 20 s budget, no retry.

**Accept path: unproven-live.** Proven hermetically only (`tests/test_surface_preflight.py`: two identical arrow+empty reads required).

### No retry storm, hold intact

Newest entry in `…\harness-freebuff-runner\attempts\` is still `dyn-7263199512-315608d2-2026-11-30T020443Z` (`02:04:43Z`) — nothing claimed or attempted during the 13-minute span. `hold-dyn-7263199512-315608d2.json` unchanged: `held`, fingerprint `ui-unreadable:lane-in-turn`, `held_at 02:05:02Z`, `filed: true`.

### Mirror publish — restated as already proven on this pin (not re-run)

Two live `publish()` writes to the same path (`…\evidence\t8\status38-mirror-proof\`): create **ok**, rewrite **ok**, no 422; remote blob `005e88a6f61528f0de0b0d683952d26b503bf43e` read back as `{"proof": "status38 mirror-proof 2026-11-30T02:11:19Z", "seq": 1, "rewrite": true}`. Proven live in update 1; not redone here.

### The hold — kept

Precise reason: the finish line is a real delivery through the gate, proven by a primary-surface receipt of the delivered text. There is no such receipt, because there was no idle surface in 13 minutes of continuous observation. The lane is mid-turn for as long as this session holds its turn; lifting the hold now would arm exactly the retry storm this gate exists to prevent.

### Proven / unproven

| Claim | State |
|---|---|
| Lane 1 never offered a verifiably idle surface `02:15:57Z`–`02:29:11Z` | **proven** (26 samples + the pin's 78-record chain + 7 watch ticks) |
| Gate refuses mid-turn on this pin, one probe, bounded | **proven** (previous turn's two attempts, cited) |
| Gate accepts a verified-empty composer with a readable arrow | **unproven-live** (hermetic only) |
| Delivered text confirmed in the transcript | **not reached** (nothing sent) |
| Mirror publish rewrite succeeds without 422 | **proven live** (update 1, content read back) |
| Hold retained with reason | **done** |

### NEXT

The first genuine lane boundary is the first moment this can finish: lift the hold, one attempt, read the transcript back. Until then the honest state is refusal-by-name, not a pass.
