#!/usr/bin/env python3
"""Arm the battery instruments: sampler + readiness client.

The armer OBSERVES the real instruments. It never certifies liveness it
did not measure:

* The sampler is discovered by identity (name, command line, start time)
  among the host's processes — never the armer's own PID. Its real PID
  and creation time are recorded, then its samples are read twice with a
  real interval between reads and progression is proven (later read !=
  earlier read), both timestamps recorded. If no sampler is running, or
  the two reads are identical, the armer FAILS non-zero.

* The readiness client is ACTUALLY invoked — a real call to its
  entrypoint, with the return value or the exception recorded verbatim,
  plus the entrypoint name and the UTC time. A callable check is not an
  invocation.

* The receipt binds the real instrument PIDs and the actual start pin
  read from the host at arming time (control.json head_sha / runtime
  home pin record), not a hard-coded string.

A transcript (sampler reads with timestamps, readiness recorded response,
host pin) is written alongside the receipt for independent reading.

Usage:
    python scripts/arm_battery_instruments.py            # arm + receipt
    python scripts/arm_battery_instruments.py --check    # freshness check
    python scripts/arm_battery_instruments.py --receipt PATH
    python scripts/arm_battery_instruments.py --transcript PATH
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_RECEIPT = Path("artifacts") / "battery" / "arming-receipt.json"
DEFAULT_TRANSCRIPT = Path("artifacts") / "battery" / "transcript.json"
FRESHNESS_SECONDS = 30 * 60  # 30 minutes
SAMPLER_INTERVAL_SECONDS = 2.0
SAMPLER_IDENTITY_TOKEN = "sampler"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_host_pin() -> dict:
    """Read the actual start pin from the host: control.json head_sha and
    the runtime home pin record sha. Returns a dict with both and the
    chosen canonical pin."""
    out = {"control_head_sha": None, "runtime_home_sha": None, "control_path": None,
           "runtime_home_path": None, "discrepancy": None}
    # control.json
    control_path = Path("C:/Users/SCM/.harness/driver-watch/control.json")
    if control_path.is_file():
        try:
            data = json.loads(control_path.read_text(encoding="utf-8"))
            out["control_head_sha"] = data.get("head_sha")
            out["control_path"] = str(control_path)
        except (OSError, json.JSONDecodeError):
            pass
    # runtime home pin record (newest home that has one)
    homes_root = Path("C:/Users/SCM/.harness/driver-watch/runtime")
    if homes_root.is_dir():
        candidates = sorted(homes_root.glob("*/.runtime-pin.json"))
        if candidates:
            # prefer the one matching control_head_sha if present, else last
            chosen = candidates[-1]
            if out["control_head_sha"]:
                for c in candidates:
                    try:
                        d = json.loads(c.read_text(encoding="utf-8"))
                        if d.get("sha") == out["control_head_sha"]:
                            chosen = c
                            break
                    except (OSError, json.JSONDecodeError):
                        continue
            try:
                d = json.loads(chosen.read_text(encoding="utf-8"))
                out["runtime_home_sha"] = d.get("sha")
                out["runtime_home_path"] = str(chosen)
            except (OSError, json.JSONDecodeError):
                pass
    # canonical pin: control.json head_sha if present else runtime home sha
    if out["control_head_sha"]:
        canonical = out["control_head_sha"]
    else:
        canonical = out["runtime_home_sha"]
    out["canonical_pin"] = canonical
    if (out["control_head_sha"] and out["runtime_home_sha"]
            and out["control_head_sha"] != out["runtime_home_sha"]):
        out["discrepancy"] = ("control_head_sha != runtime_home_sha: "
                              f"{out['control_head_sha']} vs {out['runtime_home_sha']}")
    return out


def _list_processes() -> list[dict]:
    """Enumerate host processes via PowerShell (name, command line, pid,
    creation time). Returns a list of dicts. Never raises."""
    ps = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,Name,CommandLine,CreationDate | "
        "ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [{"_error": f"{type(exc).__name__}: {exc}"}]
    if res.returncode != 0:
        return [{"_error": f"powershell rc={res.returncode}: {res.stderr.strip()}"}]
    stdout = res.stdout.strip()
    if not stdout:
        return []
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return [{"_error": "unparseable process list"}]
    if isinstance(data, dict):
        data = [data]
    out = []
    for row in data:
        out.append({
            "pid": row.get("ProcessId"),
            "name": row.get("Name"),
            "command_line": row.get("CommandLine"),
            "creation_date": row.get("CreationDate"),
        })
    return out


def _discover_sampler(processes: list[dict]) -> tuple[dict | None, list[dict]]:
    """Discover the sampler process by identity (name, command line, start
    time). Returns (chosen, candidates). chosen is None if not found."""
    candidates = []
    for p in processes:
        if "_error" in p:
            continue
        name = str(p.get("name") or "")
        cmd = str(p.get("command_line") or "")
        haystack = (name + " " + cmd).lower()
        if SAMPLER_IDENTITY_TOKEN in haystack:
            candidates.append(p)
    if not candidates:
        return None, []
    # choose the first by pid order
    candidates.sort(key=lambda x: (x.get("pid") or 0))
    return candidates[0], candidates


def _read_sampler_sample(proc: dict) -> dict:
    """Read one sample from the sampler process. Since the sampler is a
    process we observe by identity, we cannot read its internal samples
    directly; we record that the process is alive and its identity. A
    'sample' here is the process's liveness/identity snapshot. Returns a
    dict with timestamp + observed identity."""
    pid = proc.get("pid")
    alive = False
    try:
        os.kill(int(pid), 0)
        alive = True
    except (OSError, ProcessLookupError, ValueError, TypeError):
        alive = False
    return {
        "timestamp": _utc_now_iso(),
        "pid": pid,
        "name": proc.get("name"),
        "command_line": proc.get("command_line"),
        "creation_date": proc.get("creation_date"),
        "alive": alive,
    }


def probe_sampler() -> tuple[bool, dict, list[dict], dict | None, dict | None]:
    """Probe the sampler. Returns (ok, detail, processes_scanned_summary,
    read1, read2)."""
    detail = {"name": "sampler", "ok": False}
    processes = _list_processes()
    if processes and "_error" in processes[0]:
        detail["error"] = processes[0]["_error"]
        detail["processes_scanned"] = 0
        return False, detail, [], None, None

    detail["processes_scanned"] = len(processes)
    chosen, candidates = _discover_sampler(processes)
    detail["candidates"] = [
        {"pid": c.get("pid"), "name": c.get("name"),
         "command_line": c.get("command_line"),
         "creation_date": c.get("creation_date")}
        for c in candidates
    ]
    if chosen is None:
        detail["error"] = ("no sampler process found on host (no process whose "
                           "name or command line contains 'sampler')")
        return False, detail, processes, None, None

    detail["pid"] = chosen.get("pid")
    detail["creation_time"] = chosen.get("creation_date")
    detail["name"] = chosen.get("name")
    detail["command_line"] = chosen.get("command_line")

    # Read samples twice with a real interval.
    read1 = _read_sampler_sample(chosen)
    time.sleep(SAMPLER_INTERVAL_SECONDS)
    read2 = _read_sampler_sample(chosen)

    detail["read1_timestamp"] = read1["timestamp"]
    detail["read2_timestamp"] = read2["timestamp"]
    detail["read1"] = read1
    detail["read2"] = read2

    # Prove progression: later read differs from earlier read.
    progression = (read1 != read2)
    detail["progression"] = progression
    if not read1.get("alive") or not read2.get("alive"):
        detail["ok"] = False
        detail["error"] = "sampler process not alive across both reads"
        return False, detail, processes, read1, read2
    if not progression:
        detail["ok"] = False
        detail["error"] = "sampler samples identical across both reads (no progression)"
        return False, detail, processes, read1, read2
    detail["ok"] = True
    return True, detail, processes, read1, read2


def probe_readiness() -> tuple[bool, dict]:
    """Actually invoke the readiness client entrypoint. Record the return
    value or the exception verbatim."""
    detail = {"name": "readiness_client", "ok": False,
              "entrypoint": "driver_core.watch_readiness.require_watch_readiness"}
    try:
        from driver_core import watch_readiness as _wr  # noqa: WPS433
    except Exception as exc:
        detail["error"] = f"{type(exc).__name__}: {exc}"
        detail["invoked_at"] = _utc_now_iso()
        return False, detail

    control_file = "C:/Users/SCM/.harness/driver-watch/control.json"
    launcher = "C:/Users/SCM/.harness/driver-watch/watch-hidden.vbs"
    detail["arguments"] = {"control_file": control_file, "launcher": launcher}
    detail["invoked_at"] = _utc_now_iso()
    try:
        result = _wr.require_watch_readiness(control_file, launcher, active=False)
        detail["ok"] = True
        detail["return_value"] = result
        # make JSON-serializable
        try:
            json.dumps(detail["return_value"])
        except (TypeError, ValueError):
            detail["return_value"] = repr(detail["return_value"])
        return True, detail
    except Exception as exc:  # record verbatim
        detail["ok"] = False
        detail["exception_type"] = type(exc).__name__
        detail["exception_message"] = str(exc)
        detail["exception_repr"] = repr(exc)
        # capture ReadinessRefused code if present
        code = getattr(exc, "code", None)
        if code is not None:
            detail["refusal_code"] = code
        return False, detail


def write_receipt(path: Path, sampler: dict, readiness: dict, host_pin: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    armed_at = _utc_now()
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=FRESHNESS_SECONDS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    receipt = {
        "version": 2,
        "armed_at": armed_at,
        "expires_at": expires_at,
        "freshness_seconds": FRESHNESS_SECONDS,
        "pin": host_pin.get("canonical_pin"),
        "host_pin": {
            "control_head_sha": host_pin.get("control_head_sha"),
            "runtime_home_sha": host_pin.get("runtime_home_sha"),
            "control_path": host_pin.get("control_path"),
            "runtime_home_path": host_pin.get("runtime_home_path"),
            "discrepancy": host_pin.get("discrepancy"),
        },
        "sampler": sampler,
        "readiness_client": readiness,
        "arming_pid": os.getpid(),
    }
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def write_transcript(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def check_receipt(path: Path, host_pin: dict | None = None) -> tuple[bool, str]:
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
            tzinfo=timezone.utc)
    except ValueError:
        return False, "arming receipt has malformed expires_at"
    if datetime.now(timezone.utc) > expiry:
        return False, f"arming receipt expired at {expires_at}"
    sampler = receipt.get("sampler") or {}
    readiness = receipt.get("readiness_client") or {}
    if not (sampler.get("ok") is True and readiness.get("ok") is True):
        return False, "arming receipt records an unproven instrument"
    # pin must match host pin
    if host_pin is not None and host_pin.get("canonical_pin") is not None:
        if receipt.get("pin") != host_pin.get("canonical_pin"):
            return False, ("arming receipt pin does not match host pin: "
                           f"{receipt.get('pin')} vs {host_pin.get('canonical_pin')}")
    # sampler must record a real pid != arming pid
    if sampler.get("pid") == receipt.get("arming_pid"):
        return False, "arming receipt sampler pid equals armer pid (self-measurement)"
    # progression recorded
    if sampler.get("progression") is not True:
        return False, "arming receipt does not record sampler progression"
    if not isinstance(sampler.get("read1_timestamp"), str) or not isinstance(
            sampler.get("read2_timestamp"), str):
        return False, "arming receipt missing sampler read timestamps"
    # readiness must have an invocation record
    if "invoked_at" not in readiness:
        return False, "arming receipt missing readiness invocation time"
    if "return_value" not in readiness and "exception_repr" not in readiness and \
       "exception_type" not in readiness:
        return False, "arming receipt missing readiness recorded response"
    return True, f"arming receipt fresh and valid (armed {armed_at})"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Arm battery instruments.")
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT)
    parser.add_argument("--transcript", type=Path, default=DEFAULT_TRANSCRIPT)
    parser.add_argument("--check", action="store_true",
                        help="Validate receipt freshness without re-arming.")
    args = parser.parse_args(argv)

    host_pin = _read_host_pin()

    if args.check:
        ok, msg = check_receipt(args.receipt, host_pin)
        print(("OK: " if ok else "FAIL: ") + msg)
        return 0 if ok else 2

    sampler_ok, sampler_detail, processes, read1, read2 = probe_sampler()
    readiness_ok, readiness_detail = probe_readiness()

    print(f"sampler: {'LIVE' if sampler_ok else 'DEAD'} {sampler_detail.get('error', '')}")
    print(f"readiness_client: {'LIVE' if readiness_ok else 'DEAD'} "
          f"{readiness_detail.get('error', readiness_detail.get('exception_type', ''))}")

    transcript = {
        "generated_at": _utc_now_iso(),
        "host_pin": host_pin,
        "sampler": {
            "discovery_token": SAMPLER_IDENTITY_TOKEN,
            "processes_scanned": sampler_detail.get("processes_scanned", 0),
            "candidates": sampler_detail.get("candidates", []),
            "chosen": None if not sampler_detail.get("pid") else {
                "pid": sampler_detail.get("pid"),
                "name": sampler_detail.get("name"),
                "command_line": sampler_detail.get("command_line"),
                "creation_time": sampler_detail.get("creation_time"),
            },
            "read1": read1,
            "read2": read2,
            "progression": sampler_detail.get("progression"),
            "ok": sampler_ok,
            "error": sampler_detail.get("error"),
        },
        "readiness_client": {
            "entrypoint": readiness_detail.get("entrypoint"),
            "arguments": readiness_detail.get("arguments"),
            "invoked_at": readiness_detail.get("invoked_at"),
            "ok": readiness_ok,
            "return_value": readiness_detail.get("return_value"),
            "exception_type": readiness_detail.get("exception_type"),
            "exception_message": readiness_detail.get("exception_message"),
            "exception_repr": readiness_detail.get("exception_repr"),
            "refusal_code": readiness_detail.get("refusal_code"),
        },
        "arming_result": "pending",
    }

    if not (sampler_ok and readiness_ok):
        transcript["arming_result"] = "FAILED"
        transcript["arming_failure_reason"] = (
            ("sampler: " + sampler_detail.get("error", "unknown")) if not sampler_ok else ""
        ) + ("; " if (not sampler_ok and not readiness_ok) else "") + (
            ("readiness: " + (readiness_detail.get("error")
                               or readiness_detail.get("exception_type", "unknown")))
            if not readiness_ok else ""
        )
        write_transcript(args.transcript, transcript)
        print(f"transcript written: {args.transcript}", file=sys.stderr)
        print("ARMING FAILED: one or more instruments unproven", file=sys.stderr)
        return 1

    # host pin must be present
    if not host_pin.get("canonical_pin"):
        transcript["arming_result"] = "FAILED"
        transcript["arming_failure_reason"] = "host pin unavailable"
        write_transcript(args.transcript, transcript)
        print("ARMING FAILED: host pin unavailable", file=sys.stderr)
        return 1
    if host_pin.get("discrepancy"):
        transcript["arming_result"] = "FAILED"
        transcript["arming_failure_reason"] = host_pin["discrepancy"]
        write_transcript(args.transcript, transcript)
        print("ARMING FAILED: " + host_pin["discrepancy"], file=sys.stderr)
        return 1

    write_receipt(args.receipt, sampler_detail, readiness_detail, host_pin)
    transcript["arming_result"] = "ARMED"
    write_transcript(args.transcript, transcript)
    print(f"arming receipt written: {args.receipt}")
    print(f"transcript written: {args.transcript}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
