"""The one session-registry resolver (K6b, gate c.7463072615).

Measured 2026-12-06: the dispatch resolved the watch-root copy while a pinned
watch wrote the runtime copy, so the same host held 5 lanes in one file and 3 in
the other, with two dispatch pointers nulled in the root copy. These tests pin
the single resolution order (env -> pinned home parent -> installed runtime copy)
and the two behaviours the ruling depends on: both modules import the one
resolver, and a retirement pointer cannot read as a bound lane.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from driver_core import session_registry
from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_watch as watch


def _clean_env(**extra):
    """An environment with the two registry variables removed, then extras set."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("HARNESS_SESSION_REGISTRY", "HARNESS_DRIVER_RUNTIME_ROOT")}
    env.update(extra)
    return patch.dict(os.environ, env, clear=True)


class ResolutionOrderTests(unittest.TestCase):
    def test_both_modules_import_the_one_resolver(self):
        self.assertIs(dispatch.session_registry, session_registry)
        self.assertIs(watch.session_registry, session_registry)

    def test_the_env_override_addresses_its_own_registry(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            with _clean_env(HARNESS_SESSION_REGISTRY=str(target)):
                self.assertEqual(session_registry.registry_path(), target)
                self.assertEqual(dispatch.session_registry_path(), target)
                self.assertEqual(watch.session_registry_path(), target)

    def test_a_pinned_home_resolves_the_runtime_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / "runtime" / "f602d4539971"
            with _clean_env(HARNESS_DRIVER_RUNTIME_ROOT=str(home)):
                expected = Path(folder) / "runtime" / "session-registry.json"
                self.assertEqual(session_registry.registry_path(), expected)
                self.assertEqual(dispatch.session_registry_path(), expected)
                self.assertEqual(watch.session_registry_path(), expected)

    def test_installed_default_is_the_runtime_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            with _clean_env():
                with mock.patch.object(Path, "home", return_value=Path(folder)):
                    expected = (Path(folder) / ".harness" / "driver-watch"
                                / "runtime" / "session-registry.json")
                    self.assertEqual(session_registry.installed_path(), expected)
                    self.assertEqual(session_registry.registry_path(), expected)
                    self.assertEqual(dispatch.session_registry_path(), expected)
                    self.assertEqual(watch.session_registry_path(), expected)


class RetirementPointerTests(unittest.TestCase):
    def test_a_pointer_shaped_root_holds_the_claim(self):
        # The post-fence root write replaces the 3-lane mirror with a pointer.
        # An old reader that still opens it must find no lane and hold, never
        # bind a session from a document that no longer carries lanes.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session-registry.json"
            path.write_text(json.dumps({
                "superseded": True,
                "authoritative": "runtime/session-registry.json",
                "since": "2026-12-06T00:00:00Z",
                "ruling": "c.7463072615",
            }), encoding="utf-8")
            with _clean_env(HARNESS_SESSION_REGISTRY=str(path)):
                self.assertEqual(dispatch.recorded_session_uuid("2ae32937"), "")
                self.assertEqual(watch.session_of_record("2ae32937"), {})


class DispatchWritesAuthoritativeCopyTests(unittest.TestCase):
    def test_a_dispatch_binding_lands_where_the_watch_reads_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session-registry.json"
            with _clean_env(HARNESS_SESSION_REGISTRY=str(path)):
                entry = dispatch.record_session_uuid(
                    "lane-x", "11111111-2222-4333-8444-555555555555",
                    source="resolver-test")
                self.assertEqual(entry["uuid"],
                                 "11111111-2222-4333-8444-555555555555")
                stored = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(stored["lane-x"]["uuid"], entry["uuid"])
                self.assertTrue(path.with_suffix(".jsonl").exists())
                self.assertEqual(watch.session_of_record("lane-x")["uuid"],
                                 entry["uuid"])


if __name__ == "__main__":
    unittest.main()
