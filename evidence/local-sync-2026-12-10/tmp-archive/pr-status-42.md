## STATUS 42 filing + the log-leak cure

**Head SHA:** `735bbb143ae2b3f3bd1e021ff8dcff8ecd04cef1`

- Files STATUS 42 (posted to #295: c.7273867906) with the R1-R7 table and receipts.
- Files the live R1 receipt for pin `7429b54f`: one captured frame, old rectangle `(650,930,1520,1050)` reads the Sponsored card (`Log in with Bitbl`, class `pane-bleed`, ad `["bitbl"]`), anchored band `(630,900,1265,1010)` reads empty with `ad: []` and `input_located: true`. `home_pin` and `watch_pin` both `7429b54f`.
- Cures the log leak: `WedgedTickReapTests` now sets `HARNESS_DRIVER_LOG_PATH`, so a test's temp lock no longer writes a fake `skipped` line into the live `driver-watch.log` (seen at `08:38:16Z` and `09:09:50Z`).

## Verification

- `python -W error::ResourceWarning -m unittest tests.test_laptop_driver_ctl`: 36 tests OK.
- Ruff clean.
