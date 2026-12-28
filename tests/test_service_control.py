"""#1192: web GUI service controls at parity with the Windows status tray.

The status tray (scripts/windows_harness_service.ps1) can start, stop and
restart the local Harness service and shows its status rows. The web GUI had
no such surface. These tests pin the cure:

* harness/service_control.py: status rows with the tray's freshness rule
  (a stale supervisor state must not show a green MCP row), the control.json
  request the supervisor consumes, and the no-supervisor path (own shutdown and
  a detached relaunch);
* harness/server.py: authenticated GET /api/service/status and POST
  /api/service/{start,stop,restart} (401 anonymous, 200 authenticated);
* harness/ui/index.html + harness/ui/app.js: the web GUI exposes the same
  start/stop/restart controls and status rows;
* scripts/windows_harness_service.ps1: consumes the web control request.
"""
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from harness import service_control as sc
from harness.server import make_server

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "service-control-test-token"


def _iso(offset_seconds=0):
    stamp = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return stamp.isoformat()


def _write_json(path, payload, *, bom=False):
    encoding = "utf-8-sig" if bom else "utf-8"
    with open(path, "w", encoding=encoding) as handle:
        json.dump(payload, handle)
    return path


def _fresh_state(**overrides):
    payload = {
        "updated_at": _iso(),
        "mcp_ok": True,
        "mcp_tools": 12,
        "served_commit": "deadbeef",
        "desired_running": True,
        "supervisor_pid": 4321,
        "task": "Harness-Gui-Supervisor",
    }
    payload.update(overrides)
    return payload


class _Server:
    """One ephemeral loopback server with an authenticated call helper."""

    def __init__(self, testcase):
        self.httpd = make_server("127.0.0.1", 0, auth_token=TOKEN)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()
        self._closed = False
        testcase.addCleanup(self.close)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, method, path, body=None, token=TOKEN):
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Host": "127.0.0.1"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Harness-Auth"] = token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
        finally:
            conn.close()
        try:
            parsed = json.loads(data or b"{}")
        except ValueError:
            parsed = {"raw": data.decode("utf-8", "replace")}
        return status, parsed


class _StubController:
    def __init__(self):
        self.calls = []

    def status(self):
        return {
            "running": True, "gui": True, "mcp": False, "tools": 0,
            "cli": True, "supervisor": False, "desired_running": None,
            "state_fresh": False, "commit": "abc123", "port": 8767,
            "address": "127.0.0.1:8767",
            "controls": ["status", "start", "stop", "restart"],
        }

    def _reply(self, action):
        self.calls.append(action)
        return {"ok": True, "action": action, "via": "self",
                "status": self.status()}

    def start(self):
        return self._reply("start")

    def stop(self):
        return self._reply("stop")

    def restart(self):
        return self._reply("restart")


class _BrokenController(_StubController):
    def stop(self):
        raise sc.ServiceControlError("this server has no shutdown control")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = os.path.join(self.temp.name, "state.json")

    def _snap(self, *, probe=True, cli=True):
        return sc.snapshot("127.0.0.1", 8767, state_file=self.state,
                           probe=lambda port, host: probe, cli=cli)

    def test_status_rows_match_the_tray_snapshot(self):
        _write_json(self.state, _fresh_state())
        snap = self._snap(probe=True, cli=True)
        self.assertTrue(snap["running"])
        self.assertTrue(snap["gui"])
        self.assertTrue(snap["mcp"])
        self.assertEqual(snap["tools"], 12)
        self.assertTrue(snap["cli"])
        self.assertTrue(snap["supervisor"])
        self.assertTrue(snap["desired_running"])
        self.assertTrue(snap["state_fresh"])
        self.assertEqual(snap["commit"], "deadbeef")
        self.assertEqual(snap["port"], 8767)
        self.assertEqual(snap["address"], "127.0.0.1:8767")
        self.assertEqual(snap["controls"],
                         ["status", "start", "stop", "restart"])

    def test_stale_state_cannot_report_a_green_mcp_row(self):
        _write_json(self.state, _fresh_state(
            updated_at=_iso(-300), mcp_ok=True, mcp_tools=33))
        snap = self._snap(probe=True)
        self.assertFalse(snap["state_fresh"])
        self.assertFalse(snap["mcp"])
        self.assertEqual(snap["tools"], 0)
        self.assertFalse(snap["supervisor"])
        self.assertIsNone(snap["desired_running"])

    def test_stopped_port_reports_harness_stopped(self):
        _write_json(self.state, _fresh_state())
        snap = self._snap(probe=False)
        self.assertFalse(snap["running"])
        self.assertFalse(snap["gui"])
        self.assertFalse(snap["mcp"])
        self.assertEqual(snap["tools"], 0)
        self.assertEqual(snap["commit"], "")

    def test_missing_or_corrupt_state_is_not_an_error(self):
        snap = self._snap(probe=False)
        self.assertFalse(snap["state_fresh"])
        self.assertFalse(snap["mcp"])
        with open(self.state, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertIsNone(sc.read_supervisor_state(self.state))
        self.assertFalse(self._snap(probe=False)["state_fresh"])

    def test_powershell_bom_state_file_is_read(self):
        _write_json(self.state, _fresh_state(), bom=True)
        self.assertTrue(self._snap(probe=True)["state_fresh"])

    def test_cli_row_is_reported_from_the_seam(self):
        self.assertFalse(self._snap(probe=False, cli=False)["cli"])


class ControlRequestFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.control = os.path.join(self.temp.name, "control.json")

    def test_requests_are_sequenced_and_identify_the_web_source(self):
        first = sc.write_control_request("stop", control_file=self.control)
        self.assertEqual(first["action"], "stop")
        self.assertEqual(first["source"], "web")
        self.assertEqual(first["seq"], 1)
        self.assertTrue(first["requested_at"].endswith("Z"))
        second = sc.write_control_request("restart", control_file=self.control)
        self.assertEqual(second["seq"], 2)
        with open(self.control, encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(stored["action"], "restart")
        self.assertEqual(stored["seq"], 2)

    def test_unknown_action_is_refused(self):
        with self.assertRaises(ValueError):
            sc.write_control_request("exit", control_file=self.control)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = os.path.join(self.temp.name, "state.json")
        self.control = os.path.join(self.temp.name, "control.json")
        self.events = []

    def _controller(self, *, supervisor, running=True):
        if supervisor:
            _write_json(self.state, _fresh_state())
        return sc.ServiceControl(
            host="127.0.0.1", port=8767,
            shutdown=lambda: self.events.append("shutdown"),
            relaunch=lambda host, port, log_path=None: self.events.append(
                ("relaunch", host, port)),
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: running,
            schedule=lambda fn: (self.events.append("scheduled"), fn()),
            cli=True)

    def _control_file(self):
        with open(self.control, encoding="utf-8") as handle:
            return json.load(handle)

    def test_stop_with_supervisor_delegates_to_the_control_file(self):
        result = self._controller(supervisor=True).stop()
        self.assertTrue(result["ok"])
        self.assertEqual(result["via"], "supervisor")
        self.assertEqual(self._control_file()["action"], "stop")
        self.assertNotIn("shutdown", self.events)

    def test_restart_with_supervisor_delegates_to_the_control_file(self):
        result = self._controller(supervisor=True).restart()
        self.assertEqual(result["via"], "supervisor")
        self.assertEqual(self._control_file()["action"], "restart")
        self.assertNotIn("shutdown", self.events)

    def test_start_with_supervisor_reasserts_desired_running(self):
        result = self._controller(supervisor=True).start()
        self.assertTrue(result["already_running"])
        self.assertEqual(result["via"], "supervisor")
        self.assertEqual(self._control_file()["action"], "start")

    def test_stop_without_supervisor_shuts_this_server_down(self):
        result = self._controller(supervisor=False).stop()
        self.assertEqual(result["via"], "self")
        self.assertEqual(self.events, ["scheduled", "shutdown"])
        self.assertFalse(os.path.exists(self.control))

    def test_restart_without_supervisor_shuts_down_then_relaunches(self):
        result = self._controller(supervisor=False).restart()
        self.assertEqual(result["via"], "self")
        self.assertEqual(self.events,
                         ["scheduled", "shutdown",
                          ("relaunch", "127.0.0.1", 8767)])

    def test_start_without_supervisor_is_a_no_op_when_running(self):
        result = self._controller(supervisor=False, running=True).start()
        self.assertTrue(result["already_running"])
        self.assertEqual(result["via"], "self")
        self.assertEqual(self.events, [])

    def test_start_without_supervisor_relaunches_when_down(self):
        result = self._controller(supervisor=False, running=False).start()
        self.assertFalse(result["already_running"])
        self.assertEqual(self.events, [("relaunch", "127.0.0.1", 8767)])

    def test_stale_supervisor_state_uses_the_self_path(self):
        _write_json(self.state, _fresh_state(updated_at=_iso(-600)))
        result = self._controller(supervisor=False).stop()
        self.assertEqual(result["via"], "self")
        self.assertEqual(self.events, ["scheduled", "shutdown"])
        self.assertFalse(os.path.exists(self.control))

    def test_missing_shutdown_control_is_a_named_error(self):
        control = sc.ServiceControl(host="127.0.0.1", port=8767,
                                    state_file=self.state,
                                    control_file=self.control,
                                    probe=lambda port, host: True, cli=True)
        with self.assertRaises(sc.ServiceControlError):
            control.stop()


class ServiceRouteTests(unittest.TestCase):
    def setUp(self):
        self.server = _Server(self)
        self.controller = _StubController()
        self.server.httpd.service_control = self.controller

    def test_status_route_requires_the_owner_credential(self):
        code, payload = self.server.call("GET", "/api/service/status",
                                         token=None)
        self.assertEqual(code, 401, payload)

    def test_status_route_returns_the_tray_parity_rows(self):
        code, payload = self.server.call("GET", "/api/service/status")
        self.assertEqual(code, 200, payload)
        for key in ("running", "gui", "mcp", "tools", "cli", "supervisor",
                    "state_fresh", "commit", "address", "controls"):
            self.assertIn(key, payload)
        for action in ("start", "stop", "restart"):
            self.assertIn(action, payload["controls"])

    def test_actions_require_the_owner_credential(self):
        for action in ("start", "stop", "restart"):
            with self.subTest(action=action):
                code, payload = self.server.call(
                    "POST", f"/api/service/{action}", body={}, token=None)
                self.assertEqual(code, 401, payload)
        self.assertEqual(self.controller.calls, [])

    def test_post_actions_call_the_matching_controller_method(self):
        for action in ("start", "stop", "restart"):
            with self.subTest(action=action):
                code, payload = self.server.call(
                    "POST", f"/api/service/{action}", body={})
                self.assertEqual(code, 200, payload)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["action"], action)
        self.assertEqual(self.controller.calls, ["start", "stop", "restart"])

    def test_unknown_service_path_and_wrong_method_are_404(self):
        code, _ = self.server.call("POST", "/api/service/exit", body={})
        self.assertEqual(code, 404)
        code, _ = self.server.call("GET", "/api/service/stop")
        self.assertEqual(code, 404)

    def test_controller_error_answers_503(self):
        self.server.httpd.service_control = _BrokenController()
        code, payload = self.server.call("POST", "/api/service/stop", body={})
        self.assertEqual(code, 503, payload)
        self.assertIn("shutdown", payload.get("error", ""))

    def test_served_shell_exposes_the_service_control(self):
        code, payload = self.server.call("GET", "/", token=None)
        self.assertEqual(code, 200)
        self.assertIn("btn-service-toggle", payload.get("raw", ""))

    def test_make_server_attaches_a_service_controller(self):
        httpd = make_server("127.0.0.1", 0, auth_token=TOKEN)
        self.addCleanup(httpd.server_close)
        control = httpd.service_control
        self.assertIsInstance(control, sc.ServiceControl)
        for name in ("status", "start", "stop", "restart"):
            self.assertTrue(callable(getattr(control, name, None)), name)


class LiveServiceControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = os.path.join(self.temp.name, "state.json")
        self.control = os.path.join(self.temp.name, "control.json")

    def test_stop_without_supervisor_shuts_this_server_down(self):
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True)
        code, payload = server.call("POST", "/api/service/stop", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["action"], "stop")
        self.assertEqual(payload["via"], "self")
        server.thread.join(timeout=5)
        self.assertFalse(server.thread.is_alive(),
                         "stop did not shut the server down")

    def test_restart_with_fresh_supervisor_writes_the_control_request(self):
        _write_json(self.state, _fresh_state())
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            relaunch=lambda host, port, log_path=None: None,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True)
        code, payload = server.call("POST", "/api/service/restart", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["via"], "supervisor")
        self.assertTrue(server.thread.is_alive())
        with open(self.control, encoding="utf-8") as handle:
            request = json.load(handle)
        self.assertEqual(request["action"], "restart")
        self.assertEqual(request["seq"], 1)
        self.assertEqual(request["source"], "web")


class WebSurfaceTests(unittest.TestCase):
    def test_header_has_service_control_and_status_rows(self):
        html = (ROOT / "harness" / "ui" / "index.html").read_text(
            encoding="utf-8")
        for marker in ('id="btn-service-toggle"', 'id="service-popover"',
                       'id="service-start"', 'id="service-stop"',
                       'id="service-restart"', 'id="service-state"',
                       'id="service-address"', 'id="service-gui"',
                       'id="service-mcp"', 'id="service-cli"',
                       'id="service-supervisor"'):
            self.assertIn(marker, html, marker)

    def test_app_js_calls_the_service_routes(self):
        js = (ROOT / "harness" / "ui" / "app.js").read_text(encoding="utf-8")
        for route in ("/api/service/status", "/api/service/start",
                      "/api/service/stop", "/api/service/restart"):
            self.assertIn(route, js, route)
        self.assertIn("setupServiceControls", js)
        self.assertIn('act("start")', js)
        self.assertIn('act("stop")', js)
        self.assertIn('act("restart")', js)


class SupervisorControlChannelTests(unittest.TestCase):
    def test_supervisor_consumes_web_control_requests(self):
        script = (ROOT / "scripts" / "windows_harness_service.ps1").read_text(
            encoding="utf-8")
        for marker in ("control.json", "Invoke-ControlRequest",
                       "CONTROL action=", "'web_start'", "'web_stop'",
                       "'web_restart'", "control_seq"):
            self.assertIn(marker, script, marker)


if __name__ == "__main__":
    unittest.main()
