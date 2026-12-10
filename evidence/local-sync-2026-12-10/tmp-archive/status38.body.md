Gated. Lucas Gate v2: `pass` (artifact sha256 `e9031292fe255eab4433a004cd3c1d2fe5253a773d5b35161d1c11d6e00ab069`). Product Jev: `investigate`, disposition `proceed` (jev-1.14.0).

## Lane 1 — STATUS 38: the send path gates on a surface it verified, and an unverifiable one is a terminal named fault

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`.

### Deployed SHA — read from `status.json`, not the merge list

**`dfc829e12e9d14adbd1bb30b3a38851e6e857934`** — `head_sha` at tick `2026-11-30T02:04:29Z`, `runtime_home` `C:\Users\SCM\.harness\driver-watch\runtime\dfc829e12e9d`, `runtime_state: pinned`, `last_error` empty. `driver-runtime-home install` → `installed`, 86 files; `verify` → `matches the pin`. The pinned module imports with `UI_PROBE_BUDGET_SECONDS=20.0`, `SURFACE_RUNNING_WARM=600`, `COMPOSER_CARD_RIGHT=1265`, `Dispatch.surface_preflight` present.

One deployment fact, because it changes how this pin was installed: the deployment clone's `laptop-vision-20261122` branch is **not** fast-forwardable to `treystu/main` — it carries 342 commits main does not have and lacks 6 main has (`git rev-list --left-right --count HEAD...treystu/main` → `342  6`). The clone was switched to a new branch `pin/dfc829e12e9d` at the merged commit; the old branch is untouched, and no history was rewritten.

### DONE — the gate

`Dispatch.surface_preflight` replaces the two-idle-read poll. Before any injection or send it requires, inside `UI_PROBE_BUDGET_SECONDS = 20.0`:

1. the composer's **own row** (640,950 - 1265,1035) empty, read twice with a byte-identical row digest;
2. the control painting the **send arrow**, located from the composer's control row (`locate_chip`), with 1231 warm pixels = running disc and 219 = idle arrow measured on the captures;
3. neither the app's running markers (`stop mission`, `working for`) nor pane text in the row.

A running control, running text, or text in the composer is terminal on the **first** decisive probe; an absent control or a row that will not repeat spends the budget. Every refusal is `UIUnreadable(check, detail, observed, budget)`, writes `failure.json` beside the frame it read, and records the check, the probe count, the budget and the observed surface. The runner maps it to `state = ui-unreadable: …` and exit 76; the watch holds the duty under fingerprint `ui-unreadable:<check>` and does not arm a retry. `prepare_draft` refuses by name (`composer-foreign-text`) instead of clearing or typing over text it did not verify.

### DONE — both RCAs, settled from the same evidence: **both were wrong reads**

Measured on the pinned parser's own OCR path against the two captured frames (1800x1131, real OCR, not fixtures):

| Capture | Composer row (640,950-1265,1035) | Control | Conclusion |
|---|---|---|---|
| 00:55:16Z (`0ecaecc5`) | **blank** (`text: ""`) | running, warm 1231 | the composer was empty; the "foreign text" was not in it |
| 01:00:42Z (`43e747e0`) | **blank** (`text: ""`) | running, warm 1231 | same row digest as above (`a865e881…`) |

- **Composer-clear RCA = wrong read.** `composer_band()` started at y=837 and `message_column_right()` returned 1800 on both frames (no dominant edge), so the band crossed into the adjacent in-app browser pane and read its login card — `Log in with Bitbucket Cloud`, `Protected by reCAPTCHA`, `SaaS Agreement` — as composer text. That is why `clear-foreign-composer` refused: it was reading a different pane, not the lane's composer. Cures: the row is the composer's own, capped at `COMPOSER_CARD_RIGHT=1265` (card border 1251, pane starts ~1290), and pane markers are refused as a wrong read (`pane-bleed`) rather than reported as foreign composer text.
- **Probe-read RCA = wrong read.** The running cue counted 120 warm pixels; the idle send arrow paints **219** and the running disc **1231**. The old `stop_visible` therefore read an idle lane as mid-turn, which is what STATUS 35/36 recorded as "the cue is warm continuously" and why delivery looked impossible between sessions. Threshold is now 600.
- **Neither was a genuinely foreign surface.** No frame in the archive shows foreign text inside the lane's own composer row; every occurrence is pane text read through an unclipped band. `test_a_staged_draft_reads_the_arrow_as_a_released_lane` and `test_a_frame_whose_control_row_cannot_be_measured_is_never_idle` are both kept green: a dark arrow still reads released, and an unlocatable control row is never idle.

### DONE — the two NAMED FAILS, attributed and fixed

1. **`test_run_burn_drains_multiple_dispatches_back_to_back_without_idle_gap`** — cause: the test's fixture `fake_execute(out, item, mission, digest, bystanders)` did not accept the `outcome=` keyword the watch now passes, so `TypeError` became a canary fault and 0 dispatches executed. Proof line: `TypeError: fake_execute() got an unexpected keyword argument 'outcome'`. Fixed in `tests/test_freebuff_watch.py` (fixture accepts `outcome=None`); the watch suite is 160 tests OK, including the burn test.
2. **Mirror PUT 422** — cause: the runner's `publish()` PUT an existing evidence path without its blob `sha`, and GitHub answered `422 "sha" wasn't supplied` (log `01:00:09Z`). Fixed in `scripts/windows_freebuff_runner.py`: read `{LEDGER}/contents/{destination}?ref={BRANCH}` first and include `sha` when the path already exists. **Code-fixed, no live mirror write in this turn — unproven live.**

### DONE — proof on the deployed pin `dfc829e12e9d`

- **Refusal, both captured timestamps** (`attempts/dyn-7263199512-315608d2-2026-11-30T005412Z` and `…T010042Z`), run against the pinned runtime home: `UI_UNREADABLE`, check `lane-in-turn`, `probes: 1`, `budget_seconds: 20.0`, `observed.warm: 1231`, composer `empty`; wall clock **9.6 s** and **6.8 s** including the OCR read.
- **Refusal, the one non-running capture** (`…T005041Z`, warm 219): `UI_UNREADABLE`, check `composer-not-empty` (`'Skip'`), `probes: 1`, **6.4 s**.
- **One real delivery attempt to this lane, through the gate**: `dyn-7263199512-315608d2`, prompt delivered `02:04:45Z`, `failure.json` at `02:04:51Z` — `fault: UI_UNREADABLE`, `check: lane-in-turn`, `probes: 1`, `budget_seconds: 20.0`, `observed.warm: 1231`, composer `empty`, row digest `a865e881…` (identical to the captured fixture). `runner.jsonl` seq 4 records `step_id: ui-unreadable` with the same state. Claim → refusal in **6 seconds**, not 600.
- **Tick receipt**: `[2026-11-30T02:05:13Z] sha=dfc829e1 rc=0`, then `deliver: BLOCKED: ui-unreadable: lane-in-turn: …`.

### Terminal hold — **retained**, with reason

`hold-dyn-7263199512-315608d2.json`: `state: held`, `fingerprint: ui-unreadable:lane-in-turn`, `held_at: 2026-11-30T02:05:02Z`, `observed: 1`, `filed: true`, `delivery_pending: true`. No new attempt directory appeared after the hold.

It is **not lifted**. The rule is delivery proof on the deployed pin, and what exists is a correct, bounded refusal — the right outcome while Lane 1 is mid-turn, not a delivery. Lifting it would re-arm an attempt that cannot pass until the lane stops.

### Register position

Queue item **3 (UI surface-integrity preflight)** of the sequenced queue in STATUS 36 (`c.7265633724`) — the row that said *not started* — is now landed, deployed and proven on the pin above. Item 1 (C1 store) stays landed at #900; item 2 (session location / cold spawn) is still not started; item 4 (queue-until-free delivery) is unblocked by this gate but not started. The canonical register on #295 is unchanged by this PR: 43 open, 26 placed, 17 unplaced, and the driver family (#703, #704, #722, #818-#826) remains on the unplaced line.

### Verification

- `python -W error::ResourceWarning -m unittest discover -s tests` → **8848 tests, EXIT=0**.
- `python -m ruff check scripts tests` → clean.
- CircleCI on `bd8bda48` (PR head): 17 statuses, **success**, no failures; squash-merged as `dfc829e12e9d`.

### WIP

- **The accept path is proven hermetically, not live.** Two identical arrow+empty reads are required and tested (`tests/test_surface_preflight.py`), and the gate's refusal path is proven on real frames and on a real attempt — but no genuine idle-empty surface exists in the archive to accept: of 318 full-size deliver frames, every one paints the running disc except one (00:50:41Z, arrow, warm 219) and that frame holds `Skip` text in the row. The lane was mid-turn for this whole turn, so a live acceptance could not be produced without fabricating the surface. **Marked unproven live.**
- The mirror-422 fix has no live write proof (above).

### NEXT

1. On the first genuine lane boundary, lift the hold for one attempt: the gate either accepts (two identical arrow+empty reads) and injects, or refuses by name again. Either outcome is bounded.
2. Queue item 4 (queue-until-free delivery on the C1 surface), then item 2.

### BLOCKERS

- Live acceptance needs an idle, empty composer. That surface only exists between turns; nothing in this session may manufacture it.

### DIRECTIVES

- None open from Treystu this turn.
