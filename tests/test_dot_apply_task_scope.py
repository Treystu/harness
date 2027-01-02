"""Actual shared ApplyEngine task scopes, fake provider only."""

import os
import threading
from unittest.mock import patch
from harness.errors import HarnessError
from tests._applyfixture import ApplyFixture, APPLY, ESC, CHANGED, ORIGINAL, scripted_run
from tests._fake import comp, FakeTransport
from harness.routing_table import SNAPSHOT_PRICE_TABLE


class ApplyTaskScopeTests(ApplyFixture):
    def test_independent_concurrent_apply_bills_only_own_task(self):
        a = self.make_file()
        b = os.path.join(self.dir.name, "other.py")
        with open(b, "w", encoding="utf8") as f:
            f.write(ORIGINAL)
        fake, gov, ledger, engine = self.make_env(
            posts=[comp(CHANGED, cost=0.0006), comp(CHANGED, cost=0.0006)],
            run=scripted_run([(0, "")]),
            default_consent=False,
        )
        self.offer_task(engine, "t2")
        first, release = threading.Event(), threading.Event()
        original_post = fake.post

        def post(*args, **kwargs):
            if threading.current_thread().name == "task-A":
                first.set()
                if not release.wait(3):
                    raise RuntimeError("fixture timeout")
            return original_post(*args, **kwargs)

        fake.post = post
        results = {}
        errors = {}

        def apply(label, path):
            try:
                results[label] = engine.apply_edit(
                    task_id=label,
                    file_path=path,
                    instruction="add +0",
                    verify_cmd="check",
                    require_consent=False,
                    allow_escalation=False,
                    task_max_cost=0.001,
                    max_tokens=64,
                    max_rounds=1,
                )
            except Exception as exc:
                errors[label] = str(exc)

        t = threading.Thread(target=apply, args=("t1", a), name="task-A")
        t.start()
        try:
            self.assertTrue(first.wait(2), errors)
            apply("t2", b)
        finally:
            release.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, {})
        self.assertEqual(len(fake.chat_posts()), 2)
        self.assertAlmostEqual(gov.spent, 0.0012)
        self.assertEqual({k: r["status"] for k, r in results.items()}, {"t1": "ok", "t2": "ok"})
        self.assertAlmostEqual(results["t1"]["cost"], 0.0006)
        self.assertAlmostEqual(results["t2"]["cost"], 0.0006)
        terminal = [r for r in ledger.entries() if r.get("event") == "model_result"]
        self.assertEqual(len(terminal), 2)
        self.assertTrue(all(abs(r["cost"] - 0.0006) < 1e-10 for r in terminal), terminal)

    def test_ambiguous_prior_reservation_counts_against_own_task(self):
        path = self.make_file()
        fake, gov, ledger, engine = self.make_env(
            posts=[(502, {"error": {"message": "reply lost"}}), comp(CHANGED, cost=0.0001)],
            run=scripted_run([(0, "")]),
            default_consent=False,
            router_kw={"apply_pool": [ESC]},
        )
        prices = {
            key: {"prompt_per_token": 1e-6, "completion_per_token": 2e-6, "tier": "T1"}
            for key in (APPLY, ESC)
        }
        with patch.dict(SNAPSHOT_PRICE_TABLE, prices):
            # Derive exact first worst-case from the same request prompt; no
            # artificial governor or test-only post behavior.
            from harness.prompts import build_apply_prompt
            from harness.chat import _chat_reservation_slots

            req = engine._prepare(
                dict(
                    task_id="t1",
                    file_path=path,
                    instruction="add +0",
                    verify_cmd="check",
                    require_consent=False,
                    allow_escalation=False,
                    task_max_cost=0.1,
                    max_tokens=64,
                    max_rounds=1,
                    model=APPLY,
                    reasoning_effort="off",
                )
            )
            prompt = build_apply_prompt(
                req.file_path,
                req.instruction,
                req.edit_snippet,
                req.original,
                "",
                req.continuation,
                backend=req.backend,
            )
            slots = _chat_reservation_slots(APPLY, req.reasoning, 0)
            worst, _ = gov.preflight(prompt, [("first", APPLY, req.max_tokens, 0)] * slots)
            with self.assertRaisesRegex(HarnessError, "SPEND-BLOCKED|task-scope"):
                engine.apply_edit(
                    task_id="t1",
                    file_path=path,
                    instruction="add +0",
                    verify_cmd="check",
                    require_consent=False,
                    allow_escalation=False,
                    task_max_cost=worst * 1.5,
                    max_tokens=64,
                    max_rounds=1,
                    model=APPLY,
                    reasoning_effort="off",
                )
        self.assertEqual(len(fake.chat_posts()), 1)
        self.assertAlmostEqual(gov.outstanding, worst)
        self.assertAlmostEqual(gov.snapshot()["unknown_liability"], worst)
        self.assertEqual(gov.spent, 0)
        with open(path, encoding="utf8") as f:
            self.assertEqual(f.read(), ORIGINAL)


class SpendContextTests(ApplyFixture):
    def test_scopes_in_parallel_workers_keep_true_parents_and_no_sibling_leak(self):
        from concurrent.futures import ThreadPoolExecutor
        from harness.events import submit_with_context
        from harness.spend import SpendGovernor

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1)
        barrier = threading.Barrier(2)

        def work(label):
            with gov.task_scope(0.1, label=label) as scope:
                token = gov.reserve(0.06, "model")
                barrier.wait(3)
                self.assertAlmostEqual(scope.outstanding, 0.06)
                gov.reconcile(token, 0.06)
                return scope

        with gov.task_scope(0.15, label="parent") as parent:
            with ThreadPoolExecutor(max_workers=2) as pool:
                a = submit_with_context(pool, work, "sibling")
                b = submit_with_context(pool, work, "sibling")
                a, b = a.result(4), b.result(4)
            self.assertIsNot(a, b)
            self.assertAlmostEqual(a.spent, 0.06)
            self.assertAlmostEqual(b.spent, 0.06)
            self.assertAlmostEqual(parent.spent, 0.12)
            with self.assertRaises(HarnessError):
                gov.reserve(0.04, "parent overrun")
        self.assertAlmostEqual(gov.remaining(), 0.88)
        outsider = SpendGovernor(FakeTransport(), "fixture", max_cost=1)
        with self.assertRaises(HarnessError):
            outsider.reserve(0.01, "wrong owner", scope=a)

    def test_unbound_worker_does_not_inherit_another_open_task(self):
        from harness.spend import SpendGovernor

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=1)
        outcomes = []
        with gov.task_scope(0.01, label="main") as scope:

            def work():
                gov.record_actual(0.02, "unrelated")
                outcomes.append(gov.remaining())

            t = threading.Thread(target=work)
            t.start()
            t.join(3)
            self.assertFalse(t.is_alive())
            self.assertEqual(len(outcomes), 1)
            self.assertAlmostEqual(outcomes[0], 0.98)
            self.assertAlmostEqual(scope.spent, 0)
            self.assertAlmostEqual(gov.remaining(), 0.01)

    def test_explicit_apply_zero_task_cap_is_valid_for_free_work(self):
        from tests._applyfixture import CODER_A

        path = self.make_file()
        fake, gov, ledger, engine = self.make_env(
            posts=[comp(CHANGED, cost=0)],
            default_consent=False,
            router_kw={"apply_pool": [CODER_A]},
        )
        result = engine.apply_edit(
            task_id="t1",
            file_path=path,
            instruction="add +0",
            verify_only=True,
            require_consent=False,
            allow_escalation=False,
            task_max_cost=0,
            max_tokens=64,
            model=CODER_A,
        )
        self.assertEqual(result["status"], "preview")
        self.assertEqual(result["cost"], 0)
        self.assertEqual(len(fake.chat_posts()), 1)

    def test_existing_zero_preset_verifier_is_visible_but_does_not_spend_model_allowance(self):
        from harness.spend import SpendGovernor

        gov = SpendGovernor(FakeTransport(), "fixture", max_cost=0)
        with patch("harness.config.free_preset_active", return_value=True):
            with gov.task_scope(0, label="zero models", allow_zero=True) as scope:
                gov.record_actual(0.0002, "jev")
                token = gov.reserve(0, "free model")
                gov.reconcile(token, 0)
                own = gov.scope_snapshot(scope)
                self.assertAlmostEqual(own["spent"], 0.0002)
                self.assertEqual(own["committed"], 0)
                self.assertAlmostEqual(gov.spent, 0.0002)
