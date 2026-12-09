# C16 second-reader protocol (offline preparation, reader 2.0.0)

**These are fixtures, not a live observation.** Every document under `fixtures/`
is written by hand for this preparation, and every payload under
`fixtures/_payloads/` is a fixture too. No fixture is a copy of the live index,
and no result here supports a claim about the live surface.

## The surface under test

The observer publishes `observer/index.json`, schema `harness.evidence.index/v1`,
on cadence 60 s with a freshness bound of 300 s. The observer is stopped and its
last snapshot expired at 2026-12-09T07:52:04Z. C16 is the proof that a second
reader, an independent process, sees the truth about that index.

## What the published reader does today

`observer/tools/evidence_publisher_read.py` is the published reader. For a
standing snapshot it applies one rule: CURRENT only while `now <=
deadman.expires_at_utc` and `state == CURRENT` and the payload hash matches.
For an index document it answers `INDEX` and checks nothing else: no age, no
authorization, no content, no generation, no payload, no lifecycle.

That is the gap C16 closes. The second reader keeps that reader's hash logic (it
imports the file byte for byte) and adds the index-level checks below.

## What changed in 2.0.0

The 1.0.0 reader trusted the document. It compared `expires_at_utc` with the read
time, used the document's own `freshness_bound_s`, and took `payload_sha256` as
proof. A document could declare a ten-year bound, invent a hash, and pass.

2.0.0 refuses to take those claims:

1. **Payload fetch and pin.** For every row the reader opens the payload at the
   row's `path` under a declared payload root, reads the bytes, and computes
   their sha256. It records a pin: `path`, `declared_sha256`, `fetched_sha256`,
   `bytes`, `source`, `status`. The declared hash decides nothing by itself. The
   read is refused when the route does not answer (`unservable`), the object is
   absent (`missing`), or the fetched hash differs from the declared one.
2. **Source clock.** No row stamp and no generation stamp may be later than the
   read time. A document published in the future is refused, not accepted as
   very fresh.
3. **The reader's own bounds.** `MAX_AGE_S = 300` and `MAX_WINDOW_S = 600` are
   constants in the reader. `freshness_bound_s` from the document is recorded as
   `claimed_bound_s` and is never used to decide a read. A ten-year expiry window
   is refused even when the document calls it fresh.
4. **Named refusals.** Every refusal is one of the `REFUSE_*` names in
   `REFUSALS`, with a reason. An unexpected fault is caught and returned as
   `REFUSE_READER_FAULT`; the runner prints no traceback.

## Fields the reader needs on the index

The current index does not carry them. They are proposed here and the gate must
adopt them before C16-HOST can pass.

| Field | Meaning | Why the reader needs it |
|---|---|---|
| `access.authorization` | `tokenless` is the only accepted value | a reader that was not authorized must not accept |
| `access.content` | `full` is the only accepted value | a metadata-only index cannot be verified |
| `generation.id` | one id for the whole document | a mixed document must be refused whole |
| `apps.<app>.generation_id` | must equal `generation.id` | detects a row left from an older cycle |
| `apps.<app>.path` | the servable path of the payload | the reader fetches the payload from here |
| `apps.<app>.payload_sha256` | the publisher's declared hash | compared with the fetched hash; never trusted alone |
| `lifecycle.state` | `running`, `stopped_clean`, `interrupted` | a cut-off cycle is not a clean state |
| `lifecycle.stop_record` | `clean`, `stopped_at_utc`, `generation_id` | proves the stop belongs to this generation |

## Checks, in this order

1. **schema** — the document must be an object with `schema` exactly
   `harness.evidence.index/v1` and a non-empty `apps` map. *Fail-closed.*
2. **authorization** — `access` must be stated and `authorization` must be
   `tokenless`. An absent block is a rejection, not a default. *Fail-closed.*
3. **content** — `access.content` must be `full`. *Fail-closed.*
4. **generation** — `generation.id` must be stated, and every app row's
   `generation_id` must equal it. One mismatch refuses the whole document; the
   reader never picks one generation. *Fail-closed.*
5. **rows** — each row needs `path`, an integer `port`, a 64-hex
   `payload_sha256`, and readable, non-inverted `published_at_utc` /
   `expires_at_utc`. *Fail-closed.*
6. **payload** — fetch and pin each row's payload; refuse on an unservable route,
   a missing object, or a hash that does not match the declared one. *Fail-closed.*
7. **source_clock** — no row or generation stamp may be later than the read time.
   *Fail-closed.*
8. **freshness** — for every row: the window (`expires - published`) must not
   exceed the reader's `MAX_WINDOW_S`; the read must not be past `expires`; the
   age must not exceed the reader's `MAX_AGE_S`; the row must claim `CURRENT`.
   Each rejection names the row, the figure, and the reader's own bound. The
   document's `freshness_bound_s` is reported, not obeyed. *Fail-closed.*
9. **lifecycle** — `lifecycle.state` must be `running` or `stopped_clean`.
   `stopped_clean` also requires a stop record with `clean: true` and the same
   `generation_id`. `interrupted`, an unknown state, or a missing lifecycle is a
   rejection. *Fail-closed.*

A read stops at the first failing check. `rejected_by` names the check and
`refusal` names the rule.

## Named refusals

| Name | Meaning |
|---|---|
| `REFUSE_PARSE` | the document is not a JSON object |
| `REFUSE_SCHEMA` | wrong schema, or apps missing or empty |
| `REFUSE_AUTHORIZATION` | access is not stated, or is not tokenless |
| `REFUSE_CONTENT` | content is not `full` |
| `REFUSE_GENERATION` | generation missing, or rows carry two generations |
| `REFUSE_ROW_SHAPE` | a row field is missing or its time window is unreadable/inverted |
| `REFUSE_PAYLOAD_UNSERVABLE` | the payload route does not answer |
| `REFUSE_PAYLOAD_MISSING` | the route answers, but the object is absent |
| `REFUSE_PAYLOAD_HASH_MISMATCH` | the fetched bytes do not match the declared hash |
| `REFUSE_SOURCE_CLOCK` | a source stamp is later than the read time |
| `REFUSE_EXPIRY_WINDOW` | the row window is longer than the reader's `MAX_WINDOW_S` |
| `REFUSE_EXPIRED` | the read time is past the row's own expiry |
| `REFUSE_MAX_AGE_EXCEEDED` | the row is older than the reader's `MAX_AGE_S` |
| `REFUSE_STATE` | the row does not claim `CURRENT` |
| `REFUSE_LIFECYCLE` | the lifecycle is interrupted or unknown |
| `REFUSE_READER_FAULT` | the reader itself failed; the read is refused |

## Payload routes in this fixture set

| Route | What it is |
|---|---|
| `../_payloads` | two fixture payloads, one per app; their hashes are in every fixture index |
| `../_empty-payloads` | a directory that answers and holds no payload (missing case) |
| `../_absent-route` | a route that does not exist (unservable case) |

A fixture names its route in `expected.json`, per case or per document. The pin
records the route label, never the build path, so a committed run record reads
the same on any machine.

## What each fixture must return

| Fixture | Documents | Expected |
|---|---|---|
| `a-current` | 1 | **accepted**; generation one, lifecycle running, payloads fetched and pinned inside the reader's own bounds |
| `b-stale` | 1 | refused **`REFUSE_EXPIRED`**; the read is 240 s after expiry |
| `c-access` | 2 | `index-unauthorized.json` → **`REFUSE_AUTHORIZATION`**; `index-metadata-only.json` → **`REFUSE_CONTENT`** |
| `d-mixed-generation` | 1 | **`REFUSE_GENERATION`**; one row is one generation behind; the whole read is refused |
| `e-lifecycle` | 2 | `index-clean.json` **accepted** with lifecycle `stopped_clean`; `index-interrupted.json` → **`REFUSE_LIFECYCLE`** |
| `f-payload-unreachable` | 2 | `index-unservable.json` → **`REFUSE_PAYLOAD_UNSERVABLE`**; `index-missing.json` → **`REFUSE_PAYLOAD_MISSING`**; both claim full tokenless access |
| `g-payload-hash` | 1 | **`REFUSE_PAYLOAD_HASH_MISMATCH`**; the harness-gui declared hash is not the hash of the bytes at its path |
| `h-clock` | 3 | `index-future.json` → **`REFUSE_SOURCE_CLOCK`**; `index-overlong-expiry.json` → **`REFUSE_EXPIRY_WINDOW`**; `index-overstated-bound.json` → **`REFUSE_MAX_AGE_EXCEEDED`** |

Case (e) uses the same `generation.id` in both documents, so the only difference
the reader can see is the lifecycle record. Case (e) and case (a) are the
positive suite: the coherent current read and the clean-versus-interrupted pair,
both read through the hardened checker.

## Evaluation time

Each fixture carries `c16_prep.evaluated_at_utc`. The reader evaluates at that
instant, not at the wall clock, so the result is the same on any day and offline.
`--read-time` overrides it for an operator; the run record names which clock was
used. No fixture result depends on the time this branch was built.

## Limits of this preparation

- Fixtures only. No live read, no observer start, no mock result used for any
  claim about the live surface.
- The payload root is a local fixture directory. A live reader would fetch over
  the declared route; this preparation proves the check order and the refusals,
  not the network path.
- The proposed fields are not emitted by the current publisher. Until they are,
  the live index would be rejected at check 2 (authorization not stated). That is
  the fail-closed behaviour working, not a defect in the fixtures.
- C16-HOST is the gated leg. It needs a live observer cycle, a real index carrying
  the fields above, and an independent reader process reading it from outside the
  laptop. The gate must also rule on the field names and on `MAX_AGE_S` and
  `MAX_WINDOW_S`, which are the reader's own constants, not the publisher's.
