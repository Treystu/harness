"""Point the shim at the pinned authority instead of keeping a second copy."""
import pathlib
import re

repo = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122")
ctl = repo / "harness" / "laptop_driver_ctl.py"
s = ctl.read_text(encoding="utf-8")

start = s.index("def _sha256_text(text: str) -> str:")
end = s.index("def _dispatch_issue(control: dict) -> str:")
assert start < end

DELEGATE = r'''def _scheduler_module(driver_root: str):
    # The authority is pinned code in the driver checkout, imported at run time:
    # an older shim still executes the newest check, which is what lets adoption
    # repair the very shim it is running from.
    path = Path(str(driver_root)) / "scripts" / "driver_scheduler.py"
    if not path.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("harness_driver_scheduler", str(path))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


def _task_entry() -> tuple[str, str]:
    # ("found"|"missing"|"error"|"unreadable"|"platform", the entry or the reason)
    if os.name != "nt":
        return "platform", "the scheduled task is a Windows launcher; nothing to verify here"
    kwargs = {"capture_output": True, "text": True, "timeout": 30, "check": False}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    try:
        result = subprocess.run(["schtasks.exe", "/query", "/tn", WATCH_TASK_NAME,
                                 "/fo", "LIST", "/v"], **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        return "error", f"{type(exc).__name__}: {exc}"
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        first = output.strip().splitlines()[0] if output.strip() else "schtasks refused the query"
        return "missing", first[:200]
    for line in output.splitlines():
        lowered = line.lower()
        if "watch-hidden.vbs" in lowered or "run-watch.py" in lowered:
            return "found", line.strip()[:400]
    return "unreadable", output.strip()[:400]


def _pinned_shim_templates(driver_root: str) -> tuple[str, str, str]:
    module = _scheduler_module(driver_root)
    if module is None:
        return "", "", "the pinned checkout carries no scripts/driver_scheduler.py"
    return module.shim_templates(driver_root, WATCH_DIR, CONTROL_PATH)


def _record_shim_evidence(kind: str, record: dict) -> str:
    module = _scheduler_module(str(record.get("driver_root") or "")) if record.get("driver_root") else None
    if module is not None:
        return module.record(kind, WATCH_DIR, record)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = WATCH_DIR / f"tick-shim-{kind}-{stamp}-{os.getpid()}.json"
    try:
        _atomic_write_json(path, record)
    except OSError:
        return ""
    return path.name


def _ensure_shim(sha: str, driver_root: str) -> dict:
    # R10: adoption carries the shim. The proof and the repair live in the
    # pinned tree (scripts/driver_scheduler.py); this shim carries the verdict
    # into status.json and refuses to tick when the proof cannot be made.
    module = _scheduler_module(driver_root)
    if module is None:
        return {
            "state": "failed",
            "pin": str(sha or ""),
            "shim": str(SHIM_PATH),
            "vbs": str(VBS_PATH),
            "expected_sha": "",
            "found_sha": "",
            "source": "driver-checkout",
            "bound_seconds": SHIM_DRIFT_BOUND_SECONDS,
            "reap_present": False,
            "repaired": [],
            "detail": (f"the pinned checkout carries no scripts/driver_scheduler.py "
                       f"at {driver_root}"),
            "task_state": "",
            "task_entry": "",
        }
    return module.ensure_shim(
        watch_dir=WATCH_DIR, driver_root=driver_root, sha=sha,
        task_name=WATCH_TASK_NAME, bound_seconds=SHIM_DRIFT_BOUND_SECONDS,
        task_reader=_task_entry, markers=SHIM_REQUIRED_MARKERS)


'''

s = s[:start] + DELEGATE + s[end:]
ctl.write_text(s, encoding="utf-8")

# The shim tells the pinned code which checkout it serves.
OLD_ENV = '            os.environ["HARNESS_DRIVER_CONTROL_FILE"] = str(CONTROL_PATH)\n'
NEW_ENV = ('            os.environ["HARNESS_DRIVER_CONTROL_FILE"] = str(CONTROL_PATH)\n'
           '            os.environ["HARNESS_DRIVER_DRIVER_ROOT"] = str(driver_root)\n')
assert s.count(OLD_ENV) == 1
s = s.replace(OLD_ENV, NEW_ENV, 1)
ctl.write_text(s, encoding="utf-8")
print("shim delegates; driver root exported")

# The pinned module accepts the injected reader and markers.
mod = repo / "scripts" / "driver_scheduler.py"
m = mod.read_text(encoding="utf-8")
m = m.replace(
    "def ensure_shim(*, watch_dir: Path, driver_root: str, sha: str,\n"
    "                task_name: str = WATCH_TASK_NAME,\n"
    "                bound_seconds: int = SHIM_DRIFT_BOUND_SECONDS) -> dict:",
    "def ensure_shim(*, watch_dir: Path, driver_root: str, sha: str,\n"
    "                task_name: str = WATCH_TASK_NAME,\n"
    "                bound_seconds: int = SHIM_DRIFT_BOUND_SECONDS,\n"
    "                task_reader=None, markers=None) -> dict:",
    1)
m = m.replace('    verdict = {\n        "state": "match",',
              '    required = tuple(markers or SHIM_REQUIRED_MARKERS)\n'
              '    read_task = task_reader or (lambda: task_entry(task_name))\n'
              '    verdict = {\n        "state": "match",', 1)
m = m.replace('"reap_present": bool(found) and all(m in found for m in SHIM_REQUIRED_MARKERS),',
              '"reap_present": bool(found) and all(m in found for m in required),')
m = m.replace('        verdict["reap_present"] = bool(found) and all(m in found for m in SHIM_REQUIRED_MARKERS)',
              '        verdict["reap_present"] = bool(found) and all(m in found for m in required)')
m = m.replace('    task_state, entry = task_entry(task_name)',
              '    task_state, entry = read_task()')
m = m.replace('                       detail="the installed shim carries no reap (" +\n'
              '                              ", ".join(SHIM_REQUIRED_MARKERS) + ")")',
              '                       detail="the installed shim carries no reap (" +\n'
              '                              ", ".join(required) + ")")')
mod.write_text(m, encoding="utf-8")
print("module takes task_reader/markers")
