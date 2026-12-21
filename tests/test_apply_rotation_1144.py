"""Issue #1144 (from the #1136 verification re-run): apply-seat
rotation stops at rung 2.

In every leg of the re-run, every round, the apply seat attempted only
the gemma pair (both HTTP 429) and the round closed; rotation never
reached nemotron, openrouter/free, or any T6-admitted direct id, so the
legs failed WITHOUT an all-provider capacity finding. The candidate
trace in the same ledger showed the full ladder offered (dropped=[]).

Diagnosed mechanism: the chat path composes an execution-stage token
budget with a small input ceiling (measured live: 1280) and hands the
engine a per-attempt child. A 429 response carries no usage block, so
_attempt_round settled the attempt's token allowance USAGE_UNAVAILABLE
-- and TokenBudget.settle charges the FULL worst-case reservation for
that source. Two 429'd attempts (~958 reserved input each) exhausted
the ceiling; the third candidate's allowance() raised BudgetRefusal
and killed the dispatch. A secondary cap: the rotations > max_rot
break counted 429 rotations, truncating longer ladders mid-walk.

The cure: a 429 attempt with no usable usage CANCELS its allowance
(a door refusal billed nothing; the reservation is released), and a
429 rotation does not spend the max_rot break budget. state.rotations
still counts every rotation for reporting; other failure classes are
unchanged.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import config
from harness.prompts import build_apply_prompt
from harness.token_budget import TokenBudget
from harness.tokens import estimate_prompt_tokens
from tests._applyfixture import ApplyFixture, ORIGINAL, CHANGED, scripted_run
from tests._fake import m, comp

LADDER = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "openrouter/free",
]
GROQ_RUNG = "groq/openai/gpt-oss-120b"
RATE_LIMITED = (429, {"error": {"message": "rate limited"}})


def _attempted_models(fake):
    return [post[2].get("model") for post in fake.chat_posts()]


class RotationWalksTheLadderTests(ApplyFixture):
    """429s at the head of the ladder must not end the walk."""

    def test_429_pair_then_third_rung_serves(self):
        p = self.make_file()
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in LADDER],
            posts=[RATE_LIMITED, RATE_LIMITED, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(LADDER)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=LADDER[0], apply_pool=list(LADDER))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), LADDER[:3])
        # Reporting still counts both rotations.
        self.assertEqual(result["rotations"], 2)

    def test_429_rotations_do_not_spend_max_rot(self):
        """With max_rotations=1, four 429s still walk to rung 5: only
        rotations that consumed something spend the rotation budget."""
        p = self.make_file()
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in LADDER],
            posts=[RATE_LIMITED, RATE_LIMITED, RATE_LIMITED, RATE_LIMITED,
                   comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(LADDER)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=LADDER[0], apply_pool=list(LADDER), max_rotations=1)
        self.assertEqual(result["status"], "ok")
        # The openrouter/free rung is dispatched under its floor-route
        # id ("openrouter/free:floor"); the walk itself is what is pinned.
        attempted = [x.replace(":floor", "") for x in _attempted_models(fake)]
        self.assertEqual(attempted, LADDER)
        self.assertEqual(result["rotations"], 4)

    def test_429d_model_not_reoffered_within_run_but_offered_fresh(self):
        """Run-scoped exclusion: within one dispatch a 429'd model is
        never re-offered in a later round; a fresh dispatch offers it
        again (the exclusion is per-run, not a global ban)."""
        p = self.make_file()
        ladder = LADDER[:3]
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in ladder],
            posts=[RATE_LIMITED, RATE_LIMITED, comp(CHANGED), comp(CHANGED),
                   comp(CHANGED)],
            run=scripted_run([(1, "nope"), (1, "nope"), (0, "")]),
            router_kw={"apply_pool": list(ladder)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=ladder[0], apply_pool=list(ladder), max_rounds=2)
        self.assertEqual(result["status"], "verify_failed")
        # Round 2 re-offers only the rung that has not failed: the two
        # 429'd rungs are not retried inside this run.
        self.assertEqual(_attempted_models(fake),
                         [ladder[0], ladder[1], ladder[2], ladder[2]])
        # A fresh dispatch starts at rung 1 again.
        result2 = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=ladder[0], apply_pool=list(ladder), max_rounds=1)
        self.assertEqual(result2["status"], "ok")
        self.assertEqual(_attempted_models(fake)[-1], ladder[0])


class StageBudgetShapeTests(ApplyFixture):
    """The live shape: a composed stage ceiling that two phantom
    worst-case charges would exhaust must still let rung 3 serve,
    because a 429 charges nothing against it."""

    def test_two_429s_charge_nothing_against_the_stage_budget(self):
        p = self.make_file()
        instruction = "change"
        prompt = build_apply_prompt(p, instruction, None, ORIGINAL, None,
                                    None, backend="harness")
        est = estimate_prompt_tokens(prompt)
        # Reservation slots are bounded by 2 (chat._chat_reservation_slots);
        # size the ceiling to fit ONE worst-case reservation plus slack.
        # Under the old settle, attempt 1's phantom charge alone would
        # leave less than a reservation for attempt 2, and the walk died
        # on BudgetRefusal before rung 2, let alone rung 3.
        ceiling = est * 2 + 5
        run_budget = TokenBudget("run", max_input_tokens=100000,
                                 max_output_tokens=100000)
        stage = run_budget.stage("execution", max_input_tokens=ceiling,
                                 max_output_tokens=16000)
        attempt = stage.stage("execution:attempt1",
                              max_input_tokens=ceiling,
                              max_output_tokens=16000)
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in LADDER],
            posts=[RATE_LIMITED, RATE_LIMITED, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(LADDER)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction=instruction,
            verify_cmd="check", require_consent=False,
            model=LADDER[0], apply_pool=list(LADDER),
            token_budget=attempt)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), LADDER[:3])
        # Exactly one call charged input against the stage: the serving
        # rung's own reservation (comp() carries no token usage, so it
        # settles UNAVAILABLE at its reservation). The two 429s charged
        # nothing.
        snap = stage.snapshot()
        self.assertLessEqual(snap["used_input_tokens"], est * 2)
        self.assertGreater(snap["used_input_tokens"], 0)


class DirectProviderRungTests(ApplyFixture):
    """The walk reaches an admitted direct-provider rung and the leg
    completes on that backend (the T6 live proof the re-run lacked)."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.config_dir = Path(self._tmp.name) / ".config" / "harness"
        self.config_dir.mkdir(parents=True)
        (self.config_dir / "groq.env").write_text(
            "GROQ_API_KEY=<redacted>", encoding="utf-8")
        self._cfg = mock.patch.object(
            config, "CONFIG_DIR", str(self.config_dir))
        self._cfg.start()

    def tearDown(self):
        self._cfg.stop()
        self._tmp.cleanup()
        super().tearDown()

    def test_rotation_completes_on_a_direct_provider_rung(self):
        p = self.make_file()
        ladder = [LADDER[0], LADDER[1], GROQ_RUNG]
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in ladder],
            posts=[RATE_LIMITED, RATE_LIMITED, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(ladder)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction="change",
            verify_cmd="check", require_consent=False,
            model=ladder[0], apply_pool=list(ladder))
        self.assertEqual(result["status"], "ok")
        urls = [call[1] for call in fake.calls if call[0] == "POST"]
        self.assertTrue(any("api.groq.com" in u for u in urls),
                        f"no direct-provider dispatch in {urls}")
        groq_at = next(i for i, u in enumerate(urls)
                       if "api.groq.com" in u)
        # Every dispatch before the Groq one was an OpenRouter route.
        self.assertTrue(all("openrouter" in u for u in urls[:groq_at]))


if __name__ == "__main__":
    unittest.main()


class RetryCost429Tests(ApplyFixture):
    """Codex disposition (#1136 c.7759893040), thread 4939862479: the
    429 branch cancelled unconditionally, but a terminal 429 can carry
    billed retry spend (usage.retry_cost, folded in by the transport
    from dropped transient attempts). Cancelling that allowance
    zeroed the counters and reopened the stage ceiling. A 429 with
    retry_cost settles; a pure door refusal still cancels."""

    def test_a_429_with_retry_cost_settles_its_reservation(self):
        p = self.make_file()
        instruction = "change"
        prompt = build_apply_prompt(p, instruction, None, ORIGINAL, None,
                                    None, backend="harness")
        est = estimate_prompt_tokens(prompt)
        ceiling = est * 2 + 5
        run_budget = TokenBudget("run", max_input_tokens=100000,
                                 max_output_tokens=100000)
        stage = run_budget.stage("execution", max_input_tokens=ceiling,
                                 max_output_tokens=16000)
        attempt = stage.stage("execution:attempt1",
                              max_input_tokens=ceiling,
                              max_output_tokens=16000)
        billed = (429, {"error": {"message": "rate limited"},
                        "usage": {"retry_cost": 0.0025}})
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in LADDER],
            posts=[billed, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(LADDER)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction=instruction,
            verify_cmd="check", require_consent=False,
            model=LADDER[0], apply_pool=list(LADDER),
            token_budget=attempt)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), LADDER[:2])
        snap = stage.snapshot()
        # Two charges landed: the billed 429's reservation (settled
        # UNAVAILABLE -- its attempts' token counts are not in the
        # body) and the serving rung's own. Had the 429 cancelled, only
        # the serving rung's charge would appear.
        self.assertEqual(snap["calls"], 2)
        self.assertGreaterEqual(snap["used_input_tokens"], est * 2)

    def test_a_429_with_unparseable_retry_cost_cancels_as_a_door_refusal(self):
        # A garbled retry_cost is treated as zero: the parse guard falls
        # back, nothing was provably billed, and the allowance cancels.
        p = self.make_file()
        instruction = "change"
        prompt = build_apply_prompt(p, instruction, None, ORIGINAL, None,
                                    None, backend="harness")
        est = estimate_prompt_tokens(prompt)
        ceiling = est * 2 + 5
        run_budget = TokenBudget("run", max_input_tokens=100000,
                                 max_output_tokens=100000)
        stage = run_budget.stage("execution", max_input_tokens=ceiling,
                                 max_output_tokens=16000)
        attempt = stage.stage("execution:attempt1",
                              max_input_tokens=ceiling,
                              max_output_tokens=16000)
        garbled = (429, {"error": {"message": "rate limited"},
                         "usage": {"retry_cost": "not-a-number"}})
        fake, _, _, engine = self.make_env(
            models=[m(x) for x in LADDER],
            posts=[garbled, comp(CHANGED)],
            run=scripted_run([(0, "")]),
            router_kw={"apply_pool": list(LADDER)})
        result = engine.apply_edit(
            task_id="t1", file_path=p, instruction=instruction,
            verify_cmd="check", require_consent=False,
            model=LADDER[0], apply_pool=list(LADDER),
            token_budget=attempt)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(_attempted_models(fake), LADDER[:2])
        snap = stage.snapshot()
        # Only the serving rung's own reservation was charged; the
        # garbled 429 cancelled its allowance and charged nothing.
        self.assertEqual(snap["calls"], 1)
        self.assertLessEqual(snap["used_input_tokens"], est * 2)
