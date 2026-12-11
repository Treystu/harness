"""#1106: the GUI event ring is bounded by count AND bytes, and says what it lost.

Before this cure the ring held 4000 events with no byte bound. One event may
carry a full prompt or answer, so 4000 events of 5 MB is 20 GB, which is the
shape of the 21 GB server measured on 2026-12-10. Every poll also copied the
whole ring before filtering. These tests feed far more bytes than the ring may
keep, through the same sink the server installs, and read them back through the
same route function the browser calls.
"""
import time
import tracemalloc
import unittest
from unittest import mock

from harness import events as event_bus
from harness import server as ui_server


class _Route:
    """The smallest handler that can run one route: it needs a reply slot."""

    def __init__(self, ui):
        self.ui = ui
        self.sent = None
        self.code = None

    def _send_json(self, payload, code=200, close=False):
        self.sent, self.code = payload, code
        return payload


class EventRingBoundTests(unittest.TestCase):
    def setUp(self):
        self.ui = ui_server.UiState()
        self.ui.install_event_sink()
        self.addCleanup(self.ui.uninstall_event_sink)

    def _route(self, after):
        handler = _Route(self.ui)
        ui_server.UiRequestHandler._api_events(handler, {"after": [str(after)]})
        self.assertEqual(handler.code, 200)
        return handler.sent

    def test_normal_client_reads_its_events_with_the_same_fields(self):
        for n in range(3):
            event_bus.emit("demo_step", n=n)
        payload = self._route(0)
        # The same two fields the browser already reads, and no gap marker
        # when nothing was lost.
        self.assertEqual(set(payload), {"events", "last_seq"})
        self.assertEqual([e["n"] for e in payload["events"]], [0, 1, 2])
        self.assertEqual(payload["last_seq"], payload["events"][-1]["seq"])
        for event in payload["events"]:
            self.assertTrue({"ts", "seq", "type", "n"} <= set(event))
        self.assertEqual(payload["events"][0]["type"], "demo_step")
        # Cursor at the end: empty read, cursor unchanged, still no marker.
        empty = self._route(payload["last_seq"])
        self.assertEqual(empty["events"], [])
        self.assertEqual(empty["last_seq"], payload["last_seq"])
        self.assertNotIn("gap", empty)

    def test_oversized_event_is_truncated_and_says_so(self):
        body = "z" * (4 * ui_server.MAX_EVENT_PAYLOAD_BYTES)
        event_bus.emit("big_answer", answer=body)
        stored = self.ui.events[-1]
        self.assertTrue(stored["truncated"])
        self.assertEqual(stored["truncation"], ui_server.EVENT_TRUNCATION_MARKER)
        self.assertGreater(stored["original_bytes"],
                           ui_server.MAX_EVENT_PAYLOAD_BYTES)
        self.assertLessEqual(ui_server._compact_event_bytes(stored),
                             ui_server.MAX_EVENT_PAYLOAD_BYTES)
        self.assertLessEqual(self.ui._event_sizes[-1],
                             ui_server.MAX_EVENT_PAYLOAD_BYTES)
        # Identity survives the cut, so the reader can still place the event.
        self.assertEqual(stored["type"], "big_answer")
        self.assertIn("seq", stored)
        self.assertIn("ts", stored)
        payload = self._route(0)
        self.assertTrue(payload["events"][-1]["truncated"])

    def test_far_more_bytes_than_the_cap_fed_through_the_sink(self):
        chunk = "x" * 16384
        fed = 0
        started = time.time()
        tracemalloc.start()
        for n in range(20000):
            # A distinct string each time: a shared object would hide retention.
            payload = chunk + f"{n:05d}"
            event_bus.emit("chat_delta", n=n, chunk=payload)
            fed += len(payload.encode())
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        elapsed = round(time.time() - started, 2)
        self.assertGreater(fed, 30 * ui_server.MAX_EVENT_BYTES)
        self.assertLessEqual(len(self.ui.events), ui_server.MAX_EVENT_BUFFER)
        self.assertLessEqual(self.ui._event_bytes, ui_server.MAX_EVENT_BYTES)
        # The byte cap, not the count cap, is what binds at this payload size.
        self.assertLess(len(self.ui.events), ui_server.MAX_EVENT_BUFFER)
        self.assertLess(peak, 64 * 1024 * 1024)

        payload = self._route(0)
        retained = len(payload["events"])
        self.assertEqual(retained, len(self.ui.events))
        gap = payload["gap"]
        self.assertEqual(gap["dropped"], 20000 - retained)
        self.assertEqual(gap["oldest_seq"], payload["events"][0]["seq"])
        self.assertEqual(gap["resume_after"], gap["oldest_seq"] - 1)
        # The answer stays correct under the bound.
        seqs = [e["seq"] for e in payload["events"]]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(seqs[-1], payload["last_seq"])
        self.assertEqual(payload["events"][-1]["n"], 19999)

        # A client that resumes from the marker is owed no gap.
        resumed = self._route(gap["resume_after"])
        self.assertNotIn("gap", resumed)
        self.assertEqual(len(resumed["events"]), retained)
        self.assertEqual(resumed["events"][0]["seq"], gap["oldest_seq"])
        self.assertEqual(resumed["events"][-1]["seq"], payload["last_seq"])

        # A poll that has nothing new copies nothing: 50 such polls stay tiny.
        tracemalloc.start()
        for _ in range(50):
            tail = self._route(payload["last_seq"] - 5)
        tail_peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertEqual(len(tail["events"]), 5)
        self.assertLess(tail_peak, 2 * 1024 * 1024)
        print(f"[#1106] fed={fed / 1048576:.1f} MiB retained="
              f"{self.ui._event_bytes} B events={retained} peak="
              f"{peak / 1048576:.1f} MiB tail_poll_peak="
              f"{tail_peak / 1024:.0f} KiB elapsed={elapsed}s")

    def test_a_small_second_string_stops_the_clipping_loop(self):
        # The clip loop stops as soon as the event fits again, so the second
        # (small) field is not touched. Without this the loop's break is never
        # executed, and the audit's changed-line coverage says so.
        big = "a" * ui_server.MAX_EVENT_PAYLOAD_BYTES
        small = "note-" * 2
        event_bus.emit("two_strings", answer=big, note=small)
        stored = self.ui.events[-1]
        self.assertTrue(stored["truncated"])
        self.assertEqual(stored["note"], small)
        self.assertEqual(stored["type"], "two_strings")
        self.assertLessEqual(ui_server._compact_event_bytes(stored),
                             ui_server.MAX_EVENT_PAYLOAD_BYTES)

    def test_a_payload_with_no_string_field_keeps_identity_and_lists_dropped(self):
        # Every field is a non-string, so no string can be clipped. The event
        # is still bounded and still tells the reader what it lost.
        blob = ["y" * 64 for _ in range(8000)]
        event_bus.emit("bulk", blob=blob)
        stored = self.ui.events[-1]
        self.assertTrue(stored["truncated"])
        self.assertEqual(stored["truncation"], ui_server.EVENT_TRUNCATION_MARKER)
        self.assertIn("blob", stored["dropped_fields"])
        self.assertGreater(stored["original_bytes"],
                           ui_server.MAX_EVENT_PAYLOAD_BYTES)
        self.assertEqual(stored["type"], "bulk")
        self.assertIn("seq", stored)
        self.assertIn("ts", stored)
        self.assertLessEqual(ui_server._compact_event_bytes(stored),
                             ui_server.MAX_EVENT_PAYLOAD_BYTES)

    def test_run_stream_also_carries_the_gap_marker(self):
        # The per-run stream reads the same ring, so it owes the same marker.
        self.ui.runs["run-1"] = {"task_id": "task-1", "status": "running"}
        chunk = "x" * 16384
        for n in range(600):
            event_bus.emit("chat_delta", task_id="task-1", n=n, chunk=chunk)
        handler = _Route(self.ui)
        ui_server.UiRequestHandler._api_run_sub(
            handler, "run-1", "events", {"after": ["0"]})
        self.assertEqual(handler.code, 200)
        self.assertIn("gap", handler.sent)
        self.assertGreater(len(handler.sent["events"]), 0)
        self.assertEqual(handler.sent["events"][-1]["n"], 599)


class WatchStatusRouteTests(unittest.TestCase):
    def test_watch_status_route_returns_the_status_record_unchanged(self):
        fixture = {"state": "stopped", "enabled": False,
                   "stop_authority": "owner", "dispatch_issue": 1106,
                   "detail": ""}
        handler = _Route(None)
        with mock.patch("harness.laptop_driver_ctl.driver_watch_status",
                        return_value=fixture):
            ui_server.UiRequestHandler._api_driver_watch_status(handler)
        self.assertEqual(handler.code, 200)
        self.assertEqual(handler.sent, fixture)


if __name__ == "__main__":
    unittest.main()
