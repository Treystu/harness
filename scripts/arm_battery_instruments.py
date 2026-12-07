#!/usr/bin/env python3
"""Arm the battery instruments: sampler + readiness client.

Second cure: the armer OBSERVES the real instruments and proves liveness
from the instruments' OWN OUTPUT, not observer stamps.

* The sampler is discovered by identity JOIN: the process's PID must match
  the PID in the sampler's own 'armed' record (Verification's arming
  record in the sampler's JSONL output). Multiple unjoined candidates
  cause refusal. No lowest-PID pick.

* Progression is proven from the SAMPLER'S OWN OUTPUT: its emitted
  records' sequence numbers strictly advance between two reads. Observer
  timestamps never count.

* The readiness client is ACTUALLY invoked.

* The receipt binds real instrument PIDs and the actual start pin read
  from the LAUNCHER-SELECTED home (runtime/<control_head_sha[:12]>),
  requiring BOTH control.json head_sha and the runtime home pin record
  present and equal. Refuses on absence/ambiguity/mismatch.

* Transcript written for independent reading.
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
SAMPLER_INTERVAL_SECONDS = 6.0  # must exceed sampler's own interval
SAMPLER_IDENTITY_TOKEN = "sampler"
SAMPLER_OUTPUT_DIR = Path(
    os.environ.get("BATTERY_SAMPLER_OUTPUT_DIR",
                   "C:/Users/SCM/Documents/GitHub/process-watch-work"))


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Host pin: launcher-selected home, both records present and equal.
# ---------------------------------------------------------------------------
def _read_host_pin() -> dict:
    """Read the actual start pin from the host.

    Requires BOTH control.json head_sha AND the launcher-selected home's
    pin record (runtime/<control_head_sha[:12]>/.runtime-pin.json) present
    and equal. Refuses (canonical_pin=None) on absence/ambiguity/mismatch.
    """
    out = {"control_head_sha": None, "runtime_home_sha": None,
           "control_path": None, "runtime_home_path": None,
           "discrepancy": None, "canonical_pin": None}
    control_path = Path("C:/Users/SCM/.harness/driver-watch/control.json")
    if control_path.is_file():
        try:
            data = json.loads(control_path.read_text(encoding="utf-8"))
            out["control_head_sha"] = data.get("head_sha")
            out["control_path"] = str(control_path)
        except (OSError, json.JSONDecodeError):
            pass

    # launcher-selected home: runtime/<control_head_sha[:12]>
    if out["control_head_sha"]:
        home_name = str(out["control_head_sha"])[:12]
        pin_path = (Path("C:/Users/SCM/.harness/driver-watch/runtime")
                    / home_name / ".runtime-pin.json")
        if pin_path.is_file():
            try:
                d = json.loads(pin_path.read_text(encoding="utf-8"))
                out["runtime_home_sha"] = d.get("sha")
                out["runtime_home_path"] = str(pin_path)
            except (OSError, json.JSONDecodeError):
                pass

    # Require both present and equal.
    if not out["control_head_sha"]:
        out["discrepancy"] = "control_head_sha absent"
        return out
    if not out["runtime_home_sha"]:
        out["discrepancy"] = "runtime home pin absent (launcher-selected home)"
        return out
    if out["control_head_sha"] != out["runtime_home_sha"]:
        out["discrepancy"] = ("control_head_sha != runtime_home_sha: "
                              f"{out['control_head_sha']} vs {out['runtime_home_sha']}")
        return out

    out["canonical_pin"] = out["control_head_sha"]
    return out


# ---------------------------------------------------------------------------
# Process enumeration
# ---------------------------------------------------------------------------
def _list_processes() -> list[dict]:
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


# ---------------------------------------------------------------------------
# Sampler output file discovery and reading.
# ---------------------------------------------------------------------------
def _find_sampler_output_files() -> list[Path]:
    if not SAMPLER_OUTPUT_DIR.is_dir():
        return []
    return sorted(SAMPLER_OUTPUT_DIR.glob("*-sampler.jsonl"))


def _read_sampler_output(path: Path) -> list[dict]:
    records = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return records


def _find_armed_record(records: list[dict]) -> dict | None:
    for r in records:
        if isinstance(r, dict) and r.get("type") == "armed":
            return r
    return None


def _find_latest_sample(records: list[dict]) -> dict | None:
    samples = [r for r in records if isinstance(r, dict) and r.get("type") == "sample"]
    if not samples:
        return None
    return max(samples, key=lambda r: (r.get("i") if isinstance(r.get("i"), int) else 0))


# ---------------------------------------------------------------------------
# Discovery by identity JOIN.
# ---------------------------------------------------------------------------
def _discover_sampler(processes: list[dict]):
    """Discover the sampler by identity join.

    Returns (chosen_proc, candidates, armed_record, output_path).
    chosen_proc is None if no valid join (refuse).
    """
    # Candidate processes matching the identity token.
    proc_candidates = []
    for p in processes:
        if "_error" in p:
            continue
        name = str(p.get("name") or "")
        cmd = str(p.get("command_line") or "")
        haystack = (name + " " + cmd).lower()
        if SAMPLER_IDENTITY_TOKEN in haystack:
            proc_candidates.append(p)

    if not proc_candidates:
        return None, [], None, None

    # Read armed records from all sampler output files.
    output_files = _find_sampler_output_files()
    armed_list = []  # list of (path, armed_record)
    for f in output_files:
        records = _read_sampler_output(f)
        armed = _find_armed_record(records)
        if armed is not None and isinstance(armed.get("pid"), int):
            armed_list.append((f, armed))

    if not armed_list:
        return None, proc_candidates, None, None

    # Join: process PID must match an armed record's PID.
    joined = []
    for p in proc_candidates:
        pid = p.get("pid")
        for f, armed in armed_list:
            if armed.get("pid") == pid:
                joined.append((p, f, armed))
                break

    # Refuse if no join or multiple joins (ambiguous).
    if len(joined) != 1:
        return None, proc_candidates, None, None

    chosen_proc, chosen_file, chosen_armed = joined[0]
    return chosen_proc, proc_candidates, chosen_armed, chosen_file


def _read_sampler_sample(proc: dict, armed: dict | None, output_path: Path | None) -> dict:
    """Read one sample from the sampler's OWN OUTPUT.

    Returns a dict with the sampler's own sequence number and timestamp.
    Observer stamps never count.
    """
    if output_path is None:
        return {
            "timestamp": None,
            "sequence": None,
            "sampler_ts": None,
            "alive": False,
            "error": "no sampler output file",
            "output_path": None,
            "armed_pid": armed.get("pid") if armed else None,
        }
    records = _read_sampler_output(output_path)
    latest = _find_latest_sample(records)
    if latest is None:
        return {
            "timestamp": None,
            "sequence": None,
            "sampler_ts": None,
            "alive": False,
            "error": "no sample records in sampler output",
            "output_path": str(output_path),
            "armed_pid": armed.get("pid") if armed else None,
        }
    pid = proc.get("pid")
    alive = False
    try:
        os.kill(int(pid), 0)
        alive = True
    except (OSError, ProcessLookupError, ValueError, TypeError):
        alive = False
    seq = latest.get("i")
    ts = latest.get("ts")
    return {
        "timestamp": ts,       # sampler's own timestamp
        "sequence": seq,       # sampler's own sequence number
        "sampler_ts": ts,
        "alive": alive,
        "pid": pid,
        "output_path": str(output_path),
        "armed_pid": armed.get("pid") if armed else None,
        "error": None,
    }


def probe_sampler():
    """Probe the sampler. Returns (ok, detail, processes, read1, read2,
    output_path, armed)."""
    detail = {"name": "sampler", "ok": False}
    processes = _list_processes()
    if processes and "_error" in processes[0]:
        detail["error"] = processes[0]["_error"]
        detail["processes_scanned"] = 0
        return False, detail, [], None, None, None, None

    detail["processes_scanned"] = len(processes)
    chosen, candidates, armed, output_path = _discover_sampler(processes)

    detail["candidates"] = [
        {"pid": c.get("pid"), "name": c.get("name"),
         "command_line": c.get("command_line"),
         "creation_date": c.get("creation_date")}
        for c in candidates
    ]
    detail["output_files"] = [str(p) for p in _find_sampler_output_files()]
    detail["armed_record"] = armed
    detail["output_path"] = str(output_path) if output_path else None

    if chosen is None:
        detail["error"] = ("no sampler process joined to an armed record "
                           "(identity join failed or ambiguous)")
        return False, detail, processes, None, None, output_path, armed

    detail["pid"] = chosen.get("pid")
    detail["creation_time"] = chosen.get("creation_date")
    detail["name"] = chosen.get("name")
    detail["command_line"] = chosen.get("command_line")
    detail["armed_pid"] = armed.get("pid") if armed else None

    # Read samples from sampler's own output.
    read1 = _read_sampler_sample(chosen, armed, output_path)

    # Wait for sampler to produce a new sample.
    sampler_interval = SAMPLER_INTERVAL_SECONDS
    if isinstance(armed, dict) and isinstance(armed.get("interval_s"), (int, float)):
        sampler_interval = float(armed["interval_s"]) + 1.0
    time.sleep(sampler_interval)

    read2 = _read_sampler_sample(chosen, armed, output_path)

    detail["read1"] = read1
    detail["read2"] = read2
    detail["read1_timestamp"] = read1.get("timestamp")
    detail["read2_timestamp"] = read2.get("timestamp")

    # Prove progression: sampler's sequence strictly advances.
    seq1 = read1.get("sequence")
    seq2 = read2.get("sequence")
    progression = (seq1 is not None and seq2 is not None and seq2 > seq1)
    detail["progression"] = progression

    if not read1.get("alive") or not read2.get("alive"):
        detail["ok"] = False
        detail["error"] = "sampler process not alive across both reads"
        return False, detail, processes, read1, read2, output_path, armed
    if not progression:
        detail["ok"] = False
        detail["error"] = ("sampler sequence did not advance: "
                           f"read1 seq={seq1} read2 seq={seq2}")
        return False, detail, processes, read1, read2, output_path, armed
    # Verify identity join still holds.
    if read1.get("armed_pid") != chosen.get("pid"):
        detail["ok"] = False
        detail["error"] = "sampler pid does not match armed record pid"
        return False, detail, processes, read1, read2, output_path, armed

    detail["ok"] = True
    return True, detail, processes, read1, read2, output_path, armed


def probe_readiness() -> tuple[bool, dict]:
    detail = {"name": "readiness_client", "ok": False,
              "entrypoint": "driver_core.watch_readiness.require_watch_readiness"}
    try:
        from driver_core import watch_readiness as _wr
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
        try:
            json.dumps(detail["return_value"])
        except (TypeError, ValueError):
            detail["return_value"] = repr(detail["return_value"])
        return True, detail
    except Exception as exc:
        detail["ok"] = False
        detail["exception_type"] = type(exc).__name__
        detail["exception_message"] = str(exc)
        detail["exception_repr"] = repr(exc)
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
        "version": 3,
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
    if host_pin is not None and host_pin.get("canonical_pin") is not None:
        if receipt.get("pin") != host_pin.get("canonical_pin"):
            return False, ("arming receipt pin does not match host pin: "
                           f"{receipt.get('pin')} vs {host_pin.get('canonical_pin')}")
    if sampler.get("pid") == receipt.get("arming_pid"):
        return False, "arming receipt sampler pid equals armer pid (self-measurement)"
    # Progression from sampler's own output.
    read1 = sampler.get("read1") or {}
    read2 = sampler.get("read2") or {}
    seq1 = read1.get("sequence")
    seq2 = read2.get("sequence")
    if seq1 is None or seq2 is None:
        return False, "arming receipt missing sampler sequence numbers"
    if not (isinstance(seq2, int) and isinstance(seq1, int) and seq2 > seq1):
        return False, "arming receipt does not record sampler progression"
    if not isinstance(read1.get("timestamp"), str) or not isinstance(
            read2.get("timestamp"), str):
        return False, "arming receipt missing sampler read timestamps"
    if "invoked_at" not in readiness:
        return False, "arming receipt missing readiness invocation time"
    if ("return_value" not in readiness and "exception_repr" not in readiness
            and "exception_type" not in readiness):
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

    sampler_ok, sampler_detail, processes, read1, read2, output_path, armed = probe_sampler()
    readiness_ok, readiness_detail = probe_readiness()

    print(f"sampler: {'LIVE' if sampler_ok else 'DEAD'} "
          f"{sampler_detail.get('error', '')}")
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
                "armed_pid": sampler_detail.get("armed_pid"),
                "output_path": sampler_detail.get("output_path"),
            },
            "armed_record": sampler_detail.get("armed_record"),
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
