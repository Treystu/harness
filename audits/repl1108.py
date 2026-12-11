"""#1108 replication at pin b1aacf53 — zero real spend (fake transport only)."""
import json, os, sys, tempfile, threading

sys.path.insert(0, os.getcwd())

GEMINI = "google/gemini-3.8-flash"
RESULTS = {}

# ---------- Part A: default GUI-session settings composition ----------
cfgdir = "/tmp/h1108cfg"
pass  # HARNESS_CONFIG_DIR set by the shell before interpreter start

from harness.config import load_settings  # noqa: E402

s = load_settings()
RESULTS["A_default_use_free"] = s.use_free
RESULTS["A_allow_escalation"] = s.allow_escalation
RESULTS["A_max_cost"] = s.max_cost
RESULTS["A_task_max_cost"] = s.task_max_cost
RESULTS["A_max_panelists"] = s.max_panelists
RESULTS["A_judge"] = s.judge
RESULTS["A_panel_pool"] = list(s.panel_pool)
RESULTS["A_gemini_index_in_panel_pool"] = (
    list(s.panel_pool).index(GEMINI) if GEMINI in s.panel_pool else None)
RESULTS["A_apply_pool_has_gemini"] = GEMINI in list(s.apply_pool)
RESULTS["A_escalation_pool"] = list(s.escalation_pool)

s2 = load_settings(overrides={"use_free": False})
RESULTS["A_paid_panel_pool"] = list(s2.panel_pool)
RESULTS["A_paid_gemini_index"] = (
    list(s2.panel_pool).index(GEMINI) if GEMINI in s2.panel_pool else None)

# ---------- Part C: hourglass answer-ladder composition (pure logic) ----------
ladder = []
for source in (s.panel_pool, (s.judge,), (s.convergence_model,), s.escalation_pool):
    for model in source:
        if model and model not in ladder:
            ladder.append(model)
RESULTS["C_hourglass_ladder"] = ladder
RESULTS["C_gemini_index_in_ladder"] = ladder.index(GEMINI) if GEMINI in ladder else None

# ---------- Part D: price census at the pin ----------
from harness.routing_table import (  # noqa: E402
    SNAPSHOT_PRICE_TABLE, check_tier_snapshot_freshness, classify_model_tier)
from harness.dynamic_allocation import resolve_model_spec  # noqa: E402

RESULTS["D_snapshot_entry"] = SNAPSHOT_PRICE_TABLE.get(GEMINI)
RESULTS["D_freshness"] = check_tier_snapshot_freshness()
RESULTS["D_classify_model_tier"] = classify_model_tier(GEMINI)
spec = resolve_model_spec(GEMINI)
RESULTS["D_dynamic_spec"] = {
    "input_per_million": spec.input_cost_per_million,
    "output_per_million": spec.output_cost_per_million}
snap = SNAPSHOT_PRICE_TABLE[GEMINI]
base = SNAPSHOT_PRICE_TABLE["deepseek/deepseek-v4.1-flash"]
RESULTS["D_snapshot_multipliers_vs_1x"] = {
    "prompt": round(snap["prompt_per_token"] / base["prompt_per_token"], 2),
    "completion": round(snap["completion_per_token"] / base["completion_per_token"], 2)}
RESULTS["D_dynamic_multipliers_vs_1x"] = {
    "prompt": round(spec.input_cost_per_million / 0.14, 2),
    "completion": round(spec.output_cost_per_million / 0.28, 2)}

# ---------- Part B: panel dispatch, fake transport ----------
# Imported only now: tests/__init__ re-pins HARNESS_CONFIG_DIR to a test home,
# which would change the settings composition measured above.
from tests._fake import m, comp  # noqa: E402

from harness.panel import panel_judge  # noqa: E402
from harness.spend import SpendGovernor  # noqa: E402
from harness.ledger import AutonomyLedger  # noqa: E402

POOL = list(s.panel_pool)
JUDGE = s.judge
PRICES = {  # per-token strings, live-catalog class (2026-12-08 capture)
    GEMINI: ("0.000000825", "0.000004125"),
}


class ModelAwareFake:
    """Fails every panel vote except Gemini's; answers judge synthesis."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.key = {"label": "sk-or-v1-test", "limit": 1.0,
                    "limit_remaining": 0.99, "limit_reset": "daily"}
        self.models = []
        for mid in POOL + [JUDGE]:
            p, c = PRICES.get(mid, ("0", "0") if mid.endswith(":free")
                              or mid == "openrouter/free" else ("0.0000001", "0.0000002"))
            self.models.append(m(mid, prompt=p, completion=c))

    def get(self, url, api_key, timeout=15):
        with self.lock:
            self.calls.append(("GET", url))
        if url.endswith("/models"):
            return {"data": self.models}
        if url.endswith("/key"):
            return {"data": self.key}
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url, api_key, payload, timeout=45):
        model = payload.get("model")
        content = ""
        try:
            content = payload["messages"][-1]["content"]
        except Exception:
            pass
        with self.lock:
            self.calls.append(("POST", model))
        if "independent models were asked the same question" in content:
            return 200, comp(json.dumps(
                {"verdict": "agree", "agreement": "high", "confidence": 0.9,
                 "disagreements": [], "defer": False}), cost=0.0)
        base = str(model or "").split(":floor")[0].split(":free")[0]
        if base == GEMINI:
            return 200, comp("gemini vote: the premium seat answered",
                             cost=0.004885)
        return 500, {"error": {"message": "simulated provider failure"}}


fake = ModelAwareFake()
gov = SpendGovernor(fake, "sk-test", max_cost=1.00)
leddir = tempfile.mkdtemp(prefix="h1108-led-")
ledger = AutonomyLedger(os.path.join(leddir, "ledger.jsonl"))
ledger.ensure_offered_task_id("repl-1108", source="replication")
result = panel_judge(transport=fake, api_key="sk-test", governor=gov,
                     prompt="Replication question: should this change ship?",
                     panel=POOL, judge=JUDGE, max_panelists=s.max_panelists,
                     ledger=ledger, task_id="repl-1108",
                     free_tier=bool(s.use_free))
dispatched = [c[1] for c in fake.calls if c[0] == "POST"]
RESULTS["B_dispatched_models_in_order"] = dispatched
RESULTS["B_gemini_dispatched"] = GEMINI in dispatched
RESULTS["B_panel_results_models"] = [r["model"] for r in result["panel_results"]]
RESULTS["B_panel_failures_count"] = len(result.get("panel_failures") or [])
RESULTS["B_governor_spent"] = gov.spent
rows = [e for e in ledger.entries() if e.get("event") == "model_result"
        and e.get("model") == GEMINI]
RESULTS["B_gemini_ledger_rows"] = rows
RESULTS["B_gemini_row_keys"] = sorted(rows[0].keys()) if rows else []
RESULTS["B_row_has_multiplier"] = any("multiplier" in r for r in rows)
RESULTS["B_row_has_receipt"] = any("receipt" in r for r in rows)
RESULTS["B_row_has_approver"] = any("approver" in r or "approved_by" in r
                                   for r in rows)

print(json.dumps(RESULTS, indent=1, default=str))
