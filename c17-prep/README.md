# C17-PREP — fleet durability

**Offline preparation only.** Nothing in this folder was measured on a live
observer cycle, nothing was restored, nothing was rebooted, no backup was
created or deleted, and nothing was started or stopped. Every figure below was
read from a file or a read-only command, and each one carries its path and the
time it was read. See `facts.json` for the same figures in machine-readable
form.

Built at pin `b1aacf53a62d61e820024295a5cde6e329be46cb`, on Adam, Windows 11,
user SCM, 2026-12-09. The work was read-only: no orders, no keys, no
restart, no arming.

## The question C17 asks

Does the fleet, and its evidence, survive a reboot or a machine change — and
can a backup be restored and read back?

Two risks are already on record:

1. **No current backup restore-read exists.** No one has opened a backup and
   read the fleet out of it.
2. **The observer was stopped, so its evidence surface went stale.** The
   published record still says `state: CURRENT` and `expired: false` while its
   own `expires_at_utc` is 2 h 44 min in the past at the time of this read.

Both risks are confirmed below, not assumed. The second one is worse than
"stale": the record is self-inconsistent, so a reader that trusts the record's
own `state` field is told the surface is live when nothing is publishing.

## What is here

| File | What it answers |
|---|---|
| `PLAN-1-FIRST-BOOT.md` | The ordered steps after a reboot or a machine swap, the check at each step, the evidence each step must leave, and which surface proves what |
| `PLAN-2-CENSUS-CHAIN-ALARM.md` | How a missing link in the runner census becomes an alarm that a named person receives and acknowledges |
| `PLAN-3-BACKUP-RESTORE-READ.md` | Every backup that exists now, with path, size and date; what a restore-read means for each; the exact scratch-restore procedure |
| `RESIDUALS.md` | What these plans do not cover, named as residuals, with the owner-only items marked |
| `facts.json` | Every figure used, with source path, source kind and read time |

## The facts on the face

All read on 2026-12-09 between 10:34:34Z and 10:39Z unless stated.

| Fact | Value | Source | Age at use |
|---|---|---|---|
| Disk free on C: | 15.14 GiB | `Get-CimInstance Win32_LogicalDisk`, read 10:34:34Z | 0 min |
| Ledger bundle, newest | 1,080,246,268 bytes (1.006 GiB), 2026-12-03T17:41:40Z | `C:\Users\SCM\Documents\GitHub\ledger-bundles\slow-lane-ledger-allrefs-20261203T174132Z.bundle` | 5 d 17 h |
| Ledger bundle, 11-28 | 285,893,525 bytes (0.266 GiB), 2026-11-28T00:31:34Z | `...\ledger-bundles\slow-lane-ledger-allrefs-20261128.bundle` | 11 d 10 h |
| Claude project archive | 185,857,684 bytes (0.173 GiB), 2026-12-05T04:12:22Z | `C:\Users\SCM\Documents\GitHub\process-watch-work\claude-projects.tar.gz` | 4 d 6 h |
| Bundle verify | "The bundle records a complete history" for both ledger bundles | `git -C slow-lane-ledger bundle verify <bundle>`, read 10:36Z | 0 min |
| Preservation ref in the 11-28 bundle, absent from the 12-03 bundle | `refs/heads/audit-true-main-03928bf` → `03928bf7` | `git bundle list-heads`, read 10:36Z; origin also serves it at the same sha (`git ls-remote`, 10:41Z) | 0 min |
| Standing record, kalshi-gui | `state=CURRENT`, `expired=false`, `expires_at_utc=2026-12-09T07:52:04Z`, published 07:47:04Z | `observer/standing/kalshi-gui/latest.json` @ `evidence/live-observer`, read 10:36Z | record 2 h 49 min old, **2 h 44 min past its own expiry** |
| Registry mirror | `updated_utc=2026-12-09T07:47:32Z`, host Adam, observer 1.0.0, 4 instances | `observer/registry/instances.json` @ `evidence/live-observer`, read 10:35Z | 2 h 48 min |
| Pinned runtime | `C:\Users\SCM\Harness-install\22132f80\tree` | Leg 0a census, 2026-12-09T09:54:33Z | 41 min |
| Harness clone HEAD | `668b84ba`, branch `battery9-sampler-v5-commission` | `git rev-parse`, read 10:34Z | 0 min |
| Scheduled tasks | `Harness-Wake-Alarm-20261007-0510-HST` = Ready; `HarnessKeepalive`, `HarnessLaptopDriverSupervisor`, `HarnessLaptopDriverWatch`, `HarnessVisionWatch-7093801996`, `DriverManager-DiskHygiene` = Disabled | `Get-ScheduledTask`, read 10:35Z | 0 min |
| File History / OneDrive sync | no File History config; Documents not redirected; no `OneDrive\Documents` | `Get-ItemProperty ...User Shell Folders`, read 10:37Z | 0 min |

## What this preparation does not claim

- It does not claim a restore works. It names what a restore-read is and how
  to run one, onto a scratch path with a distinct reader path. The restore was
  not run.
- It does not claim custody. No bundle of the fleet exists, no manifest exists
  and no copy is held outside Adam's disk, power, account, network or control.
- It does not claim a run that never starts will alarm. No external watcher was
  armed and no receiver receipt exists; PLAN 2 names the watcher, the expectation
  and the receipt the gate must see.
- It does not claim the alarm reaches anyone. It names the test that proves
  delivery and the receipt that proves a person read it. That test needs a
  person and, for the live half, a running run.
- It does not claim the fleet survives a machine change. It is a plan to find
  out.
