# SCR-1 native scripting capability — implementation plan

## Goal
Any Harness lane can author and run a Python script to accomplish the current
request (scrape a page, drive Playwright, parse a file, compute a result)
instead of being limited to a fixed tool set, and Jev scores the script against
the request for alignment and completeness before its output is treated as
evidence.

## Scope
In: one governed script-runner capability with CLI, MCP and chat faces, a
consent model, a Jev alignment score, and a receipt.
Out: an interactive shell; running third-party or downloaded code; execution
without consent; any read or write outside the selected workspace; a general
network proxy.

## Design
1. One owner `harness/script.py`, stdlib only.
   - `resolve_script_policy(settings)` -> `ScriptPolicy{enabled, timeout_s,
     max_output_bytes, allow_network}`; disabled by default
     (`HARNESS_SCRIPT_ENABLED=1` opts in), timeout 30s default / 120s cap,
     64 KiB output cap, network off.
   - `score_script_alignment(policy, goal, source)` -> Jev probabilities for
     `script_aligned` and `script_sufficient`, plus a verdict; recorded and
     emitted, never used as the safety boundary.
   - `run_script(source, *, root, goal, consent_sha, timeout_s, policy,
     cancel_check)`:
     * refuses unless the policy is enabled, the root is an explicit
       workspace, `consent_sha == sha256(source)`, the source compiles, and
       the size is under the cap;
     * writes `script_<sha8>.py` under `<root>/.harness/scripts/<run_id>/`
       (0700) and executes `[sys.executable, "-I", path]` through
       `osal.run_tree` (process-tree kill) with cwd=root and a scrubbed
       environment (PATH/HOME/TMPDIR/locale only — never provider keys),
       stdin null, output capped;
     * returns `ScriptResult{exit_code, stdout, stderr, truncated,
       duration_s, script_path, script_sha256, killed, alignment}`.
2. Faces, one envelope: CLI `harness script --goal G (--file F | --stdin)
   --root R --allow [--timeout S] [--allow-network]`, MCP `script_run` on the
   mutation lane behind `allow_write`, and a chat approval card. A parity test
   asserts CLI and MCP return the same keys and refusal codes.
3. Chat lane: the model proposes a script; the GUI shows the source, the Jev
   alignment score, the root and the timeout; approval runs it once (one script
   per turn), output returns as `kind=script` evidence with provenance and is
   marked untrusted (never re-read as instructions). Cancellation kills the
   process tree.
4. Observability and ledger: typed events `script_proposed`,
   `script_scored`, `script_start`, `script_end`; one ledger row per run with
   goal hash, script sha, exit code, duration, cap and alignment.
5. Failure modes: interpreter missing, compile error, timeout kill, non-zero
   exit, output overflow (truncated flag), cancellation, unwritable run dir,
   script changed between approval and execution.
6. Phases: P1 module + CLI + tests; P2 MCP + chat card; P3 preset helpers
   (`http_get`, `render_page` over the existing fetch ladder) so a scrape is a
   few lines. Each phase ships behind the default-off flag.

## Tests
Hermetic: refusals (disabled, no root, sha mismatch, escape, size, timeout
above cap), `print("ok")` happy path, exit-code propagation, timeout kill,
output cap/truncated, path-escape and symlink refusal, receipt fields, CLI/MCP
parity, chat approval and refusal, Jev seam mocked. Live: one dogfood receipt
that scrapes a named public page through the render ladder.

## Acceptance / DoD
ruff and compileall clean; full hermetic suite green with zero network
violations; self-audit 95%+ on all four dimensions; D12 changed lines executed
by real tests; CI green on the PR tip; README + docs/security.md document the
flag, the consent model and the scrubbed environment; canon STATUS row carries
the receipt.

## Risks
Arbitrary code execution (default off, per-sha consent, scrubbed env,
workspace cwd, process-tree timeout, no network by default); prompt injection
through script output (marked untrusted); judge miscalibration (advisory only,
recorded — measured 0.30 on a good long audit before the input-budget fix);
platform differences in process-tree kill and paths (osal owns both);
capability sprawl (one owner, one envelope, no per-task modules).
