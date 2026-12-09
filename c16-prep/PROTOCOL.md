# C16 second-reader protocol (offline preparation)

**These are fixtures, not a live observation.** Every document under `fixtures/` is
written by hand for this preparation. No fixture is a copy of the live index, and
no result here supports a claim about the live surface.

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
authorization, no content, no generation, no lifecycle.

That is the gap C16 closes. The second reader keeps that reader's hash and
freshness logic (it imports the file byte for byte) and adds the index-level
checks below.

## Fields the reader needs on the index

The current index does not carry them. They are proposed here and the gate must
adopt them before C16-HOST can pass.

| Field | Meaning | Why the reader needs it |
|---|---|---|
| `access.authorization` | `tokenless` is the only accepted value | a reader that was not authorized must not accept |
| `access.content` | `full` is the only accepted value | a metadata-only index cannot be verified |
| `generation.id` | one id for the whole document | a mixed document must be refused whole |
| `apps.<app>.generation_id` | must equal `generation.id` | detects a row left from an older cycle |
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
6. **freshness** — `freshness_bound_s` must be a positive integer, every row's
   `state` must be `CURRENT`, and the read time must not be past any row's
   `expires_at_utc`. The rejection names the bound it used and the row that
   expired. This is the age rule, stated rather than inferred. *Fail-closed on an
   unknown bound.*
7. **lifecycle** — `lifecycle.state` must be `running` or `stopped_clean`.
   `stopped_clean` also requires a stop record with `clean: true` and the same
   `generation_id`. `interrupted`, an unknown state, or a missing lifecycle is a
   rejection. *Fail-closed.*

A read stops at the first failing check. `rejected_by` names the kind: `parse`,
`schema`, `auth`, `content`, `generation`, `age`, `lifecycle`.

## What each fixture must return

| Fixture | Documents | Expected |
|---|---|---|
| `a-current` | 1 | accepted; generation one, lifecycle running, all rows inside the 300 s bound |
| `b-stale` | 1 | rejected on **age**; reason names freshness bound 300 s and the expired row |
| `c-access` | 2 | `index-unauthorized.json` rejected as **auth**; `index-metadata-only.json` rejected as **content** |
| `d-mixed-generation` | 1 | rejected as **generation**; one row is one generation behind, and the whole read is refused |
| `e-lifecycle` | 2 | `index-clean.json` accepted with lifecycle `stopped_clean`; `index-interrupted.json` rejected as **lifecycle** |

Case (e) uses the same `generation.id` in both documents, so the only difference
the reader can see is the lifecycle record. That is what makes it a test of
telling them apart.

## Evaluation time

Each fixture carries `c16_prep.evaluated_at_utc`. The reader evaluates at that
instant, not at the wall clock, so the result is the same on any day and offline.
No fixture result depends on the time this branch was built.

## Limits of this preparation

- Fixtures only. No live read, no observer start, no mock result used for any
  claim about the live surface.
- The four proposed fields are not emitted by the current publisher. Until they
  are, the live index would be rejected at check 2 (authorization not stated).
  That is the fail-closed behaviour working, not a defect in the fixtures.
- C16-HOST is the gated leg. It needs a live observer cycle, a real index carrying
  the four fields, and an independent reader process reading it from outside the
  laptop.
