# PLAN 1 — First boot and machine replacement

Offline preparation. This plan was not executed. No reboot was done and no
observer was started.

It covers two events:

- **E1 Reboot** — same machine, same disk, same install tree.
- **E2 Replacement** — a different machine, or the same machine after a disk
  or install change. Process ids, boot ids and local state from before the
  event mean nothing after it.

The steps are the same until S3. E2 adds the branches marked **[E2]**.

## The split the plan is built on

| Surface | Proves | Does not prove |
|---|---|---|
| **Console** — a page or an endpoint answering on `127.0.0.1:8767`, `:5001`, `:8780` | That process is alive at that instant, and which version it reports | That anything is being recorded, that the record is fresh, that the run is the pinned run |
| **Ledger** — git objects on `evidence/live-observer` and the run artifacts in the repo | What was published, when, by which instance, with which hashes; that a stop was clean or cut off | That the app is alive now. A ledger can be perfect and the fleet dead, or the fleet alive and the ledger stale |
| **Registry mirror** — `observer/registry/instances.json` | The launcher's own record of instances and receipts | The truth of its own claim. It is published by the same process it describes, so it cannot certify that process |

The rule that follows: **no step is closed by a console reading alone.** Every
step ends with a file whose hash is in the repo, and the next step reads that
file rather than the screen.

## S0 — Authorize and freeze

**Action.** The owner names the event (`E1` or `E2`), the pin, and the window.
No orders run in the same window. No battery arms.

**Check.** The order text contains an event id, the pin, and the words
"authorized first boot" or "authorized replacement". If it does not, stop.

**Evidence.** The order itself, in the issue or the dispatch record. This is
the only step with no machine evidence, and it is the gate for every step
after it.

## S1 — Identify the host before any process starts

**Action.** Record hostname, boot time, OS build, disk free. On E1 the boot
time is the event time.

**Console check.** None. Nothing is running yet, and nothing should be.

**Ledger check.** Read the previous boot's halt receipts and the registry
`updated_utc`. If the last stop has no receipt, the previous lifecycle is
`INTERRUPTED` and the closeout must say so.

**Evidence.** `host-record.json`: `{host, boot_utc, os_build, disk_free_gib,
last_receipt, last_registry_utc, read_utc}`.

## S2 — Read the ledger before you touch the machine

**Action.** Read `observer/standing/<app>/latest.json` and `observer/index.json`
from `evidence/live-observer` at a named commit. Compute
`age = read_utc - publisher.published_at_utc` and compare it with
`freshness_bound_s`. **Do not trust `state`, and do not trust
`deadman.expired`.**

**Why.** On 2026-12-09 at 10:36Z the standing record read
`state=CURRENT`, `expired=false`, `expires_at_utc=2026-12-09T07:52:04Z`. The
record was 2 h 44 min past its own expiry and still claimed to be live. The
`expired` flag was computed once, at publish time, and never updated. A reader
that trusts it sees a healthy surface that is not being observed.

**Check.** `age <= freshness_bound_s` (300 s). Fail → the surface is stale, and
every later console reading is decoration.

**Evidence.** `read-receipt.json`: `{read_utc, commit, published_at_utc,
computed_age_s, bound_s, verdict}`.

## S3 — Reconcile the registry with the process table

**Action.** For each instance in `observer/registry/instances.json`, ask three
questions: is the pid alive, what is its real creation time, and is that
creation time after the instance's `creation_utc`?

**Check.** Use the Leg 0b guard, `driver_core.lineage.judge` — `DESCENDANT`,
`RECYCLED` or `UNKNOWN`. A pid whose creation is before the instance's
creation is a recycled number, not the same process. Any `UNKNOWN` is a
finding, not a pass.

**Evidence.** `census.json`: per-instance verdicts, plus the processes that are
listening on the fleet ports but are not in the registry.

**[E2] Replacement branch.** Every pid from the old host is meaningless. Do not
reuse them and do not expect them. The first census on the new host starts with
an empty registry comparison and the previous lifecycle is `INTERRUPTED` unless
a halt receipt exists for the stop before the swap.

## S4 — Open the console surfaces, read them as claims

**Action.** For each surface: `:8767` (harness GUI, expects 401 without the
owner token), `:5001` (Kalshi), `:8780` (Omada, out of fleet scope but named so
nobody thinks it is part of the fleet).

**Check.** The version header names the pin. The page that answers belongs to
the app that owns the port. A 200 from the wrong app is a fail.

**Evidence.** `console-receipt.json` per surface: `{url, status, version_header,
commit_header, read_utc}`. This receipt is allowed to prove liveness only. It
may not be cited as evidence of accrual, freshness or correctness.

## S5 — Decide on the restart

**Action.** The observer does not restart itself. A restart needs a commission
with an authority line, a new `instance_id`, and a runtime pin that matches the
control head.

**Check.** The runtime tree exists at the pin;
`.runtime-pin.json.head_sha == control.json.head_sha`. If they differ, stop:
this is the pin mismatch that already burned Run 9, where every artifact named
`22132f80` and the order named `b1aacf53`.

**Evidence.** A new instance record in the registry schema
(`harness.observer.registry/v1`), with `creation_utc`, `pid`, `started_by`,
`provenance.argv`, `commission`, and `started_utc`.

**[E2] Replacement branch.** The install tree and the runtime pin do not exist
on the new host. They are rebuilt from the pin, and the pin is checked against
the repo before anything starts. A rebuilt tree is a different object even at
the same commit, so its own hash goes in the instance record.

## S6 — First cycle, checked by a second reader

**Action.** Let the observer publish one cycle. Then read it from a second
process, not from the publisher.

**Check.**
1. `published_at_utc` is after `boot_utc`.
2. `expires_at_utc == published_at_utc + freshness_bound_s`.
3. An independent clock computes `age <= 300 s`.
4. Each app's `payload_sha256` equals the hash of the bytes the app serves at
   its path.
5. `index.json` names every app that has a standing record, and no app that
   does not.

**Evidence.** Two files: the publish receipt and the second reader's receipt.
The second reader must be a different process from the publisher, otherwise it
proves only that the publisher agrees with itself.

## S6b — Arm the external expected-run watcher

**Action.** Before the first cycle is trusted, arm the watcher in PLAN 2. It
runs outside Adam and holds its own clock. It is given the run id, the cadence
and the first deadline, and it writes an arm record before the observer starts.

**Check.** The arm record exists outside Adam and names a first deadline that is
later than `boot_utc`. If no external watcher is armed, the first boot is not
observed: a boot that never reaches its first cycle leaves an empty chain, and an
empty chain cannot show that the run never started.

**Evidence.** `watcher-arm.json`: `{watcher_id, watcher_host, run_id,
expected_interval_s, first_deadline_utc, armed_utc}`. The receiver receipt for
the first expected cycle is `harness.alarm.receipt/v1` from PLAN 2.

## S7 — Prove the census chain is intact from the boot

**Action.** Run the chain verifier from S1 to now.

**Check.** First link `seq=1`, `prev_sha256` null, and every later link's
`prev_sha256` equals the canonical hash of the link before it. See PLAN 2.

**Evidence.** `chain-verdict.json`: `{run_id, links, head_sha256, gaps,
verdict}`. A gap is a named link, not a count.

## S8 — Close out

**Action.** One record, in the repo, that names: event id, host, `boot_utc`,
pin, old generation, new generation, the read receipt from S2, the console
receipts from S4, the instance record from S5, the second-reader receipt from
S6, and the chain head from S7.

**Check.** A reader who has only this record can tell what survived, what did
not, and which claim rests on which file. No step may cite the console as its
only proof.

## Failure branches

- **S2 fails** (stale surface) — record it, and do not let S4 or S6 use
  "CURRENT" as a pass. The surface being stale is a finding to publish, not a
  reason to skip the steps.
- **S3 returns a `RECYCLED` pid** — the registry is describing a different
  process. Stop and publish the mismatch before any start.
- **S5 pin mismatch** — stop. Do not start, and do not "fix" the pin.
- **S6 publishes but the age check fails at the second reader** — the
  publisher's clock and the reader's clock disagree. Record both times and the
  skew; do not adjust either clock in the same window.
