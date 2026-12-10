## Current operator blocker — 2026-10-13

Prompt: `search for the weather near 96778 and see if there's any upcoming significant events in the forecast?`

Observed: classified conversation; web search returned zero results; AST MicroBrief (~697 tokens); terminal error `could not verify key limit: HTTP child returned an invalid response: C:\Python314\python.exe: can't open file 'C:\Users\SCM\AppData\Local\Temp\pr213-rebase\harness\_http_worker.py': [Errno 2] No such file or directory`. Reported spend $0.0000. No verified forecast delivered.

Priority: P0 operator blocker. Related #198/#213 (HTTP child lifecycle), #199 (provider errors), #207 (simple-request lifecycle). This is a distinct incident, not evidence that all those issues share one root cause.

## Required acceptance
- Establish running process, imported package, commit, worker path, and installed-wheel provenance; startup must not depend on a disposable worktree. Missing worker returns actionable error before billable dispatch.
- Regression covers removed/moved checkout, installed package worker launch, child failure/cancellation and Windows paths. Validate #213 actual reviewed head.
- Replay the exact prompt through GUI and shared CLI/MCP lifecycle. Retrieve current authoritative forecast/alerts with location, retrieval timestamp, source links and explicit missing-data state. Zero search hits must not imply no significant weather.
- Simple request uses bounded retrieval and smallest capable synthesis only where needed; no repository AST packing or generic planning unless relevant. Enforce wall/call/token/cost budgets and no retry storm.
- Record end-to-end latency, model/provider, price snapshot age, tokens, actual billed/estimated cost distinction, fallback/refusal, terminal result and independent verification. Never claim success from UI rendering or phase heuristic alone.
- Focused regression, required local gates, independent review and green merge-result CI before closure.

Implementation follows the reviewed plan in `docs/jev-roadmap.md`; #177 tracks sequencing. Initial evidence only: the temporary tree currently lacks the worker, while the cancellation worktree contains it. Root cause is not yet fully proven.
