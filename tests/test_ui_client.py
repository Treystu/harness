"""Tests for the authenticated local UI status client and shortcut reader."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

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
        self.assertEqual(status.get("version"), "0.5.1")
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
        self.assertEqual(payload["version"], "0.5.1")
        self.assertNotIn(OWNER_TOKEN, out.getvalue())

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
