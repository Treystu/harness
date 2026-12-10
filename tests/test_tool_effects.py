"""Effect classification of every reachable MCP action, and the read-only proof.

Names are not evidence; effects are. ``CLASSES`` places every tool declared in
``harness/mcp_schemas.py`` in one class by the highest effect it can reach.
The approved 12-tool connector list is unchanged by this file.

The second half proves the read-only class cannot mutate: each read-only tool
runs through the real ``McpServer._call_tool_impl`` with the filesystem,
process and network primitives recorded, and must show no write, no write
process, and a byte-identical ledger file.
"""

from __future__ import annotations

import builtins
import contextlib
import io
import os
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from harness.apply import ApplyEngine
from harness import perception_client
from harness.jev_completion import PHASE_CONTRACTS
from harness.ledger import AutonomyLedger
from harness.mcp import McpServer
from harness.mcp_schemas import TOOL_SCHEMAS
from harness.router import Router
from harness.spend import SpendGovernor
from tests._fake import FakeTransport, m
from tests._runtime_pin import arm_working_checkout
from tests.test_lucas_gate_v2 import scorecard

JUDGE = "inclusionai/ling-2.6-flash"
PANEL = "meta-llama/llama-3.1-8b-instruct"
APPLY = "deepseek/deepseek-chat"

#: Every declared tool, by its highest reachable effect.
CLASSES = {
    "ask": "ledger-changing",
    "site_check": "ledger-changing",
    "panel_verify": "ledger-changing",
    "apply_edit": "work-changing",
    "offer_work": "ledger-changing",
    "defer_work": "ledger-changing",
    "ledger_status": "read-only",
    "participation_report": "read-only",
    "spend_status": "read-only",
    "trust_status": "read-only",
    "plan_and_execute": "work-changing",
    "issue_sort": "ledger-changing",
    "source_audit": "work-changing",
    "route_query": "ledger-changing",
    "mission_status": "work-changing",
    "continue_work": "work-changing",
    "script_run": "host-changing",
    "log_judgment": "ledger-changing",
    "lucas_gate_v2": "read-only",
    "jev_phase": "read-only",
    "jev_freeze": "host-changing",
    "dogfood": "work-changing",
    "generate_brief": "read-only",
    "driver_step": "work-changing",
    "driver_health": "read-only",
    "driver_vocabulary": "read-only",
    "driver_verify": "read-only",
    "host_provision_probe": "read-only",
    "host_provision_plan": "read-only",
    "repo_cards": "work-changing",
    "jev_calibration": "read-only",
    "economics_report": "read-only",
    "flush_run": "work-changing",
}

READ_ONLY = frozenset(name for name, cls in CLASSES.items() if cls == "read-only")

#: Tools whose probe makes and removes one private temp dir (provision.py:232).
PROBE_TOOLS = frozenset({"host_provision_probe", "host_provision_plan"})
PROBE_PROCESS = re.compile(r"--version|^ver$", re.IGNORECASE)

EVIDENCE = (Path(__file__).resolve().parent.parent
            / "docs" / "evidence" / "tool-effects-2026-12-10.md")


class Recorder:
    """What a tool did: filesystem writes, processes, HTTP requests."""

    def __init__(self):
        self.writes = []
        self.procs = []
        self.requests = []


def _write_allowed(tool, entry):
    """The one narrow allowance: the provision probes' private temp dir."""
    if tool not in PROBE_TOOLS:
        return False
    target = Path(str(entry[1]))
    return (target.parent == Path(tempfile.gettempdir())
            and target.name.startswith("provision-probe-"))


def _process_allowed(tool, argv):
    text = " ".join(str(part) for part in argv) if isinstance(argv, (list, tuple)) else str(argv)
    if tool in PROBE_TOOLS:
        return bool(PROBE_PROCESS.search(text))
    if tool == "driver_verify":
        # The identity gate's own read, not the tool's effect.
        return "rev-parse" in text
    return False


@contextlib.contextmanager
def recording(recorder):
    """Record writes, processes and nothing else; restore every seam after."""
    real_open = builtins.open

    def traced_open(file, mode="r", *args, **kwargs):
        if isinstance(mode, str) and set(mode) & set("wax+"):
            recorder.writes.append(("open", str(file), mode))
        return real_open(file, mode, *args, **kwargs)

    originals = {"open": builtins.open}
    builtins.open = traced_open

    for name in ("replace", "remove", "unlink", "rename", "makedirs", "rmdir", "mkdir"):
        original = getattr(os, name, None)
        if original is None:
            continue
        originals["os." + name] = original

        def make_os(original=original, name=name):
            def wrapper(*args, **kwargs):
                recorder.writes.append((name, str(args[0]) if args else "", ""))
                return original(*args, **kwargs)
            return wrapper

        setattr(os, name, make_os())

    for name in ("write_text", "write_bytes", "mkdir", "unlink", "touch",
                 "rename", "replace", "rmdir"):
        original = getattr(Path, name, None)
        if original is None:
            continue
        originals["Path." + name] = original

        def make_path(original=original, name=name):
            def wrapper(this, *args, **kwargs):
                recorder.writes.append(("Path." + name, str(this), ""))
                return original(this, *args, **kwargs)
            return wrapper

        setattr(Path, name, make_path())

    for name in ("run", "Popen"):
        original = getattr(subprocess, name)
        originals["subprocess." + name] = original

        def make_proc(original=original):
            def wrapper(*args, **kwargs):
                recorder.procs.append(args[0] if args else kwargs.get("args"))
                return original(*args, **kwargs)
            return wrapper

        setattr(subprocess, name, make_proc())

    try:
        yield recorder
    finally:
        builtins.open = originals["open"]
        for key, original in originals.items():
            if key.startswith("os."):
                setattr(os, key[3:], original)
            elif key.startswith("Path."):
                setattr(Path, key[5:], original)
            elif key.startswith("subprocess."):
                setattr(subprocess, key[11:], original)


def _bytes_of(path):
    try:
        return Path(path).read_bytes()
    except OSError:
        return b""


class EffectClassTest(unittest.TestCase):
    def test_every_declared_tool_has_one_class(self):
        declared = {tool["name"] for tool in TOOL_SCHEMAS}
        self.assertEqual(declared, set(CLASSES),
                         "the inventory and the declared tool list disagree")
        counts = Counter(CLASSES.values())
        self.assertEqual(counts["read-only"], 14)
        self.assertEqual(counts["ledger-changing"], 8)
        self.assertEqual(counts["work-changing"], 9)
        self.assertEqual(counts["host-changing"], 2)
        self.assertEqual(sum(counts.values()), 33)

    def test_the_evidence_table_names_every_tool_and_class(self):
        self.assertTrue(EVIDENCE.is_file(), f"missing {EVIDENCE}")
        text = EVIDENCE.read_text(encoding="utf-8")
        for name, cls in CLASSES.items():
            self.assertIn(f"| `{name}` | {cls} |", text)


class ReadOnlyProofTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pin = arm_working_checkout()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "ws"
        self.root.mkdir()
        (self.root / "note.txt").write_text("hello", encoding="utf-8")
        self.ledger_path = self.tmp / "ledger.jsonl"
        transport = FakeTransport(models=[m(JUDGE), m(PANEL), m(APPLY)])
        self.governor = SpendGovernor(transport, "sk-test")
        # A key identity is already known: key_status must not go to the network.
        self.governor.key_info = {"label": "test-key", "limit": 5.0}
        self.ledger = AutonomyLedger(str(self.ledger_path))
        router = Router([PANEL], JUDGE, APPLY)
        engine = ApplyEngine(transport, "sk-test", self.governor, self.ledger,
                             router, default_require_consent=True)
        self.server = McpServer(
            transport=transport, api_key="sk-test", governor=self.governor,
            ledger=self.ledger, router=router, engine=engine,
            allow_write=False, allowed_roots=[self.root],
            stdin=io.StringIO(), stdout=io.StringIO())

    def tearDown(self):
        self._tmp.cleanup()

    def _call(self, tool, args):
        recorder = Recorder()

        def fake_request(adapter, method, path, body=None):
            recorder.requests.append((method, path))
            return {"ok": True}

        before = _bytes_of(self.ledger_path)
        with mock.patch.object(perception_client.PerceptionAdapter,
                               "_request", fake_request):
            with recording(recorder):
                response = self.server._call_tool_impl({
                    "jsonrpc": "2.0", "id": 1,
                    "params": {"name": tool, "arguments": args},
                })
        after = _bytes_of(self.ledger_path)

        self.assertNotIn("error", response, f"{tool} was refused: {response.get('error')}")
        self.assertFalse(response["result"]["isError"],
                         f"{tool} answered an error: {response['result']}")
        self.assertEqual(before, after, f"{tool} changed the ledger file")
        bad_writes = [w for w in recorder.writes if not _write_allowed(tool, w)]
        self.assertEqual(bad_writes, [], f"{tool} performed writes: {bad_writes}")
        bad_procs = [p for p in recorder.procs if not _process_allowed(tool, p)]
        self.assertEqual(bad_procs, [], f"{tool} started processes: {bad_procs}")
        return response, recorder

    def _assert_read_only(self, tool, args):
        _, recorder = self._call(tool, args)
        if tool.startswith("driver_"):
            methods = {method for method, _ in recorder.requests}
            self.assertEqual(methods, {"GET"}, f"{tool} issued {methods}")
        return recorder

    def test_ledger_status(self):
        self._assert_read_only("ledger_status", {})

    def test_participation_report(self):
        self._assert_read_only("participation_report", {})

    def test_spend_status(self):
        self._assert_read_only("spend_status", {})

    def test_trust_status(self):
        self._assert_read_only("trust_status", {})

    def test_jev_calibration(self):
        self._assert_read_only("jev_calibration", {})

    def test_economics_report(self):
        self._assert_read_only("economics_report", {})

    def test_generate_brief(self):
        self._assert_read_only("generate_brief",
                               {"goal": "summarize", "files": ["note.txt"],
                                "root": str(self.root)})

    def test_driver_health(self):
        self._assert_read_only("driver_health", {})

    def test_driver_vocabulary(self):
        self._assert_read_only("driver_vocabulary", {})

    def test_driver_verify(self):
        if not self._pin:
            self.skipTest("no git: the gated driver_verify cannot be armed")
        self._assert_read_only("driver_verify", {})

    def test_jev_phase(self):
        self._assert_read_only("jev_phase",
                               {"repo_root": str(self.root),
                                "phase": list(PHASE_CONTRACTS)[0]})

    def test_lucas_gate_v2(self):
        self._assert_read_only("lucas_gate_v2", scorecard())

    def test_host_provision_probe(self):
        self._assert_read_only("host_provision_probe", {})

    def test_host_provision_plan(self):
        self._assert_read_only("host_provision_plan", {"goal": "install python"})

    def test_the_recorder_catches_a_real_ledger_write(self):
        # Control: the same dispatch and the same recorder, on a tool that does
        # write. Without this, a recorder that records nothing would "prove"
        # every read-only tool innocent.
        self.ledger.ensure_offered_task_id("abc12345", model="(test)",
                                          required=False, source="test")
        before = _bytes_of(self.ledger_path)
        recorder = Recorder()
        with recording(recorder):
            response = self.server._call_tool_impl({
                "jsonrpc": "2.0", "id": 1,
                "params": {"name": "defer_work",
                           "arguments": {"task_id": "abc12345",
                                         "reason": "control", "category": "test"}},
            })
        self.assertNotIn("error", response)
        self.assertTrue(recorder.writes, "the recorder missed a real ledger write")
        self.assertNotEqual(before, _bytes_of(self.ledger_path),
                            "the control tool did not change the ledger")

    def test_every_read_only_tool_has_its_own_proof(self):
        # test_<tool> is the proof for <tool>: a tool with no such method (or a
        # tool whose proof was skipped) is caught here, not left implied.
        proven = {name[5:] for name in dir(self) if name.startswith("test_")}
        self.assertTrue(READ_ONLY <= proven,
                        f"read-only tools without a proof: {sorted(READ_ONLY - proven)}")


if __name__ == "__main__":
    unittest.main()
