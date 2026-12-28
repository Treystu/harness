"""#1089: the edit -> simple -> decline -> hourglass -> edit routing cycle.

The defect (RSI Epoch 1, Bar 2): a prompt the deterministic classifier
calls "edit", with no workspace selected and no target files discoverable,
enters the edit lane, whose no-workspace fallback (#544) calls the simple
lane; the simple lane cannot accept an edit-intent prompt (its boundary is
conversation-only), so it declines and hands the request back per #805;
the decline router sends it to the hourglass; the hourglass classifies it
"edit" again and dispatches straight back into the edit lane. No leg of
that cycle passed through the #705 handoff budget, so the request recursed
until Python's frame limit -- 246 cycles, 246 offers, zero provider calls.

The cure extends the #705 budget over the cycle's three legs (the edit
lane's simple-lane fallback, the decline router's hourglass routing, the
hourglass's edit dispatch). These tests drive the trigger class in-process
through the server's own dispatch expression, with the model seam patched
and the decline router's Jev predicate armed, and pin:

* the request concludes (an answer, not a defer-loop, not RecursionError);
* ``_handle_edit`` is entered at most twice;
* the budget actually fired (a ``handler_handoff_suppressed`` event);
* the session ledger records at most four ``offer`` events.

An entry-count sentinel caps ``_handle_edit`` entries so that, against the
uncured tree, the test fails fast with the count instead of recursing to
the frame limit in-suite.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness import events as harness_events
from harness.agent import AutonomousAgent
from harness.config import load_settings


# The epoch's fib leg, verbatim: an edit-intent, code-only prompt.
FIB_PROMPT = ("Write a Python function fib(n) that returns the nth "
              "Fibonacci number, with fib(0)=0 and fib(1)=1. "
              "Show the code only.")

_ANSWER = {"choices": [{"message": {"content": (
    "def fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n"
    "        a, b = b, a + b\n    return a")}}],
    "usage": {"cost": 0.0}}

# Past this many edit-lane entries the dispatch is the unbounded cycle,
# not a bounded hand-off chain; the sentinel turns it into a fast failure.
_EDIT_ENTRY_CAP = 12


class _EditEntryCapExceeded(Exception):
    """Raised by the counting wrapper when the cycle runs unbounded."""


def _agent(tmp):
    settings = load_settings()
    settings.jev_api_key = None
    settings.ledger_path = str(Path(tmp) / "ledger.jsonl")
    return AutonomousAgent(settings=settings, root_dir=None,
                           history_dir=Path(tmp))


def _offer_count(tmp):
    path = Path(tmp) / "ledger.jsonl"
    if not path.exists():
        return 0
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("event") == "offer":
            count += 1
    return count


class RoutingCycleTerminationTests(unittest.TestCase):
    def test_edit_prompt_without_workspace_concludes_within_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            entries = {"edit": 0}
            real_handle_edit = agent._handle_edit

            def counting_handle_edit(*args, **kwargs):
                entries["edit"] += 1
                if entries["edit"] > _EDIT_ENTRY_CAP:
                    raise _EditEntryCapExceeded(
                        f"_handle_edit entered {entries['edit']} times")
                return real_handle_edit(*args, **kwargs)

            seen_events = []
            sink = harness_events.add_sink(seen_events.append)
            self.assertIsNotNone(sink)
            try:
                with patch.object(agent, "_handle_edit",
                                  side_effect=counting_handle_edit), \
                     patch.object(agent, "_live_jev_available",
                                  return_value=True), \
                     patch.object(AutonomousAgent, "_auto_escalation_armed",
                                  return_value=False), \
                     patch("harness.conversation_lifecycle.chat_routed",
                           return_value=(200, _ANSWER)), \
                     patch("harness.conversation_lifecycle.governor_for",
                           return_value=(None, MagicMock())):
                    try:
                        res = agent.run_prompt(
                            FIB_PROMPT, session_id="cycle-1089",
                            auto_apply=False, force_conversation=False)
                    except _EditEntryCapExceeded:
                        self.fail(
                            "routing cycle unbounded: _handle_edit entered "
                            f"more than {_EDIT_ENTRY_CAP} times for one "
                            "no-workspace edit prompt (#1089)")
            finally:
                harness_events.remove_sink(sink)
            # Read the ledger while the temp dir still lives: outside the
            # context the file is deleted and the count would read 0
            # vacuously, passing the offer bound untested.
            offers = _offer_count(tmp)

        # The request concluded with the conversation lane's answer --
        # never a defer-loop, never a RecursionError.
        self.assertEqual(res["status"], "ok")
        self.assertIn("def fib", res["response"])
        # One full cycle plus the bounded conclusion, not 246 cycles.
        self.assertLessEqual(entries["edit"], 2)
        # The #705 budget fired on a guarded seam; the cycle did not merely
        # fail to form.
        suppressed = [e for e in seen_events
                      if e.get("type") == "handler_handoff_suppressed"]
        self.assertTrue(suppressed,
                        "expected a handler_handoff_suppressed event")
        self.assertLessEqual(offers, 4)

    def test_handoff_depth_restores_after_the_bounded_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            with patch.object(agent, "_live_jev_available",
                              return_value=True), \
                 patch.object(AutonomousAgent, "_auto_escalation_armed",
                              return_value=False), \
                 patch("harness.conversation_lifecycle.chat_routed",
                       return_value=(200, _ANSWER)), \
                 patch("harness.conversation_lifecycle.governor_for",
                       return_value=(None, MagicMock())):
                res = agent.run_prompt(FIB_PROMPT, session_id="cycle-restore",
                                       auto_apply=False,
                                       force_conversation=False)
        self.assertEqual(res["status"], "ok")
        # The budget is per request: the next request starts at depth zero.
        self.assertEqual(agent._handler_handoff_depth(), 0)
        self.assertFalse(hasattr(agent, "_handler_handoff_depth_value"))


if __name__ == "__main__":
    unittest.main()
