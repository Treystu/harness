"""Service control for the local Harness server (#1192).

Owner requirement (2026-12-27, #1183 c.8136537055): the landed Harness must be
fully controllable from the status bar AND from the web GUI, with start, stop,
restart and status at parity between the two surfaces.

The status-bar surface is ``scripts/windows_harness_service.ps1`` (one process:
supervisor + tray). This module is the web GUI's side of the same contract:

* status - reads the supervisor's ``state.json`` with the same freshness rule
  the tray uses (a stale state must not show a green MCP row) and probes the
  loopback GUI port;
* start / stop / restart - when a fresh supervisor is alive, the request is
  written to ``control.json`` and the supervisor performs it on its next tick
  (the same handlers the tray menu runs). With no supervisor (plain
  ``harness serve`` / ``harness desktop``), stop shuts this server down and
  restart also launches a detached replacement server once the old port is
  free.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import osal

SUPERVISOR_DIR_ENV = "HARNESS_SUPERVISOR_DIR"
STATE_FILENAME = "state.json"
CONTROL_FILENAME = "control.json"
DRAIN_FILENAME = "drain.json"
STATE_MAX_AGE_SECONDS = 120
STATE_FUTURE_TOLERANCE_SECONDS = 30
ACTIONS = ("start", "stop", "restart", "open", "exit")
CONTROLS = ("status",) + ACTIONS
SHUTDOWN_DELAY_SECONDS = 0.25
GUI_SHORTCUT_FILENAME = "gui-open.url"
RELAUNCH_WAIT_SECONDS = 30.0
REPLACE_RETRY_SECONDS = 5.0
REPLACE_RETRY_INITIAL_DELAY = 0.01
REPLACE_RETRY_MAX_DELAY = 0.25


class ServiceControlError(RuntimeError):
    """A service-control request could not be carried out."""


def supervisor_dir():
    """The supervisor folder the tray script reads and writes."""
    override = os.environ.get(SUPERVISOR_DIR_ENV)
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".harness", "supervisor")


def default_state_path():
    return os.path.join(supervisor_dir(), STATE_FILENAME)


def default_control_path():
    return os.path.join(supervisor_dir(), CONTROL_FILENAME)


def default_drain_path():
    return os.path.join(supervisor_dir(), DRAIN_FILENAME)


def _current_process_birth_ticks():
    """Current process FILETIME birth ticks on Windows, else 0."""
    if not osal.IS_WINDOWS:
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if k32.GetProcessTimes(k32.GetCurrentProcess(), ctypes.byref(created),
                               ctypes.byref(exited), ctypes.byref(kernel),
                               ctypes.byref(user)):
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
    except (OSError, AttributeError, ValueError):
        pass
    return 0


def current_process_identity():
    """Return (birth_ticks, generation) for this process.

    This is the single seam for local process identity. Both
    current_process_generation and read_drain_request read this helper, so a
    test patches it to set the birth ticks and the generation together on
    every platform. On Windows birth_ticks is a non-zero FILETIME; on other
    platforms it is 0 and the generation is empty.
    """
    birth = _current_process_birth_ticks()
    pid = os.getpid()
    return birth, ("{}-{}".format(pid, birth) if birth > 0 else "")


def current_process_generation():
    """Exact active-run generation string for this process."""
    return current_process_identity()[1]


DRAIN_STATE_ABSENT = "absent"
DRAIN_STATE_VALID = "valid"
DRAIN_STATE_UNKNOWN = "unknown"


def _drain_reading(state, hold=None):
    return {"state": state, "hold": hold}


def _positive_marker_int(value):
    """Parse an identity integer without bool/float coercion or truncation."""
    if type(value) is int:
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        parsed = int(value)
    else:
        raise ValueError("identity is not an integer")
    if parsed <= 0:
        raise ValueError("identity must be positive")
    return parsed


def _marker_birth(pid, birth, generation):
    """Return a coherent birth identity, or None when identity is unavailable.

    A generation encodes the same PID and birth ticks. If both forms are
    supplied, neither may contradict the other.
    """
    stamp = None
    if birth is not None and birth != "" and not (
            type(birth) is int and birth == 0):
        stamp = _positive_marker_int(birth)
    if generation is not None and generation != "":
        if not isinstance(generation, str):
            raise ValueError("generation is not a string")
        match = re.fullmatch(r"([0-9]+)-([0-9]+)", generation)
        if not match:
            raise ValueError("generation is malformed")
        gen_pid, gen_birth = map(_positive_marker_int, match.groups())
        if gen_pid != pid or (stamp is not None and stamp != gen_birth):
            raise ValueError("generation contradicts identity")
        stamp = gen_birth
    return stamp


def read_drain_hold(directory=None, *, now=None, pid=None, generation=None,
                    birth_ticks=None):
    """Read drain.json as a tri-state hold for this server process.

    Absent means no request file, a directory at the path, a coherent hold
    for a different PID or a verified different generation of this PID.
    Valid means the hold names this process and remains closed even after
    its recovery deadline. Unknown means the marker or identity cannot be
    parsed or is internally contradictory; admission remains closed.
    """
    path = os.path.join(directory or globals()["supervisor_dir"](),
                        DRAIN_FILENAME)
    if os.path.isdir(path):
        return _drain_reading(DRAIN_STATE_ABSENT)
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return _drain_reading(DRAIN_STATE_ABSENT)
    except (OSError, ValueError):
        return _drain_reading(DRAIN_STATE_UNKNOWN)
    if not isinstance(data, dict):
        return _drain_reading(DRAIN_STATE_UNKNOWN)
    try:
        target = _positive_marker_int(data.get("target_pid"))
        target_birth = _marker_birth(target, data.get("target_birth_ticks"),
                                     data.get("generation"))
    except (TypeError, ValueError):
        return _drain_reading(DRAIN_STATE_UNKNOWN)
    try:
        current = os.getpid() if pid is None else _positive_marker_int(pid)
    except (TypeError, ValueError):
        return _drain_reading(DRAIN_STATE_UNKNOWN)
    if target != current:
        return _drain_reading(DRAIN_STATE_ABSENT)
    local_birth = 0
    local_generation = ""
    if current == os.getpid():
        local_birth, local_generation = current_process_identity()
    try:
        current_birth = _marker_birth(
            current, birth_ticks if birth_ticks is not None else local_birth,
            generation if generation is not None else local_generation)
    except (TypeError, ValueError):
        return _drain_reading(DRAIN_STATE_UNKNOWN)
    if target_birth is not None and current_birth is not None:
        if target_birth != current_birth:
            return _drain_reading(DRAIN_STATE_ABSENT)
    # Missing identity is not proof of replacement; keep the hold closed.
    # The finite deadline governs recovery action only, never admission.
    return _drain_reading(DRAIN_STATE_VALID, data)


def read_drain_request(directory=None, *, now=None, pid=None, generation=None,
                       birth_ticks=None):
    """Return the hold for this process, or None when no hold applies.

    An unknown (unresolved) reading returns a blocked marker dict, never None,
    so a caller that checks ``is not None`` cannot turn an unreadable hold
    into open admission. Callers that need to tell valid from unknown use
    read_drain_hold() directly.
    """
    reading = read_drain_hold(directory, now=now, pid=pid, generation=generation,
                              birth_ticks=birth_ticks)
    if reading["state"] == DRAIN_STATE_VALID:
        return reading["hold"]
    if reading["state"] == DRAIN_STATE_UNKNOWN:
        return {"state": DRAIN_STATE_UNKNOWN, "hold": True,
                "unresolved": True}
    return None


def _config_dir(config_dir=None):
    """The operator config folder (overridable for tests and the supervisor)."""
    if config_dir is not None:
        return os.path.expanduser(config_dir)
    from .config import CONFIG_DIR
    return CONFIG_DIR


def read_open_url(config_dir=None):
    """The loopback GUI URL from the recovery shortcut, like the tray's Open.

    The shortcut carries the token in its fragment; it is only handed to the
    local browser opener, never printed or returned in an API payload.
    """
    path = os.path.join(_config_dir(config_dir), GUI_SHORTCUT_FILENAME)
    try:
        with open(path, encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        raise ServiceControlError(f"recovery shortcut not found: {path}") from exc
    url = ""
    for line in lines:
        if "=" in line:
            key, value = line.split("=", 1)
            if key.strip().lower() == "url":
                url = value.strip()
                break
    if not url:
        raise ServiceControlError(f"recovery shortcut has no URL line: {path}")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme not in ("http", "https")
            or host not in ("127.0.0.1", "localhost", "::1")):
        raise ServiceControlError(
            f"recovery shortcut URL is not loopback http: {path}")
    return url


def probe_port(port, host="127.0.0.1", timeout=0.4):
    """True when a loopback TCP connection is accepted on the UI port."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


_ISO_FRACTION_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})\.(\d+)(.*)$")


def _parse_timestamp(text):
    if not text:
        return None
    value = str(text).strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    # The supervisor writes updated_at with PowerShell's round-trip format
    # (7 fractional digits). Python 3.9's datetime.fromisoformat accepts only
    # 3 or 6 digits, so normalize the fraction to 6 digits before parsing
    # (#1192 E24 runtime defect: a fresh state read as stale on Python 3.9).
    match = _ISO_FRACTION_RE.match(value)
    if match:
        head, fraction, tail = match.groups()
        value = f"{head}.{fraction[:6].ljust(6, '0')}{tail}"
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def read_supervisor_marker(path=None, *, now=None,
                           max_age=STATE_MAX_AGE_SECONDS):
    """Classify the supervisor state marker as fresh, stale, absent or invalid.

    A missing file, a corrupt file and an aged file are different facts. The
    status surface keeps the old boolean ``state_fresh`` for callers while
    also publishing the exact marker classification so an operator can tell a
    first start from a broken marker from a stale supervisor.
    """
    path = path or default_state_path()
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"marker": "absent", "state": None, "fresh": False,
                "reason": "state file not found"}
    except (OSError, ValueError):
        return {"marker": "invalid", "state": None, "fresh": False,
                "reason": "state file is unreadable or not valid JSON"}
    if not isinstance(data, dict):
        return {"marker": "invalid", "state": None, "fresh": False,
                "reason": "state file is not a JSON object"}
    stamp = _parse_timestamp(data.get("updated_at"))
    if stamp is None:
        return {"marker": "invalid", "state": data, "fresh": False,
                "reason": "updated_at is missing or invalid"}
    now = time.time() if now is None else now
    age = now - stamp
    if age < -STATE_FUTURE_TOLERANCE_SECONDS:
        return {"marker": "invalid", "state": data, "fresh": False,
                "reason": "updated_at is in the future"}
    if age > max_age:
        return {"marker": "stale", "state": data, "fresh": False,
                "reason": "state marker is older than the freshness limit"}
    return {"marker": "fresh", "state": data, "fresh": True,
            "reason": "state marker is fresh"}


def read_supervisor_state(path=None):
    """The supervisor's last state.json, or None when missing/unreadable."""
    return read_supervisor_marker(path)["state"]


def state_is_fresh(state, now=None, max_age=STATE_MAX_AGE_SECONDS):
    """Mirror the tray's freshness rule on ``updated_at``."""
    if not isinstance(state, dict):
        return False
    stamp = _parse_timestamp(state.get("updated_at"))
    if stamp is None:
        return False
    now = time.time() if now is None else now
    age = now - stamp
    return -STATE_FUTURE_TOLERANCE_SECONDS <= age <= max_age


def cli_present():
    """The CLI row: `.venv/Scripts/harness.exe` in the repo, or `harness` on PATH."""
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    exe = os.path.join(repo, ".venv", "Scripts", "harness.exe")
    if os.path.exists(exe):
        return True
    return osal.which("harness") is not None


def snapshot(host="127.0.0.1", port=None, *, state_file=None, probe=None,
             now=None, cli=None, drain_directory=None):
    """Status rows at parity with the tray snapshot.

    ``probe`` is ``callable(port, host) -> bool``; defaults to a TCP connect.
    ``state_file`` defaults to the operator's supervisor state.json; ``now``
    may be an epoch float for deterministic freshness tests.
    """
    if port is None:
        from .config import ui_port
        port = ui_port()
    port = int(port)
    marker = read_supervisor_marker(state_file, now=now)
    state = marker["state"]
    drain = read_drain_hold(drain_directory, now=now)
    gui = bool((probe or probe_port)(port, host))
    fresh = bool(marker["fresh"] and state_is_fresh(state, now=now))
    mcp = bool(gui and fresh and state.get("mcp_ok") is True)
    tools = int(state.get("mcp_tools") or 0) if mcp else 0
    desired = state.get("desired_running") if fresh else None
    control_port = state.get("control_port") if (fresh and state) else None
    control_url = ""
    if control_port:
        try:
            control_url = f"http://{host}:{int(control_port)}"
        except (TypeError, ValueError):
            control_url = ""
    return {
        "running": gui,
        "gui": gui,
        "mcp": mcp,
        "tools": tools,
        "cli": bool(cli_present() if cli is None else cli),
        "supervisor": bool(fresh),
        "desired_running": bool(desired) if isinstance(desired, bool) else None,
        "state_fresh": fresh,
        "state_marker": marker["marker"],
        "state_reason": marker["reason"],
        "drain_hold": drain["state"],
        "drain_unresolved": drain["state"] == DRAIN_STATE_UNKNOWN,
        "commit": str(state.get("served_commit") or "") if (gui and state) else "",
        "port": port,
        "address": f"{host}:{port}",
        "control_port": int(control_port) if control_url else None,
        "control_url": control_url,
        "controls": list(CONTROLS),
    }


def _next_seq(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            current = json.load(handle)
        return int(current.get("seq") or 0) + 1
    except (OSError, ValueError, TypeError, AttributeError):
        return 1


_PROCESS_CONTROL_LOCK = threading.Lock()


@contextlib.contextmanager
def _control_file_lock(path, timeout=5.0):
    """Serialize the read-modify-write of control.json across threads/processes."""
    lock_path = path + ".lock"
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _PROCESS_CONTROL_LOCK:
        deadline = time.monotonic() + timeout
        fd = None
        while True:
            try:
                fd = osal.acquire_file_lock(lock_path)
                break
            except osal.OsalError as exc:
                if time.monotonic() >= deadline:
                    raise ServiceControlError(
                        "service control request lock timed out") from exc
                time.sleep(0.01)
        try:
            yield
        finally:
            try:
                osal.release_file_lock(fd)
            except OSError:
                pass


def _replace_control_file(tmp, path):
    """Replace *path* with *tmp*, retrying while a reader holds it open.

    On Windows ``os.replace`` fails with PermissionError (WinError 5) when the
    supervisor is reading control.json at the same moment (D-R7-1, #1198).
    The supervisor's read is short, so a bounded backoff retry succeeds; the
    temp file stays in place until the deadline, then the last error raises.
    """
    deadline = time.monotonic() + REPLACE_RETRY_SECONDS
    delay = REPLACE_RETRY_INITIAL_DELAY
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, REPLACE_RETRY_MAX_DELAY)


def write_control_request(action, *, source="web", control_file=None, seq=None):
    """Write one supervisor control request atomically; returns the payload."""
    if action not in ACTIONS:
        raise ValueError(f"unknown service action: {action}")
    path = control_file or default_control_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _control_file_lock(path):
        payload = {
            "action": action,
            "source": source,
            "requested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "seq": int(seq) if seq is not None else _next_seq(path),
        }
        tmp = (f"{path}.{os.getpid()}.{threading.get_ident()}."
               f"{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_control_file(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return payload


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _wait_port_down(host, port, timeout=RELAUNCH_WAIT_SECONDS):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not probe_port(port, host, timeout=0.2):
            return True
        time.sleep(0.2)
    return False


def spawn_relaunch(host, port, log_path=None):
    """Start a detached helper that waits for the old server and starts a new one."""
    argv = [osal.python_exe(), "-m", "harness.service_control", "--relaunch",
            "--host", str(host), "--port", str(int(port))]
    if log_path:
        argv.extend(["--log-file", str(log_path)])
    return osal.spawn_detached(argv, cwd=_repo_root())


def _wait_instance_lock_free(timeout=RELAUNCH_WAIT_SECONDS):
    """Wait until the single-instance GUI lock can be acquired (then release it).

    A desktop window can keep the lock for a moment after its listener closes;
    the replacement server must not start against a lock the old process still
    holds. Acquiring and releasing the same OS lock proves it is free.
    """
    from .server import gui_instance_lock_path

    path = str(gui_instance_lock_path())
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        fd = None
        try:
            fd = osal.acquire_file_lock(path)
            return True
        except osal.OsalError:
            time.sleep(0.2)
        finally:
            if fd is not None:
                try:
                    osal.release_file_lock(fd)
                except OSError:
                    pass
    return False


def _do_relaunch(host, port, log_file=None):
    if not _wait_port_down(host, port):
        return 1
    _wait_instance_lock_free()
    time.sleep(0.1)
    command = [osal.python_exe(), "-m", "harness", "serve",
               "--host", host, "--port", str(int(port))]
    if log_file:
        command.extend(["--log-file", log_file])
    osal.spawn_detached(command, cwd=_repo_root())
    return 0


# ---------------------------------------------------------------------------
# Always-on supervisor control endpoint (#1192)
# ---------------------------------------------------------------------------

_CORS_HEADERS = ("X-Harness-Auth", "Content-Type")


def _is_loopback_origin(origin):
    if not origin:
        return False
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1")
            and parsed.path in ("", "/") and not parsed.params
            and not parsed.query and not parsed.fragment)


class ControlHandler(BaseHTTPRequestHandler):
    """The web GUI's control surface while the managed server is down.

    Hosted by the supervisor's control daemon, not by the managed server, so a
    web Stop keeps a reachable endpoint for status and a later Start (parity
    with the tray icon, which stays after Harness stops).
    """

    server_version = "harness-service-control/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # no request log with credentials
        return

    def _loopback_host(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _cors_origin(self):
        origin = self.headers.get("Origin")
        return origin if _is_loopback_origin(origin) else None

    def _write_cors(self):
        origin = self._cors_origin()
        if not origin:
            return False
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", ", ".join(_CORS_HEADERS))
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "600")
        return True

    def _send(self, code, payload=None):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if code != 204:
            self.send_header("Content-Length", str(len(body)))
        self._write_cors()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _error(self, code, message):
        self._send(code, {"error": message})

    def _owner_token(self):
        token = getattr(self.server, "owner_token", "")
        if callable(token):
            try:
                token = token()
            except Exception:
                token = ""
        return token or ""

    def _authorized(self, token=None):
        token = self._owner_token() if token is None else token
        if not token:
            return False
        candidates = [self.headers.get("X-Harness-Auth", "")]
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            candidates.append(auth[7:].strip())
        return any(
            hmac.compare_digest(candidate.encode("utf-8", "replace"),
                                token.encode("utf-8"))
            for candidate in candidates)

    def _drain(self):
        try:
            remaining = min(max(0, int(self.headers.get("Content-Length") or 0)),
                            65536)
        except ValueError:
            return
        if remaining > 0:
            try:
                self.rfile.read(remaining)
            except OSError:
                self.close_connection = True

    def _guard(self):
        # Drain first: a refusal written before the request body is read can be
        # destroyed by a socket reset when the unread body is closed.
        if not self._loopback_host():
            self._drain()
            self.close_connection = True
            self._error(403, "forbidden host (loopback only)")
            return False
        token = self._owner_token()
        if not token:
            self._drain()
            self._error(503, "owner credential is not configured for service control")
            return False
        if not self._authorized(token):
            self._drain()
            self.close_connection = True
            self._error(401, "This browser is not connected to Harness")
            return False
        return True

    def _status_payload(self):
        status = dict(self.server.snapshot_fn() or {})
        status["control_port"] = self.server.control_port
        status["control_url"] = f"http://127.0.0.1:{self.server.control_port}"
        status["controls"] = list(CONTROLS)
        return status

    def do_OPTIONS(self):
        self._drain()
        if not self._loopback_host() or not self._cors_origin():
            return self._error(403, "preflight requires a loopback origin")
        return self._send(204)

    def do_GET(self):
        path = urlparse(self.path).path
        if path != "/api/service/status":
            self._drain()
            return self._error(404, f"no such endpoint: {path}")
        if not self._guard():
            return
        return self._send(200, self._status_payload())

    def do_POST(self):
        path = urlparse(self.path).path
        action = None
        for name in ACTIONS:
            if path == f"/api/service/{name}":
                action = name
        if action is None:
            self._drain()
            return self._error(404, f"no such endpoint: {path}")
        if not self._guard():
            return
        self._drain()
        try:
            request = write_control_request(action, source="web",
                                            control_file=self.server.control_file)
        except (OSError, ValueError, ServiceControlError) as exc:
            return self._error(503, f"could not write the service control request: {exc}")
        return self._send(200, {"ok": True, "action": action,
                                "via": "supervisor", "request": request,
                                "status": self._status_payload()})

    def _unsupported(self):
        self._drain()
        return self._error(405, f"method not allowed: {self.command}")

    do_PUT = _unsupported
    do_DELETE = _unsupported
    do_PATCH = _unsupported


class ControlServer(ThreadingHTTPServer):
    """Loopback-only control endpoint; one owner token from the config dir."""

    allow_reuse_address = not osal.IS_WINDOWS
    daemon_threads = True

    def __init__(self, address, handler, *, owner_token=None, snapshot_fn=None,
                 control_file=None, managed_port=0):
        self.owner_token = owner_token or ""
        self.snapshot_fn = snapshot_fn or (lambda: {})
        self.control_file = control_file or default_control_path()
        self.managed_port = int(managed_port or 0)
        super().__init__(address, handler)
        self.control_port = int(self.server_address[1])


def make_control_server(host="127.0.0.1", port=0, *, owner_token=None,
                        snapshot_fn=None, control_file=None, managed_port=0):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ServiceControlError("the service control endpoint binds loopback only")
    return ControlServer((host, int(port)), ControlHandler,
                         owner_token=owner_token, snapshot_fn=snapshot_fn,
                         control_file=control_file, managed_port=managed_port)


def _load_owner_token(config_dir=None):
    from .ui_auth import read_ui_token

    if config_dir is None:
        from .config import CONFIG_DIR
        config_dir = CONFIG_DIR
    return read_ui_token(os.path.join(config_dir, "desktop_token"))


def serve_control(opts):
    """Run the always-on control endpoint until interrupted."""
    # Read the owner token on each request: on a fresh host the managed server
    # may create desktop_token after this always-on daemon starts (#1195 defect 1).
    def token_provider():
        return _load_owner_token(opts.config_dir)

    def snapshot_fn():
        state = read_supervisor_state(default_state_path()) or {}
        managed = opts.managed_port or int(state.get("port") or 0)
        if not managed:
            from .config import ui_port
            managed = ui_port()
        return snapshot(opts.host, managed, state_file=default_state_path(),
                        probe=probe_port, cli=cli_present())

    server = make_control_server(opts.host, opts.port, owner_token=token_provider,
                                 snapshot_fn=snapshot_fn,
                                 control_file=default_control_path(),
                                 managed_port=opts.managed_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(prog="harness.service_control")
    ap.add_argument("--relaunch", action="store_true")
    ap.add_argument("--serve-control", action="store_true")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--managed-port", type=int, default=0)
    ap.add_argument("--supervisor-dir", default=None)
    ap.add_argument("--config-dir", default=None)
    ap.add_argument("--log-file", default=None)
    opts = ap.parse_args(argv)
    if opts.supervisor_dir:
        os.environ[SUPERVISOR_DIR_ENV] = opts.supervisor_dir
    if opts.relaunch:
        if not opts.port:
            return 2
        return _do_relaunch(opts.host, opts.port, opts.log_file)
    if opts.serve_control:
        if not opts.port:
            return 2
        return serve_control(opts)
    return 2


def _run_soon(callback, delay=SHUTDOWN_DELAY_SECONDS):
    timer = threading.Timer(delay, callback)
    # Non-daemon: the interpreter must wait for a scheduled stop/restart
    # callback to finish, including spawning the detached relaunch helper,
    # before the old process exits (Codex P1 on #1195).
    timer.daemon = False
    timer.start()
    return timer


class ServiceControl:
    """Handles /api/service/* for one running UI server.

    ``shutdown`` stops this server (``httpd.shutdown``); ``relaunch`` starts a
    replacement (``callable(host, port, log_path)``); ``schedule`` defers a
    callback so the HTTP response leaves before the server stops.
    """

    def __init__(self, *, host="127.0.0.1", port=None, shutdown=None,
                 relaunch=None, state_file=None, control_file=None,
                 probe=None, now=None, schedule=None, log_path=None,
                 cli=None, source="web", config_dir=None, open_url=None):
        self.host = host
        self.port = port
        self._shutdown = shutdown
        self._relaunch = relaunch or spawn_relaunch
        self.state_file = state_file
        self.control_file = control_file
        self._probe = probe
        self._now = now
        self._schedule = schedule or _run_soon
        self._log_path = log_path
        self._cli = cli
        self._source = source
        self._config_dir = config_dir
        self._open_url = open_url

    def _now_value(self):
        return self._now() if callable(self._now) else self._now

    def status(self):
        return snapshot(self.host, self.port, state_file=self.state_file,
                        probe=self._probe, now=self._now_value(),
                        cli=self._cli)

    def _supervisor_active(self):
        state = read_supervisor_state(self.state_file or default_state_path())
        return state_is_fresh(state, now=self._now_value())

    def _write(self, action):
        return write_control_request(action, source=self._source,
                                     control_file=self.control_file)

    def start(self):
        st = self.status()
        if st["running"]:
            if self._supervisor_active():
                self._write("start")
                return {"ok": True, "action": "start", "already_running": True,
                        "via": "supervisor", "status": st}
            return {"ok": True, "action": "start", "already_running": True,
                    "via": "self", "status": st}
        if self._supervisor_active():
            self._write("start")
            return {"ok": True, "action": "start", "already_running": False,
                    "via": "supervisor", "status": st}
        self._relaunch(self.host, st["port"], self._log_path)
        return {"ok": True, "action": "start", "already_running": False,
                "via": "self", "status": st}

    def stop(self):
        st = self.status()
        if self._supervisor_active():
            self._write("stop")
            return {"ok": True, "action": "stop", "via": "supervisor",
                    "status": st}
        if self._shutdown is None:
            raise ServiceControlError("this server has no shutdown control")
        self._schedule(self._shutdown)
        return {"ok": True, "action": "stop", "via": "self", "status": st}

    def restart(self):
        st = self.status()
        if self._supervisor_active():
            self._write("restart")
            return {"ok": True, "action": "restart", "via": "supervisor",
                    "status": st}
        if self._shutdown is None:
            raise ServiceControlError("this server has no shutdown control")

        def _relaunch_after_stop():
            self._shutdown()
            self._relaunch(self.host, st["port"], self._log_path)

        self._schedule(_relaunch_after_stop)
        return {"ok": True, "action": "restart", "via": "self", "status": st}

    def open(self):
        """Open Harness GUI: the tray's Open item, reachable from the web GUI."""
        st = self.status()
        if self._supervisor_active():
            self._write("open")
            return {"ok": True, "action": "open", "via": "supervisor",
                    "status": st}
        url = read_open_url(self._config_dir)
        opener = self._open_url or osal.open_url
        if not opener(url):
            raise ServiceControlError("no browser accepted the Harness GUI URL")
        return {"ok": True, "action": "open", "via": "self",
                "opened": True, "status": st}

    def exit(self):
        """Exit Harness: stop the supervisor/tray, or this server with no supervisor."""
        st = self.status()
        if self._supervisor_active():
            self._write("exit")
            return {"ok": True, "action": "exit", "via": "supervisor",
                    "status": st}
        if self._shutdown is None:
            raise ServiceControlError("this server has no shutdown control")
        self._schedule(self._shutdown)
        return {"ok": True, "action": "exit", "via": "self", "status": st}


if __name__ == "__main__":
    raise SystemExit(main())
