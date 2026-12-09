# F2 Diagnosis — simple-answer inspect-stage recursion churn (issue #1089)

**Pin:** Treystu/harness main @ `b1aacf53a62d61e820024295a5cde6e329be46cb`
**Finding:** RSI Epoch 1, Bar 2 (record: `RSI-EPOCH-1.md`, sha256 `30ef71fd…`)
**Scope of this document:** root cause only. No fix is written or proposed beyond naming the seams a fix must touch.

## Verdict

**Root cause established, reproduced twice.** The churn is a fully deterministic,
unguarded mutual recursion among four routing functions. It needs no model
behavior at all: in both reproductions and in the epoch ledger, **zero provider
calls and zero Jev calls were ever dispatched** for the affected legs. The
serving model is not a variable in this defect.

## The cycle (the repeating unit, captured from the RecursionError stack)

```
edit_lifecycle.py:213        _handle_edit            ── no workspace / no target files:
                                                        falls back to the simple lane
simple_answer_lifecycle.py:122  run_simple_request   ── declines (see below) and hands
                                                        the request back per #805
fallback_lattice.py:837      _route_declined_request ── no implied workflow; Jev key
                                                        configured → hourglass lane
hourglass_lifecycle.py:786   run_hourglass_request   ── intent classified "edit" again:
                                                        dispatches straight back into
                                                        _handle_edit
```

Captured stack census (in-process reproduction): RecursionError at the
1000-frame interpreter limit; the four cycle frames repeat **246 times**
(`_handle_edit` ×247 including entry). 246 cycles × 4 frames + entry frames =
the full stack. Each cycle also appends exactly **one `offer` ledger event**
(source `agent_edit_request`), because each `_handle_edit` entry calls
`adapter.begin()` with no prior state, and `begin()` mints a fresh
`request_id = uuid.uuid4().hex` (`harness/lifecycle.py:123`).

## Why each leg fires — the trigger class

The defect fires for the class: **{deterministic intent = "edit"} ∧ {no
workspace selected (`root_dir is None`)} ∧ {no target files discoverable from
the prompt or session history}**. The epoch legs ("Write a Python function
fib(n)… Show the code only.", no `root_dir`, no `auto_apply`) are squarely in
this class.

1. **Entry.** The server computes `force_conversation = classify_prompt_intent(prompt) != "edit"`
   (`harness/server.py:597`), so an edit-intent prompt takes the router's
   non-conversation path, whose final branch dispatches to `_handle_edit`
   (`harness/request_router.py:461`).
2. **Edit lane (#544 fallback).** `_handle_edit` begins a new `auto_edit`
   lifecycle — initial stage **`inspect`** (`harness/lifecycle.py:117`), which
   is why epoch checkpoints permanently showed stage "inspect" — records the
   request's `offer`, finds no target files and no workspace, and, per the
   #544 "answer without a workspace" fallback, calls `run_simple_request`
   (`harness/edit_lifecycle.py:213`).
3. **Simple lane decline (deterministic).** `run_simple_request` re-classifies
   the prompt: intent is `"edit"`, and `is_simple_answer_request` hard-requires
   `intent == "conversation"` (`harness/simple_request.py:263`), so the lane
   **cannot** accept this prompt class, ever. Per the #805 contract ("this lane
   may decline, but only the router may conclude it cannot be completed"), it
   returns `_route_declined_request(...)` instead of a terminal result
   (`harness/simple_answer_lifecycle.py:116-129`). The decline routing was
   introduced by commit `c6da3cf` — *"Turn a declined request into the workflow
   it implies (#805)"*.
4. **Decline routing.** `_route_declined_request` finds no implied workflow
   (the prompt names no URL, `implied_operation` returns None), and because a
   Jev key is configured in the fresh home (`_live_jev_available()`), it routes
   to `run_hourglass_request` (`harness/fallback_lattice.py:837`).
5. **Hourglass edit dispatch.** `run_hourglass_request` classifies the same
   prompt with the same deterministic classifier → `"edit"` again → calls
   `_handle_edit` (`harness/hourglass_lifecycle.py:786`). Loop closes.

## Why no existing guard stops it

- **The #705 handoff budget does not cover this cycle.** Commit `e249469`
  (*"fix(lifecycle): bound conversation/plan-lane handoffs (#705) (#708)"*)
  added `_HANDLER_HANDOFF_LIMIT = 3` (`harness/conversation_lifecycle.py:81`)
  and guards exactly two escalation sites with `_handler_handoff()` /
  `_handoff_suppressed()`: the hourglass *answer-path* escalation
  (`harness/hourglass_lifecycle.py:1575`) and the conversation lane's
  auto-escalation (`harness/conversation_lifecycle.py:481`). **Neither leg of
  this cycle passes through a guarded site:** `edit_lifecycle.py:213` calls
  `run_simple_request` unwrapped (the wrapper on the adjacent branch covers
  only the `_handle_conversation` call below it), and
  `hourglass_lifecycle.py:786` calls `_handle_edit` unwrapped.
- **The simple lane's 60 s deadline never binds.** Each nested
  `run_simple_request` starts a *fresh* `max_wall_seconds=60` deadline, the
  decline returns before generation, and no shared deadline is threaded
  through `_route_declined_request`. Per-call bounds cannot terminate a
  recursion whose every level restarts them.
- **Lifecycle state cannot accumulate progress.** Each cycle's `begin()`
  overwrites the session's lifecycle state with a fresh state at stage
  "inspect" under a new request_id, so nothing from prior cycles (rounds,
  refusals, cost) is visible to the next one.

## Termination arithmetic (epoch ↔ reproduction agree)

The recursion ends only at Python's recursion limit: ~246 cycles. Per-cycle
cost is pure local machinery (deterministic classification, lifecycle save,
ledger append under file lock), so wall-clock to failure scales with host
load:

| Run | Load | Time to RecursionError | Cycles |
|---|---|---|---|
| Epoch 1 attempt 3, fib | 9–20 (shared box) | 603.2 s | ~246 (≈2.45 s/cycle) |
| Epoch 1 attempt 3, palindrome | 9–20 | 801.0 s | ~246 (≈3.25 s/cycle) |
| Reproduction (server form, this diagnosis) | light | 31.6 s | **246 offers, counted** |
| Reproduction (in-process, this diagnosis) | light | ~19 s | 246 cycle frames in stack |

Epoch ledger totals cohere: 1,854 `offer` events (1,841 source
`agent_edit_request`, 1,854 distinct task_ids) across attempts 1–3 — completed
recursions (~246 each) plus partial churn from the attempt-2 legs whose server
process died mid-cycle. Attempt 2's "stage inspect, zero provider calls, ~1
offer/s for 10+ minutes" is this cycle observed mid-flight.

## Reproduction record (bounded, per the diagnosis brief)

Fresh home `~/workspace/harness-tinsel-eval/dogfood-scratch/f2-repro-home`
(OpenRouter env mirrored from the epoch home; Jev surrogate obtained via
`dynamic_credential_entry("custom.typesafe")`, written 0600, value never
printed). Serving model (never actually called — no dispatch occurs):
`nvidia/nemotron-3.5-lightning:free`, live-verified $0 in the OpenRouter
catalog (pricing prompt `0`, completion `0`) — the same model as epoch
attempt 3.

- **In-process form** (the server's own dispatch expression,
  `server.py:591-600`: `AutonomousAgent(settings, root_dir=None)`,
  `run_prompt(prompt, auto_apply=False, force_conversation=False)`):
  RecursionError raised in <25 s; 246 offers appended in that window; stack
  census above.
- **Server form** (pin worktree `~/workspace/harness-rsi-epoch1`, port 8796,
  `HARNESS_GUI_INSTANCE_LOCK` pointed at a repro-local path because another
  lane's live instance holds the default GUI lock): one POST `/api/chat` with
  the epoch's fib prompt, session `f2-server-fib`. Offers: +145 at t=15 s,
  **+246 at t=31.6 s**, when the run flipped to `status: error`,
  `error: "RecursionError: maximum recursion depth exceeded"`. Killed by port
  immediately after (240 s bound never approached).
- **Repro ledger census:** 739 offers across the three runs; **zero**
  `model_result`, **zero** `jev_eval`, **zero** `simple_request_result`
  events. The churn dispatches nothing.

## What remains unestablished (stated precisely)

- **Epoch attempt 1's exact exit.** Attempt 1's palindrome/merge legs ended
  `deferred` ("I could not complete the bounded answer call") rather than
  RecursionError. That message is `run_simple_request`'s terminal
  `HarnessError` surface, so attempt 1 exited the decline machinery through a
  different door (plausibly a configuration difference under the
  nemotron-ultra concurrent setup, e.g. Jev availability or a guarded
  fallthrough). The root cause above is established for the attempt-3
  RecursionError legs and the attempt-2 churn — F2's headline behavior. The
  observation that would settle attempt 1: re-run attempt 1's exact env
  (nemotron-ultra, three concurrent legs) against a fresh home and read which
  branch of `_route_declined_request` its ledger/checkpoints record. This does
  not change the fix surface.
- Whether any *other* prompt class enters the same cycle (e.g. an
  `"audit"`-intent prompt reaching an analogous unguarded dispatch) was not
  tested; the audit lane's handlers return terminal results and do not fall
  back to the simple lane, so no second cycle is expected, but that is an
  argument, not an observation.

## Seams a fix must touch (named, not designed)

1. `harness/hourglass_lifecycle.py:786` — the unguarded `intent == "edit"`
   dispatch into `_handle_edit`.
2. `harness/edit_lifecycle.py:213` — the edit lane's unwrapped
   `run_simple_request` fallback (and its #705 sibling branch below it).
3. `harness/fallback_lattice.py` `_route_declined_request` — the decline
   hand-off carries no handoff count, deadline, or seen-route state, so no
   downstream lane can tell the request has already been declined once.

A fix at any one seam breaks the cycle; the diagnosis takes no position on
which seam the cure belongs at — that is the fix work's gated decision.
