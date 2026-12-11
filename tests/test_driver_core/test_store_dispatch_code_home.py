"""The intake leg of the Step 3 floor gate (Segmentation RCA).

A dispatch that names a code home is judged at intake against the
canon marker (driver_core/UPSTREAM.json): a non-canonical home --
above all the retired upstream named as a code source -- is refused
by file_dispatch before any record is written, with the canon
verdict. A dispatch naming no code home is untouched.
"""
import tempfile
import unittest
from pathlib import Path

from driver_core import store_dispatch
from scripts import driver_state_store as state_store

SHA = "9f073d69a8f2059f4c14f75d8b52dbdc483e1fac"


class CodeHomeIntakeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = state_store.Store(
            root=Path(self._tmp.name) / "state", sha=SHA)

    def file(self, payload, dispatch_id="code-home-1"):
        return store_dispatch.file_dispatch(
            self.store, dispatch_id, kind="gui_task",
            payload=payload, lane="lane-1")

    def assert_refused(self, payload):
        with self.assertRaises(store_dispatch.DispatchRefused) as ctx:
            self.file(payload)
        # The refusal is at intake: no record was written.
        self.assertIsNone(self.store.read("dispatch", "code-home-1"))
        return str(ctx.exception)

    def test_the_retired_home_as_a_code_home_is_refused(self):
        message = self.assert_refused(
            {"code_home": "Treystu/driver-core", "text": "x"})
        self.assertIn("canon is", message)
        self.assertIn("retired upstream", message)
        self.assertIn("Treystu/harness", message)

    def test_the_retired_home_as_a_source_is_refused(self):
        self.assert_refused(
            {"source": "https://github.com/Treystu/driver-core"})

    def test_the_retired_home_nested_in_the_payload_is_refused(self):
        self.assert_refused(
            {"task": {"repository": "Treystu/driver-core"}})

    def test_the_retired_home_in_a_structured_code_home_is_refused(self):
        self.assert_refused({"code_home": {
            "repository": "Treystu/driver-core",
            "path": "driver_core/"}})

    def test_a_noncanonical_code_home_is_refused(self):
        message = self.assert_refused({"code_home": "Treystu/other"})
        self.assertIn("canon is", message)

    def test_the_canon_home_files(self):
        record, created = self.file({"code_home": "Treystu/harness"})
        self.assertTrue(created)
        record, created = self.file(
            {"code_home": {"repository": "Treystu/harness",
                           "path": "driver_core/"}},
            dispatch_id="code-home-2")
        self.assertTrue(created)

    def test_a_payload_naming_no_code_home_is_untouched(self):
        record, created = self.file(
            {"app": "notepad", "text": "hello", "save_as": None})
        self.assertTrue(created)
        self.assertEqual(record["state"], store_dispatch.STATE_ARMED)

    def test_the_validator_itself(self):
        self.assertIsNone(store_dispatch.validate_dispatch_code_home(
            {"app": "notepad"}))
        with self.assertRaises(store_dispatch.DispatchRefused):
            store_dispatch.validate_dispatch_code_home(
                {"code_home": "Treystu/driver-core"})


if __name__ == "__main__":
    unittest.main()
