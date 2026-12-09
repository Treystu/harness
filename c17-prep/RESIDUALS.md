# Residuals — what C17-PREP does not cover

These are named on purpose. A residual is a known hole with an owner, not a
gap that was missed. Items marked **owner-only** cannot be closed by an agent
under the standing fences.

## R1 — Same-runtime outage (not covered)

PLAN 1 starts at a boot. It does not cover a runtime that dies **while the
machine stays up**: a crash, an OOM kill, a hung publisher.

- Why out of scope: the job is fleet durability across a reboot or a machine
  change. In-place death is a different event with a different first step.
- What does exist: the deadman. A stopped publisher lets `expires_at_utc`
  pass, and a reader that computes age sees it. That is detection only when a
  watcher outside Adam reads it and raises the alarm (PLAN 2); nothing here arms
  that watcher.
- What does not exist: recovery. Nothing restarts the observer. On the record
  today, the last publisher stopped at 07:47 and nothing has published since.
- To bring it in scope: a supervised restart with a commission and a new
  `instance_id`, which is owner-only.

## R2 — Autorun (owner-only)

There are scheduled tasks on this machine (`Get-ScheduledTask`, read 10:35Z):

- `Harness-Wake-Alarm-20261007-0510-HST` — **Ready**
- `HarnessKeepalive` — Disabled
- `HarnessLaptopDriverSupervisor` — Disabled
- `HarnessLaptopDriverWatch` — Disabled
- `HarnessVisionWatch-7093801996` — Disabled
- `DriverManager-DiskHygiene` — Disabled

C17-PREP enables none of them and disables none of them. Whether anything runs
at boot is an owner decision, and a task that silently starts a driver is
exactly the event the fences exist to prevent. This plan treats "nothing
starts on boot" as the current, intended state.

## R3 — A second runtime (owner-only)

Nothing in these plans stops a second copy of the observer, a second install
tree, or a second machine from publishing to the same evidence branch.

- The hazard is concrete: two publishers, two generations, one branch. The
  mixed-generation case is the one the C16 reader refuses whole, so the result
  would be a refused read, not a wrong answer — but only if the reader checks
  generation. Today's published reader does not.
- Also owner-only: which host is the authority when two claim to be.

## R4 — Backup creation and restore execution (owner-only)

PLAN 3 names what must be created and how to restore it. It does not create a
backup and does not run a restore. Both write to disk; a restore also overwrites
the scratch path. The owner approves both.

Custody is owner-only in a second sense: the copy must be held outside Adam's
disk, power, account, network and control. No agent can create that custody or
check it, because the check means reading the copy from the custody location.
The bundle manifest (`harness.backup.manifest/v1`) must be written with the
bundle; a bundle without a manifest cannot be compared with a restore.

## R5 — Disk, clock and token limits (not covered)

- **Disk:** 15.14 GiB free at 10:34:34Z, falling. The 12-03 bundle is 1.006 GiB.
  A full restore-read of A needs about 2.2 GiB. The headroom exists now; it is
  not tracked by any alarm.
- **Clock:** every check compares two clocks. Skew between the publisher and
  the reader shows up as a false stale or a false fresh. No skew bound is set.
- **Token:** the GUI expects 401 without the owner token. A first boot on a new
  machine has no token, and the plan cannot test beyond the 401.
- **GitHub:** the evidence branch and the code both live there. A GitHub outage
  is a simultaneous loss of build and record. Named, not mitigated.

## R6 — Truth of the census (out of reach)

A hash-linked chain proves order and completeness. It does not prove the census
measured what it says it measured. The Leg 0b creation-time guard narrows this
(pid reuse), and it does not close it.

## R7 — Kalshi, Omada and the trading surface (out of scope)

The fleet here is the harness GUI and the evidence publisher. `:5001` and
`:8780` are named so the plan does not treat them as fleet members. No order,
no arming, no market action is in scope, and none was touched.

## R8 — Restore into production (out of scope)

Every procedure restores to a scratch path outside every repo. Restoring over
a live tree, or into the install location, is not covered and is not safe
without a separate gate.

## R9 — Expected-run and deadman watcher (owner-only)

PLAN 2 defines an external watcher that holds an expectation before the run and
alarms when the first link or the next link is missing. It defines the receiver
receipt. It arms nothing and no one has received an alarm from it.

- Why owner-only: it needs a host outside Adam, a channel the owner watches, and
  a named receiver. An agent on Adam cannot be the watcher; if Adam is down, the
  agent and the alarm are down together.
- What it closes: the case an internal hash chain cannot see — a run that never
  started. An empty chain is not evidence of a quiet run.
