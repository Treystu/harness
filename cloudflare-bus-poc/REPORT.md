# Cloudflare bus POC — proof report

Date: 2026-12-09 (proof run completed 23:37–23:39 UTC; retry approved by Lucas
in the main chat 13:35 HST after the first attempt's network approval timed
out).

## Deployed surface (landed by the earlier build lane; verified, not rebuilt)

- Worker: `muse-bus-poc` at https://muse-bus-poc.bigenergyco.workers.dev
- Store: Workers KV, binding `BUS_KV` → existing SHARE_KV namespace
  `352d6d3f9d634f729a31a0b2a7dc0176`, account `0e758b340d7cb5e4f75d90871c42fda7`
- Auth: single shared bearer token (Worker secret `BUS_TOKEN`); the value is
  held locally in `bus-token.txt` (chmod 600) and appears nowhere in this pack.
- API: `POST /channels/{channel}/messages` (append-only),
  `GET /channels/{channel}/messages?since_seq=N` (incremental poll).
  KV keys: `buspoc:{channel}:head`, `buspoc:{channel}:msg:{seq}`.

## Defect found and fixed during this proof run

- **Client defect (not a Worker defect):** the first step-0 read via
  `bus-client.py` returned Cloudflare edge **HTTP 403, error 1010** — the edge
  bans the default `Python-urllib` user-agent signature, so the request never
  reached the Worker. A curl control read with the same token returned 200,
  isolating the defect to the client. Minimal fix: `bus-client.py` now sends
  `User-Agent: muse-bus-client/1.0`. The Worker code was not changed and was
  not redeployed. The proof then restarted from step 0 with the fixed client.

## Proof steps — observed values (each step a fresh client process)

Channel `poc` throughout. Latencies are client-side round-trip wall clock.

| Step | Call | Observed |
|---|---|---|
| 0 (settle) | GET since_seq=0 | HTTP 200, 2383 ms — `head_seq: 0`, `messages: []`. **The earlier timed-out POST did NOT land**; the channel was empty, so step (a) was run in this attempt (no duplicate). |
| a | POST dispatch, from `poc-seat-a` | HTTP 201, 2407 ms — `seq: 1`, `ts: 2026-12-09T23:37:20.802Z`, body returned exactly as sent. |
| b | GET since_seq=0 (reader) | First read (~5 s after the POST): HTTP 200, 3010 ms — `head_seq: 0`, `messages: []` (**KV propagation lag**, see limitations). Retry after a 45 s pause: HTTP 200, 2103 ms — `head_seq: 1`, the seq-1 dispatch present with body **byte-identical** to what was posted, same `seq` and `ts`. |
| c | POST ack, from `poc-seat-b`, body referencing seq 1 | HTTP 201, 2889 ms — `seq: 2`, `ts: 2026-12-09T23:38:39.564Z`. |
| d | GET since_seq=1 (incremental poll) | HTTP 200, 1621 ms — `head_seq: 2`, **only** the seq-2 ack returned. Incremental poll path works. |
| e1 | GET with a wrong bearer token | HTTP 401, 1485 ms — `{"error":"unauthorized"}`. |
| e2 | GET with no Authorization header (curl) | HTTP 401, ~1926 ms — `{"error":"unauthorized"}`. |
| f | Latencies | Recorded per step above: POSTs 2407 ms / 2889 ms; GETs 1485–3010 ms. These include this sandbox's slow egress path and are client-observed, not Worker-side timings. |

Round trip proven: a dispatch posted by one seat identity was read back
byte-identical by a reader, acknowledged by a second seat identity, and the
incremental `since_seq` poll returned only the new message. Unauthenticated
and wrongly-authenticated reads are rejected.

## Named limitations

- **KV read-after-write is not immediate.** An authoritative read ~5 s after a
  successful POST still saw the pre-POST state; the write was visible on a
  retry ~50 s after the POST. Any consumer of this bus must poll with retry /
  tolerate propagation lag (Workers KV is eventually consistent across edge
  locations). Sequence numbers make missed-then-seen reads detectable, but a
  seat that reads once and acts can act on stale state.
- **Counter read-modify-write is not race-proof.** The `head` counter is a
  KV read-modify-write; two writers posting in the same instant can collide
  on a sequence number. Acceptable for a POC and for low-rate seat traffic;
  not safe for concurrent high-rate writers.
- **POC-grade auth.** One shared bearer token for all seats: no per-seat
  identity, no revocation granularity, no rotation story.
- **Transport depends on the account's workers.dev subdomain**
  (`bigenergyco.workers.dev`) and on Cloudflare's edge signature rules — a
  client that presents a banned user-agent signature is rejected at the edge
  (error 1010) before reaching the Worker, as this run demonstrated.
- **Scope of the proof.** KV is the store for this transport; GitHub remains
  the record of authority. This POC proves a secondary, independent-failure-
  domain transport (plain HTTPS to Cloudflare) can carry append-only seat
  messages with read-back — nothing more. It has not been load-tested, and no
  production dispatch traffic has been moved to it.
