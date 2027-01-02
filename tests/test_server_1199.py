"""#1199: a memory-bound restart drains active UI runs and keeps a record.

D-R7-2: a chat run grew the GUI server past the supervisor memory bound; the
supervisor restarted the server mid-run and the run vanished (404, absent
from the run list). Cure:

* the server persists each UI run record under ``<history>/ui_runs`` and
  publishes ``active_runs.json`` in the supervisor directory; a restarted
  server lists a still-running record as an interrupted run and serves it at
  ``/api/runs/{id}/result``;
* the supervisor reads ``active_runs.json`` and drains active runs (bounded)
  before a memory-bound restart.
"""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import osal
from harness import server as ui_server
from harness.server import UI_RUN_RECORD_MAX_BYTES, UiState, make_server


def _request(port, path, token):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Host": "127.0.0.1", "X-Harness-Auth": token}
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = {"raw": body.decode("utf-8", "replace")}
        return resp.status, payload
    finally:
        conn.close()


def _wait(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class InterruptedRunRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.history = self.root / "history"
        self.history.mkdir()
        self.supervisor = self.root / "supervisor"
        self.supervisor.mkdir()
        env = mock.patch.dict(
            os.environ, {"HARNESS_SUPERVISOR_DIR": str(self.supervisor)})
        env.start()
        self.addCleanup(env.stop)

    def _marker(self):
        path = self.supervisor / "active_runs.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_interrupted_run_survives_restart_and_is_served(self):
        gate = threading.Event()
        secret = "sk-" + "a" * 24

        def runner(task_id, args, cancel_check):
            gate.wait(5)
            return {"status": "ok", "task_id": task_id, "answer": "done"}

        live = UiState(history_dir=self.history)
        with mock.patch.dict(ui_server.RUNNERS, {"verify": runner}):
            record = live.create_run("verify", {"prompt": "hello " + secret})
            run_id = record["id"]
            try:
                record_file = self.history / "ui_runs" / (run_id + ".json")
                self.assertTrue(record_file.exists())
                saved = json.loads(record_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "running")
                self.assertIn("[redacted]", saved["prompt"])
                self.assertNotIn(secret, saved["prompt"])
                self.assertEqual(self._marker()["count"], 1)
                self.assertEqual(self._marker()["run_ids"], [run_id])
                # A live run is never reported as recovered.
                self.assertEqual(live.recovered_ui_runs(), [])
                # A fresh process over the same history lists it as interrupted.
                restarted = UiState(history_dir=self.history)
                recovered = restarted.recovered_ui_runs()
                self.assertEqual([item["id"] for item in recovered], [run_id])
                item = recovered[0]
                self.assertEqual(item["state"], "interrupted")
                self.assertTrue(item["interrupted_run"])
                self.assertFalse(item["resumable"])
                self.assertEqual(item["session_id"], "default")
                self.assertEqual(item["lane"], "verify")
                self.assertIn("[redacted]", item["prompt"])
                self.assertIn(run_id,
                              [entry["id"]
                               for entry in restarted.recovered_requests()])
                # The restarted server answers /result instead of 404.
                httpd = make_server("127.0.0.1", 0, auth_token="tok",
                                    history_dir=self.history)
                thread = threading.Thread(target=httpd.serve_forever,
                                          daemon=True)
                thread.start()
                try:
                    port = httpd.server_address[1]
                    status, payload = _request(
                        port, "/api/runs/" + run_id + "/result", "tok")
                    self.assertEqual(status, 200)
                    self.assertEqual(payload["id"], run_id)
                    self.assertEqual(payload["state"], "interrupted")
                    status, listing = _request(port, "/api/runs", "tok")
                    self.assertEqual(status, 200)
                    self.assertIn(run_id,
                                  [entry["id"] for entry in listing["runs"]])
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    httpd.ui.uninstall_event_sink()
            finally:
                gate.set()
        self.assertTrue(_wait(
            lambda: live.recovered_ui_runs() == []
            and json.loads(
                (self.history / "ui_runs" / (run_id + ".json")).read_text(
                    encoding="utf-8"))["status"] == "ok"))
        saved = json.loads(
            (self.history / "ui_runs" / (run_id + ".json")).read_text(
                encoding="utf-8"))
        self.assertEqual(saved["result"]["answer"], "done")
        self.assertTrue(_wait(lambda: self._marker()["count"] == 0))
        self.assertEqual(UiState(history_dir=self.history).recovered_ui_runs(),
                         [])

    def test_only_fresh_running_records_are_listed(self):
        store = self.history / "ui_runs"
        store.mkdir(parents=True)
        now = time.time()
        (store / "bad.json").write_text("not json", encoding="utf-8")
        (store / "list.json").write_text("[]", encoding="utf-8")
        (store / "big.json").write_text(
            json.dumps({"id": "big", "status": "running",
                        "updated_at": now,
                        "pad": "x" * (UI_RUN_RECORD_MAX_BYTES + 5000)}),
            encoding="utf-8")
        (store / "stale.json").write_text(
            json.dumps({"id": "stale", "status": "running",
                        "updated_at": now - 8 * 86400}), encoding="utf-8")
        (store / "done.json").write_text(
            json.dumps({"id": "done", "status": "ok",
                        "updated_at": now}), encoding="utf-8")
        (store / "dir.json").mkdir()
        (store / "good.json").write_text(
            json.dumps({"id": "old1", "status": "running",
                        "kind": "chat", "prompt": "p",
                        "updated_at": now - 5}), encoding="utf-8")
        state = UiState(history_dir=self.history)
        items = state.recovered_ui_runs()
        self.assertEqual([item["id"] for item in items], ["old1"])
        self.assertEqual(items[0]["task_id"], "recovered/old1")
        self.assertEqual(UiState().recovered_ui_runs(), [])
        with mock.patch.object(Path, "glob", side_effect=OSError("boom")):
            self.assertEqual(state.recovered_ui_runs(), [])
        missing = UiState(history_dir=self.root / "no-history")
        self.assertEqual(missing.recovered_ui_runs(), [])

    def test_durable_write_failures_never_break_a_run(self):
        state = UiState(history_dir=self.history)
        with mock.patch.object(osal, "atomic_write_text",
                               side_effect=OSError("disk full")):
            record = {"id": "r1", "kind": "chat", "task_id": "ui/r1",
                      "args": {"prompt": "p"}, "status": "running",
                      "result": None, "error": None, "error_kind": None,
                      "known_cost_usd": None, "created_at": time.time(),
                      "finished_at": None,
                      "_cancel": threading.Event()}
            state._save_run_record(record)
            state._publish_active_runs()
        self.assertFalse(
            (self.history / "ui_runs" / "r1.json").exists())
        no_sup = self.root / "no-supervisor"
        with mock.patch.dict(os.environ,
                             {"HARNESS_SUPERVISOR_DIR": str(no_sup)}):
            state._publish_active_runs()
        self.assertFalse(no_sup.exists())
        # A finished result above the record cap is omitted, not written raw.
        done = {"id": "r2", "kind": "verify", "task_id": "ui/r2",
                "args": {"prompt": "p"}, "status": "ok",
                "result": {"blob": "x" * (UI_RUN_RECORD_MAX_BYTES + 10)},
                "error": None, "error_kind": None, "known_cost_usd": None,
                "created_at": time.time(), "finished_at": time.time(),
                "_cancel": threading.Event()}
        state._save_run_record(done)
        saved = json.loads(
            (self.history / "ui_runs" / "r2.json").read_text(encoding="utf-8"))
        self.assertNotIn("result", saved)

    def test_active_marker_heartbeat_keeps_a_long_run_fresh(self):
        gate = threading.Event()
        live = UiState(history_dir=self.history)
        with mock.patch.dict(ui_server.RUNNERS,
                             {"verify": lambda *a: (gate.wait(5), {"status": "ok"})[1]}), \
             mock.patch.object(UiState, "ACTIVE_RUNS_HEARTBEAT_SECONDS", 0.05):
            try:
                record = live.create_run("verify", {"prompt": "long"})
                first = self._marker()
                self.assertEqual(first.get("pid"), os.getpid())
                self.assertTrue(str(first.get("generation", "")).startswith(
                    str(os.getpid()) + "-"))
                time.sleep(0.12)
                live._publish_active_runs()
                later = self._marker()
                self.assertEqual(later["count"], 1)
                self.assertGreater(later["updated_at"], first["updated_at"])
                self.assertTrue(live._active_runs_heartbeat.is_alive())
            finally:
                gate.set()
                # Keep the interval patch active until the worker has stopped:
                # the loop may otherwise read the 10 s default against the 5 s
                # test wait, which is the fixture race.
                self.assertTrue(_wait(lambda: not live._active_runs_heartbeat.is_alive()))
                self.assertEqual(self._marker()["count"], 0)
                self.assertTrue(os.path.exists(
                    self.history / "ui_runs" / (record["id"] + ".json")))

    def test_deferred_provider_spend_result_is_a_named_error_run(self):
        live = UiState(history_dir=self.history)
        with mock.patch.dict(ui_server.RUNNERS, {
            "verify": lambda *a: {
                "status": "deferred",
                "error_kind": "provider_spend_limit",
                "defer_reason": "Upstream provider spend limit exhausted (HTTP 402).",
            }
        }):
            record = live.create_run("verify", {"prompt": "q"})
            self.assertTrue(_wait(lambda: record["finished_at"] is not None))
            record["thread"].join(timeout=5)
        self.assertEqual(record["status"], "error")
        self.assertEqual(record["error_kind"], "provider_spend_limit")
        self.assertIn("HTTP 402", record["error"])

    def test_heartbeat_interval_is_snapshotted_when_worker_starts(self):
        gate = threading.Event()
        live = UiState(history_dir=self.history)
        with mock.patch.dict(ui_server.RUNNERS,
                             {"verify": lambda *a: (gate.wait(5), {"status": "ok"})[1]}):
            try:
                with mock.patch.object(UiState, "ACTIVE_RUNS_HEARTBEAT_SECONDS", 0.05):
                    record = live.create_run("verify", {"prompt": "long"})
                    first = self._marker()
                self.assertTrue(_wait(
                    lambda: self._marker()["updated_at"] > first["updated_at"],
                    1.0), "heartbeat worker did not publish its first interval")
                second = self._marker()
                with mock.patch.object(UiState, "ACTIVE_RUNS_HEARTBEAT_SECONDS", 10.0):
                    self.assertTrue(_wait(
                        lambda: self._marker()["updated_at"] > second["updated_at"],
                        1.0), "heartbeat worker reread a changed class interval")
                    self.assertEqual(self._marker()["count"], 1)
                    self.assertTrue(live._active_runs_heartbeat.is_alive())
            finally:
                gate.set()
                record["thread"].join(timeout=5)
                live.stop_active_runs_heartbeat()

    def test_managed_idle_heartbeat_is_fresh_until_close(self):
        live = UiState(history_dir=self.history)
        with mock.patch.object(UiState, "ACTIVE_RUNS_HEARTBEAT_SECONDS", 0.03):
            try:
                live.start_active_runs_heartbeat()
                first = self._marker()
                self.assertEqual(first["count"], 0)
                self.assertTrue(_wait(lambda: self._marker()["updated_at"] > first["updated_at"]))
                self.assertEqual(self._marker()["count"], 0)
            finally:
                live.stop_active_runs_heartbeat()
        self.assertFalse(live._active_runs_heartbeat.is_alive())

    def test_admission_and_publication_serialize_under_same_lock(self):
        live = UiState(history_dir=self.history)
        entered = threading.Event()
        release = threading.Event()
        seen = []
        writer = None
        worker = None
        record = None

        def fake_write(running):
            seen.append(list(running))
            if len(seen) == 1:
                entered.set()
                release.wait(5)

        try:
            with mock.patch.object(live, "_write_active_runs", side_effect=fake_write), \
                 mock.patch.dict(ui_server.RUNNERS, {"verify": lambda *a: {"status":"ok"}}):
                writer = threading.Thread(target=live._publish_active_runs)
                writer.start()
                self.assertTrue(entered.wait(2))
                admitted = []
                worker = threading.Thread(
                    target=lambda: admitted.append(
                        live.create_run("verify", {"prompt": "test"})))
                worker.start()
                try:
                    time.sleep(0.05)
                    self.assertEqual(admitted, [])
                    self.assertEqual(live.runs, {})
                finally:
                    release.set()
                    writer.join(5)
                    worker.join(5)
                self.assertFalse(writer.is_alive())
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(admitted), 1)
                record = admitted[0]
                self.assertTrue(any(record["id"] in row for row in seen))
                run_thread = record["thread"]
                run_thread.join(5)
                self.assertFalse(run_thread.is_alive())
                self.assertEqual(record["status"], "ok")
                self.assertIsNotNone(record["finished_at"])
                saved = json.loads(
                    (self.history / "ui_runs" /
                     (record["id"] + ".json")).read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "ok")
                self.assertIsNotNone(saved.get("finished_at"))
                self.assertIsNotNone(saved.get("result"))
        finally:
            release.set()
            if writer is not None and writer.is_alive():
                writer.join(5)
            if worker is not None and worker.is_alive():
                worker.join(5)
            if record is not None:
                thread = record.get("thread")
                if isinstance(thread, threading.Thread) and thread.is_alive():
                    thread.join(5)
            live.stop_active_runs_heartbeat()

    def test_terminal_record_persists_through_real_drain_and_restart(self):
        from harness.errors import HarnessError

        live = UiState(history_dir=self.history)
        live.start_active_runs_heartbeat()
        try:
            with mock.patch.dict(
                    ui_server.RUNNERS,
                    {"verify": lambda *a: {"status": "ok", "answer": "done"}}):
                record = live.create_run("verify", {"prompt": "native drain"})
                record["thread"].join(5)
                self.assertFalse(record["thread"].is_alive())
                self.assertEqual(record["status"], "ok")
                run_id = record["id"]
                path = self.history / "ui_runs" / (run_id + ".json")
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "ok")
                self.assertEqual(saved["result"]["answer"], "done")
            now = time.time()
            (self.supervisor / "drain.json").write_text(json.dumps({
                "target_pid": os.getpid(), "reason": "sustained_overrun",
                "requested_at": now, "deadline_at": now + 30,
            }), encoding="utf-8")
            with self.assertRaises(HarnessError):
                live.create_run("verify", {"prompt": "blocked during drain"})
            restarted = UiState(history_dir=self.history)
            self.assertEqual(restarted.recovered_ui_runs(), [])
            self.assertNotIn(
                run_id,
                [item["id"] for item in restarted.recovered_requests()])
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "ok")
            self.assertEqual(saved["result"]["answer"], "done")
        finally:
            live.stop_active_runs_heartbeat()

    def test_supervisor_drains_active_runs_before_memory_bound_restart(self):
        script = (Path(__file__).resolve().parents[1] / "scripts"
                  / "windows_harness_service.ps1").read_text(encoding="utf-8")
        self.assertIn("function Get-ActiveRunCount", script)
        self.assertIn("'active_runs.json'", script)
        self.assertIn("BOUND drain pid={0}", script)
        self.assertIn("action=restart_timeout", script)
        self.assertIn("$script:boundDrainMaxSeconds = 120", script)
        self.assertIn("$runState = Get-ActiveRunState", script)
        self.assertIn("$activeRuns = [int]$runState.Count", script)
        self.assertIn(
            "$script:boundDrainSince -eq [DateTime]::MinValue -or", script)
        self.assertIn("ACTIVE_RUNS_HEARTBEAT_SECONDS = 10.0",
                      (Path(__file__).resolve().parents[1] / "harness"
                       / "server.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
