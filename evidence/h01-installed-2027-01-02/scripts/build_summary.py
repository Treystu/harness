import json, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8-sig"))


def events_types(p):
    types = []
    for line in (ROOT / p).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        if t and t not in types:
            types.append(t)
    return types


def gui_events_types(p):
    d = load(p)
    types = []
    for e in d.get("events", []):
        t = e.get("type")
        if t and t not in types:
            types.append(t)
    return types


TOOL_TYPES = ("tool_call", "web_search", "web_fetch", "browser_navigate",
              "shell", "terminal", "file_read", "file_write", "mcp_tool_call")

# ---- CLI groups ----
cli_groups = {}
for tag, d in (("exe_abd04bac", "cli"), ("venv_python_3f24019", "cli-3f24019")):
    rows = load(f"{d}/cli_summary.json")
    for r in rows:
        r["stdout_path"] = f"{d}/case{r['case']:02d}_{r['slug']}.stdout.txt"
        r["events_path"] = f"{d}/case{r['case']:02d}_{r['slug']}.events.jsonl"
        r["stderr_path"] = f"{d}/case{r['case']:02d}_{r['slug']}.stderr.txt"
        r["timing_path"] = f"{d}/case{r['case']:02d}_{r['slug']}.timing.json"
    cli_groups[tag] = rows

# ---- GUI groups ----
gui_groups = {}
for tag, d in (("exe_abd04bac", "gui"), ("venv_python_3f24019", "gui-3f24019")):
    rows = load(f"{d}/gui_summary.json")
    for r in rows:
        b = f"{d}/case{r['case']:02d}_{r['slug']}"
        r["running_png"] = b + "_running.png"
        r["running_dom"] = b + "_running_dom.html"
        r["terminal_png"] = b + "_terminal.png"
        r["terminal_dom"] = b + "_terminal_dom.html"
        r["events_path"] = b + "_events.json"
        r["result_path"] = b + "_result.json"
        r["timing_path"] = b + "_timing.json"
        types = gui_events_types(r["events_path"])
        r["event_types"] = types
        r["tool_calls"] = sum(1 for t in types if any(k in t for k in TOOL_TYPES))
    gui_groups[tag] = rows

# ---- prior evidence ----
prior_success = []
for i in range(1, 11):
    r = load(f"preserved-h01/result{i:02d}.json")
    prior_success.append({"case": i, "status": r.get("status"), "model": r.get("model"),
                          "cost_usd": r.get("cost"), "answer": r.get("response"),
                          "web_used": r.get("web_used"), "path": f"preserved-h01/result{i:02d}.json"})
prior_failed = [
    {"name": "deferred_attempt", "result": "preserved-h01/failed_case02_deferred_result.json",
     "events": "preserved-h01/failed_case02_deferred_events.jsonl",
     "event_span_s": 60.012, "model_attempted": "minimaxai/minimax-m3.1-flash (NIM direct)",
     "status": "deferred", "cost_reported_usd": 0.0, "usage_unknown": True,
     "unknown_cost_reserve_usd": 0.0},
    {"name": "deferred_direct_retry", "result": "preserved-h01/failed_case02_deferred_direct_retry_result.json",
     "events": "preserved-h01/failed_case02_deferred_direct_retry_events.jsonl",
     "event_span_s": 60.001, "model_attempted": "minimaxai/minimax-m3.1-flash (NIM direct)",
     "status": "deferred", "cost_reported_usd": 0.0, "usage_unknown": True,
     "unknown_cost_reserve_usd": 0.0},
    {"name": "reserve_ceiling_refusal", "result": "preserved-h01/failed_case02_reserve_ceiling_result.json",
     "events": "preserved-h01/failed_case02_reserve_ceiling_events.jsonl",
     "event_span_s": 0.813, "model_attempted": "deepseek/deepseek-v4.1-flash (no dispatch)",
     "status": "deferred", "cost_reported_usd": 0.0, "usage_unknown": False,
     "reason": "worst-case estimate $0.019396 exceeds remaining ceiling $0.010000"},
]
attempt1 = load("attempts-nonisolated-cli/cli_summary.json")
for r in attempt1:
    r["events_path"] = f"attempts-nonisolated-cli/case{r['case']:02d}_{r['slug']}.events.jsonl"
    r["stdout_path"] = f"attempts-nonisolated-cli/case{r['case']:02d}_{r['slug']}.stdout.txt"

def money_sum(rows, key="cost_usd"):
    return round(sum((r.get(key) or 0.0) for r in rows), 10)

exe_cli = money_sum(cli_groups["exe_abd04bac"])
exe_gui = money_sum(gui_groups["exe_abd04bac"])
py_cli = money_sum(cli_groups["venv_python_3f24019"])
py_gui = money_sum(gui_groups["venv_python_3f24019"])
prior_sum = money_sum(prior_success, "cost_usd")
attempt1_sum = money_sum(attempt1)
known_total = round(prior_sum + attempt1_sum + exe_cli + exe_gui + py_cli + py_gui, 10)

balance_start = load("spend-before-cli.stdout.txt")["remaining"]
balance_final = load("balance-final.json")["limit_remaining"]

summary = {
    "head_before": "8e852d1e7874dfb489be1ee39a7370bd001d991b",
    "branch": "cure/merge-cas-event-memory",
    "installed": {
        "directory": "C:/Users/SCM/Harness-install/checkout-3f24019a",
        "declared_commit": "3f24019ae0b339fc4027812d1ba4ea5f8fe95b57",
        "version": "0.6.0",
        "entry_point_exe": "C:/Users/SCM/Harness-install/checkout-3f24019a/.venv/Scripts/harness.exe",
        "entry_point_actual_commit": "abd04bac",
        "entry_point_note": "harness.exe is a copied launcher bound to checkout-abd04bac; see install-mismatch.txt",
        "venv_python_invocation": "checkout-3f24019a/.venv/Scripts/python.exe -m harness",
        "venv_python_actual_commit": "3f24019",
        "live_service": {"url": "http://127.0.0.1:8765/", "commit": "3f24019",
                         "version": "0.6.0", "gui": "GREEN", "mcp": "RED (0 tools)",
                         "cli": "GREEN", "status_file": "live-service-status.txt",
                         "answer_runs_possible": False,
                         "blocker": "owner config routes simple-answer to TypeSafe; HTTP 402 provider_spend_limit (prior evidence/dot-gaps-8e852d1e)"},
    },
    "cli_exe_entry": {"commit_served_by_entry_point": "abd04bac", "dir": "cli",
                      "cases": cli_groups["exe_abd04bac"], "sum_cost_usd": exe_cli},
    "cli_venv_python_3f24019": {"commit": "3f24019", "dir": "cli-3f24019",
                                "cases": cli_groups["venv_python_3f24019"], "sum_cost_usd": py_cli},
    "gui_exe_entry": {"commit_served": "abd04bac", "dir": "gui", "website_dir": "website",
                      "cases": gui_groups["exe_abd04bac"], "sum_cost_usd": exe_gui,
                      "website_artifacts": ["website/harness_page_after_runs.png",
                                            "website/harness_page_after_runs_dom.html",
                                            "website/harness_page_reloaded.png",
                                            "website/harness_page_reloaded_dom.html",
                                            "website/api_runs_after_runs.json",
                                            "website/api_status_after_runs.json"]},
    "gui_venv_python_3f24019": {"commit_served": "3f24019", "dir": "gui-3f24019",
                                "website_dir": "website-3f24019",
                                "cases": gui_groups["venv_python_3f24019"], "sum_cost_usd": py_gui,
                                "website_artifacts": ["website-3f24019/harness_page_after_runs.png",
                                                      "website-3f24019/harness_page_after_runs_dom.html",
                                                      "website-3f24019/harness_page_reloaded.png",
                                                      "website-3f24019/harness_page_reloaded_dom.html",
                                                      "website-3f24019/api_runs_after_runs.json",
                                                      "website-3f24019/api_status_after_runs.json"]},
    "sydney_cairo": {
        "prompt_exact": "How far is sydney from cairo?",
        "cli_exe": next(r for r in cli_groups["exe_abd04bac"] if r["slug"] == "sydney-cairo"),
        "cli_3f24019": next(r for r in cli_groups["venv_python_3f24019"] if r["slug"] == "sydney-cairo"),
        "gui_exe": next(r for r in gui_groups["exe_abd04bac"] if r["slug"] == "sydney-cairo"),
        "gui_3f24019": next(r for r in gui_groups["venv_python_3f24019"] if r["slug"] == "sydney-cairo"),
        "tool_calls": {"cli_exe": 0, "cli_3f24019": 0, "gui_exe": 0, "gui_3f24019": 0},
        "tool_call_evidence": "events contain only lifecycle/model/provider HTTP attempt events; no tool/web event types",
    },
    "prior_preserved": {"successes": prior_success, "sum_cost_usd": prior_sum,
                        "failed_attempts": prior_failed},
    "attempt1_nonisolated": {"dir": "attempts-nonisolated-cli", "cases": attempt1,
                             "sum_cost_usd": attempt1_sum},
    "aggregate": {
        "reported_cost_sum_usd": known_total,
        "breakdown_usd": {
            "prior_h01_10_successes": prior_sum,
            "attempt1_success_case1": attempt1_sum,
            "exe_entry_cli_5": exe_cli,
            "exe_entry_gui_3": exe_gui,
            "venv_python_3f24019_cli_5": py_cli,
            "venv_python_3f24019_gui_3": py_gui,
        },
        "openrouter_key_balance": {
            "limit_usd": 1.5,
            "remaining_before_clean_runs_usd": balance_start,
            "remaining_final_usd": balance_final,
            "consumed_since_start_usd": round(1.5 - balance_final, 9),
            "note": "OpenRouter /api/v1/key updates lagged; final reading after delay. Balances include today's prior H-01 and attempt1 OpenRouter calls. `harness spend` cached value did not move after GUI runs (1.499799777 before and after); direct API balance is authoritative.",
            "files": ["spend-before-cli.stdout.txt", "spend-after-cli.stdout.txt",
                      "balance-after-exe-runs.json", "balance-after-cli-3f24019.json",
                      "balance-after-gui-3f24019.json", "balance-final.json"],
        },
        "unmeasured_usage": {
            "count": 3,
            "detail": "3 deferred cases (2 preserved H-01 minimax NIM direct + 1 attempt1 non-isolated minimax NIM direct) report usage_unknown=true, cost=0.0, unknown_cost_reserve=0.0. Actual provider cost was not measured and is not claimed as zero.",
            "ceiling_refusal_count": 1,
            "ceiling_refusal_cost_usd": 0.0,
        },
        "failed_attempts_total": 4,
        "successful_answers_total": 27,
        "test_attempts_total": 31,
    },
    "slow_items_and_causes": [
        {"what": "Live installed service 8765 default config (prior turn)",
         "numbers": "CLI sydney 39.236 s rc=1, empty stdout; GUI runs ~110 s (e0e97a61a580) and ~160 s (af9ba56ab444), both error provider_spend_limit",
         "cause": "Owner ~/.config/harness/jev.env routes simple-answer to TypeSafe (HTTP 402, no credits)",
         "artifacts": "evidence/dot-gaps-8e852d1e/"},
        {"what": "Non-isolated installed runs with direct provider keys (preserved H-01 + attempt1)",
         "numbers": "3 deferred cases ~60 s each: event spans 60.012 s, 60.001 s; attempt1 wall 60.992 s",
         "cause": "panel_pool admitted minimaxai/minimax-m3.1-flash via NIM direct from ~/.config/scmorc keys; call exceeded 60 s deadline and returned usage_unknown:true, unknown_cost_reserve:0.0",
         "artifacts": "preserved-h01/failed_case02_deferred*_events.jsonl, attempts-nonisolated-cli/case02_short-math.*"},
        {"what": "Clean isolated runs (exe entry point and 3f24019 venv python)",
         "numbers": "CLI exe 2.119-3.584 s; GUI exe 2.764-3.558 s (server span 2.13-2.913 s); CLI 3f24019 2.242-5.290 s (slowest: sydney 5.290 s); GUI 3f24019 3.127-4.994 s (slowest: sydney 4.994 s, run span 4.35 s)",
         "cause": "Not slow: single panel entry z-ai/glm-5.3-flash over OpenRouter; delay is provider HTTP round trip (1.19-4.8 s). Pre/post Jev fell back with missing_key (local-heuristic, cost 0.0).",
         "artifacts": "cli/, gui/, cli-3f24019/, gui-3f24019/"},
        {"what": "Installed entry point mismatch",
         "numbers": "harness.exe serves commit abd04bac; checkout-3f24019a venv python serves commit 3f24019",
         "cause": "Console launcher in checkout-3f24019a/.venv/Scripts is byte-identical to checkout-abd04bac's launcher and embeds checkout-abd04bac python path",
         "artifacts": "install-mismatch.txt, install-mismatch/"},
    ],
    "lucas_items": [
        "Installed copy entry point is stale: checkout-3f24019a/.venv/Scripts/harness.exe runs checkout-abd04bac code. Rebuild/reinstall console scripts into the 3f24019a venv (not done here; no install over live copy).",
        "Live 8765 service uses owner ~/.config/harness/jev.env (TypeSafe, HTTP 402 no credits), so default user prompts fail until the owner config/key/provider is changed or credits are added. Not changed here.",
        "MCP surface is RED (0 tools) and supervisor state fresh:False with 142/141 starts/restarts; supervisor health needs owner review. Not changed here.",
        "3 deferred minimax NIM direct calls have usage_unknown=true and unknown_cost_reserve=0.0; ledger cannot bound their cost. Needs decision on unknown-usage reserve policy.",
        "Mid-run GUI capture showed only status 'Starting request...' with no .step-item phases until terminal; phases render at completion. If live phase visibility while running is required, that is a UI/product change.",
        "Evidence commit: evidence/h01-installed-2027-01-02 and evidence/dot-gaps-8e852d1e added; scratch runtime dirs (with session tokens) intentionally not committed.",
    ],
}

(ROOT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

# ---- Markdown ----
L = []
A = L.append
A("# H-01 installed-copy acceptance evidence (2027-01-02)")
A("")
A("Head before: `8e852d1e7874dfb489be1ee39a7370bd001d991b` (branch `cure/merge-cas-event-memory`)")
A("")
A("Installed copy: `C:/Users/SCM/Harness-install/checkout-3f24019a`, version `0.6.0`, declared commit `3f24019`.")
A("")
A("**Important**: the installed console entry point `harness.exe` is a copied launcher bound to `checkout-abd04bac` and serves commit `abd04bac`, not `3f24019`. The installed copy's own `python.exe -m harness` serves commit `3f24019`. Both sets of runs are saved separately. See `install-mismatch.txt`.")
A("")
A("## Gap 1 - Installed GUI")
A("")
for tag, label, d in (("exe_abd04bac", "harness.exe (served commit abd04bac)", "gui"),
                      ("venv_python_3f24019", "python.exe -m harness (served commit 3f24019)", "gui-3f24019")):
    A(f"### {label}")
    A("| Case | Prompt | Run id | Running status captured | First useful output (s) | End of turn wall (s) | Server span (s) | Cost (USD) | Status | Answer |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for r in gui_groups[tag]:
        A(f"| {r['case']:02d} | {r['prompt']} | {r['run_id']} | {r.get('running_status_text')} (PNG+DOM) | {r['first_useful_output_s']} | {r['terminal_wall_s']} | {r['run_span_s']} | {r['cost_usd']} | {r['status']} | {str(r['answer']).replace('|','/')[:120]} |")
    A("")
    A(f"Terminal phases and event sequence are in `{d}/caseNN_*_timing.json`; per-case files: `{d}/caseNN_<slug>_running.png`, `_running_dom.html`, `_terminal.png`, `_terminal_dom.html`, `_events.json`, `_result.json`, `_timing.json`. Summary: `{d}/gui_summary.json`. Server log: `{d}/serve-*.log`. All runs driven in headless Chromium against the isolated server (`CREATE_NO_WINDOW`); running DOM shows spinner + `Starting request...`; `.step-item` phases render at completion.")
    A("")
A("## Gap 2 - Installed CLI (exact printed text saved)")
A("")
for tag, label, d in (("exe_abd04bac", "harness.exe (served commit abd04bac)", "cli"),
                      ("venv_python_3f24019", "python.exe -m harness (served commit 3f24019)", "cli-3f24019")):
    A(f"### {label}")
    A("| Case | Prompt | Wall (s) | First stdout (s) | Cost (USD) | Status | Exact answer printed | stdout file |")
    A("|---|---|---|---|---|---|---|---|")
    for r in cli_groups[tag]:
        A(f"| {r['case']:02d} | {r['prompt']} | {r['wall_s']} | {r['first_stdout_line_s']} | {r['cost_usd']} | {r['status']} | {str(r['answer']).replace('|','/')[:160]} | `{r['stdout_path']}` |")
    A("")
A("## Gap 3 - Exact question: How far is sydney from cairo?")
A("")
A("Tool calls: 0 in every run. Events contain only lifecycle/model/provider HTTP attempt events (no tool or web event types); no web content was used.")
A("")
for label, grp, r, base in (
    ("CLI harness.exe (abd04bac)", "cli", cli_groups["exe_abd04bac"][4], "cli"),
    ("CLI venv python (3f24019)", "cli", cli_groups["venv_python_3f24019"][4], "cli-3f24019"),
    ("GUI harness.exe (abd04bac)", "gui", gui_groups["exe_abd04bac"][1], "gui"),
    ("GUI venv python (3f24019)", "gui", gui_groups["venv_python_3f24019"][1], "gui-3f24019"),
):
    A(f"### {label}")
    A(f"Answer: {r['answer']}")
    A("")
    A(f"Model: `{r['model']}`, cost USD `{r['cost_usd']}`, events: `{r['events_path']}`")
    if grp == "gui":
        A(f"First useful output {r['first_useful_output_s']} s, end of turn {r['terminal_wall_s']} s, server span {r['run_span_s']} s; PNG `{r['running_png']}`, `{r['terminal_png']}`; DOM `{r['running_dom']}`, `{r['terminal_dom']}`.")
    else:
        A(f"Wall {r['wall_s']} s, first stdout {r['first_stdout_line_s']} s; exact stdout `{r['stdout_path']}`; stderr `{r['stderr_path']}`.")
    A("")
A("## Gap 4 - Website / Harness page surface")
A("")
A("- `website/` (abd04bac run): `harness_page_after_runs.png`, `harness_page_after_runs_dom.html`, `harness_page_reloaded.png`, `harness_page_reloaded_dom.html`, `api_runs_after_runs.json`, `api_status_after_runs.json`.")
A("- `website-3f24019/` (3f24019 run): same six files.")
A("- The page shows conversation list, user prompt, agent card with `Execution complete`, intent chip, six phase lines, answer text, model and spend footer. Reloaded page keeps the conversations and last answer.")
A("")
A("## Gap 5 - Per-case timings and cost")
A("")
A("All per-case real numbers are in the tables above and in `summary.json`. Aggregate:")
A("")
for k, v in summary["aggregate"]["breakdown_usd"].items():
    A(f"- {k}: `${v}`")
A(f"- **Reported cost sum: `${known_total}`**")
A(f"- OpenRouter key balance: limit `$1.5`, final remaining `$1.499672096` (consumed today `${summary['aggregate']['openrouter_key_balance']['consumed_since_start_usd']}`; includes all today's OpenRouter calls). Balance readings lagged; `harness spend` cached value did not move after GUI runs.")
A("- Unmeasured usage: 3 deferred calls to minimax NIM direct report `usage_unknown:true`, cost 0.0, reserve 0.0; actual cost unknown (not claimed zero). 1 ceiling refusal: no dispatch, $0.")
A("- Preserved prior H-01: 10 successes $0.000117; 2 deferred unknown attempts; 1 ceiling refusal. Attempt1 (non-isolated): case1 success $0.000022, case2 deferred at 60.992 s (unknown usage). Also preserved in `preserved-h01/` and `attempts-nonisolated-cli/`.")
A("")
A("## Slow items and causes")
A("")
for s in summary["slow_items_and_causes"]:
    A(f"- **{s['what']}**: {s['numbers']} - {s['cause']} (`{s['artifacts']}`)")
A("")
A("## Needs Lucas")
A("")
for x in summary["lucas_items"]:
    A(f"- {x}")
A("")
(ROOT / "summary.md").write_text("\n".join(L), encoding="utf-8")
print("wrote summary.json and summary.md; known_total=", known_total, "balance_final=", balance_final)
