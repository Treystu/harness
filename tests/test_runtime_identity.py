"""Tests for the launch-boundary runtime identity gate.

Written before the gate exists: every test here fails while
``driver_core.runtime_identity`` is absent, and the MCP boundary tests fail
while the gate is not wired into ``McpServer._call_tool_impl``.

The gate answers one question, machine-enforced and fail-closed: are the bytes
the driver/worker act is about to run the pinned bytes? It does not answer
whether the tool set, the transport probe or the driver's readiness is right.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from driver_core.runtime_identity import (
    GATED_TOOLS,
    RECEIPT_NAME,
    IdentityRefused,
    Pin,
    UNREADABLE,
    load_pin,
    manifest_digest,
    require_runtime_identity,
)

SHA = "b1aacf53a62d61e820024295a5cde6e329be46cb"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_runtime(root: Path, *, version: str = "0.5.1",
                 name: str = "sovereign-harness", extra: str = "") -> Path:
    """A minimal installed runtime: the code dirs plus dist-info metadata."""
    _write(root / "harness" / "__init__.py", "__version__ = '%s'\n" % version)
    _write(root / "harness" / "mcp.py", "# mcp\n" + extra)
    _write(root / "driver_core" / "__init__.py", "# core\n")
    _write(root / "driver_core" / "watch_readiness.py", "# readiness\n")
    dist = root / ("%s-%s.dist-info" % (name.replace("-", "_"), version))
    _write(dist / "METADATA", "Name: %s\nVersion: %s\n" % (name, version))
    return root


def make_receipt(root: Path, *, sha: str = SHA, digest: str | None = None,
                 version: str = "0.5.1") -> Path:
    """The build receipt a wheel carries: the commit and digest it came from."""
    if digest is None:
        digest = manifest_digest(root)
    dist = root / ("sovereign_harness-%s.dist-info" % version)
    path = dist / RECEIPT_NAME
    path.write_text(json.dumps({"sha": sha, "manifest_digest": digest}),
                    encoding="utf-8")
    return path


def write_pin(tmp: Path, *, sha: str = SHA, digest: str, version: str = "0.5.1",
              name: str = "sovereign-harness", code_root: str | None = None) -> Path:
    pin = {"sha": sha, "manifest_digest": digest, "package": name,
           "version": version}
    if code_root is not None:
        pin["code_root"] = code_root
    path = tmp / "pin.json"
    path.write_text(json.dumps(pin), encoding="utf-8")
    return path


class GateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_runtime(self.tmp / "sp")
        self.digest = manifest_digest(self.root)
        self.pin = Pin(sha=SHA, manifest_digest=self.digest,
                       package="sovereign-harness", version="0.5.1")

    def tearDown(self):
        self._tmp.cleanup()

    # 1 -- a runtime whose HEAD is not the pin
    def test_non_pin_sha_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin,
                                     git_head="0" * 40)
        self.assertEqual(caught.exception.code, "SHA_MISMATCH")

    # 2 -- a git checkout whose HEAD cannot be read
    def test_unknown_unreadable_sha_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin, git_head=UNREADABLE)
        self.assertEqual(caught.exception.code, "SOURCE_UNREADABLE")

    # 3 -- one byte different from the pin
    def test_manifest_mismatch_refuses(self):
        _write(self.root / "harness" / "mcp.py", "# mcp\ntampered\n")
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin, git_head=SHA)
        self.assertEqual(caught.exception.code, "MANIFEST_MISMATCH")

    # 4 -- same files, wrong package version
    def test_version_mismatch_refuses(self):
        bad = Pin(sha=SHA, manifest_digest=self.digest,
                  package="sovereign-harness", version="0.4.2")
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, bad, git_head=SHA)
        self.assertEqual(caught.exception.code, "VERSION_MISMATCH")

    # 5 -- same files, wrong package name
    def test_package_mismatch_refuses(self):
        bad = Pin(sha=SHA, manifest_digest=self.digest,
                  package="some-other-harness", version="0.5.1")
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, bad, git_head=SHA)
        self.assertEqual(caught.exception.code, "PACKAGE_MISMATCH")

    # 6 -- the handoff named a process that is not the live one
    def test_instance_changed_since_handoff_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(
                self.root, self.pin, git_head=SHA,
                expected_identity={"instance": "a" * 32, "process_identity": "windows:111"},
                live_identity={"instance": "b" * 32, "process_identity": "windows:222"},
            )
        self.assertEqual(caught.exception.code, "INSTANCE_CHANGED")

    # 6b -- a handoff with no live process to compare is not a pass
    def test_missing_live_identity_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(
                self.root, self.pin, git_head=SHA,
                expected_identity={"instance": "a" * 32, "process_identity": "windows:111"},
                live_identity=None,
            )
        self.assertEqual(caught.exception.code, "INSTANCE_UNKNOWN")

    # 7 -- the good runtime passes and reports what it proved
    def test_good_runtime_passes(self):
        receipt = require_runtime_identity(
            self.root, self.pin, git_head=SHA,
            expected_identity={"instance": "a" * 32, "process_identity": "windows:111"},
            live_identity={"instance": "a" * 32, "process_identity": "windows:111"},
        )
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["sha"], SHA)
        self.assertEqual(receipt["source_verified_by"], "git-head")
        self.assertEqual(receipt["manifest_digest"], self.digest)
        self.assertEqual(receipt["package"], "sovereign-harness")
        self.assertEqual(receipt["version"], "0.5.1")
        self.assertEqual(receipt["instance"], "a" * 32)

    # 7b -- a wheel has no git; its build receipt names the commit
    def test_wheel_with_receipt_passes(self):
        make_receipt(self.root)
        receipt = require_runtime_identity(self.root, self.pin, git_head=None)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["source_verified_by"], "build-receipt")

    # 7c -- a wheel with no receipt cannot name its commit: refuse
    def test_wheel_without_receipt_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin, git_head=None)
        self.assertEqual(caught.exception.code, "SOURCE_UNKNOWN")

    # 7d -- a receipt that names another commit is a mismatch, not a pass
    def test_receipt_sha_mismatch_refuses(self):
        make_receipt(self.root, sha="0" * 40)
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin, git_head=None)
        self.assertEqual(caught.exception.code, "SHA_MISMATCH")

    # 7e -- a receipt whose digest is not these bytes is refused
    def test_receipt_digest_mismatch_refuses(self):
        make_receipt(self.root, digest="1" * 64)
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, self.pin, git_head=None)
        self.assertEqual(caught.exception.code, "RECEIPT_MISMATCH")

    # 8 -- nothing declared: fail closed, do not guess
    def test_no_pin_refuses(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARNESS_RUNTIME_PIN", None)
            with self.assertRaises(IdentityRefused) as caught:
                load_pin()
        self.assertEqual(caught.exception.code, "NO_PIN")

    # 9 -- a pin file that cannot be read
    def test_unreadable_pin_refuses(self):
        path = self.tmp / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(IdentityRefused) as caught:
            load_pin(path)
        self.assertEqual(caught.exception.code, "PIN_UNREADABLE")

    # 10 -- the runtime is gone
    def test_missing_runtime_refuses(self):
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.tmp / "nope", self.pin, git_head=None)
        self.assertEqual(caught.exception.code, "RUNTIME_UNREADABLE")

    # 10b -- a declared code_root that is not the observed one
    def test_code_root_mismatch_refuses(self):
        bad = Pin(sha=SHA, manifest_digest=self.digest,
                  package="sovereign-harness", version="0.5.1",
                  code_root=str(self.tmp / "elsewhere"))
        with self.assertRaises(IdentityRefused) as caught:
            require_runtime_identity(self.root, bad, git_head=SHA)
        self.assertEqual(caught.exception.code, "ROOT_MISMATCH")


class BoundaryTest(unittest.TestCase):
    """The refusal must happen at the dispatch boundary, caller unchanged."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_runtime(self.tmp / "sp")
        self.pin = write_pin(self.tmp, digest=manifest_digest(self.root),
                             code_root=str(self.root))
        self._env = mock.patch.dict(
            os.environ, {"HARNESS_RUNTIME_PIN": str(self.pin)}, clear=False)
        self._env.start()
        make_receipt(self.root)
        # One byte of drift: every gated act must be refused by name.
        _write(self.root / "harness" / "mcp.py", "# mcp\ntampered\n")

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _server(self):
        from harness.mcp import McpServer
        import threading
        server = object.__new__(McpServer)
        server.auth_token = None
        server._tools = lambda: []
        server._cancel_lock = threading.Lock()
        server._cancelled = set()
        server._inflight = set()
        server._starts = {}
        server._progress = {}
        server._invoke = mock.Mock(side_effect=AssertionError("tool ran"))
        return server

    def test_act_is_refused_at_dispatch_before_any_tool_runs(self):
        from harness.mcp import McpServer
        server = self._server()
        response = McpServer._call_tool_impl(
            server, {"jsonrpc": "2.0", "id": 1,
                     "params": {"name": "apply_edit", "arguments": {}}})
        self.assertEqual(response["error"]["code"], -32010)
        self.assertIn("runtime identity refused", response["error"]["message"])
        self.assertIn("MANIFEST_MISMATCH", response["error"]["message"])
        server._invoke.assert_not_called()

    def test_refusal_names_the_reason_for_every_gated_tool(self):
        from harness.mcp import McpServer
        for name in sorted(GATED_TOOLS):
            server = self._server()
            response = McpServer._call_tool_impl(
                server, {"jsonrpc": "2.0", "id": 1,
                         "params": {"name": name, "arguments": {}}})
            self.assertEqual(response["error"]["code"], -32010, name)
            server._invoke.assert_not_called()

    def test_read_only_tool_is_not_blocked_by_the_identity_gate(self):
        from harness.mcp import McpServer
        server = self._server()
        server._tools = lambda: [{"name": "trust_status"}]
        server._invoke = mock.Mock(return_value={"ok": True})
        response = McpServer._call_tool_impl(
            server, {"jsonrpc": "2.0",
                     "params": {"name": "trust_status", "arguments": {}}})
        self.assertEqual(response["result"]["isError"], False)
        server._invoke.assert_called_once()

    def test_no_pin_declared_refuses_an_act(self):
        from harness.mcp import McpServer
        os.environ.pop("HARNESS_RUNTIME_PIN", None)
        server = self._server()
        response = McpServer._call_tool_impl(
            server, {"jsonrpc": "2.0", "id": 1,
                     "params": {"name": "driver_step", "arguments": {}}})
        self.assertEqual(response["error"]["code"], -32010)
        self.assertIn("NO_PIN", response["error"]["message"])
        server._invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
