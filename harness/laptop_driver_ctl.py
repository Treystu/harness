"""Laptop-resident operator control and state for the Harness Laptop Driver Watch.

Manages the local control file (`~/.harness/driver-watch/control.json`), reads
tick status (`status.json`) and log tail (`~/.harness/logs/driver-watch.log`),
syncs the Windows hidden Scheduled Task (`HarnessLaptopDriverWatch`), and
materializes the standalone laptop wrapper scripts so zero operator control
machinery is local-only.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

from . import osal
from .errors import HarnessError

from driver_core import admission as driver_admission
from driver_core import control_authority
from driver_core import process as driver_process

WATCH_TASK_NAME = "HarnessLaptopDriverWatch"
LEGACY_POPUP_TASK_NAME = "HarnessVisionWatch-7093801996"
VALID_ACTIONS = ("status", "start", "stop", "pause", "resume", "run-once")
DEFAULT_DRIVER_ROOT = r"C:\Users\SCM\Documents\GitHub\Harness-laptop-vision-20261122"
DEFAULT_PYTHONW = r"C:\Python314\pythonw.exe"
DEFAULT_PYTHON = r"C:\Python314\python.exe"

_WATCH_HIDDEN_VBS = """' Launch the Harness Laptop Driver Watch silently with no console window.
' Scheduled as: wscript.exe //B //Nologo "{watch_dir}\\watch-hidden.vbs"
Set sh = CreateObject("WScript.Shell")
Dim q, cmd
q = Chr(34)
cmd = q & "{pythonw}" & q & " " & q & "{watch_dir}\\run-watch.py" & q
sh.Run cmd, 0, False
"""

_DRIVER_CTL_CMD = """@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{harness_dir}\\driver-ctl.ps1" %*
exit /b %ERRORLEVEL%
"""

_RUN_WATCH_PY = '''"""Laptop-native bootstrapper for the Harness Laptop Driver Watch.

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
import hashlib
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
#: The scheduled task's installed entry points. Adoption must carry them (R10):
#: measured 2026-11-30, a merged pin was adopted into the runtime home while
#: run-watch.py on disk was still the previous build, so the merged cure ran in
#: tests and in the pinned home while the scheduler kept executing old code -
#: the R8 shape, in the one file that decides what runs. A tick that adopts a
#: pin now proves the shim and the task entry match that pin, and repairs them
#: from the pinned templates when they do not.
SHIM_PATH = WATCH_DIR / "run-watch.py"
VBS_PATH = WATCH_DIR / "watch-hidden.vbs"
WATCH_TASK_NAME = "HarnessLaptopDriverWatch"
SHIM_DRIFT_BOUND_SECONDS = 1200
#: Evidence the adopted shim must carry: the R8 reap is what makes a wedged
#: tick name itself, so a shim without it is drift even when its hash matches.
SHIM_REQUIRED_MARKERS = ("_holder_stamp", "tick-reaped", "tick-wedged")
#: The envelope the tick itself enforces, inside the hard lock bound so a slow
#: tick names itself before the reaper has to.
_RAW_LOG = os.environ.get("HARNESS_DRIVER_LOG_PATH", "").strip()
LOG_PATH = Path(_RAW_LOG) if _RAW_LOG else (Path.home() / ".harness" / "logs" / "driver-watch.log")
LOG_DIR = LOG_PATH.parent
MAX_LOG_BYTES = 1_048_576
DEFAULT_DRIVER_ROOT = r"C:\\Users\\SCM\\Documents\\GitHub\\Harness-laptop-vision-20261122"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2) + "\\n", encoding="utf-8")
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
        if not message.endswith("\\n"):
            handle.write("\\n")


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
    handle.write(f"{os.getpid()} {_utc_now()}\\n")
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


def _head_published(driver_root: str, sha: str) -> bool:
    """Is this HEAD published on origin/main, not merely checked out (R13)?

    The tick installs and executes the home for the checkout's HEAD, so a
    checkout left on a feature branch pinned unreviewed code. Measured
    2026-11-30 (`aa7c3ada`, #295 c.7273296665) and again 2026-12-02
    (`dd8b7b20`), when this path installed and adopted a home for a head the
    watch's own adoption guard was refusing at the same moment. A stale
    remote-tracking ref is not evidence of unreachability (measured
    2026-11-25), so the cheap ancestor test runs first and only a refusal pays
    for one targeted fetch and a re-test.
    """
    if not sha:
        return False
    kwargs = {"capture_output": True, "text": True, "check": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    def ancestor():
        try:
            res = subprocess.run(
                ["git", "merge-base", "--is-ancestor", sha, "origin/main"],
                cwd=driver_root, timeout=10, **kwargs)
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0

    if ancestor():
        return True
    try:
        fetched = subprocess.run(
            ["git", "fetch", "--quiet", "--no-tags", "origin", "main"],
            cwd=driver_root, timeout=60, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return False
    if fetched.returncode != 0:
        return False
    return ancestor()


def _held_home(module):
    """The last verified home STATUS recorded, or None.

    R13's intent is that the running home stays where it is, so an unmerged
    checkout keeps executing published bytes instead of being rebuilt from a
    branch. Only a pin that verifies is held; anything else is a refusal.
    """
    try:
        prior = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    home = str(prior.get("runtime_home") or "").strip()
    if not home:
        return None
    path = Path(home)
    try:
        pin = module.read_pin(path)
        if pin and module.verify(path, pin)[0]:
            return path, str(pin.get("sha") or "")
    except Exception:
        return None
    return None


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
    if not _head_published(driver_root, sha):
        detail = (f"refused {sha[:12]}: HEAD is not published on origin/main (R13); "
                  "an unmerged checkout is not a pin")
        held = _held_home(module)
        if held is not None:
            covered, pin_sha = held
            return (str(covered), "held",
                    f"{detail}; holding the verified home {covered.name}",
                    pin_sha or sha)
        return driver_root, "unpublished", f"{detail}; no verified home to hold", sha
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


def _scheduler_module(driver_root: str):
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
            os.environ["HARNESS_DRIVER_DRIVER_ROOT"] = str(driver_root)
            execute_root, runtime_state, runtime_detail, head_sha = pinned_runtime_root(driver_root)
            if runtime_state == "unpublished":
                # R13 on the executing path: an unmerged checkout is not a pin,
                # and there is no verified home to keep running. Refuse by name
                # instead of installing a home nobody reviewed.
                err = "unpublished: " + (runtime_detail or
                                         "HEAD is not published on origin/main")
                failures = int(prior.get("consecutive_failures") or 0) + 1
                alerted = bool(prior.get("alerted_failure")) or _emit_failure_alert(
                    control, 4, err, failures)
                _append_log(f"[{now}] ERROR {err}")
                _atomic_write_json(STATUS_PATH, {
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 4,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 4
            if runtime_state == "held":
                _append_log(f"[{now}] pin-held {head_sha[:12]}: {runtime_detail}")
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
                "shim_state": shim.get("state", ""),
                "shim_sha": shim.get("found_sha", ""),
                "shim_expected_sha": shim.get("expected_sha", ""),
                "shim_detail": shim.get("detail", ""),
                "task_entry": shim.get("task_entry", ""),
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
                _append_log(f"[{finished}] sha={head_sha[:8]} rc={exit_code}\\n{captured}")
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
                "shim_state": shim.get("state", ""),
                "shim_sha": shim.get("found_sha", ""),
                "shim_expected_sha": shim.get("expected_sha", ""),
                "shim_detail": shim.get("detail", ""),
                "task_entry": shim.get("task_entry", ""),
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
            _append_log(f"[{_utc_now()}] OUTER ERROR {err}\\n{traceback.format_exc()}")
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
'''

_DRIVER_CTL_PS1 = """param([Parameter(Position=0)][string]$Command = 'status', [Parameter(Position=1)][string]$Arg1 = '')
$argsList = @('-m', 'harness.cli', 'driver-watch', $Command)
if ($Arg1) { $argsList += @('--driver-root', $Arg1) }
& "__PYTHON__" @argsList
exit $LASTEXITCODE
"""


#: The queue file the driver writes (``scripts/freebuff_queue.py``); ctl reads
#: that file instead of keeping a queue number of its own.
QUEUE_STATE_PATH = Path.home() / ".harness" / "driver-watch" / "queue.json"
#: The queue every dispatch predates any state file; only a missing file uses it.
LEGACY_DISPATCH_ISSUE = 684


def dispatch_issue(control: dict) -> str:
    """The live dispatch queue: one file, read by the runner, the watch and ctl.

    #684 became comment-capped (GitHub's 2,500 ceiling), so a hardcoded id here
    would keep pointing ctl's status and alerts at a queue that cannot accept a
    comment. An explicit ``dispatch_issue`` in control.json still wins when no
    state file exists yet.
    """
    raw = os.environ.get("HARNESS_FREEBUFF_QUEUE_STATE", "").strip()
    target = Path(raw) if raw else QUEUE_STATE_PATH
    try:
        current = int(json.loads(target.read_text(encoding="utf-8")).get("current"))
    except (OSError, ValueError, TypeError, AttributeError):
        current = 0
    if current:
        return str(current)
    from scripts import freebuff_queue
    return str(control.get("dispatch_issue") or freebuff_queue.DEFAULT_QUEUE)


def watch_dir() -> Path:
    override = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".harness" / "driver-watch"


def control_path() -> Path:
    """Delegate to the one STOP-record resolver activation surfaces read."""
    from driver_core.activation import control_path as activation_control_path
    return activation_control_path()


def status_path() -> Path:
    return watch_dir() / "status.json"


def log_path() -> Path:
    override = os.environ.get("HARNESS_DRIVER_LOG_PATH", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".harness" / "logs" / "driver-watch.log"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return dict(default)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        return loaded if isinstance(loaded, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def _scheduler_enabled() -> bool:
    if os.environ.get("HARNESS_DRIVER_WATCH_NO_SCHEDULER", "").strip():
        return False
    return osal.IS_WINDOWS


def _run_ps(script: str) -> str:
    if not _scheduler_enabled():
        return ""
    proc = osal.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
        timeout=15,
    )
    if proc.returncode != 0:
        raise HarnessError(f"scheduled task command failed: {(proc.stderr or proc.stdout).strip()[:200]}")
    return proc.stdout.strip()


def _task_state(name: str) -> str:
    if not _scheduler_enabled():
        return "not-windows-or-disabled"
    out = _run_ps(
        f"$t = Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue; "
        "if ($t) { $t.State } else { 'missing' }"
    )
    return out or "missing"


def _register_watch_task(vbs_path: Path) -> bool:
    if not _scheduler_enabled():
        return False
    vbs_arg = f'//B //Nologo "{vbs_path}"'
    ps_vbs = str(vbs_path).replace("'", "''")
    script = (
        f"$action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument '//B //Nologo \"{ps_vbs}\"'; "
        f"$tLogon = New-ScheduledTaskTrigger -AtLogOn; "
        f"$tRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) "
        f"-RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650); "
        f"$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries "
        f"-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -StartWhenAvailable "
        f"-ExecutionTimeLimit (New-TimeSpan -Minutes 5); "
        f"Register-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -Action $action "
        f"-Trigger @($tLogon, $tRepeat) -Settings $settings "
        f"-Description 'Harness laptop driver watch (hidden, logon + 2-minute ticks)' -Force | Out-Null; "
        f"if (Get-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' -ErrorAction SilentlyContinue) "
        f"{{ Disable-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' | Out-Null }}"
    )
    _run_ps(script)
    _ = vbs_arg
    return True


def _set_task_state(action: str) -> None:
    if not _scheduler_enabled():
        return
    if action in ("start", "resume"):
        _run_ps(
            f"if (Get-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Disable-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' | Out-Null }}; "
            f"if (Get-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Enable-ScheduledTask -TaskName '{WATCH_TASK_NAME}' | Out-Null; "
            f"Start-ScheduledTask -TaskName '{WATCH_TASK_NAME}' }}"
        )
    elif action == "stop":
        _run_ps(
            f"if (Get-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Disable-ScheduledTask -TaskName '{WATCH_TASK_NAME}' | Out-Null }}"
        )
    elif action == "run-once":
        _run_ps(
            f"if (Get-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Start-ScheduledTask -TaskName '{WATCH_TASK_NAME}' }}"
        )


def _log_tail(max_lines: int = 8) -> list[str]:
    path = log_path()
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]


def _pid_alive(pid) -> bool:
    """One probe for every surface: driver_core.process owns pid liveness."""
    return osal.pid_alive(pid)


#: The tick envelope the runner reads, for the stop path's "is this the live tick"
#: test. A recorded tick older than this plus a margin is not the child a stop
#: should terminate.
_CTL_TICK_ENVELOPE_SECONDS = float(
    os.environ.get("HARNESS_DRIVER_TICK_ENVELOPE", "1020") or 1020)


def _tick_age_seconds(tick):
    """How long ago the recorded tick started, or ``None`` when unreadable."""
    raw = str((tick or {}).get("started_at") or "")
    try:
        started = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())


def _verify_stopped(pid, timeout=5.0):
    """Wait up to ``timeout`` for ``pid`` to disappear; return (gone, waited)."""
    if not pid:
        return True, 0.0
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if not osal.pid_alive(pid):
            return True, time.monotonic() - started
        time.sleep(0.1)
    return not osal.pid_alive(pid), time.monotonic() - started


def driver_watch_status() -> dict:
    """Return the combined local control, last tick, task, and log-tail state."""
    default_ctl = {
        "enabled": False,
        "paused": False,
        "python": DEFAULT_PYTHONW,
        "driver_root": DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": int(dispatch_issue({})),
        "interval_minutes": 2,
    }
    ctl = _read_json(control_path(), default_ctl)
    tick = _read_json(status_path(), {})
    enabled = bool(ctl.get("enabled", False))
    paused = bool(ctl.get("paused", False))
    effective = "stopped" if not enabled else ("paused" if paused else (tick.get("state") or "running"))
    tick_state = str(tick.get("state") or "")
    running_record = tick_state in ("running_tick", "running") and tick.get("exit_code") is None
    tick_alive = _pid_alive(tick.get("pid")) if (running_record and tick.get("pid")) else None
    tick_dead = tick_alive is False
    if enabled and not paused and tick_dead:
        # A dead pid with a running record is not health: name it, never report
        # it. A pause is the owner's act and outranks the tick record; the
        # detail still names the dead pid, so the pause does not hide it.
        effective = "tick-died"
    return {
        "state": effective,
        "tick_alive": tick_alive,
        "status_detail": (f"the last tick recorded pid {tick.get('pid')} but that process is gone"
                          if tick_dead else ""),
        "enabled": enabled,
        "paused": paused,
        "driver_root": ctl.get("driver_root", DEFAULT_DRIVER_ROOT),
        "task_name": WATCH_TASK_NAME,
        "task_state": _task_state(WATCH_TASK_NAME),
        "legacy_popup_task": LEGACY_POPUP_TASK_NAME,
        "legacy_popup_state": _task_state(LEGACY_POPUP_TASK_NAME),
        "last_run": tick.get("last_run"),
        "exit_code": tick.get("exit_code"),
        "pid": tick.get("pid"),
        "consecutive_failures": int(tick.get("consecutive_failures") or 0),
        "head_sha": tick.get("head_sha") or "",
        "runtime_home": tick.get("runtime_home") or "",
        "runtime_state": tick.get("runtime_state") or "unknown",
        "runtime_detail": tick.get("runtime_detail") or "",
        "dispatch_issue": int(dispatch_issue(ctl)),
        "last_error": tick.get("last_error") or "",
        "control_file": str(control_path()),
        "stop_authority": control_authority.stop_authority(ctl),
        "shas": _sha_report(tick),
        "log_tail": _log_tail(),
    }


def _sha_report(tick):
    """Checkout, installed and executing SHAs, reported separately."""
    runtime_home = str(tick.get("runtime_home") or "")
    installed = ""
    if runtime_home:
        pin = _read_json(Path(runtime_home) / ".runtime-pin.json", {}) or {}
        installed = str(pin.get("sha") or "")
    executing = installed if (installed and tick.get("runtime_state") == "pinned") else ""
    return driver_admission.sha_report(checkout=tick.get("head_sha") or "",
                                       installed=installed, executing=executing)


def driver_watch_control(action: str, *, driver_root: str | None = None, by: str = "harness-ctl",
                         owner_authorized: bool = False) -> dict:
    """Apply one declared watch control action and return the updated status."""
    verb = str(action or "").strip().lower()
    if verb not in VALID_ACTIONS:
        raise HarnessError(f"unsupported driver-watch action {action!r}; choose from {list(VALID_ACTIONS)}")
    if verb == "status":
        return driver_watch_status()
    ctl = _read_json(control_path(), {
        "enabled": False,
        "paused": False,
        "python": DEFAULT_PYTHONW,
        "driver_root": driver_root or DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": int(dispatch_issue({})),
        "interval_minutes": 2,
    })
    if driver_root:
        ctl["driver_root"] = driver_root
    if verb in ("start", "resume", "run-once"):
        # An owner STOP outranks every operator path (measured 2026-12-02: the CLI
        # enabled at 19:49:24Z and an owner stop landed 74s later; nothing in the
        # code stopped a later operator start from overriding it).
        refusal = control_authority.start_refusal(ctl, owner_authorized=owner_authorized)
        if refusal:
            raise HarnessError(refusal)
    if verb in ("start", "resume"):
        ctl = control_authority.record_start(ctl, by=by, owner_authorized=owner_authorized)
    elif verb == "pause":
        ctl["paused"] = True
    elif verb == "stop":
        ctl = control_authority.record_stop(ctl, by=by)
    ctl["updated_at"] = _utc_now()
    ctl["updated_by"] = by
    _atomic_write_json(control_path(), ctl)
    _set_task_state(verb)
    result = driver_watch_status()
    if verb == "stop":
        # STOPPED is a claim about the child, not about the task state: stop the
        # recorded tick and verify it. A tick that started before the stop was
        # still holding its lock when control.json said enabled=false (measured
        # 2026-12-02: tick 19:49:29Z, stop 19:50:39Z), so disabling the task alone
        # is not a stop. The pid is killed only when the tick record agrees it is
        # the running tick: a reused pid is not ours to kill.
        tick = _read_json(watch_dir() / "watch-tick.json", {}) or {}
        pid = _read_json(status_path(), {}).get("pid") or tick.get("pid")
        terminated = False
        kill_refusal = ""
        if pid and osal.pid_alive(pid):
            age = _tick_age_seconds(tick)
            if (tick.get("pid") == pid and tick.get("state") == "running"
                    and age is not None and age <= _CTL_TICK_ENVELOPE_SECONDS + 300):
                terminated = driver_process.terminate(pid, timeout=3.0)
            else:
                kill_refusal = (f"pid {pid} is alive but does not match the recorded tick "
                                f"(tick pid={tick.get('pid')!r}, state={tick.get('state')!r}, "
                                f"age={age!r}); refusing to kill it")
        gone, waited = _verify_stopped(pid, timeout=5.0)
        result["child_gone"] = gone
        result["child_pid"] = pid
        result["child_terminated"] = terminated
        result["child_wait_seconds"] = round(waited, 2)
        if kill_refusal:
            result["child_kill_refusal"] = kill_refusal
        if not gone:
            result["state"] = "stop-pending"
            result["status_detail"] = (f"the scheduled task is disabled but pid {pid} is still running; "
                                       "STOPPED is not reported until it is gone")
    return result


def install_laptop_watch(
    *, driver_root: str | None = None, pythonw: str = DEFAULT_PYTHONW, python_exe: str = DEFAULT_PYTHON,
) -> dict:
    """Materialize the standalone hidden watch wrapper templates in the watch directory."""
    wdir = watch_dir()
    hdir = wdir.parent
    wdir.mkdir(parents=True, exist_ok=True)
    runner = wdir / "run-watch.py"
    runner.write_text(_RUN_WATCH_PY, encoding="utf-8")
    vbs = wdir / "watch-hidden.vbs"
    vbs.write_text(_WATCH_HIDDEN_VBS.format(watch_dir=wdir, pythonw=pythonw), encoding="utf-8")
    ps1 = hdir / "driver-ctl.ps1"
    ps1.write_text(_DRIVER_CTL_PS1.replace("__PYTHON__", python_exe), encoding="utf-8")
    cmd = hdir / "driver-ctl.cmd"
    cmd.write_text(_DRIVER_CTL_CMD.format(harness_dir=hdir), encoding="utf-8")
    ctl = _read_json(control_path(), {
        "enabled": True,
        "paused": False,
        "python": pythonw,
        "driver_root": driver_root or DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": int(dispatch_issue({})),
        "interval_minutes": 2,
        "updated_at": _utc_now(),
        "updated_by": "install",
    })
    if driver_root:
        ctl["driver_root"] = driver_root
        ctl["updated_at"] = _utc_now()
        ctl["updated_by"] = "install"
    # A control.json written before the queue rolled over keeps its old
    # dispatch_issue forever, because the defaults above only seed a new file.
    # Measured 2026-11-28: the live queue was #844 while control.json still said
    # 684, the capped issue, so any consumer that reads the field instead of the
    # queue file targets a queue that cannot accept a comment.
    ctl["dispatch_issue"] = int(dispatch_issue(ctl))
    _atomic_write_json(control_path(), ctl)
    task_registered = _register_watch_task(vbs)
    return {
        "watch_dir": str(wdir),
        "runner": str(runner),
        "vbs": str(vbs),
        "ps1": str(ps1),
        "cmd": str(cmd),
        "control": str(control_path()),
        "task_registered": task_registered,
        "task_state": _task_state(WATCH_TASK_NAME),
    }


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harness driver-watch", description=__doc__)
    parser.add_argument("action", choices=(*VALID_ACTIONS, "install"), default="status", nargs="?")
    parser.add_argument("--driver-root", default=None, help="Checkout path carrying scripts/windows_freebuff_watch.py")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--owner", action="store_true",
                        help="Owner authorization to start past an owner STOP")
    opts = parser.parse_args(argv)
    try:
        if opts.action == "install":
            result = install_laptop_watch(driver_root=opts.driver_root)
        else:
            result = driver_watch_control(
                opts.action, driver_root=opts.driver_root,
                by="owner-cli" if opts.owner else "cli", owner_authorized=opts.owner)
    except HarnessError as error:
        print(f"refused: {error}")
        return 2
    if opts.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"driver-watch state={result.get('state', 'installed')} "
            f"task={result.get('task_state', 'n/a')} "
            f"legacy_popup={result.get('legacy_popup_state', 'n/a')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
