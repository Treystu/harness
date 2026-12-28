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

import json
import os
import socket
import threading
import time
from datetime import datetime, timezone

from . import osal

SUPERVISOR_DIR_ENV = "HARNESS_SUPERVISOR_DIR"
STATE_FILENAME = "state.json"
CONTROL_FILENAME = "control.json"
STATE_MAX_AGE_SECONDS = 120
STATE_FUTURE_TOLERANCE_SECONDS = 30
ACTIONS = ("start", "stop", "restart")
CONTROLS = ("status",) + ACTIONS
SHUTDOWN_DELAY_SECONDS = 0.25
RELAUNCH_WAIT_SECONDS = 30.0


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


def probe_port(port, host="127.0.0.1", timeout=0.4):
    """True when a loopback TCP connection is accepted on the UI port."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _parse_timestamp(text):
    if not text:
        return None
    value = str(text).strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def read_supervisor_state(path=None):
    """The supervisor's last state.json, or None when missing/unreadable."""
    path = path or default_state_path()
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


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
             now=None, cli=None):
    """Status rows at parity with the tray snapshot.

    ``probe`` is ``callable(port, host) -> bool``; defaults to a TCP connect.
    ``state_file`` defaults to the operator's supervisor state.json; ``now``
    may be an epoch float for deterministic freshness tests.
    """
    if port is None:
        from .config import ui_port
        port = ui_port()
    port = int(port)
    state = read_supervisor_state(state_file)
    gui = bool((probe or probe_port)(port, host))
    fresh = state_is_fresh(state, now=now)
    mcp = bool(gui and fresh and state.get("mcp_ok") is True)
    tools = int(state.get("mcp_tools") or 0) if mcp else 0
    desired = state.get("desired_running") if fresh else None
    return {
        "running": gui,
        "gui": gui,
        "mcp": mcp,
        "tools": tools,
        "cli": bool(cli_present() if cli is None else cli),
        "supervisor": bool(fresh),
        "desired_running": bool(desired) if isinstance(desired, bool) else None,
        "state_fresh": fresh,
        "commit": str(state.get("served_commit") or "") if (gui and state) else "",
        "port": port,
        "address": f"{host}:{port}",
        "controls": list(CONTROLS),
    }


def _next_seq(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            current = json.load(handle)
        return int(current.get("seq") or 0) + 1
    except (OSError, ValueError, TypeError, AttributeError):
        return 1


def write_control_request(action, *, source="web", control_file=None, seq=None):
    """Write one supervisor control request atomically; returns the payload."""
    if action not in ACTIONS:
        raise ValueError(f"unknown service action: {action}")
    path = control_file or default_control_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "action": action,
        "source": source,
        "requested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seq": int(seq) if seq is not None else _next_seq(path),
    }
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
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


def relaunch(argv=None):
    """Helper entry point: wait for the old port to close, then start `harness serve`."""
    import argparse

    ap = argparse.ArgumentParser(prog="harness.service_control")
    ap.add_argument("--relaunch", action="store_true")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--log-file", default=None)
    opts = ap.parse_args(argv)
    if not opts.relaunch:
        return 2
    if not _wait_port_down(opts.host, opts.port):
        return 1
    time.sleep(0.2)
    command = [osal.python_exe(), "-m", "harness", "serve",
               "--host", opts.host, "--port", str(opts.port)]
    if opts.log_file:
        command.extend(["--log-file", opts.log_file])
    osal.spawn_detached(command, cwd=_repo_root())
    return 0


def _run_soon(callback, delay=SHUTDOWN_DELAY_SECONDS):
    timer = threading.Timer(delay, callback)
    timer.daemon = True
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
                 cli=None, source="web"):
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


if __name__ == "__main__":
    raise SystemExit(relaunch())
