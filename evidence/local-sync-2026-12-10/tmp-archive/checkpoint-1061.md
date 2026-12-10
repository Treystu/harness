## CHECKPOINT — state-home defects, read and re-verified at the pin

Read: my own filing c.7579250903 (COMM-2026-12-08-01 review). Re-verified every line of its §2 "failure modes the RCA misses" against the code at pin `3b310134d69a0fbd6ed1205e1cc929916551d554` (parent `4212a4f7`), read from the local clone as `git show <pin>:<path>` / file reads at the pin.

Branch: `cure/state-home-2026-12-10`, cut off `3b310134`. No rebase, no amend, nothing to `main`. This comment makes no readiness, arming or merge claim, and takes no gate disposition.

### Confirmed, with two corrections

| # | State | Correction to my filing |
|---|---|---|
| F1 pin anchor is an unversioned path | **Confirmed** | My line cite was the refusal *string* (`scripts/windows_freebuff_watch.py` l.1239–1245 is inside `_record_verifier_unavailable`). The comparison and the refusal are l.1199–1202; the path read is `scripts/driver_runtime_home.py` l.286–288. The mechanism is as filed. |
| F2 two pin carriers can disagree | **Confirmed, narrower mechanism** | The launcher binds them at launch: `harness/laptop_driver_ctl.py` l.830 and l.854 return the *home's* pin sha into `status.json`'s `head_sha`. The gap opens **inside** a tick, when `refresh_pin` adopts a new home (`windows_freebuff_watch.py` l.1295–1300) after `status.json` was written; nothing rewrites `head_sha`, so every later record is stamped with the previous pin. |
| F3 stale registry ids refused, never cleared | **Confirmed** | `scripts/lane_manifest.py` l.209–216 refuses; no writer anywhere rewrites the registry text. |
| F4 `mirror: pending` unowned | **Confirmed** | `scripts/driver_state_store.py` l.362 and l.436 write it; `pending_mirror` (l.439) and `mark_mirrored` (l.447) exist and only the CLI (l.546) reads the queue. |
| F5 composer `uncertain` has no owner | **Confirmed** | `scripts/composer_write_receipt.py` l.53 records it; `owns()` (l.64–73) requires `observed`, and `start()` (l.41–47) refuses only on `submit-attempted`, so an `uncertain` record is silently overwritten by the next intent. |
| F6 state homes the RCA omits | **Confirmed** | `control.json` (`windows_freebuff_watch.py` l.196, read l.1116) and `pin-refresh.log` (written at l.1162, 1224, 1242, 1310, 1322 — five copies of one path expression). |

Next: the five blocks in the form asked, then the safe cures on the branch with named tests.
