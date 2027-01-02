"""Tests for the authenticated local UI status client and shortcut reader."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import harness
from harness import cli, ui_client
from harness.errors import HarnessError
from harness.server import make_server


OWNER_TOKEN = "owner-token-for-ui-client-tests-0123456789"


class ShortcutReaderTests(unittest.TestCase):
    def test_windows_internet_shortcut_returns_its_url_with_fragment(self):
        with tempfile.TemporaryDirectory() as temp:
            shortcut = Path(temp) / "gui-open.url"
            shortcut.write_text(
                "[InternetShortcut]\r\nURL=http://127.0.0.1:8765/#dummy-token\r\n",
                encoding="utf-8",
            )
            url = ui_client.read_shortcut_url(temp)
        self.assertEqual(url, "http://127.0.0.1:8765/#dummy-token")

    def test_shortcut_must_target_loopback_http(self):
        with tempfile.TemporaryDirectory() as temp:
            shortcut = Path(temp) / "gui-open.url"
            shortcut.write_text(
                "[InternetShortcut]\nURL=http://example.com/#dummy-token\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(HarnessError, "loopback"):
                ui_client.read_shortcut_url(temp)

    def test_missing_shortcut_is_a_named_recovery_error(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(HarnessError, "gui-open.url"):
                ui_client.read_shortcut_url(temp)

    def test_owner_token_falls_back_to_shortcut_fragment(self):
        with tempfile.TemporaryDirectory() as temp:
            shortcut = Path(temp) / "gui-open.url"
            shortcut.write_text(
                "[InternetShortcut]\nURL=http://127.0.0.1:8765/#dummy-token\n",
                encoding="utf-8",
            )
            self.assertEqual(ui_client.read_owner_token(temp), "dummy-token")

    def test_shortcut_token_prefix_and_malformed_fragment(self):
        with tempfile.TemporaryDirectory() as temp:
            shortcut = Path(temp) / "gui-open.url"
            shortcut.write_text(
                "[InternetShortcut]\nURL=http://127.0.0.1:8765/#token=dummy-token\n",
                encoding="utf-8",
            )
            self.assertEqual(ui_client.read_owner_token(temp), "dummy-token")
        self.assertEqual(
            ui_client._shortcut_token("http://127.0.0.1:8765/#/ignored"), "")
        with mock.patch("harness.ui_client.urllib.parse.unquote",
                        side_effect=ValueError("bad escape")):
            self.assertEqual(
                ui_client._shortcut_token("http://127.0.0.1:8765/#abc"), "")

    def test_shortcut_symlink_and_missing_url_line_are_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            shortcut = Path(temp) / "gui-open.url"
            shortcut.write_text("[InternetShortcut]\n", encoding="utf-8")
            with self.assertRaisesRegex(HarnessError, "no URL="):
                ui_client.read_shortcut_url(temp)
            with mock.patch("harness.ui_client.os.path.islink", return_value=True):
                with self.assertRaisesRegex(HarnessError, "symlinked"):
                    ui_client.read_shortcut_url(temp)


class AuthenticatedStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = Path(self.temp.name) / "config"
        self.cfg.mkdir()
        (self.cfg / "desktop_token").write_text(OWNER_TOKEN, encoding="utf-8")
        self.httpd = make_server(
            "127.0.0.1", 0,
            auth_token="session-token",
            owner_token=OWNER_TOKEN,
            history_dir=self.temp.name,
            backend_probe=lambda: {"status": "OK", "detail": "test backend"},
        )
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        from harness import events as _events

        _events.remove_sink(self.httpd.ui._on_event)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=60)

    def test_fetch_status_authenticates_with_saved_owner_token(self):
        status = ui_client.fetch_status(port=self.port, config_dir=self.cfg)
        self.assertEqual(status.get("status"), "ok")
        self.assertTrue(status.get("auth_required"))
        self.assertEqual(status.get("version"), harness.__version__)
        self.assertIn("commit", status)

    def test_missing_owner_credential_explains_supported_recovery(self):
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(HarnessError, "gui-open.url"):
            ui_client.fetch_status(port=self.port, config_dir=empty)

    def test_refused_credential_raises_without_echoing_secret(self):
        wrong = "wrong-owner-secret-value-do-not-echo"
        (self.cfg / "desktop_token").write_text(wrong, encoding="utf-8")
        with self.assertRaises(HarnessError) as raised:
            ui_client.fetch_status(port=self.port, config_dir=self.cfg)
        message = str(raised.exception)
        self.assertIn("401", message)
        self.assertNotIn(wrong, message)

    def test_cli_outputs_authenticated_status_without_owner_secret(self):
        env = {k: v for k, v in os.environ.items() if k != "HARNESS_UI_PORT"}
        env["HARNESS_CONFIG_DIR"] = str(self.cfg)
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out):
            code = cli.main(["ui-status", "--port", str(self.port)])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["url"], f"http://127.0.0.1:{self.port}/")
        self.assertEqual(payload["version"], harness.__version__)
        self.assertNotIn(OWNER_TOKEN, out.getvalue())

    def test_host_and_port_validation(self):
        with mock.patch.dict(os.environ, {"HARNESS_UI_PORT": "8765"}):
            self.assertEqual(
                ui_client._base_url("127.0.0.1", None), "http://127.0.0.1:8765/")
        with self.assertRaisesRegex(HarnessError, "loopback"):
            ui_client.fetch_status(host="example.com", port=self.port,
                                   config_dir=self.cfg)
        for invalid in (0, 65536, True, "8765"):
            with self.assertRaisesRegex(HarnessError, "port"):
                ui_client._base_url("127.0.0.1", invalid)

    def test_http_error_variants_are_named_without_secrets(self):
        class _UnreadableBody(urllib.error.HTTPError):
            def read(self, *args, **kwargs):
                raise OSError("body already gone")

        url = f"http://127.0.0.1:{self.port}/api/status"
        for error, expected in (
            (_UnreadableBody(url, 503, "down", None, None), "HTTP 503"),
            (urllib.error.HTTPError(url, 500, "boom", None, io.BytesIO(b"bad")),
             "HTTP 500"),
        ):
            with mock.patch.object(ui_client._OPENER, "open",
                                   side_effect=error):
                with self.assertRaisesRegex(HarnessError, expected) as raised:
                    ui_client.fetch_status(port=self.port, config_dir=self.cfg)
            self.assertNotIn(OWNER_TOKEN, str(raised.exception))

    def test_http_error_close_failure_never_masks_named_error(self):
        class _CloseRaises(urllib.error.HTTPError):
            def close(self):
                raise KeyError("file")

        url = f"http://127.0.0.1:{self.port}/api/status"
        for error in (
            _CloseRaises(url, 503, "down", None, None),
            _CloseRaises(url, 503, "down", None, io.BytesIO(b"bad")),
        ):
            with mock.patch.object(ui_client._OPENER, "open",
                                   side_effect=error):
                with self.assertRaisesRegex(HarnessError, "HTTP 503") as raised:
                    ui_client.fetch_status(port=self.port, config_dir=self.cfg)
            message = str(raised.exception)
            self.assertIn("HTTP 503", message)
            self.assertNotIn(OWNER_TOKEN, message)
            self.assertNotIn("KeyError", message)

    def test_connection_error_and_invalid_payload_are_rejected(self):
        with mock.patch.object(ui_client._OPENER, "open",
                               side_effect=OSError("socket failed")):
            with self.assertRaisesRegex(HarnessError, "not reachable"):
                ui_client.fetch_status(port=self.port, config_dir=self.cfg)

        class _Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, _size):
                return self.body

        for body, expected in ((b"not json", "non-JSON"), (b"[]", "unexpected")):
            with mock.patch.object(ui_client._OPENER, "open",
                                   return_value=_Response(body)):
                with self.assertRaisesRegex(HarnessError, expected):
                    ui_client.fetch_status(port=self.port, config_dir=self.cfg)

    def test_redirects_are_refused_without_forwarding_the_owner_token(self):
        seen = []

        class _TargetHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("X-Harness-Auth"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        target = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        target_url = f"http://127.0.0.1:{target.server_address[1]}/api/status"

        class _RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target_url)
                self.end_headers()

            def log_message(self, *args):
                pass

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        threads = []
        for server in (target, redirect):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)

            def _stop(server=server, thread=thread):
                server.shutdown()
                server.server_close()
                thread.join(timeout=10)

            self.addCleanup(_stop)

        with self.assertRaisesRegex(HarnessError, "HTTP 302") as raised:
            ui_client.fetch_status(port=redirect.server_address[1],
                                   config_dir=self.cfg)
        self.assertNotIn(OWNER_TOKEN, str(raised.exception))
        self.assertEqual(seen, [])

    def test_cli_returns_nonzero_when_server_is_down(self):
        # Reserve and release a loopback port so nothing is listening there.
        import socket

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = {k: v for k, v in os.environ.items() if k != "HARNESS_UI_PORT"}
        env["HARNESS_CONFIG_DIR"] = str(self.cfg)
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stderr(err):
            code = ui_client.run_cli(["--port", str(port)])
        self.assertEqual(code, 1)
        self.assertIn("not reachable", err.getvalue())
        self.assertNotIn(OWNER_TOKEN, err.getvalue())


if __name__ == "__main__":
    unittest.main()
