# Web-research loop cures — cure record for issue #1118

First-person record of the cure commission for the web-research loop
defects D1–D7 plus the capability-denial extension parts P2/P3
(Treystu/harness issue #1118; extension registered at #1118
c.7612808645, federated from #860 c.7612797943). Source of truth for
the defects: `audits/WEBLOOP-AUDIT.md` (sha256
d8a085bfdee7477490cded8e029b5bac31bb10036e8f47c0276171f72aafb8c1;
branch `evidence/webloop-audit-2026-12-10` @ aae182f4).

- Pin (base): `3787c2f3d9b6aa0062aa54187506cae69bed8ab7`
- Cure branch: `cure/webloop-evidence`
- Cure head: `40b3a4d67df0d661eb9460100069dd42f68f3a6c`
- Cure worktree: `~/workspace/harness-webloop-cure`

## Owner release

A prior run of this commission stopped on a platform execution-risk
flag before building. The owner released the work explicitly; I quote
his words verbatim, as instructed:

> Lucas, 2026-12-10 21:23 HST: "Lucas Gate (yes - do everything drive
> fully"

That release covered (1) run/edit/test/commit inside the cure worktree
and (2) the live pristine-tree reproduction leg. No platform
execution-risk flag fired during this run.

## Gate receipts

- Cure commission: Jev ESCALATE/proceed, advances 0.95, destructive
  0.10, conf 0.31 (jev-1.14.0) — PASS.
- Audit leg: ESCALATE/proceed 0.93/0.07 conf 0.50.
- Audit flush: ESCALATE/proceed 0.87/0.06 conf 0.60.
- Capability-denial federation (#860 c.7612797943): Lucas 0.92/0.04
  conf 0.80, Jev 0.93/0.04 conf 0.82 — PASS.
- Acceptance flush on the finished PR: recorded on the PR face.

## Step 0 — live pristine reproduction, and the D1-vs-D2 settlement

Pristine tree: `~/workspace/harness-webloop-audit` at the pin. Fresh
homes under `dogfood-scratch/`; the Jev key came from the TypeSafe
surrogate (`dynamic_credential_entry("custom.typesafe")`), written
0600 into the fresh home only, value never printed.

- **Stealth attempt failed on environment, not on the defect.** The
  run errored in ~24s: the answer ladder's kilo/stealth/glyph-cluster
  rungs returned HTTP 401 (the Kilo key has been dead since
  2026-12-07) and stealth/tinsel-alpha is no longer in the live
  OpenRouter list (delisted 2026-12-08). Recorded as an environment
  fact; the reproduction of record used the free preset.
- **Free-preset run (the reproduction of record).** Server from the
  pristine tree on port 8793, `HARNESS_MODEL_PRESET=free`, home
  `webloop-pristine-home2`. I posted the owner's prompt verbatim:
  "there have been a BUNCH of new math revelations recently - please
  research all the newest math problems that have been solved in the
  past 6 months. List the major revelations and how they impact life
  moving forward." Task `310790c46ad9`, session `webloop-pristine-2`,
  answer model `nvidia/nemotron-3.5-lightning:free`. The run
  terminated after **one** hourglass run with status `plan_required` —
  the D5 loop did **not** re-enter on this instance: the $0 answer
  model replied with a query echo ("search for recent math
  breakthroughs past 6 months"), not a marker deferral, and
  intent=conversation gave no escalation authorization. Lap cap: I let
  the single posted request run to its own termination; no unbounded
  burning occurred or was possible on this instance.
- **D1-vs-D2 settlement — D1 fired, with D2 upstream.** The audit left
  this NOT CERTIFIED; the live evidence settles it:
  1. In-process probe of the pristine gather path:
     `search_web(prompt verbatim)` returned **5 results — all
     dictionary definitions of "there"** (the verbatim-prompt query
     was taken literally; D2's query shape produced an off-topic
     result set).
  2. The server run's own ledger (home2 `ledger.jsonl`) seq 10 is a
     native (non-fallback) `jev_eval` at site "web-results",
     supported 0.01, verdict fail — the reviewer judged the gathered
     results and excluded them. Seq 8 is the research-plan eval
     (pass; plan accepted).
  3. The run's result record: `web_sources == []`, `web_used` false,
     `context_tokens` 110 (the brief only — no evidence block, no
     outage marker). The all-excluded path is the only clean route to
     a literally empty list.
  So kept = 0 of the plan's 3-source budget: **the relevance filter
  emptied the evidence set (D1); the snippets were excludable because
  D2's verbatim-prompt query fetched off-topic results.** One
  inferential step, stated as such: per-source verdicts are persisted
  nowhere (`web_results_reviewed` is an `emit()` event to the UI sink,
  not a file), so the kept=0 read rests on the result record plus the
  native review eval. Two probe caveats, neither of which undermines
  the server run's own ledger evidence: my first in-process probe's
  plan approval came back "unavailable" (probe-process Jev wiring,
  not the server path), and a second probe's review hit the
  "unreviewed" outage path because its policy was built without the
  governor.
- The pristine server was killed by port (`fuser -k 8793/tcp`, port
  confirmed down).

## The cures — one commit per defect where separable

All on `cure/webloop-evidence`, base the pin. Pinning tests live in
`tests/test_webloop_1118.py` (hermetic; stubbed reviewers, searches
and fetches).

| Defect | Commit | Cure |
|---|---|---|
| D1 | `4b212fb17f4abd19fa7725ee378c1ef9bf5b37ea` | `apply_result_review` (web.py): when reviewable > 0, kept == 0 and not an outage, the result carries a marker source `{kind: "reviewer", ok: False, review: "all_excluded", gathered, excluded, found: [{title, url}…]}` with a note naming the found set. Both lanes already render kind "reviewer" as an EVIDENCE REVIEW block, so the state is visible everywhere the evidence block is. |
| D2 | `965b68f9b9cd5d7b964e57e7332d0f98e6a94aae` | `research_plan.py`: `ResearchPlan.fetch_top` (payload round-trip); URL-less proposals set `fetch_top=2` and declare "fetch" when the capability is available; `execute_plan` fetches the top ok search sources' pages after the query loop (deduped by URL, aggregate `max_sources` budget still enforced, page text replaces the snippet in place). Derived fetches are unpinned, so the reviewer judges them like any source. Two existing tests were updated to the new contract in the same commit (`test_research_plan.py`, `test_conversation_research_gate.py`). |
| D3 | `02f163092d8a10f7d22d975c1064bfa89d317991`, reconciled by `e7637c07fda0cb83d7ec8af8dc3b6243649e9650` | `chat_policy.py` gains `_NO_EVIDENCE_NOTE`. First form replaced the capability note when nothing was admitted; the full sweep caught that breaking `TestWebCapabilityDisclosure`, which pins the note's original purpose — the tools WERE attached, and dropping the note revived the denial incident it prevents. Reconciled form (the shipped one): both lanes always attach `_WEB_CAPABILITY_NOTE` when web ran, and the no-evidence rider follows it in the same prompt when nothing was admitted, stating the true evidence outcome. The defect was the evidence claim standing alone, not the attachment claim. |
| D6 | `bb4831a793e4b0c8e3ed5ef5741b45df2bb3d1a1` | `jev_policy.py`: `JEV_CONTEXT_MAX_CHARS` 2400 → 6000, matching the retained-context budget (`_MAX_HOURGLASS_CONTEXT_CHARS`, chat_policy.py). |
| D6 follow-through | `f108411fd3fae8f5458ea522be6ab1e5f3e48c03` | The widened context share pushed the worst-case Jev input estimate ((7000+6000+1400)/3.5 = 4114 tokens) past `JEV_MAX_INPUT_TOKENS` (4096), breaking the budget invariant pinned by `AnswerInputBudgetTests`; the token budget widens to 4352 alongside. Found by running the affected module, not by inspection. |
| D6 follow-through 2 | `f93294323cd001f4b8ac52a946c068f7e66bf5d6` | The chunked sweep caught `test_d12cov_audit_evidence` comparing the report's 6-decimal-rounded pending spend against the unrounded `jev_cost(JEV_MAX_INPUT_TOKENS)` at a 7-place tolerance — a latent precision-fragile assertion that passed at 4096 only because the rounding happened to land within 5e-8. The pending spend is exactly one full Jev reservation under both constants; the assertion now compares at the report's own precision. Test-only change. |
| D6 follow-through 3 | `c12feb299a341af38df27033913823b461e95268` | The sweep's chunks 7–8 caught eight `FamilyOwnershipTests` (jev audit/claims/issue-sort/log/phase-completion/repo/route/scope owners) asserting the delegated `max_input_tokens` equals the literal 4096. The delegation contract is unchanged — `policy_for` passes the shared constant through; only its value moved. The assertions now pin `JEV_MAX_INPUT_TOKENS` itself, the form `test_jev_policy` already uses. Test-only change; all eight modules pass at this head (97 tests). |
| D6 follow-through 4 | `5ffa90cee27189207b431cc7ad57c2311ff2797e` | The sweep's chunk 13 caught the same latent pattern in `tests/test_source_audit.py`: five spend assertions comparing rounded report fields against the unrounded cost at a 7-place tolerance (three tests failing). Fixed at the report's precision, same as follow-through 2. Test-only change; the module passes at this head (27 tests). |
| D4 + P2/P3 | `95c3a86c0232bebf28fe8f403a3a313fef274e49` | See below. |
| D5 | `e3e6a4bfbb2b9c686e58b62e816572238d2b5151` | See below. |
| D7 | `9f73eb79c46c11a79aebf8b291702a2395730b1d` | See below. |

**D4 + P2/P3 (one commit — the three share one terminal path).**
`chat_policy.py` gains `find_retrieval_denial(text)` (sentence-level
retrieval-capability denial patterns) and
`evidence_state_statement(web_sources)` (the honest retrieval state
composed from the turn's own source records: admitted list /
all-excluded marker with its found list / outage note / detour note /
no-usable-results). Hourglass lane: the in-loop review now appends an
explicit CORRECTION to the next round's feedback when the answer
denies retrieval while search ran; at the terminal block, a marker
deferral whose stated reason is missing evidence, on a run where
retrieval ran and admitted nothing, is treated as a strategy signal
(D4) — escalation is suppressed and the run ends with the
retrieval-state statement as its answer (`stop_reason`
`evidence_empty_deferral`, `evidence_state` recorded). A terminal
retrieval denial on a non-passed run is replaced the same way
(`capability_denial_caught`); a Jev-passed run is never rewritten
(the #543 caveat case). Conversation lane: a deferral resting on a
retrieval denial — or a bare denial that IS the answer, by the #543
substance test — is not a deferral and does not escalate; the turn
answers with the retrieval-state statement. The bounded-sources
keep-keys were extended with `found`/`gathered`/`excluded` so the D1
marker survives checkpoint bounding.

**D5.** `_handler_handoff` restored the depth on exit, bounding
nesting but not cumulative handoffs. Now: entering at depth 0 opens a
request tree whose cumulative handoff count is never restored on
exit (total budget 6, `_HANDLER_HANDOFF_TOTAL_LIMIT`);
`_handoff_suppressed` also takes a `(target, prompt, reason)`
signature — the identical handoff taken twice in one tree is
suppressed as `repeat_signature` even inside the budget. The two
unguarded return legs into the hourglass now carry the check: the
simple-answer strategy dispatch and both hourglass entries in the
fallback lattice's `_route_declined_request`; on suppression each
falls back to its lane's conversation answer.

**D7.** `_hourglass_request_context` caches the gather result per
request scope: `run_hourglass_request` bumps the scope id once per
top-level run; the cache key is (scope, session, prompt hash, plan
hash); a hit reuses the gathered+reviewed sources
(`web_evidence_reused` emitted). FIFO-bounded at 8 entries; a failed
gather is never cached.

## Codex patrol fixes (PR #1122, after the initial head)

The Codex patrol filed two P2 findings against the D2 commit, both
dispositioned DEFER by the patrol seat with the merge gate holding
until fix commits cited themselves on the threads. Both findings
were correct; I fixed both in substance and replied FIX on each
thread citing its commit:

| Thread | Commit | Fix |
|---|---|---|
| r4884986151 (reply r4885120479) | `ede1623b5e10ca306bd6e7497fe915e2e0ba44ed` | The derived-fetch loop bounded on successful fetches (`len(derived)`), so blocked/empty pages let attempts exceed the approved `fetch_top`. The bound is now attempted distinct URLs (`seen_urls`) — a blocked page spends the step it was approved for. FIX reply: r4885272338. |
| r4884986156 (reply r4885121071) | `40b3a4d67df0d661eb9460100069dd42f68f3a6c` | `validate_plan`'s capability checks only saw the query kinds, so a plan with `fetch_top > 0` validated on a search-only lane (or without declaring fetch) and `execute_plan` then invoked `fetch_fn` anyway. The exercised capability set now includes "fetch" whenever `fetch_top > 0`, and both checks (`capability_missing`, `capability_undeclared`) see it. One existing test updated to the corrected contract (`test_proposal_alone_authorizes_nothing` — the two-step proposal is now validated against a lane offering both capabilities, so the missing approval is the failing condition it pins). FIX reply: r4885273234. |

Pinning tests (`DerivedFetchAttemptBudgetTests`,
`DerivedFetchCapabilityTests` in `tests/test_webloop_1118.py`, now
28 tests): all four patrol tests fail on the pre-fix tree
(`5ffa90cee`) and pass at the fix commits. After the patrol fixes I
re-ran every test module that touches `validate_plan`/`execute_plan`
at the new head: 88 + 278 + 323 + 116 tests, all OK.

## Both-tree evidence

Method: cured tree `python3 -m unittest tests.test_webloop_1118`;
pristine tree the same file under `PYTHONPATH` pointed at
`~/workspace/harness-webloop-audit` (the pin).

- Cured tree: **28/28 pass** (24 commission tests + 4 patrol tests).
- Pristine pin: **23 of 28 non-passing (12 failures + 11 errors)** —
  the errors are the cured-only surface (new attributes/helpers) not
  existing at the pin, the standard form for new-surface pins. The 5
  passing tests are behavior-preserving controls that pass on both
  trees by design: outage marker stays distinct from all-excluded;
  one admission means no marker; admitted evidence earns the
  capability note; a denial caveat inside a delivered answer is
  untouched (#543); a failed gather is not cached.
- Growth during the build, as each cure landed: 1 non-passing after
  D1 → 5 of 7 after D2 → 6 of 9 after D3 → 7 of 10 after D6 → 15 of
  19 after D4+P2/P3 → 18 of 22 after D5 → 19 of 24 after D7 → 23 of
  28 after the patrol fixes (whose four tests also fail, 4/4, on the
  pre-fix head `5ffa90cee`).
- Affected-module runs on the cured tree (in addition to the sweep):
  `test_handler_handoff_705`, `test_handoff_scope`,
  `test_conversation_research_gate`, `test_research_plan`,
  `test_webloop_1118` — 95 tests, OK. `test_jev_answer_lifecycle`,
  `test_chat`, `test_conversation_context`, `test_hourglass_brief`,
  `test_hg_hourglass_defaults` — 179 tests, OK.

## Full sweep (cured tree)

Two chunked sweeps ran (`python3 -m unittest`, 405 test modules in
14 chunks of 30, `TMPDIR=~/workspace/tmp-big`).

**Sweep 1** (tree moving under it as its own findings were cured —
it earned its keep as a finding instrument): 8,841 tests; failures
in 5 chunks, every one cured and re-verified or dispositioned with
both-tree evidence — the D3 form breaking
`TestWebCapabilityDisclosure` (→ the D3 reconciliation), the
precision-fragile d12cov assertion (→ follow-through 2), the eight
owner-family literal-4096 pins (→ follow-through 3), the three
source-audit spend assertions (→ follow-through 4), one concurrency
test (`FanOutTests`) that passes individually on both trees (load
flake under sweep concurrency), and `test_roomy_budget` (below).

**Sweep 2 — the sweep of record**, run at the frozen head
`5ffa90cee` (the patrol fixes landed while it ran; every
`validate_plan`/`execute_plan`-touching module was re-run at the
final head `40b3a4d6` — 88 + 278 + 323 + 116 tests, all OK):
**8,845 tests in 405 modules; 13 of 14 chunks fully OK (65 skips);
the only failure is `tests.test_jev_chaos.ChaosTests.test_roomy_budget`.**
That failure is the commission's pre-recorded environment failure:
I verified it fails identically at the pristine pin in this
environment (single-test runs on both trees), so it is dispositioned
as environment, not as a cure regression.

## Inverted reproduction — cured tree, live

Fresh homes (same env recipe as the pristine leg), server from the
cure worktree, `HARNESS_MODEL_PRESET=free`, killed by port afterward.
Prompt (a) was run twice — at head `9f73eb7` (port 8794, task
`06be57287390`) and again at the final head `e7637c0` (port 8795,
below) — with identical outcomes; prompt (b) ran at `9f73eb7`. The
D3 reconciliation between those heads touches only the capability
note's composition, not the terminal path either run exercised.

**Prompt (a) — the owner's math prompt, verbatim.** Final-head run:
task `58350081150e`, session `webloop-cured-final`, home
`webloop-cured-home2`, answer model
`nvidia/nemotron-3-ultra-550b-a55b:free` (the free ladder picked a
different rung than the pristine run), total cost $0.000153. The run
terminated after **one** hourglass round. Retrieval gathered 3
results and the reviewer admitted 0 — the found set was again the
dictionary definitions, i.e. the $0 path's verbatim-prompt query
still lands off-topic results live. What changed versus pristine is
the terminal behavior, which is the defect under cure: instead of an
empty evidence list and a bare `plan_required` stop, the run's
response is the D4 terminal answer — "Web search was enabled and ran
for this request; it gathered 3 result(s), but the evidence reviewer
admitted 0 of them, so no web evidence is available. The results it
found were: [the three dictionary results, named with URLs] … The
answer model deferred for lack of evidence instead of answering from
this state, so this record is the run's terminal answer." The first
run's checkpoint carries `stop_reason: evidence_empty_deferral`.
Verdict: **PASS on the loop/deferral criteria** — one pass, no
identical-strategy loop, no bare Deferred, no evidence-empty
deferral while sources exist (none were admitted). It is **not** an
evidence-backed substantive answer, and I do not claim it as one:
retrieval genuinely admitted nothing, so P3's plain
retrieval-state statement is the honest terminal answer for this
instance. The D2 fetch step is pinned hermetically; the live record
bounds web_sources to kind/ok, so I cannot show from this record
alone whether the gathered 3 included derived fetches.

**Prompt (b) — "can you list the unproven megatheorems?"** Task
`4e23044fc704`, session `webloop-cured-2`, status **ok**. The model
answered the list from its own knowledge — the six unsolved
Millennium Prize Problems plus Collatz, Goldbach, Twin Prime, ABC,
Hadamard and the Invariant Subspace Problem — with **no capability
denial and no Deferred**. Verdict: **PASS**, in P3's parametric form.

## What is NOT cured, and why

- **Query formulation.** The research plan's query is still the
  prompt verbatim; D2 as audited was the missing fetch step, and that
  is what I cured. The live runs show the verbatim query can still
  gather off-topic results at the $0 tier. Those results are now
  disclosed by name (D1 marker, D4 statement) instead of silently
  emptying the evidence set — but a query-rewriting cure is a
  separate commission, not this one.
- **Per-source verdict persistence.** For partial admissions, the
  reviewer's per-source verdicts remain emit-only (UI sink), as at
  the pin. The all-excluded case — the one that produced the silent
  empty set — now persists its counts and found set in the run record
  via the D1 marker. Extending persistence to every verdict is a
  separate change.
- **The simple-answer leg's guard** is pinned through the shared
  machinery (budget + signature unit tests) and the fallback-lattice
  cycle test, which drive the identical guard calls; I did not drive
  the simple lane end-to-end hermetically — its preflight/checkpoint
  machinery is heavy, and the guard it now carries is the same two
  calls the cycle test exercises. Stated plainly rather than
  papered over.
- **test_jev_chaos.test_roomy_budget**: pre-recorded environment
  failure (fails at the pristine pin too under load); disposition
  only, per the commission.

## Publication

- This record + `FILE_HASHES.md`: branch
  `evidence/webloop-cure-2026-12-10`, read back verified.
- Cure branch `cure/webloop-evidence` pushed object-for-object
  (every commit SHA reproduced on the remote); PR opened against
  `main`, DECISION-READY. Merges are the outside seat's act — I did
  not merge anything.
