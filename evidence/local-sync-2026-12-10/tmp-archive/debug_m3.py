"""Throwaway: inspect plan-execute failures after M3 wiring."""
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness.cli import _cmd_plan

mock_engine = MagicMock()
mock_engine.apply_edit.return_value = {"status": "ok", "cost": 0.002}
mock_engine.default_task_max_cost = 0.05
opts = SimpleNamespace(
    goal="Refactor auth system", file=["harness/auth.py"],
    frontier_model="fable-5.1", execute=True, parallel=False, max_workers=1,
    max_cost=0.1, keep_going=False, out=None, model=None, max_tokens=None,
    task_max_cost=None, allow_escalation=False, reasoning_effort=None,
    max_rotations=3)
settings = SimpleNamespace(use_free=False, frontier_model=None)

with patch("harness.cli._session", return_value=mock_engine), \
     patch("harness.cli._emit_by_status") as mock_emit:
    _cmd_plan(opts, settings)
res = mock_emit.call_args[0][0]
print("STATUS:", res.get("status"))
for r in res.get("results", []):
    print("NODE:", r)
