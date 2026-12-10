"""Probe the ledger sweeper's failure shape under CPython 3.9.

Replicates tests/test_ledger_sweep_336.py::test_the_timer_thread_sweeps_a_quiet_ledger_without_rotation
and, on failure, prints last_result, the sweeper's fields, and any exception the
thread raised -- so the cause is read, not guessed.
"""

import os
import tempfile
import time
import traceback

from harness import ledger_sweep
from harness.autonomy_ledger import AutonomyLedger


def one(i):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ledger.jsonl")
    state = os.path.join(d, "sweep-state.json")
    led = AutonomyLedger(path)
    for n in range(3):
        led.append("test", {"n": n})
    os.environ["HARNESS_LEDGER_SWEEP_STATE"] = state
    errors = []

    def factory():
        try:
            return AutonomyLedger(path)
        except Exception:
            errors.append(traceback.format_exc())
            raise

    seen = []
    sweeper = ledger_sweep.LedgerSweeper(factory, interval=0.01, on_sweep=seen.append)
    sweeper.start()
    deadline = time.time() + 10
    while time.time() < deadline and not (sweeper.last_result or {}).get("ran"):
        time.sleep(0.01)
    sweeper.stop()
    ok = bool((sweeper.last_result or {}).get("ran"))
    print(f"run {i}: ran={ok} last_result={sweeper.last_result!r} seen={len(seen)} errors={len(errors)}")
    if errors:
        print(errors[0])
    return ok


if __name__ == "__main__":
    results = [one(i) for i in range(10)]
    print("passed", sum(results), "of", len(results))
