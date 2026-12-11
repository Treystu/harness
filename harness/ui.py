"""harness desktop: the pywebview shell around the harness web UI.

Phase 2 parity guarantee: the desktop app IS the web app. It launches
:hfunc:`harness.server.make_server` on a loopback port (auth token by
default, since a desktop window is an unshared context) and opens a native
window pointed at it. 100% of the UI work is reused; the shell adds only:

- a native window (no browser chrome) via pywebview when installed
- an automatic fallback to the system browser when pywebview is absent
  (``pip install sovereign-harness[desktop]`` for the native shell)

The server is the same one ``harness serve`` runs; the desktop shell owns
no endpoints and no policy.
"""
import argparse
import os
import sys
import threading

from . import osal
from .config import ui_port
from .server import (acquire_gui_instance_lock, make_server,
                     release_gui_instance_lock)
from .ui_auth import load_or_create_ui_token, write_ui_handoff


def _open_window(url, token):
    """Try pywebview; fall back to the system browser. Returns the mode."""
    try:
        import webview  # optional: sovereign-harness[desktop]
    except ImportError:
        osal.open_url(url + "#" + token)
        return "browser"
    # A desktop window is an unshared context; the token rides the URL
    # fragment so it is visible to the page but never sent to the network.
    webview.create_window("Harness", url + "#" + token, width=1280, height=860)
    webview.start()
    return "webview"


def main(argv=None, *, prog="harness-desktop"):
    ap = argparse.ArgumentParser(
        prog=prog,
        description="Native desktop window over the harness web UI (loopback).")
    ap.add_argument("--host", default="127.0.0.1")
    # #655: the desktop shell runs the same server, so it takes the same one
    # default (harness.config.ui_port) instead of a third stale number.
    ap.add_argument("--port", type=int, default=ui_port(),
                    help="loopback UI port (default: %(default)s; "
                         "HARNESS_UI_PORT sets it for every entrypoint)")
    ap.add_argument("--auth-token", default=None,
                    help="extra session token; persistent owner recovery stays valid")
    ap.add_argument("--browser", action="store_true",
                    help="skip the pywebview window and open the browser")
    ap.add_argument("--log-file", default=None,
                    help="request log this process owns (default: "
                         "~/.harness/logs/serve.log)")
    opts = ap.parse_args(argv)
    if opts.host not in ("127.0.0.1", "localhost", "::1"):
        print("[FATAL] loopback bind only", file=sys.stderr)
        sys.exit(1)
    # Single-instance guard: desktop and `serve` share one lock.
    _gui_instance_fd = None
    try:
        _gui_instance_fd = acquire_gui_instance_lock()
    except Exception as exc:  # noqa: BLE001 - fail loudly, never two holders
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
    token = opts.auth_token or os.environ.get("HARNESS_UI_AUTH_TOKEN") or owner_token
    from .serve_log import default_log_path

    httpd = make_server(opts.host, opts.port, auth_token=token,
                        owner_token=owner_token,
                        log_path=opts.log_file or default_log_path())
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
    import atexit
    atexit.register(release_gui_instance_lock, _gui_instance_fd)
    print(f"[OK] harness desktop at {url} (token-protected)", file=sys.stderr)
    print(f"[OK] user recovery shortcut saved at {shortcut}",
          file=sys.stderr)

    # The server must be serving before the window opens.
    t = threading.Thread(target=httpd.serve_forever,
                         name="harness-ui-server", daemon=True)
    t.start()
    mode = "browser" if opts.browser else None
    if mode is None:
        mode = _open_window(url, owner_token)
    else:
        osal.open_url(url + "#" + owner_token)
    if mode == "browser":
        # No pywebview: keep the server in the foreground so the process
        # has a lifecycle (Ctrl-C stops it).
        print("[OK] browser mode; Ctrl-C to stop the server", file=sys.stderr)
        try:
            t.join()
        except KeyboardInterrupt:
            print("\n[interrupted] UI server stopped", file=sys.stderr)
    if _gui_instance_fd is not None:
        release_gui_instance_lock(_gui_instance_fd)


if __name__ == "__main__":
    main()
