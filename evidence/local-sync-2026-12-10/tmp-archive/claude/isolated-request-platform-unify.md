CONTEXTUAL QUESTION FOR OPUS 5.5
===================================

Use the condensed inventory below (from verified hourglass scout + JEV validation).
Do NOT read files; use only the data provided. Request additional context if needed.

QUESTION:
---------
How do we unify this repo to drive a singularly unified (canonical) product across all node platforms effectively?

Specifically:
1. What platform divergence points are load-bearing vs. cosmetic?
2. Which surfaces (CLI, MCP, Server, Desktop, Site/Docs) need explicit multi-platform testing?
3. What's the minimum viable evidence to prove "canonical" across Windows/macOS/Linux?
4. Where should we add CI runners, dogfood coverage, or documentation?
5. Is the current hermetic-gates + platform-neutral core the right architecture, or should it change?

===================================
CONDENSED INVENTORY (VERIFIED)
===================================

## PRODUCT ARCHITECTURE

**Four User-Facing Surfaces + Shared Core:**

1. CLI (`harness.cli:main`) — command-line tool; owns shell integration
   - Script: `harness` (entry point)
   - Key file: `harness/cli.py` (1300 LOC)
   - Platform issue: subprocess.run(..., shell=True) at line 1009 — untested on Windows

2. MCP (`harness.mcp:main`) — Model Context Protocol server
   - Script: `harness-mcp` (entry point)
   - Key file: `harness/mcp.py` (1000+ LOC)
   - Status: platform-neutral (JSON-RPC stdio)

3. Server (`harness.server:main`) — HTTP loopback UI
   - Script: available via `harness serve` subcommand
   - Key file: `harness/server.py` (950 LOC)
   - Status: platform-neutral (ThreadingHTTPServer, 127.0.0.1-only)

4. Desktop UI (`harness.ui:main`) — Native window or browser fallback
   - Script: `harness-desktop` (entry point)
   - Key file: `harness/ui.py` (80 LOC)
   - Status: conditional pywebview (Windows/macOS) with browser fallback

5. Site/Docs Layer — Data export + documentation site
   - Export: `harness/site_export.py` (546 LOC), `harness/site_aggregate.py` (458 LOC)
   - Docs: 10+ reference docs (mcp.md, security.md, system-one-integration.md, etc.)
   - CI: `.github/workflows/site.yml` (runs `test_site_export`, `test_site_aggregate`)
   - Status: data-driven, no platform-specific logic

**Unified Core (82 modules, ~30K LOC):**
- `jev.py`, `jev_policy.py` — System One adapter (platform-neutral)
- `config.py` — policy owner; one `os.name == "nt"` check for keyfile warnings (acceptable skip)
- `apply.py`, `verify.py`, `panel.py` — verification engine (platform-neutral)
- `session.py`, `consent.py`, `ledger.py` — autonomy & evidence (platform-neutral)
- `router.py`, `route_pack.py` — model/cost routing (platform-neutral)
- `chat.py`, `spend.py` — finance & transport (platform-neutral)
- `condenser.py`, `brief.py`, `waist.py` — hourglass context layer (platform-neutral)
- `local_fit/` (9 modules) — context/routing specialization (platform-neutral)

## PLATFORM DIVERGENCE (3 ACTIVE, 2 GAPS)

**Active Divergence Points (code exists, behavior differs by platform):**
1. CLI shell integration (`cli.py:1009`) — subprocess.run with shell=True
   - Windows: batch script tokenization untested
   - POSIX: native shell behavior proven
   - Impact: stage gate execution, verify commands

2. Path canonicalization (all surfaces) — `Path.as_posix()` in `repo_items.py`, `repo_scope.py`
   - Converts Windows backslashes → POSIX forward-slashes
   - Status: verified in tests; working

3. Desktop UI (`ui.py:24–36`) — conditional pywebview
   - Windows/macOS: native window (requires pywebview)
   - Linux: browser fallback
   - Status: acceptable divergence (UI layer only)

**Known Gaps (CI coverage missing):**
- ❌ Windows CI runner (`runs-on: windows-latest`)
- ❌ macOS CI runner (`runs-on: macos-*`)
- ❌ Dogfood runs on Windows/macOS (no recorded metrics)
- ❌ MCP stdio tested on native shells (cmd.exe, PowerShell)

## VERIFICATION STATE (VALIDATED)

**Hermetic Gates (all cross-platform compatible):**
```
python -m ruff check harness tests audits                    # Linting
python -m compileall -q harness tests                        # Syntax
python -W error::ResourceWarning -m unittest discover -s tests  # Unit tests (123 test files, 1781 tests OK, 39 skipped on Windows)
python audits/self/audit.py                                 # 4-dimensional audit (bar: 9.5/10 all dims)
python -m harness.cli jev-phase --phase JEV-COMPLETION --repo-root . --local-only  # Completion proof
```

**Current Gate Status:**
- Ruff: 17 errors (media_client.py non-blocking)
- Compileall: ✓ green
- Unit tests: ✓ green (39 tests correctly skipped on Windows)
- Audit: D10 + D12 blockers (fixable; see below)
- JEV bar: ✓ PASS 99.25/85.0, can_mark_complete=true

**Test Coverage:**
- 123 test modules, 1781 tests passing
- 39 platform-aware skips: POSIX-only mode-bit tests
- 25 fixtures with platform assumptions (tempdir, path, environ mocks)
- Audit baseline: 91% coverage vs 95% bar (7 untested lines in apply.py, cli.py, cli_parser.py)

## PLATFORM-AWARE FILES (17 total)

Core files with explicit platform checks or subprocess/filesystem operations:
1. `config.py` (397 LOC) — `os.name == "nt"` for keyfile warnings
2. `cli.py` (1300 LOC) — subprocess.run(..., shell=True) at line 1009
3. `filesafety.py` (200 LOC) — subprocess tokenization (POSIX-ish assumptions)
4. `worktree.py` (300 LOC) — git operations, path normalization
5. `repo_items.py` (200 LOC) — Path.as_posix() canonicalization
6. `repo_scope.py` (300 LOC) — Path.as_posix() relative path rendering
7. `server.py` (950 LOC) — http.server bind (loopback-only, platform-neutral behavior)
8. `ui.py` (80 LOC) — webbrowser.open() + optional pywebview
9. `__init__.py` (40 LOC) — version detection via importlib
10. `site_export.py` (546 LOC) — site data generation (platform-neutral)
11. `site_aggregate.py` (458 LOC) — site data aggregation (platform-neutral)
12. `web.py` — web layer interface
13. `jev_packs.py` — Jev policy packs
14. `jev_policy.py` — Jev evaluation logic
15. `local_fit/train.py` — context specialization training
16. `.github/workflows/ci.yml` (140 LOC) — Linux runner only
17. `.github/workflows/site.yml` (100+ LOC) — site CI pipeline

## COMPLETENESS EVIDENCE

**Hourglass Verification (4-round dual-MCP scout + JEV validation):**
- Round 1: Platform surface inventory (17 platform-aware files, verified)
- Round 2: Architecture & entry points (4 surfaces, 82 core modules, verified)
- Round 3: Test coverage & platform skips (123 tests, 39 platform-skips verified)
- Round 4: Hermetic gates & JEV bar (5 gates, JEV bar PASS 99.25/85.0)

**Confidence Level:** HIGH — no contradictions across rounds, inventory verified with enhancements documented.

## IMMEDIATE BLOCKERS (D10, D12 — fixable)

Before marking JEV-COMPLETION complete and merging:
1. **D10:** Add `media_client.py` to CONTRIBUTING.md (undocumented file)
2. **D12:** Cover 7 untested lines in apply.py, cli.py, cli_parser.py (or adjust 95% baseline)

===================================
YOUR ANALYSIS REQUESTED
===================================

Given this unified architecture (one core, four surfaces, site layer, hermetic gates on all platforms):

1. **Load-bearing divergence:** Which platform differences are essential vs. nice-to-have?
2. **Testing strategy:** Minimum CI coverage to prove "canonical" (Windows/macOS runners? frequency?)?
3. **Documentation gaps:** What should change in docs to reflect cross-platform reality?
4. **Architecture critique:** Is the current design (platform-neutral core + hermetic gates) sound, or should it evolve?
5. **Roadmap:** What's the first step to materialize "singularly unified product"?

(Do NOT read files; use only the above data. Request additional context if needed.)

Return only the requested result. No preamble.
