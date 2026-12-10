"""Laptop-native bootstrapper for the Harness Laptop Driver Watch.

Runs outside any agent work session directly from ~/.harness/driver-watch/.
Enforces single-instance locking, honors local operator start/stop/pause state
in control.json, suppresses child console popups on Windows, logs cleanly with
1 MB rotation to ~/.harness/logs/driver-watch.log, and records atomic telemetry
(plus rate-limited failure alerts on #684) in status.json.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

WATCH_DIR = Path(os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip() or (Path.home() / ".harness" / "driver-watch"))
CONTROL_PATH = WATCH_DIR / "control.json"
STATUS_PATH = WATCH_DIR / "status.json"
LOCK_PATH = WATCH_DIR / "watch.lock"
#: The holder's own heartbeat, written OUTSIDE the lock. Measured 2026-11-30:
#: the wedged tick's lock file could not be read at all (the holder's byte lock
#: answers OSError), so the reap saw "no stamp" and did nothing for 53 minutes
#: while 23 ticks logged "skipped". The heartbeat is the evidence that outlives
#: the holder's hang.
TICK_PATH = WATCH_DIR / "watch-tick.json"
SKIP_PATH = WATCH_DIR / "watch-skips.json"
#: The envelope the tick itself enforces, inside the hard lock bound so a slow
#: tick names itself before the reaper has to.
_RAW_LOG = os.environ.get("HARNESS_DRIVER_LOG_PATH", "").strip()
LOG_PATH = Path(_RAW_LOG) if _RAW_LOG else (Path.home() / ".harness" / "logs" / "driver-watch.log")
LOG_DIR = LOG_PATH.parent
MAX_LOG_BYTES = 1_048_576
DEFAULT_DRIVER_ROOT = r"C:\Users\SCM\Documents\GitHub\Harness-laptop-vision-20261122"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_status() -> dict:
    if not STATUS_PATH.is_file():
        return {}
    try:
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _append_log(message: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_LOG_BYTES:
        backup = LOG_PATH.with_suffix(".log.1")
        if backup.exists():
            backup.unlink()
        LOG_PATH.replace(backup)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(message)
        if not message.endswith("\n"):
            handle.write("\n")


def _read_control() -> dict:
    if not CONTROL_PATH.is_file():
        return {
            "enabled": False,
            "paused": False,
            "driver_root": DEFAULT_DRIVER_ROOT,
        }
    return json.loads(CONTROL_PATH.read_text(encoding="utf-8-sig"))


def _acquire_lock():
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    handle = LOCK_PATH.open("a+", encoding="utf-8")
    if os.name == "nt":
        import msvcrt

        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()} {_utc_now()}\n")
    handle.flush()
    _atomic_write_json(TICK_PATH, {
        "pid": os.getpid(),
        "started_at": _utc_now(),
        "state": "running",
        "step": "acquired",
        "envelope_seconds": TICK_ENVELOPE_SECONDS,
    })
    return handle


#: A tick may hold the lock for its longest legitimate phase budget (780 s plus
#: setup). Past this, a holder is not slow, it is dead in place.
LOCK_BOUND_SECONDS = 20 * 60
#: The tick's own envelope, inside the hard bound so a slow tick names itself
#: before the reaper has to. The watch checks it between steps.
TICK_ENVELOPE_SECONDS = float(os.environ.get("HARNESS_DRIVER_TICK_ENVELOPE", "1020") or 1020)


def lock_expired(stamp: str, now: datetime, bound_seconds: float = LOCK_BOUND_SECONDS) -> bool:
    """Whether the holder recorded in the lock file has outlived the bound."""
    parts = str(stamp or "").split()
    if len(parts) != 2:
        return False
    try:
        pid = int(parts[0])
        held = datetime.strptime(parts[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return pid > 0 and (now - held).total_seconds() > bound_seconds


def _holder_stamp() -> tuple[str, str]:
    """``("pid stamp", source)`` for the tick holding the lock, or ``("", "")``.

    Measured 2026-11-30: the 02:42:28Z tick held watch.lock for 53 minutes and
    the lock file could not be read at all (the holder's byte lock answers
    OSError), so the reap saw "no stamp" and returned "" - 23 consecutive ticks
    logged "skipped" while the driver was dead and reported healthy. The
    heartbeat is written outside the lock, so this evidence survives the hang.
    """
    try:
        record = json.loads(TICK_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    if isinstance(record, dict) and record.get("pid") and record.get("started_at"):
        return f"{record['pid']} {record['started_at']}", "heartbeat"
    try:
        raw = LOCK_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        raw = ""
    return raw, ("lock-file" if raw else "")


def _stamp_age_seconds(stamp: str, now: datetime | None = None) -> int:
    """How long the holder has been running, or -1 when unreadable."""
    parts = str(stamp or "").split()
    if len(parts) != 2:
        return -1
    try:
        held = datetime.strptime(parts[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return -1
    return max(0, int(((now or datetime.now(timezone.utc)) - held).total_seconds()))


def _expire_lock(bound_seconds: float = LOCK_BOUND_SECONDS) -> str:
    """Reap a lock holder that outlived the bound, and name it as dead.

    Measured 2026-11-29: the 22:06:29Z tick hung holding watch.lock and every
    tick for the next 16 minutes logged "skipped" - four in a row, with a new
    pin installed at 22:21 that no tick could adopt. Measured again
    2026-11-30: the 02:42:28Z tick hung for 53 minutes, 23 ticks logged
    "skipped", ``consecutive_failures`` stayed 0, and the reap could not read
    the locked file. A lock that outlives the longest legitimate phase budget
    is not busy, and waiting for a human to kill it by PID is not a bound.
    """
    stamp, source = _holder_stamp()
    if not stamp or not lock_expired(stamp, datetime.now(timezone.utc), bound_seconds):
        return ""
    try:
        pid = int(str(stamp).split()[0])
    except (IndexError, ValueError):
        return ""
    started = str(stamp).split()[1]
    age = _stamp_age_seconds(stamp)
    # The record is written whether or not the kill lands: a holder that cannot
    # be stopped is still a driver that is down, and a reap that returns before
    # recording leaves it looking healthy (the R8 shape). Measured on a host
    # without taskkill.exe (2026-11-30, POSIX): the early return skipped the
    # evidence entirely.
    terminated = True
    try:
        finished = subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                                  capture_output=True, timeout=20,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                  check=False)
        terminated = getattr(finished, "returncode", 0) == 0
    except (OSError, subprocess.SubprocessError):
        terminated = False
    evidence = {
        "state": "tick-wedged",
        "pid": pid,
        "started_at": started,
        "age_seconds": age,
        "bound_seconds": int(bound_seconds),
        "source": source,
        "at": _utc_now(),
    }
    _atomic_write_json(WATCH_DIR / f"tick-reaped-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{pid}.json",
                       evidence)
    if not terminated:
        return (f"tick-wedged: pid={pid} held the lock {age}s (bound "
                f"{bound_seconds / 60:g} min, evidence from the {source}) and could not be "
                "terminated; recorded")
    return (f"tick-wedged: pid={pid} held the lock {age}s (bound "
            f"{bound_seconds / 60:g} min, evidence from the {source}); reaped")


def _release_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        handle.close()


def _install_hidden_subprocess_default() -> None:
    """Ensure child processes spawned under pythonw never flash a console window."""
    if os.name != "nt":
        return
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    orig_popen = subprocess.Popen
    if getattr(orig_popen, "_harness_hidden", False):
        return

    class HiddenPopen(orig_popen):
        _harness_hidden = True

        def __init__(self, *args, **kwargs):
            kwargs.setdefault("creationflags", create_no_window)
            super().__init__(*args, **kwargs)

    subprocess.Popen = HiddenPopen


def _git_head(driver_root: str) -> str:
    kwargs = {"capture_output": True, "text": True, "timeout": 5, "check": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=driver_root, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def _runtime_home_module(driver_root: str):
    """The G4 producer from the driver checkout, or ``None`` when absent.

    The producer lives on the driver branch, so a checkout that predates it
    must keep working: the tick then runs from the driver root exactly as it
    did before and the status names why the pinned home was not built.
    """
    path = Path(driver_root) / "scripts" / "driver_runtime_home.py"
    if not path.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location("harness_driver_runtime_home", str(path))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


def pinned_runtime_root(driver_root: str) -> tuple[str, str, str, str]:
    """``(root, state, detail, sha)`` for the tree this tick executes (G4).

    The watch runs the code pinned at the driver checkout's HEAD, copied out of
    the dev tree, so an uncommitted edit there is never its input - the twelve
    refusals of 2026-11-27 were exactly that input. A home that already carries
    a verified pin at this HEAD is reused instead of rebuilt.
    """
    raw_home = os.environ.get("HARNESS_DRIVER_RUNTIME_HOME", "").strip()
    home_root = Path(raw_home) if raw_home else (WATCH_DIR / "runtime")
    sha = _git_head(driver_root)
    if not sha:
        return driver_root, "unavailable", "driver_root has no readable HEAD", ""
    module = _runtime_home_module(driver_root)
    if module is None:
        return (driver_root, "unavailable",
                "driver checkout carries no scripts/driver_runtime_home.py", sha)
    # G13: the standing-prompt registry is pinned INTO the home, so the claim
    # path reads a lane's continuation from these bytes and a registration
    # change takes effect without a new driver commit.
    raw_registry = os.environ.get("HARNESS_DRIVER_REGISTRY_DIR", "").strip()
    registry = (Path(raw_registry) if raw_registry
                else Path(driver_root) / "dispatch" / "laptop-driver" / "standing-prompts")
    registry_arg = registry if registry.is_dir() else None
    home = home_root / sha[:12]
    try:
        pin = module.read_pin(home)
        if pin and module.verify(home, pin)[0]:
            if registry_arg is not None:
                pin = module.refresh_registry(home, registry_arg)
            return str(home), "pinned", "", str(pin.get("sha") or sha)
        pin = module.install(Path(driver_root), home, sha=sha, registry=registry_arg)
    except Exception as exc:
        return driver_root, "unavailable", f"{type(exc).__name__}: {exc}", sha
    return str(home), "pinned", "", str(pin.get("sha") or sha)


def _dispatch_issue(control: dict) -> str:
    """The queue the driver is actually posting to, for alerts too.

    ``control.json`` keeps the id that was live at install time; the queue file
    is what the runner and the watch read, and it moves when #684's ceiling is
    hit or oversight designates a successor. An alert sent to the install-time
    id would answer 403 exactly when a failure needs reporting.
    """
    raw = os.environ.get("HARNESS_FREEBUFF_QUEUE_STATE", "").strip()
    target = Path(raw) if raw else Path.home() / ".harness" / "driver-watch" / "queue.json"
    try:
        current = int(json.loads(target.read_text(encoding="utf-8")).get("current"))
    except (OSError, ValueError, TypeError, AttributeError):
        current = 0
    if current > 0:
        return str(current)
    # No state file and no explicit id: there is no live queue to alert on, and
    # an alert aimed at a retired queue is a comment nobody can post. The caller
    # skips the alert and logs that it could not name a queue.
    return str(control.get("dispatch_issue") or "")


def _emit_failure_alert(control: dict, exit_code: int, error_text: str, failures: int) -> bool:
    if os.environ.get("HARNESS_DRIVER_WATCH_NO_ALERT", "").strip():
        return False
    if not control.get("alert_on_failure", True):
        return False
    repo = str(control.get("repo") or "Treystu/harness")
    issue = _dispatch_issue(control)
    if not issue:
        _append_log("failure alert skipped: no live dispatch queue is known")
        return False
    msg = (
        f"Vision watch service failure alert (self-heal monitor): "
        f"exit_code={exit_code}, consecutive_failures={failures}, "
        f"error={error_text[:240] or 'nonzero watch exit'}."
    )
    kwargs = {"capture_output": True, "text": True, "timeout": 15, "check": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        res = subprocess.run(
            ["gh", "issue", "comment", issue, "--repo", repo, "--body", msg],
            **kwargs,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_tick(*, force: bool = False, echo: bool = False) -> int:
    control = _read_control()
    lock = _acquire_lock()
    if lock is None:
        expired = _expire_lock()
        if expired:
            _append_log(f"[{_utc_now()}] {expired}")
            # R8: a reaped tick is a named failure, counted and alerted - not a
            # log line nobody reads while status.json still says healthy.
            prior_after = _read_status()
            failures = int(prior_after.get("consecutive_failures") or 0) + 1
            _atomic_write_json(STATUS_PATH, {
                "state": "error",
                "enabled": bool(control.get("enabled", False)),
                "paused": bool(control.get("paused", False)),
                "driver_root": str(control.get("driver_root") or DEFAULT_DRIVER_ROOT),
                "head_sha": "",
                "pid": os.getpid(),
                "last_run": _utc_now(),
                "exit_code": 3,
                "last_error": expired,
                "consecutive_failures": failures,
                "alerted_failure": _emit_failure_alert(control, 3, expired, failures),
            })
            lock = _acquire_lock()
    if lock is None:
        msg = f"[{_utc_now()}] skipped: another watch tick already holds {LOCK_PATH}"
        _append_log(msg)
        stamp, source = _holder_stamp()
        # A skip is not health: it is recorded where it can still be read while
        # the holder's own status.json is the one that is stuck.
        prior_skip = _read_status()
        _atomic_write_json(SKIP_PATH, {
            "skipped_ticks": int(prior_skip.get("skipped_ticks") or 0) + 1,
            "last_skip": _utc_now(),
            "lock_holder": stamp,
            "lock_source": source,
            "lock_age_seconds": _stamp_age_seconds(stamp),
            "bound_seconds": int(LOCK_BOUND_SECONDS),
        })
        if echo:
            print(msg)
        return 0
    os.environ.setdefault("HARNESS_DRIVER_TICK_ENVELOPE", str(int(TICK_ENVELOPE_SECONDS)))
    prior = _read_status()
    prev_cwd = os.getcwd()
    try:
        try:
            control = _read_control()
            enabled = bool(control.get("enabled", False))
            paused = bool(control.get("paused", False))
            driver_root = str(control.get("driver_root") or DEFAULT_DRIVER_ROOT)
            now = _utc_now()

            if not force and not enabled:
                _atomic_write_json(STATUS_PATH, {
                    "state": "stopped",
                    "enabled": False,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": _git_head(driver_root) if Path(driver_root).is_dir() else "",
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 0,
                    "last_error": "",
                    "consecutive_failures": 0,
                    "alerted_failure": False,
                })
                return 0

            if not force and paused:
                _atomic_write_json(STATUS_PATH, {
                    "state": "paused",
                    "enabled": True,
                    "paused": True,
                    "driver_root": driver_root,
                    "head_sha": _git_head(driver_root) if Path(driver_root).is_dir() else "",
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 0,
                    "last_error": "",
                    "consecutive_failures": 0,
                    "alerted_failure": False,
                })
                return 0

            if not Path(driver_root).is_dir():
                err = f"driver_root not found: {driver_root}"
                failures = int(prior.get("consecutive_failures") or 0) + 1
                _append_log(f"[{now}] ERROR {err}")
                alerted = bool(prior.get("alerted_failure")) or _emit_failure_alert(control, 2, err, failures)
                _atomic_write_json(STATUS_PATH, {
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": "",
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 2,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 2

            _install_hidden_subprocess_default()
            os.environ["HARNESS_DRIVER_CONTROL_FILE"] = str(CONTROL_PATH)
            execute_root, runtime_state, runtime_detail, head_sha = pinned_runtime_root(driver_root)
            os.environ["HARNESS_DRIVER_RUNTIME_ROOT"] = execute_root
            for entry in (driver_root, execute_root):
                if entry not in sys.path:
                    sys.path.insert(0, entry)
            os.chdir(execute_root)

            _atomic_write_json(STATUS_PATH, {
                "state": "running_tick",
                "enabled": enabled,
                "paused": paused,
                "driver_root": driver_root,
                "head_sha": head_sha,
                "runtime_home": execute_root,
                "runtime_state": runtime_state,
                "runtime_detail": runtime_detail,
                "pid": os.getpid(),
                "last_run": now,
                "exit_code": None,
                "last_error": "",
                "consecutive_failures": int(prior.get("consecutive_failures") or 0),
                "alerted_failure": bool(prior.get("alerted_failure")),
            })

            buf = io.StringIO()
            old_out, old_err = sys.stdout, sys.stderr
            exit_code = 0
            last_error = ""
            try:
                sys.stdout = buf
                sys.stderr = buf
                from scripts import windows_freebuff_watch
                result = windows_freebuff_watch.main()
                if isinstance(result, int):
                    exit_code = result
            except SystemExit as exc:
                code = exc.code
                exit_code = code if isinstance(code, int) else (0 if code is None else 1)
            except Exception as exc:
                exit_code = 1
                last_error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc(file=buf)
            finally:
                sys.stdout = old_out
                sys.stderr = old_err

            captured = buf.getvalue().strip()
            finished = _utc_now()
            if captured:
                _append_log(f"[{finished}] sha={head_sha[:8]} rc={exit_code}\n{captured}")
                if echo:
                    print(captured)
            elif exit_code != 0 or last_error:
                _append_log(f"[{finished}] sha={head_sha[:8]} rc={exit_code} err={last_error}")
            else:
                _append_log(f"[{finished}] tick ok sha={head_sha[:8]} state={'forced' if force else 'active'}")

            failures = int(prior.get("consecutive_failures") or 0) + 1 if exit_code != 0 else 0
            alerted = bool(prior.get("alerted_failure"))
            if exit_code != 0 and not alerted:
                alerted = _emit_failure_alert(control, exit_code, last_error, failures)
            elif exit_code == 0:
                alerted = False

            final_state = "error" if exit_code != 0 else ("paused" if paused else ("stopped" if not enabled else "idle_watching"))
            _atomic_write_json(STATUS_PATH, {
                "state": final_state,
                "enabled": enabled,
                "paused": paused,
                "driver_root": driver_root,
                "head_sha": head_sha,
                "runtime_home": execute_root,
                "runtime_state": runtime_state,
                "runtime_detail": runtime_detail,
                "pid": os.getpid(),
                "last_run": finished,
                "exit_code": exit_code,
                "last_error": last_error,
                "consecutive_failures": failures,
                "alerted_failure": alerted,
            })
            return exit_code
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            failures = int(prior.get("consecutive_failures") or 0) + 1
            _append_log(f"[{_utc_now()}] OUTER ERROR {err}\n{traceback.format_exc()}")
            try:
                _atomic_write_json(STATUS_PATH, {
                    "state": "error",
                    "enabled": False,
                    "paused": False,
                    "driver_root": DEFAULT_DRIVER_ROOT,
                    "head_sha": "",
                    "pid": os.getpid(),
                    "last_run": _utc_now(),
                    "exit_code": 1,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": bool(prior.get("alerted_failure")),
                })
            except Exception:
                pass
            if echo:
                print(err, file=sys.stderr)
            return 1
    finally:
        try:
            os.chdir(prev_cwd)
        except OSError:
            pass
        # Before the lock is released, so a new holder's heartbeat is never
        # overwritten by this tick's parting write.
        try:
            _atomic_write_json(TICK_PATH, {
                "pid": os.getpid(),
                "started_at": "",
                "state": "finished",
                "at": _utc_now(),
            })
        except Exception:
            pass
        _release_lock(lock)


def main() -> int:
    parser = argparse.ArgumentParser(description="Harness Laptop Driver Watch runner")
    parser.add_argument("--force", action="store_true", help="Run one tick even if paused/stopped")
    parser.add_argument("--echo", action="store_true", help="Echo tick output to stdout")
    args = parser.parse_args()
    return run_tick(force=args.force, echo=args.echo)


if __name__ == "__main__":
    raise SystemExit(main())

# deliberately drifted marker captured before the R10 cure (evidence only)
