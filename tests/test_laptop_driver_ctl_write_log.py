"""C2 — the ctl authority path's append-only control write log.

R5 Instance A: a control write that bypassed the ctl authority path
silently no-opped and was attested as done; control claims were
checkable only against mtime, which cannot evidence a write. The cure
routes every control-record write in ``harness.laptop_driver_ctl``
through one choke point that appends a line to the write log beside
the record -- path, writer, action, before/after sha256 of the
record's bytes, the record's ``updated_by``, timestamp -- so a claim
about control state is checkable against writes, and the log's hash
chain (each entry's before is the previous entry's after) makes a
write that happened outside the authority path itself the finding.
"""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from harness import laptop_driver_ctl as ctl


class ControlWriteLogTests(unittest.TestCase):

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.control = Path(self._tmp.name) / "control.json"
        patcher = mock.patch.object(ctl, "control_path",
                                    return_value=self.control)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _entries(self):
        log = ctl.control_write_log_path()
        if not log.is_file():
            return []
        return [json.loads(line)
                for line in log.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_a_write_appends_one_entry_with_the_commissioned_fields(self):
        ctl._write_control_record(
            {"enabled": False, "updated_by": "cli"}, action="stop")
        entries = self._entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["path"], str(self.control))
        self.assertEqual(entry["writer"], "harness.laptop_driver_ctl")
        self.assertEqual(entry["action"], "stop")
        self.assertIsNone(entry["before_sha256"])
        self.assertEqual(
            entry["after_sha256"],
            hashlib.sha256(self.control.read_bytes()).hexdigest())
        self.assertEqual(entry["updated_by"], "cli")
        self.assertTrue(entry["timestamp"].endswith("Z"))

    def test_entries_chain_and_the_log_is_append_only(self):
        ctl._write_control_record(
            {"enabled": True, "updated_by": "start-1"}, action="start")
        ctl._write_control_record(
            {"enabled": False, "updated_by": "stop-1"}, action="stop")
        entries = self._entries()
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[1]["before_sha256"],
                         entries[0]["after_sha256"])
        self.assertEqual(entries[1]["updated_by"], "stop-1")
        self.assertEqual(
            entries[1]["after_sha256"],
            hashlib.sha256(self.control.read_bytes()).hexdigest())

    def test_an_unloggable_write_raises_rather_than_attesting(self):
        # The log path occupied by a directory: the append cannot land,
        # so the write must fail loudly instead of proceeding unlogged.
        ctl.control_write_log_path().mkdir(parents=True)
        with self.assertRaises(OSError):
            ctl._write_control_record(
                {"enabled": False, "updated_by": "cli"}, action="stop")

    def test_no_control_write_site_bypasses_the_choke_point(self):
        source = Path(ctl.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_atomic_write_json(control_path()", source)
        self.assertGreaterEqual(source.count("_write_control_record(ctl"), 3)


if __name__ == "__main__":
    unittest.main()
