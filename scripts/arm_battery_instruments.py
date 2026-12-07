#!/usr/bin/env python3
"""Arm the battery instruments: sampler + readiness client.

Third cure (CURE-2 pre-acceptance): identity join anchored in
Verification's INDEPENDENT arming record, not the sampler's own output.

* ANCHOR: discovery joins the live process to Verification's filed arming
  record (PID + output path + arming time, filed by the checker who armed
  it). The sampler's own 'armed' record corroborates but never anchors.

* UNIQUENESS: refuse unless exactly one Verification arming record, exactly
  one joined process, and exactly one sampler output file sharing the armed
  PID. No lowest-PID pick.

* TIME: process creation time must predate arming (creation <= armed_at)
  within freshness; refuses stale records with reused PIDs.

* Progression is proven from the SAMPLER'S OWN OUTPUT: emitted records'
  sequence numbers strictly advance between two reads. Observer timestamps
  never count.

* The readiness client is ACTUALLY invoked.

* The receipt binds real instrument PIDs, the actual start pin read from the
  LAUNCHER-SELECTED home (runtime/<control_head_sha[:12]>), requiring BOTH
  control.json head_sha and the runtime home pin record present and equal.
  Refuses on absence/ambiguity/mismatch.

* Instrument set names the sampler artifact + record format at a named head.

* Transcript written for independent reading.
"""

from __future__ import annotations

import argparse
import json
import os
import re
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
CREATION_CONSISTENCY_SECONDS = 24 * 3600  # process must predate arming within this


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Time parsing helpers.
# ---------------------------------------------------------------------------
def _parse_iso(s) -> datetime | None:
    if not isinstance(s, str):
        return None
    txt = s.strip()
    if txt.endswith("Z") or txt.endswith("z"):
        txt2 = txt[:-1] + "+00:00"
    else:
        txt2 = txt
    try:
        dt = datetime.fromisoformat(txt2)
    except ValueError:
        dt = None
    if dt is None:
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ",
                    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
            try:
                dt = datetime.strptime(s.strip(), fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_cim_date(s) -> datetime | None:
    if not isinstance(s, str):
        return None
    m = re.search(r"/Date\((\d+)\)/", s)
    if not m:
        return None
    try:
        ms = int(m.group(1))
    except ValueError:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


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
        raw = path.read_text(encoding="utf-8-sig")
        for line in raw.splitlines():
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
# Verification's independent arming record (ANCHOR).
# ---------------------------------------------------------------------------
def _find_verification_arming_records() -> list[Path]:
    """Find Verification's filed arming records.

    Either a single explicit path (env BATTERY_VERIFICATION_ARMING_RECORD) or
    a glob in SAMPLER_OUTPUT_DIR and artifacts/battery.
    """
    found: list[Path] = []
    explicit = os.environ.get("BATTERY_VERIFICATION_ARMING_RECORD")
    if explicit:
        p = Path(explicit)
        if p.is_file():
            found.append(p)
        return found
    dirs = [SAMPLER_OUTPUT_DIR, ROOT / "artifacts" / "battery"]
    for d in dirs:
        if d.is_dir():
            for p in sorted(d.glob("verification-arming-record*.json")):
                if p.is_file():
                    found.append(p)
    # dedupe
    seen = set()
    out = []
    for p in found:
        try:
            rp = str(p.resolve())
        except OSError:
            rp = str(p)
        if rp in seen:
            continue
        seen.add(rp)
        out.append(p)
    return out


def _read_verification_arming_record(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("pid"), int):
        return None
    if not isinstance(data.get("output_path"), str):
        return None
    if not isinstance(data.get("armed_at"), str):
        return None
    if _parse_iso(data.get("armed_at")) is None:
        return None
    data["_path"] = str(path)
    return data


def _creation_consistent(proc: dict, vrec: dict) -> tuple[bool, str]:
    creation = _parse_cim_date(proc.get("creation_date"))
    armed = _parse_iso(vrec.get("armed_at"))
    if creation is None:
        return False, "process creation_date unparseable"
    if armed is None:
        return False, "verification armed_at unparseable"
    now = datetime.now(timezone.utc)
    if armed > now + timedelta(seconds=60):
        return False, "verification armed_at is in the future"
    if (now - armed).total_seconds() > FRESHNESS_SECONDS:
        return False, "verification arming record stale (armed_at older than freshness)"
    if creation > armed:
        return False, ("process created after arming (creation-time inconsistency / "
                      "reused or stale PID)")
    if (armed - creation).total_seconds() > CREATION_CONSISTENCY_SECONDS:
        return False, "process creation too far before arming (creation-time inconsistency)"
    return True, "ok"


# ---------------------------------------------------------------------------
# Discovery by identity JOIN anchored in Verification's record.
# ---------------------------------------------------------------------------
def _discover_sampler(processes: list[dict]):
    """Discover the sampler anchored in Verification's arming record.

    Returns (chosen_proc, candidates, verification_record, armed_record,
             output_path, join_error). chosen_proc is None on refusal.
    """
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
        return None, [], None, None, None, "no sampler process candidates"

    # Anchor: Verification's independent arming record.
    vrec_files = _find_verification_arming_records()
    if len(vrec_files) == 0:
        return None, candidates, None, None, None, "no Verification arming record (anchor missing)"
    if len(vrec_files) > 1:
        return None, candidates, None, None, None, "multiple Verification arming records (ambiguous anchor)"

    vrec = _read_verification_arming_record(vrec_files[0])
    if vrec is None:
        return None, candidates, None, None, None, "Verification arming record unreadable/malformed"

    out_path = Path(vrec["output_path"])
    if not out_path.is_file():
        return None, candidates, vrec, None, None, "verification output_path does not exist"

    # Corroboration: sampler's own armed record must match pid.
    sampler_records = _read_sampler_output(out_path)
    armed = _find_armed_record(sampler_records)
    if armed is None:
        return None, candidates, vrec, None, out_path, "sampler armed record missing (corroboration unavailable)"
    if not (isinstance(armed.get("pid"), int) and armed.get("pid") == vrec["pid"]):
        return None, candidates, vrec, armed, out_path, "sampler armed record pid != verification pid (corroboration failed)"

    # Uniqueness among sampler output files: no other file shares the armed pid.
    other_same_pid = []
    for f in _find_sampler_output_files():
        if f == out_path:
            continue
        recs = _read_sampler_output(f)
        a = _find_armed_record(recs)
        if isinstance(a, dict) and a.get("pid") == vrec["pid"]:
            other_same_pid.append(f)
    if other_same_pid:
        return None, candidates, vrec, armed, out_path, "multiple sampler output files share the armed pid (ambiguous)"

    # Join: process PID must match verification pid; exactly one joined.
    joined = [p for p in candidates if p.get("pid") == vrec["pid"]]
    if len(joined) == 0:
        return None, candidates, vrec, armed, out_path, "no live process joined to Verification arming record pid"
    if len(joined) > 1:
        return None, candidates, vrec, armed, out_path, "multiple processes joined to verification pid (ambiguous)"

    chosen = joined[0]

    # Creation-time consistency.
    ok, reason = _creation_consistent(chosen, vrec)
    if not ok:
        return None, candidates, vrec, armed, out_path, reason

    return chosen, candidates, vrec, armed, out_path, None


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
    output_path, armed, vrec, join_error)."""
    detail = {"name": "sampler", "ok": False}
    processes = _list_processes()
    if processes and "_error" in processes[0]:
        detail["error"] = processes[0]["_error"]
        detail["processes_scanned"] = 0
        return False, detail, [], None, None, None, None, None, processes[0]["_error"]

    detail["processes_scanned"] = len(processes)
    chosen, candidates, vrec, armed, output_path, join_error = _discover_sampler(processes)

    detail["candidates"] = [
        {"pid": c.get("pid"), "name": c.get("name"),
         "command_line": c.get("command_line"),
         "creation_date": c.get("creation_date")}
        for c in candidates
    ]
    detail["output_files"] = [str(p) for p in _find_sampler_output_files()]
    detail["verification_records"] = [str(p) for p in _find_verification_arming_records()]
    detail["verification_record"] = vrec
    detail["verification_record_path"] = (vrec.get("_path") if isinstance(vrec, dict) else None)
    detail["armed_record"] = armed
    detail["output_path"] = str(output_path) if output_path else None
    detail["join_error"] = join_error

    if chosen is None:
        detail["error"] = ("no sampler process joined to Verification's arming record: "
                           f"{join_error}")
        return False, detail, processes, None, None, output_path, armed, vrec, join_error

    host_pin = _read_host_pin()
    sampler_artifact = None
    record_format = None
    head_sha = None
    if isinstance(vrec, dict):
        sampler_artifact = vrec.get("sampler_artifact")
        record_format = vrec.get("record_format")
        head_sha = vrec.get("head_sha")
    if sampler_artifact is None:
        sampler_artifact = Path(output_path).stem if output_path else None
    if record_format is None:
        record_format = ("sampler-jsonl-v1" if (output_path and str(output_path).endswith(".jsonl"))
                        else "unknown")
    if head_sha is None:
        head_sha = host_pin.get("canonical_pin")
    # head consistency: if vrec names a head, it must match host pin.
    if (isinstance(vrec, dict) and vrec.get("head_sha") is not None
            and host_pin.get("canonical_pin") is not None
            and vrec.get("head_sha") != host_pin.get("canonical_pin")):
        detail["error"] = ("verification head_sha != host canonical_pin: "
                           f"{vrec.get('head_sha')} vs {host_pin.get('canonical_pin')}")
        return False, detail, processes, None, None, output_path, armed, vrec, detail["error"]

    detail["pid"] = chosen.get("pid")
    detail["creation_time"] = chosen.get("creation_date")
    detail["name"] = chosen.get("name")
    detail["command_line"] = chosen.get("command_line")
    detail["armed_pid"] = (vrec.get("pid") if isinstance(vrec, dict) else None)
    detail["armed_at"] = (vrec.get("armed_at") if isinstance(vrec, dict) else None)
    detail["sampler_artifact"] = sampler_artifact
    detail["record_format"] = record_format
    detail["instrument_head_sha"] = head_sha

    # Read samples from sampler's own output.
    read1 = _read_sampler_sample(chosen, armed, output_path)

    sampler_interval = SAMPLER_INTERVAL_SECONDS
    if isinstance(armed, dict) and isinstance(armed.get("interval_s"), (int, float)):
        sampler_interval = float(armed["interval_s"]) + 1.0
    time.sleep(sampler_interval)

    read2 = _read_sampler_sample(chosen, armed, output_path)

    detail["read1"] = read1
    detail["read2"] = read2
    detail["read1_timestamp"] = read1.get("timestamp")
    detail["read2_timestamp"] = read2.get("timestamp")

    seq1 = read1.get("sequence")
    seq2 = read2.get("sequence")
    progression = (seq1 is not None and seq2 is not None and seq2 > seq1)
    detail["progression"] = progression

    if not read1.get("alive") or not read2.get("alive"):
        detail["ok"] = False
        detail["error"] = "sampler process not alive across both reads"
        return False, detail, processes, read1, read2, output_path, armed, vrec, detail["error"]
    if not progression:
        detail["ok"] = False
        detail["error"] = ("sampler sequence did not advance: "
                           f"read1 seq={seq1} read2 seq={seq2}")
        return False, detail, processes, read1, read2, output_path, armed, vrec, detail["error"]
    if read1.get("armed_pid") != chosen.get("pid"):
        detail["ok"] = False
        detail["error"] = "sampler pid does not match armed record pid"
        return False, detail, processes, read1, read2, output_path, armed, vrec, detail["error"]

    detail["ok"] = True
    return True, detail, processes, read1, read2, output_path, armed, vrec, None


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
    sampler_artifact = sampler.get("sampler_artifact")
    record_format = sampler.get("record_format")
    head_sha = sampler.get("instrument_head_sha")
    instrument_set = {
        "sampler_artifact": sampler_artifact,
        "record_format": record_format,
        "head_sha": head_sha,
        "verification_record_path": sampler.get("verification_record_path"),
        "output_path": sampler.get("output_path"),
    }
    receipt = {
        "version": 4,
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
        "sampler": {
            "pid": sampler.get("pid"),
            "name": sampler.get("name"),
            "command_line": sampler.get("command_line"),
            "creation_time": sampler.get("creation_time"),
            "armed_pid": sampler.get("armed_pid"),
            "armed_at": sampler.get("armed_at"),
            "output_path": sampler.get("output_path"),
            "verification_record_path": sampler.get("verification_record_path"),
            "armed_record": sampler.get("armed_record"),
            "read1": sampler.get("read1"),
            "read2": sampler.get("read2"),
            "progression": sampler.get("progression"),
            "ok": sampler.get("ok"),
        },
        "instrument_set": instrument_set,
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
    if not isinstance(receipt.get("version"), int) or receipt.get("version", 0) < 4:
        return False, "arming receipt version too old (need >=4)"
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
    # output identity present
    if not isinstance(sampler.get("output_path"), str):
        return False, "arming receipt missing sampler output_path (output identity)"
    if not isinstance(sampler.get("verification_record_path"), str):
        return False, "arming receipt missing verification_record_path"
    # instrument set
    iset = receipt.get("instrument_set") or {}
    if not (isinstance(iset.get("sampler_artifact"), str)
            and isinstance(iset.get("record_format"), str)
            and isinstance(iset.get("head_sha"), str)):
        return False, "arming receipt missing instrument set identity"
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

    sampler_ok, sampler_detail, processes, read1, read2, output_path, armed, vrec, join_error = probe_sampler()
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
            "verification_records": sampler_detail.get("verification_records", []),
            "verification_record_path": sampler_detail.get("verification_record_path"),
            "join_error": sampler_detail.get("join_error"),
            "chosen": None if not sampler_detail.get("pid") else {
                "pid": sampler_detail.get("pid"),
                "name": sampler_detail.get("name"),
                "command_line": sampler_detail.get("command_line"),
                "creation_time": sampler_detail.get("creation_time"),
                "armed_pid": sampler_detail.get("armed_pid"),
                "armed_at": sampler_detail.get("armed_at"),
                "output_path": sampler_detail.get("output_path"),
            },
            "armed_record": sampler_detail.get("armed_record"),
            "verification_record": sampler_detail.get("verification_record"),
            "read1": read1,
            "read2": read2,
            "progression": sampler_detail.get("progression"),
            "sampler_artifact": sampler_detail.get("sampler_artifact"),
            "record_format": sampler_detail.get("record_format"),
            "instrument_head_sha": sampler_detail.get("instrument_head_sha"),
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
