# Battery #9 runbook — next run

Pin of record: `5a692da011b6cf64846cb3ac927dea31255f9da4`.
Fence: `docs/battery-next-fence.md`.

## 1. Readiness
Confirm the pin, the fence, and the arming receipt path. No driver rearm, no task enable, no install.

## 2. Arming receipt
Run `python scripts/arm_battery_instruments.py`. It probes the sampler and the readiness client, writes `artifacts/battery/arming-receipt.json` with UTC timestamps and PIDs, and exits non-zero if either is unproven. Re-run until exit 0. Validate with `python scripts/arm_battery_instruments.py --check`.

## 3. Run opens
Run `python scripts/battery_run_opener.py`. It refuses to open without a fresh, valid arming receipt and performs no launch. A successful open prints `OPEN:` and the receipt path. No battery is launched by this step.

## 4. Legs
Execute legs in order `T1 → T3 → T4 → T5 → R1 → R2 → P` per the fence. Apply the halt rule. Record expected evidence per leg; record the fail-closed condition when triggered.

## 5. Teardown
On completion or halt: stop instruments, sweep staging litter, release locks, leave the receipt and evidence in place for Verification.

## 6. Scoring handoff to Verification
Hand the run evidence (per-leg artifacts, halt reason if any, canonical P output) to Verification for scoring. No score is assigned here. Driver remains DOWN; NO-GO stands until the gate authorizes the next step.
