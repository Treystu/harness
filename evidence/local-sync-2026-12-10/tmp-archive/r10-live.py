"""R10 live proof: drive the real watch dir and read the scheduler, not the repo."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

WATCH = Path.home() / ".harness" / "driver-watch"
SHIM = WATCH / "run-watch.py"
VBS = WATCH / "watch-hidden.vbs"
ROOT = Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122")
MARKERS = ("_holder_stamp", "tick-reaped", "tick-wedged")


def norm(text):
    return text.replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))


def sha(text):
    return hashlib.sha256(norm(text).encode("utf-8")).hexdigest()


def expected():
    """The template the pin installs: harness/laptop_driver_ctl.py at HEAD."""
    src = subprocess.run(["git", "show", "HEAD:harness/laptop_driver_ctl.py"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    import ast
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_RUN_WATCH_PY" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit("no _RUN_WATCH_PY at HEAD")


def task_entry():
    out = subprocess.run(["schtasks.exe", "/query", "/tn", "HarnessLaptopDriverWatch",
                          "/fo", "LIST", "/v"], capture_output=True, text=True)
    for line in out.stdout.splitlines():
        if "watch-hidden.vbs" in line.lower():
            return line.strip()
    return "(no launcher in the task action)"


def report(label):
    written = ipt = SHIM.read_text(encoding="utf-8")
    want = expected()
    print(f"--- {label} ---")
    print("installed sha   :", sha(written))
    print("pin template sha:", sha(want))
    print("match           :", sha(written) == sha(want))
    print("reap markers    :", {m: (m in written) for m in MARKERS})
    print("drift marker    :", "deliberately drifted" in written)
    print("task entry      :", task_entry())
    print("launcher calls  :", str(SHIM) in VBS.read_text(encoding="utf-8"))
    status = json.loads((WATCH / "status.json").read_text(encoding="utf-8"))
    keep = ("state", "exit_code", "consecutive_failures", "head_sha", "last_error",
            "runtime_state", "shim_state", "shim_sha", "shim_expected_sha", "shim_detail")
    print("status          :", {k: status.get(k) for k in keep if k in status})
    records = sorted(WATCH.glob("tick-shim-*.json"))
    print("records         :", [r.name for r in records[-4:]])


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "report":
        report("now")
    elif cmd == "drift":
        text = SHIM.read_text(encoding="utf-8")
        (WATCH / "run-watch.py.r10-backup").write_text(text, encoding="utf-8")
        broken = text + "\n# R10 live drift: not the pin's template\n"
        SHIM.write_text(broken, encoding="utf-8")
        print("drifted to", sha(broken)[:12], "from", sha(text)[:12])
    elif cmd == "break":
        backup = WATCH / "run-watch.py.r10-backup"
        shutil.copyfile(SHIM, backup)
        SHIM.unlink()
        SHIM.mkdir()
        print("shim replaced by a directory (install path unusable)")
    elif cmd == "unbreak":
        if SHIM.is_dir():
            SHIM.rmdir()
        print("install path cleared; the next tick must write the pin's shim")
    elif cmd == "tick":
        proc = subprocess.run([sys.executable, str(SHIM), "--force"],
                              capture_output=True, text=True, env=dict(os.environ))
        print("rc:", proc.returncode)
        print((proc.stdout or "")[-1200:])
        print((proc.stderr or "")[-800:])
    else:
        raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    main()
