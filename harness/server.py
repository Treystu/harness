"""harness serve: the localhost web UI + JSON API over the ONE core.

The third face of the harness (library, CLI, MCP, and now a local web UI).
Design rules, inherited from the MCP server:

- **No new policy.** Dispatch endpoints call the same engine entry points the
  CLI calls (apply_session / engine.apply_batch / cli._run_claims_verify /
  bench.run_bench). Consent, spend preflight, verify-gate validation, and the
  trust gates all stay exactly where they are -- the UI adds a human approval
  step (the dispatch form) on top, never instead.
- **Loopback only.** The server binds 127.0.0.1 and rejects non-loopback
  Host headers (DNS-rebinding guard). A persisted per-user owner token gates
  every /api route. An optional ``--auth-token`` / ``HARNESS_UI_AUTH_TOKEN``
  adds a session token while the owner token remains valid for recovery and
  browser pairing.
- **Events, not scraping.** Run progress is the Phase-1 typed event stream
  (harness/events.py): the server registers one sink into a bounded ring
  buffer; the browser polls ``/api/events`` / ``/api/runs/{id}/events``.
- **Cooperative cancel.** Runs receive a cancel_check closure (the same
  seam the MCP server uses); ``POST /api/runs/{id}/cancel`` flips it.
"""
import argparse
import atexit
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import urlparse, parse_qs

from . import __version__ as HARNESS_VERSION
from . import events as _events
from . import script as _script
from .agent import AutonomousAgent
from .request_intent import classify_prompt_intent
import harness.history as _history
from .batch import BatchOptions
from .config import (HARD_MAX_COST, HARD_TASK_MAX_COST, load_settings,
                     resolve_api_key, ui_port, update_config)
from .errors import HarnessError, ToolCancelled
from .jev_policy import flush_all_fallbacks
from . import osal
from .history import delete_chat_session, list_chat_sessions, load_chat_history as _history_load_chat_history
from .session import (apply_session, governor_for, ledger_for, run_meta)
from .ledger_canary import maybe_run_canaries
from .ledger_sweep import LedgerSweeper
from .workspace import require_workspace, resolve_workspace_path
from .ui_auth import load_or_create_ui_token, write_ui_handoff
from .state_report import BackendMonitor

# Single-owner delegation with patch-propagation: tests patch server.get_default_history_dir,
# so wrappers temporarily install that patched function into harness.history before delegating.
_orig_get_default_history_dir = _history.get_default_history_dir
def get_default_history_dir():
    return _orig_get_default_history_dir()

def _list_chat_sessions():
    orig = _history.get_default_history_dir
    try:
        _history.get_default_history_dir = get_default_history_dir
        return list_chat_sessions()
    finally:
        _history.get_default_history_dir = orig

def _delete_chat_session(session_id: str) -> bool:
    orig = _history.get_default_history_dir
    try:
        _history.get_default_history_dir = get_default_history_dir
        return delete_chat_session(session_id)
    finally:
        _history.get_default_history_dir = orig

def _save_chat_turn(session_id: str, turn):
    """Persist a chat turn through the patch-propagating history seam."""
    orig = _history.get_default_history_dir
    try:
        _history.get_default_history_dir = get_default_history_dir
        return _history.save_chat_turn(session_id, turn)
    finally:
        _history.get_default_history_dir = orig

def load_chat_history(session_id: str, history_dir=None):
    orig = _history.get_default_history_dir
    try:
        _history.get_default_history_dir = get_default_history_dir
        return _history_load_chat_history(session_id, history_dir)
    finally:
        _history.get_default_history_dir = orig


UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
# SITE local mode: the static Proof Bench pages (site/public) served next to
# the legacy UI, so `harness serve` is the single local entrypoint for both.
SITE_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                         "site", "public")
SITE_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}
MAX_EVENT_BUFFER = 4000
MAX_EVENT_BYTES = 8 * 1024 * 1024
MAX_EVENT_PAYLOAD_BYTES = 256 * 1024
MAX_EVENT_PAGE_BYTES = 1024 * 1024
MAX_EVENT_PAGE_COUNT = 512
MAX_EVENT_LOSS_TASKS = 4000
MAX_EVENT_SUMMARY_RANGES = 128
EVENT_SUMMARY_WRITE_INTERVAL_SEC = 1.0
_EVENT_IDENTITY = ("seq", "ts", "type", "task_id")
_EVENT_TRUNCATION = "event_payload_truncated"
EVENT_TRUNCATION_MARKER = _EVENT_TRUNCATION
EVENT_SUMMARY_FILENAME = "event_summary.json"
EVENT_SUMMARY_SCHEMA = "harness-event-summary-v1"


def _compact_event_bytes(event):
    return json.dumps(event, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def _bounded_event_projection(event):
    """Copy only a bounded JSON-shaped projection, never retain caller objects.

    The shared character/node/depth budgets keep even pathological nested
    values or huge strings from creating an unbounded serialization temporary.
    Exact compact JSON size is checked separately; escape expansion is not
    assumed to be one byte per character. No arbitrary repr or default=str.
    """
    budget = [MAX_EVENT_PAYLOAD_BYTES, 4096]
    clipped = False

    def project(value, depth=0):
        nonlocal clipped
        budget[1] -= 1
        if budget[1] < 0 or depth > 24:
            clipped = True
            return None
        if value is None or type(value) is bool:
            return value
        if type(value) is int:
            if value.bit_length() <= 1024:
                return value
            clipped = True
            return None
        if type(value) is float:
            if math.isfinite(value):
                return value
            clipped = True
            return None
        if type(value) is str:
            take = min(len(value), max(0, budget[0]))
            budget[0] -= take
            clipped |= take != len(value)
            return value[:take]
        if type(value) is dict:
            result = {}
            for key, item in value.items():
                budget[1] -= 1
                if budget[0] <= 0 or budget[1] <= 0:
                    clipped = True
                    break
                if type(key) is not str or len(key) > 256 or len(key) > budget[0]:
                    clipped = True
                    continue
                budget[0] -= len(key)
                result[key] = project(item, depth + 1)
            return result
        if type(value) in (list, tuple):
            result = []
            for item in value:
                if budget[0] <= 0 or budget[1] <= 0:
                    clipped = True
                    break
                result.append(project(item, depth + 1))
            return result
        clipped = True
        return None

    return project(event), clipped


def cap_event_payload(event):
    """Return bounded immutable serialized event and its task-filter key.

    Valid bus identity is kept ahead of payload fields. Invalid/pathological
    identity is explicitly marked rather than retaining unbounded task keys.
    The marker means telemetry was truncated, never that execution failed.
    """
    seq = event.get("seq")
    if type(seq) is not int or seq <= 0 or seq.bit_length() > 64:
        return None
    identity = {"seq": seq}
    identity_clipped = False
    for key in _EVENT_IDENTITY[1:]:
        if key not in event:
            continue
        value = event[key]
        if type(value) is str and len(value) <= 256:
            identity[key] = value
        elif key == "ts" and type(value) in (int, float) and (
                (type(value) is int and value.bit_length() <= 64) or
                (type(value) is float and math.isfinite(value))):
            identity[key] = value
        elif value is None:
            identity[key] = None
        else:
            identity[key] = None
            identity_clipped = True
    task_id = identity.get("task_id")
    # Identity fields are always first so payload clipping cannot hide them.
    projected, clipped = _bounded_event_projection(event)
    projected.update(identity)
    if identity_clipped:
        projected["event_identity_truncated"] = True
    if clipped or identity_clipped:
        projected[_EVENT_TRUNCATION] = True
    encoded = _compact_event_bytes(projected)
    if len(encoded) > MAX_EVENT_PAYLOAD_BYTES:
        # Preserve identity plus a small bounded preview of useful scalar
        # payload fields. A large escaped string or nested object never gets
        # to keep an entire source tree in the ring. Explicit truncation is
        # the contract; an exact original byte count is intentionally not
        # computed from unbounded input.
        preview = dict(identity)
        preview[_EVENT_TRUNCATION] = True
        if identity_clipped:
            preview["event_identity_truncated"] = True
        fields = []
        for key in ("request_id", "status", "model", "reason", "message", "content", "detail", "target"):
            value = projected.get(key)
            if isinstance(value, str):
                preview[key] = value[:2048]
                fields.append(key)
            elif type(value) in (bool, int, float) and value is not None:
                preview[key] = value
                fields.append(key)
        preview["event_payload_preview_fields"] = fields
        encoded = _compact_event_bytes(preview)
        if len(encoded) > MAX_EVENT_PAYLOAD_BYTES:
            encoded = _compact_event_bytes({**identity, _EVENT_TRUNCATION: True})
    return seq, task_id, encoded


ACTIVE_RUNS_FILENAME = "active_runs.json"
UI_RUN_RECORD_MAX_BYTES = 256_000


def _default_backend_probe():
    """The doctor's MCP stdio check validates *local* MCP startup only.

    It does not contact the configured backend transport (e.g. the desktop's
    remote ``harness-oc`` SSH tunnel), so a passing local check cannot confirm
    that the connected backend is reachable. Report the backend as ``unknown``
    in that case rather than ``ok``; a genuinely failed local check still reads
    as unreachable (#33, #34).
    """
    from .doctor import check_mcp_stdio

    def _probe():
        try:
            settings = load_settings()
        except Exception:
            settings = None
        auth_token = getattr(settings, "mcp_auth_token", None) if settings else None
        check = check_mcp_stdio(auth_token)
        if str((check or {}).get("status") or "").upper() == "OK":
            check = dict(check)
            check["status"] = "UNKNOWN"
            check["detail"] = (
                "local MCP startup passed; the configured backend transport "
                "was not contacted"
            )
        return check

    return _probe

# Rankings reports (advisory, read-only mirror): the `harness rankings`
# output layout -- rankings/rankings-YYYY-MM-DD.json -- the same files the
# weekly workflow uploads as its artifact. The UI renders the latest
# report; it never generates one (refresh stays CLI-only, so nothing
# auto-mutates).
RANKINGS_REPORT_DIR = "rankings"
RANKINGS_REPORT_RE = re.compile(r"^rankings-\d{4}-\d{2}-\d{2}.*\.json$")
RUN_ID_RE = re.compile(r"^/api/runs/([A-Za-z0-9_-]{1,64})$")
#: #653: a credential can arrive under any of the usual parameter names, so the
#: log scrubber covers the family rather than ``token=`` alone. The name is kept
#: (it tells an operator which credential was in the URL) and only the value is
#: replaced, before the line reaches either sink. Word boundaries keep
#: ``monkey=``/``keys=`` out; the value stops at ``&``, whitespace or a quote.
_CREDENTIAL_PARAM_NAMES = (
    r"access[_-]?token|refresh[_-]?token|api[_-]?key|apikey|client[_-]?secret|"
    r"password|passwd|secret|token|key|auth|session[_-]?id"
)
_CREDENTIAL_IN_LOG_RE = re.compile(
    r"(?P<name>\b(?:" + _CREDENTIAL_PARAM_NAMES + r")=)[^&\s\"]+",
    re.IGNORECASE,
)
RUN_SUB_RE = re.compile(r"^/api/runs/([A-Za-z0-9_-]{1,64})/(result|events|cancel)$")
# DF-UI-2: mission id grammar mirrors mission_record._MISSION_ID_RE (the one
# owner for what a valid pack directory name is); an id this fails to match
# cannot exist as a pack, so load_mission_pack raises a clean 400/404 either
# way -- this regex only needs to isolate the path segment.
MISSION_ID_PATH_RE = re.compile(r"^/api/missions/([^/]+)$")


def _rankings_reports():
    """Available rankings reports, newest filename first. The test seam:
    patch this to serve fixture reports without touching the filesystem."""
    try:
        names = os.listdir(RANKINGS_REPORT_DIR)
    except OSError:
        return []
    return [os.path.join(RANKINGS_REPORT_DIR, n)
            for n in sorted((n for n in names if RANKINGS_REPORT_RE.match(n)),
                            reverse=True)]

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    # SITE-8 panes (additive; legacy chat UI remains the default view)
    "/panes.js": ("panes.js", "application/javascript; charset=utf-8"),
    "/panes.css": ("panes.css", "text/css; charset=utf-8"),
}


def _finite_float(value, name, low, high):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise HarnessError(f"{name} must be a number") from None
    if not (low <= v <= high):
        raise HarnessError(f"{name} must be between {low} and {high}")
    return v


def _opt_str(args, key, required=False):
    v = args.get(key)
    if v is None or v == "":
        if required:
            raise HarnessError(f"'{key}' is required")
        return None
    if not isinstance(v, str):
        raise HarnessError(f"'{key}' must be a string")
    return v


def _opt_int(args, key, low, high, default=None):
    v = args.get(key, default)
    if v is None:
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise HarnessError(f"'{key}' must be an integer") from None
    if not (low <= v <= high):
        raise HarnessError(f"'{key}' must be between {low} and {high}")
    return v


def _opt_bool(args, key):
    v = args.get(key)
    return bool(v) if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes") if v else False


def _dispatch_workspace(args, *, required):
    raw = _opt_str(args, "root_dir")
    if raw is None and required:
        raise HarnessError("Select an absolute workspace folder before this file operation")
    if raw is None:
        return None
    try:
        root = require_workspace(raw)
    except HarnessError as exc:
        raise HarnessError(f"Invalid root_dir workspace: {exc}") from None
    args["root_dir"] = str(root)
    return root


def _dispatch_file(root, raw, label, *, required=True, allow_create=False):
    # #456 greenfield creation: with allow_create the target may not exist
    # yet (the engine's create path makes it), but it must still resolve
    # inside the workspace with no symlink components, must not be an
    # existing symlink or directory, and must not already be a file
    # (creating over it is an edit, not a create).
    if raw is None or not str(raw).strip():
        if required:
            raise HarnessError(f"{label} is required")
        return None
    if root is None:
        raise HarnessError(f"Select a workspace folder before using {label}")
    path = resolve_workspace_path(root, raw, must_exist=not allow_create)
    if allow_create and path.is_symlink():
        raise HarnessError(f"{label} must not be a symlink: {raw}")
    if allow_create and path.is_dir():
        raise HarnessError(f"{label} must not be a directory: {raw}")
    if allow_create and path.is_file():
        raise HarnessError(f"{label} already exists (create is for new files): {raw}")
    if not allow_create and not path.is_file():
        raise HarnessError(f"{label} must be a file: {raw}")
    return str(path)


def _dispatch_file_list(root, raw, label):
    if raw is None:
        return None
    values = [raw] if isinstance(raw, str) else raw
    if not isinstance(values, list) or not values or any(
            not isinstance(value, str) for value in values):
        raise HarnessError(f"{label} must be a file path or a non-empty list of paths")
    return [_dispatch_file(root, value, label) for value in values]


def validate_dispatch(kind, args):
    """CLI-boundary validation for UI dispatch. Same discipline as the CLI
    parsers: untrusted input is range-checked before anything runs."""
    if kind not in ("apply", "verify", "continue", "bench", "chat", "dogfood",
                    "plan", "driver_task", "script"):
        raise HarnessError(f"unknown dispatch kind '{kind}'")
    args = dict(args or {})
    if kind == "driver_task":
        _opt_str(args, "goal", required=True)
        _opt_str(args, "target")
        _opt_str(args, "schema")
        verify = _opt_str(args, "verify")
        if verify:
            _dispatch_workspace(args, required=True)
        _opt_int(args, "max_steps", 1, 20, 5)
        args["auto_approve"] = _opt_bool(args, "auto_approve") if "auto_approve" in args else False
        args["require_stable"] = _opt_bool(args, "require_stable") if "require_stable" in args else True
        if args.get("max_cost") is not None:
            args["max_cost"] = _finite_float(args["max_cost"], "max_cost", 0.0, HARD_MAX_COST)
    elif kind == "plan":
        _opt_str(args, "goal", required=True)
        args["execute"] = _opt_bool(args, "execute")
        root = _dispatch_workspace(args, required=True)
        candidates = args.get("files", args.get("file"))
        if candidates is not None:
            args["files"] = _dispatch_file_list(root, candidates, "plan candidate")
        _opt_str(args, "frontier_model")
        _opt_int(args, "max_workers", 1, 16, 4)
        if args.get("task_max_cost") is not None:
            args["task_max_cost"] = _finite_float(args["task_max_cost"], "task_max_cost", 0.0, HARD_TASK_MAX_COST)
        if args.get("max_cost") is not None:
            args["max_cost"] = _finite_float(args["max_cost"], "max_cost", 0.0, HARD_MAX_COST)
    elif kind == "script":
        # Structural checks only. Consent and the sha re-check belong to the
        # run so a refusal can leave the same terminal script_end frame a
        # successful run does instead of disappearing into a 400.
        _dispatch_workspace(args, required=True)
        source = args.get("source")
        if not isinstance(source, str) or not source.strip():
            raise HarnessError("script requires 'source' (the Python text to run)")
        if len(source) > _script.MAX_SOURCE_CHARS:
            raise HarnessError(
                f"script source is larger than {_script.MAX_SOURCE_CHARS} characters")
        args["source"] = source
        args["goal"] = str(args.get("goal") or "").strip()[:2000]
        sha = str(args.get("consent_sha") or "").strip().lower()
        if sha and not re.match(r"^[0-9a-f]{64}$", sha):
            raise HarnessError("consent_sha must be a sha256 digest")
        args["consent_sha"] = sha or None
        args["allow_exec"] = args.get("allow_exec") is True
        origin = (_opt_str(args, "origin") or "user").strip().lower()
        if origin not in ("user", "model"):
            raise HarnessError("script origin must be 'user' or 'model'")
        args["origin"] = origin
        args["timeout_s"] = _opt_int(args, "timeout_s", 1, _script.MAX_TIMEOUT_S)
        args["score"] = _opt_bool(args, "score") if "score" in args else True
        args["session_id"] = _opt_str(args, "session_id")
    elif kind == "chat":
        _opt_str(args, "prompt", required=True)
        args["auto_apply"] = _opt_bool(args, "auto_apply") if "auto_apply" in args else False
        args["verify_only"] = _opt_bool(args, "verify_only") if "verify_only" in args else False
        _opt_str(args, "session_id")
        # #544: the workspace is optional at intake. Task start no longer
        # hard-errors when no scoped file operation is planned; the run stops
        # at the first operation that needs a root, with the same message.
        # Provisioning and a file-scoped auto-apply ARE such operations, so
        # they keep the gate here rather than pretending to plan.
        root = _dispatch_workspace(args, required=False)
        intent = classify_prompt_intent(args["prompt"])
        scoped_edit = (intent == "edit" and args["auto_apply"]
                       and bool(re.search(
                           r"\b[\w./-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|rb|"
                           r"md|json|yaml|yml|toml|txt|csv|html|css)\b",
                           args["prompt"])))
        if root is None and (intent == "provision" or scoped_edit):
            raise HarnessError(
                "Select a workspace folder before requesting file or provisioning work")
        _opt_bool(args, "web")
        _opt_bool(args, "allow_paid")
        _opt_bool(args, "allow_escalation")
    elif kind == "dogfood":
        root = _dispatch_workspace(args, required=True)
        f = _opt_str(args, "file", required=True)
        args["file"] = _dispatch_file(root, f, "--file target")
        _opt_str(args, "instruction", required=True)
        _opt_str(args, "verify")
        cf = _opt_str(args, "claims_file")
        if cf:
            args["claims_file"] = _dispatch_file(root, cf, "claims_file")
        sf = _opt_str(args, "source_file")
        if sf:
            args["source_file"] = _dispatch_file(root, sf, "source_file")
        df = _opt_str(args, "definitions_file")
        if df:
            args["definitions_file"] = _dispatch_file(root, df, "definitions_file")
        _opt_str(args, "claim_context")
        _opt_int(args, "max_rounds", 1, 8, 3)
        if args.get("max_cost") is not None:
            args["max_cost"] = _finite_float(args["max_cost"], "max_cost",
                                             0.0, HARD_MAX_COST)
    elif kind == "apply":
        root = _dispatch_workspace(args, required=True)
        f = _opt_str(args, "file", required=True)
        args["create"] = _opt_bool(args, "create")
        args["file"] = _dispatch_file(root, f, "--file target",
                                      allow_create=args["create"])
        _opt_str(args, "instruction", required=True)
        _opt_str(args, "verify")
        _opt_int(args, "max_rounds", 1, 8, 3)
        if args.get("backend") and args["backend"] not in ("harness", "morph", "diff"):
            raise HarnessError("'backend' must be harness|morph|diff")
        if args.get("task_max_cost") is not None:
            args["task_max_cost"] = _finite_float(args["task_max_cost"],
                                                  "task_max_cost", 0.0,
                                                  HARD_TASK_MAX_COST)
        args["verify_only"] = _opt_bool(args, "verify_only")
        args["require_consent"] = _opt_bool(args, "require_consent")
    elif kind == "verify":
        has_prompt = bool(_opt_str(args, "prompt"))
        root = _dispatch_workspace(args, required=False)
        pf = _opt_str(args, "prompt_file")
        cf = _opt_str(args, "claims_file")
        if not has_prompt and not pf and not cf:
            raise HarnessError("verify requires 'prompt', 'prompt_file', "
                               "or 'claims_file'")
        if pf:
            args["prompt_file"] = _dispatch_file(root, pf, "prompt_file")
        if cf:
            sf = _opt_str(args, "source_file", required=True)
            args["claims_file"] = _dispatch_file(root, cf, "claims_file")
            args["source_file"] = _dispatch_file(root, sf, "source_file")
            df = _opt_str(args, "definitions_file")
            if df:
                args["definitions_file"] = _dispatch_file(root, df, "definitions_file")
        _opt_str(args, "claim_context")
        _opt_str(args, "judge")
        _opt_str(args, "panel")
        if args.get("max_cost") is not None:
            args["max_cost"] = _finite_float(args["max_cost"], "max_cost",
                                             0.0, HARD_MAX_COST)
    elif kind == "continue":
        root = _dispatch_workspace(args, required=True)
        s = _opt_str(args, "state", required=True)
        args["state"] = _dispatch_file(root, s, "state file")
        _opt_str(args, "instruction")
        _opt_str(args, "verify")
        _opt_int(args, "max_rounds", 1, 8, None)
    else:  # bench
        root = _dispatch_workspace(args, required=True)
        m = _opt_str(args, "manifest", required=True)
        args["manifest"] = _dispatch_file(root, m, "manifest")
        _opt_int(args, "max_rounds", 1, 8, None)
    return args


# ---- runners: the same engine calls the CLI makes, nothing else ----------

def _split_list(value):
    """Same comma-list parse the CLI uses; duplicated here (one line) so the
    UI server does not import the CLI interface."""
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def run_apply_task(task_id, args, cancel_check):
    settings = load_settings()
    root = require_workspace(args.get("root_dir"))
    engine = apply_session(settings, allowed_roots=[str(root)])
    result = engine.apply_batch(
        [args["file"]], task_id=task_id, cancel_check=cancel_check,
        options=BatchOptions(
            instruction=args["instruction"],
            edit_snippet=args.get("edit_snippet"),
            verify_cmd=args.get("verify"),
            max_rounds=args.get("max_rounds") or 3,
            require_consent=args.get("require_consent"),
            model=args.get("model"),
            task_max_cost=args.get("task_max_cost"),
            backend=args.get("backend") or "harness",
            verify_only=bool(args.get("verify_only")),
            create=bool(args.get("create"))))
    if isinstance(result, dict):
        result["meta"] = run_meta(settings, engine.governor)
    return result


def run_verify_task(task_id, args, cancel_check):
    """The verify lane via the canonical service layer (harness.service):
    one assembly for the prompt lane and the structured-claims lane across
    CLI and UI -- lint runs pre-network, an ungrounded claim set finishes
    the run as ``rejected``, and a cooperative cancel returns the honest
    spend envelope."""
    from .service import prepare_verify, run_verify
    settings = load_settings()
    try:
        prepared = prepare_verify(
            prompt=args.get("prompt"),
            prompt_file=args.get("prompt_file"),
            claims_file=args.get("claims_file"),
            source_file=args.get("source_file"),
            definitions_file=args.get("definitions_file"),
            claim_context=args.get("claim_context"))
    except ValueError as e:
        raise HarnessError(str(e)) from None
    prompt = prepared["prompt"]
    claims_lint = prepared["claims_lint"]
    if claims_lint is not None and not claims_lint["ok"]:
        return {"status": "rejected", "lint": claims_lint, "verdict": None,
                "actual_cost": 0.0}
    return run_verify(settings, prompt=prompt, task_id=task_id,
                      cancel_check=cancel_check,
                      max_cost=args.get("max_cost"),
                      judge=args.get("judge"),
                      reasoning_effort=args.get("reasoning_effort"),
                      claim_texts=prepared["claim_texts"])


def run_continue_task(task_id, args, cancel_check):
    from .apply import validate_continuation
    settings = load_settings()
    root = require_workspace(args.get("root_dir"))
    with open(args["state"], encoding="utf-8") as f:
        continuation = validate_continuation(json.load(f))
    continuation = dict(continuation)
    continuation["file_path"] = str(resolve_workspace_path(
        root, continuation.get("file_path"), must_exist=True))
    engine = apply_session(settings, allowed_roots=[str(root)])
    return engine.apply_batch(
        [None], task_id=task_id, cancel_check=cancel_check,
        options=BatchOptions(
            instruction=args.get("instruction"),
            verify_cmd=args.get("verify"),
            max_rounds=args.get("max_rounds") or 3,
            continuation=continuation))


def run_bench_task(task_id, args, cancel_check):
    """Bench runner. Note: run_bench has no cancel seam yet (bench tasks are
    short); the cancel flag is accepted for runner-signature parity and
    simply unused here -- cancel takes effect between tasks at worst."""
    from .bench import load_manifest, run_bench
    settings = load_settings()
    root = require_workspace(args.get("root_dir"))
    engine = apply_session(settings, allowed_roots=[str(root)])
    tasks = load_manifest(args["manifest"])
    if args.get("max_rounds"):
        for t in tasks:
            t.setdefault("max_rounds", args["max_rounds"])
    return run_bench(engine, tasks)


# Web access for chat is opt-in per run ("web": true) and host-restricted.
# The allowlist lives in harness/web.py (ONE owner); the boundary consumes it.






def run_chat_task(task_id, args, cancel_check):
    # Keep ordinary chat in the conversation lane, but let the existing
    # classifier hand explicit mutation requests to the governed edit lane.
    settings = load_settings()
    if args.get("allow_paid") is not None:
        settings.allow_escalation = bool(args["allow_paid"])
    elif args.get("allow_escalation") is not None:
        settings.allow_escalation = bool(args["allow_escalation"])
    prompt = args["prompt"]
    root_dir = Path(args["root_dir"]) if args.get("root_dir") else None
    script_policy = _script.resolve_script_policy(settings)
    # A /script message is a consent request, not a model turn: the card it
    # returns is the only way the source can run, and the run still has to
    # present the sha the card showed.
    try:
        proposal = _script.propose_script(
            prompt, root=root_dir, policy=script_policy, task_id=task_id)
    except _script.ScriptRefused as exc:
        result = _script_refusal_result(
            exc, {"goal": "", "root_dir": str(root_dir) if root_dir else None})
        result["prompt"] = prompt
        if args.get("session_id"):
            _save_chat_turn(args["session_id"], result)
        return result
    if proposal is not None:
        info = proposal["script"]
        _events.emit("script_proposed", task_id=task_id,
                     sha256=info["sha256"], chars=info["chars"],
                     goal=info["goal"], enabled=info["enabled"],
                     origin=info.get("origin") or "user")
        turn = {
            "status": proposal["status"], "intent": "script",
            "kind": "script", "script_state": "proposed",
            "prompt": prompt, "response": proposal["response"],
            "model": "script-runner", "cost": 0.0,
            "script": {k: info[k] for k in
                       ("goal", "sha256", "chars", "root", "timeout_s",
                        "origin")},
        }
        if args.get("session_id"):
            _save_chat_turn(args["session_id"], turn)
        return proposal
    from ._http import HttpTransport
    # Each question owns its own warm worker pool and reaps it before return.
    # Reusing a process-wide pool would leave a finished or cancelled
    # question with a live worker child that it started.
    agent = AutonomousAgent(settings=settings, root_dir=root_dir,
                            transport=HttpTransport())
    # A model reply may propose a script only when the operator has enabled
    # scripting and selected a workspace: the proposal card needs both, and
    # other callers (MCP, non-GUI) keep the default of no proposals.
    agent.script_proposals = bool(script_policy.enabled and root_dir is not None)
    # Bind cancellation at the network boundary as well as the orchestration
    # checkpoints, so Stop can interrupt an in-flight provider request.
    if isinstance(agent.transport, HttpTransport):
        agent.transport = agent.transport.with_cancel(cancel_check)
    try:
        return agent.run_prompt(
            prompt=prompt,
            auto_apply=args.get("auto_apply", False),
            verify_only=args.get("verify_only", False),
            web=bool(args.get("web", False)),
            session_id=args.get("session_id"),
            cancel_check=cancel_check,
            force_conversation=classify_prompt_intent(prompt) != "edit",
            max_tokens=args.get("max_tokens"),
            reasoning_effort=args.get("reasoning_effort"),
        )
    finally:
        close = getattr(agent.transport, "close", None)
        if callable(close):
            close()


def _script_refusal_text(receipt):
    """The human-readable body a refusal owes the transcript."""
    reason = receipt.get("reason") or "refused"
    lines = [f"Script refused ({reason}): {receipt.get('error') or reason}"]
    if receipt.get("goal"):
        lines.append(f"goal: {receipt['goal']}")
    if receipt.get("script_sha256"):
        lines.append(f"sha256 `{receipt['script_sha256']}` · not run")
    else:
        lines.append("Nothing ran.")
    return "\n".join(lines)


def _script_refusal_result(exc, args):
    """The terminal turn a refused script owes its transcript.

    Same envelope as a completed run with ``status=refused`` and the receipt
    attached, so the transcript renders one card shape and the run finishes
    cleanly instead of dying as an unhandled error.
    """
    receipt = getattr(exc, "receipt", None) or _script.refusal_receipt(
        getattr(exc, "reason", "refused"), str(exc),
        source=str(args.get("source") or ""), goal=args.get("goal") or "",
        root=args.get("root_dir"), timeout_s=args.get("timeout_s"))
    result = {
        "status": "refused",
        "intent": "script",
        "kind": "script",
        "script_state": "refused",
        # The approval is its own action, as with a completed run: the user
        # message already exists, so history must not invent a second one.
        "prompt": "",
        "goal": args.get("goal") or "",
        "response": _script_refusal_text(receipt),
        "model": "script-runner",
        "cost": 0.0,
        "script": receipt,
        "script_evidence": [_script.script_evidence(receipt)],
    }
    return result


def _script_receipt_text(receipt):
    """The human-readable body a receipt owes the transcript."""
    lines = [
        f"Script {receipt['status']} (exit {receipt['exit_code']}) in "
        f"{receipt['duration_s']}s.",
    ]
    if receipt.get("goal"):
        lines.append(f"goal: {receipt['goal']}")
    lines.append(
        f"sha256 `{receipt['script_sha256']}` · `{receipt['script_path']}`")
    alignment = receipt.get("alignment") or {}
    if alignment.get("available"):
        sufficient = alignment.get("sufficient")
        pct = (f" ({round(float(sufficient) * 100)}%)"
               if isinstance(sufficient, (int, float)) else "")
        lines.append(f"Jev alignment: {alignment.get('verdict')}{pct}.")
    for label, key in (("stdout", "stdout"), ("stderr", "stderr")):
        body = str(receipt.get(key) or "")
        if body.strip():
            lines.append(f"\n{label}:\n```\n{body.rstrip()}\n```")
    if receipt.get("truncated"):
        lines.append("\nOutput was truncated at the configured cap.")
    return "\n".join(lines)


def _answer_from_script_output(settings, root, receipt, goal, cancel_check,
                               task_id):
    """One follow-up answer with the script's output as untrusted evidence."""
    agent = AutonomousAgent(settings=settings, root_dir=root)
    evidence = _script.untrusted_output_envelope(receipt)
    request = (str(goal or "").strip()
               or "Answer the original request from the approved script output.")
    return agent.answer_from_script_output(
        request, evidence, session_id=f"script-followup-{task_id}",
        cancel_check=cancel_check)


def run_script_task(task_id, args, cancel_check):
    """Execute one approved script through the one governed runner.

    Consent and the sha re-check live in ``run_script``; this lane only
    supplies the settings-derived policy, the judge and the receipt envelope.
    """
    from .jev_policy import policy_for

    settings = load_settings()
    root = require_workspace(args.get("root_dir"))
    policy = _script.resolve_script_policy(settings)
    # The chat lane's consent is the card's sha: a run that cannot present one
    # has no approved bytes to execute. This is a refusal like any other, so it
    # leaves the terminal frame before the runner is called.
    if not args.get("consent_sha"):
        exc = _script.ScriptRefused(
            "sha_missing",
            "the approved script's sha256 (consent_sha) is required to run")
        _script.record_refusal(
            exc, task_id=task_id, source=str(args.get("source") or ""),
            goal=args.get("goal") or "", root=root, policy=policy,
            timeout_s=args.get("timeout_s"))
        result = _script_refusal_result(exc, args)
        if args.get("session_id"):
            _save_chat_turn(args["session_id"], result)
        return result
    jev = None
    if args.get("score", True):
        _api_key, governor = governor_for(settings)
        jev = policy_for(settings, governor=governor,
                         ledger=ledger_for(settings, caller="agent"))
    try:
        receipt = _script.run_script(
            args["source"], root=root, goal=args.get("goal") or "",
            allow_exec=bool(args.get("allow_exec")),
            consent_sha=args.get("consent_sha"),
            timeout_s=args.get("timeout_s"), policy=policy,
            cancel_check=cancel_check, jev_policy=jev, task_id=task_id)
    except _script.ScriptRefused as exc:
        result = _script_refusal_result(exc, args)
        if args.get("session_id"):
            _save_chat_turn(args["session_id"], result)
        return result
    result = {
        "status": receipt["status"],
        "intent": "script",
        "kind": "script",
        # The approval is its own action: the user message for it already
        # exists in the transcript, so reloading must not invent a second one.
        "prompt": "",
        "goal": args.get("goal") or "",
        "response": _script_receipt_text(receipt),
        "model": "script-runner",
        "cost": 0.0,
        "proposal_origin": args.get("origin") or "user",
        "script": receipt,
        "script_evidence": [_script.script_evidence(receipt)],
    }
    # A script the assistant proposed exists so the assistant can answer from
    # it. The human /script path stays exactly as it was: the receipt is the
    # end of that turn. The follow-up runs after the receipt exists, so a
    # provider failure can never lose the run evidence.
    if (result["proposal_origin"] == "model"
            and receipt["status"] in ("ok", "failed", "timeout")):
        try:
            answered = _answer_from_script_output(
                settings, root, receipt, args.get("goal"), cancel_check,
                task_id)
        except Exception as exc:  # noqa: BLE001 - keep the receipt
            result["response"] += (
                f"\n\n[The model could not answer from the script output: "
                f"{exc}]")
        else:
            answer = str(answered.get("response") or "").strip()
            if answer:
                result["answer"] = answer
                result["response"] = result["response"] + "\n\n" + answer
                result["model"] = answered.get("model") or "script-runner"
                result["cost"] = round(
                    float(answered.get("cost") or 0.0), 6)
            else:
                result["response"] += (
                    "\n\n[The model returned no answer from the script "
                    "output.]")
    if args.get("session_id"):
        _save_chat_turn(args["session_id"],
                        {**result, "script_state": "ran"})
    return result


def run_dogfood_task(task_id, args, cancel_check):
    from .service import run_dogfood
    settings = load_settings()
    root = require_workspace(args.get("root_dir"))
    return run_dogfood(
        settings,
        file=args["file"],
        instruction=args["instruction"],
        verify_cmd=args.get("verify"),
        claims_file=args.get("claims_file"),
        source_file=args.get("source_file"),
        definitions_file=args.get("definitions_file"),
        claim_context=args.get("claim_context"),
        task_id=task_id,
        max_cost=args.get("max_cost"),
        max_rounds=args.get("max_rounds") or 3,
        cancel_check=cancel_check,
        apply_session_fn=lambda current_settings, max_cost_override=None: apply_session(
            current_settings, max_cost_override, allowed_roots=[str(root)]))


def run_plan_task(task_id, args, cancel_check):
    """Run an asynchronous plan or plan+execute task (GAP-plan-http)."""
    from ._http import HttpTransport
    from .config import resolve_hourglass
    from .dag import TaskDAG
    from .executor import DEFAULT_PLAN_WORKERS, PlanExecutor
    from .jev_policy import policy_for
    from .waist import compose_arguments, compose_plan

    settings = load_settings()
    goal = args["goal"]
    root = require_workspace(args.get("root_dir"))
    execute = bool(args.get("execute", False))
    candidate_files = args.get("files") or args.get("file")
    if isinstance(candidate_files, str):
        candidate_files = [candidate_files]
    if candidate_files:
        candidate_files = [str(resolve_workspace_path(
            root, path, must_exist=True).relative_to(root))
            for path in candidate_files]
    frontier_model = args.get("frontier_model") or getattr(settings, "frontier_model", None)
    plan_ceiling = args.get("task_max_cost") or args.get("max_cost")

    engine = None
    if execute:
        engine = apply_session(settings, max_cost=plan_ceiling,
                               allowed_roots=[str(root)])
        gov, transport, api_key = engine.governor, engine.transport, engine.api_key
    else:
        api_key, gov = governor_for(settings, plan_ceiling)
        transport = HttpTransport()

    hourglass = resolve_hourglass(settings)
    confirm = args.get("confirm", hourglass.get("confirm", True))
    decompose_llm = args.get("decompose_llm", hourglass.get("decompose", True))
    plan_consensus = bool(args.get("plan_consensus", False))

    brief = args.get("brief")
    token_budget_input = args.get("token_budget_input")
    token_budget_output = args.get("token_budget_output")
    stages = args.get("stages")

    composition = compose_arguments(
        settings,
        goal=goal,
        files=candidate_files or [],
        root=str(root),
        stages=stages,
        brief=brief,
        max_input_tokens=token_budget_input,
        max_output_tokens=token_budget_output,
    )

    # The composer owns its ledger/award/allowance inputs; the HTTP face
    # passed a positional goal and a settings kwarg that the keyword-only
    # signature with ``opts_goal`` never accepted, so every HTTP plan failed
    # with a TypeError before planning. Mirror the CLI/MCP call shape.
    ledger = engine.ledger if engine is not None else ledger_for(settings)
    jev_policy = policy_for(settings, transport=transport, governor=gov,
                            ledger=ledger)

    plan_result = compose_plan(
        transport=transport,
        api_key=api_key,
        governor=gov,
        ledger=ledger,
        opts_goal=goal,
        candidate_files=candidate_files,
        frontier_model=frontier_model,
        use_free=settings.use_free,
        decompose_llm=decompose_llm,
        confirm=confirm,
        plan_consensus=plan_consensus,
        execute=execute,
        allow_escalation=bool(args.get("allow_escalation",
                                       settings.allow_escalation)),
        max_tokens=args.get("max_tokens"),
        jev_policy=jev_policy,
        root=str(root),
        cancel_check=cancel_check,
        **composition,
    )

    if not execute or plan_result.get("status") == "refused":
        return plan_result

    dag_dict = plan_result.get("dag")
    if not dag_dict or not dag_dict.get("nodes"):
        return plan_result

    dag_dict = dict(dag_dict)
    dag_dict["nodes"] = [dict(node) for node in dag_dict.get("nodes", [])]
    for node in dag_dict["nodes"]:
        node["target_files"] = [str(resolve_workspace_path(root, target))
                                 for target in node.get("target_files", [])]
    dag = TaskDAG.from_dict(dag_dict)
    # ONE execution assembly for every lane (executor.PlanExecutor), called the
    # way the CLI and MCP call it: ``(engine, node_routes)`` positionally and
    # ``execute(dag)``. The previous call passed ``dag``/``task_id``/
    # ``cancel_check`` keywords this constructor never accepted, so every HTTP
    # plan+execute failed with a TypeError before a node ran (#445).
    node_routes = {node.get("node_id"): node
                   for node in plan_result.get("nodes") or ()}
    run_gate = None
    for node in plan_result.get("nodes") or ():
        if isinstance(node, dict) and node.get("local_gate"):
            run_gate = node["local_gate"]
            break
    executor = PlanExecutor(
        engine,
        node_routes,
        max_workers=int(args.get("max_workers") or DEFAULT_PLAN_WORKERS),
        parallel=bool(args.get("parallel", hourglass.get("parallel", True))),
        isolate=bool(args.get("isolate", True)),
        require_diff_authorization=bool(
            args.get("require_diff_authorization", hourglass.get("require_diff_authorization", True))
        ),
        final_gate=args.get("final_gate"),
        run_gate=run_gate,
        keep_going=bool(args.get("keep_going", False)),
        repo=str(root),
    )
    exec_result = executor.execute(dag)
    return {"plan": plan_result, "execution": exec_result, "status": exec_result.get("status", "ok")}


#: What ``auto_approve`` sends. Read-only, declared, and not stamped by a person.
_AUTO_APPROVE_CONSENT = {"granted": True, "action": "observe", "params": {},
                         "by": "harness:auto_approve"}
_DRIVER_DAEMON = {}
#: Seconds. An int, because PerceptionAdapter types its probe timeout as one.
_DRIVER_PROBE_TIMEOUT = 2
_DRIVER_DAEMON_LOCK = threading.Lock()


def shutdown_driver_daemon():
    """Stop the in-process driver daemon, if this process started one.

    Idempotent. Closes the listening socket and joins the serve thread so
    nothing outlives the caller (a leaked socket is a ResourceWarning under
    the audit's hermetic run).
    """
    with _DRIVER_DAEMON_LOCK:
        daemon = dict(_DRIVER_DAEMON)
        _DRIVER_DAEMON.clear()
    if not daemon:
        return
    daemon["httpd"].shutdown()
    daemon["httpd"].server_close()
    daemon["thread"].join(timeout=5)


#: What a host boolean flag reads as "off". Anything else that is present
#: and non-empty is on -- the convention ``HARNESS_*`` flags already use.
_HOST_FLAG_OFF = ("", "0", "false", "no", "off")


def nl_control_enabled(environ=None):
    """Whether the host's ``HARNESS_NL_CONTROL`` flag is on. Default off.

    The roadmap names this flag; driver-core reads only its own ``DRIVER_*``
    namespace, so the mapping from the host flag onto the driver's launch
    switch lives here, in one place. It is a function rather than three
    inline lines inside the daemon bootstrap so the gate can be exercised
    by tests: a mapping nobody tests can invert and every other suite still
    passes.

    Write authority never enables launching on its own -- this only decides
    what the operator asked for, and the driver keeps its own second gate.
    """
    environ = os.environ if environ is None else environ
    value = environ.get("HARNESS_NL_CONTROL", "")
    return value.strip().lower() not in _HOST_FLAG_OFF


def ensure_driver_daemon(port=None):
    """Start (once) the in-process loopback driver and return its adapter.

    The ONE place the harness starts a driver. The bearer token is whatever
    the operator declared in ``DRIVER_TOKEN``; otherwise the driver service
    generates a random per-start token (``secrets.token_urlsafe(24)``). There
    is no fixed fallback token, and the token is held by the returned
    adapter, never put into ``os.environ`` or into an API response.
    ``port=None`` uses the configured driver port; ``0`` asks the OS.
    """
    from .perception_client import PerceptionAdapter
    import driver_core.config as _dc_config
    import driver_core.server as _dc_server
    with _DRIVER_DAEMON_LOCK:
        if not _DRIVER_DAEMON:
            settings = _dc_config.load_settings()
            # The roadmap's HARNESS_NL_CONTROL is a host flag; driver-core
            # reads only DRIVER_*, so the host maps it onto the driver's own
            # switch here. Write authority alone never enables launching.
            settings = settings.with_overrides(
                launch_app_enabled=(settings.launch_app_enabled
                                    or nl_control_enabled()))
            service = _dc_server.Service(_dc_server.driver_from_settings(settings))
            httpd, _ = _dc_server.serve(
                host=settings.host,
                port=settings.port if port is None else port,
                service=service, block=False)
            thread = threading.Thread(target=httpd.serve_forever,
                                      name="harness-driver", daemon=True)
            thread.start()
            host, bound = httpd.server_address[:2]
            _DRIVER_DAEMON.update(
                httpd=httpd, thread=thread, token=service.token,
                base_url=f"http://{host}:{bound}")
            atexit.register(shutdown_driver_daemon)
        return PerceptionAdapter(base_url=_DRIVER_DAEMON["base_url"],
                                 token=_DRIVER_DAEMON["token"])


def _driver_adapter(autostart=True):
    """An adapter for the driver: an already-reachable one, else our own."""
    from .perception_client import PerceptionAdapter
    adapter = PerceptionAdapter()
    if not autostart:
        return adapter
    if _DRIVER_DAEMON:
        return ensure_driver_daemon()
    try:
        # A short probe: a loopback driver answers at once, and a socket that
        # accepts but never answers must not stall the caller for the full
        # request timeout before we decide to start our own.
        PerceptionAdapter(timeout=_DRIVER_PROBE_TIMEOUT).health()
        return adapter
    except Exception:
        pass
    try:
        return ensure_driver_daemon()
    except Exception:
        return adapter


def run_driver_task(task_id, args, cancel_check, *, lifecycle=None,
                    lifecycle_state=None):
    """Executes a multi-step request driven iteratively by Jev and driver_core.

    Breaks the request into steps, iterates using the driver's perception,
    consensus, Jev decision, execution, and verification aspects, and returns
    a full breakdown of each iteration step.
    """
    from .perception_client import PerceptionUnavailable
    from . import events as _events

    goal = args.get("goal") or "execute driver request"
    target = args.get("target") or "cli"
    default_schema = args.get("schema") or "cli"
    max_steps = int(args.get("max_steps") or 5)
    verify_cmd = args.get("verify")
    verify_cwd = (str(require_workspace(args.get("root_dir")))
                  if verify_cmd else None)
    require_stable = bool(args.get("require_stable", True))
    auto_approve = bool(args.get("auto_approve", False))
    max_cost = args.get("max_cost")

    adapter = _driver_adapter()

    steps = []
    completed = False
    cancelled = False
    cost_capped = False
    reconciliation_needed = False
    current_target = target
    current_schema = default_schema
    total_cost = 0.0

    _events.emit("driver_task_start", task_id=task_id, goal=goal, max_steps=max_steps)

    for step_num in range(1, max_steps + 1):
        if cancel_check and cancel_check():
            cancelled = True
            break
        if max_cost is not None and total_cost >= float(max_cost):
            cost_capped = True
            break

        if lifecycle is not None:
            lifecycle.advance(lifecycle_state, "observe")
            request_id = str(args.get("request_id") or task_id)
            step_id = "drv-" + hashlib.sha256(
                f"{request_id}:{step_num}".encode("utf-8")).hexdigest()[:12]
        else:
            step_id = f"drv-{uuid.uuid4().hex[:8]}"
        _events.emit(
            "driver_step_start",
            task_id=task_id,
            step=step_num,
            step_id=step_id,
            target=current_target,
            schema=current_schema,
        )

        # ``auto_approve`` is opt-in and deliberately narrow: it grants
        # consent for the one declared READ-ONLY action (`observe`), labelled
        # as a harness auto-grant rather than as a person. It can never
        # authorise a mutating or irreversible action -- those need a
        # parameter-bound consent from a human on /api/driver/step.
        consent = None
        if auto_approve:
            consent = dict(_AUTO_APPROVE_CONSENT)

        effect_id = f"driver-step-{step_num}"
        effect_action, saved_env = ("run", None)
        if lifecycle is not None:
            effect_action, saved_env = lifecycle.begin_effect(
                lifecycle_state, effect_id, "perception-adapter.step",
                approval_state={"auto_approve": bool(auto_approve)})
            if effect_action == "blocked":
                reconciliation_needed = True
                break
        if effect_action == "completed":
            env = dict(saved_env or {})
        else:
            if lifecycle is not None:
                lifecycle.advance(lifecycle_state, "execute")
            try:
                env = adapter.step(
                    current_target,
                    schema=current_schema,
                    consent=consent,
                    require_stable=require_stable,
                    step_id=step_id,
                )
            except PerceptionUnavailable as e:
                env = {
                    "step_id": step_id,
                    "ok": False,
                    "stopped_at": "capture",
                    "reason": "no_capture",
                    "detail": str(e),
                    "cost_usd": 0.0,
                }
            if lifecycle is not None:
                lifecycle.complete_effect(lifecycle_state, effect_id, env)

        cost = float(env.get("cost_usd") or 0.0)
        total_cost += cost

        # Verification Aspect
        verify_result = None
        if verify_cmd:
            verify_effect = f"driver-verify-{step_num}"
            verify_action, saved_verify = ("run", None)
            if lifecycle is not None:
                lifecycle.advance(lifecycle_state, "verify")
                verify_action, saved_verify = lifecycle.begin_effect(
                    lifecycle_state, verify_effect, "driver.verify-command")
                if verify_action == "blocked":
                    reconciliation_needed = True
                    break
            if verify_action == "completed":
                verify_result = dict(saved_verify or {})
            else:
                from .gate_runner import run_gate
                try:
                    retcode, output = run_gate(verify_cmd, timeout=30,
                                               cwd=verify_cwd)
                    verify_result = {
                        "ok": retcode == 0,
                        "returncode": retcode,
                        "output": output[:2000],
                    }
                except Exception as ex:
                    verify_result = {"ok": False, "error": str(ex)}
                if lifecycle is not None:
                    lifecycle.complete_effect(lifecycle_state, verify_effect,
                                              verify_result)

        step_record = {
            "step_number": step_num,
            "step_id": step_id,
            "aspect": current_schema,
            "target": current_target,
            "envelope": env,
            "verification": verify_result,
            "cost_usd": cost,
        }
        steps.append(step_record)
        if lifecycle is not None:
            decision = env.get("decision")
            if isinstance(decision, dict):
                lifecycle.review(lifecycle_state, f"driver-review-{step_num}", {
                    "verdict": "pass" if decision.get("usable") else "fail",
                    "native": bool(decision.get("native")),
                    "supported": decision.get("confidence"),
                    "confidence": decision.get("confidence"),
                    "cost": decision.get("cost", 0.0),
                }, confidence_threshold=0.0, final=True)
            # A lifecycle recorded nothing without its state; assert rather
            # than let a None state raise a bare subscript error mid-run.
            assert lifecycle_state is not None
            lifecycle_state["execution"]["completed_steps"][str(step_num)] = step_record
            lifecycle.save(lifecycle_state)
        _events.emit(
            "driver_step_complete",
            task_id=task_id,
            step=step_num,
            ok=env.get("ok", False),
            reason=env.get("reason"),
        )

        if verify_cmd:
            # A verify command is the arbiter: an ok step whose verify failed
            # is not a finished task, so keep going until it passes.
            if verify_result and verify_result.get("ok"):
                completed = True
                break
        elif env.get("ok"):
            completed = True
            break

        # Progress pipeline across perception tiers if initial tier stopped
        if current_schema == "cli":
            current_schema = "mcp"
        elif current_schema == "mcp":
            current_schema = "dom"
        elif current_schema == "dom":
            current_schema = "screen"

    audit_status = None
    try:
        audit_status = adapter.verify()
    except Exception:
        pass

    ok_steps = sum(1 for st in steps if st["envelope"].get("ok"))
    verified = any((st["verification"] or {}).get("ok") for st in steps)
    verify_failed = bool(verify_cmd) and not verified
    if completed and verified and ok_steps == 0:
        # The verify command passing is real evidence about the world, but it
        # is not evidence the driver did anything: say so, and do not call it
        # a driver success.
        status = "verified_without_driver"
        summary = (f"Verify command passed, but the driver executed 0 steps "
                   f"({len(steps)} attempted); the result is not attributable "
                   f"to the driver.")
    elif completed and verified:
        status = "done"
        summary = (f"Driver goal met: the verify command passed after "
                   f"{len(steps)} step(s) ({ok_steps} driver step(s) ok).")
    elif completed:
        status = "done"
        summary = (f"Driver completed {len(steps)} step(s) with {ok_steps} ok; "
                   f"no verify command confirmed the result.")
    elif reconciliation_needed:
        status = "needs_reconciliation"
        summary = (f"Driver stopped before replaying an operation with unknown "
                   f"completion after {len(steps)} saved step(s). Reconcile the "
                   "recorded step before continuing.")
    elif cancelled:
        status = "cancelled"
        summary = (f"Driver cancelled after {len(steps)} step(s); "
                   f"{ok_steps} step(s) ok, nothing verified.")
    elif cost_capped:
        status = "cost_capped"
        summary = (f"Driver stopped at the ${float(max_cost or 0.0):.4f} cost cap after "
                   f"{len(steps)} step(s); {ok_steps} step(s) ok, nothing verified.")
    elif verify_failed:
        status = "verify_failed"
        summary = (f"The verify command failed on all {len(steps)} step(s) "
                   f"({ok_steps} driver step(s) ok); the goal is not met.")
    else:
        status = "max_steps_reached"
        summary = (f"Driver stopped after {len(steps)} step(s) without "
                   f"completing (max_steps={max_steps}); {ok_steps} step(s) ok, "
                   f"nothing verified.")
    return {
        "status": status,
        "task_id": task_id,
        "goal": goal,
        "total_steps": len(steps),
        "ok_steps": ok_steps,
        "steps": steps,
        "total_cost_usd": round(total_cost, 6),
        "audit": audit_status,
        "summary": summary,
    }


RUNNERS = {
    "apply": run_apply_task,
    "verify": run_verify_task,
    "continue": run_continue_task,
    "bench": run_bench_task,
    "chat": run_chat_task,
    "dogfood": run_dogfood_task,
    "plan": run_plan_task,
    "driver_task": run_driver_task,
    "script": run_script_task,
}


class UiState:
    """One server's shared state: run registry, event ring, auth."""

    CACHE_TTL = 15.0  # seconds: dashboard polls beat on /api/spend et al.
    ACTIVE_RUNS_HEARTBEAT_SECONDS = 10.0

    PAIR_CODE_TTL = 300
    PAIR_ATTEMPTS_PER_MINUTE = 10

    def __init__(self, auth_token=None, owner_token=None, history_dir=None):
        self.lock = threading.Lock()
        self.runs = {}
        self.history_dir = history_dir
        # #1199: UI runs are recorded durably only when a history directory is
        # supplied (serve/desktop pass the default; bare test servers do not).
        self._run_store = (Path(history_dir) / "ui_runs"
                           if history_dir is not None else None)
        # Store serialized bytes (not arbitrary retained Python object trees).
        self.events = deque()
        self._event_bytes = 0
        self._events_dropped = 0
        self._evicted_through = 0
        self._task_loss = OrderedDict()
        self._task_loss_unknown_through = 0
        #: Exact inclusive dropped sequence ranges, oldest first.
        self._dropped_ranges = deque()
        self._first_dropped_seq = None
        self._range_detail_expired_through = 0
        self._range_detail_expired_count = 0
        self._event_summary_generation = uuid.uuid4().hex
        self._event_summary_write_attempt = None
        self._event_summary_persisted_seq = None
        self._event_summary_dirty = False
        self._event_summary_write_error = False
        self._event_summary_path = (
            Path(history_dir) / EVENT_SUMMARY_FILENAME
            if history_dir is not None else None)
        self.last_seq = 0
        self.auth_token = auth_token or None
        self.owner_token = owner_token or None
        self._pair_code_digest = None
        self._pair_code_expires_at = 0.0
        self._pair_attempts = deque()
        self.started_at = time.time()
        self._event_sink_installed = False
        self._active_runs_continuous = False
        self._active_runs_closed = threading.Event()
        self._active_runs_worker_live = False
        self._api_cache = {}
        #: Request ids this process is executing right now, learned from the
        #: lifecycle events it emits. Their checkpoints live in the same
        #: history directory a restart scan reads, so they must be excluded
        #: from recovery or in-flight work reads as "no live owner" (#683
        #: finding 31).
        self._live_requests = set()

    def create_pairing_code(self):
        """Create one short-lived code; creating another invalidates it."""
        alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
        code = "".join(secrets.choice(alphabet) for _ in range(10))
        expires_at = time.time() + self.PAIR_CODE_TTL
        digest = hashlib.sha256(code.encode("ascii")).digest()
        with self.lock:
            self._pair_code_digest = digest
            self._pair_code_expires_at = expires_at
        return code, expires_at

    def redeem_pairing_code(self, code):
        """Consume the active pairing code once and return the owner token."""
        normalized = re.sub(r"[\s-]", "", code).upper()
        candidate = hashlib.sha256(normalized.encode("utf-8")).digest()
        now = time.time()
        with self.lock:
            while self._pair_attempts and now - self._pair_attempts[0] >= 60:
                self._pair_attempts.popleft()
            if len(self._pair_attempts) >= self.PAIR_ATTEMPTS_PER_MINUTE:
                return "rate_limited", None
            self._pair_attempts.append(now)
            expected = self._pair_code_digest
            expires_at = self._pair_code_expires_at
            if expected is None or now >= expires_at:
                self._pair_code_digest = None
                self._pair_code_expires_at = 0.0
                return "invalid", None
            if not hmac.compare_digest(candidate, expected):
                return "invalid", None
            self._pair_code_digest = None
            self._pair_code_expires_at = 0.0
            return "ok", self.owner_token or self.auth_token

    def cached(self, key, build, *, now=None):
        """Short-TTL cache for polled read endpoints. Each miss would call
        the live OpenRouter API (and emit a spend_check event), so a 5s
        dashboard poll without this floods both.

        ``now`` lets a caller (and a test) supply the moment instead of
        reaching for the global clock; production callers omit it.
        """
        now = time.time() if now is None else float(now)
        with self.lock:
            hit = self._api_cache.get(key)
            if hit and now - hit[0] < self.CACHE_TTL:
                return hit[1]
        value = build()  # computed outside the lock
        with self.lock:
            # Expired rows are removed on insert, and the snapshot keeps only
            # its current fingerprint: that key embeds a ledger fingerprint,
            # so every write between two Proof visits would otherwise retain
            # a full aggregated payload forever (#683 finding 16).
            expired = [stale for stale, (at, _value)
                       in self._api_cache.items()
                       if now - at >= self.CACHE_TTL]
            for stale in expired:
                del self._api_cache[stale]
            if isinstance(key, tuple) and key and key[0] == "site_snapshot":
                superseded = [stale for stale in self._api_cache
                              if isinstance(stale, tuple) and stale
                              and stale[0] == "site_snapshot" and stale != key]
                for stale in superseded:
                    del self._api_cache[stale]
            self._api_cache[key] = (now, value)
        return value

    # -- events ------------------------------------------------------------
    def install_event_sink(self):
        if not self._event_sink_installed:
            _events.add_sink(self._on_event)
            self._event_sink_installed = True

    def uninstall_event_sink(self):
        if self._event_sink_installed:
            _events.remove_sink(self._on_event)
            self._event_sink_installed = False
        with self.lock:
            self._persist_event_summary_locked(force=True)

    def _record_dropped_locked(self, seq):
        if self._first_dropped_seq is None:
            self._first_dropped_seq = seq
        if self._dropped_ranges:
            start, end = self._dropped_ranges[-1]
            if seq <= end:
                return
            if seq == end + 1:
                self._dropped_ranges[-1] = (start, seq)
                return
        if len(self._dropped_ranges) >= MAX_EVENT_SUMMARY_RANGES:
            start, end = self._dropped_ranges.popleft()
            self._range_detail_expired_through = max(
                self._range_detail_expired_through, end)
            self._range_detail_expired_count += end - start + 1
        self._dropped_ranges.append((seq, seq))

    def _summary_payload_locked(self):
        ranges_obj = [{"start": start, "end": end}
                      for start, end in self._dropped_ranges]
        oldest_seq = self.events[0][0] if self.events else 0
        newest_seq = self.events[-1][0] if self.events else 0
        summary = {
            "schema": EVENT_SUMMARY_SCHEMA,
            "generation": self._event_summary_generation,
            "as_of_unix": time.time(),
            "range_detail_expired_through": self._range_detail_expired_through,
            "range_detail_expired_count": self._range_detail_expired_count,
            "range_detail_complete": not self._range_detail_expired_through,
            "durable_summary_persisted_seq": self._event_summary_persisted_seq,
            "durable_summary_write_error": self._event_summary_write_error,
            "retained_events": len(self.events),
            "retained_bytes": self._event_bytes,
            "max_events": MAX_EVENT_BUFFER,
            "max_bytes": MAX_EVENT_BYTES,
            "max_event_payload_bytes": MAX_EVENT_PAYLOAD_BYTES,
            "max_page_bytes": MAX_EVENT_PAGE_BYTES,
            "max_page_count": MAX_EVENT_PAGE_COUNT,
            "oldest_seq": oldest_seq,
            "newest_seq": newest_seq,
            "last_seq": self.last_seq,
            "dropped_events": self._events_dropped,
            "dropped_total": self._events_dropped,
            "dropped_ranges": ranges_obj,
            "ranges": [[start, end] for start, end in self._dropped_ranges],
        }
        if self._dropped_ranges:
            summary["first_dropped_seq"] = self._first_dropped_seq
            summary["last_dropped_seq"] = self._dropped_ranges[-1][1]
        return summary

    def _persist_event_summary_locked(self, *, force=False):
        """A bounded checkpoint, not a promise that telemetry survives a crash."""
        path = self._event_summary_path
        if path is None or not self._event_summary_dirty:
            return
        now = time.monotonic()
        if (not force and self._event_summary_write_attempt is not None and
                now - self._event_summary_write_attempt <
                EVENT_SUMMARY_WRITE_INTERVAL_SEC):
            return
        self._event_summary_write_attempt = now
        temp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
            summary = self._summary_payload_locked()
            summary["durable_summary_persisted_seq"] = self.last_seq
            summary["durable_summary_write_error"] = False
            data = json.dumps(summary, sort_keys=True, separators=(",", ":")).encode("utf-8")
            temp.write_bytes(data)
            os.replace(temp, path)
            temp = None
            if path.read_bytes() != data:
                raise OSError("event summary readback changed")
            self._event_summary_persisted_seq = self.last_seq
            self._event_summary_write_error = False
            self._event_summary_dirty = False
        except OSError:
            self._event_summary_write_error = True
        finally:
            if temp is not None:
                try:
                    temp.unlink()
                except OSError:
                    pass

    def event_summary(self):
        with self.lock:
            self._persist_event_summary_locked(force=True)
            return self._summary_payload_locked()

    def dropped_ranges(self):
        with self.lock:
            return [{"start": start, "end": end}
                    for start, end in self._dropped_ranges]

    @property
    def _dropped_events(self):
        return self._events_dropped

    def _on_event(self, event):
        request_id = event.get("request_id")
        entry = cap_event_payload(event)
        with self.lock:
            if entry is not None:
                self.events.append(entry)
                self._event_bytes += len(entry[2])
                self.last_seq = max(self.last_seq, entry[0])
                while self.events and (len(self.events) > MAX_EVENT_BUFFER or
                                       self._event_bytes > MAX_EVENT_BYTES):
                    seq, task_id, payload = self.events.popleft()
                    self._event_bytes -= len(payload)
                    self._events_dropped += 1
                    self._evicted_through = max(self._evicted_through, seq)
                    self._record_dropped_locked(seq)
                    if task_id is not None:
                        last, count = self._task_loss.pop(task_id, (0, 0))
                        self._task_loss[task_id] = (max(last, seq), count + 1)
                        if len(self._task_loss) > MAX_EVENT_LOSS_TASKS:
                            _old_task, (last, _count) = self._task_loss.popitem(last=False)
                            self._task_loss_unknown_through = max(self._task_loss_unknown_through, last)
                self._event_summary_dirty = True
                self._persist_event_summary_locked()
            if isinstance(request_id, str) and request_id:
                # Live-request bookkeeping is independent of lossy telemetry.
                active = any(run.get("status") == "running"
                             for run in self.runs.values())
                if event.get("status") == "running" and active:
                    self._live_requests.add(request_id)
                else:
                    self._live_requests.discard(request_id)

    def event_page(self, after, task_id=None, *, paged=True):
        """Atomically snapshot a bounded tail and explicit eviction evidence.

        Global/known task loss is definite only when the evicted-through seq
        exceeds the caller's cursor. Task eviction metadata is itself bounded;
        if that history expired, report possible loss, not a fabricated exact
        per-task count. `dropped_total` counts all ring evictions, not the
        number after an arbitrary cursor. A gap advances even an empty page.
        """
        with self.lock:
            gap = None
            floor = self._evicted_through
            oldest = self.events[0][0] if self.events else self.last_seq + 1
            if task_id is None:
                if floor > after:
                    gap = {"scope": "global", "definite": True}
            else:
                last, count = self._task_loss.get(task_id, (0, 0))
                if last > after:
                    gap = {"scope": "task", "definite": True,
                           "task_evicted_through": last, "known_task_dropped_total": count}
                elif self._task_loss_unknown_through > after:
                    gap = {"scope": "task_unknown", "definite": False,
                           "task_history_unknown_through": self._task_loss_unknown_through}
            ranges = []
            if gap is not None:
                gap.update(dropped_total=self._events_dropped, oldest_seq=oldest,
                           resume_after=floor)
                if self._range_detail_expired_through > after:
                    gap["global_range_detail_expired_through"] = self._range_detail_expired_through
                    gap["global_range_detail_complete"] = False
                ranges = [{"start": max(begin, after + 1), "end": end}
                          for begin, end in self._dropped_ranges if end > after]
            # Snapshot range metadata under the same lock as the page.
            self._persist_event_summary_locked(force=True)
            entries = []
            size = (len(_compact_event_bytes({"gap": gap, "dropped_ranges": ranges,
                                             "dropped_ranges_scope": "global"}))
                    if gap is not None else 0)
            more = False
            for seq, task, payload in self.events:
                if seq <= after or (task_id is not None and task != task_id):
                    continue
                if paged and entries and (len(entries) >= MAX_EVENT_PAGE_COUNT or
                                          size + len(payload) > MAX_EVENT_PAGE_BYTES):
                    more = True
                    break
                entries.append((seq, payload))
                size += len(payload)
            last = max(after, floor if gap is not None else after,
                       entries[-1][0] if entries else after)
        # Decode only the selected tail after releasing the lock; an API
        # caller cannot mutate the retained bytes or block event production.
        result = {"events": [json.loads(payload) for _seq, payload in entries], "last_seq": last}
        if gap is not None:
            result["gap"] = gap
            result["dropped_ranges"] = ranges
            result["dropped_ranges_scope"] = "global"
        if more:
            result["has_more"] = True
        return result

    def events_after(self, after, task_id=None):
        # Legacy in-process list API. HTTP consumers receive cursor evidence.
        return self.event_page(after, task_id, paged=False)["events"]

    # -- runs --------------------------------------------------------------
    def create_run(self, kind, args):
        from .service_control import read_drain_hold

        run_id = uuid.uuid4().hex[:12]
        task_id = f"ui/{run_id}"
        record = {
            "id": run_id, "kind": kind, "task_id": task_id, "args": args,
            "status": "running", "result": None, "error": None,
            "created_at": time.time(), "finished_at": None,
        }
        cancel_flag = threading.Event()
        record["_cancel"] = cancel_flag
        with self.lock:
            # Admission and marker snapshots share the mutex. A fresh marker
            # after the drain signal cannot omit a previously admitted run.
            drain = read_drain_hold(pid=os.getpid())
            if drain["state"] == "unknown":
                raise HarnessError(
                    "Harness drain hold is unresolved; new work is paused.")
            if drain["state"] != "absent":
                raise HarnessError(
                    "Harness is draining for a restart; new work is paused.")
            self.runs[run_id] = record
        self._save_run_record(record)
        self._publish_active_runs()
        t = threading.Thread(target=self._run_thread,
                             args=(record, task_id, cancel_flag),
                             name=f"harness-ui-{kind}-{run_id}", daemon=True)
        record["thread"] = t
        t.start()
        return record

    def _run_thread(self, record, task_id, cancel_flag):
        _events.emit("run_accepted", task_id=task_id, kind=record["kind"],
                     ui_run=record["id"])
        try:
            runner = RUNNERS[record["kind"]]
            with _events.task_context(task_id, cancel_flag.is_set):
                result = runner(task_id, record["args"],
                                cancel_flag.is_set)
            record["result"] = result
            record["status"] = str(result.get("status") or "done")
            if (record["status"] == "deferred"
                    and result.get("error_kind") == "provider_spend_limit"):
                # A named provider refusal is an error outcome in the UI, not
                # a completed answer; keep the saved turn and error_kind.
                record["status"] = "error"
                record["error_kind"] = "provider_spend_limit"
                record["error"] = str(result.get("defer_reason")
                                    or "provider spend limit")
            if record["status"] == "cancelled":
                # The lane caught ToolCancelled to build an honest spend
                # envelope; the run-level wording must still say who did it.
                usage_unknown = bool(result.get("usage_unknown"))
                record["error"] = (
                    "Cancelled locally; provider usage is unknown and remote "
                    "work or billing may continue."
                    if usage_unknown else "cancelled by user")
        except HarnessError as e:
            record["error"] = str(e)
            record["error_kind"] = getattr(e, "kind", "harness_error")
            known_cost = max(0.0, float(getattr(e, "known_cost", 0.0) or 0.0))
            if known_cost:
                record["known_cost_usd"] = known_cost
            record["status"] = "error"
        except ToolCancelled as exc:
            # The user cancelled the run; that is not a failure of the work.
            record["error"] = (
                "Cancelled locally; provider usage is unknown and remote work "
                "or billing may continue."
                if exc.usage_unknown else "cancelled by user")
            record["status"] = "cancelled"
        except Exception as e:  # never let a run thread die silently
            record["error"] = f"{type(e).__name__}: {e}"
            record["status"] = "error"
        record["finished_at"] = time.time()
        _events.emit("run_finished", task_id=task_id, kind=record["kind"],
                     ui_run=record["id"], status=record["status"],
                     error_kind=record.get("error_kind"),
                     known_cost_usd=record.get("known_cost_usd"))
        self._save_run_record(record)
        self._publish_active_runs()

    def _save_run_record(self, record):
        """Persist one UI run so a restart can report it as interrupted (#1199)."""
        if self._run_store is None:
            return
        try:
            args = record.get("args") if isinstance(record.get("args"), dict) else {}
            from .run_recovery import redact

            payload = self.run_public(record)
            payload.update({
                "session_id": str(args.get("session_id") or "default"),
                "prompt": redact(str(args.get("prompt") or args.get("goal") or ""))[:4000],
                "updated_at": time.time(),
            })
            result = record.get("result")
            if result is not None:
                encoded = json.dumps(result, default=str)
                if len(encoded) <= UI_RUN_RECORD_MAX_BYTES:
                    payload["result"] = result
            self._run_store.mkdir(parents=True, exist_ok=True)
            osal.atomic_write_text(
                str(self._run_store / (str(record["id"]) + ".json")),
                json.dumps(payload, sort_keys=True), newline=None)
        except (OSError, TypeError, ValueError):
            pass

    def _publish_active_runs(self):
        """Publish a serialized snapshot; older writers cannot erase a new run."""
        if self._run_store is None:
            return
        with self.lock:
            running = [rid for rid, rec in self.runs.items()
                       if rec.get("status") == "running"]
            self._write_active_runs(running)
        if running or self._active_runs_continuous:
            self._ensure_active_heartbeat()

    def _active_run_generation(self):
        # Windows supervisor compares the exact process FILETIME, not just PID
        # or a loosely parsed wall-clock suffix (PID reuse is possible).
        if not osal.IS_WINDOWS:
            return "{}-{:.3f}".format(os.getpid(), self.started_at)
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            k32.GetProcessTimes.restype = wintypes.BOOL
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if k32.GetProcessTimes(k32.GetCurrentProcess(), ctypes.byref(created),
                                   ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                birth = (created.dwHighDateTime << 32) | created.dwLowDateTime
                if birth > 0:
                    return "{}-{}".format(os.getpid(), birth)
        except (OSError, AttributeError, ValueError):
            pass
        # No unverifiable current generation may stand for fresh zero.
        return ""

    def _write_active_runs(self, running):
        from .service_control import supervisor_dir

        directory = supervisor_dir()
        if not os.path.isdir(directory):
            return
        try:
            osal.atomic_write_text(
                os.path.join(directory, ACTIVE_RUNS_FILENAME),
                json.dumps({"count": len(running), "run_ids": running,
                            "pid": os.getpid(),
                            "generation": self._active_run_generation(),
                            "updated_at": time.time()}), newline=None)
        except OSError:
            pass

    def start_active_runs_heartbeat(self):
        # Only the explicitly managed server owns the continuous idle marker.
        if os.environ.get("HARNESS_SUPERVISOR_DIR") and self._run_store is not None:
            self._active_runs_continuous = True
            self._publish_active_runs()

    def stop_active_runs_heartbeat(self):
        self._active_runs_continuous = False
        self._active_runs_closed.set()
        thread = getattr(self, "_active_runs_heartbeat", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1)
        # Close always leaves a truthful final marker, even if the worker was
        # between intervals or never started after the close signal raced in.
        with self.lock:
            running = [rid for rid, rec in self.runs.items()
                       if rec.get("status") == "running"]
            self._write_active_runs(running)
            self._active_runs_worker_live = False

    def _ensure_active_heartbeat(self):
        with self.lock:
            if self._active_runs_closed.is_set():
                return
            thread = getattr(self, "_active_runs_heartbeat", None)
            if self._active_runs_worker_live:
                return
            self._active_runs_worker_live = True
            interval = self.ACTIVE_RUNS_HEARTBEAT_SECONDS
            thread = threading.Thread(target=self._active_heartbeat_loop,
                                      args=(interval,),
                                      name="harness-active-runs-heartbeat",
                                      daemon=True)
            self._active_runs_heartbeat = thread
            try:
                thread.start()
            except BaseException:
                self._active_runs_worker_live = False
                raise

    def _active_heartbeat_loop(self, interval):
        try:
            while True:
                closing = self._active_runs_closed.wait(interval)
                with self.lock:
                    running = [rid for rid, rec in self.runs.items()
                               if rec.get("status") == "running"]
                    self._write_active_runs(running)
                    if closing or (not running
                                   and not self._active_runs_continuous):
                        # Clear under the same lock as admission: a new run
                        # cannot mistake this exiting worker for a live owner.
                        self._active_runs_worker_live = False
                        return
        except BaseException:
            with self.lock:
                self._active_runs_worker_live = False
            raise

    def recovered_ui_runs(self):
        """Prior-process UI runs that were still running when it died (#1199)."""
        if self._run_store is None or not self._run_store.is_dir():
            return []
        from .run_recovery import RECOVERY_RETENTION_SECONDS

        now = time.time()
        with self.lock:
            live = set(self.runs)
        try:
            paths = sorted(self._run_store.glob("*.json"))
        except OSError:
            return []
        items = []
        for path in paths:
            try:
                raw = path.read_text(encoding="utf-8")
                payload = (json.loads(raw)
                           if len(raw) <= UI_RUN_RECORD_MAX_BYTES + 4096
                           else None)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            run_id = str(payload.get("id") or path.stem)
            if run_id in live or payload.get("status") != "running":
                continue
            updated = float(payload.get("updated_at")
                            or payload.get("created_at") or 0.0)
            age = max(0.0, now - updated)
            if age > RECOVERY_RETENTION_SECONDS:
                continue
            items.append({
                "id": run_id, "request_id": run_id,
                "session_id": str(payload.get("session_id") or "default"),
                "kind": "recovered",
                "lane": str(payload.get("kind") or "run"),
                "task_id": str(payload.get("task_id")
                               or ("recovered/" + run_id)),
                "state": "interrupted", "checkpoint_status": "running",
                "stage": "",
                "prompt": str(payload.get("prompt") or ""),
                "resumable": False,
                "reason": ("no live owner: the process that started it is "
                           "gone (interrupted, for example by a supervisor "
                           "restart)"),
                "next_step": "start a fresh request; nothing was replayed",
                "recovered": True, "interrupted_run": True,
                "created_at": payload.get("created_at") or updated,
                "updated_at": updated,
                "age_seconds": round(age, 3),
                "retention_days": RECOVERY_RETENTION_SECONDS // 86400,
            })
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items[:20]

    def run_public(self, record, with_result=False):
        out = {k: record.get(k) for k in
               ("id", "kind", "task_id", "status", "error", "error_kind",
                "known_cost_usd", "created_at", "finished_at")}
        out["cancelled"] = bool(record["_cancel"].is_set())
        if with_result:
            out["result"] = record.get("result")
        return out

    # -- restart recovery (#418) -----------------------------------------
    def recovered_requests(self):
        """Requests left by a previous process, read fresh on every call.

        Read-only by construction: discovery never dispatches, resumes or
        spends, so a restart cannot duplicate a provider call or a side
        effect. The in-memory registry is empty after a restart; this is
        what stops the listing from pretending the work never existed.
        """
        from .run_recovery import discover_requests

        with self.lock:
            live = set(self._live_requests)
        try:
            found = discover_requests(self.history_dir)
        except (OSError, HarnessError):
            return []
        # A checkpoint written by a request this process is still running is
        # not a recovered request: it has a live owner (#683 finding 31).
        combined = [item for item in found
                    if str(item.get("request_id") or "") not in live]
        combined.extend(self.recovered_ui_runs())
        combined.sort(key=lambda item: float(item.get("updated_at") or 0.0),
                      reverse=True)
        return combined[:50]


def _settings_view():
    """Read-only settings for the UI. Secrets become presence booleans."""
    settings = load_settings()
    d = settings.to_dict()
    # Expose routing posture, never the key itself: the UI must distinguish a
    # free primary lane from a paid escalation ladder.
    d["paid_key_present"] = bool(resolve_api_key())
    # Settings are returned to the browser; serialize only presence for every
    # provider/auth secret, never the configured value itself.
    for field in ("jev_api_key", "mcp_auth_token"):
        if field in d:
            d[f"{field}_present"] = bool(d[field])
            d[field] = None
    if d.get("expect_key_label"):
        # presence only; the label is never echoed (audit #9b rule)
        d["expect_key_label"] = None
        d["expect_key_label_present"] = True
    return d


def _site_demo_snapshot():
    """The labeled demo snapshot (SITE local mode fallback source)."""
    from pathlib import Path
    demo = Path(__file__).resolve().parent.parent / "site" / "data" / "demo" \
        / "snapshot.json"
    try:
        import json
        with open(demo, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        return {"schema": "site-snapshot-v1", "contributors": 0,
                "sessions": [], "error": f"demo snapshot unavailable: {exc}"}


# DF-UI-2: read-mostly faces over existing owners --------------------------
# jev-phase (harness.jev_completion), cost (ledger.cost_report), missions
# (harness.mission_record). Each is a thin composition of the same calls
# the CLI already makes; no new policy lives here.

def _api_jev_phase_payload(repo_root, phase, min_score=85.0):
    """Score one phase, or the whole board when ``phase`` is falsy. Always
    local-only: never builds a live Jev policy (settings=None), so this
    endpoint can never place a network call -- the same guarantee
    `harness jev-phase --local-only` and the MCP `jev_phase` tool give."""
    from .jev_completion import dogfood_phase, score_all_phases
    if not phase:
        return score_all_phases(repo_root, jev_policy=None, min_score=min_score)
    return dogfood_phase(repo_root, phase, settings=None, use_live_jev=False,
                         min_score=min_score)


def _missions_root_param(q):
    """Validate the ``?root=`` query param for the missions endpoints.

    Delegates to :func:`harness.mission_record.resolve_missions_root`: the
    resolved root must stay inside the server's missions base directory
    (``./missions``). Raises HarnessError, which the API dispatch maps to
    HTTP 400.
    """
    from . import mission_record as mr
    raw = (q.get("root") or ["missions"])[0] or "missions"
    return mr.resolve_missions_root(raw)


def _list_missions(root, *, limit=25, offset=0):
    """Return one bounded page of compact mission summaries.

    Directory names are ordered for stable offset pagination. Only the
    selected page is loaded, and each result omits append-only history.
    Missing roots are the normal empty state.
    """
    from . import mission_record as mr
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    candidates = [
        name for name in names
        if os.path.isfile(os.path.join(root, name, "mission.yaml"))
    ]
    total = len(candidates)
    out = []
    for name in candidates[offset:offset + limit]:
        try:
            pack = mr.load_mission_pack(root, name)
            out.append(mr.pack_list_summary(pack))
        except HarnessError:
            continue  # corrupt pack: skip it rather than fail the whole list
    return {"missions": out, "total": total, "limit": limit, "offset": offset}


# Socket timeout for one handler thread. Without it a client that announces a
# Content-Length and never sends the body (or opens a connection and goes
# quiet) parks a handler thread forever, before any authentication.
_HANDLER_TIMEOUT = 10.0


def _ledger_fingerprint(settings):
    """Identity of every ledger file verification reads.

    The active file alone is not enough: `AutonomyLedger.segment_paths`
    verifies the rotated segments too, and one of those can change without the
    active file's size or mtime moving (#683 finding 15). A missing or
    unreadable input still contributes its path, so its disappearance changes
    the key.
    """
    def _file(path):
        try:
            st = os.stat(path)
        except OSError:
            return (str(path), None, None)
        return (str(path), st.st_size, getattr(st, "st_mtime_ns", None))

    try:
        paths = ledger_for(settings).segment_paths()
    except (OSError, HarnessError):
        paths = [settings.ledger_path]
    return tuple(_file(path) for path in paths) or (
        str(settings.ledger_path), None, None)


def _git_describe(repo_root):
    """``git describe`` for the repository that tracks this package, or
    ``"unknown"``.

    Read once at server start, never per request. A served head that cannot
    name its commit is what #587 reported; an installed wheel outside a git
    tree is a legitimate ``unknown`` rather than an error, and the package
    version still identifies it.

    #683 finding 19: ``git -C`` walks up, so a wheel installed in a ``.venv``
    inside another project's checkout described that project's commit. The
    resolved top level must therefore actually track this package's
    ``__init__.py`` before its commit is accepted.
    """
    def git(*args):
        return osal.run(["git", "-C", str(repo_root), *args], timeout=5)

    try:
        top = git("rev-parse", "--show-toplevel")
    except (OSError, HarnessError):
        return "unknown"
    if top.returncode != 0 or not (top.stdout or "").strip():
        return "unknown"
    toplevel = os.path.abspath((top.stdout or "").strip())
    package = os.path.dirname(os.path.abspath(__file__))
    try:
        relative = os.path.relpath(package, toplevel)
    except ValueError:
        return "unknown"
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return "unknown"
    try:
        tracked = git("ls-files", "--error-unmatch",
                      os.path.join(relative, "__init__.py"))
    except (OSError, HarnessError):
        return "unknown"
    if tracked.returncode != 0:
        return "unknown"
    try:
        done = git("describe", "--always", "--dirty")
    except (OSError, HarnessError):
        return "unknown"
    commit = (done.stdout or "").strip()
    if done.returncode != 0 or not commit:
        return "unknown"
    return commit


#: One git call per process, not one per server: the identity of a running
#: tree cannot change under it, and tests build many servers.
_IDENTITY_CACHE = {}


def serve_identity(repo_root=None):
    """What this process is serving: package version + the commit it runs."""
    root = Path(repo_root) if repo_root is not None \
        else Path(__file__).resolve().parent.parent
    key = str(root)
    if key in _IDENTITY_CACHE:
        return dict(_IDENTITY_CACHE[key])
    ident = {"version": HARNESS_VERSION, "commit": _git_describe(root)}
    _IDENTITY_CACHE[key] = dict(ident)
    return ident


class UiRequestHandler(BaseHTTPRequestHandler):
    #: #587: the Server header names the package version actually serving, not
    #: a constant that drifts from ``harness.__version__``.
    server_version = f"harness-ui/{HARNESS_VERSION}"
    protocol_version = "HTTP/1.1"
    timeout = _HANDLER_TIMEOUT

    #: Largest POST body the UI server will read. Every route takes a small
    #: JSON document (a prompt, one driver step, a dispatch); 1 MiB is far
    #: above any of them and keeps a client from choosing the handler's
    #: allocation. Enforced from the announced Content-Length, before the
    #: body is read (#299).
    MAX_POST_BODY = 1 << 20

    @property
    def ui(self) -> UiState:
        # ``BaseHTTPRequestHandler`` types ``server`` as the stdlib base. This
        # handler is only ever attached to ``UiServer``, which owns the state,
        # so the narrowing is stated once here rather than at each use.
        return cast("UiServer", self.server).ui

    # -- plumbing ----------------------------------------------------------
    def log_message(self, format, *args):  # route through the harness voice
        # Never let a credential reach the log: redact the value of any
        # credential parameter a client put in a URL, whatever the server does
        # with it (#653 widened this from token= to the parameter family).
        if getattr(self, "_log_degraded", False):
            return
        line = _CREDENTIAL_IN_LOG_RE.sub(r"\g<name>REDACTED", format % args)
        # #574: the process owns its request log, so a probe that gets a 200
        # always leaves a matching record on disk. The redacted line is the
        # one that reaches the file; the file adds only a UTC stamp.
        # A handler can be asked to log before it is attached to a server (a
        # bare handler built for one message, as some tests do), so the server
        # is looked up defensively rather than assumed.
        #
        # #683 finding 18: send_response() logs before it sends headers, so an
        # OSError here used to close the connection with no response at all.
        # A failing sink is reported once and then disabled; the reply goes
        # out either way.
        try:
            sys.stderr.write(f"[ui] {line}\n")
            log = getattr(getattr(self, "server", None), "serve_log", None)
            if log is not None:
                log.write(f"[ui] {line}")
        except (OSError, ValueError) as exc:
            self._log_degraded = True
            try:
                sys.stderr.write(f"[ui] request logging disabled: {exc}\n")
            except (OSError, ValueError):
                pass

    def end_headers(self):
        # #587: identity rides every response, token-free, so a browser (or a
        # bare curl) can tell which code is being served without credentials.
        ident = getattr(self.server, "identity", None)
        if ident:
            self.send_header("X-Harness-Version", ident["version"])
            self.send_header("X-Harness-Commit", ident["commit"])
        super().end_headers()

    def log_error(self, format, *args):
        # Benign idle keep-alive socket timeouts on HTTP/1.1 connections should not spam logs
        if args and any(isinstance(a, TimeoutError) or "timed out" in str(a).lower() for a in args):
            return
        super().log_error(format, *args)

    def _send_json(self, obj, code=200, close=False):
        body = json.dumps(obj, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, message, close=False, error_kind=None,
               known_cost_usd=None):
        payload = {"error": message}
        if error_kind:
            payload["error_kind"] = error_kind
        if known_cost_usd is not None:
            payload["known_cost_usd"] = max(0.0, float(known_cost_usd))
        self._send_json(payload, code, close=close)

    def _drain_body(self, limit=1 << 20):
        """Read and discard (a bounded amount of) the request body.

        A refusal is written before the handler reads the body. On a
        keep-alive connection the unread body would be parsed as the next
        request (a desync), and a socket closed with unread bytes can be
        reset by the OS, destroying the 401 on its way to the client. So a
        refused request drains up to ``limit`` bytes and closes the
        connection; anything larger is left undrained.
        """
        try:
            remaining = min(max(0, int(self.headers.get("Content-Length") or 0)),
                            limit)
        except ValueError:
            return
        while remaining > 0:
            try:
                chunk = self.rfile.read(min(remaining, 65536))
            except OSError:
                # Includes the handler timeout: the peer promised a body and
                # never sent it. Give up on it; the refusal is still written
                # and the connection closed.
                self.close_connection = True
                break
            if not chunk:
                break
            remaining -= len(chunk)

    def _announced_length(self):
        """The announced Content-Length, or None when it is not a length.

        An absent (or empty) header means a zero-length body, which is what
        the routes have always done with it; a negative or non-numeric value
        is a malformed request and is refused by the caller.
        """
        raw = (self.headers.get("Content-Length") or "").strip()
        if not raw:
            return 0
        try:
            n = int(raw)
        except ValueError:
            return None
        return n if n >= 0 else None

    def _read_json_body(self, limit=None):
        """Read one JSON request body, bounded by ``limit`` bytes.

        The cap is decided from the announced Content-Length, so an oversized
        body is refused (413) before a byte of it is read: the handler never
        allocates a body whose size the client chose. Returns the decoded
        object, or None after writing the refusal.
        """
        limit = self.MAX_POST_BODY if limit is None else limit
        n = self._announced_length()
        if n is None:
            self._drain_body()
            self._error(400, "Content-Length is not a valid length",
                        close=True)
            return None
        if n > limit:
            # Refuse without draining: reading an oversized body to discard it
            # is the allocation the cap exists to prevent. Close instead.
            self.close_connection = True
            self._error(413, f"request body exceeds {limit} bytes", close=True)
            return None
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error(400, "request body is not valid JSON", close=True)
            return None

    def handle_expect_100(self):
        """Refuse an oversized body before inviting the client to send it.

        Without this, ``Expect: 100-continue`` would have the base class send
        the interim 100 and the client then streams the very body the cap
        refuses.
        """
        n = self._announced_length()
        if n is not None and n > self.MAX_POST_BODY:
            self.close_connection = True
            self._error(413, f"request body exceeds {self.MAX_POST_BODY} bytes",
                        close=True)
            return False
        return super().handle_expect_100()

    def _authorized(self):
        """The token in ``X-Harness-Auth`` or ``Authorization: Bearer``.

        Compared as bytes with ``hmac.compare_digest`` (constant time, and a
        non-ASCII header cannot raise). A token in the query string is not
        accepted: URLs are logged, kept in history and sent in Referer.
        """
        valid_tokens = [token for token in
                        (self.ui.auth_token, self.ui.owner_token) if token]
        if not valid_tokens:
            return True
        candidates = [self.headers.get("X-Harness-Auth", "")]
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            candidates.append(auth_header[7:].strip())
        return any(
            hmac.compare_digest(candidate.encode("utf-8", "replace"),
                                token.encode("utf-8"))
            for candidate in candidates for token in valid_tokens)

    def _host_ok(self):
        """DNS-rebinding guard: with a loopback bind, the Host header must
        name loopback. A browser poisoned by a rebinding DNS answer sends an
        attacker's hostname here; that request is refused."""
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _same_loopback_origin(self):
        """Allow the unauthenticated pairing route only from this UI origin."""
        if not self._host_ok():
            return False
        host = (self.headers.get("Host") or "").strip()
        origin = urlparse(self.headers.get("Origin") or "")
        return (
            origin.scheme == "http"
            and origin.netloc.lower() == host.lower()
            and origin.path in ("", "/")
            and not origin.params
            and not origin.query
            and not origin.fragment
        )

    def _api_pair_create(self):
        if not self.ui.owner_token:
            return self._error(503, "persistent owner authentication is unavailable")
        code, expires_at = self.ui.create_pairing_code()
        return self._send_json({
            "code": code,
            "expires_in": self.ui.PAIR_CODE_TTL,
            "expires_at": int(expires_at),
        })

    def _api_pair_redeem(self):
        if not self._same_loopback_origin():
            self._drain_body()
            return self._error(403, "pairing requires the same loopback origin",
                               close=True)
        if (self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                != "application/json"):
            self._drain_body()
            return self._error(415, "pairing requires an application/json body",
                               close=True)
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._error(400, "pairing request requires Content-Length",
                               close=True)
        if length < 0 or length > 4096:
            self._drain_body()
            return self._error(413, "pairing request body is too large",
                               close=True)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._error(400, "pairing request body is not valid JSON")
        if not isinstance(body, dict) or not isinstance(body.get("code"), str):
            return self._error(400, "pairing code is required")
        state, token = self.ui.redeem_pairing_code(body["code"])
        if state == "rate_limited":
            return self._error(429, "too many pairing attempts; wait one minute")
        if state != "ok" or not token:
            return self._error(401, "pairing code is invalid, expired, or already used")
        return self._send_json({"token": token})

    def _guard(self):
        if not self._host_ok():
            self._drain_body()
            self._error(403, "forbidden host (loopback only)", close=True)
            return False
        if not self._authorized():
            self._drain_body()
            self._error(401, "This browser is not connected to Harness",
                        close=True)
            return False
        return True

    # -- service control (#1192) -------------------------------------------
    def _service_control(self):
        control = getattr(self.server, "service_control", None)
        if control is None:
            from .service_control import ServiceControl
            host, port = self.server.server_address[:2]
            control = ServiceControl(host=host, port=port,
                                     shutdown=self.server.shutdown)
            self.server.service_control = control
        return control

    def _api_service_status(self):
        from .service_control import ServiceControlError
        try:
            payload = self._service_control().status()
        except ServiceControlError as exc:
            return self._error(503, str(exc))
        return self._send_json(payload)

    def _api_service_action(self, action):
        from .service_control import ServiceControlError
        try:
            payload = getattr(self._service_control(), action)()
        except ServiceControlError as exc:
            return self._error(503, str(exc))
        return self._send_json(payload)

    # -- GET ---------------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        q = parse_qs(parsed.query)
        if path == "/api/driver/watch/readiness":
            from ipaddress import ip_address
            from driver_core.watch_readiness import prove_readiness
            from .laptop_driver_ctl import control_path

            envelope = (prove_readiness(self.headers, self.ui.owner_token,
                                        self.server.watch_identity, control_path())
                        if self._host_ok() and ip_address(self.client_address[0]).is_loopback else None)
            if envelope is None:
                return self._error(401, "watch readiness authentication failed", close=True)
            return self._send_json(envelope, close=True)
        if path in STATIC_FILES:
            return self._static(STATIC_FILES[path])
        if path.startswith("/site/"):
            return self._site_static(path)
        if not self._guard():
            return
        try:
            if path == "/api/status":
                return self._api_status()
            if path == "/api/diagnostics":
                return self._api_diagnostics()
            if path == "/api/trust":
                return self._api_trust(q)
            if path == "/api/service/status":
                return self._api_service_status()
            if path == "/api/runs":
                return self._api_runs()
            if path == "/api/events":
                return self._api_events(q)
            m = RUN_SUB_RE.match(path)
            if m:
                run_id, sub = m.group(1), m.group(2)
                return self._api_run_sub(run_id, sub, q)
            if path == "/api/settings":
                return self._send_json({"settings": _settings_view()})
            if path == "/api/spend":
                return self._api_spend()
            if path == "/api/ledger/tail":
                return self._api_ledger_tail(q)
            if path == "/api/ledger/verify":
                return self._api_ledger_verify()
            if path == "/api/ledger/report":
                return self._api_ledger_report()
            if path == "/api/ledger/defer-stats":
                return self._api_ledger_defer_stats(q)
            if path == "/api/capabilities":
                return self._api_capabilities()
            if path == "/api/models":
                return self._api_models(q)
            if path == "/api/rankings":
                return self._api_rankings()
            if path == "/api/snapshot":
                # SITE local mode: the static Proof Bench site reads its
                # snapshot here (same payload site/data snapshots use).
                return self._api_site_snapshot()
            if path == "/api/site/demo-snapshot":
                return self._send_json(_site_demo_snapshot())
            if path == "/api/chat/history":
                sid = (q.get("session_id") or ["default"])[0]
                return self._send_json({"session_id": sid, "history": load_chat_history(sid)})
            if path == "/api/chat/sessions":
                return self._send_json({"sessions": _list_chat_sessions()})
            if path == "/api/jev-phase":
                return self._api_jev_phase(q)
            if path == "/api/cost":
                return self._api_cost(q)
            if path == "/api/missions":
                return self._api_missions_list(q)
            if path == "/api/driver/health":
                return self._api_driver_health()
            if path == "/api/driver/vocabulary":
                return self._api_driver_vocabulary()
            if path == "/api/driver/schemas":
                return self._api_driver_schemas()
            if path == "/api/driver/verify":
                return self._api_driver_verify()
            if path == "/api/driver/watch/status":
                return self._api_driver_watch_status()
            if path == "/api/provision/probe":
                from . import provision as pv
                probe = pv.probe_host()
                return self._send_json(probe.to_dict())
            if path == "/api/cards":
                from . import repo_cards as rc
                raw_root = (q.get("repo_root") or [None])[0]
                root = require_workspace(raw_root)
                cards = resolve_workspace_path(
                    root, str(rc.CARDS_SUBDIR), must_exist=False)
                rationale_dir = cards / rc.RATIONALE_SUBDIR
                repos = [(rc.canonical_repo_name(n, cards), p) for n, p in rc.discover_repos(root)]
                cards_list = []
                for name, _ in repos:
                    cpath = cards / f"{name}.md"
                    cards_list.append({
                        "name": name,
                        "exists": cpath.is_file(),
                        "has_rationale": (rationale_dir / f"{name}.md").is_file(),
                    })
                return self._send_json({"cards": cards_list})
            if path == "/api/jev-calibration":
                from . import jev_calibration as jcal
                ledger = ledger_for(load_settings())
                entries = ledger.tail(1000)
                records = jcal.extract_judgment_records(entries)
                return self._send_json(jcal.analyze_judgments(records))
            if path == "/api/economics":
                return self._api_economics()
            m = MISSION_ID_PATH_RE.match(path)
            if m:
                return self._api_mission_detail(m.group(1), q)
            return self._error(404, f"no such endpoint: {path}")
        except HarnessError as e:
            return self._error(400, str(e),
                               error_kind=getattr(e, "kind", "harness_error"),
                               known_cost_usd=getattr(e, "known_cost", None))
        except Exception as e:
            return self._error(500, f"{type(e).__name__}: {e}")

    # -- POST --------------------------------------------------------------
    def _api_intake(self, body):
        """Admit one intake: the operator's mode decides routing, nothing else."""
        from .intake import IntakeRefused, IntakeRequest, run_intake

        try:
            request = IntakeRequest(
                root=body.get("root"),
                prompt=body.get("prompt"),
                mode=body.get("mode") or "build",
                create=bool(body.get("create")),
                test_command=tuple(body.get("test_command") or ()),
                offline_wheels=body.get("offline_wheels") or None,
            )
            return self._send_json(run_intake(request))
        except IntakeRefused as exc:
            return self._error(400, str(exc), error_kind=exc.reason)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/auth/pair/redeem":
            return self._api_pair_redeem()
        if parsed.path == "/api/driver/nl":
            # Dual-audience route (host browser or DRIVER_TOKEN bearer), so
            # it carries its own gate instead of the host-only _guard.
            return self._api_driver_nl_routed()
        if not self._guard():
            return
        body = self._read_json_body()
        if body is None:
            return
        try:
            if parsed.path == "/api/auth/pair/create":
                return self._api_pair_create()
            if parsed.path == "/api/chat":
                # Single chat box entry point: text in, text out
                return self._api_dispatch({"kind": "chat", "args": body})
            if parsed.path == "/api/chat/session/delete":
                return self._api_session_delete(body)
            if parsed.path == "/api/settings":
                return self._api_settings_update(body)
            if parsed.path == "/api/intake":
                # One folder and one prompt, admitted as a project (#457).
                return self._api_intake(body)
            if parsed.path == "/api/runs":
                return self._api_dispatch(body)
            if parsed.path == "/api/driver/step":
                return self._api_driver_step(body)
            if parsed.path == "/api/driver/start":
                return self._api_driver_start(body)
            if parsed.path == "/api/driver/drive":
                return self._api_driver_drive(body)
            if parsed.path == "/api/driver/watch/control":
                return self._api_driver_watch_control(body)
            if parsed.path == "/api/provision/plan":
                from . import provision as pv
                from .provision_plan import render_plan
                goal = str(body.get("goal") or "").strip()
                if not goal:
                    raise HarnessError("provision goal is required")
                if not body.get("root"):
                    raise HarnessError(
                        "An explicit workspace root is required for provisioning plans")
                root = str(require_workspace(body.get("root")))
                probe = pv.probe_host()
                policy = pv.policy_for_probe(probe, [root])
                plan = pv.plan_provision(goal, probe, policy=policy)
                res = plan.to_dict()
                res["rendered"] = render_plan(plan)
                return self._send_json(res)
            if parsed.path == "/api/route":
                # SITE local mode: same policy owner as `harness route`.
                return self._api_site_route(body)
            # #1192: web GUI service controls at parity with the status tray.
            if parsed.path == "/api/service/start":
                return self._api_service_action("start")
            if parsed.path == "/api/service/stop":
                return self._api_service_action("stop")
            if parsed.path == "/api/service/restart":
                return self._api_service_action("restart")
            # #1183 follow-up: Open Harness GUI and Exit Harness at parity
            # with the tray menu (same handlers, same live process).
            if parsed.path == "/api/service/open":
                return self._api_service_action("open")
            if parsed.path == "/api/service/exit":
                return self._api_service_action("exit")
            m = RUN_SUB_RE.match(parsed.path)
            if m and m.group(2) == "cancel":
                return self._api_cancel(m.group(1))
            return self._error(404, f"no such endpoint: {parsed.path}")
        except HarnessError as e:
            return self._error(400, str(e),
                               error_kind=getattr(e, "kind", "harness_error"),
                               known_cost_usd=getattr(e, "known_cost", None))
        except Exception as e:
            return self._error(500, f"{type(e).__name__}: {e}")

    def _unsupported_method(self):
        """Unsupported HTTP methods answer in the JSON envelope, not HTML.

        #283: the browser client parses JSON, and http.server's default 501 page
        is HTML -- so a PUT to an API route looked like a server crash instead of
        a refused method. Same envelope as every other refusal.
        """
        self._drain_body()
        return self._error(405, "method not allowed: {}".format(self.command),
                           close=True)

    do_PUT = _unsupported_method
    do_DELETE = _unsupported_method
    do_PATCH = _unsupported_method

    # -- static ------------------------------------------------------------
    def _static(self, entry):
        fname, ctype = entry
        path = os.path.join(UI_DIR, fname)
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            return self._error(500, f"UI file missing: {fname}")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _site_static(self, path):
        """SITE local mode: serve site/public assets under /site/.

        Resolution is rooted at SITE_ROOT and the resolved path must stay
        inside it (traversal guard); only known static extensions are
        served. Same loopback+_guard policy as every other route: this runs
        before the auth guard, matching the legacy UI's static handling.
        """
        if not self._host_ok():
            self._error(403, "forbidden host (loopback only)")
            return
        rel = os.path.normpath(path[len("/site/"):]).lstrip("\\/")
        if rel in (".", ""):
            rel = "index.html"
        if rel.startswith("..") or os.path.isabs(rel):
            return self._error(404, "no such site file")
        root = os.path.abspath(SITE_ROOT)
        full = os.path.abspath(os.path.join(root, rel))
        if not full.startswith(root + os.sep):
            return self._error(404, "no such site file")
        # Directory index: /site/ and /site/<page>[/] resolve to that page's
        # index.html so the served Proof Bench has working pretty URLs; the
        # explicit index.html links the pages use keep working unchanged.
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        ext = os.path.splitext(full)[1].lower()
        ctype = SITE_TYPES.get(ext)
        if ctype is None:
            return self._error(404, "no such site file")
        try:
            with open(full, "rb") as f:
                body = f.read()
        except OSError:
            return self._error(404, "no such site file")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -- api ----------------------------------------------------------------
    def _state_report(self):
        """The three answers, kept apart (#419): local, backend, requests.

        ``status=ok`` used to stand in for all three. Here each one answers for
        itself, and the request component refuses to infer a fate the backend
        could not confirm.
        """
        from .state_report import local_component, report_requests

        ident = getattr(self.server, "identity", None) or {}
        monitor = getattr(self.ui, "backend_monitor", None)
        backend = monitor.component() if monitor is not None else {
            "state": "unknown", "endpoint": None, "checked_at": None,
            "last_ok_at": None,
            "error": "no backend probe is configured for this process",
            "next_action": "",
        }
        return {"local": local_component(ident, self.ui.started_at),
                "backend": backend,
                "requests": report_requests(self.ui.recovered_requests(),
                                            backend)}

    def _api_status(self):
        with self.ui.lock:
            live = [self.ui.run_public(r) for r in self.ui.runs.values()]
        live.sort(key=lambda r: r["created_at"], reverse=True)
        recovered = self.ui.recovered_requests()
        ident = getattr(self.server, "identity", None) or serve_identity()
        report = self._state_report()
        self._send_json({
            "status": "ok", "started_at": self.ui.started_at,
            "auth_required": bool(self.ui.auth_token or self.ui.owner_token),
            "events_buffered": len(self.ui.events),
            # Live and recovered counts stay separate: `status=ok` describes
            # this process, never the fate of work it did not run (#418).
            "run_count": len(live), "recovered_count": len(recovered),
            "runs": live[:50], "recovered": recovered[:20],
            "version": ident["version"], "commit": ident["commit"],
            # #419: the single verdict above stays for compatibility; each
            # question now carries its own answer.
            "local": report["local"], "backend": report["backend"],
            "requests": report["requests"],
        })

    def _api_diagnostics(self):
        """Copyable diagnostic summary: endpoints, timestamps, no credentials."""
        from .state_report import diagnostics_text

        report = self._state_report()
        payload = dict(report)
        payload["text"] = diagnostics_text(
            report, secrets=(self.ui.auth_token, self.ui.owner_token))
        self._send_json(payload)

    def _api_trust(self, q):
        """Read-only trust snapshot (CLI `trust` parity): no key, no network,
        no ledger writes. One owner for the policy: trust.trust_status."""
        from . import trust as trust_policy
        caller = (q.get("caller") or [None])[0]
        try:
            ledger = ledger_for(load_settings())
            report = ledger.participation_report()
            return self._send_json(
                trust_policy.trust_status(report, caller=caller))
        except Exception as e:
            return self._send_json({"error": str(e), "host": {"score": None,
                                   "reasons": [str(e)]}}, code=503)

    def _api_runs(self):
        with self.ui.lock:
            runs = [self.ui.run_public(r) for r in self.ui.runs.values()]
        recovered = self.ui.recovered_requests()
        # One listing, both origins: a browser reconnect must be able to see
        # the request that was running when the process died (#418), not an
        # empty list that reads as "nothing ever ran".
        runs.extend(recovered)
        runs.sort(key=lambda r: r.get("created_at") or 0.0, reverse=True)
        self._send_json({
            "runs": runs, "recovered": recovered,
            "run_count": len(self.ui.runs),
            "recovered_count": len(recovered),
        })

    def _api_events(self, q):
        """The global event stream (after = last seen seq). The dashboard
        poller consumes this; per-run streams filter the same ring by
        task_id at /api/runs/{id}/events."""
        try:
            after = int((q.get("after") or ["0"])[0] or 0)
        except ValueError:
            raise HarnessError("'after' must be an integer") from None
        return self._send_json(self.ui.event_page(after))

    def _api_run_sub(self, run_id, sub, q):
        with self.ui.lock:
            record = self.ui.runs.get(run_id)
        if record is None:
            # A recovered run id is served from the durable checkpoint so the
            # prompt, stage and last state stay discoverable after a restart
            # (#418). Its stream is empty on purpose: the process that held
            # those events is gone, and inventing a history would be a lie.
            recovered = next((item for item in self.ui.recovered_requests()
                              if item.get("id") == run_id), None)
            if recovered is None:
                return self._error(404, f"no such run: {run_id}")
            if sub == "result":
                return self._send_json(recovered)
            if sub == "events":
                return self._send_json({"events": [], "last_seq": 0,
                                        "recovered": True})
            return self._error(
                409, "a recovered request has no live owner to cancel; start "
                     "a fresh consent-bound request from its preserved prompt")
        if sub == "result":
            return self._send_json(self.ui.run_public(record, with_result=True))
        if sub == "events":
            try:
                after = int((q.get("after") or ["0"])[0] or 0)
            except ValueError:
                raise HarnessError("'after' must be an integer") from None
            return self._send_json(self.ui.event_page(after, task_id=record["task_id"]))
        return self._error(404, "unknown run subresource")

    def _api_cancel(self, run_id):
        with self.ui.lock:
            record = self.ui.runs.get(run_id)
        if record is None:
            return self._error(404, f"no such run: {run_id}")
        record["_cancel"].set()
        _events.emit("run_cancel_requested", task_id=record["task_id"],
                     ui_run=run_id)
        return self._send_json({"ok": True, "id": run_id,
                                "cancel_requested": True})

    def _api_dispatch(self, body):
        kind = body.get("kind")
        args = validate_dispatch(kind, body.get("args") or {})
        record = self.ui.create_run(kind, args)
        return self._send_json(self.ui.run_public(record), code=201)

    def _api_session_delete(self, body):
        sid = body.get("session_id", "")
        try:
            deleted = _delete_chat_session(sid)
        except HarnessError as e:
            return self._error(400, str(e))
        return self._send_json({"ok": deleted, "session_id": sid})

    def _api_settings_update(self, body):
        """Persist runtime-updatable settings from the UI (POST /api/settings).

        Delegates entirely to ``update_config`` -- the ONE config owner -- so
        validation and precedence live in exactly one place. The response is
        the post-write read-only view, so the UI re-renders from what the
        server actually persisted rather than what the client hoped for.
        """
        if not isinstance(body, dict):
            return self._error(400, "request body must be a JSON object")
        if not body:
            return self._error(400, "no settings to update")
        try:
            update_config(body)
        except HarnessError as e:
            return self._error(400, str(e))
        return self._send_json({"settings": _settings_view()})

    def _api_spend(self):
        def build():
            settings = load_settings()
            _, gov = governor_for(settings)
            d = gov.key_status()
            d["session"] = {"spent": gov.spent, "ceiling": gov.max_cost,
                            "remaining": max(0.0, gov.max_cost - gov.spent)}
            ledger = ledger_for(settings)
            c_report = ledger.cost_report()
            if "jev" in c_report:
                d["jev"] = c_report["jev"]
            return d
        return self._send_json(self.ui.cached("spend", build))

    def _api_ledger_tail(self, q):
        n = int((q.get("n") or ["20"])[0] or 20)
        if not 1 <= n <= 500:
            raise HarnessError("n must be 1..500")
        ledger = ledger_for(load_settings())
        return self._send_json({"entries": ledger.tail(n),
                                "count": len(ledger.entries()),
                                "chain": ledger.chain_status()})

    def _api_ledger_verify(self):
        def build():
            ledger = ledger_for(load_settings())
            ok, bad = ledger.verify()
            return {"verified": ok, "first_bad_seq": bad,
                    "chain": ledger.chain_status()}
        return self._send_json(self.ui.cached("ledger_verify", build))

    def _api_ledger_report(self):
        from . import trust as trust_policy
        ledger = ledger_for(load_settings())
        report = ledger.participation_report()
        report["trust"] = trust_policy.trust_status(report)
        return self._send_json(report)

    def _api_site_snapshot(self):
        """SITE local mode: aggregate snapshot over THIS operator's ledger
        (export logic reused, not re-derived; no consent required to READ
        your own aggregated view — consent gates only public release)."""
        settings = load_settings()
        # Every call used to re-read the ledger, re-verify its hash chain and
        # recompute the metrics (~3.5 s on an operator-sized ledger), and the
        # Proof pane blocked its first paint on exactly that (#599). The
        # result is cached under a fingerprint of every file the ledger
        # verifies — the active file AND its retained segments — so a write or
        # a tampered segment changes the key and re-verifies before anything
        # is served again; repeats inside the TTL cost nothing (#683 finding
        # 15). Fingerprinting only the active file let a broken retained chain
        # keep serving the payload `verify()` would now reject.
        fingerprint = _ledger_fingerprint(settings)

        def build():
            ledger = ledger_for(settings)
            ok, _bad = ledger.verify()
            if not ok:
                raise HarnessError(
                    "ledger hash chain failed verification; refusing snapshot")
            from .site_export import _allow, build_runs
            from .site_aggregate import compute_metrics
            entries = ledger.entries()
            runs = build_runs(_allow(entries))
            metrics = compute_metrics(runs, None)
            # The Proof pane asks for recent escalations right after this.
            # Serving them from the read we just did removes a second full
            # ledger parse on a CPU-bound path (#599); only the fields the
            # pane renders leave the process.
            escalations = [
                {k: e.get(k) for k in ("seq", "from_model", "to_model",
                                       "directed_by", "jev_confidence",
                                       "task_id", "event")}
                for e in entries if e.get("event") == "escalate"][-40:]
            return {
                "schema": "site-snapshot-v1",
                "contributors": 1,
                "sessions": [{"bundle_id": "local", "runs": len(runs),
                              "metrics": metrics}],
                "recent_escalations": escalations,
            }

        return self._send_json(self.ui.cached(("site_snapshot",) + fingerprint,
                                              build))

    # The route face is defined once, below: this class used to carry two
    # identical `_api_site_route` methods, so the earlier one was dead code
    # that shadowed nothing and could drift from the one that ran (#445).

    def _api_ledger_defer_stats(self, q):
        window = int((q.get("window") or ["500"])[0] or 500)
        if not 1 <= window <= 5000:
            raise HarnessError("window must be 1..5000")
        def build():
            ledger = ledger_for(load_settings())
            return {"defer_stats": ledger.defer_stats(window=window)}
        return self._send_json(self.ui.cached("ledger_defer_stats", build))

    def _api_capabilities(self):
        from .capability import capabilities_payload
        settings = load_settings()
        _, gov = governor_for(settings)
        ledger = ledger_for(settings)
        payload = capabilities_payload(
            gov, ledger, panel_pool=settings.panel_pool,
            apply_pool=settings.apply_pool, judge=settings.judge,
            refresh=False, bench=False)
        return self._send_json(payload)

    def _api_models(self, q):
        from .spend import discover_free_models
        limit = int((q.get("limit") or ["40"])[0] or 40)
        if not 1 <= limit <= 500:
            raise HarnessError("limit must be 1..500")

        def build():
            settings = load_settings()
            api_key, gov = governor_for(settings)
            return {"free_only": True,
                    "models": discover_free_models(
                        gov.transport, api_key,
                        prefer=settings.panel_pool, limit=limit)}
        payload = self.ui.cached("models", build)
        return self._send_json({"count": len(payload["models"]), **payload})

    def _api_rankings(self):
        """Read-only mirror of the rankings report (the data the weekly
        workflow files as its artifact): latest report verbatim plus the
        list of available ones. Strictly read-only -- no generation, no
        probe, no config mutation; `harness rankings` stays the one
        producer. A missing or unreadable report is a 200 with
        ``available: false`` (the empty/stale state is normal, not an
        error) and never falls back to an older file silently."""
        reports = _rankings_reports()
        if not reports:
            return self._send_json({
                "reports": [], "latest": None, "available": False,
                "note": "no rankings report found; generate one with: "
                        "harness rankings (or the weekly workflow artifact)",
            })
        latest = reports[0]
        try:
            with open(latest, encoding="utf-8") as f:
                report = json.load(f)
        except (OSError, ValueError) as e:
            return self._send_json({
                "reports": [os.path.basename(p) for p in reports],
                "latest": os.path.basename(latest), "available": False,
                "error": f"latest rankings report is unreadable: {e}",
            })
        return self._send_json({
            "reports": [os.path.basename(p) for p in reports],
            "latest": os.path.basename(latest),
            "available": True, "report": report,
        })

    def _api_jev_phase(self, q):
        """GET /api/jev-phase[?phase=ID]: the JEV completion bar, always
        local-only (harness.jev_completion, same engine `harness jev-phase
        --local-only` and the MCP `jev_phase` tool use). No ``phase`` scores
        the whole board (JEV-BAR ``--all``). Never calls a live Jev judge."""
        phase = (q.get("phase") or [None])[0]
        min_score = _finite_float((q.get("min_score") or ["85.0"])[0],
                                  "min_score", 0.0, 100.0)
        raw_root = (q.get("repo_root") or [None])[0]
        repo_root = str(require_workspace(raw_root))
        return self._send_json(_api_jev_phase_payload(repo_root, phase, min_score))

    def _api_cost(self, q):
        """GET /api/cost: the ONE cost-observability owner
        (AutonomyLedger.cost_report -- the same call `harness cost` makes),
        with the same window/breakdown flags."""
        from .routing_table import SNAPSHOT_PRICE_TABLE
        def _flag(name):
            return str((q.get(name) or ["0"])[0]).lower() in ("1", "true", "yes")
        ledger = ledger_for(load_settings())
        kwargs = {
            "window": (q.get("last") or [None])[0],
            "by_tier": _flag("by_tier"),
            "by_model": _flag("by_model"),
            "savings": _flag("savings"),
        }
        if _flag("by_lane"):
            kwargs["by_lane"] = True
            kwargs["price_table"] = SNAPSHOT_PRICE_TABLE
        report = ledger.cost_report(**kwargs)
        return self._send_json(report)

    def _api_economics(self):
        """GET /api/economics: EV-1..EV-5 read-only economics report."""
        from .capability import evaluate_pool_rotation, seat_share_report
        from .routing_table import (
            SNAPSHOT_PRICE_TABLE,
            TIER_MODELS,
            check_tier_snapshot_freshness,
            unlisted_tier_fallbacks,
        )
        settings = load_settings()
        ledger = ledger_for(settings)
        entries = ledger.entries()
        freshness = check_tier_snapshot_freshness()
        if not freshness.get("fresh"):
            # GD-1 (#1110): the snapshot is the price table of record and a
            # stale one fails closed -- the economics surface refuses rather
            # than serving stale prices beside a warning.
            return self._send_json({
                "status": "refused",
                "error": (
                    "tiers snapshot is stale; GUI economics fails closed "
                    "rather than serving a stale price table (GD-1, #1110): "
                    + str(freshness.get("warning"))),
                "freshness": freshness,
            })
        seat_share = seat_share_report(entries)
        cost_rep = ledger.cost_report(
            by_tier=True, by_model=True, by_lane=True, savings=True,
            price_table=SNAPSHOT_PRICE_TABLE,
        )
        current_pool = list(getattr(settings, "apply_pool", None) or ())
        candidates = []
        for m in current_pool:
            price = SNAPSHOT_PRICE_TABLE.get(m, {})
            in_rate = float(price.get("input_per_mtok") or 0.5)
            out_rate = float(price.get("output_per_mtok") or 1.5)
            est_cost = max(1e-6, (in_rate * 2.0 + out_rate * 0.8) / 1000.0)
            candidates.append({
                "id": m,
                "value_score": round(1.0 / est_cost, 4),
                "cost_usd": round(est_cost, 6),
                "samples": 5,
            })
        proposal = evaluate_pool_rotation(
            current_pool=current_pool,
            candidate_metrics=candidates,
            ledger_entries=entries,
            allow_cost_increase=False,
        )
        return self._send_json({
            "status": "ok",
            "freshness": freshness,
            "tiers": TIER_MODELS,
            "unlisted_tier_fallbacks": unlisted_tier_fallbacks(),
            "seat_share": seat_share,
            "rotation_proposal": proposal,
            "cost_summary": cost_rep,
        })

    def _api_missions_list(self, q):
        """GET /api/missions: compact summaries with bounded pagination."""
        root = _missions_root_param(q)
        limit_raw = (q.get("limit") or ["25"])[0] or "25"
        offset_raw = (q.get("offset") or ["0"])[0] or "0"
        limit = _opt_int({"limit": limit_raw}, "limit", 1, 100, 25)
        offset = _opt_int({"offset": offset_raw}, "offset", 0, 1000000, 0)
        # Both defaults are ints, so a None here is unreachable; say so rather
        # than pass an Optional into a required-int parameter.
        assert limit is not None and offset is not None
        return self._send_json({
            "root": root, **_list_missions(root, limit=limit, offset=offset)
        })

    def _api_mission_detail(self, mission_id, q):
        """GET /api/missions/<id>: read the existing pack summary only.

        This route never regenerates STATUS.md or INDEX.md. The CLI and MCP
        mission_status commands retain their established refresh behavior.
        """
        from . import mission_record as mr
        root = _missions_root_param(q)
        pack = mr.load_mission_pack(root, mission_id)
        return self._send_json(mr.pack_summary(pack))

    def _get_driver_adapter(self, autostart=True):
        return _driver_adapter(autostart)

    def _api_driver_health(self):
        adapter = self._get_driver_adapter(autostart=True)
        try:
            return self._send_json(adapter.health())
        except Exception as e:
            return self._send_json({"ok": False, "status": "down", "error": str(e)})

    def _api_driver_vocabulary(self):
        adapter = self._get_driver_adapter(autostart=True)
        try:
            return self._send_json(adapter.vocabulary())
        except Exception as e:
            return self._error(503, str(e))

    def _api_driver_schemas(self):
        adapter = self._get_driver_adapter(autostart=True)
        try:
            return self._send_json(adapter.schemas())
        except Exception as e:
            return self._error(503, str(e))

    def _api_driver_verify(self):
        adapter = self._get_driver_adapter(autostart=True)
        try:
            return self._send_json(adapter.verify())
        except Exception as e:
            return self._error(503, str(e))

    def _api_driver_watch_status(self):
        from .laptop_driver_ctl import driver_watch_status
        return self._send_json(driver_watch_status())

    def _api_driver_watch_control(self, body):
        from .laptop_driver_ctl import driver_watch_control
        try:
            return self._send_json(driver_watch_control(
                body.get("action"), driver_root=body.get("driver_root"), by="gui"))
        except HarnessError as error:
            if getattr(error, "watch_tasks", ()):
                return self._send_json({"error": str(error), "error_kind": error.kind,
                                        "competing_tasks": error.watch_tasks}, code=400)
            raise

    def _api_driver_start(self, body):
        adapter = self._get_driver_adapter(autostart=True)
        try:
            health = adapter.health()
            return self._send_json({"status": "running", "health": health})
        except Exception as e:
            return self._error(500, f"failed to start driver: {e}")

    def _api_driver_step(self, body):
        from .perception_client import PerceptionUnavailable
        target = body.get("target")
        if not target or not isinstance(target, str):
            return self._error(400, "field 'target' is required and must be a string")
        schema = body.get("schema")
        consent = body.get("consent")
        prefer = tuple(body.get("prefer") or ())
        require_stable = bool(body.get("require_stable", True))
        adapter = self._get_driver_adapter(autostart=True)
        try:
            envelope = adapter.step(
                target, schema=schema, consent=consent, prefer=prefer,
                require_stable=require_stable)
            return self._send_json(envelope)
        except PerceptionUnavailable as e:
            code = 400 if "schema is required" in str(e) else 503
            return self._error(code, str(e))
        except Exception as e:
            return self._error(500, str(e))

    def _api_driver_drive(self, body):
        return self._api_dispatch({"kind": "driver_task", "args": body})

    def _driver_token_expected(self):
        declared = os.environ.get("DRIVER_TOKEN", "")
        if declared:
            return declared
        return _DRIVER_DAEMON.get("token")

    def _api_driver_nl_routed(self):
        from . import driver_nl as _nl
        if not self._host_ok():
            self._drain_body()
            return self._error(403, "forbidden host (loopback only)",
                               close=True)
        if not _nl.request_authorized(
                self.headers.get("Authorization"),
                host_authorized=self._authorized(),
                driver_token=self._driver_token_expected()):
            self._drain_body()
            return self._error(401, "unauthorized", close=True)
        body = self._read_json_body()
        if body is None:
            return
        return self._api_driver_nl(body)

    def _api_driver_nl(self, body):
        from . import driver_nl as _nl
        status, payload = _nl.handle(body, authorized=True)
        if status != 200:
            return self._error(status, payload.get("error") or
                               "request failed")
        return self._send_json(payload)

    def _api_site_route(self, body):
        """SITE local mode: route a query through the ONE policy owner.
        Mirrors `harness route` exactly; the demo site proxies this."""
        from .route_pack import validate_route_pack
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise HarnessError("route requires a non-empty 'goal'")
        raw_pack = body.get("pack")
        if raw_pack is None:
            raise HarnessError("route requires 'pack' (declared rung ladder)")
        try:
            pack = validate_route_pack(raw_pack)
        except ValueError as exc:
            raise HarnessError(f"route pack invalid: {exc}") from exc
        settings = load_settings()
        _, governor = governor_for(settings)
        from .jev_policy import policy_for
        policy = policy_for(settings, ledger=ledger_for(settings),
                            governor=governor)
        _result, _structural, combo = policy.evaluate_model_route(
            {"goal": goal}, pack, site="model_route")
        return self._send_json({
            "status": "ok" if combo.get("rung_id") else "unroutable",
            "route": combo,
            "is_fallback": bool(combo.get("is_fallback")),
        })



class UiServer(ThreadingHTTPServer):
    """Loopback UI server with the Windows port-hijack hole closed.

    ``ThreadingHTTPServer`` sets ``allow_reuse_address`` (SO_REUSEADDR), which
    on Windows lets a *second* process bind a port that is already being
    served -- so another process could take over the UI, and with it the auth
    token that authorizes /api writes. POSIX needs the flag to rebind after
    TIME_WAIT, so it stays there; Windows does not (osal.HARDEN_REUSE owns
    the platform answer).
    """

    allow_reuse_address = not osal.HARDEN_REUSE

    #: The state this server serves. Attached by ``make_server`` before it
    #: binds, and read by every handler through ``self.server.ui``.
    ui: "UiState"

    #: Package version and served commit (#587); attached by ``make_server``.
    identity = None

    #: Process-owned request log (#574). ``None`` when the caller gave no
    #: path, which keeps in-process tests off the operator's disk.
    serve_log = None

    def server_close(self):
        super().server_close()
        if hasattr(self, "ui") and self.ui:
            self.ui.stop_active_runs_heartbeat()
            self.ui.uninstall_event_sink()
        if self.serve_log is not None:
            self.serve_log.close()
        flush_all_fallbacks()


_DEFAULT_AUTH_TOKEN = object()
_DEFAULT_OWNER_TOKEN = object()


def make_server(host="127.0.0.1", port=None,
                auth_token=_DEFAULT_AUTH_TOKEN,
                owner_token=_DEFAULT_OWNER_TOKEN, log_path=None,
                history_dir=None, backend_probe=None,
                backend_probe_ttl=30.0):
    """Build the UI server with its UiState attached.

    ``log_path`` gives this process its own request log (#574); the marker is
    written after the bind so it names the port actually served.
    ``backend_probe`` is the callable that answers "is the configured MCP
    backend reachable?"; production uses the same check the doctor runs (#419).
    ``history_dir`` is where the durable request checkpoints live; restart
    recovery (#418) lists them so a request that outlived its process is not
    reported as if it never existed.
    """
    if auth_token is _DEFAULT_AUTH_TOKEN:
        auth_token = secrets.token_urlsafe(24)
    if owner_token is _DEFAULT_OWNER_TOKEN:
        owner_token = auth_token
    # #655: one default, owned by harness.config.ui_port.
    if port is None:
        port = ui_port()
    ui = UiState(auth_token=auth_token, owner_token=owner_token,
                 history_dir=history_dir)
    # #419: the backend question is asked through a probe seam -- injected by
    # tests, defaulted to the doctor's own stdio check in production.
    ui.backend_monitor = BackendMonitor(
        probe=backend_probe or _default_backend_probe(),
        ttl_seconds=backend_probe_ttl,
        secrets=(ui.auth_token, ui.owner_token))
    httpd = UiServer((host, port), UiRequestHandler)
    from driver_core.watch_readiness import new_instance

    httpd.watch_identity = new_instance()
    httpd.daemon_threads = True
    httpd.ui = ui
    # #587: the identity of the code being served, read once at start.
    httpd.identity = serve_identity()
    # #1192: web GUI service controls (start/stop/restart/status) at parity
    # with the Windows status tray and supervisor.
    from .service_control import ServiceControl

    serve_log = getattr(httpd, "serve_log", None)
    httpd.service_control = ServiceControl(
        host=host, port=httpd.server_address[1], shutdown=httpd.shutdown,
        log_path=(str(serve_log.path) if serve_log is not None
                  else (str(log_path) if log_path else None)))
    if log_path:
        from .serve_log import open_serve_log

        httpd.serve_log = open_serve_log(log_path,
                                         port=httpd.server_address[1])
    ui.install_event_sink()
    ui.start_active_runs_heartbeat()
    return httpd


def _start_ledger_health():
    """#336 / #683 row 39: the service lifecycle runs its canaries.

    The serve process is the long-lived lifecycle the ruling names: run the
    startup probes once, then keep the five-minute check (which also carries
    the daily and six-hour-staleness triggers) on a daemon thread. A machine
    with no configured ledger has nothing to probe, and a failed probe is
    already reported through local diagnostics, so neither may block startup.
    """
    try:
        ledger = ledger_for(load_settings(), caller="serve")
    except (HarnessError, OSError, ValueError):
        return None
    maybe_run_canaries(ledger, startup=True)
    return LedgerSweeper(
        lambda: ledger_for(load_settings(), caller="serve")).start()


# ---- single-instance guard for the GUI server -----------------------------
# Only one `harness serve` / `harness desktop` process may run at a time, so
# two concurrent launches cannot both drive watchers/drivers. The guard is a
# named lock file (OS-level, auto-released when the process dies), so a
# crashed holder never leaves a stale lock behind.
GUI_INSTANCE_LOCK_ENV = "HARNESS_GUI_INSTANCE_LOCK"


class GuiInstanceAlreadyRunning(osal.OsalError):
    """Raised when a second GUI instance tries to start while one holds the guard."""


def gui_instance_lock_path():
    """Where the single-instance guard lock file lives (overridable for tests)."""
    override = os.environ.get(GUI_INSTANCE_LOCK_ENV, "").strip()
    if override:
        return Path(override)
    return Path.home() / ".harness" / "gui-server.lock"


def acquire_gui_instance_lock(lock_path=None):
    """Acquire the single-instance guard. Return an fd; raise on contention.

    The lock is OS-level (``osal.acquire_file_lock``), so it is released
    automatically when the holding process exits -- even on a crash. The
    holder's pid and start time are recorded for diagnostics.
    """
    path = Path(lock_path) if lock_path is not None else gui_instance_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = osal.acquire_file_lock(path)
    except osal.OsalError as exc:
        raise GuiInstanceAlreadyRunning(
            f"GUI instance lock already held ({path}): {exc}") from exc
    try:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        stamp = f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
        os.write(fd, stamp.encode("utf-8"))
        os.fsync(fd)
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        pass
    return fd


def release_gui_instance_lock(fd):
    """Release a guard acquired by :func:`acquire_gui_instance_lock`.

    Idempotent: a ``None`` (or already-closed) fd is a no-op.
    """
    if fd is None:
        return
    try:
        osal.release_file_lock(fd)
    except (OSError, ValueError):
        try:
            os.close(fd)
        except OSError:
            pass


class GuiInstanceGuard:
    """Context manager wrapping the single-instance guard."""

    def __init__(self, lock_path=None):
        self.lock_path = lock_path
        self.fd = None

    def acquire(self):
        self.fd = acquire_gui_instance_lock(self.lock_path)
        return self

    def release(self):
        release_gui_instance_lock(self.fd)
        self.fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="harness serve",
        description="Local web UI + JSON API over the harness core (loopback).")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (default and recommended: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=ui_port(),
                    help="loopback UI port (default: %(default)s; "
                         "HARNESS_UI_PORT sets it for every entrypoint)")
    ap.add_argument("--auth-token", default=os.environ.get("HARNESS_UI_AUTH_TOKEN"),
                    help="add a session token; the persistent owner shortcut remains valid")
    ap.add_argument("--open", action="store_true",
                    help="open the tokenized UI in the default browser")
    ap.add_argument("--log-file", default=None,
                    help="request log this process owns (default: "
                         "~/.harness/logs/serve.log; the process writes its "
                         "bufsize-free append record plus a startup marker)")
    opts = ap.parse_args(argv)
    if opts.host not in ("127.0.0.1", "localhost", "::1"):
        print("[FATAL] the UI server binds loopback only; pass 127.0.0.1, "
              "localhost, or ::1", file=sys.stderr)
        sys.exit(1)
    # Single-instance guard: only one GUI server may run at a time, so two
    # concurrent launches cannot both drive watchers/drivers.
    _gui_instance_fd = None
    try:
        _gui_instance_fd = acquire_gui_instance_lock()
    except (osal.OsalError, RuntimeError, OSError) as exc:
        print(f"[FATAL] another Harness GUI instance is already running "
              f"({exc}); refusing to start", file=sys.stderr)
        sys.exit(1)
    try:
        owner_token = load_or_create_ui_token()
    except OSError as exc:
        if _gui_instance_fd is not None:
            release_gui_instance_lock(_gui_instance_fd)
        print("[FATAL] Cannot persist the Harness owner credential; refusing "
              f"to start so recovery remains possible: {exc}", file=sys.stderr)
        sys.exit(1)
    auth_token = opts.auth_token or owner_token
    from .serve_log import default_log_path

    log_path = opts.log_file or default_log_path()
    httpd = make_server(opts.host, opts.port, auth_token=auth_token,
                        owner_token=owner_token, log_path=log_path,
                        history_dir=get_default_history_dir())
    host, port = httpd.server_address[:2]
    url = f"http://{host}:{port}/"
    try:
        shortcut = write_ui_handoff(url=url, token=owner_token, identity=httpd.watch_identity)
    except OSError as exc:
        httpd.ui.uninstall_event_sink()
        httpd.server_close()
        if _gui_instance_fd is not None:
            release_gui_instance_lock(_gui_instance_fd)
        print("[FATAL] Cannot save the user recovery shortcut; refusing to "
              f"start without it: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"[OK] harness UI serving at {url} (token-protected; Ctrl-C to stop)",
          file=sys.stderr)
    ident = httpd.identity or {}
    print(f"[OK] serving harness {ident.get('version')} at commit "
          f"{ident.get('commit')}", file=sys.stderr)
    print(f"[OK] user recovery shortcut saved at {shortcut}",
          file=sys.stderr)
    if httpd.serve_log is not None:
        print(f"[OK] request log: {httpd.serve_log.path}", file=sys.stderr)
    if opts.open:
        osal.open_url(url + "#" + owner_token)
    else:
        print("[OK] use `harness serve --open` or `harness desktop` to open an authenticated UI",
              file=sys.stderr)
    sweeper = _start_ledger_health()
    # Automatic direct-backend catalog refresh (catalog_refresh): TTL-
    # gated, best-effort -- a stale cache pulls each keyed backend's
    # /models feed once so new provider-priced $0 models join the free
    # ladder without a code change; any failure leaves the committed
    # catalog behavior untouched and never blocks serving.
    from .catalog_refresh import refresh_catalogs_best_effort
    refresh_catalogs_best_effort()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[interrupted] UI server stopped", file=sys.stderr)
    finally:
        if sweeper is not None:
            sweeper.stop()
        # #1192: make_server wires ServiceControl (which closes over httpd's
        # shutdown); close the listener and request log before returning so
        # the socket is not left for finalization.
        httpd.service_control = None
        httpd.server_close()
        if _gui_instance_fd is not None:
            release_gui_instance_lock(_gui_instance_fd)


if __name__ == "__main__":
    main()
