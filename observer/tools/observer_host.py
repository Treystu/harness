#!/usr/bin/env python3
"""Console-independent host for read-only observers (FB-REQ 29 / #1075).

The 01:02Z lesson: work whose life is a console window dies with that window.
This host starts an observer DETACHED from every console (no console attached,
parent launcher exits), and keeps a recognised per-instance ownership record so
a later reader can say who owns a process, from what commission, and whether it
ended cleanly or was INTERRUPTED.

Three rules, enforced here:
  1. Every instance carries pid + process creation time + owning task, plus
     durable launch provenance (started_by, commission, authority, argv).
     Creation time is the identity: pid alone is not, because Windows reuses
     pids.
  2. A duplicate start of the same surface is refused, and so is a start with
     no attributed provenance. Refusals are named, never silent.
  3. A process that is gone with a terminal halt receipt is STOPPED_CLEAN.
     A process that is gone with NO receipt is INTERRUPTED. Liveness is never
     inferred from a stale record.

The registry is local state; `mirror` publishes it (and every halt receipt) to
the evidence branch, so a remote seat can read ownership without the laptop.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

SCHEMA = "harness.observer.registry/v1"
HOST_VERSION = "1.0.0"
DEFAULT_REPO = "treystu/harness"
DEFAULT_BRANCH = "evidence/live-observer"
CREATE_DETACHED = 0x00000008          # DETACHED_PROCESS
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z")


def state_dir() -> str:
    return os.environ.get("OBSERVER_HOST_DIR") or os.path.join(
        tempfile.gettempdir(), "harness-live-observer")


def registry_path() -> str:
    return os.path.join(state_dir(), "registry.json")


def load_registry() -> dict:
    p = registry_path()
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                reg = json.load(f)
            if isinstance(reg, dict) and isinstance(reg.get("instances"), list):
                return reg
        except (OSError, json.JSONDecodeError):
            pass
    return {"schema": SCHEMA, "host_version": HOST_VERSION,
            "host": socket.gethostname(), "instances": []}


def save_registry(reg: dict) -> None:
    os.makedirs(state_dir(), exist_ok=True)
    reg["updated_utc"] = iso(utcnow())
    tmp = registry_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2, sort_keys=True)
    os.replace(tmp, registry_path())


def receipt_path(instance_id: str) -> str:
    return os.path.join(state_dir(), "halt-receipts", f"{instance_id}.json")


def process_identity(pid: int) -> dict | None:
    ps = ("Get-CimInstance Win32_Process -Filter \"ProcessId=%d\" | "
          "Select-Object ProcessId,ParentProcessId,CreationDate,Name,"
          "CommandLine | ConvertTo-Json -Compress" % pid)
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    out = out.strip()
    if not out:
        return None
    try:
        rec = json.loads(out)
    except json.JSONDecodeError:
        return None
    if isinstance(rec, list):
        rec = rec[0] if rec else {}
    created = rec.get("CreationDate")
    if isinstance(created, str):
        m = re.search(r"/Date\((\d+)\)/", created)
        if m:
            created = iso(datetime.fromtimestamp(int(m.group(1)) / 1000,
                                                 timezone.utc))
        elif created.endswith("Z") or "+" in created[10:]:
            try:
                created = iso(datetime.fromisoformat(
                    created.replace("Z", "+00:00")))
            except ValueError:
                pass
    return {"pid": rec.get("ProcessId"), "parent_pid": rec.get("ParentProcessId"),
            "creation_utc": created, "name": rec.get("Name"),
            "command_line": rec.get("CommandLine")}


def classify(entry: dict) -> dict:
    """RUNNING / STOPPED_CLEAN / INTERRUPTED / STALE_RECORD, never guessed."""
    pid = entry.get("pid")
    live = process_identity(pid) if pid else None
    same_instance = bool(live) and str(live.get("creation_utc")) == str(
        entry.get("creation_utc"))
    receipt = entry.get("halt_receipt")
    has_receipt = bool(receipt) and os.path.isfile(receipt_path(entry["instance_id"]))
    if same_instance:
        state = "RUNNING"
    elif live and not entry.get("creation_utc"):
        state = "RUNNING"        # identity incomplete: never read as a free slot
    elif live and not same_instance:
        state = "STALE_RECORD"   # pid reused by a different process
    elif has_receipt:
        state = "STOPPED_CLEAN"
    else:
        state = "INTERRUPTED"
    return {"instance_id": entry["instance_id"], "surface": entry["surface"],
            "state": state, "pid": pid,
            "creation_utc": entry.get("creation_utc"),
            "owning_task": entry.get("owning_task"),
            "provenance": entry.get("provenance"),
            "halt_receipt": receipt if has_receipt else None,
            "started_utc": (entry.get("provenance") or {}).get("started_utc")}


def console_attached(pid: int) -> int | None:
    """A process with no console window cannot be killed by closing one."""
    ps = ("$s = Get-Process -Id %d -ErrorAction SilentlyContinue; "
          "if ($s) { $s.MainWindowHandle.ToInt64() } else { -1 }" % pid)
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
        return int(out.strip() or -1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def cmd_start(args) -> int:
    if not args.started_by or not args.commission:
        print("REFUSED: unattributed start - --started-by and --commission are "
              "required (FB-REQ 29 rule 2)", file=sys.stderr)
        return 3
    reg = load_registry()
    for entry in reg["instances"]:
        if entry.get("surface") != args.surface:
            continue
        v = classify(entry)
        if v["state"] == "RUNNING":
            print(f"REFUSED: duplicate start - surface {args.surface} already "
                  f"owned by pid {v['pid']} (created {v['creation_utc']}, task "
                  f"'{v['owning_task']}')", file=sys.stderr)
            return 4
    py = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(py):
        py = sys.executable
    log_dir = os.path.join(state_dir(), "logs")
    os.makedirs(log_dir, exist_ok=True)
    out_path = os.path.join(log_dir, f"{args.surface}-{int(time.time())}.log")
    out = open(out_path, "ab")
    env = dict(os.environ)
    env["OBSERVER_INSTANCE_TASK"] = args.task
    proc = subprocess.Popen(
        [py] + args.command, cwd=os.getcwd(),
        stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True,
        creationflags=CREATE_DETACHED | CREATE_NEW_PROCESS_GROUP |
        CREATE_NO_WINDOW, env=env)
    ident = {}
    for _ in range(20):            # creation time is the identity: wait for it
        time.sleep(0.5)
        ident = process_identity(proc.pid) or {}
        if ident.get("creation_utc"):
            break
        if proc.poll() is not None:
            break
    entry = {
        "instance_id": str(uuid.uuid4()),
        "surface": args.surface,
        "pid": proc.pid,
        "creation_utc": ident.get("creation_utc"),
        "owning_task": args.task,
        "provenance": {
            "started_by": args.started_by,
            "commission": args.commission,
            "authority": args.authority,
            "started_utc": iso(utcnow()),
            "launcher_pid": os.getpid(),
            "launcher_host": socket.gethostname(),
            "argv": args.command,
            "log": out_path,
            "hosting": "detached (DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP|"
                       "CREATE_NO_WINDOW); no console attached",
        },
        "halt_receipt": None,
    }
    reg["instances"].append(entry)
    save_registry(reg)
    print(f"started {args.surface} pid={proc.pid} "
          f"creation_utc={ident.get('creation_utc')} "
          f"instance={entry['instance_id']} main_window={console_attached(proc.pid)}")
    return 0


def cmd_stop(args) -> int:
    reg = load_registry()
    hits = [e for e in reg["instances"]
            if e.get("surface") == args.surface and
            classify(e)["state"] == "RUNNING"]
    if not hits:
        print(f"REFUSED: no RUNNING instance owns surface {args.surface}",
              file=sys.stderr)
        return 4
    entry = hits[-1]
    pid = entry["pid"]
    receipt = {
        "schema": "harness.observer.halt/v1",
        "instance_id": entry["instance_id"],
        "surface": entry["surface"],
        "pid": pid,
        "creation_utc": entry["creation_utc"],
        "halted_utc": iso(utcnow()),
        "actor": args.actor,
        "reason": args.reason,
        "terminal": True,
        "verdict": "STOPPED_CLEAN",
        "note": ("a process gone with this receipt is STOPPED_CLEAN; gone "
                 "without one is INTERRUPTED"),
    }
    os.makedirs(os.path.dirname(receipt_path(entry["instance_id"])),
                exist_ok=True)
    with open(receipt_path(entry["instance_id"]), "w", encoding="utf-8") as f:
        json.dump(receipt, f, indent=2, sort_keys=True)
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                   capture_output=True, text=True, timeout=30)
    entry["halt_receipt"] = receipt_path(entry["instance_id"])
    save_registry(reg)
    print(f"halted {entry['surface']} pid={pid} with terminal receipt "
          f"{receipt_path(entry['instance_id'])}")
    return 0


def cmd_list(args) -> int:
    reg = load_registry()
    rows = [classify(e) for e in reg["instances"]]
    for r in rows:
        print(f"{r['surface']:<28} {r['state']:<14} pid={r['pid']} "
              f"created={r['creation_utc']} task={r['owning_task']!r} "
              f"by={(r['provenance'] or {}).get('started_by')}")
        print(f"   commission={(r['provenance'] or {}).get('commission')} "
              f"receipt={r['halt_receipt']}")
    if args.json:
        print(json.dumps({"schema": SCHEMA, "rows": rows}, indent=2))
    return 0


def gh(args_: list[str], body: dict | None = None) -> tuple[int, str, str]:
    p = subprocess.run(["gh"] + args_, capture_output=True, text=True,
                       timeout=90, input=(json.dumps(body) if body else None))
    return p.returncode, p.stdout, p.stderr


def put(repo: str, branch: str, path: str, obj: dict, message: str) -> bool:
    body = {"message": message, "branch": branch,
            "content": base64.b64encode(
                (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode()).decode()}
    code, out, _ = gh(["api", f"repos/{repo}/contents/{path}?ref={branch}"])
    if code == 0 and out.strip():
        try:
            meta = json.loads(out)
            if isinstance(meta, dict) and meta.get("sha"):
                body["sha"] = meta["sha"]
        except json.JSONDecodeError:
            pass
    code, out, err = gh(["api", "-X", "PUT",
                         f"repos/{repo}/contents/{path}", "--input", "-"], body)
    if code != 0:
        print(f"publish FAILED {path}: {err.strip()[:200]}", file=sys.stderr)
        return False
    return True


def cmd_mirror(args) -> int:
    reg = load_registry()
    doc = dict(reg)
    doc["host_version"] = HOST_VERSION
    doc["surfaces"] = [classify(e) for e in reg["instances"]]
    okr = put(args.repo, args.branch, "observer/registry/instances.json", doc,
              f"observer: registry mirror {iso(utcnow())}")
    oks = []
    for entry in reg["instances"]:
        p = receipt_path(entry["instance_id"])
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            oks.append(put(args.repo, args.branch,
                           f"observer/registry/halt-receipts/"
                           f"{entry['instance_id']}.json", rec,
                           "observer: halt receipt mirror"))
    print("registry mirrored:", okr, "receipts mirrored:", oks)
    return 0 if okr else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("start", help="start a surface detached, with ownership")
    p.add_argument("--surface", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--commission", default="")
    p.add_argument("--started-by", default="")
    p.add_argument("--authority", default="")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="halt a surface and write a terminal receipt")
    p.add_argument("--surface", required=True)
    p.add_argument("--actor", default="observer_host")
    p.add_argument("--reason", default="requested")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("list", help="classify every instance")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("mirror", help="publish registry + receipts to the branch")
    p.add_argument("--repo", default=DEFAULT_REPO)
    p.add_argument("--branch", default=DEFAULT_BRANCH)
    p.set_defaults(func=cmd_mirror)

    args = ap.parse_args(argv)
    if getattr(args, "command", None) and args.command[:1] == ["--"]:
        args.command = args.command[1:]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
