Closes #357.

## Why
Every capability needed its own module; a request outside the closed action vocabulary had no path. Prime Agent (`PrimeIntellect-ai/prime-agent`) inverts that: one execution surface plus the model's own code. This lands that surface — governed, consent-bound, and Jev-scored — instead of another per-task tool.

## What
`harness/script.py` — the one owner:
- **Off by default** (`HARNESS_SCRIPT_ENABLED=1`); consent is bound to the source sha256, so an edited script needs a fresh approval.
- Compile-checked before execution (syntax error = typed refusal with a line number).
- Runs `[sys.executable, -I, script]` through `osal.run_tree` (own process group, tree killed on timeout) with `cwd` = the explicit workspace root, a **scrubbed environment** (PATH/HOME/TMP/locale only — no provider keys), 30 s default / 120 s cap, capped stdout/stderr.
- Receipt: `script_path`, `script_sha256`, `exit_code`, `killed`, `truncated`, `duration_s`, policy, alignment.
- Typed refusals: disabled, no consent, no/invalid root, empty, oversized, syntax error, consent mismatch, unwritable run dir, escape.

`harness script` — `--file|--stdin`, `--root`, `--allow-exec`, `--consent-sha`, `--timeout`, `--allow-network`, `--score`, `--out`. Thin face only; all policy stays in the owner.

**Jev scores the code.** `--score` asks Jev whether the script implements `--goal`, reusing the calibrated `answer_sufficiency` pack with the script as the candidate. The score is recorded, surfaced as aligned/revise, and is **never** the sandbox — a Jev outage cannot fail a completed run.

## The judge defect this exposed
`evaluate_answer` clipped the candidate to **1,800 characters** independently of its input budget, so a complete 4,000-char audit was judged as a document that stops mid-sentence (a good site audit scored `answer_sufficient` 0.30 → `needs_iteration`), and a 4.3k plan scored 0.23. The field caps now share one 4,096-token budget (`JEV_ANSWER_MAX_CHARS` 7,000 / context 2,400 / request 1,400). Measured: the same plan **0.61 and 0.23 → 0.81 twice, deterministically**; a live script run **0.96**.

## Verification
- Live: `HARNESS_SCRIPT_ENABLED=1 harness script --file ... --root ... --allow-exec --score` → `status ok`, `stdout "hello from script"`, `alignment.aligned true`, `sufficient 0.96`, model `jev-1.14.0`.
- 21 runner tests + 5 CLI-face tests + 2 judge-budget regression tests; full hermetic suite **4,868 OK**, zero network violations.
- ruff + compileall clean, self-audit **10/10/10/10**, D12 covered by a traced battery, Jev gate **PASS**.

## Scope
P1 (this PR): runner + CLI face + tests + docs + canon row. **P2 tracked on #357:** MCP `script_run`, the GUI approval card, and `kind=script` evidence in the chat lane. Known limit, documented in `docs/security.md`: this is not an OS sandbox — `allow_network` is recorded and exported, not enforced.
