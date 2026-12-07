#!/usr/bin/env python3
"""Open a battery run — gate on a fresh, valid arming receipt.

This opener performs NO launch. It validates that an arming receipt exists,
is fresh, and records both instruments as live. If any condition fails it
refuses to open the run and exits non-zero.

Usage:
    python scripts/battery_run_opener.py
    python scripts/battery_run_opener.py --receipt PATH
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_RECEIPT = Path("artifacts") / "battery" / "arming-receipt.json"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Open a battery run.")
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT)
    args = parser.parse_args(argv)

    # Delegate freshness + validity to the arming tool's contract.
    import subprocess

    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent / "arm_battery_instruments.py"),
         "--check", "--receipt", str(args.receipt)],
        capture_output=True,
        text=True,
    )
    print(result.stdout.strip())
    if result.returncode != 0:
        print("REFUSED: no fresh, valid arming receipt — run will not open.",
              file=sys.stderr)
        if result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)
        return result.returncode if result.returncode else 3

    # Additional structural check: receipt must name the pinned head.
    try:
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"REFUSED: receipt unreadable: {exc}", file=sys.stderr)
        return 3
    if receipt.get("pin") != "5a692da011b6cf64846cb3ac927dea31255f9da4":
        print("REFUSED: receipt pin does not match preparation pin", file=sys.stderr)
        return 3

    print("OPEN: arming receipt fresh and valid; run may be opened by the owner.")
    print(f"receipt: {args.receipt}")
    # No launch performed.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
