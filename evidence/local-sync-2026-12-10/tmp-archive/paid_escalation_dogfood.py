import json
import subprocess
import tempfile
from pathlib import Path

from harness.agent import AutonomousAgent
from harness.config import load_settings, resolve_api_key
from harness.sliding_scale import model_family


class Transport:
    parallel_safe = True

    def __init__(self, settings):
        self.settings = settings
        self.calls = []

    def get(self, url, api_key, timeout=15):
        models = []
        ids = (self.settings.panel_pool + self.settings.apply_pool
               + self.settings.escalation_pool + [self.settings.judge])
        for model in dict.fromkeys(ids):
            models.append({"id": model, "context_length": 32768,
                           "pricing": {"prompt": "0.000001",
                                        "completion": "0.000001"}})
        return {"data": models}

    def post(self, url, api_key, payload, timeout=120):
        model = payload.get("model")
        messages = payload.get("messages") or []
        prompt = "\n".join(str(m.get("content", "")) for m in messages)
        self.calls.append({"model": model, "family": model_family(model),
                           "prompt_head": prompt[:100]})
        if "DIFF_AUTH" in prompt or "authorization" in prompt.lower():
            content = '{"decision":"allow"}'
        elif model in self.settings.escalation_pool:
            content = "value = 2\n"
        else:
            content = ('HARNESS_DEFER: {"reason":"free result deliberately '
                       'vacuous", "remaining_scope":"set value = 2"}')
        return 200, {"choices": [{"message": {"content": content},
                                   "finish_reason": "stop"}],
                     "usage": {"cost": 0.000001}}


def make_repo():
    root = Path(tempfile.mkdtemp(prefix="harness-paid-dogfood-"))
    (root / "target.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "target.py"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=test@example.com",
                    "-c", "user.name=Test", "commit", "-qm", "seed"],
                   cwd=root, check=True)
    return root


def configure(allow_escalation):
    settings = load_settings()
    settings.use_free = True
    settings.allow_escalation = allow_escalation
    settings.max_cost = 0.05
    settings.task_max_cost = 0.05
    settings.escalation_pool = ["paid/family-model"]
    settings.escalation_model = "paid/family-model"
    # Keep this direct dogfood focused on routing and real verification.
    settings.hourglass_confirm = False
    settings.hourglass_require_attestation = False
    settings.default_require_consent = False
    return settings


def run_case(label, allow_escalation):
    key = resolve_api_key()
    assert key, "no real paid key resolved"
    root = make_repo()
    settings = configure(allow_escalation)
    transport = Transport(settings)
    agent = AutonomousAgent(settings=settings, root_dir=root, transport=transport)
    result = agent.run_prompt(
        "edit target.py and change value from 1 to 2",
        auto_apply=True,
        session_id=label,
    )
    content = (root / "target.py").read_text(encoding="utf-8")
    models = [(c["model"], c["family"]) for c in transport.calls]
    rounds = []
    for node_result in result.get("results", []):
        rounds.extend(node_result.get("rounds", []))
    evidence = {k: result.get(k) for k in (
        "escalated_from_defer", "escalated_model", "escalated_from_model",
        "escalation_family", "escalation_rungs", "cost", "status")
                if k in result}
    verify = [r.get("verify") for r in result.get("results", [])]
    outstanding = [r.get("outstanding") for r in result.get("results", [])
                   if "outstanding" in r]
    print(json.dumps({"case": label, "models": models, "rounds": rounds,
                      "envelope": evidence, "file": content,
                      "verification": verify, "spent": result.get("cost"),
                      "outstanding": outstanding}, indent=2))
    return result, content, models


first = run_case("paid-1", True)
second = run_case("paid-2", True)
free = run_case("free-only", False)

for result, content, models in (first, second):
    assert content == "value = 2\n", content
    assert result.get("status") == "ok", result
    assert result.get("escalated_from_defer"), result
    assert result.get("escalated_model") == "paid/family-model", result
    assert any(model == "paid/family-model" for model, _ in models), models
    assert any(family == "paid" for _, family in models), models
    assert any((r.get("phase") == "escalation" and r.get("status") == "ok")
               for node in result.get("results", []) for r in node.get("rounds", []))

free_result, free_content, free_models = free
assert free_content == "value = 1\n", free_content
assert "escalated_from_defer" not in free_result
assert not any(model == "paid/family-model" for model, _ in free_models), free_models
print("PAID ESCALATION DOGFOOD PASSED")
