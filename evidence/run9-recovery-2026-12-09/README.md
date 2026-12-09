# Run 9 original evidence recovery, 2026-12-09

Read-only recovery of the Battery #9 Run 9 pre and post process census, its stdout and its exit code.
Recovered on Lucas's laptop Adam by the Freebuff seat, 2026-12-09, between 09:59Z and 10:22Z.
Nothing was started, stopped, changed or deleted on the laptop.

## What is recovered (true originals)

These are byte copies. Every modification time is preserved. Every sha256 is in MANIFEST.json.

| File | Source on the laptop |
|---|---|
| originals/t3-run9/ (14 files) | `C:\Users\SCM\evidence\t3-run9\` |
| originals/launch/t3-run9-launch.log | `C:\Users\SCM\Documents\GitHub\process-watch-work\t3-run9-launch.log` |
| originals/target/t3-run9.txt | `C:\Users\SCM\Desktop\t3-run9.txt` |
| originals/fixture/test_t3_target_app.py | `C:\Users\SCM\AppData\Local\Temp\t3_fixture_hsfmr1y2\` |
| provenance/arming-receipt.json | `C:\Users\SCM\Harness-install\checkout-076d65d4\artifacts\battery\` |
| provenance/transcript.json | `C:\Users\SCM\Harness-install\checkout-076d65d4\artifacts\battery\` |

The pre census is `originals/t3-run9/pre_launch_process_listing.json`. It was captured at 2026-12-08T20:39:38Z and returned count 0.
The post census is `originals/t3-run9/zero_orphan_census.json`. It was captured at 2026-12-08T20:39:55Z.
The stdout is `originals/launch/t3-run9-launch.log`. Its last line is `[launch] exit_code=1`.
The target file the run saved is 11 bytes and its sha256 is `b94d27b9...efcde9`, the sha256 of `hello world`.
The fixture hash in the run matches the recovered fixture byte for byte: `b4fb4a67...ab9b75`.

## What is NOT an original

- `not-originals/temp-20261208/` holds three files from one Temp folder. Two of them have the same byte length as the launcher and the runner that Run 9 attested, but different sha256 values. Their attestation names t3-run8, not t3-run9. They are kept so the difference can be checked. They are not Run 9 evidence.
- This README, MANIFEST.json, PIN.json, GAPS.json and the OBSERVATION file describe the recovery. They are not part of the run.
- No new census was taken. No file here is a fresh observation of Run 9.

## The command

Verbatim from the second line of the launcher log:

```
C:\Python314\python.exe C:\Users\SCM\AppData\Local\Temp\t3_runner_iw54ye2i.py --audited-hash 3f237d74eb365545cf0952f3a0a1314deae15a52a64219426995886a1e04d6e4 --commit 17d9a957ee4e6d88a18fbd6d01a916b52acada9f
```

That Temp runner path is gone. The same runner bytes are `originals/t3-run9/materialized_runner.py`, sha256 `3f237d74...04d6e4`.

## The pin is not what the commission says

The commission names `b1aacf53`. The run's own files name `22132f80`:

- `runner_fixture_hashes.json`: harness_pin_expected and harness_pin_actual are both `22132f80a70ce4afcb79d8da1b5384803158b292`, harness_pin_ok true, harness_root `C:/Users/SCM/Harness-install/22132f80/tree`.
- `arming-receipt.json` and `discharge_record.json`: pin `22132f80...`.

`b1aacf53` is the merge of PR #1071 at 2026-12-09T01:10:47Z. Run 9 stopped at 2026-12-08T20:39:59Z, four hours and thirty-one minutes earlier. No Run 9 file can name it. See PIN.json.

## What the run shows

- Start 2026-12-08T20:39:37.226Z. Stop 2026-12-08T20:39:55.775Z. Duration 18.55 s.
- Window title `T3 Proof Target - 4208`. Target process 4208, runner 10328.
- Verdict in the record: completed, all_steps_ok true, saved true.
- Post census: zero_orphan false, orphan_windows empty, orphan_proc_alive false, eight surviving non-target PIDs listed.
- Exit code 1. The launcher returns 1 when the orphan term is not clean.

## What is missing

See GAPS.json. In one line: the exact launcher bytes are gone, and no artifact binds Run 9 to `b1aacf53`.

## Kept separate from Run 9

- Current disk: C: 15.18 GiB free of 236.25 GiB, read at 2026-12-09T10:06:04Z. See OBSERVATION-2026-12-09T100604Z.json.
- Current writer: the largest standing file is `C:\Users\SCM\Documents\GitHub\_reload_watch_events.jsonl`, 4.185 GiB, last written 2026-12-08 15:19:32 HST. The newest writes in the GitHub folder were git objects in Kalshi-Trader at 2026-12-09 00:02 HST.
- Neither figure is Run 9 evidence.

## Line endings

The recovered files keep their original line endings. The launcher log and several of the JSON files use CRLF.
A clone that converts line endings will show different bytes. Check the sha256 values in MANIFEST.json, or fetch from the raw route, not from a checked-out file.
