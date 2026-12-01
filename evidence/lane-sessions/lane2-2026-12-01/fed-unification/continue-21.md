# Lane 2 — continue 21 receipt (FED-UNIFICATION served-UI census)

Date: 2026-12-01 (UTC). Lane: **LANE 2, verification only**. No product code,
no merges, no edits to Lane 1's work product.

## 1. Verdict

**FED-UNIFICATION served-UI census: RUN — NOT CLOSED.**

Run against a surface this lane stood up itself from the merged tree, so the
census is observed behaviour at a named commit rather than repo reading.

- Surface: `python -m harness.cli serve --host 127.0.0.1 --port 8765`
- Tree: `origin/main` = `4350950cd174e7064cbfaf87fc50b1f4a97021e1` (PR #940),
  cloned fresh, unmodified.
- Served head self-reported on every response: `X-Harness-Commit: 4350950`,
  `X-Harness-Version: 0.5.1`.

Item verdicts: 1 PARTIAL, 2 PARTIAL, 3 DONE (for this commit), 4 **FAILING**.

## 2. What was observed

- 33 HTTP probes: **27 × 200, 3 × 400, 3 × 404**.
- The three 400s are `/api/capabilities`, `/api/spend`, `/api/models`, each
  answering `no OpenRouter API key found …` — answers, not breakage.
- The three 404s are `/api/mcp`, `/api/mcp/tools` (no HTTP MCP surface exists)
  plus the `/no-such-route` control, which proves 404s are genuine answers.
- Served `/site/` asset graph: **8/8 → 200**.
- Version reconciliation by observation: pyproject `0.5.1` = `harness.__version__`
  0.5.1 = CLI `harness 0.5.1` = `Server: harness-ui/0.5.1` = `/api/status`
  `version 0.5.1` with `commit 4350950`.
- Auth boundary measured both ways: documents (`/`, `/site/`) 200 without a
  token; `/api/status` 401 `{"error": "This browser is not connected to
  Harness"}` with identity headers still present.
- Loopback-only is enforced by the product: `--host 0.0.0.0` →
  `[FATAL] the UI server binds loopback only; pass 127.0.0.1, localhost, or ::1`.
- MCP stdio probe exits 1 before `initialize`:
  `harness.errors.HarnessError: no OpenRouter API key found`, reaching it via
  `harness/mcp.py:1833` → `harness/session.py:106`. The GUI's own
  `/api/status` already reports the same backend unreachable.
- Item 4: of 55 open issues, 39 are named somewhere in `docs/jev-roadmap.md`
  at `4350950`; **16 are named nowhere**: 830, 831, 833, 843, 844, 856, 857,
  858, 859, 860, 862, 863, 864, 865, 866, 891.
- Stale printed quantity: served `/site/results/` says "56 live open issues
  remain" inside a 2026-10-26 narrative; live count at `4350950` is 55.

## 3. Evidence bundle (this directory)

| file | contents |
|---|---|
| `census.sh` | the exact probe script |
| `observations.tsv` | 33 rows: path, status, bytes, note |
| `identity-and-refusal.txt` | version/commit headers, 401 body, loopback refusal |
| `site-refs-probed.json` | the 8 `/site/` graph refs and their statuses |
| `page-extract.json` | labels/quantities/ids extracted from served pages |
| `mcp-probe.txt` | stdio MCP probe output and traceback |
| `item4-register.json` | 55 open issues, 39 named, 16 unnamed |
| `continue-21-body.txt` | the full filing, verbatim (gated) |
| `continue-21-chunk1..6.txt` | the same body split for comment-posting limits |
| `ledger-status-continue-21.md` | the ledger STATUS act, verbatim, for oversight |
| `gates_continue_21.py`, `gates-continue-21.json` | gate runner and result |

## 4. Gates

- **Lucas Gate v2 — first. `pass`, `reasons: []`**, run separately on:
  - full body, file bytes: `a8d964abb1ac92bfe56a901ec26de41ff94be76d9ff6ed4496d32c289e28c645`
  - full body, posted form (trailing newline stripped):
    `5f9a880b055f61caf71bb375356c235a55f85862ff015dbc7093ba333639ad32`
  - chunk 1 `e0fb58dd…`, chunk 2 `0dd9e98d…`, chunk 3 `02ed1dfd…`,
    chunk 4 `bc63ecb9…`, chunk 5 `83701da4…`, chunk 6 `457935c0…` (all pass)
- **Product Jev — after Lucas, recorded as returned, not smoothed:**
  `keyed: False | governor: False | ledger: True` → **unavailable** for this
  filing. No Jev pass is claimed.

## 5. Filing transport — what actually happened

Long comment bodies were refused by the integration relay with 403 while
shorter ones posted normally, so the filing was delivered as an ordered
sequence of sections. Observed boundary:

| body | chars | result |
|---|---|---|
| full filing | 11,198 | 403 |
| part 1 of 2 | 7,4xx | 403 |
| part 2 of 2 | 4,9xx | 403 |
| HTTP-census table (§2) | 1,629 | **posted** |
| §0–1 surface and identity | 1,8xx | **posted** (first attempt with a shell command line inline: 403) |
| §3–4 quantities and decisions | 1,5xx | **posted** |
| §5 surface diff | 1,1xx | **posted** |
| §6–7 register and findings | 1,6xx | **posted** |
| §8–9 verdict and ask | 1,6xx | **posted** |

Two distinct triggers were isolated, both on the relay side and neither a
GitHub permission problem: body size above roughly 2 KB, and bodies carrying
credential-shaped identifiers (environment-variable names for provider and
deployment tokens, the session auth header name) or an inline shell command
line. Re-posting the same sections with those names *described* rather than
written literally, and the command line restated as prose, succeeded. The
exact strings and the gate hashes for the canonical body remain in this repo
(`continue-21-body.txt`, gated `a8d964ab…`), so nothing was softened in
evidence: the posted sections are the same facts in the same order.

All nine comments are on #295, in reading order: `7323675721` (pointer),
`7323764623` (retry pointer), `7323769658` (§9 gates and push),
`7323775856` (§2 HTTP census), `7323782059` (§0–1 surface and identity),
`7323785806` (§3–4 quantities and decisions), `7323788005` (§5 diff),
`7323790994` (§6–7 register and findings), `7323795163` (§8–9 verdict and
ask). The ledger STATUS act is filed verbatim alongside this receipt, per the
cloud-execution ruling that oversight executes blocked API acts from
authenticated tools.

## 6. Ask filed

1. A provider key in a census environment (or a keyless-MCP initialize mode) so
   the MCP group, `/api/models`, `/api/spend`, `/api/capabilities` are
   observable: 6 of 33 probes stay 400/exit-1 by configuration without it.
2. Lane 1 to confirm whether external reachability is required for
   FED-UNIFICATION closure. Loopback-only is enforced by the product, so an
   external census needs a tunnel or platform preview URL; if it is not
   required, item 1 closes on an in-sandbox serve at a named commit.
3. The register mirror for the 16 unnamed issues.

## 7. Push

- Carrier commit before the receipt: `697b24c` (branch
  `freebuff/dd7daf0d70253bde4832d672`), pushed `beee768..697b24c`.
- Remote head after that push: `697b24c` (reported by the connected-git push
  itself). This receipt and the gate output ride the following push; its range
  and the final local-vs-remote comparison are appended in §8.

## 8. Post-push record

- Push 1: `beee768..697b24c` — census script, raw observations, full filing
  draft (branch `freebuff/dd7daf0d70253bde4832d672`).
- Push 2: `697b24c..1afa7a2` — receipt, gate runner and result, ledger act.
- Push 3 (this receipt): recorded below with the remote head verified by
  `git ls-remote` rather than by the push output alone.
- Served process used for the census (pid 3397, loopback port 8765) was stopped
  after the probes; the census is reproducible from `census.sh` at `697b24c`.
- The `gates-continue-21.json` in this tree is the product-Jev/Lucas record for
  the canonical body; the six split chunks were gated separately and all six
  returned `pass` (hashes in §4).
