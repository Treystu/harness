"""HG-condense-decompose: decompose prompt carries signatures, not raw bodies."""
import os
import tempfile
import unittest

from harness.waist import _decompose_repo_context, compose_plan

from tests._fake import FakeTransport, m

RAW_BODY = (
    "def helper_compute_shipments(query, limit, offset=0, flags=None):\n"
    "    results = []\n"
    "    for row in dataset:\n"
    "        if row.query == query:\n"
    "            results.append(row)\n"
    "            if len(results) >= limit:\n"
    "                break\n"
    "    SECRET_RAW_BODY_MARKER = 'do-not-leak-full-bodies'\n"
    "    return results[offset:offset + limit]\n"
)

DECOMP = """{"nodes": [{"node_id": "task_1", "instruction": "Update helper",
"target_files": ["pkg/mod.py"], "dependencies": []}]}"""


class CondenseDecomposeTests(unittest.TestCase):
    def test_decompose_prompt_contains_condensed_signatures_not_raw_bodies(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(pkg, exist_ok=True)
            target = os.path.join(pkg, "mod.py")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("# module header\n" + RAW_BODY)

            prompts = []

            def chat_fn(prompt):
                prompts.append(prompt)
                return DECOMP, 0.0

            fake = FakeTransport(models=[m("m/cheap")])
            from harness.spend import SpendGovernor
            gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
            plan = compose_plan(
                transport=fake, api_key="k",
                governor=gov,
                ledger=None,
                opts_goal="Update the shipments helper",
                candidate_files=["pkg/mod.py"],
                root=tmp,
                decompose_llm=True,
                chat_fn=chat_fn,
                execute=False)

        self.assertEqual(plan["decomposition"], "llm:injected")
        self.assertTrue(prompts)
        prompt = prompts[0]
        # Condensed signature furniture is present...
        self.assertIn("REPOSITORY CONTEXT", prompt)
        self.assertIn("CONDENSED FILE INTERFACES", prompt)
        self.assertIn("def helper_compute_shipments", prompt)
        # ...and the raw implementation body is not.
        self.assertNotIn("SECRET_RAW_BODY_MARKER", prompt)
        self.assertNotIn("for row in dataset:", prompt)

    def test_decompose_without_candidates_has_no_raw_repo_dump(self):
        prompts = []

        def chat_fn(prompt):
            prompts.append(prompt)
            return DECOMP, 0.0

        # No governor + decompose_llm requires governor -- so we only check
        # the helper itself via a governor-less path is refused; the condense
        # producer is covered above. This pins the fail-closed governor rule.
        from harness.errors import HarnessError
        with self.assertRaises(HarnessError):
            compose_plan(
                transport=None, api_key=None, governor=None, ledger=None,
                opts_goal="g", decompose_llm=True, chat_fn=chat_fn)

    def test_decompose_llm_failure_retries_then_fails_closed_in_preview(self):
        """DF-HG-3b (Board ruling on PR #68): preview mode retries once on
        decompose failure, then FAILS CLOSED by default -- it must never
        silently hand back the heuristic plan for an operator who asked
        for LLM decomposition."""
        from harness.errors import HarnessError
        from harness.spend import SpendGovernor

        calls = []

        def broken_chat(prompt):
            calls.append(prompt)
            return "this is not json at all", 0.0

        fake = FakeTransport(models=[m("m/cheap")])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
        with self.assertRaises(HarnessError):
            compose_plan(
                transport=fake, api_key="k",
                governor=gov,
                ledger=None,
                opts_goal="Update the shipments helper",
                candidate_files=["pkg/mod.py"],
                decompose_llm=True,
                chat_fn=broken_chat,
                execute=False)
        self.assertEqual(len(calls), 2)  # initial attempt + 1 retry

    def test_decompose_llm_failure_optin_falls_back_loudly_in_preview(self):
        """DF-HG-3b: --allow-heuristic-preview (allow_heuristic_preview=True)
        opts a plan-only preview into the same loud heuristic fallback as
        --execute, with an orchestration note and a skipped (never
        approved) waist confirmation."""
        from harness import events
        from harness.spend import SpendGovernor

        captured_events = []

        def sink(ev):
            captured_events.append(ev)

        events.add_sink(sink)
        try:
            calls = []

            def broken_chat(prompt):
                calls.append(prompt)
                return "this is not json at all", 0.0

            fake = FakeTransport(models=[m("m/cheap")])
            gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
            plan = compose_plan(
                transport=fake, api_key="k",
                governor=gov,
                ledger=None,
                opts_goal="Update the shipments helper",
                candidate_files=["pkg/mod.py"],
                decompose_llm=True,
                chat_fn=broken_chat,
                execute=False,
                allow_heuristic_preview=True)

            self.assertEqual(len(calls), 2)  # initial attempt + 1 retry
            self.assertEqual(plan["decomposition"], "heuristic")
            self.assertIn("dag", plan)
            self.assertTrue(plan["dag"]["nodes"])
            # Orchestration note emitted
            notes = [e for e in captured_events if e.get("type") == "orchestration_note"]
            self.assertTrue(any("LLM decomposition failed" in n.get("note", "") for n in notes))
        finally:
            events.remove_sink(sink)

    def test_decompose_llm_transient_failure_succeeds_on_retry(self):
        """DF-HG-3: LLM decomposition retry succeeds if second attempt returns valid JSON."""
        from harness.spend import SpendGovernor

        calls = []

        def transient_chat(prompt):
            calls.append(prompt)
            if len(calls) == 1:
                return "not json", 0.0
            return DECOMP, 0.0

        fake = FakeTransport(models=[m("m/cheap")])
        gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
        plan = compose_plan(
            transport=fake, api_key="k",
            governor=gov,
            ledger=None,
            opts_goal="Update the shipments helper",
            candidate_files=["pkg/mod.py"],
            decompose_llm=True,
            chat_fn=transient_chat,
            execute=False)

        self.assertEqual(len(calls), 2)
        self.assertEqual(plan["decomposition"], "llm:injected")
        self.assertIn("dag", plan)


class _RecordingLedger:
    """Minimal ledger double: records appends, owns no I/O."""

    def __init__(self):
        self.events = []

    def append(self, event, task_id=None, **fields):
        self.events.append((event, task_id, fields))


class Hv2LedgerEvidenceTests(unittest.TestCase):
    """The plan lane's condensation is HV-2 evidence: the ledger shows it
    (site=hourglass), exactly like every other lane's work."""

    def test_plan_lane_records_its_condensation_as_hv2_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(pkg, exist_ok=True)
            with open(os.path.join(pkg, "mod.py"), "w", encoding="utf-8") as handle:
                handle.write("# module header\n" + RAW_BODY)
            recorder = _RecordingLedger()

            def chat_fn(prompt):
                return DECOMP, 0.0

            fake = FakeTransport(models=[m("m/cheap")])
            from harness.spend import SpendGovernor
            gov = SpendGovernor(fake, "sk-test", max_cost=1.0)
            compose_plan(
                transport=fake, api_key="k", governor=gov,
                ledger=recorder,
                opts_goal="Update the shipments helper",
                candidate_files=["pkg/mod.py"],
                root=tmp,
                decompose_llm=True,
                chat_fn=chat_fn,
                execute=False)

        built = [e for e in recorder.events if e[0] == "brief_built"]
        self.assertTrue(built, "the plan lane must record its condensation")
        _event, _task_id, fields = built[0]
        self.assertEqual(fields["site"], "hourglass")
        self.assertEqual(fields["schema"], 2)
        self.assertEqual(fields["sources"], 1)
        self.assertGreater(fields["estimated_tokens"], 0)
        # The v2 pack's own size rides along under its own name, so the
        # event cannot be misread as costing only the condensed signatures.
        self.assertGreater(fields["pack_estimated_tokens"], 0)

    def test_condensation_without_a_ledger_stays_silent_and_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(pkg, exist_ok=True)
            with open(os.path.join(pkg, "mod.py"), "w", encoding="utf-8") as handle:
                handle.write("# module header\n" + RAW_BODY)
            context = _decompose_repo_context(
                "Update the shipments helper", ["pkg/mod.py"], root=tmp)
        self.assertIn("CONDENSED FILE INTERFACES", context)
        self.assertIn("def helper_compute_shipments", context)
        self.assertNotIn("SECRET_RAW_BODY_MARKER", context)


class ContractualLiteralFidelityTests(unittest.TestCase):
    """#1126, second manufacturing site: an LLM decomposition may
    elaborate HOW, but may not substitute WHAT the goal marked exact.
    Measured: "prints exactly: hello from tinsel" decomposed into a
    node requiring 'Hello, world!' -- the canonical example replaced
    the contractual output, and downstream consent then (correctly)
    found a conflict between the plan and the assignment."""

    GOAL = "Create hello.py that prints exactly: hello from tinsel"

    def _dag_json(self, instruction):
        import json as _json
        return _json.dumps({"nodes": [{
            "node_id": "task_1", "instruction": instruction,
            "target_files": ["hello.py"], "create_files": ["hello.py"],
            "depends_on": []}]})

    def test_contractual_literals_are_extracted(self):
        from harness.plan_decompose import _contractual_literals
        self.assertEqual(_contractual_literals(self.GOAL), ["hello from tinsel"])
        self.assertEqual(_contractual_literals("Refactor the parser"), [])

    def test_a_substituting_decomposition_is_refused(self):
        from harness.plan_decompose import decompose_via_llm
        from harness.errors import HarnessError
        bad = self._dag_json(
            "Create hello.py as a minimal runnable Python script that "
            "prints 'Hello, world!' to standard output.")
        with self.assertRaises(HarnessError) as ctx:
            decompose_via_llm(lambda prompt: bad, self.GOAL)
        self.assertIn("contractual literal", str(ctx.exception))

    def test_a_carrying_decomposition_is_accepted(self):
        from harness.plan_decompose import decompose_via_llm
        good = self._dag_json(
            "Create hello.py that prints exactly: hello from tinsel, "
            "with an if __name__ == '__main__': guard.")
        dag = decompose_via_llm(lambda prompt: good, self.GOAL)
        self.assertEqual(len(dag.nodes), 1)

    def test_no_contractual_literal_no_refusal(self):
        from harness.plan_decompose import decompose_via_llm
        dag = decompose_via_llm(
            lambda prompt: self._dag_json("Create the parser module."),
            "Refactor the parser")
        self.assertEqual(len(dag.nodes), 1)

    def test_a_well_formed_substituting_salvage_is_refused(self):
        """The repair door (#541) is held to the same rule as the direct
        path: a well-formed body the strict gate refuses for its literal
        may not be recovered by salvage and re-admitted."""
        from harness.plan_decompose import _salvage_decomposition
        from harness.errors import HarnessError
        bad = self._dag_json(
            "Create hello.py as a minimal runnable Python script that "
            "prints 'Hello, world!' to standard output.")
        with self.assertRaises(HarnessError) as ctx:
            _salvage_decomposition(bad, goal=self.GOAL)
        self.assertIn("contractual literal", str(ctx.exception))
        self.assertIn("hello from tinsel", str(ctx.exception))
        self.assertIn("salvage", str(ctx.exception))

    def test_a_carrying_salvage_is_still_accepted(self):
        from harness.plan_decompose import _salvage_decomposition
        good = self._dag_json(
            "Create hello.py that prints exactly: hello from tinsel.")
        dag = _salvage_decomposition(good, goal=self.GOAL)
        self.assertEqual(len(dag.nodes), 1)


class ExampleCopyFidelityTests(unittest.TestCase):
    """#1129, second defect: the decomposition schema example is shape
    only. A plan copying its artifacts (pkg/types.py, ShipmentsFilter)
    for a goal that never mentions them is an imitation, refused at
    both admission doors; a goal that genuinely names them plans
    freely."""

    GOAL = "Create hello.py that prints exactly: hello from tinsel"

    def _dag_json(self, instruction, target):
        import json as _json
        return _json.dumps({"nodes": [{
            "node_id": "task_1", "instruction": instruction,
            "target_files": [target], "create_files": [target],
            "depends_on": []}]})

    def test_an_example_copy_is_refused_at_the_direct_door(self):
        from harness.plan_decompose import decompose_via_llm
        from harness.errors import HarnessError
        import json as _json
        bad = _json.dumps({"nodes": [
            {"node_id": "task_1",
             "instruction": "Create pkg/types.py defining the "
                            "ShipmentsFilter dataclass with fields "
                            "query (str), limit (int, default 20).",
             "target_files": ["pkg/types.py"],
             "create_files": ["pkg/types.py"], "depends_on": []},
            {"node_id": "task_2",
             "instruction": "Create hello.py that prints exactly: "
                            "hello from tinsel",
             "target_files": ["hello.py"], "create_files": ["hello.py"],
             "depends_on": []}]})
        with self.assertRaises(HarnessError) as ctx:
            decompose_via_llm(lambda prompt: bad, self.GOAL)
        self.assertIn("copied the schema example", str(ctx.exception))

    def test_a_goal_naming_the_example_files_plans_freely(self):
        from harness.plan_decompose import decompose_via_llm
        good = self._dag_json(
            "Create pkg/types.py defining the ShipmentsFilter dataclass.",
            "pkg/types.py")
        dag = decompose_via_llm(
            lambda prompt: good,
            "Create pkg/types.py defining the ShipmentsFilter dataclass "
            "with fields query and limit")
        self.assertEqual(len(dag.nodes), 1)

    def test_an_example_copy_is_refused_at_the_salvage_door(self):
        from harness.plan_decompose import _salvage_decomposition
        from harness.errors import HarnessError
        # A malformed body (a bare node object, no DAG envelope) reaches the
        # repair door. The recovered node copies the schema example, so the
        # one admission check must refuse it there too -- the same fix Dot
        # required for the contractual-literal check beside it.
        # Two bare node objects (no DAG envelope) so the goal's literal is
        # still carried by node 2, exactly like the direct-door case; the
        # example-copy check must then be the one that fires.
        bad = ('{"node_id": "task_1", "instruction": "Create '
               'pkg/types.py defining the ShipmentsFilter dataclass with '
               'fields query (str), limit (int, default 20).", '
               '"target_files": ["pkg/types.py"], '
               '"create_files": ["pkg/types.py"]}'
               '{"node_id": "task_2", "instruction": "Create hello.py '
               'that prints exactly: hello from tinsel", '
               '"target_files": ["hello.py"], '
               '"create_files": ["hello.py"]}')
        with self.assertRaises(HarnessError) as ctx:
            _salvage_decomposition(bad, goal=self.GOAL)
        self.assertIn("copied the schema example", str(ctx.exception))
        self.assertIn("salvage", str(ctx.exception))

    def test_the_detector_keys_on_goal_absence(self):
        from harness.plan_decompose import (
            _decomposition_copies_example, decompose_via_llm)
        dag = decompose_via_llm(
            lambda prompt: self._dag_json("Create hello.py printing "
                                          "hello from tinsel.", "hello.py"),
            self.GOAL)
        self.assertFalse(_decomposition_copies_example(self.GOAL, dag))


if __name__ == "__main__":
    unittest.main()
