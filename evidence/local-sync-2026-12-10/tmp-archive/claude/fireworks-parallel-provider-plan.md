# Fireworks as a parallel paid provider next to OpenRouter

**Status:** proposal. No application code has changed.
**Canon:** `docs/jev-roadmap.md` is the only operational plan (CLAUDE.md, AGENTS.md). This file needs a PR and a canon row, or an explicit operator exception. Do not push to `main` directly.
**Repo and worktree:** `C:\Users\SCM\Documents\GitHub\Harness`. Implement in `git worktree add ../Harness-fireworks-route -b feat/fireworks-route origin/main`.

## 0. Rules

1. **No Fireworks or OpenRouter API calls and no key use** from the agent, in any form: no chat, catalog, pricing, or key-verification requests, and no reads of the key. Read-only viewing of the public Fireworks serverless catalog, `https://app.fireworks.ai/models?capability=serverless`, is allowed to refresh the price snapshot. Its results are recorded only in `docs/fireworks-price-snapshot.md`, the dated record. The only paid call is the single call in section 5.
2. **The Fireworks key is never used for paid testing.** Tests use `FakeTransport` (`tests/_fake.py`) and the network guard (`tests/__init__.py`). Never set `HARNESS_TEST_ALLOW_NETWORK=1`.
3. **One paid call in the whole project:** the final verification in section 5. It is not repeated.
4. **The $6 balance is not spent** beyond that call. Harness's local cap is the only control it enforces.
5. **The key value is never read, printed, copied, or committed.** Refer to it by path and variable name only.

## 1. Repo facts that drive the design

| Fact | Where |
|---|---|
| Key resolution is hardwired to `OPENROUTER_API_KEY` in three env files. | `harness/config.py:475` `_read_key_file`, `:507` `resolve_api_key` |
| OpenRouter endpoints are constants. | `harness/config.py:33-49` |
| `chat()` is the one chat POST, and it takes one `api_key`. | `harness/chat.py:309`, `:361`, `:373` |
| The chat payload carries OpenRouter-only fields: `provider`, `reasoning`, `:floor`. | `harness/chat.py:309-360`, `harness/routing_table.py:84` `floor_model` |
| Missing `usage.cost` is estimated from the OpenRouter catalog. | `harness/chat.py:282-306` |
| One governor holds one key, checks the limit via `/key`, and reads pricing from `/models`. | `harness/spend.py:135`, `:170`, `:341`, `:365`, `:373` |
| `governor_for` requires an OpenRouter key and calls `verify_key`, so a Fireworks-only run would fail. | `harness/session.py:26` |
| The only paid/free toggle is `use_free`. `allow_escalation` defaults to "has a paid key". | `harness/config.py:792, 894` |
| Settings writes go through an allow-list. | `harness/config.py:705`, `:719`; `harness/server.py:1331` |
| The settings view reports `paid_key_present`. | `harness/server.py:888`, `:894` |
| Direct `chat()` callers (12), plus the `governed_text` wrapper and its callers. | Direct: `agent.py:539, 971`; `apply_policy.py:351, 689`; `panel.py:102, 323`; `escalation.py:325`; `consent.py:270`; `convergence.py:446`; `capability.py:536`; `rankings.py:181`; `attest.py:212`. Wrapper: `chat.py:379`, called from `agent.py:1203` and `waist.py:825, 1302, 1518`. |
| Catalog, ranking, and discount probes are OpenRouter-only. | `discount_probe.py:110`, `rankings.py`, `benchmark_ingest.py`, `endpoint_pricing.py` |
| Hermetic scrubs cover only the OpenRouter key. | `scripts/hermetic-env.sh`; `audits/self/audit.py:636` |
| The foreign-env guard does not list `FIREWORKS_`. | `driver_core/config.py:38` |
| Preflight runs before the route is chosen. | `harness/agent.py:538, 970` |

## 2. Key file

- **Location:** `C:\Users\SCM\.config\scmorc\fireworks.env`. It sits beside the existing OpenRouter env files and is outside the repo.
- **Variables:** `FIREWORKS_API_KEY` (the key) and `FIREWORKS_MODEL`. Routing never reads `FIREWORKS_MODEL`. Section 5 covers how it is handled.
- **Read order** (new `resolve_fireworks_key()` in `harness/config.py`): `~/.config/scmorc/fireworks.env`, then `~/.config/harness/fireworks.env`, then `$FIREWORKS_API_KEY`. The last one warns, like the OpenRouter path.
- **Permissions:** on Windows, restrict the file with an NTFS ACL to the current user. `osal` does not model POSIX modes here.
- **Exposure:** settings views, `to_dict()`, logs, ledger rows, and errors show presence booleans only.

## 3. Decisions, each with one owner

### 3.1 Prices and model paths

| Provider | Owner of prices and model ids | How the governor reads it |
|---|---|---|
| Fireworks | `harness/provider_routes.py`: `ROUTES` (logical id to wire id) and `PRICES` (per wire id, per-token USD). | New `SpendGovernor.pricing_for(wire_id)` reads `PRICES`. It never calls `fetch_pricing` for a Fireworks id. |
| OpenRouter | None in the repo. The live `/models` catalog is the only source. | Existing `SpendGovernor.fetch_pricing` (`spend.py:341`), cached 15 minutes. Unchanged. |

- The selector (3.2) receives both prices as inputs. The governor is the only caller that reads either source, and a provider's price never comes from the other provider's source.
- **Input for Fireworks rows:** `docs/fireworks-price-snapshot.md` is the dated input. Its Status and Path columns say which rows are usable. It is not the full Fireworks catalog. Numbers are read from the snapshot, not copied into this plan.
- A Fireworks row is added only after the confirmation in section 5 B.
- A model with no Fireworks row, or no price, is ineligible for Fireworks. It never defaults to $0.

### 3.2 Routing: auto-cheapest (the default)

`select_route(logical_model, enabled, prices, est_in, est_out)` is a pure function in `harness/provider_routes.py`.

```
candidates = enabled providers that have a wire id and a price for this model,
             and Fireworks only when fireworks_budget_usd is set
if none                         -> HarnessError naming the reason; never a silent switch
cost(p)  = est_in * prompt_price(p) + est_out * completion_price(p)
pick the lowest cost; ties go to OpenRouter
```

- Free OpenRouter rungs (`:free`, $0) always win, so `use_free=true` behaves as it does today.
- Each ledger row records `provider`, `wire_model`, and `route_reason` (`cheapest`, `only_enabled`, `failover`).
- **Preflight reserves the worst case across candidates** (`max cost(p)`). It runs before the route is chosen, so a lower estimate could otherwise spend past the cap.

### 3.3 Per-provider toggles

| Setting | Env var | Default | Effect |
|---|---|---|---|
| `openrouter_enabled` | `HARNESS_OPENROUTER_ENABLED` | `true` | `false` removes OpenRouter from every route. |
| `fireworks_enabled` | `HARNESS_FIREWORKS_ENABLED` | `true` | `false` removes Fireworks from every route. |
| `fireworks_budget_usd` | `HARNESS_FIREWORKS_BUDGET_USD` | unset | Local Fireworks cap (3.6). Unset excludes Fireworks. |

Both on is auto-cheapest. Disabling one is a manual override. Both off is refused by `load_settings` and by `update_config`. The toggles appear in `_ENV_NAMES`, the `update_config` allow-list, the presence booleans in `_settings_view`, and one UI toggle. Env pins override `config.json`, as they do today. CLI flags are out of scope for this plan.

### 3.4 Credentials: decided as a bundle

**Decision:** `config.py` resolves both keys once, into a `Credentials` object (`openrouter` and `fireworks`, each optional). Callers pass `creds` where they pass `api_key` today. `chat()` reads the route and picks the host and key from `creds`.

**Reason:** there are twelve direct `chat()` callers plus the `governed_text` path. Resolving inside `chat()` would read key files on every call and spread key I/O across transport code. The bundle keeps all key I/O in one module, so the "no key in settings, logs, or errors" check has one place to test. It also keeps `chat()` a transport, which the route-selector tests depend on.

### 3.5 Fireworks wire format and transport rules

**Owner: `harness/fireworks.py` (new).** It is the only module that knows the Fireworks endpoint, the payload shape, usage normalization, and error mapping. `chat.py` dispatches to it. No other module builds a Fireworks request.

- **Payload:** `model`, `messages`, and `max_tokens` only. No `provider`, `reasoning`, or `:floor` field.
- **Usage:** whether Fireworks responses carry `usage.cost` is unconfirmed (section 5 B). Until it is confirmed, cost is estimated from `pricing_for` with `cost_estimated = true`.
- **Transport rules (stated once here):** on 429, 5xx, or timeout, fail over once to the other route, preflighting both attempts. The reasoning-parameter retry never runs on a Fireworks route, so a rejected request is never a second paid call.
- The OpenRouter payload is unchanged when Fireworks is absent or disabled.

### 3.6 Budget

- The $6 balance is an account credit, not a limit Harness can read. Harness adds no Fireworks limit call.
- Harness enforces `fireworks_budget_usd` through the same governor ledger. The global `HARD_MAX_COST` and `HARD_TASK_MAX_COST` (`config.py:112`, `:118`) still bind the total.
- The operator sets `fireworks_budget_usd`. This plan does not choose the amount.

## 4. Ordered tasks and tests

Each task ends with its tests green. No task calls a network.

1. **Worktree and baseline.** Create the worktree. Run the gates on untouched `origin/main` and keep the output as the regression baseline.
2. **Key resolver** (`harness/config.py`). Tests: read order, empty or comment-only file returns `None`, a permissive file warns but does not refuse, no socket use, and a tracked-file scan finds no `FIREWORKS_API_KEY=<value>`.
3. **Price and model owner** (`harness/provider_routes.py`). Tests use fixtures only. Tests pin one per-token conversion (1,000,000 tokens at a known per-MTok price gives the expected USD), guarding the 1e6 bug noted at `spend.py:353-354`. Fireworks rows are added per 3.1.
4. **Route selector** (`provider_routes.py`, `select_route`). Tests: Fireworks cheaper selects Fireworks; OpenRouter cheaper selects OpenRouter; tie selects OpenRouter; a `:free` rung wins over any paid route; an OpenRouter-only slug never reaches Fireworks; a Fireworks-only model with Fireworks disabled raises; Fireworks with no budget is excluded.
5. **Settings and toggles** (`config.py`, `server.py`, and the settings UI in `harness/ui/`). Tests: both off is refused by `load_settings` and `update_config`, and nothing is written; `HARNESS_FIREWORKS_ENABLED=0` beats `config.json`; `POST /api/settings` persists each toggle and rejects bad types; `_settings_view()` contains no key string.
6. **Credentials bundle.** Introduce `Credentials` (3.4) and update call sites with no behavior change. The existing suite passes unmodified.
7. **Chat dispatch and Fireworks wire format** (`chat.py`, new `harness/fireworks.py` per 3.5). Tests with `FakeTransport` recording URL and headers: a Fireworks request goes only to the Fireworks host with the Fireworks key, and an OpenRouter request only to the OpenRouter host with the OpenRouter key; the OpenRouter payload matches the baseline byte for byte; the Fireworks payload has only the 3.5 fields; a missing `usage.cost` is estimated; a 429 fails over once; the reasoning retry never runs on Fireworks.
8. **Governor** (`spend.py`, `session.py`). Adds `pricing_for` (3.1). Tests: worst-case preflight; the global cap holds across both providers; the Fireworks ceiling blocks a call with no network; `governor_for` with OpenRouter disabled does not call `verify_key` and does not need an OpenRouter key.
9. **Ledger.** Add `provider`, `wire_model`, and `route_reason`. Tests: old rows default to `openrouter`.
10. **Hermetic and foreign-prefix guards.** Add `FIREWORKS_API_KEY` to `scripts/hermetic-env.sh`, `audits/self/audit.py` `_HERMETIC_ENV_DROP`, and `"FIREWORKS_"` to `driver_core/config.py` `FOREIGN_PREFIXES`. Tests: `hermetic_suite_env()` drops the key, the sandbox `HOME` lacks `scmorc/fireworks.env`, and `driver_core` refuses `FIREWORKS_*`.
11. **Docs.** `README.md` settings table, `CHANGELOG.md`, and the canon row in `docs/jev-roadmap.md`, all in the PR.
12. **Gates.** `python -m harness.cli gates` must be green on the PR commit, with raw tails pasted. New lines are covered by real tests. Do not refresh `audits/self/coverage_baseline.json` to hide untested code (AGENTS.md rule 5).
13. **PR and merge** only with green CI. Section 5 does not run before this.

## 5. Final verification (single paid call)

**Preconditions. All must hold, or stop and report:**

- **A.** Tasks 1-13 are complete and CI is green on the same commit.
- **B. Confirmation gate.** The user confirms each item below in writing. This list is the only list of unconfirmed Fireworks claims, and nothing in section 3 or the final call proceeds without it:
  - the model path `accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b`;
  - that it is serverless, not a dedicated deployment;
  - its per-token prices, taken from the snapshot's Nemotron row;
  - the endpoint `https://api.fireworks.ai/inference/v1/chat/completions`;
  - whether it reasons before answering, which decides whether `max_tokens = 8` can return content;
  - whether responses include `usage.cost` (section 3.5).

  The user supplies these. The agent may view the public catalog page to refresh the snapshot, but must not call the Fireworks API or use the key to confirm any item above. Only after this confirmation does the Nemotron row enter `provider_routes.py` (3.1).
- **C.** The user confirms the `FIREWORKS_MODEL` line in `fireworks.env` either names the same model or is to be ignored. Routing never reads it.
- **D.** The operator has set `fireworks_budget_usd` to a value that covers the call. The verification ceiling is $0.01.

**Command:**
```bash
python -m harness.cli fireworks-verify --model accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b --max-cost 0.01 --confirm-single-paid-call
```

**Required behavior:**
- Writes a one-shot marker (`~/.config/harness/fireworks_verify.done`) before any network call. If the marker exists, it refuses. It stays in place even if the call fails.
- Refuses unless `--model` is exactly the confirmed path and `--max-cost` is at most $0.01.
- Sends one request: prompt `Reply with the single word: ok`, `max_tokens = 8`, the payload shape from 3.5, and the Fireworks route forced, with failover off.
- Prints only the HTTP status, whether the content contains `ok`, the token counts, and the estimated cost. It never prints the key or any header.
- Writes one ledger row with `provider = fireworks`, `route_reason = verify`, `cost_estimated = true`.

**Expected:** HTTP 200, content contains `ok`, cost under $0.01.

**On failure:** do not re-run. The marker blocks a second run. Report the status and a sanitized error body, then stop for the operator.

## 6. Open items

1. **Canon placement.** CLAUDE.md forbids parallel plan documents. The operator decides whether this file is folded into `docs/jev-roadmap.md` or kept as a linked proposal.
2. **Gates B and C (section 5).** Nothing in section 3.1 or the final call proceeds without them.

## 7. Done criteria

- Tasks 1-13 are complete on a green PR, with every test in section 4 passing.
- The network guard reports zero violations.
- With both toggles on, the default is auto-cheapest, and each provider can be disabled alone.
- The key value appears nowhere in the repo, logs, settings views, or ledger.
- Section 5 runs once, after its preconditions are met.
