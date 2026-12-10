"""Passive readiness shared by the installed control plane and pinned watch."""

import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shlex
from datetime import datetime, timezone
from urllib.parse import urlsplit

from . import osal, process


PATH = "/api/driver/watch/readiness"
HANDOFF = "gui-control.json"
REQUEST_NONCE = "X-Harness-Watch-Nonce"
REQUEST_PROOF = "X-Harness-Watch-Proof"
CANONICAL_TASK = r"\HarnessLaptopDriverWatch"
_TASK_MARKERS = re.compile(
    r"harness(?:laptop)?(?:driver|vision|freebuff)(?:watch|supervisor|dispatch)|harnesskeepalive|"
    r"run-watch\.py|watch-(?:hidden|supervisor)\.vbs|windows_freebuff_(?:watch|runner|dispatch)|"
    r"\bharness[. ]driver(?:-watch)?\b", re.IGNORECASE)
_NONCE = re.compile(r"[a-f0-9]{32}\Z")
_INVENTORY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$pending = [System.Collections.Generic.Queue[object]]::new()
$pending.Enqueue($service.GetFolder('\'))
$rows = [System.Collections.Generic.List[object]]::new()
while ($pending.Count) {
    $folder = $pending.Dequeue()
    foreach ($child in $folder.GetFolders(0)) { $pending.Enqueue($child) }
    foreach ($task in $folder.GetTasks(1)) {
        $actions = @($task.Definition.Actions | ForEach-Object {
            if ($_.Type -eq 0) { @{execute = $_.Path; arguments = $_.Arguments} }
            else { @{type = $_.Type} }
        })
        $rows.Add(@{name = $task.Path; enabled = $task.Enabled; state = $task.State; actions = $actions})
    }
}
ConvertTo-Json -InputObject $rows.ToArray() -Depth 5 -Compress
"""


class ReadinessRefused(RuntimeError):
    def __init__(self, code, detail="", *, tasks=()):
        self.code = code
        self.tasks = tuple(tasks)
        super().__init__(f"{code}: {detail}" if detail else code)


def _config_dir():
    value = os.environ.get("HARNESS_CONFIG_DIR", "").strip() or "~/.config/harness"
    return Path(os.path.abspath(os.path.expandvars(os.path.expanduser(value))))


def _canonical_path(path):
    return os.path.normcase(os.path.realpath(path))


def _mac(token, purpose, nonce, payload=None):
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(token.encode("utf-8"), purpose + nonce.encode("ascii") + body,
                    hashlib.sha256).hexdigest()


def new_instance():
    pid = os.getpid()
    return {"instance": secrets.token_hex(16), "pid": pid,
            "process_identity": process.process_identity(pid)}


def prove_readiness(headers, token, instance, control_file):
    """Return a signed health envelope only to a client proving owner identity."""
    nonce = headers.get(REQUEST_NONCE, "")
    proof = headers.get(REQUEST_PROOF, "")
    if not token or not _NONCE.fullmatch(nonce) or not hmac.compare_digest(
            proof.encode("utf-8"), _mac(token, b"watch-request:", nonce).encode("ascii")):
        return None
    health = {"identity": instance, "control_file": _canonical_path(control_file), "state": "ready"}
    try:
        data = json.loads(Path(control_file).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            health["state"] = "CONTROL_FILE_UNREADABLE"
    except FileNotFoundError:
        health["state"] = "CONTROL_FILE_ABSENT"
    except (OSError, ValueError):
        health["state"] = "CONTROL_FILE_UNREADABLE"
    return {"health": health, "proof": _mac(token, b"watch-response:", nonce, health)}


def _read_private_config(path):
    if path.is_symlink():
        raise OSError("private GUI file unavailable")
    if not path.is_file():
        raise FileNotFoundError("private GUI file unavailable")
    with path.open(encoding="utf-8") as handle:
        return handle.read(8193)


def require_control_plane(control_file, *, config_dir=None, expected_port=None, timeout=1.5):
    """Verify the discovered running GUI, without exposing its owner credential."""
    config_dir = Path(config_dir) if config_dir is not None else _config_dir()
    try:
        handoff = json.loads(_read_private_config(config_dir / HANDOFF))
        origin = urlsplit(handoff["origin"])
        identity = handoff["identity"]
        if (origin.scheme != "http" or origin.hostname not in {"127.0.0.1", "::1"}
                or origin.username or origin.password or origin.query or origin.fragment
                or origin.path not in {"", "/"} or not origin.port
                or not isinstance(identity, dict) or not identity.get("process_identity")
                or not identity.get("instance")):
            raise ValueError("invalid GUI identity")
    except FileNotFoundError as error:
        raise ReadinessRefused("PORT_CLOSED") from error
    except (OSError, TypeError, ValueError, KeyError) as error:
        raise ReadinessRefused("IDENTITY_MISMATCH", "GUI control handoff is unavailable") from error
    if expected_port is not None and origin.port != expected_port:
        raise ReadinessRefused("PORT_MISMATCH")
    try:
        token = _read_private_config(config_dir / "desktop_token").strip()
        if not token or len(token) > 4096:
            raise OSError("invalid owner credential")
    except (OSError, ValueError) as error:
        raise ReadinessRefused("AUTH_FAILURE") from error

    nonce = secrets.token_hex(16)
    connection = http.client.HTTPConnection(origin.hostname, origin.port, timeout=timeout)
    try:
        connection.request("GET", PATH, headers={
            REQUEST_NONCE: nonce, REQUEST_PROOF: _mac(token, b"watch-request:", nonce),
            "Connection": "close",
        })
        response = connection.getresponse()
        if response.status in (401, 403):
            raise ReadinessRefused("AUTH_FAILURE")
        if response.status != 200:
            raise ReadinessRefused("IDENTITY_MISMATCH")
        packet = json.loads(response.read(8193))
        health = packet["health"]
        if not hmac.compare_digest(packet["proof"].encode("utf-8"),
                                   _mac(token, b"watch-response:", nonce, health).encode("ascii")):
            raise ReadinessRefused("AUTH_FAILURE")
        if (health["identity"] != identity or health["control_file"] != _canonical_path(control_file)
                or process.process_identity(identity["pid"]) != identity["process_identity"]):
            raise ReadinessRefused("IDENTITY_MISMATCH")
        if health["state"] != "ready":
            code = health["state"]
            raise ReadinessRefused(code if code in {"CONTROL_FILE_ABSENT", "CONTROL_FILE_UNREADABLE"}
                                   else "IDENTITY_MISMATCH")
        return health
    except TimeoutError as error:
        raise ReadinessRefused("TIMEOUT") from error
    except ConnectionError as error:
        raise ReadinessRefused("PORT_CLOSED") from error
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError) as error:
        raise ReadinessRefused("IDENTITY_MISMATCH") from error
    finally:
        connection.close()


def read_task_inventory():
    if osal.platform_name() != "windows":
        return None
    result = osal.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _INVENTORY],
                      timeout=30, max_bytes=2_097_152)
    if not result.ok or result.truncated:
        return None
    try:
        rows = json.loads(result.stdout)
    except ValueError:
        return None
    return rows if isinstance(rows, list) else None


def _task_role(row, launcher):
    actions = row["actions"]
    name = row["name"]
    if name.casefold() == CANONICAL_TASK.casefold() and len(actions) == 1:
        action = actions[0]
        if isinstance(action, dict):
            try:
                arguments = shlex.split(action.get("arguments", ""), posix=False)
            except ValueError:
                arguments = []
            executable = str(action.get("execute") or "").replace("\\", "/").rsplit("/", 1)[-1]
            if (executable.casefold() == "wscript.exe" and len(arguments) == 3
                    and [arg.casefold() for arg in arguments[:2]] == ["//b", "//nologo"]
                    and _canonical_path(arguments[2].strip('"')) == _canonical_path(launcher)):
                return "canonical"
    if _TASK_MARKERS.search(name) or any(_TASK_MARKERS.search(str(action)) for action in actions):
        return "competing"
    return "unrelated"


def watch_tasks(rows, launcher):
    if not isinstance(rows, list):
        raise ReadinessRefused("INVENTORY_INCOMPLETE")
    owners, names = [], set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or not row["name"].startswith("\\") or not isinstance(row.get("actions"), list)
                or row["name"].casefold() in names):
            raise ReadinessRefused("INVENTORY_INCOMPLETE")
        names.add(row["name"].casefold())
        role = _task_role(row, launcher)
        if role != "unrelated":
            if not isinstance(row.get("enabled"), bool):
                raise ReadinessRefused("INVENTORY_INCOMPLETE", row["name"])
            owners.append(dict(row, role=role))
    return owners


def require_watch_tasks(launcher, *, active=False):
    tasks = watch_tasks(read_task_inventory(), launcher)
    competing = [row for row in tasks if row["role"] == "competing" and row["enabled"]]
    if competing:
        raise ReadinessRefused("COMPETING_TASKS", ", ".join(row["name"] for row in competing),
                               tasks=competing)
    canonical = [row for row in tasks if row["role"] == "canonical"]
    if len(canonical) != 1 or (active and not canonical[0]["enabled"]):
        raise ReadinessRefused("INVENTORY_INCOMPLETE", "canonical watch task is not admitted")
    return tasks


def require_watch_readiness(control_file, launcher, *, active=False):
    if active:
        # A readiness pass that admits a tick is part of the launch boundary:
        # the bytes the tick will run must be the pinned bytes before the tick
        # is admitted. Passive reads (``active=False``) stay ungated -- they
        # inspect the scheduled task, they do not admit an act.
        from . import runtime_identity

        runtime_identity.require_act_identity()
    attempt = secrets.token_hex(16)
    tasks = require_watch_tasks(launcher, active=active)
    require_control_plane(control_file)
    return {"attempt": attempt, "checked_at": datetime.now(timezone.utc).isoformat(), "tasks": tasks}
