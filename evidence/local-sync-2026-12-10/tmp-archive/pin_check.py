"""Run the R10 proof from pinned code, so an older shim is repaired on adoption."""
import pathlib

p = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122/scripts/windows_freebuff_watch.py")
s = p.read_text(encoding="utf-8")

ANCHOR = "def main():\n"
assert s.count(ANCHOR) == 1

HELPER = '''def _scheduler_runs_the_pin():
    """R10: the scheduled task must run the adopted pin, or this tick says so.

    Measured 2026-11-30: adoption verified the runtime home while
    ``run-watch.py`` - the file the task executes - was still the previous
    build, so the merged cure ran in tests and in the pinned home and the
    scheduler kept executing old code with every surface reading healthy.

    The shim proves this too, but the shim is the thing being proven and can
    predate the check, so the proof also runs here, in pinned code: the tick
    that adopts a pin repairs the shim it is running from with no hand repair.
    Outside the scheduler (unit tests, a manual import) there is nothing to
    prove, so this is a no-op.
    """
    if not os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT"):
        return True
    try:
        from . import driver_scheduler
    except ImportError:
        return True
    watch_dir = driver_scheduler.watch_dir_from_environment()
    driver_root = driver_scheduler.driver_root_from_environment()
    if not driver_root:
        return True
    sha = os.environ.get("HARNESS_DRIVER_SHA") or driver_scheduler.git_head(driver_root)
    try:
        verdict = driver_scheduler.ensure_shim(
            watch_dir=watch_dir, driver_root=driver_root, sha=sha)
    except Exception as error:  # noqa: BLE001 - any failure here is a named refusal
        print(f"shim-drift: the scheduler could not be verified: "
              f"{type(error).__name__}: {error}", flush=True)
        return False
    if verdict.get("state") in ("repaired", "failed"):
        driver_scheduler.record(
            "repaired" if verdict["state"] == "repaired" else "failed", watch_dir, verdict)
    if verdict.get("state") == "failed":
        print(f"shim-drift: {verdict.get('detail')} "
              f"(expected {verdict.get('expected_sha', '')[:12] or '-'}, "
              f"found {verdict.get('found_sha', '')[:12] or 'missing'})", flush=True)
        return False
    return True


def main():
    if not _scheduler_runs_the_pin():
        return 3
'''

s = s.replace(ANCHOR, HELPER, 1)
p.write_text(s, encoding="utf-8")
print("pinned check wired")
