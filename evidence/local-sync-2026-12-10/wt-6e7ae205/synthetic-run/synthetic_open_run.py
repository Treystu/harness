#!/usr/bin/env python3
"""SYNTHETIC end-to-end positive OPEN run for the battery instrument.

Drives scripts/battery_run_opener.py (instrument head 6e7ae205) to its OPEN
verdict entirely on synthetic state:

  * a live synthetic sampler process (sampler_fixture.py) with advancing samples
  * Verification's independent arming record (this lane's filed record)
  * a readiness control plane fixture served over real HTTP on loopback, with a
    real process identity and the canonical control-file path
  * an arming receipt bound to the host's launcher-selected pin

Nothing is launched except the fixtures; no driver process is started, no
scheduled task is touched, no control plane is modified. Every artifact is
labelled SYNTHETIC.
"""
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUTDIR = HERE / "outputs"
CONFIG = HERE / "config"
RECEIPT = HERE / "arming-receipt.json"
VERSATION_TRANSCRIPT = HERE / "open-run-transcript.json"
CONTROL_FILE = "C:/Users/SCM/.harness/driver-watch/control.json"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


armer = load("_armer", ROOT / "scripts" / "arm_battery_instruments.py")
os.environ["BATTERY_SAMPLER_OUTPUT_DIR"] = str(OUTDIR)
os.environ["HARNESS_CONFIG_DIR"] = str(CONFIG)
os.environ["BATTERY_VERIFICATION_ARMING_RECORD"] = str(OUTDIR / "verification-arming-record.json")

sys.path.insert(0, str(ROOT))
from driver_core import process as dc_process  # noqa: E402

OUTDIR.mkdir(parents=True, exist_ok=True)
CONFIG.mkdir(parents=True, exist_ok=True)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def start_sampler():
    """Start the synthetic sampler; it names its own output file after its own PID."""
    before = set(OUTDIR.glob("*-sampler.jsonl"))
    proc = subprocess.Popen([sys.executable, str(HERE / "sampler_fixture.py"), str(OUTDIR), "1.0"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    target = None
    for _ in range(40):
        new = set(OUTDIR.glob("*-sampler.jsonl")) - before
        if new:
            target = sorted(new)[0]
            break
        time.sleep(0.25)
    if target is None:
        raise SystemExit("FIXTURE FAILED: sampler produced no output file")
    time.sleep(2.0)
    return proc, target


def start_readiness():
    token = secrets.token_hex(32)
    identity = {"instance": secrets.token_hex(16), "pid": os.getpid(),
                "process_identity": dc_process.process_identity(os.getpid())}
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    origin = "http://127.0.0.1:%d" % port

    canonical_control = os.path.normcase(os.path.realpath(CONTROL_FILE))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            nonce = self.headers.get("X-Harness-Watch-Nonce", "")
            health = {"identity": identity, "control_file": canonical_control, "state": "ready",
                      "synthetic": True, "checked_at": now_iso()}
            body = json.dumps({"health": health,
                               "proof": hmac.new(token.encode(), b"watch-response:" + nonce.encode()
                                                 + json.dumps(health, sort_keys=True,
                                                              separators=(",", ":")).encode(),
                                                 hashlib.sha256).hexdigest()})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())

    srv = HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (CONFIG / "gui-control.json").write_text(json.dumps({
        "origin": origin, "identity": identity, "synthetic": True}), encoding="utf-8")
    (CONFIG / "desktop_token").write_text(token, encoding="utf-8")
    return srv, origin


def main():
    for stale in OUTDIR.glob("*sampler.jsonl"):
        stale.unlink()
    (OUTDIR / "verification-arming-record.json").unlink(missing_ok=True)

    srv, origin = start_readiness()
    sampler, out_path = start_sampler()

    procs = armer._list_processes()
    chosen = None
    for p in procs:
        if p.get("pid") == sampler.pid:
            chosen = p
            break
    if chosen is None:
        print("FIXTURE FAILED: sampler not visible in process list")
        return 2
    creation = chosen["creation_date"]
    armed_at = now_iso()

    vrec = {"pid": sampler.pid, "output_path": str(out_path), "armed_at": armed_at,
            "head_sha": armer._read_host_pin().get("canonical_pin"),
            "sampler_artifact": out_path.stem, "record_format": "sampler-jsonl-v1",
            "synthetic": True, "filed_by": "Verification (synthetic positive OPEN run)"}
    (OUTDIR / "verification-arming-record.json").write_text(json.dumps(vrec, indent=1), encoding="utf-8")

    armed = armer._find_armed_record(armer._read_sampler_output(out_path))
    r1 = armer._read_sampler_sample(chosen, armed, out_path)
    time.sleep(armer.SAMPLER_INTERVAL_SECONDS + 2)
    r2 = armer._read_sampler_sample(chosen, armed, out_path)

    readiness_ok, readiness_detail = armer.probe_readiness()

    host_pin = armer._read_host_pin()
    receipt = {
        "synthetic": True,
        "note": "SYNTHETIC instrument positive — not a host measurement, no driver state",
        "issued_at": now_iso(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "arming_pid": os.getpid(),
        "pin": host_pin.get("canonical_pin"),
        "instrument_set": {"head_sha": host_pin.get("canonical_pin"),
                           "instrument_head": "6e7ae205"},
        "readiness_client": {"ok": bool(readiness_ok), "detail": readiness_detail},
        "sampler": {
            "ok": True, "pid": sampler.pid, "creation_time": creation,
            "output_path": str(out_path), "verification_record_path": str(OUTDIR / "verification-arming-record.json"),
            "armed_pid": sampler.pid, "armed_at": armed_at,
            "read1": {"sequence": r1.get("sequence"), "timestamp": r1.get("timestamp")},
            "read2": {"sequence": r2.get("sequence"), "timestamp": r2.get("timestamp")},
        },
    }
    RECEIPT.write_text(json.dumps(receipt, indent=1), encoding="utf-8")

    env = dict(os.environ)
    env["HARNESS_CONFIG_DIR"] = str(CONFIG)
    env["BATTERY_SAMPLER_OUTPUT_DIR"] = str(OUTDIR)
    env["BATTERY_VERIFICATION_ARMING_RECORD"] = str(OUTDIR / "verification-arming-record.json")
    started = now_iso()
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "battery_run_opener.py"),
                          "--receipt", str(RECEIPT)],
                         capture_output=True, text=True, env=env, timeout=300)
    finished = now_iso()

    transcript = {
        "synthetic": True, "instrument_head": "6e7ae205", "host_pin": host_pin.get("canonical_pin"),
        "readiness_fixture_origin": origin, "sampler_pid": sampler.pid,
        "opener_argv": ["battery_run_opener.py", "--receipt", str(RECEIPT)],
        "started_at": started, "finished_at": finished,
        "exit_code": res.returncode, "stdout": res.stdout, "stderr": res.stderr,
        "verdict": "OPEN" if res.returncode == 0 and res.stdout.startswith("OPEN:") else "NOT OPEN",
    }
    VERSATION_TRANSCRIPT.write_text(json.dumps(transcript, indent=1), encoding="utf-8")
    print(json.dumps({k: transcript[k] for k in ("verdict", "exit_code", "started_at", "finished_at")}, indent=1))
    print("--- opener stdout ---")
    print(res.stdout)
    print("--- opener stderr ---")
    print(res.stderr)

    sampler.terminate()
    srv.shutdown()
    return 0 if transcript["verdict"] == "OPEN" else 1


if __name__ == "__main__":
    raise SystemExit(main())
