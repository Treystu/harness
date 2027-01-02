# Simple-question latency: baseline and cure

Base branch: `cure/merge-cas-event-memory` at
`1714b040d2dad85be65cd38ac01f0d63c40d62d7` (cloud Linux VM, Python 3.12.3).

## How this was measured

`scripts/latency_replay.py` drives the real `harness.server.run_chat_task`
path against a loopback HTTP server standing in for OpenRouter, the key
endpoint, and Jev. It records four phases per question:

* **request read** — task entry until the first provider HTTP call;
* **model call** — first provider call until the last provider call
  (broken down into key verification, Jev HTTP, answer HTTP, provider retry
  waits, and orchestration gaps);
* **tool calls** — measured tool spans (zero for these questions);
* **reply write** — last provider call until `run_chat_task` returns.

No provider-inference delay is injected; the replay measures Harness's own
work. There are two provider profiles:

* **Slow profile (main)** — the first configured model rung
  (`google/gemma-4-31b-it:free`) returns HTTP 429; the next rung
  (`deepseek/deepseek-v4.1-flash`) answers 200. This is the free-tier
  rate-limit path the simple lane can hit.
* **Healthy profile** — HTTP 200 on every provider call.

Commands:

```
PYTHONPATH=. python3 scripts/latency_replay.py --json
PYTHONPATH=. python3 scripts/latency_replay.py --healthy --json
```

## Before the cure

### Slow profile (first rung HTTP 429)

| # | Question | Wall (s) | Request read (s) | Model call (s) | Tool calls (s) | Reply write (s) | Retry wait (s) | Result |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 1 | How far is sydney from cairo? | **7.697** | 0.006 | 7.673 | 0.0 | 0.018 | **5.250** | ok, `deepseek/deepseek-v4.1-flash` |
| 2 | What is 17 * 23? | **1.050** | 0.003 | 1.040 | 0.0 | 0.006 | 0.000 | ok, `deepseek/deepseek-v4.1-flash` |
| 3 | Why is the sky blue? | **1.404** | 0.003 | 1.392 | 0.0 | 0.010 | 0.000 | ok, `deepseek/deepseek-v4.1-flash` |
| C | Compare the philosophies of Plato and Aristotle in detail. | **0.915** | 0.031 | 0.878 | 0.0 | 0.006 | 0.000 | ok, `deepseek/deepseek-v4.1-flash` |

Trace for question 1 (model-call breakdown): key check 0.261 s; Jev HTTP
0.630 s; answer HTTP 1.520 s across **five** attempts —
`chat 429` (0.346 s, 0.278 s, 0.214 s, 0.366 s) then `chat 200` (0.316 s);
orchestration 0.011 s. Retry waits: **0.75 s + 1.5 s + 3.0 s = 5.25 s**.
Provider calls: key 200, Jev 200, chat 429 ×4, chat 200, Jev 200.

Questions 2 and 3 did not hit 429 because the availability ledger remembered
the first rung's refusal; each still made 4 serial provider calls through new
worker children (~0.2–0.4 s each).

### Healthy profile (all HTTP 200)

| # | Question | Wall (s) | Request read (s) | Model call (s) | Tool calls (s) | Reply write (s) | Result |
|---|---|---:|---:|---:|---:|---:|---|
| 1 | How far is sydney from cairo? | **1.169** | 0.007 | 1.153 | 0.0 | 0.009 | ok, first rung |
| 2 | What is 17 * 23? | **1.012** | 0.003 | 1.002 | 0.0 | 0.007 | ok, first rung |
| 3 | Why is the sky blue? | **0.868** | 0.003 | 0.860 | 0.0 | 0.006 | ok, first rung |
| C | Compare the philosophies of Plato and Aristotle in detail. | **0.628** | 0.020 | 0.602 | 0.0 | 0.006 | ok, first rung |

Each simple question made 4 serial HTTP calls, each 0.20–0.39 s.

## Root cause (from the trace)

1. **A fresh Python worker cold start for every provider HTTP request.**
   With cancellation bound (every server run), `HttpTransport` called
   `cancellable_request`, which spawned a new `python -I _http_worker.py` child
   for each call. A simple question makes 4 serial calls (key verify, Jev
   strategy, answer, Jev review). The healthy trace shows each call costing
   0.20–0.39 s on Linux; the process spawn is repeated per call and per
   question, and is slower on Windows.
2. **Transport retry sleeps on the simple lane.** The answer call used
   `HttpTransport.post` with `MAX_RETRIES = 3` and default backoff
   `0.75 + 1.5 + 3.0 = 5.25 s`. One HTTP 429 on the free first rung made
   `"How far is sydney from cairo?"` spend 7.697 s — 5.25 s sleeping in
   retries plus 2.447 s in HTTP/orchestration — before it rotated to the next
   rung and answered. The trace shows exactly this (`retries=[0.75, 1.5, 3.0]`).
3. **Simple-lane Jev policy used the default retry/timeout profile**
   (`request_timeout=120.0`, `single_attempt=False`) instead of the bounded
   one-attempt profile used by the simple-action lane, and the simple lane's
   default budget was 60 s, not 15 s.

## What changed

* `harness/_http.py`, `harness/_http_worker.py`: `HttpTransport` owns a pool
  of warm, killable worker children. The worker keeps the same command
  (`python -I _http_worker.py`) and cwd; persistent mode is selected by
  environment, and the child reads newline-delimited requests. Cancel still
  kills and reaps the child (usage unknown), and a later call starts a fresh
  worker. Pooled workers are reused across calls and across UI questions.
* `harness/server.py`: each chat question owns a fresh transport and its
  worker pool, and closes it in `finally`, so no worker child survives a
  finished or cancelled question. Calls within one question still reuse the
  same warm worker.
* `harness/session.py`, `simple_answer_lifecycle.py`,
  `conversation_lifecycle.py`, `hourglass_lifecycle.py`: `governor_for` takes
  the run's transport, so key verification and model calls use the same warm
  worker instead of opening another cold child.
* `harness/simple_answer_lifecycle.py`: simple-answer default wall budget is
  **15.0 s**; the lane binds its Stop+deadline check to the transport; Jev
  policy uses `request_timeout=3.0, single_attempt=True`; and a
  `provider_fail_fast_context()` makes transient 429/5xx return to the lane
  immediately so the model ladder rotates without retry sleeps.
* No sleeps were added, no polling subprocesses were added, and no new window
  is opened (the tray status icon remains the only Harness window).

## After the cure

### Slow profile (first rung HTTP 429)

| # | Question | Before (s) | After (s) | After: read | model | tools | reply | Retry wait | Result |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | How far is sydney from cairo? | 7.697 | **0.632** | 0.008 | 0.613 | 0.0 | 0.011 | 0.000 | ok, rotated to second rung |
| 2 | What is 17 * 23? | 1.050 | **0.718** | 0.009 | 0.685 | 0.0 | 0.024 | 0.000 | ok |
| 3 | Why is the sky blue? | 1.404 | **0.838** | 0.021 | 0.790 | 0.0 | 0.027 | 0.000 | ok |
| C | Compare the philosophies of Plato and Aristotle in detail. | 0.915 | **0.655** | 0.010 | 0.606 | 0.0 | 0.039 | 0.000 | ok |

Each question now starts one worker child, reuses it for all four calls,
and reaps it before the question returns. The first call therefore pays one
cold start for key verification (0.435–0.571 s under the current Linux VM
load), then warm calls: Jev ~0.06 s, chat 429 ~0.01 s, chat 200 ~0.06 s, Jev
~0.06 s — no retry waits.

### Healthy profile (all HTTP 200)

| # | Question | Before (s) | After (s) | After: read | model | tools | reply | Result |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 1 | How far is sydney from cairo? | 1.169 | **0.818** | 0.006 | 0.584 | 0.0 | 0.228 | ok |
| 2 | What is 17 * 23? | 1.012 | **0.656** | 0.004 | 0.642 | 0.0 | 0.011 | ok |
| 3 | Why is the sky blue? | 0.868 | **0.851** | 0.005 | 0.833 | 0.0 | 0.012 | ok |
| C | Compare the philosophies of Plato and Aristotle in detail. | 0.628 | **0.443** | 0.004 | 0.432 | 0.0 | 0.007 | ok |

Each question pays one worker cold start inside its own process and reaps the
child before returning; no child is shared between questions.

## Complex question phases

The complex replay question (`Compare the philosophies of Plato and Aristotle
in detail.`) runs in the hourglass lane and emits its phases before it
finishes:

`chat_turn_start` → `intent_classified` → `hourglass_request` →
`lifecycle_progress` (route) → `spend_check` → `model_request_start` /
`model_request_end` (Jev route) → `request_route_selected` →
`context_condensed` → `chat_context` → `model_request_start` /
`model_request_end` (answer) → `model_request_start` / `model_request_end`
(Jev review) → `answer_judged` → `lifecycle_progress` (terminal) →
`hourglass_complete`.

The existing UI event handler (`harness/ui/app.js`) already renders
`hourglass_request`, `model_request_start`/`model_request_end`,
`request_route_selected`, and `answer_judged` while the run is in progress.
Complex questions are not held to the 5-second simple limit.

## Regression guard

`tests/test_simple_question_latency.py` runs the replay slow profile and fails
if any simple question's wall time is over 5 seconds. It also asserts that the
first 429 rotates without a retry wait, and that the complex question emits
its phase events before `hourglass_complete`.

## Named refusal: Jev 402

**Jev 402 is a named refusal.** At the transport seam,
`provider_errors.raise_for_provider_spend_limit` raises
`ProviderSpendLimitError` for HTTP 402 before any retry handling; it is a
refusal, not a latency wait, and is never retried. The replay's Jev endpoint
returned HTTP 200 for every call, so no Jev 402 occurred in these runs.

## Limits and owner check

* This VM has no live OpenRouter/Jev keys and no Windows/PowerShell, so these
  numbers are loopback replay timings on Linux, not a live desktop session.
  Real provider inference latency is on top of the numbers above (the old
  5.25 s retry wait is gone from the simple path).
* Owner check: after pulling the branch, ask
  `"How far is sydney from cairo?"` in the desktop Harness session and confirm
  it answers under 5 seconds (and never over 15 seconds), and ask one complex
  question to confirm its phase stepper is visible while it runs.
* Worker-child lifecycle guard: `tests/test_worker_child_reaping.py` fails if a
  finished or cancelled question leaves any worker child it started alive.
* Heartbeat guard: `tests/test_server_1199.py` repeated 10 times passes 10/10;
  the heartbeat loop now writes a final truthful marker on close and clears
  its live flag on every exit path.
