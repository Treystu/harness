"""Wire the R10 shim check into the tick and give the shim its own imports."""
import pathlib

p = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122/harness/laptop_driver_ctl.py")
s = p.read_text(encoding="utf-8")

# 1. hashlib belongs to the shim's own import block, not the ctl module's.
assert "\nimport hashlib\nimport json\n" in s
s = s.replace("\nimport hashlib\nimport json\n", "\nimport json\n", 1)
assert "import io\nimport json\n" in s
s = s.replace("import io\nimport json\n", "import io\nimport hashlib\nimport json\n", 1)

# 2. The check runs the moment a pin is resolved, before the tick touches app state.
ANCHOR = (
    '            execute_root, runtime_state, runtime_detail, head_sha = pinned_runtime_root(driver_root)\n'
    '            os.environ["HARNESS_DRIVER_RUNTIME_ROOT"] = execute_root\n'
)
assert s.count(ANCHOR) == 1, "runtime-root anchor missing"

NEW = '''            execute_root, runtime_state, runtime_detail, head_sha = pinned_runtime_root(driver_root)
            # R10: the pin is not deployed until the scheduler runs it. Measured
            # 2026-11-30: the merged pin was adopted into the runtime home while
            # run-watch.py on disk was still the previous build, so the cure ran
            # in tests and in the pinned home while the task kept executing old
            # code and every surface read healthy.
            shim = _ensure_shim(head_sha, driver_root)
            if shim.get("state") != "match":
                _record_shim_evidence(
                    "repaired" if shim.get("state") == "repaired" else "drift",
                    dict(shim, at=_utc_now(), pid=os.getpid()))
            if shim.get("state") == "failed":
                err = "shim-drift: " + str(shim.get("detail") or
                                           "the scheduler does not run the adopted pin")
                failures = int(prior.get("consecutive_failures") or 0) + 1
                alerted = bool(prior.get("alerted_failure"))
                _append_log(f"[{_utc_now()}] {err}")
                if not alerted:
                    alerted = _emit_failure_alert(control, 3, err, failures)
                _atomic_write_json(STATUS_PATH, {
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_home": execute_root,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    "shim_state": shim.get("state", ""),
                    "shim_sha": shim.get("found_sha", ""),
                    "shim_expected_sha": shim.get("expected_sha", ""),
                    "shim_detail": shim.get("detail", ""),
                    "task_entry": shim.get("task_entry", ""),
                    "pid": os.getpid(),
                    "last_run": _utc_now(),
                    "exit_code": 3,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 3
            os.environ["HARNESS_DRIVER_RUNTIME_ROOT"] = execute_root
'''
s = s.replace(ANCHOR, NEW, 1)

# 3. Every status write carries the shim verdict, so a repair is visible.
old_status = '                "runtime_detail": runtime_detail,\n                "pid": os.getpid(),\n'
new_status = ('                "runtime_detail": runtime_detail,\n'
              '                "shim_state": shim.get("state", ""),\n'
              '                "shim_sha": shim.get("found_sha", ""),\n'
              '                "shim_expected_sha": shim.get("expected_sha", ""),\n'
              '                "shim_detail": shim.get("detail", ""),\n'
              '                "task_entry": shim.get("task_entry", ""),\n'
              '                "pid": os.getpid(),\n')
count = s.count(old_status)
s = s.replace(old_status, new_status)

p.write_text(s, encoding="utf-8")
print("status writes updated:", count)

import subprocess
print(subprocess.run(["python", "-c", "print('ok')"], capture_output=True, text=True).stdout.strip())
