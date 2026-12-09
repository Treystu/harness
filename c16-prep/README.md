# C16-PREP — second-reader proof set (offline preparation)

This branch is **offline preparation for C16**. It holds the fixture set, the
protocol and the runner for the second-reader proof. It is not the C16 proof and
makes no claim about the live surface.

- **Offline.** Nothing here starts, stops or reads the live observer. No file here
  is a copy of the live index. No mock result is used to support a claim about it.
- **Not the C16 row.** C16 splits into C16-PREP (this, ungated) and C16-HOST
  (gated, not in this job).

## What is here

| Path | What it is |
|---|---|
| `PROTOCOL.md` | what the second reader checks, in what order, what each refusal means, and what each fixture must return |
| `fixtures/a-current` … `fixtures/h-clock` | eight cases; each document is a small `harness.evidence.index/v1` index plus the expected verdict |
| `fixtures/_payloads` | the two payload objects the reader fetches and pins |
| `fixtures/_empty-payloads` | a payload route that answers and holds nothing |
| `tools/second_reader.py` | the reader; version 2.0.0 |
| `tools/base_reader_evidence_publisher_read.py` | the published reader, copied byte for byte |
| `run-record.json` | the run: tool version, reader hash, pin, bounds, per-document verdicts and payload pins |
| `run-output.txt` | the same run as printed |

## How to run it

```
python c16-prep/tools/second_reader.py --json c16-prep/run-record.json \
  --pin-commit b1aacf53a62d61e820024295a5cde6e329be46cb \
  --pin-source "evidence/live-observer@9fb8db21 observer/tools/evidence_publisher_read.py"
```

It runs from this branch alone, with no network and no laptop state. Exit code 0
means every document matched its expected verdict.

## What 2.0.0 fixes

Version 1.0.0 trusted the document: it took `payload_sha256` as proof, used the
document's `freshness_bound_s`, and only compared `expires_at_utc` with the read
time. Version 2.0.0 does four things instead:

1. **Fetch and pin every payload.** The reader reads the bytes at each row's
   `path` and records their sha256 and byte count. It refuses an unservable
   route, a missing object, or a hash that does not match the declared one. The
   declared hash is a claim; the pin is the read.
2. **Enforce the source clock.** A row or generation stamped after the read time
   is refused.
3. **Apply its own bounds.** `MAX_AGE_S = 300` and `MAX_WINDOW_S = 600` live in
   the reader. The document's claimed bound is recorded and never obeyed.
4. **Name every refusal.** `REFUSE_*` plus a reason; a fault is
   `REFUSE_READER_FAULT`, never a traceback.

The positive suite is `a-current` (the coherent current read) and `e-lifecycle`
(the clean-versus-interrupted pair). Both run through the hardened reader.

## The base reader is the published one

`tools/base_reader_evidence_publisher_read.py` is byte-identical to
`observer/tools/evidence_publisher_read.py` at branch `evidence/live-observer`,
head `9fb8db218a3fdd7c4d2a86dc16057e2b95fe0957`; sha256
`77c1937eb817ebd5051e9f5ba783c35c6cff44c77f7886651224dc680b7905b4`. The runner
imports it and records the hash in every run. The additions live in the runner,
not in the published file.

## The finding that matters

On an index document the published reader answers `INDEX` and checks nothing
else. It does not age-check an index and it has no notion of authorization,
content, generation, payload or lifecycle. C16 therefore needs more than a second
process asking the same question: it needs the checks in `PROTOCOL.md`, and it
needs the publisher to emit the fields they read.

## Pin

- Base commit: `b1aacf53a62d61e820024295a5cde6e329be46cb`
- Published reader source: branch `evidence/live-observer`, head
  `9fb8db218a3fdd7c4d2a86dc16057e2b95fe0957`, path
  `observer/tools/evidence_publisher_read.py`
