# Ledger STATUS act — LANE 2 continue 21 (verbatim, for oversight to paste)

Target: `Treystu/slow-lane-ledger`, `dispatch/harness/STATUS.md` (append under
the FED-UNIFICATION-2026-11-15-1 block), marked **LANE 2**.

Reason this is filed here and not pasted by this lane: the ledger repo is not
in this workspace and comment/file writes from this seat are being refused with
403 (see `continue-21.md` §5). Per the cloud-execution ruling, the intended act
is filed verbatim so oversight can execute it unchanged.

---

## LANE 2 — FED-UNIFICATION served-UI census: RUN, NOT CLOSED (2026-12-01)

- **Status change:** FED-UNIFICATION-2026-11-15-1 census moves `NOT RUN` →
  **RUN**. It does **not** move to closed; CENSUS-UNIFICATION's threshold is
  `closed: true` and nothing observed supports it.
- **Surface:** `harness serve` (loopback-only, enforced), stood up by Lane 2
  in-sandbox. Served head self-reported on every response:
  `X-Harness-Commit: 4350950`, `X-Harness-Version: 0.5.1`, over
  `origin/main 4350950cd174e7064cbfaf87fc50b1f4a97021e1` (PR #940).
- **Observed:** 33 probes → 27 × 200, 3 × 400 (provider key absent, named),
  3 × 404 (two MCP HTTP probes plus a control that proves 404s are real).
  `/site/` asset graph 8/8 → 200. Version reconciled across pyproject,
  `__version__`, CLI, `Server:` header and `/api/status` at one head.
  Auth boundary measured both ways: documents 200 unauthenticated, `/api/*`
  401 without `X-Harness-Auth` with identity headers present.
- **Item verdicts:** (1) PARTIAL — 8 pages parsed, 69 GUI labels / 7 printed
  quantities, 220 labels / 91 quantity lines on `/site/results/`, no browser
  DOM. (2) PARTIAL — 14 served controls inventoried, none exercised. (3) DONE
  for this commit. (4) **FAILING** — 16 of 55 open issues are named nowhere in
  `docs/jev-roadmap.md` at the same commit; the 39 named are not yet shown to
  have exactly one home.
- **Blocking, precise:** (a) MCP group unobservable without a provider key —
  `harness/mcp.py:1833` → `harness/session.py:106` exits 1 with
  `HarnessError: no OpenRouter API key found`; the GUI's own `/api/status`
  already reports that backend `unreachable`. Ask: a provider key in a census
  environment, or a keyless-MCP initialize mode if that is the design.
  (b) No public surface can exist by design — `--host 0.0.0.0` refuses with
  `[FATAL] the UI server binds loopback only`, and the served site text says
  deployment was skipped for a missing `CF_API_TOKEN`. Ask: Lane 1 to state
  whether external reachability is required for closure; if not, item 1 closes
  on an in-sandbox serve at a named commit.
- **Gates:** Lucas Gate v2 first — `pass`, `reasons: []` (full body
  `a8d964ab…`, posted form `5f9a880b…`, six split chunks all pass). Product
  Jev after it — `keyed: False | governor: False | ledger: True` →
  **unavailable**, no pass claimed.
- **Evidence + full filing:** `Treystu/harness`, branch
  `freebuff/dd7daf0d70253bde4832d672`,
  `evidence/lane-sessions/lane2-2026-12-01/fed-unification/`
  (`continue-21-body.txt`, `observations.tsv`, `census.sh`,
  `identity-and-refusal.txt`, `page-extract.json`, `mcp-probe.txt`,
  `item4-register.json`, `continue-21.md`, `gates-continue-21.json`).
- **#295:** filed as comment `7323675721` (pointer); the full census text is
  refused by the API with 403 from this seat and rides the repo path above.

---

## Intended #295 act (if oversight prefers the full text on the issue)

Append `evidence/lane-sessions/lane2-2026-12-01/fed-unification/continue-21-body.txt`
verbatim as a comment on `Treystu/harness#295`; it is gated and unchanged.
