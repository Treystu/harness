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
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import time

from . import osal
from .errors import HarnessError

from driver_core import admission as driver_admission
from driver_core import control_authority
from driver_core import osal as driver_osal
from driver_core import process as driver_process
from driver_core import watch_readiness
from driver_core.errors import OsalError

WATCH_TASK_NAME = "HarnessLaptopDriverWatch"
LEGACY_POPUP_TASK_NAME = "HarnessVisionWatch-7093801996"
SUPERVISOR_TASK_NAME = "HarnessLaptopDriverSupervisor"
KEEPALIVE_TASK_NAME = "HarnessKeepalive"
VALID_ACTIONS = ("status", "start", "stop", "pause", "resume", "run-once")
#: status.json states that claim a tick is running, and the states a stop
#: record settles into. A stop must supersede a claim in the first set with a
#: record in the second in the same commit of the file (gate ruling
#: c.7470938460): a stop that leaves its predecessor's running record standing
#: has not stopped on the record.
RUNNING_RECORD_STATES = frozenset({"running_tick", "running"})
SETTLED_RECORD_STATES = frozenset({"stopped", "stop-unverified", "stop-pending"})
#: Stop-record outcomes that did not prove the recorded tick exited. A record
#: carrying one is read back as uncertainty until newer positive proof for the
#: same tick supersedes it: a stop that could not name the tick it stopped has
#: not proved the stop, and its own record must not read back as a clean stop
#: (gate rulings c.7470938460, c.7472213244).
UNVERIFIED_STOP_OUTCOMES = frozenset({
    "exited-unverified", "lifetime-unverified", "identity-unavailable", "unverified",
})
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
import uuid

#: The control record this tick reads. ``driver_core/activation.py`` owns the
#: one resolution order - the watch dir's ``control.json``, then an explicit
#: ``HARNESS_DRIVER_CONTROL_FILE``, then the home default - and this launcher
#: runs before that package is importable (the record names the checkout that
#: carries it), so the order is stated here once and a fixture holds the two to
#: the same answer for the same environment. Measured 2026-12-05 (gate ruling
#: c.7448297577 §2, F1/F2): this file recomputed its watch dir with no
#: ``CONTROL_FILE`` branch while the CLI wrote through the resolver, so under an
#: override the CLI and the scheduled tick read different records.
def _resolved_control_path() -> Path:
    watch = os.environ.get("HARNESS_DRIVER_WATCH_DIR", "").strip()
    if watch:
        return Path(watch) / "control.json"
    raw = os.environ.get("HARNESS_DRIVER_CONTROL_FILE", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".harness" / "driver-watch" / "control.json"


CONTROL_PATH = _resolved_control_path()
#: The state files live beside the record this tick reads, so a CLI pointed at
#: an alternate record finds the status, lock and heartbeat the tick writes
#: there instead of in a home directory it never read.
WATCH_DIR = CONTROL_PATH.parent
STATUS_PATH = WATCH_DIR / "status.json"
LOCK_PATH = WATCH_DIR / "watch.lock"
#: The holder's own heartbeat, written OUTSIDE the lock. Measured 2026-11-30:
#: the wedged tick's lock file could not be read at all (the holder's byte lock
#: answers OSError), so the reap saw "no stamp" and did nothing for 53 minutes
#: while 23 ticks logged "skipped". The heartbeat is the evidence that outlives
#: the holder's hang.
TICK_PATH = WATCH_DIR / "watch-tick.json"
LIFETIME_PATH = WATCH_DIR / "watch-lifetime.json"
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


def _atomic_write_json(path: Path, payload: dict, *, durable: bool = False) -> None:
    """Write one JSON state record through the shared atomic writer (K7).

    This launcher runs before the checkout that carries ``driver_core`` is on
    ``sys.path`` (the control record names it), so the shared writer is used
    once it is importable and a local atomic replace otherwise. Without the
    fallback the bootstrapper died at import with ModuleNotFoundError on the
    driver-root-not-found path and wrote no status at all.
    """
    text = json.dumps(payload, indent=2) + "\\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from driver_core import osal as driver_osal
    except ImportError:
        tmp = path.with_name(path.name + ".tmp." + str(os.getpid()))
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return
    driver_osal.atomic_write(str(path), text, backup=False)


def _read_status() -> dict:
    if not STATUS_PATH.is_file():
        return {}
    try:
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


#: States in which status.json claims this watch is running a tick. A claim
#: in one of these states is a claim about a live process under a live
#: control record, and the mirror cure (census c.7463671612 item 4, gate
#: disposition c.7463824245 item 2) holds every status write to both.
#: Measured 2026-12-06: status.json asserted running_tick / enabled=true on
#: dead pid 18204 a full 24 minutes after the ctl stop, because the write
#: path carried the enabled snapshot taken at tick start and never re-read
#: control, so the mirror asserted a state control had already revoked.
RUNNING_STATES = frozenset({"running_tick", "running"})


class StatusMirrorRefused(ValueError):
    """A status write was refused: it disagreed with control or its pid.

    The refusal is the record: a refused write leaves the previous status
    in place rather than asserting a running state the control record or
    the process table contradicts. ``reason`` names the failing leg.
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"status-mirror-refused: {reason}" + (f": {detail}" if detail else ""))
        self.reason = reason


def _pid_alive(pid) -> bool:
    """True when ``pid`` names a process that can still do work.

    A local statement of driver_core.osal.pid_alive's semantics: this
    launcher runs before driver_core is importable (the control record
    names the checkout that carries it), so the probe is stated here once,
    the same reason _resolved_control_path restates the resolver order.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        # PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE.
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # alive, owned by another user
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            stat = fh.read()
        rparen = stat.rfind(")")
        if rparen >= 0 and stat[rparen + 2:rparen + 3] == "Z":
            return False
    except OSError:
        pass
    return True


def _write_status(payload: dict) -> None:
    """The one write path for status.json: a mirror of the control record.

    The record written is DERIVED from control at write time, never from a
    snapshot taken earlier in the tick: ``enabled`` and ``paused`` in the
    payload are replaced by the control record's current values, and an
    ``idle_watching`` claim under a control record that has since been
    disabled (or paused) is written as the ``stopped`` (or ``paused``)
    state it actually is. A payload claiming a running state is REFUSED
    (StatusMirrorRefused; nothing is written) when the fresh control
    record disagrees - disabled, or paused - or when the pid it names is
    absent from the process table; a claim of ``enabled: true`` is refused
    when the control record cannot be read at all. Non-claims (stopped,
    paused, error and readiness-refused records) always write, with the
    derived control fields applied whenever control is readable.
    """
    record = dict(payload)
    running_claim = record.get("state") in RUNNING_STATES
    try:
        control = _read_control()
    except (OSError, ValueError) as error:
        if running_claim or record.get("enabled") is True:
            raise StatusMirrorRefused(
                "control-unreadable",
                f"state={record.get('state')!r} cannot be verified against "
                f"the control record: {error}")
        _atomic_write_json(STATUS_PATH, record)
        return
    derived_enabled = bool(control.get("enabled", False))
    derived_paused = bool(control.get("paused", False))
    if running_claim:
        if not derived_enabled or derived_paused:
            raise StatusMirrorRefused(
                "control-mismatch",
                f"running state {record.get('state')!r} claimed while the "
                f"control record reads enabled={derived_enabled} "
                f"paused={derived_paused}")
        pid = record.get("pid")
        if pid is None or not _pid_alive(pid):
            raise StatusMirrorRefused(
                "pid-absent",
                f"running state {record.get('state')!r} names pid {pid!r}, "
                "which is not a live process")
    record["enabled"] = derived_enabled
    record["paused"] = derived_paused
    if record.get("state") == "idle_watching":
        if not derived_enabled:
            record["state"] = "stopped"
        elif derived_paused:
            record["state"] = "paused"
    _atomic_write_json(STATUS_PATH, record)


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
    # The one record, resolved once above: there is no second path here, so the
    # record the CLI wrote and the record this tick reads cannot differ.
    data = json.loads(CONTROL_PATH.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
        raise ValueError("invalid watch control record")
    return data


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
    handle.write(f"{os.getpid()} {_utc_now()} {_LOCK_TOKEN}\\n")
    handle.flush()
    _atomic_write_json(TICK_PATH, {
        "pid": os.getpid(),
        "started_at": _utc_now(),
        "state": "running",
        "step": "acquired",
        "envelope_seconds": TICK_ENVELOPE_SECONDS,
        "token": _LOCK_TOKEN,
    })
    return handle


#: A tick may hold the lock for its longest legitimate phase budget (780 s plus
#: setup). Past this, a holder is not slow, it is dead in place.
LOCK_BOUND_SECONDS = 20 * 60
#: Per-process token: tells this holder apart from a later process that reused
#: its PID (K7). The tick heartbeat carries the same token.
_LOCK_TOKEN = uuid.uuid4().hex[:12]
#: The tick's own envelope, inside the hard bound so a slow tick names itself
#: before the reaper has to. The watch checks it between steps.
TICK_ENVELOPE_SECONDS = float(os.environ.get("HARNESS_DRIVER_TICK_ENVELOPE", "1020") or 1020)


def lock_expired(stamp: str, now: datetime, bound_seconds: float = LOCK_BOUND_SECONDS) -> bool:
    """Whether the holder recorded in the lock file has outlived the bound.

    The stamp carries pid, start time and (since K7) a per-process token, so
    the parser accepts the two-field legacy stamp and every longer one.
    """
    parts = str(stamp or "").split()
    if len(parts) < 2:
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
    if len(parts) < 2:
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
    terminated = False
    try:
        heartbeat = json.loads(TICK_PATH.read_text(encoding="utf-8"))
        lifetime = heartbeat.get("lifetime") or {}
        if (heartbeat.get("state") == "running" and heartbeat.get("pid") == pid
                and heartbeat.get("started_at") == started and lifetime.get("pid") == pid
                and lifetime.get("identity") == heartbeat.get("identity")):
            launcher_root = str(_read_control().get("driver_root") or DEFAULT_DRIVER_ROOT)
            sys.path.insert(0, launcher_root)
            try:
                from driver_core import process as lifetime_process
                terminated = lifetime_process.stop_watch_lifetime(lifetime)["verified"]
            finally:
                sys.path.pop(0)
    except (OSError, ValueError, ImportError):
        pass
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


def _sweep_state_litter() -> list[str]:
    """Remove aged temp files a dead writer left beside the live state.

    K7: an abnormal exit between ``write`` and ``replace`` leaves the staging
    file behind, and nothing swept it. The shared writer no longer creates
    that litter, and this removes what earlier writers left. Only files older
    than an hour are taken, so a live tick's own staging is never touched.
    """
    try:
        from driver_core import osal as driver_osal
    except ImportError:
        # Bootstrap (the record names the checkout that carries driver_core):
        # sweep the same aged staging files without the shared writer.
        cutoff = datetime.now().timestamp() - 3600
        removed = []
        for candidate in WATCH_DIR.glob("*.tmp.*"):
            try:
                if candidate.stat().st_mtime < cutoff:
                    candidate.unlink()
                    removed.append(candidate.name)
            except OSError:
                continue
        removed.sort()
    else:
        removed = driver_osal.sweep_stale_tempfiles(str(WATCH_DIR), min_age_seconds=3600)
    if removed:
        _append_log(f"[{_utc_now()}] swept stale temp files: {', '.join(removed)}")
    return removed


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

    The producer lives on the driver branch. When it is absent (or fails
    to load), the Step 5 verifier is missing, and ``pinned_runtime_root``
    refuses by name in enforced mode - the pre-cure fallback of running
    the tick from the driver root's unverified bytes is closed.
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


#: The last Step 5 tree-hash comparison this tick made, kept for the launch
#: record: run_tick reads it after pinned_runtime_root resolves, so the
#: comparison (pin, expected, computed) lands in status.json on the proceed
#: path and on the refusal alike.
_LAST_TREE_HASH_CHECK: dict = {}


def _record_tree_hash_check(check: dict | None, pin: dict | None = None) -> dict:
    """Remember a Step 5 comparison (or its absence) for the launch record."""
    global _LAST_TREE_HASH_CHECK
    if check is None:
        _LAST_TREE_HASH_CHECK = {
            "state": "unchecked",
            "pin": str((pin or {}).get("sha") or ""),
            "expected": "", "computed": "", "defect": "",
            "differing_files": [], "anchor": "",
            "detail": ("the runtime-home producer predates the Step 5 "
                       "tree-hash check; this launch is not Step 5-verified "
                       "(the retained legacy path, outside Step 5 credit)"),
        }
    else:
        if check.get("unavailable"):
            state = "unavailable"
        elif check.get("ok"):
            state = "match"
        else:
            state = "mismatch"
        _LAST_TREE_HASH_CHECK = {
            "state": state,
            "pin": check.get("pin", ""),
            "expected": check.get("expected", ""),
            "computed": check.get("computed", ""),
            "defect": check.get("defect", ""),
            "differing_files": check.get("differing_files", []),
            "anchor": check.get("anchor", ""),
            "detail": check.get("detail", ""),
        }
    return _LAST_TREE_HASH_CHECK


def _record_verifier_unavailable(detail: str, pin: str = "") -> dict:
    """Record a Step 5 comparison that could not be made at all.

    The verifier was missing, raised, or could not anchor its expectation
    to the pinned archive: no comparison exists, and Step-5-enforced
    launches refuse on this record by name - never by falling back to
    executing the checkout's unverified bytes.
    """
    return _record_tree_hash_check({
        "pin": pin, "expected": "", "computed": "", "ok": False,
        "defect": "", "differing_files": [], "unavailable": True,
        "detail": detail})


def _record_bind_head_unreadable(detail: str) -> dict:
    """Record a launch refused before any comparison: its HEAD leg is unreadable.

    The root is not a readable git checkout, so there is no commit to pin and
    no manifest to verify against. This is a bind defect, and the record says
    so under its own state - never "unavailable", which is the verifier's
    verdict, because a verifier that was never reached made no verdict.
    """
    global _LAST_TREE_HASH_CHECK
    _LAST_TREE_HASH_CHECK = {
        "state": "not-read",
        "pin": "", "expected": "", "computed": "", "defect": "",
        "differing_files": [], "anchor": "", "detail": detail,
    }
    return _LAST_TREE_HASH_CHECK


def _tree_hash_gate(module, home, pin) -> dict:
    """The Step 5 gate for ``home``: the recorded comparison, match or not.

    A producer module that predates Step 5 carries no ``verify_tree_hash``;
    the gate then records "unchecked" and the launch proceeds exactly as it
    did before - named on the record, never silently assumed. That is the
    retained legacy path, and it is OUTSIDE Step 5 credit: an unchecked
    launch is not a verified one.

    A verifier that raises, or that reports its expectation unavailable,
    records "unavailable" instead: Step-5-enforced launches refuse on it
    by name (see ``pinned_runtime_root``), with no checkout fallback -
    an exception inside the check is evidence about the check, never a
    pass for the tree it failed to examine.
    """
    check_fn = getattr(module, "verify_tree_hash", None)
    if check_fn is None:
        return _record_tree_hash_check(None, pin)
    try:
        check = check_fn(home, pin)
    except Exception as exc:
        check = {"pin": str((pin or {}).get("sha") or ""), "expected": "",
                 "computed": "", "ok": False, "defect": "",
                 "differing_files": [], "unavailable": True,
                 "detail": (f"the Step 5 verifier raised "
                            f"{type(exc).__name__}: {exc}")}
    return _record_tree_hash_check(check, pin)


def _tree_hash_fields() -> dict:
    """The Step 5 comparison as launch-record (status.json) fields."""
    check = _LAST_TREE_HASH_CHECK
    fields = {
        "tree_hash_state": check.get("state", "unchecked"),
        "tree_hash_pin": check.get("pin", ""),
        "tree_hash_expected": check.get("expected", ""),
        "tree_hash_computed": check.get("computed", ""),
        "tree_hash_anchor": check.get("anchor", ""),
    }
    if check.get("defect"):
        fields["tree_hash_defect"] = check["defect"]
        fields["tree_hash_differing_files"] = check.get("differing_files", [])
    return fields


def pinned_runtime_root(driver_root: str) -> tuple[str, str, str, str]:
    """``(root, state, detail, sha)`` for the tree this tick executes (G4).

    The watch runs the code pinned at the driver checkout's HEAD, copied out of
    the dev tree, so an uncommitted edit there is never its input - the twelve
    refusals of 2026-11-27 were exactly that input. A home that already carries
    a verified pin at this HEAD is reused instead of rebuilt.

    States that proceed: "pinned" and "held". States that refuse:
    "driver_root_no_head" (the bind's HEAD leg is unreadable: the root is not
    a git checkout, so no pin, no home and no manifest exist to read),
    "unpublished" (R13), "tree-hash-mismatch" (Step 5), and
    "verifier-unavailable" (the Step 5 follow-on: the verifier was
    missing, raised, or could not anchor its expectation - in enforced
    mode every launch path routes there instead of executing the
    checkout, across reuse, fresh install, held home, and missing
    verifier alike).
    """
    _record_tree_hash_check(None)
    raw_home = os.environ.get("HARNESS_DRIVER_RUNTIME_HOME", "").strip()
    home_root = Path(raw_home) if raw_home else (WATCH_DIR / "runtime")
    sha = _git_head(driver_root)
    if not sha:
        # The bind has three legs - path, HEAD, manifest - and this is the
        # HEAD leg, not a bytes defect. Measured 2026-12-10 (#1064
        # c.7579271168; D05 package section 4): the live control record bound
        # an empty non-repository, and the launch record said
        # "verifier-unavailable" although the Step 5 verifier was never
        # reached. That name sends the repair to the wrong file, so the
        # refusal is its own state, with the path on its face.
        detail = (f"driver_root_no_head: {driver_root} supplies no readable "
                  "Git HEAD, so no pin, no runtime home and no manifest can "
                  "be read for it")
        _record_bind_head_unreadable(detail)
        return (driver_root, "driver_root_no_head", detail, "")
    module = _runtime_home_module(driver_root)
    if module is None:
        _record_verifier_unavailable(
            "the checkout carries no readable scripts/driver_runtime_home.py, "
            "so the Step 5 verifier is missing", sha)
        return (driver_root, "verifier-unavailable",
                "the Step 5 verifier is missing: driver checkout carries no "
                "readable scripts/driver_runtime_home.py", sha)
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
            try:
                held_pin = module.read_pin(covered)
            except Exception as exc:
                _record_verifier_unavailable(
                    f"the held home's pin cannot be read: "
                    f"{type(exc).__name__}: {exc}", pin_sha)
                return (driver_root, "verifier-unavailable",
                        f"{detail}; the held home's Step 5 verification is "
                        f"unavailable ({type(exc).__name__}: {exc}); no "
                        "launch from an unverified tree", sha)
            gate = _tree_hash_gate(module, covered, held_pin)
            if gate["state"] == "mismatch":
                return (driver_root, "unpublished",
                        f"{detail}; the held home fails the Step 5 tree-hash "
                        f"check ({gate['detail']}); no verified home to hold", sha)
            if gate["state"] == "unavailable":
                return (driver_root, "verifier-unavailable",
                        f"{detail}; the held home's Step 5 verification is "
                        f"unavailable ({gate['detail']}); no launch from an "
                        "unverified tree", sha)
            return (str(covered), "held",
                    f"{detail}; holding the verified home {covered.name}",
                    pin_sha or sha)
        return driver_root, "unpublished", f"{detail}; no verified home to hold", sha
    home = home_root / sha[:12]
    try:
        pin = module.read_pin(home)
        if pin and module.verify(home, pin)[0]:
            gate = _tree_hash_gate(module, home, pin)
            if gate["state"] == "mismatch":
                # Step 5: the installed driver_core tree disagrees with the
                # pin it claims. Refuse by name - never re-copy here; repair
                # is a separate install act and the launch is retried.
                return (driver_root, "tree-hash-mismatch",
                        f"install_tree_hash_mismatch: {gate['detail']}", sha)
            if gate["state"] == "unavailable":
                # Step 5 follow-on: the verifier could not anchor its
                # expectation, so this home is unverified whatever its
                # record says. Refuse by name - no checkout fallback.
                return (driver_root, "verifier-unavailable",
                        f"the Step 5 verification is unavailable: "
                        f"{gate['detail']}", sha)
            if registry_arg is not None:
                pin = module.refresh_registry(home, registry_arg)
            return str(home), "pinned", "", str(pin.get("sha") or sha)
        pin = module.install(Path(driver_root), home, sha=sha, registry=registry_arg)
        gate = _tree_hash_gate(module, home, pin)
        if gate["state"] == "mismatch":
            return (driver_root, "tree-hash-mismatch",
                    f"install_tree_hash_mismatch: {gate['detail']}", sha)
        if gate["state"] == "unavailable":
            return (driver_root, "verifier-unavailable",
                    f"the Step 5 verification is unavailable: "
                    f"{gate['detail']}", sha)
    except Exception as exc:
        _record_verifier_unavailable(f"{type(exc).__name__}: {exc}", sha)
        return (driver_root, "verifier-unavailable",
                f"the pinned home could not be established or verified: "
                f"{type(exc).__name__}: {exc}", sha)
    return str(home), "pinned", "", str(pin.get("sha") or sha)


def _scheduler_module(driver_root: str):
    # The authority is pinned code in the driver checkout, imported at run time:
    # an older shim still executes the newest check, which is what lets adoption
    # repair the very shim it is running from.
    #
    # K7: the pinned module imports driver_core at its top level, and this
    # launcher runs from the watch dir with no checkout on sys.path, so the
    # checkout the control record names is put on the path for the import and
    # taken off after it. Measured 2026-12-06 (Dot, DISPATCH 023 tick 4):
    # without it the import raised, the ``except`` below answered None, and
    # every shim proof reported "no scripts/driver_scheduler.py" in a checkout
    # that has one. The suite could not see it because it runs with the
    # checkout importable.
    path = Path(str(driver_root)) / "scripts" / "driver_scheduler.py"
    if not path.is_file():
        return None
    # K7 sentinel cure: a checkout that carries scripts/driver_scheduler.py
    # but no driver_core must be refused BEFORE the import, so an ambient
    # driver_core on the loader's sys.path cannot execute in this process
    # before the refusal. Title-only / path-only presence is never enough;
    # the checkout must carry its own driver_core/__init__.py.
    driver_core_init = Path(str(driver_root)) / "driver_core" / "__init__.py"
    if not driver_core_init.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("harness_driver_scheduler", str(path))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    bootstrap = str(driver_root)
    # Save the original path, put the checkout at the front so its own
    # driver_core wins over any ambient one, and restore afterwards. The
    # pre-check above already refused roots without their own
    # driver_core, so an ambient driver_core can never execute before
    # the refusal.
    saved_path = list(sys.path)
    try:
        if bootstrap in sys.path:
            sys.path.remove(bootstrap)
        sys.path.insert(0, bootstrap)
        spec.loader.exec_module(module)
    except Exception:
        return None
    finally:
        sys.path[:] = saved_path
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
    # No state file: there is no live queue to alert on, and an alert aimed at
    # a retired queue is a comment nobody can post. The caller skips the alert
    # and logs that it could not name a queue. The install-time copy in
    # control.json is NOT consulted (U1): a second designation can disagree
    # with the one the runner posts on, which is the failure this record exists
    # to prevent.
    return ""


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
    try:
        control = _read_control()
    except (OSError, ValueError) as error:
        reason = "CONTROL_FILE_ABSENT" if isinstance(error, FileNotFoundError) else "CONTROL_FILE_UNREADABLE"
        _write_status({"state": "readiness-refused", "last_error": reason,
                                         "exit_code": 5, "last_run": _utc_now()})
        return 5
    lock = _acquire_lock()
    if lock is None:
        expired = _expire_lock()
        if expired:
            _append_log(f"[{_utc_now()}] {expired}")
            # R8: a reaped tick is a named failure, counted and alerted - not a
            # log line nobody reads while status.json still says healthy.
            prior_after = _read_status()
            failures = int(prior_after.get("consecutive_failures") or 0) + 1
            _write_status({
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
            # A later invocation imports its verified pin into a fresh process.
            return 3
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
    _sweep_state_litter()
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

            if not enabled:
                _write_status({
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

            if paused:
                _write_status({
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
                _write_status({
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
                _write_status({
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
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
            if runtime_state == "tree-hash-mismatch":
                # Step 5: the installed driver_core tree does not match the
                # pin it claims (install_tree_hash_mismatch). Refuse by name
                # before anything executes; the comparison is on the launch
                # record. No re-copy happens here - repair is a separate
                # install act, and the launch is then retried.
                err = runtime_detail or "install_tree_hash_mismatch"
                failures = int(prior.get("consecutive_failures") or 0) + 1
                alerted = bool(prior.get("alerted_failure")) or _emit_failure_alert(
                    control, 6, err, failures)
                _append_log(f"[{now}] ERROR {err}")
                _write_status({
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 6,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 6
            if runtime_state == "driver_root_no_head":
                # The bind's HEAD leg: the named driver_root is not a readable
                # git checkout. Refuse under that name - never as a verifier
                # verdict, and with zero worker start, because no pin, home or
                # manifest can be read for such a root.
                err = runtime_detail or (
                    "driver_root_no_head: the checkout supplies no readable HEAD")
                failures = int(prior.get("consecutive_failures") or 0) + 1
                alerted = bool(prior.get("alerted_failure")) or _emit_failure_alert(
                    control, 8, err, failures)
                _append_log(f"[{now}] ERROR {err}")
                _write_status({
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "bind_state": runtime_state,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 8,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 8
            if runtime_state == "verifier-unavailable":
                # Step 5 follow-on: the verifier was missing, raised, or
                # could not anchor its expectation to the pinned archive,
                # so no comparison exists and nothing here is verified.
                # In enforced mode that is a named no-launch refusal -
                # zero worker start, and no fallback to executing the
                # checkout's unverified bytes (the pre-cure "unavailable"
                # proceed path is closed).
                err = "verifier-unavailable: " + (runtime_detail or
                        "the Step 5 verifier is unavailable")
                failures = int(prior.get("consecutive_failures") or 0) + 1
                alerted = bool(prior.get("alerted_failure")) or _emit_failure_alert(
                    control, 7, err, failures)
                _append_log(f"[{now}] ERROR {err}")
                _write_status({
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": 7,
                    "last_error": err,
                    "consecutive_failures": failures,
                    "alerted_failure": alerted,
                })
                if echo:
                    print(err, file=sys.stderr)
                return 7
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
                _write_status({
                    "state": "error",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_home": execute_root,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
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
            from driver_core import process as lifetime_process, osal as lifetime_osal
            from driver_core import watch_readiness as native_readiness

            try:
                readiness = native_readiness.require_watch_readiness(CONTROL_PATH, VBS_PATH, active=True)
            except native_readiness.ReadinessRefused as error:
                _write_status({"state": "readiness-refused", "last_error": str(error),
                                                 "readiness_code": error.code, "exit_code": 5,
                                                 "last_run": _utc_now()})
                return 5
            # Publication and final admission share START/STOP's mutex. A STOP
            # written while the pin was loading wins before any GUI effect.
            with lifetime_osal.audit_path_lock(str(CONTROL_PATH), timeout=30):
                current_control = _read_control()
                if not current_control.get("enabled") or current_control.get("paused"):
                    _write_status({
                        "state": "stopped" if not current_control.get("enabled") else "paused",
                        "pid": os.getpid(), "exit_code": 0, "last_run": _utc_now(),
                        "last_error": "watch admission revoked before driver startup"})
                    return 0
                if LIFETIME_PATH.is_file():
                    prior_lifetime = json.loads(LIFETIME_PATH.read_text(encoding="utf-8"))
                    if not lifetime_process.watch_lifetime_status(prior_lifetime)["verified"]:
                        raise RuntimeError("previous watch lifetime has not been verified empty")
                heartbeat = json.loads(TICK_PATH.read_text(encoding="utf-8"))
                lifetime = lifetime_process.begin_watch_lifetime()
                _atomic_write_json(LIFETIME_PATH, lifetime, durable=True)
                heartbeat.update(identity=lifetime["identity"], lifetime=lifetime)
                _atomic_write_json(TICK_PATH, heartbeat)

            try:
                _write_status({
                    "state": "running_tick",
                    "enabled": enabled,
                    "paused": paused,
                    "driver_root": driver_root,
                    "head_sha": head_sha,
                    "runtime_home": execute_root,
                    "runtime_state": runtime_state,
                    "runtime_detail": runtime_detail,
                    **_tree_hash_fields(),
                    "shim_state": shim.get("state", ""),
                    "shim_sha": shim.get("found_sha", ""),
                    "shim_expected_sha": shim.get("expected_sha", ""),
                    "shim_detail": shim.get("detail", ""),
                    "task_entry": shim.get("task_entry", ""),
                    "pid": os.getpid(),
                    "last_run": now,
                    "exit_code": None,
                    "process_identity": lifetime["identity"],
                    "lifetime": lifetime,
                    "readiness": readiness,
                    "last_error": "",
                    "consecutive_failures": int(prior.get("consecutive_failures") or 0),
                    "alerted_failure": bool(prior.get("alerted_failure")),
                })
            except StatusMirrorRefused as refusal:
                # Control won the race between admission and this write: a
                # stop or pause landed while the pin was loading. Mirror the
                # control record instead of claiming a tick that must not
                # run, and end the tick the way the admission-revoked path
                # above does.
                _append_log(f"[{_utc_now()}] {refusal}")
                try:
                    fresh = _read_control()
                    end_state = "paused" if fresh.get("paused") else "stopped"
                except (OSError, ValueError):
                    end_state = "stopped"
                _write_status({
                    "state": end_state,
                    "pid": os.getpid(), "exit_code": 0, "last_run": _utc_now(),
                    "last_error": str(refusal)})
                return 0

            buf = io.StringIO()
            old_out, old_err = sys.stdout, sys.stderr
            exit_code = 0
            last_error = ""
            try:
                sys.stdout = buf
                sys.stderr = buf
                # Pinned identity: the tick executes scripts/ from the runtime
                # home the pin installed. Drop any "scripts" already loaded
                # from an ambient PYTHONPATH first, so the import below cannot
                # run another tree's code while every surface reads this pin
                # (measured 2026-12-11). execute_root is sys.path[0] here.
                for _stale in [k for k in list(sys.modules)
                               if k == "scripts" or k.startswith("scripts.")]:
                    del sys.modules[_stale]
                from harness import laptop_driver_ctl as _ctl
                windows_freebuff_watch = _ctl._scripts_import(
                    "windows_freebuff_watch", root=execute_root)
                _watch_root = str(Path(
                    windows_freebuff_watch.__file__).resolve().parent.parent)
                if _watch_root != str(Path(execute_root).resolve()):
                    raise RuntimeError(
                        "tick import refused: scripts.windows_freebuff_watch "
                        f"resolved to {windows_freebuff_watch.__file__} "
                        f"(root {_watch_root}), not the pinned runtime "
                        f"home {execute_root}")
                result = windows_freebuff_watch.main()
                if isinstance(result, int):
                    exit_code = result
            except SystemExit as exc:
                code = exc.code
                exit_code = code if isinstance(code, int) else (0 if code is None else 1)
            except native_readiness.ReadinessRefused as exc:
                exit_code, last_error = 5, str(exc)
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
            if exit_code == 5:
                final_state = "readiness-refused"
            _write_status({
                "state": final_state,
                "enabled": enabled,
                "paused": paused,
                "driver_root": driver_root,
                "head_sha": head_sha,
                "runtime_home": execute_root,
                "runtime_state": runtime_state,
                "runtime_detail": runtime_detail,
                **_tree_hash_fields(),
                "shim_state": shim.get("state", ""),
                "shim_sha": shim.get("found_sha", ""),
                "shim_expected_sha": shim.get("expected_sha", ""),
                "shim_detail": shim.get("detail", ""),
                "task_entry": shim.get("task_entry", ""),
                "pid": os.getpid(),
                "last_run": finished,
                "exit_code": exit_code,
                "readiness": readiness,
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
                _write_status({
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
    parser.add_argument("--force", action="store_true", help="Mark an explicitly requested tick")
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


def _scripts_import(name: str, root: str = ""):
    """Import ``scripts.<name>`` from the checkout that owns this code.

    The ctl runs with the watch directory as its cwd (the scheduled task's
    launcher does), so a bare ``from scripts import ...`` resolves only when a
    checkout happens to be on ``sys.path``, and then it may be the wrong one:
    an ambient ``PYTHONPATH`` puts another tree's ``scripts`` package in
    ``sys.modules`` first, and the queue read or the tick then uses code that
    no pin installed. Measured 2026-12-11: both call sites depended on that
    accident.

    ``root`` names the tree to import from. When it is empty, the checkout
    that holds this module wins, then ``HARNESS_DRIVER_RUNTIME_ROOT`` (the
    control record is deliberately NOT read here — see the note at the
    candidate construction below). A ``scripts`` package loaded from a
    different tree is dropped before the import, so the named tree is the one
    that loads. Every root tried is named when none carries the module.
    """
    candidates = []
    if root:
        candidates.append(str(root))
    else:
        candidates.append(str(Path(__file__).resolve().parent.parent))
        # No control read here: this helper runs inside dispatch_issue, and the
        # stop-generation rule counts the reads a start performs. The runtime
        # root the tick published is the only other tree it may need.
        runtime = os.environ.get("HARNESS_DRIVER_RUNTIME_ROOT", "").strip()
        if runtime:
            candidates.append(runtime)
    tried = []
    for candidate in candidates:
        if not (Path(candidate) / "scripts" / "__init__.py").is_file():
            tried.append(f"{candidate} (no scripts/__init__.py)")
            continue
        loaded = sys.modules.get("scripts")
        loaded_root = ""
        if loaded is not None and getattr(loaded, "__file__", None):
            loaded_root = str(Path(loaded.__file__).resolve().parent.parent)
        if loaded_root != str(Path(candidate).resolve()):
            for key in [k for k in list(sys.modules)
                        if k == "scripts" or k.startswith("scripts.")]:
                del sys.modules[key]
        saved = list(sys.path)
        sys.path.insert(0, candidate)
        try:
            return importlib.import_module(f"scripts.{name}")
        except ModuleNotFoundError as exc:
            tried.append(f"{candidate} ({exc})")
        finally:
            sys.path[:] = saved
    raise ModuleNotFoundError(
        f"scripts.{name} is in no known root: " + ("; ".join(tried) or "none given"),
        name=f"scripts.{name}")


def dispatch_issue(control: dict) -> str:
    """The live dispatch queue id, or "" when nothing is designated.

    #684 became comment-capped (GitHub's 2,500 ceiling), so a hardcoded id here
    would keep pointing ctl's status and alerts at a queue that cannot accept a
    comment. The record is the only home (U1): control.json's install-time copy
    is not a second designation, and there is no literal fallback. ``control``
    is accepted for the call sites that already hold it, and is never read for
    the number.

    Absence is reported, not invented: "" means no bus is designated, the
    status surface shows none, and an alert is skipped with its reason logged.
    The acting paths (``freebuff_queue.queue_id``/``claim_ids``/``post``) are
    where absence refuses by name.
    """
    freebuff_queue = _scripts_import("freebuff_queue")
    try:
        return str(freebuff_queue.queue_id())
    except freebuff_queue.QueueStateMissing:
        return ""


def dispatch_issue_number(control: dict) -> int:
    """The designated queue as an int, or 0 for "nothing designated" (U1)."""
    return int(dispatch_issue(control) or 0)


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


def _atomic_write_json(path: Path, data: dict, *, durable: bool = False) -> None:
    """Write one JSON state record through the shared atomic writer (the
    module's one lifecycle; see the definition above for the K7 finding)."""
    del durable
    path.parent.mkdir(parents=True, exist_ok=True)
    driver_osal.atomic_write(str(path), json.dumps(data, indent=2) + "\n",
                             backup=False)


CONTROL_WRITE_LOG_NAME = "control-write-log.jsonl"
CONTROL_WRITER = "harness.laptop_driver_ctl"


def control_write_log_path() -> Path:
    """The append-only write log beside the control record (C2)."""
    return control_path().parent / CONTROL_WRITE_LOG_NAME


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _write_control_record(ctl: dict, *, action: str, by: str | None = None) -> dict:
    """Write the control record: stamped at the write, and logged (C2).

    Two laws meet in this one writer. THE STAMP (gate ruling
    c.7448297577 \u00a72, measured 2026-12-05): ``updated_at`` is a fact about
    the write, so it is read from the system clock here, at the moment of
    writing -- never carried in from a caller's earlier read or
    computation; ``updated_by`` likewise lands here from the caller's
    ``by``. C2: every write appends one line to the write log beside the
    record -- the record's path, this writer, the action, the sha256 of
    the record's bytes before and after the write, the record's
    ``updated_by``, and the timestamp -- so a control claim is checkable
    against writes instead of inferred from mtime; a write whose log
    append fails raises, because an unlogged control write is not a
    state this module will attest.
    """
    if by is not None:
        ctl["updated_by"] = str(by or "harness-ctl")
    ctl["updated_at"] = _utc_now()
    path = control_path()
    before = _file_sha256(path)
    _atomic_write_json(path, ctl, durable=True)
    after = _file_sha256(path)
    entry = {
        "path": str(path),
        "writer": CONTROL_WRITER,
        "action": str(action),
        "before_sha256": before,
        "after_sha256": after,
        "updated_by": ctl.get("updated_by"),
        "timestamp": _utc_now(),
    }
    log = control_write_log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return ctl



def _read_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return dict(default)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        return loaded if isinstance(loaded, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def _read_control_record(default: dict) -> dict:
    try:
        loaded = json.loads(control_path().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return dict(default)
    except (OSError, ValueError) as error:
        raise HarnessError(f"driver watch control record is unreadable: {error}") from error
    if not isinstance(loaded, dict):
        raise HarnessError("driver watch control record must be a JSON object")
    return loaded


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


def _disable_legacy_popup_task() -> None:
    """Disable the legacy popup watcher on every install/control transition."""
    if not _scheduler_enabled():
        return
    _run_ps(
        f"if (Get-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' -ErrorAction SilentlyContinue) "
        f"{{ Disable-ScheduledTask -TaskName '{LEGACY_POPUP_TASK_NAME}' | Out-Null }}"
    )


def _register_watch_task(vbs_path: Path, *, enabled: bool = False) -> bool:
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
        f"-ExecutionTimeLimit (New-TimeSpan -Minutes 5){'' if enabled else ' -Disable'}; "
        f"Register-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -Action $action "
        f"-Trigger @($tLogon, $tRepeat) -Settings $settings "
        f"-Description 'Harness laptop driver watch (hidden, logon + 2-minute ticks)' -Force | Out-Null; "
    )
    _run_ps(script)
    _disable_legacy_popup_task()
    _ = vbs_arg
    return True


def _set_task_state(action: str) -> None:
    if not _scheduler_enabled():
        return
    if action in ("start", "resume"):
        _disable_legacy_popup_task()
        _run_ps(
            f"if (Get-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Enable-ScheduledTask -TaskName '{WATCH_TASK_NAME}' | Out-Null; "
            f"Start-ScheduledTask -TaskName '{WATCH_TASK_NAME}' }}"
        )
    elif action == "stop":
        _disable_legacy_popup_task()
        _run_ps(
            f"if (Get-ScheduledTask -TaskName '{WATCH_TASK_NAME}' -ErrorAction SilentlyContinue) "
            f"{{ Disable-ScheduledTask -TaskName '{WATCH_TASK_NAME}' | Out-Null }}"
        )
    elif action == "run-once":
        _disable_legacy_popup_task()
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


def _tick_age_seconds(tick):
    """How long ago the recorded tick started, or ``None`` when unreadable."""
    raw = str((tick or {}).get("started_at") or "")
    try:
        started = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())


def _recorded_lifetime(heartbeat, status):
    path = watch_dir() / "watch-lifetime.json"
    if path.is_file():
        # An unreadable published record is uncertainty, never a missing job.
        return _read_json(path, {})
    record = heartbeat.get("lifetime") or status.get("lifetime")
    return record if record is None or isinstance(record, dict) else {}


def _recorded_tick_identity(tick: dict, lifetime, heartbeat: dict) -> str:
    """The creation token the running record's pid was started under.

    status.json's own ``process_identity`` is the direct answer. When a record
    carries none - the record that outlived the 01:47Z stop carried no
    identity at all - the token is read from the record that owns the same
    pid: the watch lifetime, then the tick heartbeat. A token is only taken
    from a record naming the pid being judged, so a newer tick's token can
    never be used to condemn an older pid (gate ruling c.7470938460: pid 22456
    was a watch pid at 01:28Z and Kalshi's collector.py at 17:13Z).
    """
    identity = str(tick.get("process_identity") or "")
    if identity:
        return identity
    pid = tick.get("pid")
    if pid is None:
        return ""
    for record in (lifetime, heartbeat):
        if isinstance(record, dict) and record.get("pid") == pid:
            candidate = str(record.get("identity") or "")
            if candidate:
                return candidate
    return ""


def _members_establish_root(members, pid, identity: str) -> bool:
    """Whether a captured member list contains the recorded root it claims.

    The members branch verifies every process it is given, but a list that
    omits the recorded tick proves nothing about that tick however clean it
    is: the root has to be in the list before the list can speak for it
    (gate ruling c.7473253161).
    """
    if pid is None or not identity:
        return False
    return any(isinstance(member, dict) and member.get("pid") == pid
               and str(member.get("identity") or "") == identity
               for member in members or [])


def _stop_proof_is_newer(proof: dict, stop_record: dict) -> bool:
    """Whether a proof was written after the stop record it would supersede.

    Both stamps are UTC ``...Z`` strings, so lexical order is time order. A
    stamp that cannot be read is not newer: unknown age is not evidence, and
    the proof a stop itself writes precedes the record it produces.
    """
    requested = str(proof.get("requested_at") or "")
    recorded = str(stop_record.get("at") or "")
    return bool(requested and recorded and requested > recorded)


def _persisted_stop_verdict(proof: dict, stop_record: dict, *, lifetime) -> dict:
    """What a persisted unverified stop may report now, from verification alone.

    A record that settled into an unverified outcome is the stop's own word
    that it did not prove the tick exited, and nothing about a proof's shape
    changes that. Only a positive verification of this same tick may report
    ``stopped`` over it, and the verifications are the reader's own:

    - a live lifetime read for the record's pid and creation identity;
    - a verified job, tied to the lifetime record naming that same pid,
      identity and job name;
    - captured members that include the recorded root, with every member
      verified exited (the Windows legacy limitation still applies).

    Every other proof, however well-formed, leaves the record's uncertainty
    standing. A payload-shape predicate never clears it, a named job with no
    matching lifetime never clears it, and members that omit the recorded root
    never clear it (gate rulings c.7472213244, c.7472718958, c.7473253161).
    """
    outcome = str(stop_record.get("outcome") or "")
    uncertain = {"state": "stop-unverified", "detail": str(stop_record.get("detail") or "") or (
        f"the recorded stop outcome {outcome} did not prove the tick exited")}
    pid = stop_record.get("tick_pid")
    identity = str(stop_record.get("tick_identity") or "")
    if pid is None or not identity:
        return uncertain
    # The lifetime record that names this same tick, if any: its own read is a
    # live verification, and it is the record a verified job must tie to.
    same_lifetime = (lifetime is not None and lifetime.get("pid") == pid
                     and str(lifetime.get("identity") or "") == identity)
    if same_lifetime:
        status = driver_process.watch_lifetime_status(lifetime)
        if status.get("verified"):
            return {"state": "stopped",
                    "detail": str(status.get("detail")
                                  or "the watch lifetime has no active processes")}
        if status.get("active_processes"):
            return {"state": "stop-pending",
                    "detail": str(status.get("detail") or "child still active")}
    if not isinstance(proof, dict) or not proof:
        return uncertain
    # The proof has to be about this record's tick, and newer than the record:
    # an older proof is the evidence that record already judged.
    if (proof.get("tick_pid") != pid
            or str(proof.get("tick_identity") or "") != identity
            or not _stop_proof_is_newer(proof, stop_record)):
        return uncertain
    if same_lifetime and proof.get("job_verified") is True:
        job_name = str(proof.get("job_name") or "")
        if job_name and job_name == str(lifetime.get("job_name") or ""):
            return {"state": "stopped",
                    "detail": "the watch lifetime has no active processes"}
    members = proof.get("members")
    if isinstance(members, list) and _members_establish_root(members, pid, identity):
        survivors, unknown = _remaining_stop_members(members)
        member_detail = (f"stop verification: live recorded processes={survivors}; "
                         f"uncertain processes={unknown}")
        if survivors:
            return {"state": "stop-pending", "detail": member_detail}
        if unknown:
            return {"state": "stop-unverified", "detail": member_detail}
        if osal.IS_WINDOWS:
            return {"state": "stop-unverified",
                    "detail": "captured legacy processes exited; complete Windows "
                              "watch lifetime is unverified"}
        return {"state": "stopped", "detail": "the captured tick process tree has exited"}
    return uncertain


def driver_watch_status() -> dict:
    """Return the combined local control, last tick, task, and log-tail state."""
    default_ctl = {
        "enabled": False,
        "paused": False,
        "python": DEFAULT_PYTHONW,
        "driver_root": DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": dispatch_issue_number({}),
        "interval_minutes": 2,
    }
    control_error = ""
    try:
        ctl = _read_control_record(default_ctl)
    except HarnessError as error:
        ctl, control_error = default_ctl, str(error)
    tick = _read_json(status_path(), {})
    heartbeat = _read_json(watch_dir() / "watch-tick.json", {})
    lifetime = _recorded_lifetime(heartbeat, tick)
    enabled = bool(ctl.get("enabled", False))
    paused = bool(ctl.get("paused", False))
    effective = "stopped" if not enabled else ("paused" if paused else (tick.get("state") or "running"))
    tick_state = str(tick.get("state") or "")
    stop_record = tick.get("stop") if isinstance(tick.get("stop"), dict) else {}
    running_record = tick_state in RUNNING_RECORD_STATES and tick.get("exit_code") is None
    # A settled record names the pid the stop left behind, so its liveness is
    # read too: a pid still alive under a stopped record is exactly what
    # stop-pending reports, and silence about it would be a stopped claim over
    # a live child (gate ruling c.7470938460).
    tick_alive = (_pid_alive(tick.get("pid"))
                  if (tick.get("pid") and (running_record
                                           or tick_state in SETTLED_RECORD_STATES))
                  else None)
    # One identity comparison over the best token available, for a running
    # claim and for a settled one: a reused pid is not this watch's tick in
    # either, and a live stranger must never read as our running child.
    tick_identity = _recorded_tick_identity(tick, lifetime, heartbeat)
    if tick_alive and tick_identity and tick.get("pid"):
        actual_identity = driver_process.process_identity(tick["pid"])
        if actual_identity and actual_identity != tick_identity:
            tick_alive = False
        elif not actual_identity and tick_alive:
            tick_alive = None
    tick_dead = tick_alive is False
    if enabled and not paused and tick_dead:
        # A dead pid with a running record is not health: name it, never report
        # it. A pause is the owner's act and outranks the tick record; the
        # detail still names the dead pid, so the pause does not hide it.
        effective = "tick-died"
    detail = (f"the last tick recorded pid {tick.get('pid')} but that process is gone"
              if tick_dead else "")
    if not enabled and tick_alive:
        # Disabling future ticks does not stop a child already running. Keep
        # this visible on every refresh until the recorded child is gone.
        effective = "stop-pending"
        detail = (f"the watch is disabled but pid {tick.get('pid')} is still running; "
                  "stopped is not reported until it is gone")
    if not enabled:
        proof = _read_json(watch_dir() / "stop-proof.json", {})
        # A persisted unverified stop is decided by verification, never by the
        # proof's shape: only a positive same-tick exit result can report
        # stopped over it, so no later branch can carry the record to stopped
        # on a predicate (gate rulings c.7472213244, c.7472718958, c.7473253161).
        if str(stop_record.get("outcome") or "") in UNVERIFIED_STOP_OUTCOMES:
            if not tick_alive:
                verdict = _persisted_stop_verdict(proof, stop_record, lifetime=lifetime)
                effective, detail = verdict["state"], verdict["detail"]
            # A live recorded child already reported stop-pending above.
        elif (heartbeat.get("state") == "running" and heartbeat.get("step") == "acquired"
                and not heartbeat.get("lifetime") and heartbeat.get("pid")):
            absence = driver_process.process_absence(heartbeat["pid"])
            effective = "stop-pending" if absence is False else "stop-unverified"
            detail = "the launcher has acquired the tick but has no verified lifetime exit"
        elif lifetime is not None:
            if (proof.get("job_verified") is True and lifetime.get("job_name")
                    and proof.get("job_name") == lifetime.get("job_name")
                    and proof.get("tick_pid") == lifetime.get("pid")
                    and proof.get("tick_identity") == lifetime.get("identity")):
                effective, detail = "stopped", "the watch lifetime has no active processes"
            else:
                outcome = driver_process.watch_lifetime_status(lifetime)
                detail = outcome["detail"]
                if outcome["verified"]:
                    effective = "stopped"
                else:
                    effective = "stop-pending" if outcome.get("active_processes") else "stop-unverified"
        elif ((proof.get("tick_pid") == heartbeat.get("pid")
                and proof.get("tick_identity") == heartbeat.get("identity")
                or proof.get("tick_pid") == tick.get("pid")
                and proof.get("tick_identity") == tick.get("process_identity"))
                and proof.get("members")):
            survivors, unknown = _remaining_stop_members(proof["members"])
            if survivors or unknown:
                effective = "stop-pending" if survivors else "stop-unverified"
                detail = f"stop verification: live recorded processes={survivors}; uncertain processes={unknown}"
            elif osal.IS_WINDOWS:
                effective = "stop-unverified"
                detail = "captured legacy processes exited; complete Windows watch lifetime is unverified"
            else:
                effective = "stopped"
                detail = "the captured tick process tree has exited"
        elif heartbeat.get("state") == "running" and not tick_alive:
            effective = "stop-unverified"
            detail = "the recorded tick has no verified process-tree stop proof; child termination is unverified"
        elif (running_record and tick.get("pid") and (osal.IS_WINDOWS and tick_dead
              or driver_process.process_absence(tick["pid"]) is None)):
            effective = "stop-unverified"
            detail = f"the running tick recorded pid {tick['pid']} without proof of complete process-tree exit"
        elif osal.IS_WINDOWS and tick.get("pid") and tick_state in {"idle_watching", "error"}:
            effective = "stop-unverified"
            detail = "the last legacy tick has no proof of complete Windows watch lifetime exit"
    try:
        task_state = _task_state(WATCH_TASK_NAME)
        legacy_popup_state = _task_state(LEGACY_POPUP_TASK_NAME)
        supervisor_task_state = _task_state(SUPERVISOR_TASK_NAME)
        keepalive_task_state = _task_state(KEEPALIVE_TASK_NAME)
    except HarnessError:
        task_state = legacy_popup_state = "unavailable"
        supervisor_task_state = keepalive_task_state = "unavailable"
    task_inventory = []
    inventory_checked = False
    if _scheduler_enabled():
        try:
            task_inventory = watch_readiness.watch_tasks(watch_readiness.read_task_inventory(),
                                                          watch_dir() / "watch-hidden.vbs")
            inventory_checked = True
        except watch_readiness.ReadinessRefused:
            pass
    enabled_competitors = [row["name"] for row in task_inventory
                           if row["role"] == "competing" and row["enabled"]]
    _disabled_states = {"disabled", "missing", "not-windows-or-disabled"}
    _canonical_states = {"ready", "running", "queued", "disabled"}
    watcher_unified = (
        task_state.lower() in _canonical_states
        and supervisor_task_state.lower() in _disabled_states
        and keepalive_task_state.lower() in _disabled_states
        and legacy_popup_state.lower() in _disabled_states
        and not enabled_competitors
        and (not _scheduler_enabled() or inventory_checked))
    if control_error:
        effective, detail = "stop-unverified", control_error
    elif (effective == "stopped"
          and task_state.lower() not in {"disabled", "missing", "not-windows-or-disabled"}):
        effective, detail = "stop-unverified", f"scheduled watch task state is {task_state}"
    elif (effective == "stopped"
          and (supervisor_task_state.lower() not in {"disabled", "missing", "not-windows-or-disabled"}
               or keepalive_task_state.lower() not in {"disabled", "missing", "not-windows-or-disabled"}
               or legacy_popup_state.lower() not in {"disabled", "missing", "not-windows-or-disabled"})):
        effective, detail = "stop-unverified", (
            f"competing watcher enabled: supervisor={supervisor_task_state}, "
            f"keepalive={keepalive_task_state}, legacy={legacy_popup_state}")
    elif effective == "stopped" and enabled_competitors:
        effective, detail = "stop-unverified", "competing watcher enabled: " + ", ".join(enabled_competitors)
    elif effective == "stopped" and _scheduler_enabled() and not inventory_checked:
        effective, detail = "stop-unverified", "scheduled watch task inventory is unverified"
    return {
        "state": effective,
        "tick_alive": tick_alive,
        "tick_identity_recorded": bool(tick_identity),
        "lifetime": lifetime or {},
        "status_detail": detail,
        "enabled": enabled,
        "paused": paused,
        "driver_root": ctl.get("driver_root", DEFAULT_DRIVER_ROOT),
        "task_name": WATCH_TASK_NAME,
        "task_state": task_state,
        "legacy_popup_task": LEGACY_POPUP_TASK_NAME,
        "legacy_popup_state": legacy_popup_state,
        "supervisor_task": SUPERVISOR_TASK_NAME,
        "supervisor_task_state": supervisor_task_state,
        "keepalive_task": KEEPALIVE_TASK_NAME,
        "keepalive_task_state": keepalive_task_state,
        "watch_tasks": task_inventory,
        "task_inventory_checked": inventory_checked,
        "watcher_unified": watcher_unified,
        "competing_watchers": enabled_competitors,
        "last_run": tick.get("last_run"),
        "exit_code": tick.get("exit_code"),
        "pid": tick.get("pid"),
        "consecutive_failures": int(tick.get("consecutive_failures") or 0),
        "head_sha": tick.get("head_sha") or "",
        "runtime_home": tick.get("runtime_home") or "",
        "runtime_state": tick.get("runtime_state") or "unknown",
        "runtime_detail": tick.get("runtime_detail") or "",
        "dispatch_issue": dispatch_issue_number(ctl),
        "last_error": tick.get("last_error") or "",
        "readiness": tick.get("readiness"),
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


def _remaining_stop_members(members):
    """Prove each captured process gone, distinguishing PID reuse and outage."""
    survivors, unknown = [], []
    for member in members:
        pid, identity = member.get("pid"), member.get("identity")
        current = driver_process.process_identity(pid)
        absence = driver_process.process_absence(pid)
        # A different nonempty creation token proves the captured process is
        # gone even when its PID is now owned by somebody else.
        if identity and current and current != identity:
            continue
        if absence is True:
            continue
        if not identity or absence is None:
            unknown.append(pid)
        elif current == identity:
            survivors.append(pid)
        else:
            unknown.append(pid)
    return survivors, unknown


def driver_watch_control(action: str, *, driver_root: str | None = None, by: str = "harness-ctl",
                         owner_authorized: bool = False) -> dict:
    """Apply one declared watch control action and return the updated status."""
    if str(action or "").strip().lower() == "status":
        return driver_watch_status()
    verb = str(action or "").strip().lower()
    generation = (control_authority.stop_generation(_read_control_record({}))
                  if owner_authorized and verb in {"start", "resume", "run-once"} else None)
    try:
        # GUI requests, CLI processes and installer share this retained
        # cross-process lock. The scheduler operation belongs to the same
        # transaction as the control write: an older start must never enable
        # the task after a newer stop has disabled it.
        with driver_osal.audit_path_lock(str(control_path()), timeout=30):
            return _driver_watch_control_locked(
                action, driver_root=driver_root, by=by, owner_authorized=owner_authorized,
                owner_stop_generation=generation)
    except OsalError as error:
        raise HarnessError(f"driver watch control unavailable: {error}") from error


def record_owner_stop_request(comment_id: int, reason: str) -> dict:
    """Persist an authenticated oversight stop without claiming a child exited.

    Called from the watch's own action guards, including child processes. It
    must not terminate its parent or wait for itself while holding the mutex.
    The controlling process separately proves termination before any STOP ACK.
    """
    with driver_osal.audit_path_lock(str(control_path()), timeout=30):
        ctl = _read_control_record({})
        source = f"owner-github-{int(comment_id)}"
        resumed_comment = ctl.get("owner_resumed_stop_comment")
        if isinstance(resumed_comment, int) and int(comment_id) <= resumed_comment:
            return {"owner_stop_active": False}
        if ctl.get("owner_stop_comment") != int(comment_id) or ctl.get("enabled", False):
            ctl = control_authority.record_stop(ctl, by=source)
            ctl.update(owner_stop_comment=int(comment_id), owner_stop_reason=str(reason))
            _write_control_record(ctl, action="owner-stop", by=source)
        _set_task_state("stop")
        return dict(driver_watch_status(), owner_stop_active=True)


RETIRED_DISPATCHES_KEY = "retired_dispatches"
RETIREMENT_TRANSCRIPTS_KEY = "retirement_transcripts"


def _retirement_name(dispatch_id) -> str:
    """The name a retirement is written under, or a refusal.

    The skip reads names casefolded and stripped, so the writer stores the id
    the way a dispatch presents it (a comment id or a DISPATCH ID) rather than
    guessing a canonical form. An empty name is refused here, not written: a
    retirement that names nothing cannot be honored by any reader.
    """
    name = str(dispatch_id or "").strip().strip("`")
    if not name:
        raise HarnessError("a retirement must name the dispatch it retires")
    return name


def retire_dispatch(dispatch_id, *, ruling: str = "", reason: str = "",
                    by: str = "harness-ctl") -> dict:
    """Transcribe a ruled retirement into the dispatch control file, in one act.

    A8 (#295 c.7424578801, canary defect (i)): a retirement, once ruled, was
    never transcribed by any code path. A census found no writer at all, so the
    watcher's ``dispatch_retired`` skip could only honor what the file already
    carried - and it did not carry #7266893401, retired by ruling, quiet only
    because its claim had settled and the attempt cap refused it.

    The write is the act: the ID and the ruling that retired it land in one
    atomic write, under the same cross-process lock every control verb takes, so
    a tick never sees a retirement without its provenance. A repeat retirement
    of the same name is the same record, not a second act. The scope fence is
    deliberate: this writes the record the skip already reads, and does not
    widen the skip's kind scope (a separate registered residual).
    """
    name = _retirement_name(dispatch_id)
    with driver_osal.audit_path_lock(str(control_path()), timeout=30):
        # The transcript's ``at`` is the write's own moment, so it is read after
        # the lock is held rather than before the wait (a stamp taken ahead of
        # the write is the defect the STAMP item names).
        at = _utc_now()
        ctl = _read_control_record({})
        retired = [str(item).strip() for item in (ctl.get(RETIRED_DISPATCHES_KEY) or ())
                   if str(item).strip()]
        if name not in retired:
            retired.append(name)
        ctl[RETIRED_DISPATCHES_KEY] = retired
        transcripts = ctl.get(RETIREMENT_TRANSCRIPTS_KEY)
        if not isinstance(transcripts, list):
            transcripts = []
        record = {"dispatch": name, "ruling": str(ruling or "").strip(),
                  "reason": str(reason or "").strip(), "by": str(by or ""), "at": at}
        transcripts = [item for item in transcripts
                       if isinstance(item, dict)
                       and str(item.get("dispatch") or "") != name]
        transcripts.append(record)
        ctl[RETIREMENT_TRANSCRIPTS_KEY] = transcripts
        _write_control_record(ctl, action="retire-dispatch", by=by)
    return {"dispatch": name, "retired_dispatches": retired, "transcript": record}


def _driver_watch_control_locked(action: str, *, driver_root: str | None = None,
                                 by: str = "harness-ctl", owner_authorized: bool = False,
                                 owner_stop_generation=None) -> dict:
    verb = str(action or "").strip().lower()
    if verb not in VALID_ACTIONS:
        raise HarnessError(f"unsupported driver-watch action {action!r}; choose from {list(VALID_ACTIONS)}")
    if verb == "status":
        return driver_watch_status()
    ctl = _read_control_record({
        "enabled": False,
        "paused": False,
        "python": DEFAULT_PYTHONW,
        "driver_root": driver_root or DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": dispatch_issue_number({}),
        "interval_minutes": 2,
    })
    # Preserve the authority of legacy owner records before updating the
    # writer name (pause, install or another stop cannot downgrade the hold).
    if control_authority.stop_authority(ctl) == "owner":
        ctl["stop_authority"] = "owner"
    if driver_root:
        ctl["driver_root"] = driver_root
    readiness = None
    if verb in ("start", "resume", "run-once"):
        # An owner STOP outranks every operator path (measured 2026-12-02: the CLI
        # enabled at 19:49:24Z and an owner stop landed 74s later; nothing in the
        # code stopped a later operator start from overriding it).
        if owner_authorized and control_authority.stop_generation(ctl) != owner_stop_generation:
            error = HarnessError("STOP_GENERATION_CHANGED: a newer STOP holds the watch")
            error.kind = "STOP_GENERATION_CHANGED"
            raise error
        refusal = control_authority.start_refusal(ctl, owner_authorized=owner_authorized)
        if refusal:
            raise HarnessError(refusal)
        try:
            readiness = watch_readiness.require_watch_readiness(control_path(), watch_dir() / "watch-hidden.vbs")
        except watch_readiness.ReadinessRefused as reason:
            error = HarnessError(str(reason))
            error.kind = reason.code
            error.watch_tasks = reason.tasks
            raise error from reason
    if verb in ("start", "resume"):
        ctl = control_authority.record_start(ctl, by=by, owner_authorized=owner_authorized)
    elif verb == "pause":
        ctl["paused"] = True
    elif verb == "stop":
        ctl = control_authority.record_stop(ctl, by=by)
    _write_control_record(ctl, action=verb, by=by)
    if verb != "stop":
        _set_task_state(verb)
        result = driver_watch_status()
        if readiness is not None:
            result["readiness"] = readiness
        return result
    scheduler_error = ""
    try:
        _set_task_state(verb)
    except HarnessError as error:
        scheduler_error = str(error)
    result = _stop_recorded_watch(by=by)
    if scheduler_error:
        result["scheduler_error"] = scheduler_error
    return result


def _stop_tick_identity(tick: dict, status: dict) -> dict:
    """The tick a legacy stop is stopping: its pid and its creation token.

    A pid number is not an identity. Measured 2026-12-07 (gate ruling
    c.7470938460): pid 22456 was this watch's tick at 01:28Z and Kalshi's
    ``collector.py`` at 17:13Z, and the record written against it named only
    the number. The token is read from the record that owns the pid -
    status.json's ``process_identity``, else the tick heartbeat's ``identity``
    - preferring a record that claims a running tick, so a stopped record's
    leftovers cannot stand in for a live one.
    """
    entries = []
    pid = None
    for source, record in (("status", status), ("heartbeat", tick)):
        if not isinstance(record, dict):
            continue
        if pid is None and record.get("pid") is not None:
            pid = record.get("pid")
        identity = str(record.get("process_identity") or record.get("identity") or "")
        if not identity:
            continue
        claims_running = str(record.get("state") or "") in RUNNING_RECORD_STATES
        entries.append((0 if claims_running else 1, source, record.get("pid"), identity))
    if not entries:
        return {"pid": pid, "identity": "", "source": ""}
    entries.sort(key=lambda entry: entry[0])
    _, source, entry_pid, identity = entries[0]
    return {"pid": entry_pid if entry_pid is not None else pid,
            "identity": identity, "source": source}


def _tick_identity_evidence(pid, identity: str) -> dict:
    """Whether the live process table still holds the recorded token.

    ``verified``: pid holds the recorded token, so it is the process the
    record names. ``mismatch``: pid is alive under a different token, so the
    recorded tick has exited and its number was reused - proof of exit, never
    a reason to kill. Neither is set when the token cannot be read: unknown is
    not evidence of anything, least of all a stop.
    """
    evidence = {"tick_pid": pid, "tick_identity": str(identity or ""),
                "probe_identity": "", "verified": False, "mismatch": False,
                "detail": ""}
    if not evidence["tick_identity"]:
        evidence["detail"] = (f"pid {pid} has no recorded creation identity"
                              if pid is not None else "no tick process is recorded")
        return evidence
    if pid is None:
        evidence["detail"] = "a creation identity is recorded without a pid"
        return evidence
    probe = str(driver_process.process_identity(pid) or "")
    evidence["probe_identity"] = probe
    if not probe:
        evidence["detail"] = f"the creation identity of pid {pid} could not be read"
    elif probe == evidence["tick_identity"]:
        evidence["verified"] = True
        evidence["detail"] = f"pid {pid} holds the recorded creation identity"
    else:
        evidence["mismatch"] = True
        evidence["detail"] = (f"pid {pid} is not the recorded tick: it holds creation "
                              f"identity {probe}, not {evidence['tick_identity']}")
    return evidence


def _stop_outcome(*, evidence: dict, terminated: bool, pid, lifetime, tick: dict,
                  status: dict, refusal: str) -> tuple:
    """What the stop proved, as ``(state, outcome, detail)`` in one place.

    ``stopped`` is claimed only for what the stop verified: the watch lifetime
    emptied under its own recorded job, the recorded tick's pid is gone on a
    platform whose process table proves it, the recorded tick is provably gone
    because the pid now holds another creation identity, or no tick process
    was recorded at all. When the creation identity cannot be established the
    record says so instead - a stop that could not name the tick it stopped
    has not proved the stop.
    """
    if lifetime is not None:
        if terminated:
            return ("stopped", "terminated",
                    f"the watch lifetime ended; recorded tick pid {pid} is no longer running")
        return ("stop-unverified", "lifetime-unverified",
                refusal or "the watch lifetime's termination is unverified")
    if terminated:
        return ("stopped", "terminated",
                f"the recorded tick pid {pid} terminated under its recorded creation identity")
    if evidence["mismatch"]:
        return ("stopped", "identity-mismatch",
                f"{evidence['detail']}; the recorded tick had already exited and was not killed")
    if pid is not None and not osal.pid_alive(pid):
        if osal.IS_WINDOWS and not evidence["verified"]:
            return ("stop-unverified", "exited-unverified",
                    f"the recorded tick pid {pid} is gone; its creation identity and "
                    "full process tree were not proved")
        return ("stopped", "exited", f"the recorded tick pid {pid} is gone")
    if (pid is None and not evidence["tick_identity"]
            and str(status.get("state") or "") not in RUNNING_RECORD_STATES
            and str(tick.get("state") or "") != "running"):
        return ("stopped", "no-tick-recorded",
                "no tick process was recorded; there was nothing running to stop")
    if not evidence["tick_identity"]:
        return ("stop-unverified", "identity-unavailable",
                "the stop could not establish the creation identity of the tick it was "
                "stopping" + (f" ({refusal})" if refusal else "")
                + "; the running record is not a proven stop")
    return ("stop-unverified", "unverified",
            refusal or "the recorded tick's termination is unverified")


def _write_stopped_status(record: dict) -> dict:
    """Supersede status.json with the stop's own record, in one atomic write.

    One ``os.replace`` of a staged sibling (``driver_osal.atomic_write``),
    never a truncate-then-write, so a reader sees the predecessor's complete
    record or the stop's complete record and never half of either. The
    predecessor's running claim cannot survive it - the bar the gate set: a
    stop that leaves its predecessor's running record standing has not stopped
    on the record (c.7470938460). ``enabled`` and ``paused`` are re-derived
    from the control record at this write, so the stopped record cannot assert
    an authority control has revoked (the mirror law the tick's own writer
    keeps).
    """
    payload = dict(record)
    try:
        control = _read_control_record({})
    except HarnessError:
        control = {}
    payload["enabled"] = bool(control.get("enabled", False))
    payload["paused"] = bool(control.get("paused", False))
    _atomic_write_json(status_path(), payload, durable=True)
    return payload


def _stop_recorded_watch(*, by: str = "") -> dict:
    started = time.monotonic()
    # STOPPED is a claim about the child, not about the task state: stop the
    # recorded tick and verify it. A tick that started before the stop was
    # still holding its lock when control.json said enabled=false (measured
    # 2026-12-02: tick 19:49:29Z, stop 19:50:39Z), so disabling the task alone
    # is not a stop. The pid is killed only when the tick record agrees it is
    # the running tick, by creation identity: a reused pid is not ours to kill,
    # and the record must name the process it stopped rather than the number
    # that process used to hold (gate ruling c.7470938460).
    tick = _read_json(watch_dir() / "watch-tick.json", {})
    status = _read_json(status_path(), {})
    lifetime = _recorded_lifetime(tick, status)
    if lifetime is not None:
        recorded = {"pid": lifetime.get("pid"),
                    "identity": str(lifetime.get("identity") or ""),
                    "source": "lifetime"}
    else:
        recorded = _stop_tick_identity(tick, status)
    pid = recorded["pid"] if recorded["pid"] is not None else (status.get("pid") or tick.get("pid"))
    # Verified before anything is killed: this evidence is what the stop record
    # will claim, so it is gathered while the process still holds its identity.
    evidence = _tick_identity_evidence(pid, recorded["identity"])
    terminated = False
    kill_refusal = ""
    if lifetime is not None:
        pid = lifetime.get("pid") or pid
        outcome = driver_process.stop_watch_lifetime(lifetime, timeout=5.0)
        terminated = bool(outcome.get("verified"))
        _atomic_write_json(watch_dir() / "stop-proof.json", {
            "tick_pid": lifetime.get("pid"), "tick_identity": lifetime.get("identity"),
            "job_name": lifetime.get("job_name"), "job_verified": terminated,
            "identity_source": recorded["source"],
            "identity_verified": evidence["verified"],
            "identity_mismatch": evidence["mismatch"],
            "probe_identity": evidence["probe_identity"],
            "detail": outcome.get("detail"), "requested_at": _utc_now()}, durable=True)
        if not terminated:
            kill_refusal = str(outcome.get("detail") or "watch lifetime termination unverified")
    elif pid and osal.pid_alive(pid):
        age = _tick_age_seconds(tick)
        identity = recorded["identity"]
        if (tick.get("pid") == pid and tick.get("state") == "running"
                and identity and evidence["verified"]):
            try:
                members = driver_process.process_tree(pid)
                if (not members or members[0].get("identity") != identity
                        or any(not member.get("identity") for member in members)):
                    raise OsalError("process-tree creation identities are incomplete")
                _atomic_write_json(watch_dir() / "stop-proof.json", {
                    "tick_pid": pid, "tick_identity": identity,
                    "members": members, "requested_at": _utc_now()})
                if driver_process.process_identity(pid) != identity:
                    raise OsalError("tick creation identity changed before termination")
                terminated = driver_process.terminate_owned(
                    pid, identity, timeout=3.0, members=members)
            except OsalError as error:
                kill_refusal = f"pid {pid}: process-tree identity is unverified: {error}"
        else:
            kill_refusal = (f"pid {pid} is alive but does not match the recorded tick "
                            f"(tick pid={tick.get('pid')!r}, state={tick.get('state')!r}, "
                            f"age={age!r}, creation identity matched={evidence['verified']}); "
                            f"refusing to kill it [{evidence['detail']}]")
    state, stop_outcome, stop_detail = _stop_outcome(
        evidence=evidence, terminated=terminated, pid=pid, lifetime=lifetime,
        tick=tick, status=status, refusal=kill_refusal)
    at = _utc_now()
    stop_record = {
        "at": at,
        "by": str(by or "harness-ctl"),
        "tick_pid": pid,
        "tick_identity": evidence["tick_identity"],
        "identity_source": recorded["source"],
        "identity_verified": bool(evidence["verified"]),
        "identity_mismatch": bool(evidence["mismatch"]),
        "probe_identity": evidence["probe_identity"],
        "pid_alive": bool(osal.pid_alive(pid)) if pid is not None else None,
        "outcome": stop_outcome,
        "detail": stop_detail,
        "kill_refused": bool(kill_refusal),
    }
    # One record, one atomic replace: the running claim and the stop that
    # supersedes it land in the same commit of status.json, so no reader can
    # see a stopped control record beside a standing running one.
    write_error = ""
    try:
        _write_stopped_status({
            "state": state,
            "pid": pid,
            "process_identity": evidence["tick_identity"],
            "last_run": status.get("last_run") or tick.get("last_run") or "",
            "head_sha": status.get("head_sha") or "",
            "stopped_at": at,
            "stop": stop_record,
            "last_error": "" if state == "stopped" else stop_detail,
        })
    except (OSError, OsalError) as error:
        write_error = f"the stop record could not be written: {error}"
    result = driver_watch_status()
    result["child_gone"] = result["state"] == "stopped"
    result["child_pid"] = pid
    result["child_terminated"] = terminated
    result["child_wait_seconds"] = round(time.monotonic() - started, 2)
    result["stop_record"] = stop_record
    if kill_refusal:
        result["child_kill_refusal"] = kill_refusal
    if write_error:
        result["status_write_error"] = write_error
    return result


def install_laptop_watch(
    *, driver_root: str | None = None, pythonw: str = DEFAULT_PYTHONW, python_exe: str = DEFAULT_PYTHON,
) -> dict:
    """Materialize the standalone hidden watch wrapper templates in the watch directory."""
    try:
        with driver_osal.audit_path_lock(str(control_path()), timeout=30):
            return _install_laptop_watch_locked(
                driver_root=driver_root, pythonw=pythonw, python_exe=python_exe)
    except OsalError as error:
        raise HarnessError(f"driver watch install unavailable: {error}") from error


def _install_laptop_watch_locked(
    *, driver_root: str | None = None, pythonw: str = DEFAULT_PYTHONW, python_exe: str = DEFAULT_PYTHON,
) -> dict:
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
    ctl = _read_control_record({
        "enabled": False,
        "paused": False,
        "python": pythonw,
        "driver_root": driver_root or DEFAULT_DRIVER_ROOT,
        "repo": "Treystu/harness",
        "dispatch_issue": dispatch_issue_number({}),
        "interval_minutes": 2,
    })
    if control_authority.stop_authority(ctl) == "owner":
        ctl["stop_authority"] = "owner"
    if driver_root:
        ctl["driver_root"] = driver_root
    # A control.json written before the queue rolled over keeps its old
    # dispatch_issue forever, because the defaults above only seed a new file.
    # Measured 2026-11-28: the live queue was #844 while control.json still said
    # 684, the capped issue, so any consumer that reads the field instead of the
    # queue file targets a queue that cannot accept a comment.
    # The value comes from the one bus record (U1); the write goes through the
    # module's single writer so the install lands stamped and in the C2 log.
    ctl["dispatch_issue"] = dispatch_issue_number(ctl)
    _write_control_record(ctl, action="install", by="install")
    task_registered = _register_watch_task(vbs, enabled=ctl.get("enabled") is True)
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
    parser.add_argument("--retire-dispatch", metavar="DISPATCH", default="",
                        help="Transcribe a ruled retirement into the control file")
    parser.add_argument("--ruling", default="",
                        help="The ruling (comment id or url) that retired the dispatch")
    parser.add_argument("--reason", default="", help="Why the dispatch is retired")
    opts = parser.parse_args(argv)
    try:
        if opts.retire_dispatch:
            result = retire_dispatch(opts.retire_dispatch, ruling=opts.ruling,
                                     reason=opts.reason,
                                     by="owner-cli" if opts.owner else "cli")
            if opts.json:
                print(json.dumps(result, indent=2))
            else:
                print(f"retired {result['dispatch']}; "
                      f"retired_dispatches={result['retired_dispatches']}")
            return 0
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
