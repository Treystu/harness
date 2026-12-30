"""#1112: event memory has a byte bound and reports exactly what it dropped.

The old ring kept 4000 events regardless of size.  A run of 5000 events of
16 KiB kept 62.8 MiB resident and returned a silently shorter list from
sequence 1001 with no marker.  The cure adds a byte bound, truncates a single
oversized event visibly, persists a durable summary with dropped sequence
ranges, and makes every read name the exact gap by range.
"""
import json
import os
import tempfile
import tracemalloc
import unittest
from pathlib import Path

from harness import events as event_bus
from harness import server as ui_server


class _Route:
    """The smallest handler that can run one event route."""

    def __init__(self, ui):
        self.ui = ui
        self.sent = None
        self.code = None

    def _send_json(self, payload, code=200, close=False):
        self.sent, self.code = payload, code
        return payload


def _range_pairs(ranges):
    pairs = []
    for item in ranges:
        if isinstance(item, dict):
            pairs.append((item["start"], item["end"]))
        else:
            pairs.append((item[0], item[1]))
    return pairs


class EventMemoryBoundTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="event-memory-")
        self.addCleanup(self._tmp.cleanup)
        self.ui = ui_server.UiState(history_dir=self._tmp.name)
        self.ui.install_event_sink()
        self.addCleanup(self.ui.uninstall_event_sink)

    def _route(self, after):
        handler = _Route(self.ui)
        ui_server.UiRequestHandler._api_events(handler, {"after": [str(after)]})
        self.assertEqual(handler.code, 200)
        return handler.sent

    def test_5000_events_are_bounded_reported_and_durable(self):
        chunk = "x" * 16384
        first_seq = event_bus._seq + 1
        started_tracing = not tracemalloc.is_tracing()
        if started_tracing:
            tracemalloc.start()
        else:
            tracemalloc.reset_peak()
        try:
            for n in range(5000):
                # Distinct payload each time so sharing cannot hide retention.
                event_bus.emit("chat_delta", n=n, chunk=chunk + f"{n:05d}")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            if started_tracing:
                tracemalloc.stop()

        self.assertLessEqual(len(self.ui.events), ui_server.MAX_EVENT_BUFFER)
        self.assertLessEqual(self.ui._event_bytes, ui_server.MAX_EVENT_BYTES)
        # The byte bound binds before the count cap at 16 KiB per event.
        self.assertLess(len(self.ui.events), ui_server.MAX_EVENT_BUFFER)
        self.assertLess(peak, 32 * 1024 * 1024)
        self.assertEqual(len(self.ui.events), 5000 - self.ui._dropped_events)

        retained_seqs = [e["seq"] for e in self.ui.events]
        self.assertEqual(retained_seqs[-1], first_seq + 4999)
        expected_dropped = list(range(first_seq, retained_seqs[0]))

        payload = self._route(0)
        self.assertEqual(len(payload["events"]), len(self.ui.events))
        returned_seqs = [e["seq"] for e in payload["events"]]
        self.assertEqual(returned_seqs, retained_seqs)
        self.assertTrue(set(returned_seqs).isdisjoint(expected_dropped))
        gap = payload["gap"]
        self.assertEqual(gap["dropped"], len(expected_dropped))
        self.assertEqual(gap["oldest_seq"], retained_seqs[0])
        self.assertEqual(gap["resume_after"], retained_seqs[0] - 1)
        expected_range = [(first_seq, retained_seqs[0] - 1)]
        pairs = _range_pairs(gap["dropped_ranges"])
        self.assertEqual(pairs, expected_range)
        # The range does not claim any retained sequence was dropped.
        for start, end in pairs:
            self.assertTrue(set(returned_seqs).isdisjoint(range(start, end + 1)))

        # A client that resumes from the marker is owed no gap.
        resumed = self._route(gap["resume_after"])
        self.assertNotIn("gap", resumed)
        self.assertEqual([e["seq"] for e in resumed["events"]], retained_seqs)

        # The durable summary is on disk and names the same dropped ranges.
        summary_path = Path(self._tmp.name) / "event_summary.json"
        self.assertTrue(summary_path.exists())
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(summary["dropped_events"], len(expected_dropped))
        self.assertEqual(_range_pairs(summary["dropped_ranges"]),
                         expected_range)
        self.assertEqual(summary["oldest_seq"], retained_seqs[0])
        self.assertLessEqual(summary["retained_bytes"],
                             ui_server.MAX_EVENT_BYTES)
        self.assertEqual(self.ui.event_summary()["dropped_ranges"],
                         summary["dropped_ranges"])

    def test_oversized_event_is_truncated_visibly_not_dropped(self):
        body = "z" * (4 * ui_server.MAX_EVENT_PAYLOAD_BYTES)
        event_bus.emit("big_answer", answer=body)
        stored = self.ui.events[-1]
        self.assertTrue(stored["truncated"])
        self.assertEqual(stored["truncation"],
                         ui_server.EVENT_TRUNCATION_MARKER)
        self.assertGreater(stored["original_bytes"],
                           ui_server.MAX_EVENT_PAYLOAD_BYTES)
        self.assertLessEqual(ui_server._compact_event_bytes(stored),
                             ui_server.MAX_EVENT_PAYLOAD_BYTES)
        self.assertEqual(stored["type"], "big_answer")
        self.assertIn("seq", stored)
        self.assertIn("ts", stored)


if __name__ == "__main__":
    unittest.main()
