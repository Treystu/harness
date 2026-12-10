import json
import os
import time
from pathlib import Path

from harness._http import HttpTransport
from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.errors import HarnessError


MODEL = "openai/gpt-4o-mini"
PROMPT = (
    "How do I make a peanut butter and jelly sandwich? "
    "Give me a concise numbered list."
)


class OnePostTransport:
    """Public transport seam with a hard one-generation fuse."""

    def __init__(self):
        self.inner = HttpTransport()
        self.posts = []

    def get(self, *args, **kwargs):
        return self.inner.get(*args, **kwargs)

    def post(self, url, api_key, payload, *args, **kwargs):
        if self.posts:
            raise HarnessError("baseline one-generation fuse refused a second POST")
        started = time.perf_counter()
        status, response = self.inner.post(url, api_key, payload, *args, **kwargs)
        elapsed = time.perf_counter() - started
        usage = response.get("usage") if isinstance(response, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        choices = response.get("choices") if isinstance(response, dict) else []
        finish = None
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            finish = choices[0].get("finish_reason")
        self.posts.append({
            "status": status,
            "elapsed_s": round(elapsed, 3),
            "wire_model": payload.get("model"),
            "max_tokens": payload.get("max_tokens"),
            "reasoning_sent": "reasoning" in payload,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "cost": usage.get("cost"),
            "cost_estimated": usage.get("cost_estimated", False),
            "finish_reason": finish,
        })
        return status, response


class OutputBudget:
    def remaining_output(self):
        return 256


def main():
    os.environ["HARNESS_JEV_DISABLE"] = "1"
    run_dir = Path("tmp") / ("provider-baseline-pbj-" + str(int(time.time())))
    history_dir = run_dir / "history"
    history_dir.mkdir(parents=True)
    settings = load_settings({
        "use_free": False,
        "allow_escalation": False,
        "max_cost": 0.005,
        "task_max_cost": 0.005,
        "reasoning_effort": "auto",
        "panel": MODEL,
        "panel_pool": MODEL,
        "judge": MODEL,
        "judge_top": MODEL,
        "convergence_model": MODEL,
        "specialist_pool": MODEL,
        "apply_model": MODEL,
        "apply_pool": MODEL,
        "escalation_pool": MODEL,
        "ledger_path": str(run_dir / "ledger.jsonl"),
    })
    transport = OnePostTransport()
    agent = AutonomousAgent(
        settings=settings,
        root_dir=Path.cwd(),
        history_dir=history_dir,
        transport=transport,
    )
    started = time.perf_counter()
    result = agent.run_prompt(
        PROMPT,
        auto_apply=False,
        session_id="pbj-baseline",
        web=False,
        max_tokens=256,
        reasoning_effort="auto",
        token_budget=OutputBudget(),
    )
    elapsed = time.perf_counter() - started
    summary = {
        "commit": "7b0fad695e7b34a82ee519c33eda423b0a6fd409",
        "run_dir": str(run_dir),
        "prompt": PROMPT,
        "intent": result.get("intent"),
        "status": result.get("status"),
        "model": result.get("model"),
        "result_cost": result.get("cost"),
        "wall_s": round(elapsed, 3),
        "provider_posts": len(transport.posts),
        "jev_calls": 0,
        "allow_escalation": settings.allow_escalation,
        "shared_ceiling": settings.max_cost,
        "response": result.get("response"),
        "post": transport.posts[0] if transport.posts else None,
        "history_file": str(history_dir / "pbj-baseline.jsonl"),
        "ledger_file_exists": (run_dir / "ledger.jsonl").exists(),
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
