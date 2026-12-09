# PLAN 2 — Census-chain alarm read-back

Offline preparation. No chain was built, no alarm was raised, and no one was
paged by this work.

## What exists today

There is **no census chain**. This is a finding, not an assumption.

- `C:\Users\SCM\evidence\t3-run9\zero_orphan_census.json` has `capture_time`,
  `launch_chain`, `target_pid`, `runner_pid`, `orphan_windows`, `zero_orphan`
  (keys read 10:38Z). `launch_chain` is the **process ancestry** — runner,
  spawned, parent — not a link to an earlier census.
- `pre_launch_process_listing.json` has `capture_time, count, method,
  processes, started_at, target_image_set`. No link field.
- The sampler (`scripts/battery9_control_plane_sampler.ps1`, 4,853 bytes, read
  10:38Z) writes `armed`, `sample {i, ts}` and `stopped {samples}` rows into a
  jsonl. `i` restarts at 1 on every run. There is no `run_id` and no
  `prev_sha256`.

So today: a deleted census file, a deleted run, or a run that never happened
leaves no trace that anyone can detect. Two runs look identical to one long
run. The gap is invisible because nothing points at what should be there.

## The record the chain needs

One file per census, immutable once written:

```json
{
  "schema": "harness.census.chain/v1",
  "run_id": "battery9-20261209T201500Z",
  "seq": 3,
  "prev_sha256": "<sha256 of record seq 2>",
  "captured_at_utc": "2026-12-09T20:15:07Z",
  "census": { "...": "the existing census body, unchanged" },
  "self_sha256": "<sha256 of this object without self_sha256>"
}
```

`self_sha256` is computed over the canonical JSON of every field except
`self_sha256` — the same canonical-form rule the evidence reader already uses.
`prev_sha256` is the previous record's `self_sha256`.

## The verifier rules

The verifier walks the chain from the first link and stops at the first
failure. Each failure names the link.

| Rule | Test | Alarm text |
|---|---|---|
| R1 | First link has `seq=1` and `prev_sha256=null` | "chain does not start at 1" |
| R2 | `seq` increases by exactly 1 | "link missing after seq N: expected N+1, found M" |
| R3 | `prev_sha256` equals the previous record's `self_sha256` | "link N does not point at link N-1" |
| R4 | No `(run_id, seq)` appears twice | "duplicate link N" |
| R5 | `captured_at_utc` strictly increases | "link N is out of order" |
| R6 | `self_sha256` matches the body | "link N was edited after it was written" |
| R7 | The last link is younger than the census bound, or a halt receipt exists for the run | "run N stopped linking without a receipt" |

R7 is the one that catches the case on record: the observer was stopped, and
the surface went stale. A chain that simply stops is not a pass.

## Externally observed expected run (the only detector of a run that never started)

**An internal hash chain cannot show a run that never started.** The chain is
the set of records that were written. If the first record is never written, the
chain is empty, and an empty chain is indistinguishable from a run that has not
begun, a run whose records were deleted, and a machine that is simply off. No
link, hash or self-check inside the record can report an absent first link,
because there is no record to carry the report.

So the start of a run is observed from OUTSIDE the machine, against an
expectation stated BEFORE the run. The watcher is not the runner and does not
share its process, disk, account or power.

| Step | Record | Fields |
|---|---|---|
| Arm | `harness.census.expected/v1` | `watcher_id`, `watcher_host`, `run_id`, `expected_interval_s`, `first_deadline_utc`, `armed_utc`, `clock_offset_ms` |
| Expect | the same record, held outside Adam | the next census due by `last_captured_at_utc + expected_interval_s` |
| Alarm | `harness.alarm.expected_run/v1` | `alarm_sha256`, `run_id`, `expected_by_utc`, `observed_utc`, `missing` (`first_link` or `next_link`), `channel` |
| Receive | `harness.alarm.receipt/v1` | `alarm_sha256`, `actor`, `received_utc`, `channel`, `latency_s` |

The rules the watcher applies:

- **W1 — first link.** No link with `seq=1` by `first_deadline_utc` → alarm
  naming `missing: first_link`. This is the case the chain cannot see.
- **W2 — next link.** No new link by `last_captured_at_utc + expected_interval_s`
  → alarm naming `missing: next_link` and the last link it did see.
- **W3 — receipt.** Every alarm carries a receiver receipt whose
  `alarm_sha256` equals the alarm's hash. An alarm with no receipt is a failed
  read-back, not a delivered one.

The watcher also reads the published deadman (`expires_at_utc`). A deadman is a
record that expires; it becomes a signal only when something outside the
failure domain reads it and alarms. A deadman that no external watcher reads is
a timestamp, not an alarm.

## What "someone actually receives" means

A log line is not delivery. A green dashboard is not delivery. Delivery is an
alarm that a **named person acknowledged with a time**, or an alarm that proves
itself by **absence**.

Two channels, used together:

1. **Named acknowledgement.** The alarm is filed where a person sees it (an
   issue comment on the commission, or the owner's alert surface), and the
   person answers with an `ack` record:

   ```json
   { "schema": "harness.alarm.ack/v1", "alarm_sha256": "...",
     "actor": "owner", "ack_utc": "...", "channel": "issue comment" }
   ```

   The ack names the alarm's hash, so it cannot be a generic "seen".

2. **Deadman by absence.** For the case where the alarm cannot be sent at all
   (the machine is down), the only self-proving signal is a record that
   expires. The published standing record already does this: `expires_at_utc`
   passes and any reader that does its own age check sees it. This channel
   needs no one to log in, and it is the reason the age check in PLAN 1 S2
   matters more than the alarm.

## The read-back test

The test has three parts. All of it can run offline except part 3.

**Part 1 — the alarm fires.** Build a 5-link fixture chain. Cut link 3
(remove it). Run the verifier.

- Expected: exit non-zero, one alarm, and the alarm names **seq 3** as the
  missing link.
- Negative control A: the intact 5-link chain → zero alarms, exit 0.
- Negative control B: edit one byte in link 4's body → alarm names link 4 by
  R6, not R2.
- Negative control C: duplicate seq 2 → alarm by R4.

A verifier that fires on the cut chain but also fires on the intact chain has
proved nothing, so the controls are part of the test, not an extra.

**Part 2 — the alarm reaches a person.** Deliver the alarm from part 1 to the
named channel. Record the ack with actor and time. The ack's
`alarm_sha256` must equal the alarm's hash.

- Fail condition: no ack within the ack bound. A missing ack is a failed
  read-back, not an untested one.

**Part 3 — the live half (C17-HOST).** The same verifier against the chain of
a real run, plus an induced gap that does not destroy evidence: point the
verifier at a chain with the last link withheld, and confirm the alarm names
the withheld link and the ack arrives. Nothing is deleted from the live
record.

**Evidence left behind.**
`chain-alarm-test.json`: `{fixture_sha256, cut_seq, alarm_sha256, alarms[],
controls{intact, edited, duplicate}, verdict}` and
`ack.json`: `{alarm_sha256, actor, ack_utc, channel, latency_s}`.

## Limits, named

- The chain does not exist yet. This plan defines it; it does not build it.
- Hash links prove **order and completeness**, not truth. A census that lies
  links perfectly.
- An alarm proves a message was received, not that anyone acted. The ack is
  the boundary.
- The dev machine and the alarm channel share one failure domain. If Adam is
  gone, only the absence channel works, and only for records already
  published. That is why the watcher must run outside Adam: an alarm raised on
  the failed machine cannot report that machine's failure.
- An internal hash chain proves order and completeness of written links. It
  cannot show a run that never started; only an external expectation and a
  receiver receipt can. This plan defines both; it neither arms a watcher nor
  asks anyone to receive an alarm.
