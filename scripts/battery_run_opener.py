#!/usr/bin/env python3
"""Open a battery run — gate on a fresh, valid arming receipt.

The opener RE-PROVES; it does not trust. At open it re-reads the live
state: sampler still the same PID joined to its armed record with samples
still advancing in the sampler's own output; readiness client re-invoked
with a recorded response; pin still the host's launcher-selected pin;
receipt not expired. Any of these failing -> refuse with a named reason,
exit non-zero. No launch is performed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_RECEIPT = Path("artifacts") / "battery" / "arming-receipt.json"
DEFAULT_TRANSCRIPT = Path("artifacts") / "battery" / "transcript.json"

import importlib.util

_spec = importlib.util.spec_from_file_location(
    "_armer", ROOT / "scripts" / "arm_battery_instruments.py")
_armer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_armer)


def _refuse(reason: str, code: int = 3) -> int:
    print(f"REFUSED: {reason}", file=sys.stderr)
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Open a battery run.")
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT)
    parser.add_argument("--transcript", type=Path, default=DEFAULT_TRANSCRIPT)
    args = parser.parse_args(argv)

    host_pin = _armer._read_host_pin()

    # 1. receipt exists + not expired + structurally valid
    if not args.receipt.is_file():
        return _refuse(f"arming receipt missing: {args.receipt}")
    try:
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _refuse(f"arming receipt unreadable: {exc}")
    if not isinstance(receipt, dict):
        return _refuse("arming receipt is not an object")

    expires_at = receipt.get("expires_at")
    if not isinstance(expires_at, str):
        return _refuse("arming receipt missing expires_at")
    try:
        expiry = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return _refuse("arming receipt has malformed expires_at")
    if datetime.now(timezone.utc) > expiry:
        return _refuse(f"arming receipt expired at {expires_at}")

    sampler = receipt.get("sampler") or {}
    readiness = receipt.get("readiness_client") or {}
    if not (sampler.get("ok") is True and readiness.get("ok") is True):
        return _refuse("arming receipt records an unproven instrument")

    # 2. pin still the host's launcher-selected pin
    if host_pin.get("canonical_pin") is not None:
        if receipt.get("pin") != host_pin.get("canonical_pin"):
            return _refuse(
                f"receipt pin does not match host pin: "
                f"{receipt.get('pin')} vs {host_pin.get('canonical_pin')}")
    if host_pin.get("discrepancy"):
        return _refuse("host pin discrepancy: " + host_pin["discrepancy"])

    # 3. re-discover sampler: identity join must still hold
    processes = _armer._list_processes()
    if processes and "_error" in processes[0]:
        return _refuse("cannot enumerate host processes: " + processes[0]["_error"])
    chosen, _, armed, output_path = _armer._discover_sampler(processes)
    if chosen is None:
        return _refuse("sampler process not joined to armed record at open")
    if chosen.get("pid") != sampler.get("pid"):
        return _refuse(
            f"sampler pid changed: receipt {sampler.get('pid')} vs live {chosen.get('pid')}")
    if chosen.get("creation_date") != sampler.get("creation_time"):
        return _refuse(
            f"sampler creation time changed: receipt {sampler.get('creation_time')} "
            f"vs live {chosen.get('creation_date')}")
    # armed record pid must match
    receipt_armed_pid = (sampler.get("armed_pid") if isinstance(sampler.get("armed_pid"), int)
                         else (sampler.get("chosen") or {}).get("armed_pid"))
    if armed is not None and armed.get("pid") != sampler.get("pid"):
        return _refuse("armed record pid does not match receipt sampler pid")

    # 4. re-read samples from sampler's own output, prove progression
    read1 = _armer._read_sampler_sample(chosen, armed, output_path)
    time.sleep(_armer.SAMPLER_INTERVAL_SECONDS)
    read2 = _armer._read_sampler_sample(chosen, armed, output_path)
    if not (read1.get("alive") and read2.get("alive")):
        return _refuse("sampler not alive across both reads at open")
    seq1 = read1.get("sequence")
    seq2 = read2.get("sequence")
    if seq1 is None or seq2 is None or not (seq2 > seq1):
        return _refuse("sampler sequence did not advance at open "
                       f"(read1={seq1} read2={seq2})")

    # 5. re-invoke readiness client, record response
    try:
        live_readiness = _armer.probe_readiness()
    except Exception as exc:
        live_readiness = (False, {"exception_type": type(exc).__name__,
                                 "exception_message": str(exc)})
    readiness_ok, readiness_detail = live_readiness
    if not readiness_ok:
        return _refuse(
            "readiness client re-invocation failed at open: "
            + (readiness_detail.get("exception_type")
               or readiness_detail.get("error", "unknown")))

    # 6. arming pid must not equal sampler pid
    if sampler.get("pid") == receipt.get("arming_pid"):
        return _refuse("arming receipt sampler pid equals armer pid (self-measurement)")

    # 7. progression recorded in receipt
    r_read1 = sampler.get("read1") or {}
    r_read2 = sampler.get("read2") or {}
    r_seq1 = r_read1.get("sequence")
    r_seq2 = r_read2.get("sequence")
    if r_seq1 is None or r_seq2 is None or not (r_seq2 > r_seq1):
        return _refuse("arming receipt does not record sampler progression")
    if not (isinstance(r_read1.get("timestamp"), str)
            and isinstance(r_read2.get("timestamp"), str)):
        return _refuse("arming receipt missing sampler read timestamps")

    print("OPEN: arming receipt fresh and valid; run may be opened by the owner.")
    print(f"receipt: {args.receipt}")
    print(f"sampler pid: {sampler.get('pid')} (creation {sampler.get('creation_time')})")
    print(f"read1: seq={seq1} ts={read1.get('timestamp')}  "
          f"read2: seq={seq2} ts={read2.get('timestamp')} (progression proven)")
    print(f"readiness re-invoked: {readiness_detail.get('invoked_at')} -> "
          f"{readiness_detail.get('return_value') or readiness_detail.get('exception_type')}")
    print(f"pin: {receipt.get('pin')} (host: {host_pin.get('canonical_pin')})")
    # No launch performed.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
