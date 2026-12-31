import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from harness import server as ui

class SummaryBoundTests(unittest.TestCase):
    def test_disjoint_ranges_bounded_and_truthfully_expired(self):
        with patch.object(ui,"MAX_EVENT_BUFFER",1), patch.object(ui,"MAX_EVENT_SUMMARY_RANGES",32):
            s=ui.UiState()
            for seq in range(1,40003,2):
                s._on_event({"seq":seq,"type":"fixture","task_id":"a"})
            x=s.event_summary()
            self.assertEqual(x["dropped_total"],20000)
            self.assertEqual(x["first_dropped_seq"],1)
            self.assertEqual(len(x["dropped_ranges"]),32)
            self.assertEqual(x["range_detail_expired_count"],19968)
            self.assertEqual(x["range_detail_expired_through"],39935)
            self.assertFalse(x["range_detail_complete"])
            self.assertLess(len(json.dumps(x)),4096)
            p=s.event_page(0,task_id="a")
            self.assertEqual(p["gap"]["resume_after"],39999)
            self.assertFalse(p["gap"]["global_range_detail_complete"])
            self.assertEqual(p["dropped_ranges_scope"],"global")
            self.assertEqual(len(p["dropped_ranges"]),32)
            self.assertEqual(p["events"][0]["seq"],40001)
            self.assertNotIn("gap",s.event_page(39999,task_id="a"))
    def test_coalesced_writes_flush_and_explicit_failure(self):
        with tempfile.TemporaryDirectory() as d, patch.object(ui,"MAX_EVENT_BUFFER",1), patch.object(ui,"EVENT_SUMMARY_WRITE_INTERVAL_SEC",100000):
            s=ui.UiState(history_dir=d)
            dest=Path(d)/ui.EVENT_SUMMARY_FILENAME
            s._on_event({"seq":1,"type":"fixture"})
            for i in range(2,101):
                s._on_event({"seq":i,"type":"fixture"})
            self.assertEqual(json.loads(dest.read_text())["last_seq"],1)
            self.assertEqual(s.event_page(0)["last_seq"],100)
            summary=json.loads(dest.read_text())
            self.assertEqual(summary["durable_summary_persisted_seq"],100)
            self.assertEqual(summary["dropped_total"],99)
            s._on_event({"seq":101,"type":"fixture"})
            with patch.object(ui.os,"replace",side_effect=OSError("fixture")):
                x=s.event_summary()
            self.assertTrue(x["durable_summary_write_error"])
            self.assertEqual(x["durable_summary_persisted_seq"],100)
            self.assertEqual(json.loads(dest.read_text())["last_seq"],100)
            self.assertEqual(list(Path(d).glob(".*.tmp")),[])
            x=s.event_summary()
            self.assertFalse(x["durable_summary_write_error"])
            self.assertEqual(x["durable_summary_persisted_seq"],101)
            self.assertEqual(json.loads(dest.read_text())["last_seq"],101)
    def test_gap_and_ranges_same_snapshot_after_decode(self):
        with patch.object(ui,"MAX_EVENT_BUFFER",1):
            s=ui.UiState()
            s._on_event({"seq":1,"type":"fixture"})
            s._on_event({"seq":2,"type":"fixture"})
            real=json.loads
            def during_decode(*args,**kwargs):
                s._on_event({"seq":3,"type":"fixture"})
                return real(*args,**kwargs)
            with patch.object(ui.json,"loads",side_effect=during_decode):
                p=s.event_page(0)
            self.assertEqual(p["gap"]["resume_after"],1)
            self.assertEqual(p["dropped_ranges"],[{"start":1,"end":1}])
            self.assertEqual(p["events"][0]["seq"],2)
            self.assertEqual(s.event_page(0)["gap"]["resume_after"],2)
