"""Fail-closed readiness evidence, without local services or scheduler effects."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from harness.driver_readiness import assess_readiness
from harness.server import make_server
from harness.ui_auth import write_ui_handoff
from driver_core import watch_readiness as readiness


class DriverReadinessTests(unittest.TestCase):
    def assess(self, health=None, rows=None, **kwargs):
        if health is None:
            health = {"authenticated": True, "state": "ready", "control_file": "/isolated/control.json"}
        if rows is None:
            rows = [{"name": "declared-watch", "enabled": False, "role": "canonical"}]
        return assess_readiness(health, {"complete": True, "tasks": rows},
                                expected_control_file="/isolated/control.json",
                                canonical_task="declared-watch",
                                classify_task=kwargs.get("classify", lambda row: row["role"]))

    def test_ready_api_does_not_require_a_browser_tab_or_enabled_watch(self):
        self.assertTrue(self.assess()["ready"])

    def test_wrong_or_failed_api_observations_refuse(self):
        observations = [{}, {"authenticated": False},
                        {"authenticated": True, "state": "timeout"},
                        {"authenticated": True, "state": "ready", "control_file": "/production/control.json"}]
        for health in observations:
            with self.subTest(health=health):
                self.assertFalse(self.assess(health)["ready"])

    def test_missing_control_path_and_malformed_task_rows_refuse(self):
        health = {"authenticated": True, "state": "ready", "control_file": None}
        result = self.assess(health, rows=[None, {"name": ""}])
        self.assertFalse(result["ready"])
        self.assertIn("control-api-state-identity-mismatch", result["refusals"])
        self.assertEqual(result["refusals"].count("watch-task-inventory-malformed"), 2)

    def test_enabled_competitors_and_unknown_suspected_owners_refuse(self):
        for role in ("competing", "unknown", "new-unrecognized-role"):
            rows = [{"name": "declared-watch", "enabled": True, "role": "canonical"},
                    {"name": "future-dispatch-owner", "enabled": True, "role": role}]
            result = self.assess(rows=rows)
            self.assertFalse(result["ready"])
            self.assertIn("competing-watch-owner: future-dispatch-owner", result["refusals"])

    def test_disabled_competitor_and_unrelated_enabled_task_are_safe(self):
        rows = [{"name": "declared-watch", "enabled": True, "role": "canonical"},
                {"name": "other-dispatch", "enabled": False, "role": "competing"},
                {"name": "unrelated-service", "enabled": True, "role": "unrelated"}]
        self.assertTrue(self.assess(rows=rows)["ready"])

    def test_inventory_must_be_complete_and_canonical_owner_unique(self):
        for rows in ([], [{"name": "wrong", "enabled": False, "role": "canonical"}],
                     [{"name": "declared-watch", "enabled": False, "role": "canonical"}] * 2):
            self.assertFalse(self.assess(rows=rows)["ready"])
        for inventory in (None, {}, {"complete": False, "tasks": []}):
            result = assess_readiness({}, inventory, expected_control_file="x", canonical_task="y",
                                      classify_task=lambda row: "unrelated")
            self.assertFalse(result["ready"])

    def test_unreadable_task_state_or_classifier_failure_refuses(self):
        for enabled in (None, "Disabled", 0):
            self.assertFalse(self.assess(rows=[{"name": "declared-watch", "enabled": enabled,
                                               "role": "canonical"}])["ready"])
        def broken(row):
            raise ValueError("private transport details must not escape")
        result = self.assess(classify=broken)
        self.assertFalse(result["ready"])
        self.assertNotIn("private", str(result))

    def test_result_does_not_echo_tokens_or_raw_transport_observations(self):
        health = {"authenticated": True, "state": "ready", "control_file": "/isolated/control.json",
                  "token": "never-return-this", "error": "private"}
        self.assertNotIn("never-return-this", str(self.assess(health)))
        self.assertNotIn("private", str(self.assess(health)))


class PassiveWatchReadinessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name)
        self.control = self.config / "control.json"
        self.control.write_text('{"enabled": false}', encoding="utf-8")
        self.owner_token = "local-fixture-owner-credential"
        (self.config / "desktop_token").write_text(self.owner_token, encoding="utf-8")
        environment = patch.dict("os.environ", {"HARNESS_DRIVER_CONTROL_FILE": str(self.control),
                                                  "HARNESS_DRIVER_WATCH_DIR": ""})
        environment.start()
        self.addCleanup(environment.stop)
        self.server = make_server("127.0.0.1", 0, auth_token=self.owner_token,
                                  history_dir=self.config / "history")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.ui.uninstall_event_sink)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        write_ui_handoff(config_dir=self.config, url=f"http://127.0.0.1:{self.port}/",
                         token=self.owner_token, identity=self.server.watch_identity)

    def probe(self, control=None, **kwargs):
        return readiness.require_control_plane(control or self.control, config_dir=self.config, **kwargs)

    def test_live_same_state_service_uses_the_discovered_ephemeral_port_and_no_raw_token(self):
        with patch.object(readiness.http.client.HTTPConnection, "request", autospec=True,
                          side_effect=readiness.http.client.HTTPConnection.request) as request:
            health = self.probe(expected_port=self.port)
        self.assertEqual(health["state"], "ready")
        self.assertEqual(health["identity"], self.server.watch_identity)
        self.assertNotIn(self.owner_token, repr(request.call_args))
        self.assertNotIn(self.owner_token, (self.config / readiness.HANDOFF).read_text())
        self.assertNotIn(self.owner_token, repr(health))

    def test_unreadable_absent_and_foreign_control_paths_have_typed_refusals(self):
        with self.assertRaisesRegex(readiness.ReadinessRefused, "IDENTITY_MISMATCH"):
            self.probe(self.config / "another-control.json")
        self.control.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(readiness.ReadinessRefused, "CONTROL_FILE_UNREADABLE"):
            self.probe()
        self.control.unlink()
        with self.assertRaisesRegex(readiness.ReadinessRefused, "CONTROL_FILE_ABSENT"):
            self.probe()

    def test_wrong_token_port_and_stale_serve_instance_are_not_accepted(self):
        with self.assertRaisesRegex(readiness.ReadinessRefused, "PORT_MISMATCH"):
            self.probe(expected_port=self.port + 1)
        owner = self.config / "desktop_token"
        owner.write_text("wrong-credential", encoding="utf-8")
        with self.assertRaisesRegex(readiness.ReadinessRefused, "AUTH_FAILURE"):
            self.probe()
        owner.write_text(self.owner_token, encoding="utf-8")
        handoff = self.config / readiness.HANDOFF
        payload = json.loads(handoff.read_text())
        payload["identity"]["instance"] = "stale-instance"
        handoff.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(readiness.ReadinessRefused, "IDENTITY_MISMATCH"):
            self.probe()

    def test_closed_port_and_timeout_are_distinct(self):
        for reason, code in [(ConnectionRefusedError, "PORT_CLOSED"), (TimeoutError, "TIMEOUT")]:
            with self.subTest(code=code), patch.object(readiness.http.client, "HTTPConnection") as connect:
                connect.return_value.request.side_effect = reason
                with self.assertRaisesRegex(readiness.ReadinessRefused, code):
                    self.probe()


class WatchInventoryTests(unittest.TestCase):
    def test_qualified_competing_task_and_action_are_part_of_refusal_evidence(self):
        launcher = Path.cwd() / "watch-hidden.vbs"
        canonical = {"name": readiness.CANONICAL_TASK, "state": 1, "enabled": False,
                     "actions": [{"execute": "wscript.exe", "arguments": f'//B //Nologo "{launcher}"'}]}
        other = {"name": r"\Next\HarnessVisionDispatchSibling", "enabled": True, "state": 3,
                 "actions": [{"execute": "python.exe", "arguments": "-m scripts.windows_freebuff_watch"}]}
        disk = {"name": r"\DiskHygiene", "enabled": True, "actions": [{"execute": "cleanmgr.exe"}]}
        with patch.object(readiness, "read_task_inventory", return_value=[canonical, other, disk]):
            with self.assertRaises(readiness.ReadinessRefused) as caught:
                readiness.require_watch_tasks(launcher)
        self.assertEqual(caught.exception.code, "COMPETING_TASKS")
        self.assertEqual(caught.exception.tasks[0]["name"], other["name"])
        self.assertEqual(caught.exception.tasks[0]["actions"], other["actions"])
        with patch.object(readiness, "read_task_inventory", return_value=[canonical, disk]):
            self.assertEqual(readiness.require_watch_tasks(launcher)[0]["role"], "canonical")
            with self.assertRaisesRegex(readiness.ReadinessRefused, "INVENTORY_INCOMPLETE"):
                readiness.require_watch_tasks(launcher, active=True)

    def test_loss_mid_tick_blocks_the_next_guarded_action(self):
        from scripts import windows_freebuff_watch as watch

        desktop = Mock()
        with patch.dict("os.environ", {"HARNESS_DRIVER_RUNTIME_ROOT": "fixture"}), \
                patch.object(watch, "guard_local_control"), patch.object(watch, "pause_requested", return_value=None), \
                patch.object(readiness, "require_control_plane", side_effect=[{}, readiness.ReadinessRefused("PORT_CLOSED")]):
            watch.guard_approval()
            desktop()
            with self.assertRaisesRegex(readiness.ReadinessRefused, "PORT_CLOSED"):
                watch.guard_approval()
                desktop()
        desktop.assert_called_once()
