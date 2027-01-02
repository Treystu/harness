"""A question must leave no live HTTP worker child behind.

The server transport uses a warm worker child for all provider calls in a
question.  If that worker belongs to a process-wide pool, a cancelled or
finished question returns while the child is still alive.  These tests track
every child spawned during one question and assert all are reaped before the
question returns.
"""
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from harness import osal
from harness import server as ui_server
from harness.config import load_settings
from harness.errors import ToolCancelled
from harness.routing_table import SNAPSHOT_PRICE_TABLE

MODEL = "deepseek/deepseek-v4.1-flash"


def _jev_answers(questions):
    answers = {}
    for name, question in (questions or {}).items():
        qtype = question.get("type")
        if qtype == "noul":
            low = name in ("iteration_required", "plan_required")
            value = 0.05 if low else 0.95
            answers[name] = {
                "type": "noul", "noul": value,
                "probabilities": {"pass": value,
                                  "fail": round(1.0 - value, 6)},
            }
        elif qtype == "choice":
            criteria = question.get("criteria", {}) or {}
            picked = ("direct_answer" if "direct_answer" in criteria
                      else next(iter(criteria), "direct"))
            answers[name] = {
                "type": "choice", "choice": picked,
                "probabilities": {k: (1.0 if k == picked else 0.0)
                                  for k in criteria} or {picked: 1.0},
                "confidence": 0.9,
            }
    return answers


class _Provider(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json(200, {"data": {"label": "worker-test", "limit": 1.0,
                                  "limit_remaining": 0.9,
                                  "limit_reset": "daily"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if "systemone" in self.path or "jev" in self.path:
            self._json(200, {"answers": _jev_answers(
                payload.get("questions")), "model": "jev-latest",
                "usage": {"input_tokens": 50, "output_tokens": 5}})
            return
        self._json(200, {
            "choices": [{"message": {"content": "17 * 23 = 391."},
                         "finish_reason": "stop"}],
            "usage": {"cost": 0.0, "prompt_tokens": 20,
                      "completion_tokens": 5},
        })


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WorkerChildReapingTests(unittest.TestCase):
    def _start_provider(self):
        httpd = _Server(("127.0.0.1", 0), _Provider)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def _question_context(self):
        port = self._start_provider()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = load_settings({
            "panel_pool": MODEL, "panel": MODEL, "judge": MODEL,
            "use_free": False, "allow_escalation": False, "max_cost": 0.05,
            "jev_api_key": "jev-test-key",
            "jev_endpoint": f"http://127.0.0.1:{port}/systemone",
            "ledger_path": str(Path(tmp.name) / "ledger.jsonl"),
        })
        saved = SNAPSHOT_PRICE_TABLE.get(MODEL)
        SNAPSHOT_PRICE_TABLE.setdefault(MODEL, {
            "prompt_per_token": 1.3e-7, "completion_per_token": 5.9e-7,
            "tier": "T1"})

        def restore_price():
            if saved is None:
                SNAPSHOT_PRICE_TABLE.pop(MODEL, None)

        self.addCleanup(restore_price)
        patches = [
            mock.patch.object(ui_server, "load_settings",
                              return_value=settings),
            mock.patch("harness.chat.OPENROUTER_CHAT_URL",
                       f"http://127.0.0.1:{port}/chat/completions"),
            mock.patch("harness.spend.OPENROUTER_KEY_URL",
                       f"http://127.0.0.1:{port}/key"),
            mock.patch("harness.config.resolve_api_key",
                       return_value="sk-or-test-key"),
            mock.patch("harness.session.resolve_api_key",
                       return_value="sk-or-test-key"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        children = []
        real_spawn = osal.spawn_piped_process

        def track_child(argv, **kwargs):
            child = real_spawn(argv, **kwargs)
            children.append(child)
            return child

        tracker = mock.patch("harness.osal.spawn_piped_process",
                             side_effect=track_child)
        tracker.start()
        self.addCleanup(tracker.stop)

        def reap_leftovers():
            for child in children:
                if child.poll() is None:
                    osal.kill_and_reap(child)

        self.addCleanup(reap_leftovers)
        return children

    def test_cancelled_question_leaves_no_live_worker_child(self):
        children = self._question_context()
        cancel = threading.Event()
        import harness.simple_answer_lifecycle as simple_mod
        original_policy_for = simple_mod.policy_for

        def cancel_after_key_verify(*args, **kwargs):
            cancel.set()
            return original_policy_for(*args, **kwargs)

        with mock.patch.object(simple_mod, "policy_for",
                               side_effect=cancel_after_key_verify):
            with self.assertRaises(ToolCancelled):
                ui_server.run_chat_task(
                    "ui/reap-cancel",
                    {"prompt": "What is 17 * 23?",
                     "session_id": "reap-cancel-session",
                     "allow_paid": False, "web": False},
                    cancel.is_set)
        live = [child for child in children if child.poll() is None]
        self.assertGreaterEqual(len(children), 1,
                                "question did not start a worker child")
        self.assertEqual(live, [], "cancelled question left live worker child")

    def test_finished_question_leaves_no_live_worker_child(self):
        children = self._question_context()
        result = ui_server.run_chat_task(
            "ui/reap-finish",
            {"prompt": "What is 17 * 23?",
             "session_id": "reap-finish-session",
             "allow_paid": False, "web": False},
            lambda: False)
        self.assertEqual(result.get("status"), "ok")
        live = [child for child in children if child.poll() is None]
        self.assertGreaterEqual(len(children), 1,
                                "question did not start a worker child")
        self.assertEqual(live, [], "finished question left live worker child")


if __name__ == "__main__":
    unittest.main()
