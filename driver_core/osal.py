"""The ONE place driver-core talks to the operating system.

This module exists because the alternative is always worse. A subprocess call
written inline in an executor, and the same call written in a perception
adapter, and the same call in a CLI, each develop their own idea of what an
argument list looks like on the platform they happen to be run on -- and the
divergence only ever shows up on the platform nobody tested.

So the rules are boring and total:

* **No shell, ever.** Every call is an argv list. A shell turns a path
  containing a space or a forward slash into a syntax problem on one platform
  and not another, and it turns a filename into an injection point.
* **No platform probes outside this file.** ``os.name`` and ``sys.platform``
  appear here and nowhere else; ``tests/test_osal_boundary.py`` fails the
  build if another module reaches for them.
* **Divergences are declared, not discovered.** Where platforms genuinely
  differ, the answer is a named constant and a comment, so a reader learns
  the rule instead of inferring it from a bug.

Screen capture and synthetic input are here for the same reason. Synthetic
input is *not* implemented here, and that is a decision rather than an
omission: this package declares which kinds of input exist and refuses
everything it cannot honestly perform, but the mechanism that moves a mouse
is supplied by the embedding application. Two reasons, and the second is the
one that matters:

* **A backend is a supply chain.** Synthesising input needs platform APIs --
  ``SendInput`` on Windows, Accessibility on macOS, XTest on Linux -- and each
  of those arrives as a dependency or as ``ctypes`` against a DLL whose ABI
  is not yours to depend on. A driver that acts on a machine is the last
  place to add one.
* **Registration controls existence.** What this machine is permitted to
  touch is a policy decision belonging to whoever deploys the driver, not a
  library default. A host that never registers a clicker cannot have one,
  which means no bug in this package's consent handling can conjure one.

So :func:`send_input` is a *declaration* with a pluggable backend. Unregistered
is the default state, and it refuses -- loudly, by name -- rather than
appearing to succeed while doing nothing.
"""
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import errno
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass

from .activation import activation_refusal
from .lineage import RECYCLED, UNKNOWN, judge
from .errors import OsalError
from .png import decodable as decodable_png
from .png import dimensions as png_dimensions_of_bytes

_INPUT_CAPABILITY_LOCK = threading.RLock()

#: Passed as ``send_input(backend=...)`` to mean "whatever is registered".
USE_REGISTERED_INPUT_BACKEND = object()

#: How long a child process may run before it is killed.
DEFAULT_TIMEOUT = 30

#: How long an application launcher may take to hand off before it is killed.
#: A launcher that has not returned in three seconds is not going to: the
#: action fails rather than occupying the step, which is what "spawn timeout:
#: 3s or fail" means in the vocabulary's own terms.
LAUNCH_TIMEOUT = 3.0

#: The largest stdout we will read from a child, in bytes. A command that
#: prints without bound must not be able to exhaust memory in the driver.
MAX_CAPTURE_BYTES = 1 << 20

#: Declared platform support. Anything absent here is refused rather than
#: attempted, and the refusal says so by name.
SUPPORTED = ("linux", "darwin", "windows")

_AUDIT_PATH_LOCKS = {}
_AUDIT_PATH_LOCKS_GUARD = threading.Lock()

#: Suffix for the copy ``atomic_write`` leaves beside the file it replaced.
#: A mutating action that cannot be undone by hand is a mutating action that
#: should not have been declared ``MUTATING`` rather than ``IRREVERSIBLE``,
#: so overwriting backs up first. Named, so a backup is identifiable rather
#: than an anonymous ``.tmp``.
BACKUP_SUFFIX = ".driverbak"

#: Declared divergences.
#: Windows console programs need the CREATE_NO_WINDOW flag or they flash a
#: console window on every invocation, which is unacceptable for a driver
#: that polls in a loop.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def platform_name():
    """``linux``, ``darwin`` or ``windows``. The only platform answer here."""
    if sys.platform.startswith("win") or os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return f"unknown:{sys.platform}"


#: How long one audit-sidecar lock may be waited for before the wait is named
#: as a failure, in seconds. The critical sections holding it are a whole-chain
#: read, a verify and an fsync'd append; on a loaded machine that is seconds.
#: ``msvcrt.LK_LOCK`` waits only ten (10 x 1 s) and then raises
#: ``OSError: [Errno 36] Resource deadlock avoided`` - measured 2026-11-28: a
#: held lock made an append die after 9.1 s while three spawned appenders
#: raced one audit file, so one child exited 1 and the concurrent-append test
#: read ``[0, 1, 0]``. A single LK_LOCK is not a lock wait under load.
AUDIT_LOCK_TIMEOUT_SECONDS = 120.0

#: First poll interval for the byte lock, doubled per miss up to a cap. Short
#: enough that an uncontended append pays almost nothing for the retry shape.
AUDIT_LOCK_POLL_SECONDS = 0.005
AUDIT_LOCK_POLL_MAX_SECONDS = 0.05

#: What Windows reports while another process holds the byte lock: EACCES when
#: the range is locked, EDEADLK when the OS decides the wait would not progress.
_AUDIT_LOCK_CONTENTION = frozenset({13, 36})


#: What POSIX ``flock`` reports when another process holds the lock.
_POSIX_LOCK_CONTENTION = frozenset(
    {errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)})


def _wait_for_lock(acquire, lock_path, timeout, contention):
    """Call ``acquire`` until it succeeds, ``contention`` or the deadline says so.

    Polling rather than blocking is what makes the wait long on Windows (where
    ``LK_LOCK`` stops after ten one-second attempts) and bounded on POSIX (where
    a blocking ``flock`` would wait forever). A wait that really does outlast
    the deadline fails with the lock, the timeout and the last OS error in the
    message instead of a bare ``Errno 36``. The clock is ``perf_counter`` on
    purpose: tests mock ``time.monotonic`` to pin product budgets, and the lock
    wait must not consume their scripted readings.
    """
    deadline = time.perf_counter() + timeout
    delay = AUDIT_LOCK_POLL_SECONDS
    while True:
        try:
            acquire()
            return
        except OSError as exc:
            if exc.errno not in contention:
                raise
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise OsalError(
                    f"audit lock {lock_path} stayed held for {timeout:.1f}s; "
                    f"refusing to append without the lock (last error: {exc})"
                ) from exc
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, AUDIT_LOCK_POLL_MAX_SECONDS)


def _lock_windows(handle, lock_path, timeout):
    """Take the Windows byte lock, waiting rather than sampling ten times."""
    import msvcrt

    def acquire():
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    _wait_for_lock(acquire, lock_path, timeout, _AUDIT_LOCK_CONTENTION)


def _lock_posix(handle, lock_path, timeout):
    """Take the POSIX advisory lock with the same bounded wait."""
    import fcntl
    _wait_for_lock(
        lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB),
        lock_path, timeout, _POSIX_LOCK_CONTENTION)


@contextmanager
def audit_path_lock(path, timeout=None):
    """Lock one audit path across threads and processes.

    ``timeout`` bounds the lock wait on every platform, so a held sidecar is a
    named failure rather than a silent one on Windows or an unbounded stall on
    POSIX.

    All reads that establish an audit snapshot and writes based on that
    snapshot use the same persistent sidecar lock. The sidecar is not removed
    after release because another process could then lock a different inode.
    """
    if not path:
        yield
        return

    canonical = os.path.normcase(
        os.path.realpath(os.path.abspath(os.fsdecode(path))))
    with _AUDIT_PATH_LOCKS_GUARD:
        thread_lock = _AUDIT_PATH_LOCKS.setdefault(
            canonical, threading.RLock())

    lock_path = canonical + ".lock"
    directory = os.path.dirname(lock_path)
    if directory:
        os.makedirs(directory, exist_ok=True)

    with thread_lock:
        # The sidecar is never seeded and never removed. Seeding it was a race:
        # two appenders could both find it empty and write byte 0, and the
        # loser's write landed on the byte the winner had just locked - measured
        # 2026-11-28 as `handle.flush()` raising `PermissionError: [Errno 13]` in
        # a spawned appender that exited 1. The byte bought nothing:
        # ``msvcrt.locking`` locks byte 0 of an empty file perfectly well, and
        # POSIX ``flock`` needs no byte at all.
        with open(lock_path, "a+b") as handle:
            handle.seek(0)

            platform = platform_name()
            if platform == "windows":
                import msvcrt

                _lock_windows(handle, lock_path,
                              AUDIT_LOCK_TIMEOUT_SECONDS if timeout is None else timeout)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            elif platform in ("linux", "darwin"):
                import fcntl

                _lock_posix(handle, lock_path,
                            AUDIT_LOCK_TIMEOUT_SECONDS if timeout is None else timeout)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            else:
                raise OsalError(
                    f"audit path locks are unsupported on {platform}")


def _read_capped(handle, max_bytes):
    """Read at most ``max_bytes`` from ``handle``; report the full size.

    Returns ``(text, produced_bytes)``. ``produced_bytes`` is the size the
    child actually wrote, so a caller can see that it was given a prefix;
    it is ``None`` when the size cannot be established.
    """
    handle.flush()
    handle.seek(0, os.SEEK_END)
    produced = handle.tell()
    handle.seek(0)
    kept = handle.read(max_bytes)
    return kept.decode("utf-8", "replace"), produced


def run(argv, *, cwd=None, timeout=DEFAULT_TIMEOUT, env=None, input_text=None,
        max_bytes=MAX_CAPTURE_BYTES):
    """Run one command as an argv list, with no shell.

    Returns a result object rather than raising, so a caller can tell a
    non-zero exit (an answer) from a missing binary or a timeout (a failure
    to ask). Those two deserve different handling and a bare
    :class:`FileNotFoundError` does not preserve the distinction once it has
    been caught somewhere four frames up.
    """
    if isinstance(argv, str):
        raise TypeError(
            "run() takes an argv list, not a string; a string would be "
            "handed to the platform shell, which is exactly what this "
            "module exists to prevent")
    argv = list(argv)
    if not argv:
        raise ValueError("argv must not be empty")
    if input_text is not None and not isinstance(input_text, str):
        # Caught here rather than surfacing as an AttributeError from inside
        # the encode() call four lines down, which reads as a bug in this
        # module rather than as the caller's mistake.
        raise TypeError(
            f"input_text must be str or None, got {type(input_text).__name__}")

    child_env = None
    if env:
        child_env = dict(os.environ)
        child_env.update(env)

    popen_kwargs = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
    }
    if input_text is None:
        popen_kwargs["stdin"] = subprocess.DEVNULL
    # When input_text is given, `input=` below installs the stdin pipe itself.
    # Passing both is rejected by subprocess, and doing so meant the
    # input_text path raised ValueError on every platform -- a parameter that
    # looked like it worked and had never once been exercised.
    if platform_name() == "windows":
        popen_kwargs["creationflags"] = CREATE_NO_WINDOW

    # Spool both pipes to disk instead of buffering them in memory. Reading
    # through ``PIPE`` meant ``communicate()`` held the child's *entire*
    # output before the cap was ever consulted, so a command that printed
    # without bound exhausted the driver's memory at a 1 MiB cap -- the exact
    # failure ``MAX_CAPTURE_BYTES`` says it prevents.
    with tempfile.TemporaryFile() as out_file, \
            tempfile.TemporaryFile() as err_file:
        popen_kwargs["stdout"] = out_file
        popen_kwargs["stderr"] = err_file
        try:
            completed = subprocess.run(
                argv, input=(input_text.encode("utf-8")
                             if input_text is not None else None),
                timeout=timeout, env=child_env, check=False, **popen_kwargs)
        except FileNotFoundError:
            return ProcessResult(0, False, "", "", f"not found: {argv[0]}",
                                 reason="not_found")
        except subprocess.TimeoutExpired:
            return ProcessResult(0, False, "", "",
                                 f"timed out after {timeout}s",
                                 reason="timeout")
        except OSError as exc:
            return ProcessResult(0, False, "", "", f"failed to start: {exc}",
                                 reason="os_error")

        stdout, produced = _read_capped(out_file, max_bytes)
        stderr, _ = _read_capped(err_file, max_bytes)

    truncated = produced is not None and produced > max_bytes
    detail = ""
    if truncated:
        detail = (f"output truncated: {produced} bytes produced, "
                  f"{max_bytes} kept")
    return ProcessResult(completed.returncode, completed.returncode == 0,
                         stdout, stderr, detail,
                         truncated=truncated, captured_bytes=produced)


class ProcessResult:
    """One child process's outcome."""

    __slots__ = ("returncode", "ok", "stdout", "stderr", "error", "reason",
                 "truncated", "captured_bytes")

    def __init__(self, returncode, ok, stdout, stderr, error, reason="",
                 truncated=False, captured_bytes=None):
        self.returncode = returncode
        self.ok = ok
        self.stdout = stdout
        self.stderr = stderr
        self.error = error
        self.reason = reason
        #: True when the child produced more than the capture cap allowed.
        #: Carried rather than inferred: a caller handed a prefix cannot tell
        #: it from a complete answer, which is the failure this module exists
        #: to prevent (see ``http_get`` for the same rule on the wire).
        self.truncated = truncated
        #: How many bytes the child actually produced, when it is known.
        self.captured_bytes = captured_bytes

    def to_dict(self):
        return {"returncode": self.returncode, "ok": self.ok,
                "stdout": self.stdout, "stderr": self.stderr,
                "error": self.error, "reason": self.reason,
                "truncated": self.truncated,
                "captured_bytes": self.captured_bytes}

    def __repr__(self):
        return f"ProcessResult(rc={self.returncode}, ok={self.ok})"


def pid_alive(pid) -> bool:
    """True when ``pid`` names a process that can still do work.

    On POSIX a killed child stays visible as a zombie until its parent waits,
    and ``os.kill(pid, 0)`` succeeds for it. A zombie cannot run anything, so
    it is reported dead here; STOPPED is a claim about the child, not about a
    directory entry (measured on CircleCI: terminate returned False for a
    child it had already killed because the test had not reaped it).
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":  # the OS boundary; this module owns the probe
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD))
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


def process_absence(pid):
    """True means exited, False means alive, None means OS proof unavailable."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return True if ctypes.get_last_error() == 87 else None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value != 259
        finally:
            kernel.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return fields[0] == "Z"
    except FileNotFoundError:
        # An unsupported platform has no /proc either: do not call that exit.
        return True if os.path.isdir("/proc/self") else None
    except (OSError, IndexError):
        return None


def process_identity(pid) -> str:
    """OS creation token for a process, or empty when it cannot be proved.

    Unlike liveness, this token survives repeated reads but never PID reuse.
    Unknown is deliberately distinct from proof that a recorded child exited.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return ""
            created = times[0].dwLowDateTime | (times[0].dwHighDateTime << 32)
            return f"windows:{created}" if created else ""
        finally:
            kernel.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as handle:
            boot = handle.read().strip()
        # Field 22 is starttime; fields starts at field 3 (state).
        return f"linux:{boot}:{int(fields[19])}" if boot else ""
    except (OSError, ValueError, IndexError):
        return ""


def _process_parent_snapshot():
    """One OS process-parent census; failures never masquerade as an empty tree."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for name in ("Process32FirstW", "Process32NextW"):
            function = getattr(kernel, name)
            function.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
            function.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
        if snapshot in (None, ctypes.c_void_p(-1).value):
            raise OsalError("process snapshot unavailable")
        rows = []
        try:
            entry = Entry()
            entry.dwSize = ctypes.sizeof(entry)
            if not kernel.Process32FirstW(snapshot, ctypes.byref(entry)):
                raise OsalError("process snapshot unreadable")
            while True:
                rows.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID)))
                if not kernel.Process32NextW(snapshot, ctypes.byref(entry)):
                    if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                        raise OsalError("process snapshot incomplete")
                    break
        finally:
            kernel.CloseHandle(snapshot)
        return rows
    try:
        names = os.listdir("/proc")
    except OSError as exc:
        raise OsalError(f"process snapshot unavailable: {exc}") from exc
    rows = []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8") as handle:
                fields = handle.read().rsplit(")", 1)[1].split()
            rows.append((int(name), int(fields[1])))
        except FileNotFoundError:
            continue  # process exited during the census
        except (OSError, ValueError, IndexError) as exc:
            raise OsalError(f"process snapshot incomplete for {name}") from exc
    return rows


def process_tree_audit(pid) -> dict:
    """Capture root and descendants, and record every lineage refusal.

    ``members`` is exactly the list :func:`process_tree` returns. ``excluded``
    names each candidate the creation-time guard refused, once each, with the
    parent row it was attached to and the reason, so a census reports the refusal
    instead of silently losing a row. ``unknown`` names members whose creation
    token was missing or unreadable; they stay in ``members`` with an empty
    identity, the pre-existing contract that keeps uncertainty visible.

    Raises when the root identity or the census is unavailable.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError) as exc:
        raise OsalError("invalid process tree root") from exc
    identity = process_identity(pid)
    if not identity:
        raise OsalError("process tree root identity unavailable")
    parents = _process_parent_snapshot()
    found = {pid: identity}
    excluded = []
    settled = set()
    unknown = []
    changed = True
    while changed:
        changed = False
        for child, parent in parents:
            if child in found or child in settled or parent not in found:
                continue
            token = process_identity(child)
            decision, reason = judge(found[parent], token)
            if decision == RECYCLED:
                # A stale PPID row can point at a reused parent. A process that
                # predates its supposed parent is not its child, and must never
                # join the lineage a termination walk is built from. Settle it
                # once: an unsettled refusal is re-judged on every pass.
                settled.add(child)
                excluded.append({"pid": child, "identity": token,
                                 "parent_pid": parent, "reason": reason})
                continue
            if decision == UNKNOWN:
                unknown.append({"pid": child, "identity": token,
                                "parent_pid": parent, "reason": reason})
            found[child] = token
            changed = True
    if process_identity(pid) != identity:
        raise OsalError("process tree root changed during snapshot")
    return {"members": [{"pid": child, "identity": token}
                        for child, token in found.items()],
            "excluded": excluded,
            "unknown": unknown}


def process_tree(pid) -> list[dict]:
    """Capture root and descendants before termination, retaining creation IDs.

    Raises when the root identity or census is unavailable. Missing child tokens
    remain empty in the result, requiring the caller to report uncertainty. A
    candidate whose creation time falls outside its supposed parent's lifetime is
    refused by :func:`driver_core.lineage.judge` and never appears here; read the
    refusals with :func:`process_tree_audit`.
    """
    return process_tree_audit(pid)["members"]

def terminate_owned(pid, identity, timeout=3.0, members=None) -> bool:
    """Terminate a creation-identified root while retaining its OS lifetime.

    Windows validates every captured process before signaling retained handles.
    This terminates a snapshot; it cannot contain newly spawned descendants.
    Other platforms fail closed until an equivalent lifetime handle is used.
    """
    if not identity:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name != "nt":
        # Linux pidfds retain the exact process even if its numeric PID is
        # recycled. Keep the pre-existing POSIX root-stop behavior without a
        # racy numeric-PID signal; descendant lifetime ownership is separate.
        import signal
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            return False
        descriptor = None
        try:
            descriptor = os.pidfd_open(pid)
            if process_identity(pid) != identity:
                return False
            signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if process_absence(pid) is True or process_identity(pid) not in ("", identity):
                    return True
                time.sleep(0.05)
            return process_absence(pid) is True
        except (OSError, ValueError):
            return False
        finally:
            if descriptor is not None:
                os.close(descriptor)
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handles = []
    try:
        captured = [{"pid": pid, "identity": identity}]
        captured.extend(member for member in members or () if member.get("pid") != pid)
        for member in captured:
            if member["pid"] == os.getpid():
                return False
            handle = kernel.OpenProcess(0x1000 | 0x100000 | 0x0001, False, member["pid"])
            if not handle:
                if member["pid"] != pid and process_absence(member["pid"]) is True:
                    continue
                return False
            handles.append((member["pid"], handle))
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return False
            created = times[0].dwLowDateTime | (times[0].dwHighDateTime << 32)
            if member.get("identity") != f"windows:{created}":
                return False
        if len(handles) > 1:
            try:
                parents = dict(_process_parent_snapshot())
            except OsalError:
                return False
            retained = {key for key, _ in handles}
            for child, handle in handles[1:]:
                if kernel.WaitForSingleObject(handle, 0) == 0:
                    continue
                ancestry = set()
                while child in retained and child not in ancestry and child != pid:
                    ancestry.add(child)
                    child = parents.get(child)
                if child != pid:
                    return False
        signaled = True
        for _, handle in handles:
            if kernel.WaitForSingleObject(handle, 0) != 0 and not kernel.TerminateProcess(handle, 125):
                signaled = kernel.WaitForSingleObject(handle, 0) == 0 and signaled
        deadline = time.monotonic() + timeout
        return signaled and all(kernel.WaitForSingleObject(
            handle, max(0, int((deadline - time.monotonic()) * 1000))) == 0 for _, handle in handles)
    finally:
        for _, handle in reversed(handles):
            kernel.CloseHandle(handle)


_WATCH_LIFETIMES = []  # Retained until OS process exit, never closed early.
_WATCH_JOB_PREFIX = "Global\\HarnessDriverWatch-"


def _watch_job_api():
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("per_process", ctypes.c_longlong), ("per_job", ctypes.c_longlong),
                    ("flags", w.DWORD), ("min_working", ctypes.c_size_t),
                    ("max_working", ctypes.c_size_t), ("active_limit", w.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Io(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("reads", "writes", "other", "read_bytes", "write_bytes", "other_bytes")]

    class Limits(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", Io), ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                    ("peak_job", ctypes.c_size_t)]

    class Accounting(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in ("user", "kernel", "period_user", "period_kernel")]
        _fields_ += [(name, w.DWORD) for name in ("faults", "total", "active", "terminated")]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ((ctypes.c_void_p, w.LPCWSTR), w.HANDLE),
        "OpenJobObjectW": ((w.DWORD, w.BOOL, w.LPCWSTR), w.HANDLE),
        "SetInformationJobObject": ((w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD), w.BOOL),
        "QueryInformationJobObject": ((w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p), w.BOOL),
        "AssignProcessToJobObject": ((w.HANDLE, w.HANDLE), w.BOOL),
        "IsProcessInJob": ((w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)), w.BOOL),
        "TerminateJobObject": ((w.HANDLE, w.UINT), w.BOOL),
        "OpenProcess": ((w.DWORD, w.BOOL, w.DWORD), w.HANDLE),
        "GetCurrentProcess": ((), w.HANDLE),
        "CloseHandle": ((w.HANDLE,), w.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
    return ctypes, w, kernel, Limits, Accounting


def begin_watch_lifetime():
    """Contain this Windows watch and all descendants in one private lifetime.

    Assignment must precede driver input or child launch. The default token
    DACL owns the named object; the random global name is an identifier, never
    authority. Breakaway is not enabled. Failure permits no desktop work.
    """
    if os.name != "nt":
        raise OsalError("watch lifetime containment is unavailable on this platform")
    import uuid
    ctypes, _w, kernel, Limits, _Accounting = _watch_job_api()
    name = _WATCH_JOB_PREFIX + uuid.uuid4().hex
    identity = process_identity(os.getpid())
    if not identity:
        raise OsalError("watch root creation identity unavailable")
    handle = kernel.CreateJobObjectW(None, name)
    if not handle:
        raise OsalError(f"watch job creation failed: {ctypes.get_last_error()}")
    assigned = False
    try:
        if ctypes.get_last_error() == 183:
            raise OsalError("watch job name already exists")
        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise OsalError(f"watch job limits unavailable: {ctypes.get_last_error()}")
        if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
            raise OsalError(f"watch job assignment unavailable: {ctypes.get_last_error()}")
        assigned = True
        # Once assigned, closing the handle would kill this process before it
        # could persist status. The OS closes it on exit and kills survivors.
        _WATCH_LIFETIMES.append(handle)
        member = _w.BOOL()
        if not kernel.IsProcessInJob(kernel.GetCurrentProcess(), handle, ctypes.byref(member)) or not member.value:
            raise OsalError("watch job membership could not be verified")
        return {"job_name": name, "pid": os.getpid(), "identity": identity}
    finally:
        if not assigned:
            kernel.CloseHandle(handle)


def watch_lifetime_status(record):
    """Inspect the named lifetime without terminating it."""
    return _watch_lifetime_outcome(record, terminate_job=False, timeout=0)


def stop_watch_lifetime(record, timeout=5.0):
    """End the one attested lifetime; return explicit zero-member proof."""
    return _watch_lifetime_outcome(record, terminate_job=True, timeout=timeout)


def _watch_lifetime_outcome(record, *, terminate_job, timeout):
    if os.name != "nt":
        return {"verified": False, "detail": "watch job containment unsupported"}
    ctypes, w, kernel, _Limits, Accounting = _watch_job_api()
    if not isinstance(record, dict):
        return {"verified": False, "detail": "watch job record is unreadable"}
    name, pid, identity = record.get("job_name"), record.get("pid"), record.get("identity")
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"verified": False, "detail": "watch root PID is invalid"}
    token = name.removeprefix(_WATCH_JOB_PREFIX) if isinstance(name, str) else ""
    if (pid <= 0 or (terminate_job and pid == os.getpid())
            or len(token) != 32 or name != _WATCH_JOB_PREFIX + token
            or any(character not in "0123456789abcdef" for character in token)
            or not isinstance(identity, str) or not identity.startswith("windows:")
            or not identity.removeprefix("windows:").isdigit()):
        return {"verified": False, "detail": "watch job identity is incomplete"}
    job = kernel.OpenJobObjectW(0x0004 | (0x0008 if terminate_job else 0), False, name)
    if not job:
        missing = ctypes.get_last_error() == 2
        current_identity = process_identity(pid)
        if missing and (process_absence(pid) is True or (current_identity and current_identity != identity)):
            return {"verified": True, "active_processes": 0, "detail": "watch lifetime no longer exists"}
        return {"verified": False, "detail": "watch lifetime cannot be opened or verified"}
    root = None
    try:
        if terminate_job:
            root = kernel.OpenProcess(0x1000, False, pid)
            if not root or process_identity(pid) != identity:
                return {"verified": False, "detail": "watch root creation identity is unverified"}
            member = w.BOOL()
            if not kernel.IsProcessInJob(root, job, ctypes.byref(member)) or not member.value:
                return {"verified": False, "detail": "watch root is not a member of the named lifetime"}
            if not kernel.TerminateJobObject(job, 125):
                return {"verified": False, "detail": f"watch job termination failed: {ctypes.get_last_error()}"}
        deadline = time.monotonic() + timeout
        while True:
            info = Accounting()
            if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                return {"verified": False, "detail": "watch lifetime membership is unreadable"}
            if info.active == 0:
                return {"verified": True, "active_processes": 0, "detail": "watch lifetime has no active processes"}
            if time.monotonic() >= deadline:
                return {"verified": False, "active_processes": info.active, "detail": "watch lifetime still has active processes"}
            time.sleep(0.05)
    finally:
        if root:
            kernel.CloseHandle(root)
        kernel.CloseHandle(job)


def terminate(pid, timeout=3.0) -> bool:
    """Stop ``pid`` and its children; return True once it is gone.

    Windows terminates the root and captured descendants through validated
    handles. POSIX sends SIGTERM and polls :func:`pid_alive`. Callers must
    confirm the PID is the recorded child; this never signals this process.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if not pid_alive(pid):
        return True
    if os.name == "nt":  # the OS boundary; this module owns the signal
        try:
            members = process_tree(pid)
        except OsalError:
            return False
        return terminate_owned(pid, members[0]["identity"], timeout=timeout, members=members)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        except OSError:
            return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


# ---- protected processes and fenced termination -------------------------
# The standing rule (#995 c.7447681783 Part 1, owner order 2026-12-05): a
# named set of owner-approved processes is never terminated, signalled,
# suspended or starved by any seat, lane, or the driver itself, under any
# cleanup, stand-down, re-stop or census act. The rule exists because of
# a near-kill: a pythonw process was recorded as a "watch task residual"
# on its PID alone and only an access-denied stood between that record
# and a wrong termination -- the process was the Omada Syslog Receiver,
# an approved service (gate ruling #295 c.7404745675). PIDs are reused;
# a PID number is not identification.
#
# So a process act of any kind first gathers identity evidence -- image
# path, command line, and the creation record (:func:`process_identity`)
# -- and the termination entry point in this section consults the
# registry below before it signals anything. An entry matches on the
# image base name plus, where the entry declares them, command-line
# fragments: the image alone cannot tell the syslog receiver's pythonw
# from any other pythonw on the machine. A target whose evidence cannot
# be gathered in full is *unidentified*, and an unidentified target is
# refused exactly like a protected one: the caller discharges
# unconfirmed and never terminates. Over-matching is the safe direction
# for this registry -- the cost of a false match is a refused act, never
# a wrong kill.

#: The protected-process registry, as data. One home: a process joins
#: this set by an owner-approved ruling naming it, and leaves it the
#: same way. ``images`` are executable base names, matched
#: case-insensitively; ``command_line_fragments`` are substrings of
#: which at least one must appear in the command line (an empty tuple
#: declares that the image alone is the identity).
PROTECTED_PROCESSES = (
    {"name": "omada-syslog-receiver",
     "images": ("pythonw.exe",),
     "command_line_fragments": ("syslog",)},
    {"name": "omada-viz-servers",
     "images": ("python.exe", "pythonw.exe"),
     "command_line_fragments": ("omada",)},
    {"name": "freebuff-app",
     "images": ("freebuff.exe",),
     "command_line_fragments": ()},
    {"name": "verification-process-watch-collectors",
     "images": ("python.exe", "pythonw.exe"),
     "command_line_fragments": ("process-watch", "process_watch")},
)

#: The outcomes :func:`terminate_guarded` can return. Declared so a
#: caller (and a filing) can assert against the set rather than a
#: spelling it has to guess at.
TERMINATE_GUARDED_OUTCOMES = ("terminated", "refused_protected",
                              "refused_unidentified", "failed")


def _windows_process_command_line(handle):
    """The command line of an open Windows process, or ``None``.

    Read via ``NtQueryInformationProcess`` info class 60
    (ProcessCommandLineInformation), which hands back a UNICODE_STRING
    followed by the string itself inside the caller's buffer. A first
    call that reports the buffer too small is retried once at the size
    it names; anything else unreadable is ``None``, which the caller
    reads as unidentified rather than as an empty command line.
    """
    import ctypes
    from ctypes import wintypes

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = (("Length", wintypes.USHORT),
                    ("MaximumLength", wintypes.USHORT),
                    ("Buffer", wintypes.LPWSTR))

    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    query = ntdll.NtQueryInformationProcess
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                      wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
    query.restype = wintypes.ULONG
    size = 8192
    for _attempt in range(2):
        buffer = ctypes.create_string_buffer(size)
        needed = wintypes.ULONG(0)
        status = query(handle, 60, buffer, size, ctypes.byref(needed))
        if status == 0:
            header = UNICODE_STRING.from_address(ctypes.addressof(buffer))
            if not header.Buffer or not header.Length:
                return None
            return ctypes.wstring_at(header.Buffer, header.Length // 2)
        if status != 0xC0000023 or not needed.value or needed.value <= size:
            return None  # not a size report: genuinely unreadable
        size = int(needed.value)
    return None


def _windows_process_image_and_command(pid):
    """``(image_path, command_line)`` for one Windows process, else Nones."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL,
                                   wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD))
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    # PROCESS_QUERY_LIMITED_INFORMATION.
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None, None
    try:
        image = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if not kernel.QueryFullProcessImageNameW(handle, 0, image,
                                                 ctypes.byref(size)):
            return None, None
        return image.value, _windows_process_command_line(handle)
    finally:
        kernel.CloseHandle(handle)


def _posix_process_image_and_command(pid):
    """``(image_path, command_line)`` for one POSIX process, else Nones."""
    try:
        image_path = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None, None
    if image_path.endswith(" (deleted)"):
        image_path = image_path[: -len(" (deleted)")]
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None, None
    command_line = raw.replace(b"\0", b" ").decode("utf-8",
                                                   "replace").strip()
    return image_path, command_line or None


def process_evidence(pid):
    """Identity evidence for one process, or ``None`` when unprovable.

    The evidence is the triple the protected-process rule requires --
    image path, command line, creation record -- read at the moment of
    the read. ``None`` is a load-bearing answer, not a failure to be
    defaulted past: any element that cannot be established makes the
    process unidentified, and an unidentified process is not a target.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    identity = process_identity(pid)
    if not identity:
        return None
    if os.name == "nt":
        image_path, command_line = _windows_process_image_and_command(pid)
    else:
        image_path, command_line = _posix_process_image_and_command(pid)
    if not image_path or not command_line:
        return None
    image = image_path.replace("\\", "/").rsplit("/", 1)[-1]
    return {"pid": pid, "image_path": image_path, "image": image,
            "command_line": command_line, "identity": identity}


def protected_process_name(evidence):
    """The registry name ``evidence`` matches, or ``None``.

    Matching is on evidence, never on a PID: the image base name must be
    one the entry declares, and where the entry declares command-line
    fragments at least one must appear. ``None`` evidence matches
    nothing -- the caller treats that case as unidentified before it
    gets here.
    """
    if not isinstance(evidence, dict):
        return None
    image = str(evidence.get("image") or "").replace("\\", "/")
    image = image.rsplit("/", 1)[-1].casefold()
    command_line = str(evidence.get("command_line") or "").casefold()
    if not image:
        return None
    for entry in PROTECTED_PROCESSES:
        if image not in entry["images"]:
            continue
        fragments = entry["command_line_fragments"]
        if fragments and not any(fragment in command_line
                                 for fragment in fragments):
            continue
        return entry["name"]
    return None


def terminate_guarded(pid, *, evidence=None, terminator=None):
    """Terminate one process behind the protected-process fence.

    Returns ``(outcome, detail)`` with outcome one of
    :data:`TERMINATE_GUARDED_OUTCOMES`. The order is the rule: evidence
    first, registry second, signal last -- and the signal is only ever
    :func:`terminate_owned` carrying the evidence's creation record, so
    the process signalled is the process evidenced, not whatever now
    holds its PID. A protected target and an unidentified target are
    both refusals: the terminator is not invoked for either, and the
    caller discharges unconfirmed rather than terminated.

    ``evidence`` may be supplied when the caller already holds a fresh
    read (the close path evidences the foreground process before its
    gesture); it is re-checked against ``pid`` here, and a mismatch is
    unidentified, not a rounding error. ``terminator`` is a test seam: a
    zero-argument callable returning whether the termination completed.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return "refused_unidentified", f"{pid!r} is not a process id"
    if evidence is None:
        evidence = process_evidence(pid)
    if (not evidence or evidence.get("pid") != pid
            or not evidence.get("identity")):
        return ("refused_unidentified",
                f"process {pid}: identity evidence (image path, command "
                f"line, creation record) could not be established; an "
                f"unidentified process is never terminated")
    name = protected_process_name(evidence)
    if name is not None:
        return ("refused_protected",
                f"process {pid} is the protected {name} "
                f"({evidence['image']}: {evidence['command_line']}); "
                f"termination refused under the standing rule")
    if terminator is None:
        def terminator():
            return terminate_owned(pid, evidence["identity"])
    if terminator():
        return ("terminated",
                f"process {pid} ({evidence['image']}) terminated behind "
                f"the protected-process check")
    return ("failed",
            f"process {pid} ({evidence['image']}) was identified and "
            f"unprotected, but the termination did not complete")


def foreground_window_process():
    """Identity evidence for the foreground window's process, or ``None``.

    The close path's targeting read: it names *which* process a
    termination fallback would act on, in the evidence form the fence
    requires, before any fallback is considered. Windows-only today --
    the fallback it feeds is the WinUI 3 close cure -- and ``None``
    everywhere else, which the caller reads as "no fallback available",
    never as "target anything".
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None
    return process_evidence(pid.value)


def _windows_window_record(user32, hwnd):
    """One window's identity record, or ``None`` when it has no title.

    The record joins the window's own facts (title, class, and its
    screen rectangle) to its owning process's evidence triple, because
    a window is identified by all of them together: a title alone is
    shared by every dialog an application opens, a process alone owns
    many windows -- the document window and its save dialog are the
    pair this join exists to tell apart -- and two dialogs of one
    process can share title, class, and process at once, told apart
    only by where they are. The rectangle is ``None`` when the
    platform read fails, and a record without one cannot discriminate
    between such twins.
    """
    import ctypes
    from ctypes import wintypes

    length = user32.GetWindowTextLengthW(hwnd)
    if not length:
        return None
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    class_buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_buffer, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = None
    window_rect = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(window_rect)):
        rect = [int(window_rect.left), int(window_rect.top),
                int(window_rect.right - window_rect.left),
                int(window_rect.bottom - window_rect.top)]
    record = {"title": buffer.value, "window_class": class_buffer.value,
              "pid": int(pid.value) if pid.value else None,
              "rect": rect,
              "image": None, "image_path": None, "command_line": None,
              "identity": None}
    if pid.value:
        evidence = process_evidence(pid.value)
        if evidence is not None:
            record.update(evidence)
    return record


def foreground_window():
    """The foreground window's identity record, or ``None``.

    The window-level sibling of :func:`foreground_window_process`: the
    same process evidence, joined to the foreground window's title and
    class, so a caller can prove the foreground is one *specific*
    window of the target process -- the save dialog rather than the
    document window behind it -- and not merely some window the target
    owns. Windows-only today, like the read it extends; ``None``
    everywhere else and whenever the window cannot be evidenced.
    """
    if os.name != "nt":
        return None
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    from ctypes import wintypes

    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    return _windows_window_record(user32, hwnd)


def _windows_set_last_error(value):
    """Clear the thread's Win32 last-error, where the platform has one.

    ``ctypes.set_last_error`` is imported from ``_ctypes`` only where
    CPython carries the Win32 thread error, so it does not exist at
    all on a POSIX runner -- and the enumeration reads below still run
    there, against a scripted ``user32``, in the tests that exercise
    the Windows path without a Windows host. The clear-and-read pair
    is declared so a failed call is distinguishable from one that
    returned nothing; where the pair is absent the clear is inert
    rather than an ``AttributeError``, and :func:
    `_windows_last_error` answers ``None`` -- its unevidenced value.
    """
    import ctypes

    clear = getattr(ctypes, "set_last_error", None)
    if clear is not None:
        clear(value)


def _windows_last_error():
    """The thread's Win32 last-error, or ``None`` where there is none."""
    import ctypes

    read = getattr(ctypes, "get_last_error", None)
    if read is None:
        return None
    return read()


def visible_windows():
    """Every visible titled top-level window's identity record.

    A list of :func:`foreground_window`-shaped records, one per visible
    window that carries a title. This is the enumeration a caller
    locates a specific window in -- a dialog that exists but does not
    hold the foreground is invisible to every foreground read and
    present here. Windows-only today; ``None`` where the platform
    cannot enumerate, which a caller reads as unprovable, never as
    "no windows".
    """
    if os.name != "nt":
        return None
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    from ctypes import wintypes

    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    records = []
    enum_proc_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            record = _windows_window_record(user32, hwnd)
            if record is not None:
                records.append(record)
        return True

    _windows_set_last_error(0)
    if not user32.EnumWindows(enum_proc_type(visit), 0):
        # A failed enumeration is not an enumeration with no
        # results: the records gathered so far are a partial census
        # of the desktop, and a window the census never reached
        # would read as "not there" on evidence that was never
        # complete. The Win32 error is read first, before any later
        # call can overwrite it; this read's contract carries the
        # failure as None -- its declared unevidenced answer.
        _windows_last_error()
        return None
    return records


def _select_parent(candidates, bound):
    """The one candidate that IS ``bound``, or ``None``.

    ``candidates`` is a list of ``(hwnd, record)`` pairs and ``bound``
    is a window record: the match is on the window's full identity --
    title, class, the owning process's (pid, identity), and the screen
    rectangle -- because each proper subset is shared: two save
    dialogs of one process carry the same title, class, and process
    evidence, and only the rectangle tells them apart. A bound record
    whose rectangle is missing cannot discriminate between such
    twins, so it matches nothing; zero or several full matches are
    likewise ``None``. An ambiguous parent is unprovable, never a
    guess -- the caller reads ``None`` as exactly that.
    """
    if not isinstance(bound, dict):
        return None
    bound_rect = bound.get("rect")
    if not (isinstance(bound_rect, list) and len(bound_rect) == 4):
        return None
    matches = []
    for hwnd, record in candidates:
        if (record.get("title") == bound.get("title")
                and record.get("window_class") == bound.get("window_class")
                and (record.get("pid"), record.get("identity"))
                == (bound.get("pid"), bound.get("identity"))
                and record.get("rect") == bound_rect):
            matches.append((hwnd, record))
    if len(matches) != 1:
        return None
    return matches[0]


#: Window messages for the content-text read below (winuser.h).
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E

#: The SendMessageTimeoutW flags and timeout of the content-text
#: read -- abort if the owning thread is hung, error on exit; the
#: form the proven reader in scripts/windows_notepad_window.py
#: already sends with.
_CONTENT_TEXT_FLAGS = 0x0002 | 0x0020
_CONTENT_TEXT_TIMEOUT_MS = 750

#: The longest content text the read will carry. The text this read
#: exists for is a filename field's content -- a path, bounded well
#: under this -- and a longer report is not a text the read can
#: evidence: it reads as no text rather than truncating into a
#: prefix that could compare equal to something shorter. The copy
#: below is sized from this fixed bound, never from a reported
#: length, and a copy that fills the bound is saturated -- the
#: field's text is at least this long and may be longer, so the
#: copy is not demonstrably the whole text -- and reads as no text
#: on the same ground.
_CONTENT_TEXT_MAX = 32768

#: Classes whose text is content, not a caption. An edit control
#: keeps its text itself and a combo box keeps its edit portion's
#: text itself; neither is in the caption slot ``GetWindowTextW``
#: reads, and that read is documented to come back empty for
#: another process's control -- which is every control this driver
#: ever enumerates. These classes' text is therefore read by
#: window message (:func:`_windows_content_text`), the read that
#: crosses the process boundary. The membership coincides with
#: gui_dispatch's filename-field vocabulary because the filename
#: field is the content control the save flow evidences; the claim
#: here is the platform one, about where each class keeps its text.
_CONTENT_TEXT_CLASSES = frozenset({"Edit", "ComboBox"})


def _windows_content_text(user32, hwnd):
    """One control's content text, read by window message, or ``""``.

    ``WM_GETTEXT`` sent to the control is answered by the control
    itself, in its own process, so the text crosses the process
    boundary that ``GetWindowTextW`` does not cross for a control
    (WA's cell read on the laptop is the live evidence: the message
    read returned the save dialog's filename-field text where the
    ``GetWindowTextW`` read of the same field returned empty). The
    send is timeout-bounded, so a hung owning thread cannot hang
    the read.

    Every failure shape returns ``""`` -- no text, which a caller
    reads as the control evidencing nothing: the message
    unanswered (timeout, hung owner, error on exit), a zero
    reported length (an empty control, or a length the platform
    would not report), a reported length past the carried bound,
    zero characters copied, or a copy that fills the carried
    buffer. The buffer is sized from the fixed bound
    (:data:`_CONTENT_TEXT_MAX`), not from the reported length, so
    completeness does not rest on the two sends agreeing: a copy
    that ends short of the buffer's capacity is the control's
    whole text at the moment of the copy, and a copy that fills
    the buffer is saturated -- the text is at least that long and
    may be longer (the field grew between the length report and
    the copy, or simply exceeds the bound) -- so it is not
    demonstrably the whole text and reads as no text rather than
    as a prefix that could compare equal to something shorter.
    The read never raises and never substitutes another control's
    text: the wrong text and no text are different facts, and only
    no text is a safe answer here.
    """
    import ctypes

    result = ctypes.c_size_t()
    if not user32.SendMessageTimeoutW(
            hwnd, _WM_GETTEXTLENGTH, 0, 0,
            _CONTENT_TEXT_FLAGS, _CONTENT_TEXT_TIMEOUT_MS,
            ctypes.byref(result)):
        return ""
    length = int(result.value)
    if not length or length > _CONTENT_TEXT_MAX:
        return ""
    buffer = ctypes.create_unicode_buffer(_CONTENT_TEXT_MAX + 1)
    result = ctypes.c_size_t()
    if not user32.SendMessageTimeoutW(
            hwnd, _WM_GETTEXT, _CONTENT_TEXT_MAX + 1,
            ctypes.addressof(buffer),
            _CONTENT_TEXT_FLAGS, _CONTENT_TEXT_TIMEOUT_MS,
            ctypes.byref(result)):
        return ""
    copied = int(result.value)
    if not copied or copied >= _CONTENT_TEXT_MAX:
        return ""
    return buffer.value


def child_controls(window):
    """The child controls of the bound window, or ``None``.

    Each record names the control's own facts (``title``,
    ``window_class``, and the control's ``visible`` / ``enabled``
    state at the enumeration) and its rectangle in the parent
    window's client coordinates, physical pixels (``rect``:
    ``[x, y, width, height]``). A record's ``title`` is the
    control's text as the platform gives it to a reader in another
    process: the caption read (``GetWindowTextW``) for the classes
    that keep their text as a caption, and the message read
    (:func:`_windows_content_text`) for the content classes
    (:data:`_CONTENT_TEXT_CLASSES`), whose text the caption read
    returns empty cross-process -- so a filename field's record
    carries the text the field actually holds, and a content read
    that fails carries ``""``, no text, never another control's.
    A content control that is not both visible and enabled is not
    read by message at all and carries ``""``: its text can never
    be the dialog's live evidence, and the send is not spent on it.
    joined to the parent window's identity record (``owner_title``,
    ``owner_window_class``, and the owning process's evidence triple),
    because a control is identified by the window that owns it: a
    "Save" button is a common title, and only the join to the bound
    dialog makes it *that dialog's* Save button.

    The parent is the bound window itself, passed as its window
    record and selected from the visible windows by its full identity
    (:func:`_select_parent`) -- never by title alone, because a
    duplicate same-title dialog (a prior save left open, a second
    document's dialog) would otherwise void the enumeration of the
    bound one, or worse, silently enumerate the wrong one. Zero or
    several full-identity matches are ``None``: an ambiguous parent
    is unprovable, never a guess. Windows-only today, like the reads
    it extends; ``None`` everywhere else and whenever the window
    cannot be evidenced.

    An empty list is a different fact than ``None``, but it is a
    weaker fact than "no children": it means no child window was
    enumerated. ``EnumChildWindows``' BOOL return is not consumed by
    this read as a failure signal -- the read's claim is the records
    the callback produced, nothing more -- so a refused enumeration
    and a genuinely childless window are indistinguishable here. The
    empty list therefore evidences that the enumeration yielded no
    child windows; it does not evidence that the parent has none,
    and a caller needing "this window carries no such control" must
    evidence that some other way.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.ClientToScreen.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = (
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t))
    user32.SendMessageTimeoutW.restype = wintypes.LPARAM
    if not isinstance(window, dict):
        return None
    parents = []
    enum_proc_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            record = _windows_window_record(user32, hwnd)
            if record is not None and record["title"] == window.get("title"):
                parents.append((hwnd, record))
        return True

    _windows_set_last_error(0)
    if not user32.EnumWindows(enum_proc_type(visit), 0):
        # A failed enumeration is not an enumeration with no results:
        # the parent selection below would run on a partial census
        # and could bind -- or refuse -- on evidence that was never
        # complete (hardening item 7). The Win32 error is read first,
        # before any later call can overwrite it; the read is None,
        # like every other unevidenced read in this function.
        _windows_last_error()
        return None
    selected = _select_parent(parents, window)
    if selected is None:
        return None
    parent_hwnd, parent = selected
    origin = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(parent_hwnd, ctypes.byref(origin)):
        return None
    controls = []

    def visit_child(hwnd, _lparam):
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buffer, 256)
        visible = bool(user32.IsWindowVisible(hwnd))
        enabled = bool(user32.IsWindowEnabled(hwnd))
        if class_buffer.value in _CONTENT_TEXT_CLASSES:
            # The control's text is its content, and the caption
            # read returns it empty from this process: read it by
            # window message, the read the control itself answers.
            # The message read is the enumeration's only
            # cross-process cost per control (two timeout-bounded
            # sends), and a hidden or disabled field's text can
            # never be the dialog's live evidence -- the evidence
            # consumer's own filter requires a visible, enabled
            # field -- so the send is spent only on a control whose
            # text could evidence anything; the rest carry no text.
            if visible and enabled:
                text = _windows_content_text(user32, hwnd)
            else:
                text = ""
        else:
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            if length:
                user32.GetWindowTextW(hwnd, buffer, length + 1)
            text = buffer.value
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        controls.append({
            "title": text,
            "window_class": class_buffer.value,
            "visible": visible,
            "enabled": enabled,
            "rect": [int(rect.left - origin.x), int(rect.top - origin.y),
                     int(rect.right - rect.left),
                     int(rect.bottom - rect.top)],
            "owner_title": parent["title"],
            "owner_window_class": parent["window_class"],
            "pid": parent["pid"], "image": parent["image"],
            "image_path": parent["image_path"],
            "command_line": parent["command_line"],
            "identity": parent["identity"]})
        return True

    # The child enumeration's return value is deliberately not read.
    # ``EnumChildWindows``' BOOL is not consumed here as a failure
    # signal: what the callback appended is what was enumerated, and
    # nothing in this path rebuilds a failed enumeration out of that
    # return. So a refusal is indistinguishable from a childless
    # window through this read, and the empty list it returns claims
    # only that nothing was enumerated -- never that the parent has
    # no child controls (the narrowed claim of #1030's hold,
    # #995 c.7475915890).
    user32.EnumChildWindows(parent_hwnd, enum_proc_type(visit_child), 0)
    return controls


# ---- screen capture -----------------------------------------------------
# Declared per platform rather than detected, so "I could not capture" is
# always a named answer and never an empty file that looks like a blank
# screen.

#: Measured endpoint bounds: 280..1568 px per side and
#: 78,400..2,458,624 total pixels -- and since 1568 * 1568 is exactly the
#: total-pixel ceiling, fitting the per-side cap fits both bounds at the
#: top. The floor is closed here too (see :func:`fit_target`), so that
#: *any* capture leaves this module a valid request asset: an
#: under-minimum capture is padded out to the bounds rather than enlarged,
#: because enlarging invents pixels and a padded canvas invents nothing.
MAX_IMAGE_SIDE = 1568

#: The floor of the same bounds: per side, and total pixels (280 * 280).
#: Docs still say 256, but live 1-bit and RGB PNG probes on 2026-10-14
#: rejected 279-pixel sides and accepted 280 (including narrow rectangles).
MIN_IMAGE_SIDE = 280
MIN_IMAGE_PIXELS = 78400

#: PNG's eight magic bytes. Every capture here is PNG, but reading beats
#: trusting: the header is checked rather than assumed.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: The two observation kinds a capture backend can serve. They are separate
#: names for the same reason ``click`` and ``focus`` are: a backend that can
#: photograph a screen cannot necessarily say what is on it, and a caller has
#: to be able to tell which half refused.
CAPTURE_KINDS = ("capture", "describe")

#: Registered capture backends, keyed by platform name. Unlike the input
#: registry below this one starts empty *and falls back* to the declared
#: native readers: capture has always worked on a stock machine, so making it
#: opt-in would be a regression dressed as registration. Where a backend is
#: registered it wins; where it is not, the native path answers unchanged.
_CAPTURE_BACKENDS = {}
_CAPTURE_CAPABILITY_LOCK = threading.RLock()


def _registered_capture_backend(platform):
    with _CAPTURE_CAPABILITY_LOCK:
        return _CAPTURE_BACKENDS.get(platform)


def _resolve_capture(backend):
    """Call one backend's capture half without letting it crash the driver.

    A third-party backend is a plugin, and a plugin bug must arrive as the
    named refusal the caller already handles -- never as an exception thrown
    from inside a screen observation. An :class:`OsalError` is re-raised
    unchanged: that type is the backend's own named refusal, and renaming it
    here would lose the reason the operator needs.
    """
    try:
        path, detail = backend.capture()
    except OsalError:
        raise
    except Exception as exc:  # noqa: BLE001 - plugin boundary, by design
        return None, f"capture backend {backend.name!r} failed: {exc}"
    if path is not None and not isinstance(path, str):
        return None, (f"capture backend {backend.name!r} returned "
                      f"{type(path).__name__} instead of a path")
    return path, detail if isinstance(detail, str) else str(detail)


def _resolve_describe(backend):
    """Call one backend's describe half with the same plugin discipline."""
    try:
        fields, detail = backend.describe()
    except OsalError:
        raise
    except Exception as exc:  # noqa: BLE001 - plugin boundary, by design
        return None, f"capture backend {backend.name!r} failed: {exc}"
    if fields is None:
        # The backend's own refusal, kept verbatim: "only capture is
        # registered" is a different answer from "returned NoneType".
        return None, detail if isinstance(detail, str) else str(detail)
    if not isinstance(fields, dict):
        return None, (f"capture backend {backend.name!r} returned "
                      f"{type(fields).__name__} instead of a field dict")
    return fields, detail if isinstance(detail, str) else str(detail)


class _FrozenCaptureBackend:
    """Immutable registry record for a backend and its declared kinds."""

    __slots__ = ("_capture", "_describe", "_name", "_platform")

    def __init__(self, capture, describe, name, platform):
        object.__setattr__(self, "_capture", capture)
        object.__setattr__(self, "_describe", describe)
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_platform", platform)

    def __setattr__(self, name, value):
        raise AttributeError(
            "registered capture backend capabilities are immutable")

    @property
    def name(self):
        return self._name

    @property
    def platform(self):
        return self._platform

    @property
    def supported_kinds(self):
        return CAPTURE_KINDS if self._describe is not None else ("capture",)

    def capture(self):
        return self._capture()

    def describe(self):
        if self._describe is None:
            return None, (f"capture backend {self._name!r} does not describe "
                          f"the screen; only capture is registered")
        return self._describe()


def capture_backend(*, capture, describe=None, name="", platform=None):
    """Build the frozen record :func:`register_capture_backend` accepts.

    ``capture()`` returns ``(path, detail)`` and ``describe()`` returns
    ``(fields, detail)`` -- exactly the shapes the native readers return, so
    a registered backend and the in-repo path are interchangeable to every
    caller above this module. ``describe`` is optional because pixels and
    words are separate capabilities, not a package deal.

    The record is immutable on purpose, mirroring
    :func:`freeze_input_backend`: what a machine may *observe* is declared
    once, at registration, and a caller cannot widen it afterwards.
    """
    if not callable(capture):
        raise OsalError("a capture backend must be callable, got "
                        f"{type(capture).__name__}")
    if describe is not None and not callable(describe):
        raise OsalError("a describe callback must be callable, got "
                        f"{type(describe).__name__}")
    platform = platform or platform_name()
    label = name or f"{platform}-native-capture"
    if not isinstance(label, str) or not label.strip():
        raise OsalError("a capture backend needs a non-empty name")
    return _FrozenCaptureBackend(capture, describe, label.strip(), platform)


def register_capture_backend(platform, backend):
    """Register the backend that observes the screen on ``platform``.

    Registration is capability, never permission: consent, target rules and
    the tier order all live above this module and are not consulted here.
    The backend's platform has to match the key it is registered under, so a
    copy-paste cannot quietly claim one machine's reader for another's.
    """
    if platform not in SUPPORTED:
        raise OsalError(
            f"cannot register a capture backend for {platform!r}; declared "
            f"platforms are {list(SUPPORTED)}")
    if not isinstance(backend, _FrozenCaptureBackend):
        raise OsalError(
            "a capture backend must be built by capture_backend(); got "
            f"{type(backend).__name__}")
    if backend.platform != platform:
        raise OsalError(
            f"capture backend {backend.name!r} declares platform "
            f"{backend.platform!r}, not {platform!r}")
    with _CAPTURE_CAPABILITY_LOCK:
        _CAPTURE_BACKENDS[platform] = backend
    return backend


def disable_capture_backend(platform=None):
    """Remove a backend, falling back to the declared native reader.

    Capture is not destructive, so withdrawing it is not a kill switch -- it
    is how a host hands observation back to the in-repo path without a
    restart when it needs to. Returns the withdrawn record, or ``None``.
    """
    platform = platform or platform_name()
    with _CAPTURE_CAPABILITY_LOCK:
        return _CAPTURE_BACKENDS.pop(platform, None)


def capture_backends():
    """Which platforms currently have a registered backend. For ``/health``."""
    with _CAPTURE_CAPABILITY_LOCK:
        return dict(_CAPTURE_BACKENDS)


def native_capture_backend(platform=None):
    """Return the in-repo capture reader for ``platform``, or ``None``.

    The record calls exactly the private readers the default path already
    calls, so registering it changes who is *named*, never what is measured:
    the field shape, the refusal text and the DRIVER_SCREEN_OUT precondition
    all stay the ones the native path has.

    The wrapper resolves the module reader when it is called rather than
    binding the function object here, so there is one live reader per
    platform -- a record can never become a stale shadow of the path it is
    supposed to be naming.
    """
    platform = platform or platform_name()
    name = f"{platform}-native-capture"
    if platform == "windows":
        return capture_backend(capture=lambda: _capture_windows(),
                               describe=lambda: _describe_windows(),
                               name=name, platform=platform)
    if platform == "darwin":
        return capture_backend(capture=lambda: _capture_macos(), name=name,
                               platform=platform)
    if platform == "linux":
        return capture_backend(capture=lambda: _capture_linux(),
                               describe=lambda: _describe_linux(),
                               name=name, platform=platform)
    return None


def register_native_capture_backend(platform=None):
    """Register the in-repo backend for this machine, and report it.

    The mirror of :func:`register_native_input_backend`, with one difference
    stated plainly: this is not the act capture waits for, because capture
    already works without it. It exists so a host can name the native reader
    in the same registry a bridge backend would occupy, and so
    :func:`capture_backends` can answer honestly about which one is live.
    """
    platform = platform or platform_name()
    backend = native_capture_backend(platform)
    if backend is None:
        raise OsalError(
            f"no native capture backend is implemented for {platform!r}")
    register_capture_backend(platform, backend)
    return backend


def capture_screen(*, max_side=MAX_IMAGE_SIDE):
    """Capture the screen, fitted to the image caps. Returns ``(path,
    detail)``; ``path`` may be None.

    A refusal is a first-class result. A driver handed an unreadable capture
    should route to a structured source, not ask a vision model to describe
    a file that does not exist.

    ``max_side`` fits the capture to the endpoint's image bounds at
    capture time (PNG in, PNG out), because the far end *rejects* an
    out-of-range image rather than resizing it -- so the file returned
    here is a valid request asset at both bounds, padded onto a canvas if
    it is small. Pass ``max_side=None`` to capture raw.
    """
    name = platform_name()
    backend = _registered_capture_backend(name)
    if backend is not None:
        path, detail = _resolve_capture(backend)
    elif name == "windows":
        path, detail = _capture_windows()
    elif name == "darwin":
        path, detail = _capture_macos()
    elif name == "linux":
        path, detail = _capture_linux()
    else:
        return None, f"screen capture is not supported on {name}"
    if path is None or max_side is None:
        return path, detail
    fitted, why = fit_image(path, max_side=max_side)
    if fitted is None:
        return None, why
    return fitted, detail


def describe_screen():
    """Describe the foreground window as text. Returns ``(fields, detail)``.

    **The words mode, and the facts reader.** The endpoint takes pixels
    now, so this is no longer the only way a screen can reach a question.
    It still runs on every path: the window manager holds the title
    *exactly* rather than as a transcription of a picture, so these are the
    facts the state merges whatever the model judged -- and the evidence
    the pixels mode falls back to when no capture can be taken.

    Reading the foreground window through the window manager is also cheaper
    and more exact than describing a picture of it: the title is the title,
    not a transcription of a title. That is the same preference the tier order
    already encodes -- structured input before pixels -- applied inside the one
    tier that used to be the exception.

    The return is a dict of plain, already-typed values rather than prose, so
    a schema can consume it without parsing English. ``None`` is a refusal
    with a reason, exactly as in :func:`capture_screen`.
    """
    name = platform_name()
    backend = _registered_capture_backend(name)
    if backend is not None:
        return _resolve_describe(backend)
    if name == "windows":
        return _describe_windows()
    if name == "linux":
        return _describe_linux()
    return None, (f"screen description is not supported on {name}; this is a "
                  f"platform gap, not a configuration one")


def _resolve_launch_executable(app_name, executable):
    """``(value, "")`` for a launch value Windows can actually start, else ``(None, reason)``.

    ``cmd /c start`` returns 0 whether or not the program exists: its error is
    written to a console this launcher has discarded, so "the launcher handed
    off" and "the program was never there" used to look identical, and the
    operator paid for a vision capture to find out. Resolution happens before
    anything is started, so a missing program is an action refusal with the
    program's own name in it.

    A bare name is resolved through ``PATH`` and handed on unchanged (``start``
    resolves it the same way); what is reported is whether it resolves at all.
    The declared value is never rewritten into an absolute path here -- the
    allowlist is the declaration, and this function only checks it.
    """
    if os.path.isabs(executable):
        if os.path.isfile(executable):
            return executable, ""
        return None, (f"the declared launch value {executable!r} for "
                      f"{app_name!r} is an absolute path that does not exist; "
                      f"nothing was started")
    if shutil.which(executable) is None:
        return None, (f"the declared launch value {executable!r} for "
                      f"{app_name!r} does not resolve on PATH; nothing was "
                      f"started -- declare an absolute path in APP_ALLOWLIST "
                      f"or install the program")
    return executable, ""


def launch_app(app_name, executable, *, timeout=LAUNCH_TIMEOUT):
    """Start one declared application, no shell, bounded hand-off.

    The three platforms spell "open this program" differently, and each
    spelling is declared here rather than guessed at a call site. Windows uses
    ``cmd /c start "" <exe>`` -- the empty first argument is the window title,
    without which ``start`` consumes the program name as the title. macOS uses
    ``open -a <app>``; Linux uses ``xdg-open <desktop-target>``.

    ``app_name`` is the allowlist's logical name and is used only in messages;
    ``executable`` is the value the platform launcher was declared with. A
    launcher that has not handed off within ``timeout`` is killed, so a stuck
    launcher is a failed action rather than a step that never ends.

    Returns ``(output, detail)``: ``(dict, "")`` on a hand-off,
    ``(None, reason)`` on refusal or failure.
    """
    refusal = activation_refusal()
    if refusal:
        return None, refusal
    if not executable:
        return None, f"no launch declaration for {app_name!r}"
    platform = platform_name()
    if platform == "windows":
        resolved, why = _resolve_launch_executable(app_name, executable)
        if resolved is None:
            return None, why
        argv = ["cmd", "/c", "start", "", resolved]
        creationflags = CREATE_NO_WINDOW
    elif platform == "darwin":
        argv = ["open", "-a", executable]
        creationflags = 0
    elif platform == "linux":
        argv = ["xdg-open", executable]
        creationflags = 0
    else:
        return None, (f"launch_app is not supported on {platform}; this is a "
                      f"platform gap, not a configuration one")
    try:
        process = subprocess.Popen(
            argv, shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=creationflags)
    except OSError as exc:
        return None, f"could not start {app_name!r}: {exc}"
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        return None, (f"launcher for {app_name!r} did not hand off within "
                      f"{timeout:g}s; the process was killed")
    return {"app": app_name, "argv": argv, "pid": process.pid}, ""


def _describe_windows():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, "no foreground window"

    length = user32.GetWindowTextLengthW(hwnd)
    title = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, title, length + 1)

    window_class = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, window_class, 256)

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

    # The process image is a *second* independent fact about the same window,
    # read through a different API. It is also the one place a path can leak a
    # username, so only the application name is kept -- the directory is
    # dropped here rather than at the call site, because a value that was
    # never assembled cannot be logged by accident.
    app = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)
    if handle:
        try:
            image = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, image,
                                                   ctypes.byref(size)):
                app = image.value.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
                if app.lower().endswith(".exe"):
                    app = app[:-4]
        finally:
            kernel32.CloseHandle(handle)

    return {
        "window_title": title.value,
        "foreground_app": app,
        "window_class": window_class.value,
    }, ""


def _describe_linux():
    """Linux foreground window, the Windows reader's field-for-field twin.

    The facts come from the X server through ``xdotool``, the one X
    client this module declares: the active window (``_NET_ACTIVE_
    WINDOW``, maintained by any EWMH window manager) and its title
    (``WM_NAME``). Pixel capture already exists on this platform
    (:func:`_capture_linux`); this reader is the structured half of
    the perception bridge -- before it, ``describe_screen`` refused
    on Linux by name, and every words-mode step stopped
    ``no_capture`` there.

    Two fields of the Windows shape have no honest Linux source
    through the declared tool and are returned as empty strings
    rather than invented: ``foreground_app`` (the owning process is
    named by ``_NET_WM_PID``, which not every client sets -- Tk
    windows, for one, set none) and ``window_class`` (``WM_CLASS``
    is not readable through this xdotool build). An empty field is
    a declared gap in the record; a guessed one would be a false
    fact in it. Wayland sessions are refused by name: the
    compositor owns the window list there and X tooling sees
    nothing, so pretending otherwise would report an empty desktop.
    """
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        return None, ("Wayland session: the compositor owns the window "
                      "list and X tooling cannot read it; run the driver "
                      "under an X session")
    if not os.environ.get("DISPLAY"):
        return None, ("no X display (DISPLAY is unset): there is no "
                      "desktop session to describe")
    if shutil.which("xdotool") is None:
        return None, ("xdotool is not installed: it is the declared X "
                      "client for screen description on Linux")
    win = run(["xdotool", "getactivewindow"], timeout=10)
    if not win.ok or not win.stdout.strip():
        return None, ("no active window reported by the window manager "
                      f"({win.error or win.stderr.strip()[:120]})")
    title = run(["xdotool", "getactivewindow", "getwindowname"],
                timeout=10)
    if not title.ok:
        return None, (f"active window title unreadable: "
                      f"{title.error or title.stderr.strip()[:120]}")
    return {
        "window_title": title.stdout.strip(),
        "foreground_app": "",
        "window_class": "",
    }, ""


def _capture_windows():
    script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
              "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
              "$i = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
              "$g = [System.Drawing.Graphics]::FromImage($i); "
              "$g.CopyFromScreen($b.X, $b.Y, 0, 0, $i.Size); "
              "$i.Save($env:DRIVER_SCREEN_OUT, "
              "[System.Drawing.Imaging.ImageFormat]::Png)")
    out = os.environ.get("DRIVER_SCREEN_OUT", "")
    if not out:
        return None, "DRIVER_SCREEN_OUT is not set; cannot capture"
    result = run(["powershell", "-NoProfile", "-NonInteractive",
                  "-Command", script], timeout=45)
    if not result.ok or not os.path.exists(out):
        return None, f"capture failed: {result.error or result.stderr[:200]}"
    return out, ""


def _capture_macos():
    out = os.environ.get("DRIVER_SCREEN_OUT", "")
    if not out:
        return None, "DRIVER_SCREEN_OUT is not set; cannot capture"
    result = run(["screencapture", "-x", out], timeout=45)
    if not result.ok or not os.path.exists(out):
        return None, f"capture failed: {result.error or result.stderr[:200]}"
    return out, ""


def _capture_linux():
    out = os.environ.get("DRIVER_SCREEN_OUT", "")
    if not out:
        return None, "DRIVER_SCREEN_OUT is not set; cannot capture"
    # Declared capture tools, in preference order: the GNOME tool the
    # port originally named, then scrot, the small X11 capture tool
    # present on minimal desktops where gnome-screenshot is not.
    attempts = []
    for tool, args in (("gnome-screenshot", ["-f", out]),
                       ("scrot", [out])):
        if shutil.which(tool) is None:
            attempts.append(f"{tool}: not installed")
            continue
        result = run([tool, *args], timeout=45)
        if result.ok and os.path.exists(out):
            return out, ""
        attempts.append(
            f"{tool}: {result.error or result.stderr.strip()[:120]}")
    return None, "capture failed: " + "; ".join(attempts)


# ---- image preparation --------------------------------------------------
# The endpoint takes a PNG or JPEG inside hard pixel bounds and *rejects*
# anything outside them rather than resizing it, so fitting a capture to
# those bounds is part of capture rather than a caller's problem: a file
# this module returns is a valid request asset or it is a named refusal,
# never a capture that will fail later at the far end.
#
# The arithmetic lives here, in Python: the canvas a capture must become
# and the size its content is drawn at on that canvas. The platform step
# only composes -- "fill a WxH canvas with the content drawn at DxH,
# centred". Two owners of one fit rule is how a Windows capture and a
# Linux capture end up obeying different caps.


def fit_within(width, height, max_side=MAX_IMAGE_SIDE):
    """The size to send so an image fits the caps; aspect preserved.

    Uniform scale toward the cap: an image already inside it is returned
    unchanged, and an oversized one comes back with its longest side
    exactly at ``max_side`` and the other side rounded to whole pixels.
    This is the only place the shrink decision is made -- platform scalers
    receive their target from here and get no say in it.
    """
    for name, value in (("width", width), ("height", height),
                        ("max_side", max_side)):
        if not isinstance(value, int) or value < 1:
            raise ValueError(
                f"{name} must be a positive integer, got {value!r}")
    longest = max(width, height)
    if longest <= max_side:
        return width, height
    scale = max_side / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def fit_target(width, height, *, max_side=MAX_IMAGE_SIDE,
               min_side=MIN_IMAGE_SIDE, min_pixels=MIN_IMAGE_PIXELS):
    """The canvas that makes this image a valid asset at *both* bounds.

    Shrinks first (:func:`fit_within`), then grows the canvas to clear the
    floor. Growing was deliberately absent while preparation only had to
    shrink -- enlarging invents pixels -- but "a valid asset for any
    capture" has to give somewhere, and the choice is padding over
    upscaling: a padded canvas is always constructible and invents
    nothing, while a uniform upscale cannot always reach the floor without
    breaching the cap (1000x20 would have to be 1980 px wide at its own
    aspect to reach 78,400 pixels). The content keeps its own size on
    that canvas; see :func:`fit_size`.

    The result always satisfies the endpoint's bounds: every side within
    ``min_side``..``max_side``, and at least ``min_pixels`` in total.
    """
    for name, value in (("min_side", min_side), ("min_pixels", min_pixels)):
        if not isinstance(value, int) or value < 1:
            raise ValueError(
                f"{name} must be a positive integer, got {value!r}")
    width, height = fit_within(width, height, max_side)
    if min_side > max_side or min_pixels > max_side * max_side:
        raise ValueError("image floor cannot fit within max_side")
    canvas_width = max(width, min_side)
    canvas_height = max(height, min_side)
    if canvas_width * canvas_height < min_pixels:
        grow = math.sqrt(min_pixels / (canvas_width * canvas_height))
        canvas_width = min(max_side, math.ceil(canvas_width * grow))
        canvas_height = min(max_side, math.ceil(canvas_height * grow))
        # A long side may hit its cap before proportional growth clears
        # the area floor. Add padding on the remaining axis using exact
        # integer division; feasible floors always fit in max_side squared.
        canvas_width = min(max_side, max(
            canvas_width, (min_pixels + canvas_height - 1) // canvas_height))
        canvas_height = max(
            canvas_height, (min_pixels + canvas_width - 1) // canvas_width)
    return canvas_width, canvas_height


@dataclass(frozen=True)
class ImageGeometry:
    """The original image and its centred, uniformly fitted content rectangle."""

    width: int
    height: int
    canvas_width: int
    canvas_height: int
    draw_width: int
    draw_height: int

    @property
    def offset(self):
        return ((self.canvas_width - self.draw_width) // 2,
                (self.canvas_height - self.draw_height) // 2)

    def source_box(self, box):
        """Canvas fractions -> original image/crop fractions, excluding padding.

        Crop coordinates remain relative to the crop supplied by the caller;
        preparation neither guesses a parent-frame origin nor stretches it.
        A box entirely in padding has no location in the original image.
        """
        x, y = self.offset
        result = {
            edge: max(0.0, min(1.0, (box[edge] * canvas - offset) / draw))
            for edge, canvas, offset, draw in (
                ("left", self.canvas_width, x, self.draw_width),
                ("right", self.canvas_width, x, self.draw_width),
                ("top", self.canvas_height, y, self.draw_height),
                ("bottom", self.canvas_height, y, self.draw_height))
        }
        if result["left"] >= result["right"] or result["top"] >= result["bottom"]:
            return None
        return result


@dataclass(frozen=True)
class PreparedImage:
    """One decoded snapshot: dispatch bytes and their source geometry."""

    data: bytes
    geometry: ImageGeometry


def fit_size(width, height, canvas_width, canvas_height):
    """The size the content is drawn at on its canvas.

    The largest uniform fit of ``width`` x ``height`` inside the canvas,
    never larger than the content itself: a canvas bigger than its content
    is padding, not an upscale.
    """
    for name, value in (("width", width), ("height", height),
                        ("canvas_width", canvas_width),
                        ("canvas_height", canvas_height)):
        if not isinstance(value, int) or value < 1:
            raise ValueError(
                f"{name} must be a positive integer, got {value!r}")
    scale = min(canvas_width / width, canvas_height / height, 1.0)
    return (max(1, round(width * scale)), max(1, round(height * scale)))


def png_dimensions(path):
    """``(width, height)`` from a PNG's IHDR, or None if it is not a PNG.

    Reads the complete 33-byte IHDR, not the raster. Dispatch preparation
    separately forces decoding through the platform compositor.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(33)
    except OSError:
        return None
    if (len(head) < 33 or head[:8] != PNG_SIGNATURE
            or head[8:12] != b"\x00\x00\x00\x0d" or head[12:16] != b"IHDR"):
        return None
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def fit_image(path, *, max_side=MAX_IMAGE_SIDE, reader=None, scaler=None):
    """Fit one captured PNG to the image bounds, in place. ``(path, detail)``.

    Shrinks an oversized capture, pads an undersized one onto a canvas
    sized by :func:`fit_target`, and draws the content at the size
    :func:`fit_size` chose -- never enlarged. A capture already inside the
    bounds is left untouched.

    The seams are injectable so the fit-or-not decision is testable
    without a screen, a display server, or a platform image tool -- the
    same rule the rest of this package uses.
    """
    fitted, _geometry, detail = _fit_image(
        path, max_side=max_side, reader=reader, scaler=scaler)
    return fitted, detail


def prepare_crop(path, region):
    """Prepare an integer source crop without modifying the owned source PNG."""
    size = png_dimensions(path)
    if size is None or len(region) != 4:
        return None, "invalid crop source or region"
    with open(path, "rb") as handle:
        if not decodable_png(handle.read()):
            return None, "crop source PNG raster is not decodable"
    x, y, width, height = region
    if (any(type(v) is not int for v in region) or min(x, y) < 0
            or min(width, height) < 1 or x + width > size[0]
            or y + height > size[1]):
        return None, "crop outside source bounds"
    with tempfile.TemporaryDirectory(prefix="driver-crop-") as directory:
        output = os.path.join(directory, "crop.png")
        name = platform_name()
        if name == "windows":
            script = ("$ErrorActionPreference='Stop'; "
                      "Add-Type -AssemblyName System.Drawing; "
                      "$i=[System.Drawing.Bitmap]::FromFile($env:DRIVER_CROP_IN); "
                      "$r=New-Object System.Drawing.Rectangle "
                      "([int]$env:DRIVER_CROP_X),([int]$env:DRIVER_CROP_Y),"
                      "([int]$env:DRIVER_CROP_W),([int]$env:DRIVER_CROP_H); "
                      "$b=$i.Clone($r,$i.PixelFormat); $i.Dispose(); "
                      "$b.Save($env:DRIVER_CROP_OUT,"
                      "[System.Drawing.Imaging.ImageFormat]::Png); $b.Dispose()")
            result = run(["powershell", "-NoProfile", "-NonInteractive",
                          "-Command", script], timeout=45, env={
                              "DRIVER_CROP_IN": path, "DRIVER_CROP_OUT": output,
                              "DRIVER_CROP_X": str(x), "DRIVER_CROP_Y": str(y),
                              "DRIVER_CROP_W": str(width),
                              "DRIVER_CROP_H": str(height)})
        elif name == "darwin":
            result = run(["sips", "--cropToHeightWidth", str(height), str(width),
                          "--cropOffset", str(y), str(x), path, "--out", output],
                         timeout=45)
        elif name == "linux":
            result = run(["convert", path, "-crop", f"{width}x{height}+{x}+{y}",
                          "+repage", output], timeout=45)
        else:
            return None, f"cropping is not supported on {name}"
        if not result.ok:
            return None, f"crop failed: {result.error or result.stderr[:200]}"
        if png_dimensions(output) != (width, height):
            return None, "crop dimensions do not match source region"
        return prepare_image(output)


def prepare_image(path, *, max_side=MAX_IMAGE_SIDE, reader=None, scaler=None):
    """Return (PreparedImage, detail), or a refusal, without changing source.

    Decode/re-encode even in-range files through the platform compositor.
    The temporary snapshot is removed before returning; callers own only
    immutable bytes and geometry from the same preparation operation.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="driver-image-") as directory:
            snapshot = os.path.join(directory, "prepared.png")
            shutil.copyfile(path, snapshot)
            with open(snapshot, "rb") as handle:
                if not decodable_png(handle.read()):
                    return None, "PNG raster is not decodable"
            fitted, geometry, detail = _fit_image(
                snapshot, max_side=max_side, reader=reader, scaler=scaler,
                decode=True)
            if fitted is None:
                return None, detail
            with open(fitted, "rb") as handle:
                data = handle.read()
            if not decodable_png(data):
                return None, "prepared PNG raster is not decodable"
            return PreparedImage(data, geometry), detail
    except OSError as exc:
        return None, f"image preparation failed: {exc}"


def _fit_image(path, *, max_side, reader=None, scaler=None, decode=False):
    """Compose a private snapshot, or the legacy fit_image in-place target."""
    reader = reader or png_dimensions
    scaler = scaler or _scale_image
    size = reader(path)
    if size is None:
        return None, None, f"not a readable PNG: {path}"
    width, height = size
    try:
        target = fit_target(width, height, max_side=max_side)
        if max_side > MAX_IMAGE_SIDE:
            raise ValueError(f"max_side must not exceed {MAX_IMAGE_SIDE}")
    except ValueError as exc:
        return None, None, f"cannot fit {path}: {exc}"
    draw_width, draw_height = fit_size(width, height, *target)
    geometry = ImageGeometry(width, height, *target, draw_width, draw_height)
    if target == (width, height) and not decode:
        return path, geometry, f"already within the image bounds: {width}x{height}"
    scaled, detail = scaler(path, target[0], target[1],
                            draw_width, draw_height)
    if scaled is None:
        return None, None, detail
    if reader(scaled) != target:
        return None, None, "prepared PNG dimensions do not match the fit target"
    return scaled, geometry, (
        f"fitted {width}x{height} into {target[0]}x{target[1]}"
        + (f"; {detail}" if detail else ""))


def _scale_image(path, width, height, draw_width, draw_height):
    """Compose one PNG in place, platform-native. ``(path, detail)``/refusal.

    A ``width`` x ``height`` canvas with the content drawn at
    ``draw_width`` x ``draw_height``, centred. Composition, not policy:
    both sizes were chosen in Python and the platform step gets no say in
    them.
    """
    name = platform_name()
    if name == "windows":
        return _scale_windows(path, width, height, draw_width, draw_height)
    if name == "darwin":
        return _scale_darwin(path, width, height, draw_width, draw_height)
    if name == "linux":
        return _scale_linux(path, width, height, draw_width, draw_height)
    return None, f"image scaling is not supported on {name}"


def _scale_windows(path, width, height, draw_width, draw_height):
    # System.Drawing, the same toolset the capture step already uses. The
    # values travel through the child environment rather than being
    # formatted into the script, so a path with a space or a quote can
    # only ever be a value. The script composes only: a black canvas with
    # the content centred at the draw size Python chose.
    script = ("$ErrorActionPreference = 'Stop'; "
              "Add-Type -AssemblyName System.Drawing; "
              "$i = [System.Drawing.Image]::FromFile($env:DRIVER_SCALE_IN); "
              "$w = [int]$env:DRIVER_SCALE_W; "
              "$h = [int]$env:DRIVER_SCALE_H; "
              "$dw = [int]$env:DRIVER_SCALE_DW; "
              "$dh = [int]$env:DRIVER_SCALE_DH; "
              "$b = New-Object System.Drawing.Bitmap $w, $h; "
              "$g = [System.Drawing.Graphics]::FromImage($b); "
              "$g.Clear([System.Drawing.Color]::Black); "
              "$g.DrawImage($i, [int][math]::Floor(($w - $dw) / 2), "
              "[int][math]::Floor(($h - $dh) / 2), $dw, $dh); "
              "$g.Dispose(); $i.Dispose(); "
              "$b.Save($env:DRIVER_SCALE_IN, "
              "[System.Drawing.Imaging.ImageFormat]::Png); "
              "$b.Dispose()")
    result = run(["powershell", "-NoProfile", "-NonInteractive",
                  "-Command", script], timeout=45,
                 env={"DRIVER_SCALE_IN": path,
                      "DRIVER_SCALE_W": str(width),
                      "DRIVER_SCALE_H": str(height),
                      "DRIVER_SCALE_DW": str(draw_width),
                      "DRIVER_SCALE_DH": str(draw_height)})
    if not result.ok:
        return None, (f"scaling failed: "
                      f"{result.error or result.stderr[:200]}")
    return path, ""


def _scale_darwin(path, width, height, draw_width, draw_height):
    # sips ships with macOS and resizes in place; -z takes height, width.
    # Two steps because the draw size is Python's and the pad is sips':
    # the content first at its own ratio, then the canvas around it.
    result = run(["sips", "-z", str(draw_height), str(draw_width), path],
                 timeout=45)
    if not result.ok:
        return None, (f"scaling failed: "
                      f"{result.error or result.stderr[:200]}")
    if (draw_width, draw_height) == (width, height):
        return path, ""
    result = run(["sips", "--padToHeightWidth", str(height), str(width),
                  "--padColor", "000000", path], timeout=45)
    if not result.ok:
        return None, (f"scaling failed: "
                      f"{result.error or result.stderr[:200]}")
    return path, ""


def _scale_linux(path, width, height, draw_width, draw_height):
    # ImageMagick's convert, the declared Linux scaler. The trailing "!"
    # pins the exact draw size -- the aspect is already right, fit_size
    # chose a uniform scale -- and the canvas is a centred black extent.
    # A missing binary comes back from run() as a named refusal rather
    # than a crash.
    result = run(["convert", path,
                  "-resize", f"{draw_width}x{draw_height}!",
                  "-background", "black", "-gravity", "center",
                  "-extent", f"{width}x{height}", path],
                 timeout=45)
    if not result.ok:
        return None, (f"scaling failed: "
                      f"{result.error or result.stderr[:200]}")
    return path, ""


# ---- synthetic input -----------------------------------------------------
# Declared, not discovered. A driver with no registered backend returns a
# named refusal, so an unregistered driver cannot half-work its way through a
# run by doing nothing and reporting success.

#: The kinds of synthetic input that exist. This is the *contract* between
#: this package and a host-supplied backend, not a claim that any of them is
#: implemented anywhere: every one of them is refused until a backend is
#: registered.
#:
#: ``focus``, ``scroll`` and ``submit`` are declared separately from
#: ``click`` rather than folded into it. Folding them in would be a silent
#: semantic widening -- a backend asked to ``click`` cannot tell whether it
#: is nudging a cursor or activating a control whose effect cannot be undone,
#: and those deserve different handling at every layer above this one.
INPUT_KINDS = ("click", "type", "key", "focus", "scroll", "submit")

#: Registered backends, keyed by platform name. Empty by default; see the
#: module docstring for why empty is the shipped state.
_INPUT_BACKENDS = {}

#: The name the in-repo native Windows backend reports itself under, so a
#: health read can name the capability instead of printing a repr. Stable
#: on purpose: an operator script may branch on it.
WINDOWS_INPUT_BACKEND_NAME = "windows-user32-focus"

#: The name the full backend reports. A second stable name rather than a
#: renamed first one: an operator script that asked for the focus-only build
#: must keep getting that answer, and a health read must be able to tell the
#: two builds apart without inspecting `supported_kinds`.
WINDOWS_INPUT_BACKEND_FULL_NAME = "windows-user32-input"

#: The key names the native backend will press, mapped to Windows virtual-key
#: codes. Declared in code and closed, like every other vocabulary here: a
#: name that is not in this table is refused together with the declared set,
#: never resolved to a character that happens to be nearby on a keyboard.
KEY_CODES = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "win": 0x5B,
    "meta": 0x5B,
}
KEY_CODES.update({f"f{index}": 0x6F + index for index in range(1, 13)})

#: No combination is longer than this. Four is ctrl+alt+shift+key, which is
#: the longest chord a real shortcut uses; a longer one is a caller bug.
MAX_COMBO_KEYS = 4

#: The scroll directions this backend will perform. A named direction rather
#: than a pixel delta, so the vocabulary cannot smuggle an arbitrary amount of
#: scrolling through a declared action.
SCROLL_DIRECTIONS = ("up", "down")

#: One wheel notch, in the units `MOUSEEVENTF_WHEEL` expects.
SCROLL_DELTA = 120

#: The target schema a bounded click or submit must carry. Duplicated as a
#: literal rather than imported from :mod:`driver_core.targeting` because this
#: module is the OS boundary and must not depend on the model that aims it;
#: the value is pinned by a test in both homes. A target may additionally
#: declare its owner (``owner_pid`` + ``owner_identity``): the aimed
#: resolution then refuses any window not owned by that process.
BOUNDED_TARGET_SCHEMA = "target@2"

#: Windows input flags, declared once rather than spelled at each call site.
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

#: The pause between characters on the per-character typing path, in
#: seconds. Batch ``SendInput`` garbles text in WinUI 3 applications --
#: the mechanism battery of 2026-12-05 watched "hello world" arrive as
#: "hello worldhello lllll" in Windows 11's Notepad -- because the
#: application's input handling coalesces a same-instant batch into
#: repeats and drops. One character at a time with this pause is the
#: behaviour the battery evidenced as working on that class of target.
TYPE_TEXT_PER_CHARACTER_DELAY = 0.02

#: Window classes that take the per-character typing path. Declared, like
#: every vocabulary in this module: ``WinUIDesktopWin32WindowClass`` is
#: the top-level window class the Windows App SDK (WinUI 3) registers for
#: a desktop window, and it is the class of target the battery exercised.
PER_CHARACTER_TYPE_WINDOW_CLASSES = frozenset({"WinUIDesktopWin32WindowClass"})

#: Process images (base names, lower-cased) that take the per-character
#: path even when their window class is not in the declared set. On
#: Windows 11 -- the driver's target -- ``notepad.exe`` is the WinUI 3
#: Microsoft.WindowsNotepad and no classic Notepad ships, so the image
#: is a class signal there; the battery's garbled typing was this image.
PER_CHARACTER_TYPE_PROCESS_IMAGES = frozenset({"notepad.exe"})
#: ``INPUT.type`` for a keyboard record, the only record type this module sends.
INPUT_KEYBOARD = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800


def register_input_backend(platform, backend):
    """Register the backend that performs synthetic input on ``platform``.

    ``backend`` is called as ``backend(kind, *, value, target)`` and returns
    ``(ok, detail)``. It is responsible for raising a clear error when the
    platform refuses the request -- an accessibility permission the host has
    not been granted, a display server nobody is connected to -- because
    that condition is not visible from inside this process.
    """
    if platform not in SUPPORTED:
        raise OsalError(
            f"cannot register an input backend for {platform!r}; declared "
            f"platforms are {list(SUPPORTED)}")
    if not callable(backend):
        raise OsalError(
            f"an input backend must be callable, got {type(backend).__name__}")
    with _INPUT_CAPABILITY_LOCK:
        _INPUT_BACKENDS[platform] = backend
    return backend


def disable_input_backend(platform=None):
    """Remove a backend, so the machine can be observed but never driven.

    The default state is already "no backend"; this exists so that a host
    which registered one can withdraw it without restarting, and so that the
    refusal path is reachable by policy rather than only by omission.
    """
    platform = platform or platform_name()
    with _INPUT_CAPABILITY_LOCK:
        return _INPUT_BACKENDS.pop(platform, None)


def input_backends():
    """Which platforms currently have a backend. For ``/health``."""
    with _INPUT_CAPABILITY_LOCK:
        return dict(_INPUT_BACKENDS)


# ---- reaching the network -----------------------------------------------
# Here for the same reason as ``run`` and ``capture_screen``: a driver that
# fetches from two files grows two ideas about timeouts, redirects and user
# agents, and the divergence only shows up against the one server that cares.
#
# Declared limits, because a default that trusts the far end is a default
# that will eventually be wrong in front of somebody's screen:
#
# * the scheme is restricted to http/https, so ``file://`` cannot be used to
#   read the local disk through a URL-shaped hole;
# * the redirect budget is small, because a redirect loop in a local driver
#   is a hang nobody is watching;
# * a redirect to any other scheme is refused rather than followed.
#
# Refusals raise :class:`OsalError`, which is what the filesystem and input
# sections here already raise. That type derives from ``DriverError``, so a
# caller catching the base class is unaffected -- the network tier simply
# stops hiding behind the generic name now that a specific one exists.

MAX_REDIRECTS = 3
FETCH_MAX_BYTES = 1 << 20
USER_AGENT = "driver-core (perception; stdlib-only)"
ALLOWED_SCHEMES = ("http", "https")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Count redirects instead of following them blindly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        used = getattr(self, "_driver_core_redirects", 0)
        if used >= MAX_REDIRECTS:
            raise OsalError(
                f"refusing to follow more than {MAX_REDIRECTS} redirects "
                f"while fetching a document")
        scheme = urllib.parse.urlparse(newurl).scheme
        if scheme not in ALLOWED_SCHEMES:
            raise OsalError(
                f"refusing a redirect to {scheme!r}; only "
                f"{list(ALLOWED_SCHEMES)} are fetched")
        self._driver_core_redirects = used + 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url, *, timeout=20, max_bytes=FETCH_MAX_BYTES):
    """Fetch one document. Returns ``(status, text)``; raises on refusal.

    A caller gets either an HTTP status and a body, or an exception naming
    the reason. There is deliberately no "empty document, but successfully":
    an empty body returned as a successful fetch is how a driver concludes a
    page is blank when in fact it never arrived.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise OsalError(
            f"refusing to fetch {parsed.scheme!r}; only "
            f"{list(ALLOWED_SCHEMES)} are fetched")
    if not parsed.netloc:
        raise OsalError(f"{url!r} has no host to fetch from")

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=timeout) as response:
            # One byte past the cap, so an oversized document can be told
            # apart from one that merely fills it. ``read(n)`` returns *at
            # most* n bytes and never says more was waiting, so reading
            # exactly ``max_bytes`` turned a truncated document into a
            # successful fetch -- the same false blank ``http_get`` refuses
            # to return for an empty body.
            body = response.read(max_bytes + 1)
            status = getattr(response, "status", None) or response.getcode()
            charset = response.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            # urllib refuses a redirect to a non-http scheme itself, below
            # ``_NoRedirect.redirect_request``, so the refusal it raises here
            # is its own type rather than the OsalError this section
            # documents. Re-raise it as the module's type so a caller
            # catching DriverError sees a refused fetch as a named refusal.
            detail = str(exc)
            # The HTTPError holds the response body open; closing it here
            # keeps a refused redirect from leaking a socket.
            exc.close()
            raise OsalError(
                f"refusing a redirect while fetching {url!r}: {detail}") from None
        raise
    if len(body) > max_bytes:
        raise OsalError(
            f"{url!r} returned more than {max_bytes} bytes; refusing to "
            f"pass on a truncated document as though it were complete")
    return status, body.decode(charset, "replace")


def send_input(kind, value=None, *, target=None,
               backend=USE_REGISTERED_INPUT_BACKEND):
    """Perform one synthetic input. Returns ``(ok, detail)``.

    Three refusals, in this order, each named so the operator can tell which
    one happened:

    1. the kind is not one this package declares;
    2. no backend is registered for this platform;
    3. the backend itself refused, and said why.

    There is no fourth path. A driver that reported success here without a
    backend would be indistinguishable, from the outside, from one that
    clicked the right thing -- which is the confusion this whole package
    exists to prevent.
    """
    if kind not in INPUT_KINDS:
        return False, (f"unknown input kind {kind!r}; declared kinds are "
                       f"{list(INPUT_KINDS)}")
    name = platform_name()
    if backend is None or backend is USE_REGISTERED_INPUT_BACKEND:
        # The lookup is guarded; the call below is not, so a backend that
        # blocks cannot hold the registry for every other caller.
        with _INPUT_CAPABILITY_LOCK:
            backend = _INPUT_BACKENDS.get(name)
    if backend is None:
        return False, (
            f"synthetic {kind} has no registered backend on {name}; "
            f"the embedding application must register one explicitly")
    supported = tuple(getattr(backend, "supported_kinds", INPUT_KINDS))
    if kind not in supported:
        return False, (f"{name} input backend does not support {kind!r}; "
                       f"it supports {list(supported)}")
    try:
        outcome = backend(kind, value=value, target=target)
    except Exception as exc:
        # A backend that raises is a backend that did not do the thing.
        # Reporting the exception as a success is the one outcome this
        # function must never produce.
        return False, f"{kind} backend on {name} raised: {exc}"
    if not isinstance(outcome, tuple) or len(outcome) != 2:
        return False, (
            f"{kind} backend on {name} returned {outcome!r}; an input backend "
            f"must return an (ok, detail) pair")
    ok, detail = outcome
    return bool(ok), str(detail)


# ---- filesystem policy ---------------------------------------------------
# Also here, for the same reason as the rest of this module: writing a file
# is a platform operation. ``os.replace`` is atomic on POSIX and on Windows,
# but the ways it can fail are not the same -- Windows refuses to replace a
# read-only destination, and refuses when another process holds the file
# open without FILE_SHARE_DELETE -- and a caller that learns that from a
# traceback instead of a named detail has learned it the expensive way.

def resolve_path(path):
    """The resolved form of a path: expanded, absolute, normalised.

    This is the form consent is bound to, and it is resolved *before* the
    operator is shown anything rather than at comparison time. Resolving
    during comparison would be a silent widening: consent given for
    ``~/notes`` would quietly authorise ``/home/someone/notes``, and the
    person who said yes never saw the second path. So the form that is
    compared, displayed and executed is the same form, computed once.
    """
    if not isinstance(path, str) or not path.strip():
        raise OsalError(f"a path must be a non-empty string, got {path!r}")
    return os.path.abspath(os.path.expanduser(path))


def atomic_write(path, content, *, encoding="utf-8", backup=True,
                 commit=True):
    """Write a file so that no reader ever sees a partial one.

    Declared divergences, both of which are answered rather than swallowed:

    * **Windows refuses to replace a read-only destination**, and refuses to
      replace a file another process holds open. Both surface as ``OSError``
      and are reported as a named failure, not a crash.
    * **The rename is fsynced but the directory entry is not.** The bytes
      are durable before the swap and the swap is atomic; a power loss
      between the two can lose the name, not the contents. Closing that gap
      needs ``O_DIRECTORY`` fsync, which is POSIX-only, and a driver that
      pretended otherwise on every platform would be lying on two of three.

    The parent directory is **not** created. Creating a path the operator
    was never shown is a side effect consent did not cover.

    ``commit=False`` performs every check and returns the *same* record,
    then touches nothing. Every field is already computed before the
    mutation -- whether the file existed, the byte count, the backup path
    -- so a rehearsal is this one code path with one branch closed rather
    than a second implementation free to disagree with the first. That is
    what makes a dry run a rehearsal instead of a report that says
    nothing.
    """
    resolved = resolve_path(path)
    if not isinstance(content, str):
        raise OsalError(
            f"write_file takes text content, got {type(content).__name__}")
    directory = os.path.dirname(resolved)
    if not os.path.isdir(directory):
        raise OsalError(
            f"the directory {directory!r} does not exist; driver-core will "
            f"not create a path it was not given consent for")
    if os.path.isdir(resolved):
        raise OsalError(f"{resolved!r} is a directory, not a file")

    existed = os.path.exists(resolved)
    # Built once, before either exit, so the rehearsal record and the real
    # record are the same expression rather than two that can drift.
    record = {
        "path": resolved,
        "bytes": len(content.encode(encoding)),
        "replaced": existed,
        "backup": ((resolved + BACKUP_SUFFIX)
                   if (existed and backup) else None),
    }
    if not commit:
        # Every field is already known, so this is the real record. Returning
        # here is the whole rehearsal: one branch closed, no second path.
        return record
    if existed and backup:
        _backup(resolved)

    temporary = os.path.join(
        directory, f".{os.path.basename(resolved)}.{os.getpid()}.tmp")
    try:
        # Same directory on purpose: os.replace is only atomic within a
        # filesystem, and a temp file in %TEMP% would be on another one.
        with open(temporary, "w", encoding=encoding, newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, resolved)
    except OSError as exc:
        _discard(temporary)
        raise OsalError(f"could not write {resolved!r}: {exc}") from None
    return record


def sweep_stale_tempfiles(directory, *, min_age_seconds=3600, now=None):
    """Remove aged staging files left by a writer that died mid-replace.

    Two shapes are swept, and only these two: the legacy sibling a state
    writer staged itself (``name.tmp.<pid>``) and the staged record this
    module's own :func:`atomic_write` creates (``.name.<pid>.tmp``). A file
    is removed only when it is older than ``min_age_seconds``, so a temp a
    live writer is still about to replace is never taken. Measured
    2026-12-06 (K7): thirteen such files were on disk, the oldest 150 h, none
    of them owned by a live process; nothing had ever swept them.
    """
    removed = []
    try:
        names = os.listdir(directory)
    except OSError:
        return removed
    cutoff = (time.time() if now is None else now) - min_age_seconds
    for name in names:
        tail = name.rsplit(".tmp.", 1)
        legacy = len(tail) == 2 and tail[1].isdigit()
        staged = name.startswith(".") and name.endswith(".tmp")
        if not (legacy or staged):
            continue
        path = os.path.join(directory, name)
        try:
            stat_result = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path) or stat_result.st_mtime > cutoff:
            continue
        try:
            os.remove(path)
            removed.append(name)
        except OSError:
            continue
    return removed


def remove_file(path, *, commit=True):
    """Delete exactly one file, and refuse every near miss.

    Three refusals, each because the alternative is an accident:

    * **a missing path** -- deleting nothing while reporting a delete is how
      a retry loop ends up deleting the thing that appeared in between;
    * **a symlink** -- "delete the link" and "delete what it points at" are
      different acts, and the caller has not said which;
    * **a directory** -- recursive deletion is not this function's job and
      must never be reachable by passing a directory here.

    No backup. The action is declared ``IRREVERSIBLE``, and a backup would
    make it recoverable, which would mean the classification was wrong.

    ``commit=False`` performs all three refusals and reports the size that
    would be freed, without unlinking. The size is read before the unlink
    either way, so a rehearsal costs nothing extra and cannot drift from
    the real record.
    """
    resolved = resolve_path(path)
    if not os.path.lexists(resolved):
        raise OsalError(f"{resolved!r} does not exist; nothing was deleted")
    if os.path.islink(resolved):
        raise OsalError(
            f"{resolved!r} is a symbolic link; deleting the link and deleting "
            f"its target are different acts, so neither is performed")
    if os.path.isdir(resolved):
        raise OsalError(
            f"{resolved!r} is a directory; this action deletes one file and "
            f"never recurses")
    try:
        size = os.path.getsize(resolved)
        if commit:
            os.unlink(resolved)
    except OSError as exc:
        # Windows adds the read-only attribute here, which is the most
        # common cause by a wide margin.
        raise OsalError(f"could not delete {resolved!r}: {exc}") from None
    return {"path": resolved, "bytes": size, "deleted": True}


def _backup(path):
    """Copy aside, preserving mode and times, before overwriting."""
    backup = path + BACKUP_SUFFIX
    try:
        shutil.copy2(path, backup)
    except OSError as exc:
        raise OsalError(
            f"refusing to overwrite {path!r}: could not write the backup "
            f"{backup!r} ({exc})") from None
    return backup


def _discard(path):
    """Remove a leftover temporary file, reporting nothing."""
    try:
        os.unlink(path)
    except OSError:
        pass


def freeze_input_backend(backend):
    """Capture declared kinds in a separate immutable registry record."""
    if backend is None or backend is USE_REGISTERED_INPUT_BACKEND:
        return backend
    if isinstance(backend, _FrozenInputBackend):
        return backend
    with _INPUT_CAPABILITY_LOCK:
        for registered in _INPUT_BACKENDS.values():
            if (isinstance(registered, _FrozenInputBackend)
                    and registered._backend is backend):
                return registered

        declared = INPUT_KINDS
        try:
            declared = getattr(backend, "supported_kinds", INPUT_KINDS)
            if isinstance(declared, (str, bytes, bytearray)):
                snapshot = ()
            else:
                snapshot = tuple(declared)
        except Exception:
            snapshot = ()
        if any(not isinstance(kind, str) for kind in snapshot):
            snapshot = ()
        return _FrozenInputBackend(backend, snapshot)


def input_backend_supports(backend, kind):
    """Whether a backend declares this input kind as executable.

    Backends predating the optional capability declaration continue to
    support the full contract. A backend that declares a narrower set is
    checked both before execution and again at the OS boundary, where the
    current registered backend is actually selected.
    """
    backend = freeze_input_backend(backend)
    if isinstance(backend, _FrozenInputBackend):
        supported = backend._supported_kinds
    else:
        supported = ()
    return kind in supported


def _bind_user32(*, ctypes_module=None, wintypes_module=None):
    """Load ``user32`` and declare the entry points the window API uses.

    Bound lazily and never at module import time: a module that bound
    ``user32`` on import would make this whole package unimportable on a
    machine without it, which is a far larger failure than the one this
    capability is allowed to cause.

    ``ctypes_module``/``wintypes_module`` are a test seam: the declaration
    block below is the part that can be wrong (an argument type, a restype,
    a missing entry point), and it is worth proving on a machine that has no
    ``user32`` at all rather than only on the one platform that does. The
    defaults load the real modules.
    """
    if ctypes_module is None:
        import ctypes as ctypes_module
    if wintypes_module is None:
        from ctypes import wintypes as wintypes_module
    ctypes = ctypes_module
    wintypes = wintypes_module

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                   wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_proc, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR,
                                      ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL
    # Declared only when the entry point exists: a binding that was handed a
    # partial table (a test double, an older export) must still describe the
    # window operations it does have rather than fail the whole bind.
    foreground = getattr(user32, "GetForegroundWindow", None)
    if foreground is not None:
        foreground.argtypes = ()
        foreground.restype = wintypes.HWND
    # Declared only when present, for the same reason: these two feed
    # signals the typing and close paths consult (the window's class,
    # its owning process), and a partial table must still describe the
    # window operations it does have.
    class_name = getattr(user32, "GetClassNameW", None)
    if class_name is not None:
        class_name.argtypes = (wintypes.HWND, wintypes.LPWSTR,
                               ctypes.c_int)
        class_name.restype = ctypes.c_int
    thread_process = getattr(user32, "GetWindowThreadProcessId", None)
    if thread_process is not None:
        thread_process.argtypes = (wintypes.HWND,
                                   ctypes.POINTER(wintypes.DWORD))
        thread_process.restype = wintypes.DWORD
    return ctypes, user32, enum_proc


class _WindowsWindowApi:
    """The window operations the native backend needs, via ``user32``.

    Deliberately tiny: enumerate top-level windows, read exact titles, and
    bring one to the foreground. Nothing here moves a cursor, synthesises a
    keystroke, reads a window's contents or closes anything, so a backend
    built on this API cannot do more than the one kind it declares.

    ``bind`` is a test seam returning the same ``(ctypes, user32, enum_proc)``
    triple the real binding does. The matching logic below -- visible-only,
    exact-title -- is worth exercising on a machine that has no ``user32``,
    which is every CI runner but one; the real binding is proven on Windows
    and refuses by name everywhere else.
    """

    name = "windows-user32"

    def __init__(self, *, bind=None):
        if platform_name() != "windows":
            raise OsalError(
                f"the native window API binds Windows user32, which does not "
                f"exist on {platform_name()!r}")
        try:
            self._ctypes, self._user32, self._enum_proc = (
                _bind_user32() if bind is None else bind())
        except OsalError:
            raise
        except Exception as exc:
            raise OsalError(
                f"native Windows input needs ctypes and user32: {exc}") from None

    def _window_text_length(self, hwnd):
        self._ctypes.set_last_error(0)
        length = self._user32.GetWindowTextLengthW(hwnd)
        error = self._ctypes.get_last_error()
        if length < 0 or (length == 0 and error):
            raise OsalError(
                f"GetWindowTextLengthW failed for window {int(hwnd)} "
                f"(Win32 error {error})")
        return length

    def _title_of(self, hwnd):
        length = self._window_text_length(hwnd)
        if length == 0:
            if self._window_text_length(hwnd) != 0:
                raise OsalError(
                    f"window {int(hwnd)} title changed while reading it")
            return ""
        buffer = self._ctypes.create_unicode_buffer(length + 1)
        self._ctypes.set_last_error(0)
        copied = self._user32.GetWindowTextW(hwnd, buffer, length + 1)
        error = self._ctypes.get_last_error()
        if copied < 0 or (copied == 0 and error):
            raise OsalError(
                f"GetWindowTextW failed for window {int(hwnd)} "
                f"(Win32 error {error})")
        if copied == 0:
            raise OsalError(
                f"GetWindowTextW returned no text for window {int(hwnd)} "
                "after a positive GetWindowTextLengthW result")
        post_length = self._window_text_length(hwnd)
        if post_length != copied or post_length != length:
            raise OsalError(
                f"window {int(hwnd)} title length changed while reading it "
                f"({length} before, {copied} copied, {post_length} after)")
        return buffer.value

    def find_exact_visible(self, title):
        """Handles of visible top-level windows whose title is exactly title."""
        found = []
        callback_error = []

        def visit(hwnd, _param):
            try:
                if (self._user32.IsWindowVisible(hwnd)
                        and self._title_of(hwnd) == title):
                    found.append(int(hwnd))
            except OsalError as exc:
                # Top-level handles can close between IsWindowVisible and _title_of;
                # Win32 error 1400 is ERROR_INVALID_WINDOW_HANDLE and is safe to skip.
                if "(Win32 error 1400)" in str(exc):
                    return True
                callback_error.append(exc)
                return False
            except Exception as exc:
                callback_error.append(exc)
                return False
            return True

        self._ctypes.set_last_error(0)
        try:
            completed = self._user32.EnumWindows(self._enum_proc(visit), 0)
        except Exception as exc:
            raise OsalError(f"EnumWindows failed: {exc}") from None
        if callback_error:
            raise OsalError(
                f"window enumeration callback failed: {callback_error[0]}")
        if not completed:
            error = self._ctypes.get_last_error()
            raise OsalError(
                f"EnumWindows failed (Win32 error {error}); refusing partial "
                f"window matches")
        return found

    def focus(self, hwnd, title):
        """Ask Windows to bring one window to the foreground.

        ``SetForegroundWindow`` is refused by the shell when the calling
        process is not already the foreground process; that refusal is real
        and is reported as one, because pretending the window moved would be
        the exact class of lie this package exists to prevent. Revalidate the
        title and uniqueness immediately before focusing; window state can
        still change after those reads, so this is not an atomic guarantee.
        """
        handle = int(hwnd)
        refusal = activation_refusal()
        if refusal:
            raise OsalError(refusal)
        if (not self._user32.IsWindowVisible(hwnd)
                or self._title_of(hwnd) != title):
            raise OsalError(
                f"window {handle} is no longer visible with title {title!r}")
        matches = self.find_exact_visible(title)
        if len(matches) != 1 or matches[0] != handle:
            raise OsalError(
                f"window {handle} is no longer the only visible window "
                f"titled {title!r}")
        if (not self._user32.IsWindowVisible(hwnd)
                or self._title_of(hwnd) != title):
            raise OsalError(
                f"window {handle} changed before it could be focused")
        return bool(self._user32.SetForegroundWindow(hwnd))

    def foreground(self):
        """The handle of the foreground window, or ``None`` when there is none.

        ``None`` is a condition input must refuse, not a default to type into:
        a keystroke sent with no foreground window lands wherever the shell
        decides, and the caller could not name the window it wrote to.
        """
        hwnd = self._user32.GetForegroundWindow()
        return None if not hwnd else int(hwnd)

    def title_of(self, hwnd):
        """The exact title of one window handle. Public for the input tier."""
        return self._title_of(hwnd)

    def window_class(self, hwnd):
        """The window class name of one handle, or "" when unreadable.

        Read-only like the rest of this API. An undeclared binding (a
        partial table, an older export) reads as "" rather than failing:
        the class is a signal the typing path consults, not a fact it
        acts on alone, and "" matches no declared class.
        """
        getter = getattr(self._user32, "GetClassNameW", None)
        if getter is None:
            return ""
        buffer = self._ctypes.create_unicode_buffer(256)
        copied = getter(int(hwnd), buffer, 256)
        return buffer.value if copied > 0 else ""

    def process_id(self, hwnd):
        """The id of the process that owns one window, or ``None``.

        An id is a lookup key, never an identity: a caller that would
        act on the process must gather its evidence
        (:func:`process_evidence`) and let the creation record, not the
        number, say which process it is.
        """
        getter = getattr(self._user32, "GetWindowThreadProcessId", None)
        if getter is None:
            return None
        from ctypes import wintypes

        pid = wintypes.DWORD()
        getter(int(hwnd), self._ctypes.byref(pid))
        return int(pid.value) or None


def parse_key_combo(combo):
    """Resolve one declared key combination to virtual-key codes.

    Declared, total and ordered: ``ctrl+s`` is two codes pressed in that
    order and released in reverse. A name outside the table is refused with
    the declared set; a single letter or digit is accepted as itself, which
    is the only shorthand here, and it is a character class rather than a
    guess. Repeating a key is refused because ``ctrl+ctrl`` is a caller bug,
    not a chord.
    """
    if not isinstance(combo, str) or not combo.strip():
        raise OsalError(
            f"a key combination must be a non-empty string, got {combo!r}")
    tokens = [token.strip().lower() for token in combo.split("+")]
    if any(not token for token in tokens):
        raise OsalError(f"key combination {combo!r} has an empty token")
    if len(tokens) > MAX_COMBO_KEYS:
        raise OsalError(
            f"key combination {combo!r} names {len(tokens)} keys; at most "
            f"{MAX_COMBO_KEYS} are declared")
    codes = []
    for token in tokens:
        # #683 finding 22: the single-character shorthand is ASCII only. A
        # non-ASCII character used to contribute its Unicode ordinal, which
        # the native binding truncates to one byte -- `ctrl+ł` became Ctrl+A,
        # a different shortcut from the one the caller named.
        if len(token) == 1 and token.isascii() and token.isalpha():
            code = ord(token.upper())
        elif len(token) == 1 and token.isascii() and token.isdigit():
            code = ord(token)
        else:
            code = KEY_CODES.get(token)
            if code is None:
                raise OsalError(
                    f"key {token!r} is not declared; declared names are "
                    f"{sorted(KEY_CODES)}")
        codes.append(code)
    if len(set(codes)) != len(codes):
        raise OsalError(f"key combination {combo!r} names a key twice")
    return tuple(codes)


def _unicode_input_structures(ctypes):
    """Build the ``INPUT`` record family ``SendInput`` consumes.

    ``KEYBDINPUT.wScan`` is a ``WORD``, which is why one code point per
    ``keybd_event`` call could never carry text above U+00FF (#683 finding
    21). The structures are built against the same ctypes module the caller
    will size them with, so ``sizeof(INPUT)`` agrees with the ABI the binding
    declared.
    """

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = (("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_void_p))

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = (("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_void_p))

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = (("uMsg", ctypes.c_ulong),
                    ("wParamL", ctypes.c_ushort),
                    ("wParamH", ctypes.c_ushort))

    class _INPUTUNION(ctypes.Union):
        _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT),
                    ("hi", HARDWAREINPUT))

    class INPUT(ctypes.Structure):
        _fields_ = (("type", ctypes.c_ulong), ("u", _INPUTUNION))

    return INPUT, KEYBDINPUT, _INPUTUNION


def _bind_input_events(*, ctypes_module=None):
    """Load ``user32``'s input entry points and declare their signatures.

    Separate from :func:`_bind_user32` because it is a separate capability:
    finding and focusing a window loads no input entry point, and the
    focus-only build must not require them. The same test seam applies for
    the same reason -- a wrong argument type here survives to the one machine
    that could notice it, so it is exercised against an injected module.
    """
    if ctypes_module is None:
        import ctypes as ctypes_module
    ctypes = ctypes_module
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
    user32.SetCursorPos.restype = ctypes.c_int
    user32.keybd_event.argtypes = (ctypes.c_ubyte, ctypes.c_ubyte,
                                   ctypes.c_ulong, ctypes.c_void_p)
    user32.keybd_event.restype = None
    user32.mouse_event.argtypes = (ctypes.c_ulong, ctypes.c_long,
                                   ctypes.c_long, ctypes.c_ulong,
                                   ctypes.c_void_p)
    user32.mouse_event.restype = None
    INPUT, KEYBDINPUT, _INPUTUNION = _unicode_input_structures(ctypes)
    # SendInput is bound when the entry point exists; type_text refuses by
    # name when it does not, rather than falling back to the one-byte path.
    send_input = getattr(user32, "SendInput", None)
    if send_input is not None:
        send_input.argtypes = (ctypes.c_uint, ctypes.POINTER(INPUT),
                               ctypes.c_int)
        send_input.restype = ctypes.c_uint

    class POINT(ctypes.Structure):
        _fields_ = (("x", ctypes.c_long), ("y", ctypes.c_long))

    user32.ClientToScreen.argtypes = (ctypes.c_void_p, ctypes.POINTER(POINT))
    user32.ClientToScreen.restype = ctypes.c_int
    get_dpi = getattr(user32, "GetDpiForWindow", None)
    if get_dpi is not None:
        get_dpi.argtypes = (ctypes.c_void_p,)
        get_dpi.restype = ctypes.c_ulong
    return ctypes, user32, POINT, (INPUT, KEYBDINPUT, _INPUTUNION)


VK_RETURN = 0x0D


def type_units(text):
    """Split literal text into Unicode characters and explicit key presses.

    Pure so the rule is testable on any host: a newline becomes a Return press, a
    CRLF pair is one Return, any other C0 control is refused by name rather than
    typed as a character the editor will not act on, and a character above the
    BMP is emitted as the two UTF-16 units the batch needs.
    """
    if not isinstance(text, str) or not text:
        raise OsalError(f"typing needs a non-empty string, got {text!r}")
    units = []
    for character in text.replace("\r\n", "\n"):
        if character == "\n":
            units.append(("key", (VK_RETURN,)))
            continue
        unit = ord(character)
        if unit < 0x20 or unit == 0x7F:
            raise OsalError(
                f"control character {character!r} is refused rather than typed; "
                "only a newline is interpreted")
        if unit > 0xFFFF:
            # A character above the BMP is two UTF-16 code units. The pair is
            # emitted together in one atomic batch, so the character arrives
            # whole rather than as half a surrogate pair (#683 finding 21).
            encoded = character.encode("utf-16-le")
            units.append(("unicode", encoded[0] | (encoded[1] << 8)))
            units.append(("unicode", encoded[2] | (encoded[3] << 8)))
            continue
        units.append(("unicode", unit))
    return units


class _WindowsInputApi:
    """The input half of the native backend: geometry and synthetic events.

    Deliberately separate from :class:`_WindowsWindowApi`: this class owns
    the entry points that move a cursor or synthesise a keystroke, and the
    focus-only build never constructs it.

    Literal text goes through ``SendInput`` as one atomic batch of UTF-16
    code units, because ``keybd_event`` takes the character in a ``BYTE`` and
    cannot carry text above U+00FF (#683 finding 21). Clicks, key chords and
    scrolling keep ``mouse_event``/``keybd_event``: they send decided,
    already-verified input, and changing their ABI is not this finding.
    """

    name = "windows-user32-sendinput"

    def __init__(self, *, bind=None):
        if platform_name() != "windows":
            raise OsalError(
                f"the native input API binds Windows user32, which does not "
                f"exist on {platform_name()!r}")
        try:
            (self._ctypes, self._user32, self._POINT,
             (self._INPUT, self._KEYBDINPUT, self._INPUTUNION)) = (
                _bind_input_events() if bind is None else bind())
        except OsalError:
            raise
        except Exception as exc:
            raise OsalError(
                f"native Windows input needs ctypes and user32: {exc}") from None

    def move(self, x, y):
        """Put the cursor at one screen point, or refuse."""
        if not self._user32.SetCursorPos(int(x), int(y)):
            raise OsalError(
                f"SetCursorPos refused to move to ({int(x)}, {int(y)})")

    def click(self, x, y):
        """Move, then press and release the left button."""
        self.move(x, y)
        self._user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        self._user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def _type_specs(self, text):
        """The ``(unit, flags)`` records one literal string becomes.

        Shared by the batch and per-character paths so the two can never
        disagree about what a character is: a newline is a Return press,
        an astral character is its UTF-16 surrogate pair, a C0 control
        other than a newline is refused by :func:`type_units`.
        """
        specs = []
        for kind, value in type_units(text):
            if kind == "key":
                for code in value:
                    specs.append((int(code), 0))
                for code in reversed(value):
                    specs.append((int(code), KEYEVENTF_KEYUP))
                continue
            specs.append((int(value), KEYEVENTF_UNICODE))
            specs.append((int(value), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        return specs

    def _send_specs(self, specs):
        """Send one list of records as one ``SendInput`` call, or refuse."""
        send_input = getattr(self._user32, "SendInput", None)
        if send_input is None:
            raise OsalError(
                "the Windows SendInput entry point is unavailable; literal "
                "text cannot be typed without it")
        records = (self._INPUT * len(specs))()
        for index, (unit, flags) in enumerate(specs):
            records[index] = self._INPUT(
                type=INPUT_KEYBOARD,
                u=self._INPUTUNION(ki=self._KEYBDINPUT(0, unit, flags, 0, None)))
        sent = send_input(len(records), records, self._ctypes.sizeof(self._INPUT))
        if sent != len(records):
            raise OsalError(
                f"SendInput accepted {sent} of {len(records)} input records; "
                "the text was not typed atomically")

    def type_text(self, text):
        """Type one literal string as one atomic ``SendInput`` batch.

        A newline is emitted as an actual Return key press, not as Unicode U+000A:
        the launch mission of record is 2972 bytes of prose whose paragraphs only
        survive if the composer receives line breaks, and a Unicode control
        character reaches Chromium as text the editor never breaks on. Every
        other C0 control is refused before the first event, so a mission cannot be
        half-typed by a character the keyboard cannot express.

        The whole string is one ``SendInput`` batch because ``keybd_event`` takes
        the character in a ``BYTE`` and cannot carry text above U+00FF (#683
        finding 21) - and because a refusal halfway through a batch would leave
        half the text typed.
        """
        if not isinstance(text, str) or not text:
            raise OsalError(f"typing needs a non-empty string, got {text!r}")
        self._send_specs(self._type_specs(text))

    def type_text_per_character(self, text, *,
                                delay=TYPE_TEXT_PER_CHARACTER_DELAY,
                                sleep=time.sleep):
        """Type one literal string one character at a time, with a pause.

        The WinUI 3 cure: a same-instant batch garbles in that class of
        application (see :data:`TYPE_TEXT_PER_CHARACTER_DELAY`), so each
        character -- a newline as a Return press, an astral character as
        its whole surrogate pair -- goes out as its own ``SendInput``
        call, with ``delay`` seconds of pause between characters. The
        whole string is validated first, so a character the keyboard
        cannot express refuses the string before the first event rather
        than leaving it half-typed. ``sleep`` is a test seam.
        """
        if not isinstance(text, str) or not text:
            raise OsalError(f"typing needs a non-empty string, got {text!r}")
        type_units(text)  # validation pass: refuse before the first event
        for index, character in enumerate(text.replace("\r\n", "\n")):
            if index:
                sleep(delay)
            self._send_specs(self._type_specs(character))

    def key(self, codes):
        """Press the codes in order and release them in reverse."""
        codes = tuple(int(code) for code in codes)
        if not codes:
            raise OsalError("a key combination needs at least one key")
        for code in codes:
            self._user32.keybd_event(code, 0, 0, 0)
        for code in reversed(codes):
            self._user32.keybd_event(code, 0, KEYEVENTF_KEYUP, 0)

    def scroll(self, direction):
        """One wheel notch in one declared direction."""
        if direction not in SCROLL_DIRECTIONS:
            raise OsalError(
                f"scroll direction must be one of {list(SCROLL_DIRECTIONS)}, "
                f"got {direction!r}")
        delta = SCROLL_DELTA if direction == "up" else -SCROLL_DELTA
        self._user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)

    def dpi_scale(self, hwnd):
        """The window's physical-to-logical scale, or a named refusal.

        Not defaulted to 1.0: on a 125% display that default aims a quarter of
        the way off the control, and it is indistinguishable from a correct
        conversion until the click lands somewhere else.
        """
        getter = getattr(self._user32, "GetDpiForWindow", None)
        if getter is None:
            raise OsalError(
                "GetDpiForWindow is unavailable, so a client-logical target "
                "cannot be converted to the screen; refusing rather than "
                "assuming 96 DPI")
        dpi = int(getter(int(hwnd)))
        if dpi <= 0:
            raise OsalError(
                f"GetDpiForWindow returned {dpi} for window {int(hwnd)}; no "
                "scale can be derived from it")
        return dpi / 96.0

    def client_to_screen(self, hwnd, x, y):
        """Map one client point to screen coordinates, or refuse."""
        point = self._POINT()
        point.x = int(x)
        point.y = int(y)
        if not self._user32.ClientToScreen(int(hwnd),
                                           self._ctypes.byref(point)):
            raise OsalError(
                f"ClientToScreen failed for window {int(hwnd)} at "
                f"({int(x)}, {int(y)})")
        return int(point.x), int(point.y)


def windows_input_backend(*, window_api=None, input_api=None, full=False):
    """The native Windows backend: focus-only by default, all kinds on request.

    ``full=True`` adds click, type, key, scroll and submit. It is an explicit
    argument rather than a new environment flag on purpose: the opt-ins that
    gate *registration* (``DRIVER_ALLOW_WRITE`` and ``DRIVER_NATIVE_INPUT``)
    are untouched and are not widened by this function. A host that wants the
    wider backend asks for it by name and passes the result to
    ``Driver(input_backend=...)``; a driver built from settings alone keeps
    the focus-only backend it had before.

    ``input_api`` is the test seam for the ctypes edge. The decisions worth
    proving -- what is a bounded target, which pixel space a rectangle is in,
    what happens when no window is focused -- live above it and are exercised
    on every host.
    """
    api = _WindowsWindowApi() if window_api is None else window_api
    kinds = INPUT_KINDS if full else ("focus",)
    sender = None
    if full:
        sender = _WindowsInputApi() if input_api is None else input_api
    name = WINDOWS_INPUT_BACKEND_FULL_NAME if full else WINDOWS_INPUT_BACKEND_NAME

    def focus(kind, target):
        if not isinstance(target, str) or not target:
            return False, "focus requires a non-empty exact window title"
        matches = api.find_exact_visible(target)
        if len(matches) != 1:
            return False, (f"expected one visible window titled {target!r}; "
                           f"found {len(matches)}")
        if not api.focus(matches[0], target):
            return False, f"Windows refused to focus the window titled {target!r}"
        return True, "focused exact-title window"

    def aimed(kind, target):
        if (not isinstance(target, dict)
                or target.get("schema") != BOUNDED_TARGET_SCHEMA
                or not isinstance(target.get("rect"), list)):
            return False, (
                f"{kind} needs a bounded target ({BOUNDED_TARGET_SCHEMA} "
                "with window, rect and space); a window title alone is not "
                "an aim point, and guessing one would widen the consent")
        title = target.get("window")
        rect = target["rect"]
        if not isinstance(title, str) or not title:
            return False, f"{kind} target names no window title"
        if len(rect) != 4 or not all(
                isinstance(value, int) and not isinstance(value, bool)
                for value in rect):
            return False, f"{kind} target rect must be four integers, got {rect!r}"
        space = target.get("space", "client-logical")
        if space not in ("client-logical", "client-physical"):
            return False, f"{kind} target names undeclared space {space!r}"
        matches = api.find_exact_visible(title)
        if len(matches) != 1:
            return False, (f"expected one visible window titled {title!r}; "
                           f"found {len(matches)}")
        hwnd = matches[0]
        owner_pid = target.get("owner_pid")
        owner_identity = target.get("owner_identity")
        if owner_pid is not None or owner_identity is not None:
            # A target that declares its owner is aimed only at that
            # owner's window (hardening item 3): the title is shared
            # by every same-titled window on the screen, and the
            # rectangle is in the resolved window's client space, so a
            # title-only resolution can aim a commit at the wrong
            # process's dialog. A window API that cannot evidence the
            # resolved window's owner refuses a target that declares
            # one -- the declaration is not decor.
            pid_of = getattr(api, "process_id", None)
            if not callable(pid_of):
                return False, (f"{kind} target declares an owner but "
                               "the window API cannot evidence the "
                               "resolved window's owner")
            try:
                resolved_pid = pid_of(hwnd)
            except Exception as exc:  # an API failure is a refusal
                return False, (f"{kind} could not evidence the "
                               f"resolved window's owner: {exc}")
            resolved_identity = process_identity(resolved_pid)
            if (resolved_pid != owner_pid
                    or resolved_identity != owner_identity):
                return False, (f"{kind} target's window {title!r} is "
                               f"owned by (pid={resolved_pid!r}, "
                               f"identity={resolved_identity!r}), "
                               f"not the declared owner "
                               f"(pid={owner_pid!r}, "
                               f"identity={owner_identity!r}); refusing "
                               "to aim at another process's window")
        if not api.focus(hwnd, title):
            return False, f"Windows refused to focus the window titled {title!r}"
        x, y, width, height = rect
        point_x, point_y = x + width // 2, y + height // 2
        try:
            if space == "client-logical":
                scale = sender.dpi_scale(hwnd)
                point_x = int(round(point_x * scale))
                point_y = int(round(point_y * scale))
            screen_x, screen_y = sender.client_to_screen(hwnd, point_x,
                                                        point_y)
            sender.click(screen_x, screen_y)
        except OsalError as exc:
            return False, str(exc)
        except Exception as exc:  # a sender bug is a refusal, not a crash
            return False, f"{kind} failed: {exc}"
        return True, (f"{kind} at client ({point_x}, {point_y}) -> screen "
                      f"({screen_x}, {screen_y}) in window {title!r} "
                      f"({space})")

    def focused_window(kind):
        hwnd = api.foreground()
        if hwnd is None:
            return None, (f"{kind} needs a foreground window; none is "
                          "focused, and input into nothing is refused")
        try:
            return api.title_of(hwnd), ""
        except OsalError as exc:
            return None, str(exc)

    def per_character_target():
        """True when the foreground window is a WinUI-class typing target.

        Two declared signals, either sufficient: the window's class is
        in :data:`PER_CHARACTER_TYPE_WINDOW_CLASSES`, or the process
        owning the window has an image in
        :data:`PER_CHARACTER_TYPE_PROCESS_IMAGES`. A window API that
        cannot report either (a test double, a partial binding) answers
        False: the batch path is the default everywhere it is proven,
        and the per-character path is taken only on a positive
        identification of the class it cures.
        """
        hwnd = api.foreground()
        if hwnd is None:
            return False
        class_of = getattr(api, "window_class", None)
        if callable(class_of):
            try:
                if class_of(hwnd) in PER_CHARACTER_TYPE_WINDOW_CLASSES:
                    return True
            except Exception:
                pass
        pid_of = getattr(api, "process_id", None)
        if callable(pid_of):
            try:
                pid = pid_of(hwnd)
            except Exception:
                pid = None
            if pid:
                evidence = process_evidence(pid)
                if (evidence is not None
                        and evidence["image"].casefold()
                        in PER_CHARACTER_TYPE_PROCESS_IMAGES):
                    return True
        return False

    def backend(kind, *, value=None, target=None):
        if kind not in kinds:
            return False, (f"{name} does not support {kind!r}; it supports "
                           f"{list(kinds)}")
        if kind == "focus":
            if value is not None:
                return False, "focus accepts a window title and no value"
            return focus(kind, target)
        if kind in ("click", "submit"):
            if value is not None:
                return False, f"{kind} accepts a bounded target and no value"
            return aimed(kind, target)

        title, why = focused_window(kind)
        if title is None:
            return False, why
        try:
            if kind == "type":
                if not isinstance(value, str) or not value:
                    return False, "type needs a non-empty string"
                per_character = getattr(sender, "type_text_per_character",
                                        None)
                if per_character is not None and per_character_target():
                    per_character(value)
                    return True, (f"typed {len(value)} characters one at "
                                  f"a time into the foreground window "
                                  f"{title!r}")
                sender.type_text(value)
                return True, (f"typed {len(value)} characters into the "
                              f"foreground window {title!r}")
            if kind == "key":
                codes = parse_key_combo(value)
                sender.key(codes)
                return True, (f"pressed {len(codes)} keys into the "
                              f"foreground window {title!r}")
            if value not in SCROLL_DIRECTIONS:
                return False, (f"scroll direction must be one of "
                               f"{list(SCROLL_DIRECTIONS)}, got {value!r}")
            sender.scroll(value)
            return True, (f"scrolled {value} in the foreground window "
                          f"{title!r}")
        except OsalError as exc:
            return False, str(exc)
        except Exception as exc:  # a sender bug is a refusal, not a crash
            return False, f"{kind} failed: {exc}"

    backend.name = name
    backend.platform = "windows"
    backend.supported_kinds = tuple(kinds)
    return freeze_input_backend(backend)


def native_input_backend(platform=None, *, window_api=None, input_api=None,
                         full=False):
    """Return the opt-in native backend available on ``platform``.

    Focus-only by default: the conservative default is what keeps an operator
    who set ``DRIVER_NATIVE_INPUT`` for window focusing from also arming
    clicks and keystrokes without saying so. ``full=True`` is the explicit
    request for the rest of the kinds; it opens no opt-in by itself and every
    mutating action still needs consent for its exact parameters.

    ``window_api``/``input_api`` supply the window and input operations;
    omitting them uses the in-repo bindings. Having a backend object is not
    permission to drive: it becomes reachable through :func:`send_input` only
    when a host registers it.
    """
    platform = platform or platform_name()
    if platform != "windows":
        return None
    return windows_input_backend(window_api=window_api, input_api=input_api,
                                 full=full)


def register_native_input_backend(platform=None, *, window_api=None,
                                  input_api=None, full=False):
    """Register the in-repo native backend for this machine, and report it.

    This is the explicit act the empty shipped state is waiting for. It is
    deliberately a function call rather than an import side effect or a
    settings default: what a machine may be *driven* by is a deployment
    decision, so it takes a caller that decided, not a flag that happened to
    be set in the environment of a process nobody was watching.

    Registration is capability existence, never action permission. ``focus``
    is declared ``MUTATING``, so every request still has to carry consent for
    exactly ``(focus, {"target": <window title>})`` -- see
    :meth:`driver_core.executor.Executor.check_consent`. A backend registered
    here cannot widen that, and :func:`disable_input_backend` withdraws it
    again without a restart.

    Returns the registered backend record. Raises :class:`OsalError` on a
    platform with no native implementation instead of returning a backend
    that would refuse every request.
    """
    platform = platform or platform_name()
    backend = native_input_backend(platform, window_api=window_api,
                                   input_api=input_api, full=full)
    if backend is None:
        raise OsalError(
            f"no native input backend is implemented for {platform!r}; the "
            f"in-repo backend is Windows-only, so an embedding application "
            f"must supply one on this platform")
    register_input_backend(platform, backend)
    return backend


class _FrozenInputBackend:
    """Immutable registry record for a backend and its declared capabilities."""

    __slots__ = ("_backend", "_supported_kinds")

    def __init__(self, backend, supported_kinds):
        object.__setattr__(self, "_backend", backend)
        object.__setattr__(self, "_supported_kinds", supported_kinds)

    def __setattr__(self, name, value):
        raise AttributeError("registered input backend capabilities are immutable")

    @property
    def supported_kinds(self):
        return self._supported_kinds

    @property
    def name(self):
        """The backend's own name, so a health read can print one."""
        return getattr(self._backend, "name", type(self._backend).__name__)

    @property
    def platform(self):
        return getattr(self._backend, "platform", None)

    def __call__(self, kind, *, value=None, target=None):
        return self._backend(kind, value=value, target=target)


def validate_prepared_image(data):
    """Return dimensions only for a complete PNG inside the measured bounds."""
    dimensions = png_dimensions_of_bytes(data)
    if dimensions is None or not decodable_png(data):
        return None, "prepared image is not a complete, decodable PNG"
    try:
        if fit_target(*dimensions) != dimensions:
            return None, "prepared image dimensions are outside the image bounds"
    except ValueError as exc:
        return None, f"prepared image dimensions are invalid: {exc}"
    return dimensions, ""


def prepare_image_bytes(data, *, scaler=None):
    """Validate and fit a PNG capture, returning immutable prepared bytes.

    The original is never modified. PNG structure and every scanline are
    checked before a platform decoder is invoked; the composed output is
    decoded and dimension-checked again before it can become an asset.
    ``scaler`` is an internal test seam; production uses the platform scaler.
    """
    dimensions = png_dimensions_of_bytes(data)
    if dimensions is None or not decodable_png(data):
        return None, "capture is not a complete, decodable PNG"
    width, height = dimensions
    try:
        canvas_width, canvas_height = fit_target(width, height)
        draw_width, draw_height = fit_size(
            width, height, canvas_width, canvas_height)
    except ValueError as exc:
        return None, f"cannot fit image: {exc}"

    try:
        with tempfile.TemporaryDirectory(prefix="driver-image-") as directory:
            path = os.path.join(directory, "prepared.png")
            with open(path, "wb") as handle:
                handle.write(data)
            compose = scaler or _scale_image
            try:
                scaled, detail = compose(
                    path, canvas_width, canvas_height,
                    draw_width, draw_height)
            except Exception as exc:
                return None, f"image scaling failed: {exc}"
            if scaled is None:
                return None, detail or "platform image preparation failed"
            if scaled != path:
                return None, "image scaler returned an unexpected output path"
            with open(scaled, "rb") as handle:
                prepared = handle.read()
    except (OSError, ValueError) as exc:
        return None, f"image preparation failed: {exc}"

    dimensions, detail = validate_prepared_image(prepared)
    if dimensions != (canvas_width, canvas_height):
        return None, detail or "prepared PNG dimensions do not match the fit"
    return prepared, ""
