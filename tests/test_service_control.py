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
import runpy
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from harness import osal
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
            "controls": ["status", "start", "stop", "restart", "open", "exit"],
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

    def open(self):
        return self._reply("open")

    def exit(self):
        return self._reply("exit")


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
                           probe=lambda port, host: probe, cli=cli,
                           drain_directory=self.temp.name)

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
                         ["status", "start", "stop", "restart", "open", "exit"])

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

    def test_absent_corrupt_stale_and_fresh_markers_are_distinct(self):
        now = time.time()
        absent = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(absent["marker"], "absent")
        self.assertIsNone(absent["state"])
        self.assertFalse(absent["fresh"])
        self.assertEqual(self._snap(probe=False)["state_marker"], "absent")

        with open(self.state, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        corrupt = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(corrupt["marker"], "invalid")
        self.assertIsNone(corrupt["state"])
        self.assertFalse(corrupt["fresh"])
        self.assertEqual(self._snap(probe=False)["state_marker"], "invalid")

        _write_json(self.state, _fresh_state(updated_at=_iso(-300)))
        stale = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(stale["marker"], "stale")
        self.assertIsNotNone(stale["state"])
        self.assertFalse(stale["fresh"])
        self.assertEqual(self._snap(probe=False)["state_marker"], "stale")

        _write_json(self.state, _fresh_state())
        fresh = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(fresh["marker"], "fresh")
        self.assertIsNotNone(fresh["state"])
        self.assertTrue(fresh["fresh"])
        snap = self._snap(probe=False)
        self.assertEqual(snap["state_marker"], "fresh")
        self.assertTrue(snap["state_fresh"])

    def test_malformed_marker_shapes_and_drain_requests_are_rejected(self):
        now = time.time()
        with open(self.state, "w", encoding="utf-8") as handle:
            handle.write("[1, 2]")
        not_object = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(not_object["marker"], "invalid")
        self.assertIsNone(not_object["state"])

        _write_json(self.state, {"served_commit": "abc"})
        no_stamp = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(no_stamp["marker"], "invalid")
        self.assertIsNotNone(no_stamp["state"])

        _write_json(self.state, _fresh_state(updated_at=_iso(3600)))
        future = sc.read_supervisor_marker(self.state, now=now)
        self.assertEqual(future["marker"], "invalid")
        self.assertIsNotNone(future["state"])

        drain_path = sc.default_drain_path()
        self.assertTrue(drain_path.endswith(sc.DRAIN_FILENAME))
        drain_file = os.path.join(self.temp.name, sc.DRAIN_FILENAME)
        with open(drain_file, "w", encoding="utf-8") as handle:
            handle.write("[1]")
        reading = sc.read_drain_hold(self.temp.name, now=now)
        self.assertEqual(reading["state"], "unknown")
        self.assertIsNone(reading["hold"])
        self.assertIsNotNone(sc.read_drain_request(self.temp.name, now=now))
        with open(drain_file, "w", encoding="utf-8") as handle:
            handle.write('{"deadline_at": "bad", "target_pid": "x"}')
        reading = sc.read_drain_hold(self.temp.name, now=now)
        self.assertEqual(reading["state"], "unknown")
        self.assertIsNotNone(sc.read_drain_request(self.temp.name, now=now))

    def test_unresolved_drain_hold_is_reported_in_status(self):
        with open(os.path.join(self.temp.name, sc.DRAIN_FILENAME), "w",
                  encoding="utf-8") as handle:
            handle.write("{broken")
        snap = self._snap(probe=False)
        self.assertEqual(snap["drain_hold"], "unknown")
        self.assertTrue(snap["drain_unresolved"])
        os.remove(os.path.join(self.temp.name, sc.DRAIN_FILENAME))
        clear = self._snap(probe=False)
        self.assertEqual(clear["drain_hold"], "absent")
        self.assertFalse(clear["drain_unresolved"])

    def test_powershell_bom_state_file_is_read(self):
        _write_json(self.state, _fresh_state(), bom=True)
        self.assertTrue(self._snap(probe=True)["state_fresh"])

    def test_cli_row_is_reported_from_the_seam(self):
        self.assertFalse(self._snap(probe=False, cli=False)["cli"])

    def test_fresh_state_carries_the_supervisor_control_endpoint(self):
        _write_json(self.state, _fresh_state(control_port=19999))
        snap = self._snap(probe=True)
        self.assertEqual(snap["control_port"], 19999)
        self.assertEqual(snap["control_url"], "http://127.0.0.1:19999")

    def test_stale_state_never_advertises_a_control_endpoint(self):
        _write_json(self.state, _fresh_state(
            updated_at=_iso(-300), control_port=19999))
        snap = self._snap()
        self.assertIsNone(snap["control_port"])
        self.assertEqual(snap["control_url"], "")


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
            sc.write_control_request("reboot", control_file=self.control)

    def test_concurrent_writes_are_serialized_and_leave_no_temp_files(self):
        results = []
        errors = []

        def worker():
            try:
                results.append(sc.write_control_request(
                    "restart", control_file=self.control))
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertFalse(errors, errors)
        self.assertEqual(sorted(r["seq"] for r in results), list(range(1, 9)))
        leftovers = [n for n in os.listdir(self.temp.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_control_lock_retries_a_busy_os_lock(self):
        real = osal.acquire_file_lock
        calls = []

        def flaky(path):
            calls.append(path)
            if len(calls) == 1:
                raise osal.OsalError("busy")
            return real(path)

        with mock.patch.object(sc.osal, "acquire_file_lock", side_effect=flaky):
            request = sc.write_control_request("stop", control_file=self.control)
        self.assertEqual(request["seq"], 1)
        self.assertEqual(len(calls), 2)

    def test_control_lock_times_out_with_a_named_error(self):
        with mock.patch.object(sc.osal, "acquire_file_lock",
                               side_effect=osal.OsalError("busy")):
            with self.assertRaises(sc.ServiceControlError):
                with sc._control_file_lock(self.control, timeout=0):
                    pass

    def test_failed_replace_removes_the_temp_file(self):
        with mock.patch.object(sc.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                sc.write_control_request("stop", control_file=self.control)
        leftovers = [n for n in os.listdir(self.temp.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_failed_replace_survives_temp_cleanup_failure(self):
        with mock.patch.object(sc.os, "replace", side_effect=OSError("replace failed")), \
             mock.patch.object(sc.os, "unlink", side_effect=OSError("unlink failed")):
            with self.assertRaises(OSError):
                sc.write_control_request("stop", control_file=self.control)

    def test_replace_retries_while_a_reader_holds_control_json(self):
        calls = []
        real = os.replace

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) <= 2:
                raise PermissionError(13, "Access is denied")
            real(src, dst)

        with mock.patch.object(sc.os, "replace", side_effect=flaky), \
             mock.patch.object(sc.time, "sleep", return_value=None):
            request = sc.write_control_request("open", control_file=self.control)
        self.assertEqual(len(calls), 3)
        self.assertEqual(request["seq"], 1)
        with open(self.control, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["action"], "open")
        leftovers = [n for n in os.listdir(self.temp.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_replace_retry_is_bounded_and_removes_the_temp_file(self):
        with mock.patch.object(sc.os, "replace",
                               side_effect=PermissionError(13, "Access is denied")), \
             mock.patch.object(sc, "REPLACE_RETRY_SECONDS", 0.03), \
             mock.patch.object(sc, "REPLACE_RETRY_INITIAL_DELAY", 0.005):
            with self.assertRaises(PermissionError):
                sc.write_control_request("stop", control_file=self.control)
        leftovers = [n for n in os.listdir(self.temp.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertFalse(os.path.exists(self.control))

    def test_write_succeeds_while_a_reader_holds_control_json(self):
        sc.write_control_request("stop", control_file=self.control, seq=1)
        reader = open(self.control, "rb")
        outcome = {}

        def writer():
            try:
                outcome["request"] = sc.write_control_request(
                    "open", control_file=self.control)
            except Exception as exc:  # pragma: no cover - failure path
                outcome["error"] = exc

        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.05)
        reader.close()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", outcome)
        self.assertEqual(outcome["request"]["seq"], 2)
        with open(self.control, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["action"], "open")

    def test_control_lock_release_errors_do_not_fail_the_request(self):
        real = osal.release_file_lock

        def flaky(fd):
            real(fd)
            raise OSError("release failed")

        with mock.patch.object(sc.osal, "release_file_lock", side_effect=flaky):
            request = sc.write_control_request("stop", control_file=self.control)
        self.assertEqual(request["seq"], 1)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = os.path.join(self.temp.name, "state.json")
        self.control = os.path.join(self.temp.name, "control.json")
        self.events = []

    def _controller(self, *, supervisor, running=True, config_dir=None,
                    open_url=None):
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
            cli=True, config_dir=config_dir, open_url=open_url)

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

    def test_open_with_supervisor_delegates_to_the_control_file(self):
        result = self._controller(supervisor=True).open()
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "open")
        self.assertEqual(result["via"], "supervisor")
        self.assertEqual(self._control_file()["action"], "open")

    def test_open_without_supervisor_opens_the_recovery_shortcut(self):
        shortcut = os.path.join(self.temp.name, "gui-open.url")
        url = "http://127.0.0.1:8767/#secret-token"
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write(f"[InternetShortcut]\r\nURL={url}\r\n")
        opened = []
        result = self._controller(supervisor=False, running=True,
                                  config_dir=self.temp.name,
                                  open_url=lambda target: opened.append(target) or True).open()
        self.assertEqual(result["via"], "self")
        self.assertTrue(result["opened"])
        self.assertEqual(opened, [url])
        self.assertNotIn("secret-token", json.dumps(result))

    def test_open_without_supervisor_and_no_shortcut_is_a_named_error(self):
        with self.assertRaises(sc.ServiceControlError):
            self._controller(supervisor=False,
                             config_dir=self.temp.name).open()

    def test_open_that_no_browser_accepts_is_a_named_error(self):
        shortcut = os.path.join(self.temp.name, "gui-open.url")
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write("URL=http://127.0.0.1:8767/\r\n")
        with self.assertRaises(sc.ServiceControlError):
            self._controller(supervisor=False, config_dir=self.temp.name,
                             open_url=lambda target: False).open()

    def test_exit_with_supervisor_delegates_to_the_control_file(self):
        result = self._controller(supervisor=True).exit()
        self.assertEqual(result["action"], "exit")
        self.assertEqual(result["via"], "supervisor")
        self.assertEqual(self._control_file()["action"], "exit")
        self.assertNotIn("shutdown", self.events)

    def test_exit_without_supervisor_shuts_this_server_down(self):
        result = self._controller(supervisor=False).exit()
        self.assertEqual(result["via"], "self")
        self.assertEqual(self.events, ["scheduled", "shutdown"])
        self.assertFalse(os.path.exists(self.control))

    def test_exit_without_shutdown_control_is_a_named_error(self):
        control = sc.ServiceControl(host="127.0.0.1", port=8767,
                                    state_file=self.state,
                                    control_file=self.control,
                                    probe=lambda port, host: True, cli=True)
        with self.assertRaises(sc.ServiceControlError):
            control.exit()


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
        for action in ("start", "stop", "restart", "open", "exit"):
            self.assertIn(action, payload["controls"])

    def test_actions_require_the_owner_credential(self):
        for action in ("start", "stop", "restart", "open", "exit"):
            with self.subTest(action=action):
                code, payload = self.server.call(
                    "POST", f"/api/service/{action}", body={}, token=None)
                self.assertEqual(code, 401, payload)
        self.assertEqual(self.controller.calls, [])

    def test_post_actions_call_the_matching_controller_method(self):
        for action in ("start", "stop", "restart", "open", "exit"):
            with self.subTest(action=action):
                code, payload = self.server.call(
                    "POST", f"/api/service/{action}", body={})
                self.assertEqual(code, 200, payload)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["action"], action)
        self.assertEqual(self.controller.calls,
                         ["start", "stop", "restart", "open", "exit"])

    def test_unknown_service_path_and_wrong_method_are_404(self):
        code, _ = self.server.call("POST", "/api/service/reboot", body={})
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
        for name in ("status", "start", "stop", "restart", "open", "exit"):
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

    def test_open_without_supervisor_opens_the_shortcut_through_the_route(self):
        shortcut = os.path.join(self.temp.name, "gui-open.url")
        url = "http://127.0.0.1:8767/#secret-token"
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write(f"[InternetShortcut]\r\nURL={url}\r\n")
        opened = []
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True,
            config_dir=self.temp.name,
            open_url=lambda target: opened.append(target) or True)
        code, payload = server.call("POST", "/api/service/open", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["action"], "open")
        self.assertEqual(payload["via"], "self")
        self.assertEqual(opened, [url])
        self.assertNotIn("secret-token", json.dumps(payload))

    def test_open_with_fresh_supervisor_writes_the_control_request(self):
        _write_json(self.state, _fresh_state())
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True)
        code, payload = server.call("POST", "/api/service/open", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["via"], "supervisor")
        with open(self.control, encoding="utf-8") as handle:
            request = json.load(handle)
        self.assertEqual(request["action"], "open")

    def test_exit_without_supervisor_shuts_this_server_down(self):
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True)
        code, payload = server.call("POST", "/api/service/exit", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["action"], "exit")
        self.assertEqual(payload["via"], "self")
        server.thread.join(timeout=5)
        self.assertFalse(server.thread.is_alive(),
                         "exit did not shut the server down")

    def test_exit_with_fresh_supervisor_writes_the_control_request(self):
        _write_json(self.state, _fresh_state())
        server = _Server(self)
        server.httpd.service_control = sc.ServiceControl(
            host="127.0.0.1", port=server.port,
            shutdown=server.httpd.shutdown,
            state_file=self.state, control_file=self.control,
            probe=lambda port, host: True, cli=True)
        code, payload = server.call("POST", "/api/service/exit", body={})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["via"], "supervisor")
        self.assertTrue(server.thread.is_alive())
        with open(self.control, encoding="utf-8") as handle:
            request = json.load(handle)
        self.assertEqual(request["action"], "exit")


class ControlEndpointTests(unittest.TestCase):
    """The supervisor's always-on endpoint survives a stopped managed server."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.control = os.path.join(self.temp.name, "control.json")
        self.status = {
            "running": True, "gui": True, "mcp": False, "tools": 0,
            "cli": True, "supervisor": True, "desired_running": True,
            "state_fresh": True, "commit": "abc123", "port": 8767,
            "address": "127.0.0.1:8767", "control_port": None,
            "control_url": "",
            "controls": ["status", "start", "stop", "restart", "open", "exit"],
        }
        self.httpd = sc.make_control_server(
            "127.0.0.1", 0, owner_token=TOKEN,
            snapshot_fn=lambda: dict(self.status),
            control_file=self.control, managed_port=8767)
        self.port = self.httpd.control_port
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._close)

    def _close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, method, path, body=None, token=TOKEN, headers=None):
        payload = json.dumps(body).encode() if body is not None else None
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
        if token:
            hdrs["X-Harness-Auth"] = token
        hdrs.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            code = resp.status
            resp_headers = dict(resp.getheaders())
        finally:
            conn.close()
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            parsed = {"raw": raw.decode("utf-8", "replace")}
        return code, parsed, resp_headers

    def test_status_requires_the_owner_credential(self):
        code, payload, _ = self.call("GET", "/api/service/status", token=None)
        self.assertEqual(code, 401, payload)

    def test_status_reports_control_url_and_rows(self):
        self.status["running"] = False
        code, payload, headers = self.call(
            "GET", "/api/service/status",
            headers={"Origin": "http://127.0.0.1:8767"})
        self.assertEqual(code, 200, payload)
        self.assertFalse(payload["running"])
        self.assertEqual(payload["control_url"],
                         f"http://127.0.0.1:{self.port}")
        self.assertEqual(payload["control_port"], self.port)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"),
                         "http://127.0.0.1:8767")

    def test_actions_write_the_supervisor_control_request(self):
        for index, action in enumerate(("stop", "start", "restart", "open", "exit"), start=1):
            with self.subTest(action=action):
                code, payload, _ = self.call(
                    "POST", f"/api/service/{action}", body={},
                    headers={"Origin": "http://127.0.0.1:8767"})
                self.assertEqual(code, 200, payload)
                self.assertEqual(payload["action"], action)
                self.assertEqual(payload["via"], "supervisor")
                self.assertEqual(payload["request"]["seq"], index)
                with open(self.control, encoding="utf-8") as handle:
                    stored = json.load(handle)
                self.assertEqual(stored["action"], action)
                self.assertEqual(stored["source"], "web")

    def test_actions_require_the_owner_credential(self):
        for action in ("start", "stop", "restart", "open", "exit"):
            code, payload, _ = self.call(
                "POST", f"/api/service/{action}", body={}, token=None)
            self.assertEqual(code, 401, payload)
        self.assertFalse(os.path.exists(self.control))

    def test_preflight_allows_only_loopback_origins(self):
        code, _, headers = self.call(
            "OPTIONS", "/api/service/status", token=None,
            headers={"Origin": "http://127.0.0.1:8767",
                     "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "x-harness-auth, content-type"})
        self.assertEqual(code, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"),
                         "http://127.0.0.1:8767")
        self.assertIn("X-Harness-Auth",
                      headers.get("Access-Control-Allow-Headers", ""))
        code, _, headers = self.call(
            "OPTIONS", "/api/service/status", token=None,
            headers={"Origin": "http://evil.example.com"})
        self.assertEqual(code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_evil_host_and_unknown_paths_are_refused(self):
        code, _, _ = self.call("GET", "/api/service/status",
                               headers={"Host": "evil.example.com"})
        self.assertEqual(code, 403)
        code, _, _ = self.call("POST", "/api/service/reboot", body={})
        self.assertEqual(code, 404)
        code, _, _ = self.call("POST", "/api/service/status", body={})
        self.assertEqual(code, 404)

    def test_endpoint_refuses_without_a_configured_owner_token(self):
        httpd = sc.make_control_server(
            "127.0.0.1", 0, owner_token="",
            snapshot_fn=lambda: {"running": False},
            control_file=self.control)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", httpd.control_port,
                                          timeout=10)
        try:
            conn.request("GET", "/api/service/status",
                         headers={"Host": "127.0.0.1"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 503)
        finally:
            conn.close()

    def test_endpoint_reads_the_owner_token_for_each_request(self):
        # A fresh host creates desktop_token after the control daemon starts:
        # the daemon must accept it without a restart (#1195 defect 1).
        config = os.path.join(self.temp.name, "config")
        os.makedirs(config)
        token_path = os.path.join(config, "desktop_token")
        httpd = sc.make_control_server(
            "127.0.0.1", 0,
            owner_token=lambda: sc._load_owner_token(config),
            snapshot_fn=lambda: {"running": False},
            control_file=self.control)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def status(token):
            headers = {"Host": "127.0.0.1"}
            if token:
                headers["X-Harness-Auth"] = token
            conn = http.client.HTTPConnection(
                "127.0.0.1", httpd.control_port, timeout=10)
            try:
                conn.request("GET", "/api/service/status", headers=headers)
                resp = conn.getresponse()
                resp.read()
                return resp.status
            finally:
                conn.close()

        self.assertEqual(status(None), 503)
        with open(token_path, "w", encoding="utf-8") as handle:
            handle.write("first-token\n")
        self.assertEqual(status("first-token"), 200)
        with open(token_path, "w", encoding="utf-8") as handle:
            handle.write("second-token\n")
        self.assertEqual(status("first-token"), 401)
        self.assertEqual(status("second-token"), 200)


class DesktopLifecycleTests(unittest.TestCase):
    """#1192 P1: desktop stop/restart releases the window, port and lock."""

    def test_relaunch_helper_waits_for_the_instance_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "gui-server.lock")
            with mock.patch.dict(os.environ,
                                 {"HARNESS_GUI_INSTANCE_LOCK": lock_path}):
                fd = osal.acquire_file_lock(lock_path)
                released = {"done": False}

                def _release():
                    time.sleep(0.3)
                    osal.release_file_lock(fd)
                    released["done"] = True

                thread = threading.Thread(target=_release)
                thread.start()
                try:
                    started = time.time()
                    self.assertTrue(sc._wait_instance_lock_free(timeout=5))
                    self.assertGreaterEqual(time.time() - started, 0.2)
                finally:
                    thread.join(timeout=2)
                    if not released["done"]:
                        osal.release_file_lock(fd)

    def test_desktop_control_teardown_closes_listener_window_and_log(self):
        import harness.ui as ui_mod

        events = []
        httpd = mock.Mock()
        httpd.shutdown.side_effect = lambda: events.append("shutdown")
        httpd.server_close.side_effect = lambda: events.append("server_close")
        httpd.ui.uninstall_event_sink.side_effect = lambda: events.append("sink")
        httpd.serve_log = mock.Mock()
        httpd.serve_log.close.side_effect = lambda: events.append("log")
        ui_mod._desktop_close.clear()
        self.addCleanup(ui_mod._desktop_close.clear)
        ui_mod._make_control_teardown(httpd)()
        self.assertTrue(ui_mod._desktop_close.is_set())
        self.assertEqual(events, ["sink", "shutdown", "server_close", "log"])

    def test_desktop_close_event_destroys_the_native_window(self):
        import harness.ui as ui_mod

        class _Window:
            def __init__(self):
                self.destroyed = False

            def destroy(self):
                self.destroyed = True

        class _Webview:
            def __init__(self):
                self.windows = []
                self.thread = None

            def create_window(self, *args, **kwargs):
                self.windows.append(_Window())

            def start(self, func=None):
                self.thread = threading.Thread(target=func, daemon=True)
                self.thread.start()

        fake = _Webview()
        ui_mod._desktop_close.clear()
        self.addCleanup(ui_mod._desktop_close.clear)
        with mock.patch.dict(sys.modules, {"webview": fake}):
            mode = ui_mod._open_window("http://127.0.0.1:1/", "tok")
            self.assertEqual(mode, "webview")
            self.assertEqual(len(fake.windows), 1)
            ui_mod._desktop_close.set()
            fake.thread.join(timeout=3)
        self.assertTrue(fake.windows[0].destroyed)


class WebSurfaceTests(unittest.TestCase):
    def test_header_has_service_control_and_status_rows(self):
        html = (ROOT / "harness" / "ui" / "index.html").read_text(
            encoding="utf-8")
        for marker in ('id="btn-service-toggle"', 'id="service-popover"',
                       'id="service-start"', 'id="service-stop"',
                       'id="service-restart"', 'id="service-open"',
                       'id="service-exit"', 'id="service-state"',
                       'id="service-address"', 'id="service-gui"',
                       'id="service-mcp"', 'id="service-cli"',
                       'id="service-supervisor"', 'id="service-commit"'):
            self.assertIn(marker, html, marker)

    def test_app_js_calls_the_service_routes(self):
        js = (ROOT / "harness" / "ui" / "app.js").read_text(encoding="utf-8")
        for route in ("/api/service/status", "/api/service/start",
                      "/api/service/stop", "/api/service/restart",
                      "/api/service/open", "/api/service/exit"):
            self.assertIn(route, js, route)
        self.assertIn("setupServiceControls", js)
        self.assertIn('act("start")', js)
        self.assertIn('act("stop")', js)
        self.assertIn('act("restart")', js)
        self.assertIn('act("open")', js)
        self.assertIn('act("exit")', js)
        # The always-on supervisor control endpoint keeps Start reachable
        # after a web Stop (#1192 P1 fix).
        self.assertIn("controlFetch", js)
        self.assertIn("control_url", js)
        self.assertIn("harness_service_control_url", js)


class SupervisorControlChannelTests(unittest.TestCase):
    def test_supervisor_consumes_web_control_requests(self):
        script = (ROOT / "scripts" / "windows_harness_service.ps1").read_text(
            encoding="utf-8")
        for marker in ("control.json", "Invoke-ControlRequest",
                       "CONTROL action=", "'web_start'", "'web_stop'",
                       "'web_restart'", "'web_open'", "'web_exit'",
                       "Invoke-OpenGui", "Invoke-ExitHarness",
                       "control_seq", "control_port",
                       "Start-ControlEndpoint", "Stop-ControlEndpoint",
                       "--serve-control", "HARNESS_SUPERVISOR_DIR"):
            self.assertIn(marker, script, marker)


class ServiceControlSeamTests(unittest.TestCase):
    """Every branch of the seams around service control (#1192 D12)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = os.path.join(self.temp.name, "state.json")

    def test_config_dir_defaults_to_the_operator_config_folder(self):
        from harness import config as harness_config

        self.assertEqual(sc._config_dir(None), harness_config.CONFIG_DIR)
        self.assertEqual(sc._config_dir(self.temp.name), os.path.expanduser(self.temp.name))

    def test_read_open_url_parses_the_shortcut_and_rejects_bad_targets(self):
        config = self.temp.name
        shortcut = os.path.join(config, "gui-open.url")
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write("[InternetShortcut]\r\nURL=http://127.0.0.1:8767/#tok\r\n")
        self.assertEqual(sc.read_open_url(config), "http://127.0.0.1:8767/#tok")
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write("[InternetShortcut]\r\nURL=https://evil.example/\r\n")
        with self.assertRaises(sc.ServiceControlError):
            sc.read_open_url(config)
        with open(shortcut, "w", encoding="utf-8") as handle:
            handle.write("[InternetShortcut]\r\n")
        with self.assertRaises(sc.ServiceControlError):
            sc.read_open_url(config)
        os.remove(shortcut)
        with self.assertRaises(sc.ServiceControlError):
            sc.read_open_url(config)

    def test_supervisor_dir_env_override_and_home_default(self):
        with mock.patch.dict(os.environ, {sc.SUPERVISOR_DIR_ENV: self.temp.name}):
            self.assertEqual(sc.supervisor_dir(), os.path.expanduser(self.temp.name))
            self.assertEqual(sc.default_state_path(),
                             os.path.join(os.path.expanduser(self.temp.name), "state.json"))
            self.assertEqual(sc.default_control_path(),
                             os.path.join(os.path.expanduser(self.temp.name), "control.json"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(sc.SUPERVISOR_DIR_ENV, None)
            self.assertEqual(sc.supervisor_dir(),
                             os.path.join(os.path.expanduser("~"), ".harness", "supervisor"))

    def test_probe_port_reports_open_closed_and_invalid_ports(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            self.assertTrue(sc.probe_port(port))
        finally:
            listener.close()
        self.assertFalse(sc.probe_port(port))
        self.assertFalse(sc.probe_port("not-a-port"))

    def test_timestamp_parsing_accepts_z_naive_and_rejects_garbage(self):
        self.assertIsNone(sc._parse_timestamp(""))
        self.assertIsNotNone(sc._parse_timestamp("2026-12-28T00:00:00Z"))
        self.assertIsNotNone(sc._parse_timestamp("2026-12-28T00:00:00"))
        self.assertIsNone(sc._parse_timestamp("not-a-date"))
        # PowerShell round-trip timestamps carry 7 fractional digits; Python
        # 3.9 rejects that form of fromisoformat (#1192 E24 runtime defect).
        stamp = sc._parse_timestamp("2026-12-28T15:31:57.0717284Z")
        self.assertIsNotNone(stamp)
        self.assertAlmostEqual(
            stamp,
            datetime(2026, 12, 28, 15, 31, 57, 71728, tzinfo=timezone.utc).timestamp(),
            places=6)
        self.assertIsNotNone(sc._parse_timestamp("2026-12-28T15:31:57.0717284+00:00"))
        self.assertIsNotNone(sc._parse_timestamp("2026-12-28T15:31:57.1Z"))
        self.assertIsNotNone(sc._parse_timestamp("2026-12-28T15:31:57.123456789Z"))
        now = datetime(2026, 12, 28, 15, 32, 10, tzinfo=timezone.utc).timestamp()
        _write_json(self.state, _fresh_state(
            updated_at="2026-12-28T15:31:57.0717284Z", control_port=18766))
        snap = sc.snapshot("127.0.0.1", 18765, state_file=self.state, now=now,
                           probe=lambda p, h: True, cli=True)
        self.assertTrue(snap["state_fresh"])
        self.assertTrue(snap["supervisor"])
        self.assertTrue(snap["mcp"])
        self.assertEqual(snap["control_url"], "http://127.0.0.1:18766")
        self.assertFalse(sc.state_is_fresh(
            {"updated_at": "2026-12-28T15:31:57.0717284Z"}, now=now + 600))
        self.assertFalse(sc.state_is_fresh(["not", "a", "dict"]))
        self.assertFalse(sc.state_is_fresh({}))
        self.assertFalse(sc.state_is_fresh({"updated_at": "garbage"}))

    def test_cli_present_checks_venv_exe_then_path(self):
        with mock.patch.object(sc.os.path, "exists", return_value=True):
            self.assertTrue(sc.cli_present())
        with mock.patch.object(sc.os.path, "exists", return_value=False), \
             mock.patch.object(sc.osal, "which", return_value=None):
            self.assertFalse(sc.cli_present())
        with mock.patch.object(sc.os.path, "exists", return_value=False), \
             mock.patch.object(sc.osal, "which", return_value="/usr/bin/harness"):
            self.assertTrue(sc.cli_present())

    def test_snapshot_defaults_to_config_ui_port_and_installed_cli(self):
        with mock.patch("harness.config.ui_port", return_value=9123), \
             mock.patch.object(sc, "probe_port", return_value=True), \
             mock.patch.object(sc, "cli_present", return_value=True):
            snap = sc.snapshot(state_file=self.state)
        self.assertEqual(snap["port"], 9123)
        self.assertTrue(snap["cli"])
        self.assertTrue(snap["running"])

    def test_invalid_control_port_in_state_is_not_advertised(self):
        _write_json(self.state, _fresh_state(control_port="not-a-port"))
        snap = sc.snapshot("127.0.0.1", 8767, state_file=self.state,
                           probe=lambda p, h: True, cli=True)
        self.assertIsNone(snap["control_port"])
        self.assertEqual(snap["control_url"], "")

    def test_run_soon_keeps_the_process_alive_until_the_callback_finishes(self):
        fired = threading.Event()
        timer = sc._run_soon(fired.set, delay=0.01)
        self.assertFalse(timer.daemon)
        self.assertTrue(fired.wait(2))
        timer.join(2)

    def test_wait_port_down_returns_when_the_port_closes_or_times_out(self):
        replies = iter([True, False])
        sleeps = []
        with mock.patch.object(sc, "probe_port",
                               side_effect=lambda *a, **k: next(replies)), \
             mock.patch.object(sc.time, "sleep",
                               side_effect=lambda s: sleeps.append(s)):
            self.assertTrue(sc._wait_port_down("127.0.0.1", 8767, timeout=5))
        self.assertEqual(sleeps, [0.2])
        with mock.patch.object(sc, "probe_port", return_value=True), \
             mock.patch.object(sc.time, "sleep"), \
             mock.patch.object(sc.time, "time", side_effect=[0.0, 0.0, 99.0]):
            self.assertFalse(sc._wait_port_down("127.0.0.1", 8767, timeout=1))

    def test_spawn_relaunch_builds_a_detached_relaunch_command(self):
        seen = {}

        def fake_spawn(argv, *, cwd=None, env=None):
            seen["argv"] = argv
            seen["cwd"] = cwd
            return "proc"

        with mock.patch.object(sc.osal, "spawn_detached", side_effect=fake_spawn):
            self.assertEqual(sc.spawn_relaunch("127.0.0.1", 8767), "proc")
            self.assertEqual(seen["argv"][:4], [
                sc.osal.python_exe(), "-m", "harness.service_control", "--relaunch"])
            self.assertNotIn("--log-file", seen["argv"])
            self.assertEqual(seen["cwd"], sc._repo_root())
            log_path = os.path.join(self.temp.name, "serve.log")
            sc.spawn_relaunch("127.0.0.1", 8767, log_path=log_path)
            self.assertIn("--log-file", seen["argv"])
            self.assertEqual(seen["argv"][-1], log_path)

    def test_relaunch_helper_waits_for_port_and_instance_lock_before_spawning(self):
        with mock.patch.object(sc, "_wait_port_down", return_value=False):
            self.assertEqual(sc._do_relaunch("127.0.0.1", 8767), 1)
        spawned = []
        with mock.patch.object(sc, "_wait_port_down", return_value=True), \
             mock.patch.object(sc, "_wait_instance_lock_free") as waited_lock, \
             mock.patch.object(sc.time, "sleep"), \
             mock.patch.object(sc.osal, "spawn_detached",
                               side_effect=lambda argv, **kw: spawned.append(argv)):
            log_path = os.path.join(self.temp.name, "serve.log")
            self.assertEqual(sc._do_relaunch("127.0.0.1", 8767, log_path), 0)
        waited_lock.assert_called_once()
        self.assertEqual(spawned[0][:4],
                         [sc.osal.python_exe(), "-m", "harness", "serve"])
        self.assertIn("--host", spawned[0])
        self.assertIn("--log-file", spawned[0])

    def test_instance_lock_wait_survives_a_release_error(self):
        lock_path = os.path.join(self.temp.name, "gui-server.lock")
        with mock.patch.dict(os.environ, {"HARNESS_GUI_INSTANCE_LOCK": lock_path}), \
             mock.patch.object(sc.osal, "acquire_file_lock", return_value=5), \
             mock.patch.object(sc.osal, "release_file_lock",
                               side_effect=OSError("already gone")):
            self.assertTrue(sc._wait_instance_lock_free(timeout=1))
        with mock.patch.dict(os.environ, {"HARNESS_GUI_INSTANCE_LOCK": lock_path}), \
             mock.patch.object(sc.osal, "acquire_file_lock",
                               side_effect=sc.osal.OsalError("held")), \
             mock.patch.object(sc.time, "sleep"), \
             mock.patch.object(sc.time, "time", side_effect=[0.0, 0.0, 99.0]):
            self.assertFalse(sc._wait_instance_lock_free(timeout=1))

    def test_load_owner_token_reads_the_desktop_token(self):
        token_file = os.path.join(self.temp.name, "desktop_token")
        with open(token_file, "w", encoding="utf-8") as handle:
            handle.write("owner-token-value\n")
        self.assertEqual(sc._load_owner_token(self.temp.name), "owner-token-value")
        with mock.patch("harness.config.CONFIG_DIR", self.temp.name):
            self.assertEqual(sc._load_owner_token(), "owner-token-value")

    def test_serve_control_wires_snapshot_and_control_file(self):
        token_file = os.path.join(self.temp.name, "desktop_token")
        with open(token_file, "w", encoding="utf-8") as handle:
            handle.write("owner-token-value\n")
        captured = {}
        closed = []

        class _StubServer:
            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                closed.append(True)

        def fake_make(host, port, **kwargs):
            captured.update(kwargs)
            captured["host"] = host
            captured["port"] = port
            return _StubServer()

        opts = types.SimpleNamespace(config_dir=self.temp.name, host="127.0.0.1",
                                     port=0, managed_port=0)
        with mock.patch.object(sc, "make_control_server", side_effect=fake_make):
            self.assertEqual(sc.serve_control(opts), 0)
        self.assertTrue(callable(captured["owner_token"]))
        self.assertEqual(captured["owner_token"](), "owner-token-value")
        with open(token_file, "w", encoding="utf-8") as handle:
            handle.write("fresh-token\n")
        self.assertEqual(captured["owner_token"](), "fresh-token")
        self.assertEqual(captured["control_file"], sc.default_control_path())
        self.assertEqual(closed, [True])
        snap_fn = captured["snapshot_fn"]
        _write_json(self.state, _fresh_state(port=8767))
        with mock.patch.dict(os.environ, {sc.SUPERVISOR_DIR_ENV: self.temp.name}), \
             mock.patch.object(sc, "probe_port", return_value=True), \
             mock.patch.object(sc, "cli_present", return_value=True):
            payload = snap_fn()
        self.assertEqual(payload["port"], 8767)
        self.assertTrue(payload["running"])
        os.unlink(self.state)
        with mock.patch.dict(os.environ, {sc.SUPERVISOR_DIR_ENV: self.temp.name}), \
             mock.patch.object(sc, "probe_port", return_value=False), \
             mock.patch.object(sc, "cli_present", return_value=False), \
             mock.patch("harness.config.ui_port", return_value=8123):
            payload = snap_fn()
        self.assertEqual(payload["port"], 8123)
        self.assertFalse(payload["running"])

    def test_main_dispatches_relaunch_and_serve_control(self):
        self.assertEqual(sc.main([]), 2)
        self.assertEqual(sc.main(["--relaunch"]), 2)
        self.assertEqual(sc.main(["--serve-control"]), 2)
        with mock.patch.object(sc, "_do_relaunch", return_value=0) as relaunch:
            self.assertEqual(sc.main(["--relaunch", "--port", "8767",
                                      "--log-file", "x.log"]), 0)
        relaunch.assert_called_once()
        with mock.patch.object(sc, "serve_control", return_value=0) as serve:
            self.assertEqual(sc.main(["--serve-control", "--port", "19999",
                                      "--managed-port", "8767"]), 0)
        serve.assert_called_once()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(sc.SUPERVISOR_DIR_ENV, None)
            self.assertEqual(sc.main(["--supervisor-dir", self.temp.name]), 2)
            self.assertEqual(os.environ.get(sc.SUPERVISOR_DIR_ENV), self.temp.name)

    def test_module_entrypoint_exits_two_without_an_action(self):
        with mock.patch.object(sys, "argv", ["harness.service_control"]):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("harness.service_control", run_name="__main__")
        self.assertEqual(caught.exception.code, 2)

    def test_start_with_supervisor_when_down_writes_start(self):
        _write_json(self.state, _fresh_state())
        control_file = os.path.join(self.temp.name, "control.json")
        control = sc.ServiceControl(
            host="127.0.0.1", port=8767,
            shutdown=lambda: None,
            relaunch=lambda host, port, log_path=None: None,
            state_file=self.state, control_file=control_file,
            probe=lambda p, h: False, schedule=lambda fn: fn(), cli=True)
        result = control.start()
        self.assertFalse(result["already_running"])
        self.assertEqual(result["via"], "supervisor")
        with open(control_file, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["action"], "start")

    def test_restart_without_shutdown_control_is_a_named_error(self):
        control = sc.ServiceControl(host="127.0.0.1", port=8767,
                                    state_file=self.state,
                                    control_file=os.path.join(self.temp.name, "c.json"),
                                    probe=lambda p, h: True, cli=True)
        with self.assertRaises(sc.ServiceControlError):
            control.restart()


class ControlEndpointEdgeTests(ControlEndpointTests):
    """Additional control endpoint branches (auth header, methods, failures)."""

    def test_bearer_authorization_header_is_accepted(self):
        code, payload, _ = self.call(
            "GET", "/api/service/status", token=None,
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(code, 200, payload)

    def test_unknown_get_path_and_unsupported_methods(self):
        code, _, _ = self.call("GET", "/api/service/unknown", token=None)
        self.assertEqual(code, 404)
        code, _, _ = self.call("PUT", "/api/service/status", body={})
        self.assertEqual(code, 405)

    def test_write_failure_answers_503(self):
        directory = os.path.join(self.temp.name, "control-dir")
        os.makedirs(directory, exist_ok=True)
        httpd = sc.make_control_server(
            "127.0.0.1", 0, owner_token=TOKEN,
            snapshot_fn=lambda: {"running": True},
            control_file=directory)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", httpd.control_port, timeout=10)
        try:
            conn.request("POST", "/api/service/start", body=b"{}",
                         headers={"Host": "127.0.0.1", "Content-Type": "application/json",
                                  "X-Harness-Auth": TOKEN})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 503)
        finally:
            conn.close()

    def test_make_control_server_refuses_non_loopback_binds(self):
        with self.assertRaises(sc.ServiceControlError):
            sc.make_control_server("0.0.0.0", 0, owner_token=TOKEN)

    def test_authorized_is_false_without_a_configured_token(self):
        handler = object.__new__(sc.ControlHandler)
        handler.server = types.SimpleNamespace(owner_token="")
        self.assertFalse(handler._authorized())

    def test_owner_token_provider_failure_is_treated_as_missing(self):
        handler = object.__new__(sc.ControlHandler)

        def boom():
            raise OSError("unreadable token")

        handler.server = types.SimpleNamespace(owner_token=boom)
        self.assertEqual(handler._owner_token(), "")
        self.assertFalse(handler._authorized())

    def test_drain_ignores_bad_length_and_read_errors(self):
        handler = object.__new__(sc.ControlHandler)
        handler.headers = {"Content-Length": "abc"}
        handler.close_connection = False
        handler._drain()
        self.assertFalse(handler.close_connection)

        class _Boom:
            def read(self, count):
                raise OSError("reset")

        handler.headers = {"Content-Length": "4"}
        handler.rfile = _Boom()
        handler._drain()
        self.assertTrue(handler.close_connection)

    def test_invalid_origin_url_is_not_loopback(self):
        self.assertFalse(sc._is_loopback_origin("http://[::1"))


class DesktopLifecycleFailureTests(unittest.TestCase):
    def test_desktop_teardown_swallows_step_failures(self):
        import harness.ui as ui_mod

        httpd = mock.Mock()
        httpd.ui.uninstall_event_sink.side_effect = RuntimeError("sink")
        httpd.shutdown.side_effect = RuntimeError("down")
        httpd.server_close.side_effect = RuntimeError("close")
        httpd.serve_log = mock.Mock()
        httpd.serve_log.close.side_effect = RuntimeError("log")
        ui_mod._desktop_close.clear()
        self.addCleanup(ui_mod._desktop_close.clear)
        ui_mod._make_control_teardown(httpd)()
        self.assertTrue(ui_mod._desktop_close.is_set())

    def test_desktop_close_event_ignores_destroy_and_listing_failures(self):
        import harness.ui as ui_mod

        class _BadWindow:
            def destroy(self):
                raise RuntimeError("gone")

        class _WebviewWindows:
            def __init__(self):
                self.windows = [_BadWindow()]
                self.thread = None

            def create_window(self, *args, **kwargs):
                pass

            def start(self, func=None):
                self.thread = threading.Thread(target=func, daemon=True)
                self.thread.start()

        class _WebviewProperty:
            def __init__(self):
                self.thread = None

            @property
            def windows(self):
                raise RuntimeError("no window list")

            def create_window(self, *args, **kwargs):
                pass

            def start(self, func=None):
                self.thread = threading.Thread(target=func, daemon=True)
                self.thread.start()

        for fake in (_WebviewWindows(), _WebviewProperty()):
            ui_mod._desktop_close.clear()
            with mock.patch.dict(sys.modules, {"webview": fake}):
                mode = ui_mod._open_window("http://127.0.0.1:1/", "tok")
                self.assertEqual(mode, "webview")
                ui_mod._desktop_close.set()
                fake.thread.join(timeout=3)
        ui_mod._desktop_close.clear()


class _FakeFiletime:
    def __init__(self):
        self.dwHighDateTime = 0
        self.dwLowDateTime = 0


class _FakeRef:
    def __init__(self, obj):
        self._obj = obj


class _FakeFunction:
    def __init__(self, fn):
        self._fn = fn
        self.restype = None
        self.argtypes = None

    def __call__(self, *args):
        return self._fn(*args)


class _FakeKernel32:
    def __init__(self, *, result=1, error=None, high=1, low=2):
        self.result = result
        self.error = error
        self.high = high
        self.low = low
        self.calls = []
        self.GetCurrentProcess = _FakeFunction(self._current_process)
        self.GetProcessTimes = _FakeFunction(self._process_times)

    def _current_process(self):
        return 4242

    def _process_times(self, handle, created, exited, kernel, user):
        self.calls.append(handle)
        if self.error is not None:
            raise self.error
        created._obj.dwHighDateTime = self.high
        created._obj.dwLowDateTime = self.low
        return self.result


def _fake_ctypes_modules(k32, *, windll_error=None):
    wintypes = types.ModuleType("ctypes.wintypes")
    wintypes.HANDLE = object
    wintypes.BOOL = int
    wintypes.FILETIME = _FakeFiletime
    ctypes_mod = types.ModuleType("ctypes")
    ctypes_mod.wintypes = wintypes
    ctypes_mod.POINTER = lambda typ: typ
    ctypes_mod.byref = _FakeRef
    if windll_error is not None:
        ctypes_mod.WinDLL = mock.Mock(side_effect=windll_error)
    else:
        ctypes_mod.WinDLL = lambda name, **kwargs: k32
    return {"ctypes": ctypes_mod, "ctypes.wintypes": wintypes}


class ServiceIdentitySeamTests(unittest.TestCase):
    """Windows birth identity, drain hold and marker classification seams."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.drain = os.path.join(self.temp.name, sc.DRAIN_FILENAME)

    def test_windows_birth_ticks_compose_filetime_and_generation(self):
        k32 = _FakeKernel32()
        with mock.patch.object(sc.osal, "IS_WINDOWS", True), \
             mock.patch.dict(sys.modules, _fake_ctypes_modules(k32)):
            birth = sc._current_process_birth_ticks()
            generation = sc.current_process_generation()
        expected = (1 << 32) | 2
        self.assertEqual(birth, expected)
        self.assertEqual(generation, f"{os.getpid()}-{expected}")
        self.assertEqual(k32.calls, [4242, 4242])

    def test_windows_birth_query_false_returns_zero_and_empty_generation(self):
        k32 = _FakeKernel32(result=0)
        with mock.patch.object(sc.osal, "IS_WINDOWS", True), \
             mock.patch.dict(sys.modules, _fake_ctypes_modules(k32)):
            self.assertEqual(sc._current_process_birth_ticks(), 0)
            self.assertEqual(sc.current_process_generation(), "")

    def test_windows_birth_query_error_returns_zero(self):
        k32 = _FakeKernel32(error=OSError("query failed"))
        with mock.patch.object(sc.osal, "IS_WINDOWS", True), \
             mock.patch.dict(sys.modules, _fake_ctypes_modules(k32)):
            self.assertEqual(sc._current_process_birth_ticks(), 0)

    def test_windows_birth_missing_interface_returns_zero(self):
        with mock.patch.object(sc.osal, "IS_WINDOWS", True), \
             mock.patch.dict(sys.modules, _fake_ctypes_modules(
                 None, windll_error=AttributeError("kernel32 missing"))):
            self.assertEqual(sc._current_process_birth_ticks(), 0)

    def test_non_windows_birth_ticks_makes_no_kernel_call(self):
        fake_ctypes = mock.Mock()
        with mock.patch.object(sc.osal, "IS_WINDOWS", False), \
             mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertEqual(sc._current_process_birth_ticks(), 0)
        fake_ctypes.WinDLL.assert_not_called()

    def test_matching_local_hold_is_retained_past_its_deadline(self):
        now = 1_000_000.0
        _write_json(self.drain, {
            "target_pid": os.getpid(),
            "target_birth_ticks": 777,
            "generation": f"{os.getpid()}-777",
            "deadline_at": now - 3600,
        })
        with mock.patch.object(sc, "current_process_identity",
                               return_value=(777, f"{os.getpid()}-777")):
            hold = sc.read_drain_request(self.temp.name, now=now)
        self.assertIsNotNone(hold)
        self.assertEqual(hold["target_pid"], os.getpid())

    def test_directory_at_drain_path_is_not_a_hold(self):
        os.mkdir(self.drain)
        self.assertEqual(sc.read_drain_hold(self.temp.name, now=1.0)["state"],
                         "absent")
        self.assertIsNone(sc.read_drain_request(self.temp.name, now=1.0))

    def test_malformed_birth_identity_for_this_pid_is_unresolved(self):
        _write_json(self.drain, {
            "target_pid": os.getpid(),
            "target_birth_ticks": "not-a-number",
        })
        reading = sc.read_drain_hold(self.temp.name, now=1.0)
        self.assertEqual(reading["state"], "unknown")
        self.assertIsNotNone(sc.read_drain_request(self.temp.name, now=1.0))

    def test_missing_live_marker_is_distinct_from_explicit_idle(self):
        state = os.path.join(self.temp.name, sc.STATE_FILENAME)
        absent = sc.read_supervisor_marker(state, now=time.time())
        self.assertEqual(absent["marker"], "absent")
        self.assertIsNone(absent["state"])
        _write_json(state, _fresh_state(desired_running=False))
        idle = sc.read_supervisor_marker(state, now=time.time())
        self.assertEqual(idle["marker"], "fresh")
        self.assertIsNotNone(idle["state"])
        self.assertFalse(idle["state"]["desired_running"])


class ServiceRouteFallbackTests(unittest.TestCase):
    def test_status_creates_a_default_controller_when_none_is_attached(self):
        server = _Server(self)
        if hasattr(server.httpd, "service_control"):
            del server.httpd.service_control
        code, payload = server.call("GET", "/api/service/status")
        self.assertEqual(code, 200, payload)
        for key in ("running", "gui", "address", "controls"):
            self.assertIn(key, payload)
        self.assertIsInstance(server.httpd.service_control, sc.ServiceControl)

    def test_status_controller_error_answers_503(self):
        server = _Server(self)
        broken = _StubController()
        broken.status = mock.Mock(side_effect=sc.ServiceControlError("status failed"))
        server.httpd.service_control = broken
        code, payload = server.call("GET", "/api/service/status")
        self.assertEqual(code, 503, payload)
        self.assertIn("status failed", payload.get("error", ""))


if __name__ == "__main__":
    unittest.main()
