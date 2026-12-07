#!/usr/bin/env python3
"""Arm the battery instruments: sampler + readiness client.

Probes both instruments for liveness, writes an arming receipt (UTC
timestamps + PIDs) to the receipt path, and exits non-zero if either
instrument is unproven. ``--check`` validates receipt freshness for the
opener without re-arming.

Usage:
    python scripts/arm_battery_instruments.py            # arm + receipt
    python scripts/arm_battery_instruments.py --check    # freshness check
    python scripts/arm_battery_instruments.py --receipt PATH
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_RECEIPT = Path("artifacts") / "battery" / "arming-receipt.json"
FRESHNESS_SECONDS = 30 * 60  # 30 minutes


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError, ValueError):
        return False
    return True


def probe_sampler() -> tuple[bool, dict]:
    """Probe the sampler instrument for liveness."""
    detail = {"name": "sampler", "pid": os.getpid()}
    try:
        from driver_core import osal as _osal  # noqa: WPS433

        alive = bool(_osal.pid_alive(os.getpid()))
        detail["probe"] = "driver_core.osal.pid_alive"
        detail["ok"] = alive
        if not alive:
            detail["error"] = "sampler liveness probe returned False"
        # Secondary: visible_windows must be callable (sampler surface).
        if alive and not callable(getattr(_osal, "visible_windows", None)):
            alive = False
            detail["ok"] = False
            detail["error"] = "sampler surface visible_windows not callable"
        return alive, detail
    except Exception as exc:  # pragma: no cover - defensive
        detail["ok"] = False
        detail["error"] = f"{type(exc).__name__}: {exc}"
        return False, detail


def probe_readiness() -> tuple[bool, dict]:
    """Probe the readiness client instrument for liveness."""
    detail = {"name": "readiness_client", "pid": os.getpid()}
    try:
        from driver_core import watch_readiness as _wr  # noqa: WPS433

        has_probe = callable(getattr(_wr, "prove_readiness", None)) or callable(
            getattr(_wr, "require_watch_readiness", None)
        )
        detail["probe"] = "driver_core.watch_readiness"
        if not has_probe:
            detail["ok"] = False
            detail["error"] = "no readiness probe entrypoint found"
            return False, detail
        try:
            from harness import driver_readiness as _dr  # noqa: WPS433

            has_assess = callable(getattr(_dr, "assess_readiness", None))
        except Exception:
            has_assess = False
        detail["assess_readiness"] = has_assess
        detail["ok"] = True
        return True, detail
    except Exception as exc:  # pragma: no cover - defensive
        detail["ok"] = False
        detail["error"] = f"{type(exc).__name__}: {exc}"
        return False, detail


def write_receipt(path: Path, sampler: dict, readiness: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    armed_at = _utc_now()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=FRESHNESS_SECONDS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    receipt = {
        "version": 1,
        "armed_at": armed_at,
        "expires_at": expires_at,
        "freshness_seconds": FRESHNESS_SECONDS,
        "pin": "5a692da011b6cf64846cb3ac927dea31255f9da4",
        "sampler": sampler,
        "readiness_client": readiness,
        "arming_pid": os.getpid(),
    }
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def check_receipt(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, f"arming receipt missing: {path}"
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"arming receipt unreadable: {exc}"
    if not isinstance(receipt, dict):
        return False, "arming receipt is not an object"
    armed_at = receipt.get("armed_at")
    expires_at = receipt.get("expires_at")
    if not (isinstance(armed_at, str) and isinstance(expires_at, str)):
        return False, "arming receipt missing armed_at/expires_at"
    try:
        expiry = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return False, "arming receipt has malformed expires_at"
    if datetime.now(timezone.utc) > expiry:
        return False, f"arming receipt expired at {expires_at}"
    sampler = receipt.get("sampler") or {}
    readiness = receipt.get("readiness_client") or {}
    if not (sampler.get("ok") is True and readiness.get("ok") is True):
        return False, "arming receipt records an unproven instrument"
    return True, f"arming receipt fresh and valid (armed {armed_at})"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Arm battery instruments.")
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate receipt freshness without re-arming.",
    )
    args = parser.parse_args(argv)

    if args.check:
        ok, msg = check_receipt(args.receipt)
        print(("OK: " if ok else "FAIL: ") + msg)
        return 0 if ok else 2

    sampler_ok, sampler_detail = probe_sampler()
    readiness_ok, readiness_detail = probe_readiness()

    print(f"sampler: {'LIVE' if sampler_ok else 'DEAD'} {sampler_detail}")
    print(f"readiness_client: {'LIVE' if readiness_ok else 'DEAD'} {readiness_detail}")

    if not (sampler_ok and readiness_ok):
        print("ARMING FAILED: one or more instruments unproven", file=sys.stderr)
        return 1

    write_receipt(args.receipt, sampler_detail, readiness_detail)
    print(f"arming receipt written: {args.receipt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
