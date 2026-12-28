"""PR #892 D12 coverage-debt tests (cure round, landing step).

The audit's D12 check (audits/self/audit.py sd_coverage_changed) measures
changed harness lines vs the PR merge-base that the traced battery never
executed. At the stacked-cures tree (8227f519) the PR-wide figure was
658/708 = 92.94% against the 95% bar; the 50 gap lines were all
pre-existing head debt, enumerated per module in the cure record. One
section per module below, in the record's enumeration order. Every test
is hermetic: stub transports, planted FAKE credential values only, no
network, and every piece of process-global state a test moves is
restored on cleanup.
"""
import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import config


@contextlib.contextmanager
def _env(**updates):
    """Set/remove process env vars for a block, restoring after.

    A value of None removes the variable for the block.
    """
    saved = {k: os.environ.get(k) for k in updates}
    for k, v in updates.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class _PresetGuard(unittest.TestCase):
    """Save/restore the loaded-preset global around preset tests."""

    def setUp(self):
        self._saved_preset = config._LOADED_MODEL_PRESET
        self.addCleanup(self._restore_preset)

    def _restore_preset(self):
        config._LOADED_MODEL_PRESET = self._saved_preset


# ---------------------------------------------------------------- config

class ConfigIdentityAndPriceTests(unittest.TestCase):
    def test_stealth_alpha_identity_rejects_non_string_labels(self):
        self.assertFalse(config.is_stealth_alpha_id(None))
        self.assertFalse(config.is_stealth_alpha_id(123))
        self.assertFalse(config.is_stealth_alpha_id(["stealth/x"]))

    def test_committed_price_rejects_non_string_models(self):
        self.assertIsNone(config._stealth_committed_price(None))
        self.assertIsNone(config._stealth_committed_price(42))

    def test_committed_price_meta_branch(self):
        # A committed Meta offer prices from the Meta pack...
        self.assertEqual(config._stealth_committed_price("muse-spark-1.3"),
                         (1.25e-6, 4.25e-6))
        # ...and a muse- id with no committed offer fails closed.
        self.assertIsNone(config._stealth_committed_price("muse-uncommitted-9"))

    def test_committed_price_fireworks_branch(self):
        from harness.fireworks import resolve_offer as fw_offer
        model = "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b"
        offer = fw_offer(model)
        self.assertEqual(config._stealth_committed_price(model),
                         (offer.price.prompt, offer.price.completion))
        self.assertIsNone(config._stealth_committed_price(
            "accounts/fireworks/models/not-a-committed-model"))


class ConfigSnapshotLoaderTests(unittest.TestCase):
    def setUp(self):
        self._saved = config.__dict__["_openrouter_catalog_snapshot"]
        self.addCleanup(self._restore)

    def _restore(self):
        config.__dict__["_openrouter_catalog_snapshot"] = self._saved

    def test_loader_reads_committed_snapshot_and_caches(self):
        config.__dict__["_openrouter_catalog_snapshot"] = None
        snap = config._load_openrouter_catalog_snapshot()
        self.assertIsInstance(snap, dict)
        self.assertTrue(snap, "the committed snapshot table is non-empty")
        self.assertIs(config._load_openrouter_catalog_snapshot(), snap)

    def test_loader_fails_closed_on_a_missing_snapshot_file(self):
        config.__dict__["_openrouter_catalog_snapshot"] = None
        missing = os.path.join(tempfile.gettempdir(),
                               "harness-no-such-snapshot.json")
        with mock.patch.object(config, "OPENROUTER_CATALOG_SNAPSHOT_PATH",
                               missing):
            self.assertEqual(config._load_openrouter_catalog_snapshot(), {})


class ConfigKeyResolverTests(unittest.TestCase):
    def test_nim_key_falls_back_to_the_process_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "nvidia.env")
            with _env(NVIDIA_API_KEY="FAKE-NIM-KEY", HARNESS_NVIDIA_KEY=None):
                self.assertEqual(config.resolve_nim_key(key_file=missing),
                                 "FAKE-NIM-KEY")

    def test_zai_key_reads_the_given_key_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "zai.env")
            Path(path).write_text("ZAI_API_KEY=FAKE-ZAI-KEY\n",
                                  encoding="utf-8")
            with _env(ZAI_API_KEY=None, HARNESS_ZAI_KEY=None):
                self.assertEqual(config.resolve_zai_key(key_file=path),
                                 "FAKE-ZAI-KEY")

    def test_cloudflare_key_falls_back_to_the_process_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "cloudflare.env")
            with _env(CLOUDFLARE_API_TOKEN="FAKE-CF-TOKEN",
                      HARNESS_CLOUDFLARE_KEY=None):
                self.assertEqual(
                    config.resolve_cloudflare_key(key_file=missing),
                    "FAKE-CF-TOKEN")

    def test_google_key_reads_the_given_key_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "google.env")
            Path(path).write_text("GOOGLE_API_KEY=FAKE-GOOGLE-KEY\n",
                                  encoding="utf-8")
            with _env(GOOGLE_API_KEY=None, HARNESS_GOOGLE_KEY=None):
                self.assertEqual(config.resolve_google_key(key_file=path),
                                 "FAKE-GOOGLE-KEY")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- spend

class SpendPresetPreflightTests(_PresetGuard):
    FREE_ID = "google/gemma-4-31b-it:free"

    def _governor(self, models, max_cost=1.0):
        from harness.spend import SpendGovernor
        from tests._fake import FakeTransport
        return SpendGovernor(FakeTransport(models=models), "sk-test",
                             max_cost=max_cost)

    def test_jev_preflight_returns_worst_case_under_stealth_preset(self):
        from harness.config import load_settings
        from harness.jev import jev_cost
        with _env(HARNESS_MODEL_PRESET=None):
            load_settings(overrides={"model_preset": "stealth"})
            gov = self._governor([], max_cost=0.10)
            # Without the preset branch this worst case exceeds the
            # governor's ceiling and refuses; under the zero-spend
            # preset the Jev component is verifier spend and the
            # preflight returns the worst case untested.
            self.assertEqual(gov.preflight_jev(100000), jev_cost(100000))

    def test_free_preset_preflight_refuses_a_nonzero_worst_case(self):
        from harness.config import load_settings
        from harness.errors import HarnessError
        from tests._fake import m
        with _env(HARNESS_MODEL_PRESET=None):
            load_settings(overrides={"model_preset": "free"})
            # Landing interaction (#1115 x #892, 2026-12-10): this case
            # originally pinned the fetched-pricing second check (a $0
            # id whose live-fetched price was nonzero). GD-1 (#1110)
            # superseded that mechanism: packs/tiers.snapshot.json is
            # the single price table of record and fetched pricing is
            # never a runtime source, so a :free id prices (0, 0) from
            # the table by construction. The invariant that survives --
            # a zero-spend preset refuses a nonzero-priced candidate
            # before dispatch -- is now enforced at the free gate, and
            # is pinned here in that form: deepseek-v4-flash carries a
            # nonzero price in the table of record.
            paid_id = "deepseek/deepseek-v4-flash"
            gov = self._governor([m(paid_id, prompt="0.000001",
                                    completion="0.000001")])
            with self.assertRaises(HarnessError) as ctx:
                gov.preflight("plan the work",
                              [("apply", paid_id, 2000, 0)])
            self.assertIn("refuses model", str(ctx.exception))

    def test_free_preset_preflight_admits_a_zero_worst_case(self):
        from harness.config import load_settings
        from tests._fake import m
        with _env(HARNESS_MODEL_PRESET=None):
            load_settings(overrides={"model_preset": "free"})
            gov = self._governor([m(self.FREE_ID, prompt="0",
                                    completion="0")])
            # Exactly $0 worst case: the free gate loop runs and the
            # preflight proceeds without a refusal.
            gov.preflight("plan the work", [("apply", self.FREE_ID, 2000, 0)])


# ------------------------------------------------- waist + sliding_scale

class StealthLadderTests(_PresetGuard):
    def test_waist_ladder_composes_from_the_qualifying_pool(self):
        from harness.config import load_settings, stealth_qualifying_pool
        from harness.waist import resolve_waist_ladder
        with _env(HARNESS_MODEL_PRESET=None):
            load_settings(overrides={"model_preset": "stealth"})
            pool = stealth_qualifying_pool()
            self.assertTrue(pool)
            # No custom frontier: the ladder is the pool, in order.
            self.assertEqual(resolve_waist_ladder(use_free=True), list(pool))
            # A qualifying custom frontier heads the ladder, unduplicated.
            head = "kilo/stealth/glyph-cluster"
            self.assertIn(head, pool)
            ladder = resolve_waist_ladder(use_free=True, custom_frontier=head)
            self.assertEqual(ladder[0], head)
            self.assertEqual(ladder[1:], [m for m in pool if m != head])

    def test_preset_model_ladder_uses_the_qualifying_pool(self):
        from harness.config import load_settings, stealth_qualifying_pool
        from harness.sliding_scale import preset_model_ladder
        settings = load_settings(overrides={"model_preset": "stealth"})
        self.assertEqual(preset_model_ladder(0, settings=settings),
                         list(stealth_qualifying_pool()))


# --------------------------------------------------------- free_baseline

class FreeBaselineGuardTests(unittest.TestCase):
    def test_extract_json_rejects_empty_and_braceless_text(self):
        from harness import free_baseline
        self.assertIsNone(free_baseline._extract_json(""))
        self.assertIsNone(free_baseline._extract_json("no object in here"))
        # Braces present but the slice is not JSON: the parse-failure
        # refusal, a different line than the braceless one.
        self.assertIsNone(free_baseline._extract_json("{bad json}"))
        self.assertEqual(free_baseline._extract_json('pre {"a": 1} post'),
                         {"a": 1})

    def test_generated_code_without_the_function_is_refused_pre_spawn(self):
        from harness import free_baseline
        # Empty response and no `def solve` in the response: the probe
        # refuses before any child interpreter is spawned.
        self.assertFalse(free_baseline._run_generated_code(
            "", "solve", []))
        self.assertFalse(free_baseline._run_generated_code(
            "here is some prose about the problem", "solve", []))

    def test_no_content_marker_accepts_none(self):
        from harness import free_baseline
        self.assertTrue(free_baseline._is_no_content(None))
        self.assertTrue(free_baseline._is_no_content("   "))
        self.assertFalse(free_baseline._is_no_content("an answer"))

    def test_a_raising_checker_scores_the_probe_failed(self):
        from harness import free_baseline

        def boom(text):
            raise RuntimeError("checker blew up")

        with mock.patch.dict(free_baseline.PROBES,
                             {"extraction": (("core prompt", boom),
                                             ("hard prompt", boom))}):
            record = free_baseline.run_baseline(
                lambda model, prompt, max_tokens: "an answer",
                "some/model", activities=["extraction"])
        entry = record["activities"]["extraction"]
        self.assertEqual(entry["tier"], 0)
        self.assertFalse(entry["core"])


# ------------------------------------------------------ ledger_analytics

class LedgerBandDenialTests(unittest.TestCase):
    def _report(self, entries):
        from harness.ledger_analytics import LedgerAnalytics
        return LedgerAnalytics(entries=entries).participation_report()

    def test_a_preview_band_denial_is_not_strike_evidence(self):
        # A soft denial whose reason is the preview-only trust band is
        # the lockout speaking: it counts neither as a host trust gate
        # nor as a denial against the named model.
        report = self._report([{
            "event": "trust_gate", "severity": "soft",
            "reason": "preview-only trust band: no verified history yet",
            "combined": 0, "model": "some/model",
        }])
        self.assertEqual(report["trust_gates"], 0)
        # The skipped event leaves no model row at all (or a zero one).
        self.assertEqual(
            report["calibration"].get("some/model", {})
            .get("trust_denials", 0), 0)

    def test_a_hostile_denial_still_counts(self):
        # Control: the band skip is severity-gated -- a hostile denial
        # with the same band-shaped reason remains evidence.
        report = self._report([{
            "event": "trust_gate", "severity": "hostile",
            "reason": "preview-only trust band: no verified history yet",
            "combined": 0, "model": "some/model",
        }])
        self.assertEqual(report["trust_gates"], 1)
        self.assertEqual(
            report["calibration"]["some/model"]["trust_denials"], 1)
        self.assertEqual(
            report["calibration"]["some/model"]["trust_hostile"], 1)


# --------------------------------------------- apply_policy + jev_policy

class JevComponentUnderPresetTests(_PresetGuard):
    def test_counted_component_excludes_jev_under_a_zero_spend_preset(self):
        from harness.apply_policy import _counted_jev_component
        from harness.config import load_settings
        stealth = load_settings(overrides={"model_preset": "stealth"})
        # Verifier spend is not model spend: under the preset the Jev
        # component counts as zero against the task cap.
        self.assertEqual(_counted_jev_component(0.5, stealth), 0.0)
        # Control: without a zero-spend preset the full worst case counts.
        plain = load_settings()
        self.assertEqual(_counted_jev_component(0.5, plain), 0.5)

    def test_reserve_returns_none_under_stealth_preset(self):
        from harness.config import load_settings
        from harness.jev_policy import policy_for
        from harness.spend import SpendGovernor
        from tests._fake import FakeTransport
        with _env(HARNESS_MODEL_PRESET=None):
            governor = SpendGovernor(FakeTransport(), "sk-test",
                                     max_cost=1.0)
            policy = policy_for(load_settings(), transport=FakeTransport(),
                                governor=governor, ledger=None)
            # Loaded last: _reserve reads the process-global preset.
            load_settings(overrides={"model_preset": "stealth"})
            # Reserving the Jev worst case against the preset's
            # hard-zeroed model ceiling would refuse every keyed
            # evaluation; the reserve is skipped (the evaluator still
            # records each call's real cost in the ledger).
            self.assertIsNone(policy._reserve("apply", 1000))


# ---------------------------------------------------------------- consent

class ConsentTruncatedOutputTests(unittest.TestCase):
    def test_a_severed_json_answer_is_the_truncated_output_class(self):
        from harness.consent import probe_consent
        from harness.spend import SpendGovernor
        from tests._fake import FakeTransport, comp, m
        judge = "inclusionai/ling-2.6-flash"
        # A "{"-prefixed body severed mid-string: the output cap ran
        # out while the decision was being written. That is the
        # truncated-output class, distinct from a prose answer (which
        # stays a plain unparseable) -- and it is unusable, so the
        # single-candidate probe fails closed to defer.
        fake = FakeTransport(
            models=[m(judge)],
            posts=[comp('{"decision": "acce'), comp('{"decision": "acce')])
        gov = SpendGovernor(fake, "sk-test")
        result = probe_consent(transport=fake, api_key="sk-test",
                               governor=gov, task_id="d12",
                               task="Do the work", model=judge, ledger=None)
        self.assertEqual(result["decision"], "defer")
        errors = [a.get("error", "") for a in result["attempts"]]
        self.assertTrue(any("truncated output" in e for e in errors),
                        errors)


# ----------------------------------------------------------- direct_compat

class DirectCompatOverrideTests(unittest.TestCase):
    def test_cloudflare_base_url_env_override_wins(self):
        from harness import direct_compat
        with _env(HARNESS_CLOUDFLARE_BASE_URL="https://override.example/"):
            self.assertEqual(
                direct_compat.base_url_for(
                    "cloudflare/@cf/meta/llama-3.1-8b-instruct"),
                "https://override.example")


# ----------------------------------------------------------- plan_evidence

class PlanEvidenceExclusionTests(unittest.TestCase):
    def test_an_unreadable_candidate_is_excluded_not_fatal(self):
        from harness.plan_evidence import _curated_brief

        def reader(path):
            if path == "gone.py":
                raise OSError("no such file")
            return "x = 1\n"

        # A plan lane may name a file that does not exist yet: the
        # unreadable candidate lands in the brief's excluded scope and
        # the brief is still built from the usable candidates.
        pack, _tokens = _curated_brief(
            "ship the change", ["gone.py", "ok.py"], reader=reader,
            allowance_tokens=100000)
        self.assertIsNotNone(pack)


# ----------------------------------------------------------- edit_lifecycle

class EditVerifyOnlyThreadingTests(unittest.TestCase):
    def test_verify_only_reaches_the_engine_call(self):
        from unittest.mock import MagicMock, patch

        from harness.agent import AutonomousAgent
        from harness.config import (DEFAULT_MAX_COST, DEFAULT_TASK_MAX_COST,
                                    load_settings)
        from harness.errors import HarnessError

        # The agent-lane settings form tests/test_agent.py pins: the
        # hourglass disarmed explicitly, no live Jev key.
        settings = load_settings()
        settings.max_cost = DEFAULT_MAX_COST
        settings.task_max_cost = DEFAULT_TASK_MAX_COST
        settings.jev_api_key = ""
        settings.hourglass_confirm = False
        settings.hourglass_isolate = False
        settings.hourglass_parallel = False
        settings.hourglass_require_attestation = False
        settings.hourglass_stages = ["context", "execution", "verification"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "harness").mkdir()
            (root / "harness" / "calc.py").write_text(
                "def add(a, b): return a + b\n", encoding="utf-8")
            agent = AutonomousAgent(settings=settings, root_dir=root,
                                    history_dir=root)
            seen = []

            def fake_apply_edit(file_path, instruction, **kwargs):
                seen.append(kwargs)
                content = "def add(a: int, b: int) -> int: return a + b\n"
                return {"status": "ok", "cost": 0.0, "content": content,
                        "diff": "--- a/harness/calc.py\n"
                                "+++ b/harness/calc.py\n@@ -1 +1 @@\n"
                                "-def add(a, b): return a + b\n"
                                "+def add(a: int, b: int) -> int: "
                                "return a + b\n"}

            mock_engine = MagicMock()
            mock_engine.apply_edit.side_effect = fake_apply_edit
            # The governor seams the agent-lane suites patch: no key
            # verification and no provider call can happen from here.
            with patch("harness.edit_lifecycle.governor_for",
                       return_value=(None, MagicMock())), \
                 patch("harness.spend.SpendGovernor.verify_key",
                       return_value=None), \
                 _env(HARNESS_JEV_DISABLE="1"), \
                 patch("harness.edit_lifecycle.apply_session",
                       return_value=mock_engine), \
                 patch.object(AutonomousAgent, "_orchestrator_chat_fn",
                              side_effect=HarnessError("hermetic test")):
                res = agent._handle_edit(
                    "Update harness/calc.py with type annotations",
                    "d12-verify", True, verify_only=True)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(seen, "the engine was called")
            # The F9 threading: a preview run's flag survives into the
            # engine call itself, or the trust gate's own remedy
            # ("re-send with verify_only") is unreachable.
            self.assertTrue(all(k.get("verify_only") is True for k in seen),
                            seen)
