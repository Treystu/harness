## Follow-up to #907

**Head SHA:** `b00eaf22b77776d09f027f850e82fd1713c73ffd`

Two defects found by #907's own full-suite run, both cured at the cause:

- **R6's ledger was machine-global.** An earlier test run's filing suppressed a later legitimate post (`test_freebuff_watch.MonitorDrainAndStagedCarrierTests.test_sync_issue_comments_uses_since_watermark_and_etag_304_zero_quota` failed cross-suite: `post_queue_comment` called 0 times). The ledger now lives with this watch's state root (`HARNESS_DRIVER_WATCH_DIR` / `HARNESS_DRIVER_STATE_DIR`), and an unisolated test run gets a temp ledger of its own - the same rule the claim store already follows.
- **R4's freeze read a synthetic test store.** A fixture lease left in the unisolated test store froze adoption in `PinRefreshTests.test_a_newly_installed_home_is_adopted_without_a_restart`. No production duty can be in flight in that store, so it no longer freezes a deploy.

## Verification

- `python -W error::ResourceWarning -m unittest tests.test_freebuff_watch tests.test_freebuff_restart_reliability tests.test_surface_preflight tests.test_freebuff_phase_budget tests.test_freebuff_navigation tests.test_freebuff_send_route`: **470 tests, OK**.
- Ruff clean.
- Full suite (`unittest discover -s tests`) running on this head; result posted before merge.

Not claimed: no live deployment from this PR alone; it rides the same pin as #907.


### Added on this head

The live A/B proof on 0d89c20c also caught a geometry defect: the control-row
fallback band reached the composer toolbar and read its own "Skills" label as
composer text. Measured live rows are transcript 868-881, toolbar 1020-1030,
chip 1064-1078; the band is now 900-1010 and the same frame reads empty with no
ad or pane marker through it.
