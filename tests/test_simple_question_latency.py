"""Replay latency guard for simple questions.

The replay drives ``run_chat_task`` against a loopback provider that returns
HTTP 429 on the first configured model rung, the slow path observed for the
owner's "How far is sydney from cairo?" question.  Simple questions must stay
under 5 seconds; the complex question must emit its phase events while it
runs.
"""
import unittest

from scripts.latency_replay import run_replay


class SimpleQuestionLatencyTests(unittest.TestCase):
    def test_simple_questions_finish_under_five_seconds_in_replay(self):
        results = run_replay(healthy=False, include_complex=False)
        simple = [r for r in results if r["kind"] == "simple"]
        self.assertEqual(len(simple), 3)
        for row in simple:
            with self.subTest(question=row["question"]):
                self.assertEqual(row["status"], "ok")
                self.assertLess(
                    row["wall_s"], 5.0,
                    f"simple question took {row['wall_s']:.3f}s: {row}")

    def test_simple_lane_rotates_on_first_429_without_retry_wait(self):
        results = run_replay(healthy=False, include_complex=False)
        first = results[0]
        self.assertEqual(first["retry_waits_s"], [])
        calls = [(c["kind"], c["status"]) for c in first["provider_calls"]]
        self.assertIn(("chat", 429), calls)
        self.assertIn(("chat", 200), calls)
        self.assertLess(first["phases"]["breakdown"]["provider_retry_wait_s"],
                        0.01)

    def test_complex_question_emits_phases_while_running(self):
        results = run_replay(healthy=False, include_complex=True)
        row = [r for r in results if r["kind"] == "complex"][0]
        self.assertEqual(row["status"], "ok")
        seen = [event["type"] for event in row["events"]]
        for required in ("hourglass_request", "model_request_start",
                         "model_request_end", "request_route_selected",
                         "answer_judged", "hourglass_complete"):
            self.assertIn(required, seen)
        self.assertLess(seen.index("hourglass_request"),
                        seen.index("answer_judged"))
        self.assertLess(seen.index("model_request_start"),
                        seen.index("hourglass_complete"))


if __name__ == "__main__":
    unittest.main()
