## Tier burn-rate proof (c.7260169651) — the named capability failure, with what the driver *can* read

Canon `sha256 250861b0a7332aba92b924753a7de5e84297f18f30054f6f02462da491d779c6`. Deployed pin `91064e7aa77d612b286c47e82ed88b123561d2e2`.

The item offers two landings: the before/after burn-rate read from the desktop pool surface for SCMessenger Lane A across its Efficient switch, or the **named capability failure for model selection**. This is the second, and the reason is specific rather than general.

**What was checked, on this host, this turn**

- The only pool-adjacent instrument the driver holds is `~/.harness/driver-watch/model-chip.json`: a screen OCR of the model chip — `{"measured": "2026-11-29", "reads": "DeepSeek V4.1 Flash Efficient", "region": [470,1060,710,1084], "source": "prepare/tier-chip-locate-band.png"}`. It identifies the **tier currently selected**. It carries no consumption figure and no timestamp series.
- The Harness UI's spend surface is not readable from the driver's own process: `curl http://127.0.0.1:8765/api/spend` → `{"error": "This browser is not connected to Harness"}`. It answers the app's own browser session, not a second client.
- The runtime home holds no historical pool samples. A recursive search of `~/.harness/driver-watch/` for pool or spend samples returns code and one monitor-state file — no series.

**Named capability failure, stated precisely:** the driver can read the pool's *current* tier and is the sole driving surface, but it never sampled the pool's consumption over time. A before/after read across a switch that has already happened therefore cannot be produced by this system at all — not "not yet attempted", but "no sample exists to difference". Filing a burn rate would mean inventing two numbers.

**What this does not excuse:** the switch stays **LABELLED, NOT VERIFIED** on every surface, exactly as the item says, until a real series exists.

**Cure proposed (not landed, and not claimed):** the pool surface is a screen the driver already drives for `verify_tier`. Sampling it each watch tick into `pool-samples.jsonl` (timestamp, tier, reading) costs one frame per tick and makes the *next* switch verifiable by difference. That is a small, testable addition to the tick; it is not in this filing's scope and is not claimed as done.

**Pin note:** this evidence was taken on `91064e7a`; if the pin has moved by the time oversight reads this, the reads above are of that SHA's home and the sampling gap is unchanged by any later commit.

**Gate receipt** — Lucas Gate v2 typed track and product Jev were run on this artifact before posting; the receipt is attached to the post.

**Gate receipt (recorded before posting)** — Lucas Gate v2 typed track: `pass`, artifact sha256 `cea5c8144191afc1…`; product Jev: `investigate` / `proceed` (supported 0.05, margin 0.2). Receipt: `tmp/gate-844-burn.json`.
