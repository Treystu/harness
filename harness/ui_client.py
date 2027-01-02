"""Authenticated local read of the Harness UI status.

The UI server protects every ``/api/*`` route with the persistent owner
credential in ``desktop_token`` (or the private ``gui-open.url`` fragment).
This module resolves that credential locally, sends it as ``X-Harness-Auth``
to loopback only, and never prints or returns the credential.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from .config import ui_port
from .errors import HarnessError
from .paths import get_config_dir
from .ui_auth import read_ui_token

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the owner credential never leaves loopback."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _check_host(host):
    value = str(host or "").strip().lower()
    if value not in _LOOPBACK_HOSTS:
        raise HarnessError(
            "local UI host must be loopback (127.0.0.1, localhost, or ::1)")
    return value


def _base_url(host, port):
    host = _check_host(host)
    if port is None:
        port = ui_port()
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise HarnessError("UI port must be between 1 and 65535")
    display = "[{}]".format(host) if ":" in host else host
    return "http://{}:{}/".format(display, port)


def read_shortcut_url(config_dir=None):
    """Return the loopback URL stored in ``gui-open.url``.

    The file is a Windows Internet Shortcut (``[InternetShortcut]`` plus a
    ``URL=`` line). Only a loopback http(s) URL is accepted: the tray and CLI
    must never hand a tampered shortcut to the browser.
    """
    config_dir = config_dir or get_config_dir()
    path = os.path.join(config_dir, "gui-open.url")
    if os.path.islink(path):
        raise HarnessError(
            "refusing to read symlinked recovery shortcut: {}".format(path))
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        raise HarnessError(
            "No gui-open.url recovery shortcut found in {}; start Harness with "
            "`harness serve --open` to write it.".format(config_dir)) from None
    url = ""
    for line in lines:
        stripped = line.strip()
        if stripped.upper().startswith("URL="):
            url = stripped[4:].strip()
            break
    if not url:
        raise HarnessError(
            "{} has no URL= line; start Harness with `harness serve --open` "
            "to refresh it.".format(path))
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.hostname.lower() not in _LOOPBACK_HOSTS
            or parsed.username or parsed.password):
        raise HarnessError(
            "{} must contain a loopback http(s) URL; refusing to open it".format(path))
    return url


def _shortcut_token(url):
    fragment = urllib.parse.urlsplit(url).fragment
    if fragment.startswith("token="):
        fragment = fragment[len("token="):]
    try:
        fragment = urllib.parse.unquote(fragment)
    except Exception:
        return ""
    return fragment if fragment and not fragment.startswith("/") else ""


def read_owner_token(config_dir=None):
    """Return the saved owner credential, or ``""`` when none is available."""
    config_dir = config_dir or get_config_dir()
    token = read_ui_token(os.path.join(config_dir, "desktop_token"))
    if token:
        return token
    try:
        return _shortcut_token(read_shortcut_url(config_dir))
    except HarnessError:
        return ""


def fetch_status(*, host="127.0.0.1", port=None, config_dir=None, timeout=20.0):
    """Read ``GET /api/status`` with the saved owner credential.

    The token is sent in ``X-Harness-Auth`` to loopback only. Errors name the
    recovery step and never include the token value.
    """
    host = _check_host(host)
    base = _base_url(host, port)
    token = read_owner_token(config_dir)
    if not token:
        raise HarnessError(
            "No saved Harness owner credential was found. Open gui-open.url in "
            "your Harness config folder, or run `harness serve --open`, then retry.")
    request = urllib.request.Request(
        base + "api/status",
        method="GET",
        headers={"X-Harness-Auth": token, "Accept": "application/json"},
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(1024 * 1024)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.read(512)
        except Exception:
            pass
        try:
            exc.close()
        except Exception:
            pass
        if code == 401:
            raise HarnessError(
                "Harness UI at {} returned 401 (not connected). Open gui-open.url "
                "or run `harness serve --open` to refresh the owner credential, "
                "then retry.".format(base)) from None
        raise HarnessError(
            "Harness UI at {} returned HTTP {}.".format(base, code)) from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise HarnessError(
            "Harness UI at {} is not reachable ({}). Start it with "
            "`harness serve --open` or start the local service, then retry.".format(
                base, reason)) from None
    except OSError as exc:
        raise HarnessError(
            "Harness UI at {} is not reachable ({}). Start it with "
            "`harness serve --open` or start the local service, then retry.".format(
                base, exc)) from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HarnessError(
            "Harness UI at {} returned a non-JSON status response.".format(base)) from None
    if not isinstance(payload, dict):
        raise HarnessError(
            "Harness UI at {} returned an unexpected status response.".format(base))
    return payload


def status_summary(payload, base):
    """The small stdin-free summary printed by ``harness ui-status``."""
    summary = {"connected": True, "url": base}
    for key in ("status", "auth_required", "version", "commit",
                "run_count", "recovered_count"):
        if key in payload:
            summary[key] = payload[key]
    return summary


def run_cli(argv=None):
    parser = argparse.ArgumentParser(
        prog="harness ui-status",
        description="Read the local Harness UI status with the saved owner credential.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="loopback UI host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None,
                        help="UI port (default: HARNESS_UI_PORT or 8767)")
    parser.add_argument("--config-dir", default=None,
                        help="Harness config folder (default: HARNESS_CONFIG_DIR or ~/.config/harness)")
    parser.add_argument("--json", action="store_true",
                        help="print the full /api/status JSON payload")
    opts = parser.parse_args(argv)
    try:
        port = ui_port() if opts.port is None else opts.port
        base = _base_url(opts.host, port)
        payload = fetch_status(host=opts.host, port=port,
                               config_dir=opts.config_dir)
    except HarnessError as exc:
        print("[FATAL] [ui_auth] {}".format(exc), file=sys.stderr)
        return 1
    rendered = payload if opts.json else status_summary(payload, base)
    print(json.dumps(rendered, indent=2, sort_keys=True))
    return 0
