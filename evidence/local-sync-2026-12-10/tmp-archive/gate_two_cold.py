"""Gate Two cold function-verification run (plan c.7362448900).

Five functions, each asserted against its own contract tests rather than a
summary, with the plan's dirty conditions applied literally: any failing
function is dirty and files its failure verbatim, cause and fix item; the run's
exit artifact is the census line, which must account for all five.

This is the cold form of the plan. It dispatches nothing and touches no lane:
the live run waits on the owner's canary, so the functions are verified where a
dispatch would land -- claim records, pin binding, send records, verification
verdicts, and the lane census -- and the verdict is committed with the run.

Usage: python tmp/gate_two_cold.py [--repo <path>] [--sha <head>]
"""

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone

FUNCTIONS = [
    ("claim", "the claim record is the owning receipt for a dispatch",
     ["tests/test_claim_receipt.py"]),
    ("bind", "execution binds to the pinned runtime home, pin named",
     ["tests/test_driver_state_store.py", "tests/test_checkpoint_context_binding.py"]),
    ("send", "a send is attributed to its claim on the lane's own surface",
     ["tests/test_freebuff_send_route.py"]),
    ("verify", "the verdict is read from the lane's surface, not inferred",
     ["tests/test_citation_verify.py"]),
    ("census", "every lane is accounted once: registry bijection held",
     ["tests/test_lane_manifest.py"]),
]


def run(check, repo):
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *check, "-q"],
        cwd=repo, capture_output=True, text=True, timeout=1800,
    )
    tail = (proc.stdout or proc.stderr).strip().splitlines()
    return proc.returncode, tail[-1] if tail else "(no output)"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.getcwd())
    parser.add_argument("--sha", default="")
    args = parser.parse_args()
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"# Gate Two cold function-verification - {started}")
    print(f"# repo {args.repo} sha {args.sha or '(unstated)'}")
    dirty = []
    for name, contract, checks in FUNCTIONS:
        code, last = run(checks, args.repo)
        verdict = "clean" if code == 0 else "DIRTY"
        if code != 0:
            dirty.append((name, last))
        print(f"{name:8s} {verdict:6s} {contract}")
        print(f"         {', '.join(checks)} -> {last}")
    print()
    print(f"census: {len(FUNCTIONS)} functions, {len(FUNCTIONS) - len(dirty)} clean, "
          f"{len(dirty)} dirty")
    for name, failure in dirty:
        print(f"dirty/{name}: {failure} | cause: see the run above | fix item: open")
    return 1 if dirty else 0


if __name__ == "__main__":
    raise SystemExit(main())
