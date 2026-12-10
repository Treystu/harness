"""Replicate the failing MCP parallel-isolated test EXACTLY (no compose_plan
patch) and print the node errors."""
import json
import pathlib
import sys
from unittest.mock import MagicMock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.mcp import McpServer  # noqa: E402


def fake_apply(**kwargs):
    runner = kwargs.get("task_runner")
    if runner is not None:
        runner("git status --porcelain")
    return {"status": "ok", "cost": 0.001}


mock_gov = MagicMock()
mock_gov.spent = 0.0
mock_gov.max_cost = 1.0
mock_ledger = MagicMock()
mock_ledger.participation_report.return_value = {}
mock_router = MagicMock()
mock_router.judge = "judge-model"
mock_router.panel_pool = ["m1"]
mock_engine = MagicMock()
mock_engine.reasoning_token_budget = 0.4
mock_engine.reasoning_effort = "auto"
mock_engine.apply_edit.side_effect = fake_apply

server = McpServer(transport=MagicMock(), api_key="key", governor=mock_gov,
                   ledger=mock_ledger, router=mock_router, engine=mock_engine,
                   allow_write=True, allow_verify=True)
res = server._invoke("plan_and_execute", {
    "goal": "Update the modules", "file": ["iso_c.py", "iso_d.py"],
    "execute": True, "allow_write": True, "parallel": True,
    "confirm": False})
print(json.dumps({k: v for k, v in res.items() if k != "dag"},
                 indent=2, default=str)[:2500])
