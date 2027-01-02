# H-01 installed-copy acceptance evidence (2027-01-02)

Head before: `8e852d1e7874dfb489be1ee39a7370bd001d991b` (branch `cure/merge-cas-event-memory`)

Installed copy: `C:/Users/SCM/Harness-install/checkout-3f24019a`, version `0.6.0`, declared commit `3f24019`.

**Important**: the installed console entry point `harness.exe` is a copied launcher bound to `checkout-abd04bac` and serves commit `abd04bac`, not `3f24019`. The installed copy's own `python.exe -m harness` serves commit `3f24019`. Both sets of runs are saved separately. See `install-mismatch.txt`.

## Gap 1 - Installed GUI

### harness.exe (served commit abd04bac)
| Case | Prompt | Run id | Running status captured | First useful output (s) | End of turn wall (s) | Server span (s) | Cost (USD) | Status | Answer |
|---|---|---|---|---|---|---|---|---|---|
| 01 | Reply with exactly: GUI-OK-01 | a2550c1e915e | Starting request... (PNG+DOM) | 2.937 | 2.937 | 2.321 | 1.7e-05 | ok | GUI-OK-01 |
| 02 | How far is sydney from cairo? | 1e0cd997d3af | Starting request... (PNG+DOM) | 3.558 | 3.558 | 2.913 | 1.2e-05 | ok | Sydney to Cairo is roughly 14,500 km (about 9,000 miles) in a straight line. Actual flight distance is typically around  |
| 03 | What is 17 + 25? Reply with only the number. | 0c7565a5eff9 | Starting request... (PNG+DOM) | 2.764 | 2.764 | 2.13 | 6e-06 | ok | 42 |

Terminal phases and event sequence are in `gui/caseNN_*_timing.json`; per-case files: `gui/caseNN_<slug>_running.png`, `_running_dom.html`, `_terminal.png`, `_terminal_dom.html`, `_events.json`, `_result.json`, `_timing.json`. Summary: `gui/gui_summary.json`. Server log: `gui/serve-*.log`. All runs driven in headless Chromium against the isolated server (`CREATE_NO_WINDOW`); running DOM shows spinner + `Starting request...`; `.step-item` phases render at completion.

### python.exe -m harness (served commit 3f24019)
| Case | Prompt | Run id | Running status captured | First useful output (s) | End of turn wall (s) | Server span (s) | Cost (USD) | Status | Answer |
|---|---|---|---|---|---|---|---|---|---|
| 01 | Reply with exactly: GUI-OK-01 | 41954f100136 | Starting request... (PNG+DOM) | 3.127 | 3.127 | 2.52 | 1.7e-05 | ok | GUI-OK-01 |
| 02 | How far is sydney from cairo? | 9a7a8a8f9eb4 | Starting request... (PNG+DOM) | 4.994 | 4.994 | 4.35 | 1.2e-05 | ok | Sydney to Cairo is about 14,500 km (roughly 9,000 miles) in a straight line, or around 14,000–14,500 km. Actual flight r |
| 03 | What is 17 + 25? Reply with only the number. | dfe58fb66841 | Starting request... (PNG+DOM) | 3.538 | 3.538 | 2.906 | 6e-06 | ok | 42 |

Terminal phases and event sequence are in `gui-3f24019/caseNN_*_timing.json`; per-case files: `gui-3f24019/caseNN_<slug>_running.png`, `_running_dom.html`, `_terminal.png`, `_terminal_dom.html`, `_events.json`, `_result.json`, `_timing.json`. Summary: `gui-3f24019/gui_summary.json`. Server log: `gui-3f24019/serve-*.log`. All runs driven in headless Chromium against the isolated server (`CREATE_NO_WINDOW`); running DOM shows spinner + `Starting request...`; `.step-item` phases render at completion.

## Gap 2 - Installed CLI (exact printed text saved)

### harness.exe (served commit abd04bac)
| Case | Prompt | Wall (s) | First stdout (s) | Cost (USD) | Status | Exact answer printed | stdout file |
|---|---|---|---|---|---|---|---|
| 01 | Reply with exactly: OK-01 | 2.235 | 2.186 | 1.6e-05 | ok | OK-01 | `cli/case01_short-ok01.stdout.txt` |
| 02 | What is 17 + 25? Reply with only the number. | 2.958 | 2.903 | 6e-06 | ok | 42 | `cli/case02_short-math.stdout.txt` |
| 03 | What is the capital of France? Reply with one word. | 2.786 | 2.741 | 6e-06 | ok | Paris | `cli/case03_short-capital.stdout.txt` |
| 04 | Reply with exactly: DONE-04 | 2.119 | 2.07 | 1.7e-05 | ok | DONE-04 | `cli/case04_short-done04.stdout.txt` |
| 05 | How far is sydney from cairo? | 3.584 | 3.537 | 1.8e-05 | ok | Sydney, Australia and Cairo, Egypt are roughly **14,500 km (about 9,000 miles)** apart as the crow flies — the great-circle distance is approximately 14,470–14, | `cli/case05_sydney-cairo.stdout.txt` |

### python.exe -m harness (served commit 3f24019)
| Case | Prompt | Wall (s) | First stdout (s) | Cost (USD) | Status | Exact answer printed | stdout file |
|---|---|---|---|---|---|---|---|
| 01 | Reply with exactly: OK-01 | 2.242 | 2.19 | 2e-05 | ok | OK-01 | `cli-3f24019/case01_short-ok01.stdout.txt` |
| 02 | What is 17 + 25? Reply with only the number. | 2.859 | 2.803 | 6e-06 | ok | 42 | `cli-3f24019/case02_short-math.stdout.txt` |
| 03 | What is the capital of France? Reply with one word. | 3.144 | 3.101 | 4e-06 | ok | Paris | `cli-3f24019/case03_short-capital.stdout.txt` |
| 04 | Reply with exactly: DONE-04 | 2.43 | 2.376 | 1.6e-05 | ok | DONE-04 | `cli-3f24019/case04_short-done04.stdout.txt` |
| 05 | How far is sydney from cairo? | 5.29 | 5.244 | 1.1e-05 | ok | Sydney and Cairo are about 14,000 km (roughly 8,700 miles) apart in a straight line. Actual flight distance is usually around 14,500–15,000 km depending on the  | `cli-3f24019/case05_sydney-cairo.stdout.txt` |

## Gap 3 - Exact question: How far is sydney from cairo?

Tool calls: 0 in every run. Events contain only lifecycle/model/provider HTTP attempt events (no tool or web event types); no web content was used.

### CLI harness.exe (abd04bac)
Answer: Sydney, Australia and Cairo, Egypt are roughly **14,500 km (about 9,000 miles)** apart as the crow flies — the great-circle distance is approximately 14,470–14,560 km depending on exact reference points. Actual flight routes are typically longer, around 14,500–15,000+ km, and there are no direct nonstop flights; journeys usually involve one or two stopovers.

Model: `z-ai/glm-5.3-flash`, cost USD `1.8e-05`, events: `cli/case05_sydney-cairo.events.jsonl`
Wall 3.584 s, first stdout 3.537 s; exact stdout `cli/case05_sydney-cairo.stdout.txt`; stderr `cli/case05_sydney-cairo.stderr.txt`.

### CLI venv python (3f24019)
Answer: Sydney and Cairo are about 14,000 km (roughly 8,700 miles) apart in a straight line. Actual flight distance is usually around 14,500–15,000 km depending on the route, typically with a stopover since there are no direct flights.

Model: `z-ai/glm-5.3-flash`, cost USD `1.1e-05`, events: `cli-3f24019/case05_sydney-cairo.events.jsonl`
Wall 5.29 s, first stdout 5.244 s; exact stdout `cli-3f24019/case05_sydney-cairo.stdout.txt`; stderr `cli-3f24019/case05_sydney-cairo.stderr.txt`.

### GUI harness.exe (abd04bac)
Answer: Sydney to Cairo is roughly 14,500 km (about 9,000 miles) in a straight line. Actual flight distance is typically around 14,000–15,000 km depending on routing, with no direct flights usually available — journeys typically involve one or more stopovers.

Model: `z-ai/glm-5.3-flash`, cost USD `1.2e-05`, events: `gui/case02_sydney-cairo_events.json`
First useful output 3.558 s, end of turn 3.558 s, server span 2.913 s; PNG `gui/case02_sydney-cairo_running.png`, `gui/case02_sydney-cairo_terminal.png`; DOM `gui/case02_sydney-cairo_running_dom.html`, `gui/case02_sydney-cairo_terminal_dom.html`.

### GUI venv python (3f24019)
Answer: Sydney to Cairo is about 14,500 km (roughly 9,000 miles) in a straight line, or around 14,000–14,500 km. Actual flight routes typically cover a bit more, around 15,000 km, depending on the connection.

Model: `z-ai/glm-5.3-flash`, cost USD `1.2e-05`, events: `gui-3f24019/case02_sydney-cairo_events.json`
First useful output 4.994 s, end of turn 4.994 s, server span 4.35 s; PNG `gui-3f24019/case02_sydney-cairo_running.png`, `gui-3f24019/case02_sydney-cairo_terminal.png`; DOM `gui-3f24019/case02_sydney-cairo_running_dom.html`, `gui-3f24019/case02_sydney-cairo_terminal_dom.html`.

## Gap 4 - Website / Harness page surface

- `website/` (abd04bac run): `harness_page_after_runs.png`, `harness_page_after_runs_dom.html`, `harness_page_reloaded.png`, `harness_page_reloaded_dom.html`, `api_runs_after_runs.json`, `api_status_after_runs.json`.
- `website-3f24019/` (3f24019 run): same six files.
- The page shows conversation list, user prompt, agent card with `Execution complete`, intent chip, six phase lines, answer text, model and spend footer. Reloaded page keeps the conversations and last answer.

## Gap 5 - Per-case timings and cost

All per-case real numbers are in the tables above and in `summary.json`. Aggregate:

- prior_h01_10_successes: `$0.000117`
- attempt1_success_case1: `$2.2e-05`
- exe_entry_cli_5: `$6.3e-05`
- exe_entry_gui_3: `$3.5e-05`
- venv_python_3f24019_cli_5: `$5.7e-05`
- venv_python_3f24019_gui_3: `$3.5e-05`
- **Reported cost sum: `$0.000329`**
- OpenRouter key balance: limit `$1.5`, final remaining `$1.499672096` (consumed today `$0.000327904`; includes all today's OpenRouter calls). Balance readings lagged; `harness spend` cached value did not move after GUI runs.
- Unmeasured usage: 3 deferred calls to minimax NIM direct report `usage_unknown:true`, cost 0.0, reserve 0.0; actual cost unknown (not claimed zero). 1 ceiling refusal: no dispatch, $0.
- Preserved prior H-01: 10 successes $0.000117; 2 deferred unknown attempts; 1 ceiling refusal. Attempt1 (non-isolated): case1 success $0.000022, case2 deferred at 60.992 s (unknown usage). Also preserved in `preserved-h01/` and `attempts-nonisolated-cli/`.

## Slow items and causes

- **Live installed service 8765 default config (prior turn)**: CLI sydney 39.236 s rc=1, empty stdout; GUI runs ~110 s (e0e97a61a580) and ~160 s (af9ba56ab444), both error provider_spend_limit - Owner ~/.config/harness/jev.env routes simple-answer to TypeSafe (HTTP 402, no credits) (`evidence/dot-gaps-8e852d1e/`)
- **Non-isolated installed runs with direct provider keys (preserved H-01 + attempt1)**: 3 deferred cases ~60 s each: event spans 60.012 s, 60.001 s; attempt1 wall 60.992 s - panel_pool admitted minimaxai/minimax-m3.1-flash via NIM direct from ~/.config/scmorc keys; call exceeded 60 s deadline and returned usage_unknown:true, unknown_cost_reserve:0.0 (`preserved-h01/failed_case02_deferred*_events.jsonl, attempts-nonisolated-cli/case02_short-math.*`)
- **Clean isolated runs (exe entry point and 3f24019 venv python)**: CLI exe 2.119-3.584 s; GUI exe 2.764-3.558 s (server span 2.13-2.913 s); CLI 3f24019 2.242-5.290 s (slowest: sydney 5.290 s); GUI 3f24019 3.127-4.994 s (slowest: sydney 4.994 s, run span 4.35 s) - Not slow: single panel entry z-ai/glm-5.3-flash over OpenRouter; delay is provider HTTP round trip (1.19-4.8 s). Pre/post Jev fell back with missing_key (local-heuristic, cost 0.0). (`cli/, gui/, cli-3f24019/, gui-3f24019/`)
- **Installed entry point mismatch**: harness.exe serves commit abd04bac; checkout-3f24019a venv python serves commit 3f24019 - Console launcher in checkout-3f24019a/.venv/Scripts is byte-identical to checkout-abd04bac's launcher and embeds checkout-abd04bac python path (`install-mismatch.txt, install-mismatch/`)

## Needs Lucas

- Installed copy entry point is stale: checkout-3f24019a/.venv/Scripts/harness.exe runs checkout-abd04bac code. Rebuild/reinstall console scripts into the 3f24019a venv (not done here; no install over live copy).
- Live 8765 service uses owner ~/.config/harness/jev.env (TypeSafe, HTTP 402 no credits), so default user prompts fail until the owner config/key/provider is changed or credits are added. Not changed here.
- MCP surface is RED (0 tools) and supervisor state fresh:False with 142/141 starts/restarts; supervisor health needs owner review. Not changed here.
- 3 deferred minimax NIM direct calls have usage_unknown=true and unknown_cost_reserve=0.0; ledger cannot bound their cost. Needs decision on unknown-usage reserve policy.
- Mid-run GUI capture showed only status 'Starting request...' with no .step-item phases until terminal; phases render at completion. If live phase visibility while running is required, that is a UI/product change.
- Evidence commit: evidence/h01-installed-2027-01-02 and evidence/dot-gaps-8e852d1e added; scratch runtime dirs (with session tokens) intentionally not committed.
