"""Issue #1142 (from the #1136 verification gate): direct backends
never serve chat seats.

Across all 303 verification ledger rows, every seat was served by an
OpenRouter-catalog route although the home held groq / nvidia /
google / zai / cloudflare credentials: the chat seat pools (panel,
panel_pool, apply_pool, escalation_pool, specialist_pool) were
composed from the OpenRouter catalog only, and settings.local_pool
reached the seats only through the availability layer's
total-exhaustion failover.

The cure (T6): at load, when a direct provider's key is configured,
its committed-catalog ids are admitted into the chat seat pools,
merged cheapest-first by committed blended cost across backends
(existing members keep their relative order). A plain free session
admits only committed-$0 direct ids (the #1108 rule); stealth/free
presets are untouched; no key, no admission.

Hermetic throughout: isolated homes and stub transports only.
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import MagicMock, patch

from harness import config
from harness.agent import AutonomousAgent
from harness.config import load_settings
from harness.spend import SpendGovernor
from tests._fake import FakeTransport

_GROQ_20B = "groq/openai/gpt-oss-20b"
_GROQ_120B = "groq/openai/gpt-oss-120b"
_DIRECT_PREFIXES = ("groq/", "nim/", "zai/", "cloudflare/",
                    "googleai/", "cerebras/", "tokenrouter/", "kilo/")
_PROVIDER_ENV = (
    "GROQ_API_KEY", "HARNESS_GROQ_KEY", "CEREBRAS_API_KEY",
    "HARNESS_CEREBRAS_KEY", "KILO_API_KEY", "HARNESS_KILO_KEY",
    "TOKENROUTER_API_KEY", "HARNESS_TOKENROUTER_KEY",
    "NVIDIA_API_KEY", "HARNESS_NVIDIA_KEY", "ZAI_API_KEY",
    "HARNESS_ZAI_KEY", "CLOUDFLARE_API_TOKEN", "HARNESS_CLOUDFLARE_KEY",
    "CLOUDFLARE_ACCOUNT_ID", "GOOGLE_API_KEY", "HARNESS_GOOGLE_KEY",
    "OPENROUTER_API_KEY", "HARNESS_MODEL_PRESET",
    "HARNESS_GROQ_BASE_URL", "HARNESS_CEREBRAS_BASE_URL",
    "HARNESS_KILO_BASE_URL", "HARNESS_TOKENROUTER_BASE_URL",
    "HARNESS_NIM_BASE_URL", "HARNESS_ZAI_BASE_URL",
    "HARNESS_CLOUDFLARE_BASE_URL", "HARNESS_GOOGLEAI_BASE_URL")


class _IsolatedHome(unittest.TestCase):
    """Point HOME, USERPROFILE and CONFIG_DIR at a temp dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.config_dir = self.home / ".config" / "harness"
        self.config_dir.mkdir(parents=True)
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        self._env = mock.patch.dict(os.environ, env)
        self._env.start()
        for name in _PROVIDER_ENV:
            os.environ.pop(name, None)
        self._cfg = mock.patch.object(
            config, "CONFIG_DIR", str(self.config_dir))
        self._cfg.start()

    def tearDown(self):
        self._cfg.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _write_key(self, name, text):
        (self.config_dir / name).write_text(text, encoding="utf-8")


def _direct_members(pool):
    return [m for m in pool if m.startswith(_DIRECT_PREFIXES)]


class AdmissionTests(_IsolatedHome):
    """Pool composition at load: key-gated, cheapest-first across
    backends, free discipline preserved."""

    def test_groq_key_admits_groq_ids_into_the_chat_seat_pools(self):
        self._write_key("groq.env", "GROQ_API_KEY=<redacted>\n")
        settings = load_settings(overrides={"use_free": False})
        for pool in (settings.panel, settings.panel_pool,
                     settings.apply_pool, settings.escalation_pool):
            self.assertIn(_GROQ_20B, pool)
            self.assertIn(_GROQ_120B, pool)
        # Cheapest-capable across backends: the 20b (blended $0.136/M)
        # precedes the 120b (blended $0.245/M), and every priceable
        # member ahead of the 20b is no more expensive than it is --
        # the $0 OpenRouter free pool keeps the head of the ladder.
        pool = settings.apply_pool
        self.assertLess(pool.index(_GROQ_20B), pool.index(_GROQ_120B))
        head = pool[:pool.index(_GROQ_20B)]
        for member in head:
            cost = config._blended_committed_cost(member)
            if cost is not None:
                self.assertLessEqual(
                    cost, config._blended_committed_cost(_GROQ_20B),
                    member)

    def test_no_key_admits_no_direct_ids(self):
        settings = load_settings()
        for pool in (settings.panel, settings.panel_pool,
                     settings.apply_pool, settings.escalation_pool,
                     settings.specialist_pool):
            self.assertEqual(_direct_members(pool), [], pool)

    def test_free_session_admits_only_zero_cost_direct_ids(self):
        self._write_key("groq.env", "GROQ_API_KEY=<redacted>\n")
        self._write_key("nvidia.env", "NVIDIA_API_KEY=<redacted>\n")
        # The plain free session (use_free is the default load).
        settings = load_settings()
        # Groq's offers are priced: a plain free session must not
        # gain a priced route (#1108). NVIDIA's committed offers are
        # $0: they are admitted.
        for pool in (settings.panel, settings.panel_pool,
                     settings.apply_pool, settings.escalation_pool):
            self.assertNotIn(_GROQ_20B, pool)
            self.assertNotIn(_GROQ_120B, pool)
        admitted = _direct_members(settings.panel_pool)
        self.assertTrue(any(m.startswith("nim/") for m in admitted))
        for member in admitted:
            self.assertEqual(
                config._free_committed_price(member), (0.0, 0.0), member)


class _UrlDispatchTransport:
    """OpenRouter 429s; the Groq backend answers. Records every POST."""

    def __init__(self):
        self.posts = []

    def post(self, url, api_key, payload, timeout=45):
        self.posts.append((url, payload.get("model")))
        if "api.groq.com" in url:
            return 200, {"choices": [{"message": {
                "content": "the direct backend answer"},
                "finish_reason": "stop"}], "usage": {"cost": 0.0}}
        if "openrouter.ai" in url:
            return 429, {"error": {"message": "rate limited"}}
        raise AssertionError(f"unexpected POST {url}")

    def get(self, url, api_key, timeout=15):
        if url.endswith("/key"):
            return {"data": {"label": "sk-or-v1-test", "limit": 1.0,
                             "limit_remaining": 0.99,
                             "limit_reset": "daily"}}
        if url.endswith("/models"):
            return {"data": []}
        raise AssertionError(f"unexpected GET {url}")


class RotationReachesDirectTests(_IsolatedHome):
    """The leg completes on a direct backend after the OpenRouter
    pool 429s -- the exact rotation the verification run never made."""

    def test_openrouter_429_rotation_completes_on_groq(self):
        self._write_key("groq.env", "GROQ_API_KEY=<redacted>\n")
        settings = load_settings(overrides={"use_free": False})
        settings.allow_escalation = False
        transport = _UrlDispatchTransport()
        with tempfile.TemporaryDirectory() as tmp:
            agent = AutonomousAgent(settings=settings,
                                    root_dir=Path(tmp),
                                    history_dir=Path(tmp),
                                    transport=transport)
            passing = {"native": True, "verdict": "pass",
                       "confidence": {"observed": 0.95,
                                      "supported": 0.95, "passed": True},
                       "supported": 0.95, "is_fallback": False,
                       "reasons": []}
            policy = MagicMock()
            policy.evaluate_answer.return_value = (
                MagicMock(), {"cost": 0.0})
            context = ("context", {},
                       SimpleNamespace(estimated_tokens=10), [])
            real_governor = SpendGovernor(FakeTransport(), "sk-test")
            with patch("harness.hourglass_lifecycle.policy_for",
                       return_value=policy), \
                    patch("harness.hourglass_lifecycle.ledger_for",
                          return_value=MagicMock()), \
                    patch("harness.hourglass_lifecycle.governor_for",
                          return_value=(None, real_governor)), \
                    patch.object(agent, "_jev_answer_envelope",
                                 return_value=passing), \
                    patch.object(agent, "_research_plan_decision",
                                 return_value=(None, object(),
                                               {"cost": 0.0})), \
                    patch.object(agent, "_hourglass_request_context",
                                 return_value=context):
                result = agent.run_hourglass_request(
                    "what is the capital of France?",
                    session_id="t6-rotation", web=False, max_rounds=3,
                    request_preflight={"source": "test",
                                       "choice": "direct",
                                       "native": False, "cost": 0.0})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["response"], "the direct backend answer")
        self.assertTrue(result["model"].startswith("groq/"))
        urls = [url for url, _model in transport.posts]
        self.assertTrue(any("openrouter.ai" in u for u in urls))
        self.assertTrue(any("api.groq.com" in u for u in urls))
        first_groq = next(i for i, u in enumerate(urls)
                          if "api.groq.com" in u)
        self.assertTrue(all("openrouter.ai" in u
                            for u in urls[:first_groq]))


class SpendLabelTests(unittest.TestCase):
    """Direct ids meter under their provider prefix, priced from the
    committed catalog (GD-1: never refuse-by-name once admitted)."""

    def test_groq_id_meters_under_its_provider_prefix(self):
        gov = SpendGovernor(FakeTransport(), "sk-test")
        gov.record_actual(0.001, _GROQ_20B)
        self.assertEqual(gov.cost_by_model().get(_GROQ_20B), 0.001)

    def test_admitted_groq_ids_carry_committed_prices(self):
        # Committed prices are per-token: $0.075/$0.30 and $0.15/$0.60
        # per million tokens respectively.
        self.assertEqual(config._free_committed_price(_GROQ_20B),
                         (7.5e-08, 3e-07))
        self.assertEqual(config._free_committed_price(_GROQ_120B),
                         (1.5e-07, 6e-07))


if __name__ == "__main__":
    unittest.main()


class MetaPresetExclusionTests(_IsolatedHome):
    """Codex disposition (#1136 c.7759893040), thread 4939226534 (P1):
    the admission block ran under the muse preset, merged non-Meta ids
    into the seat pools, and _enforce_meta_allowlist then refused the
    load entirely. Admission does not run under use_meta."""

    def test_muse_preset_with_a_direct_key_loads_allowlisted_only(self):
        self._write_key("groq.env", "GROQ_API_KEY=<redacted>\n")
        self._write_key("meta.env", "META_API_KEY=<redacted>\n")
        settings = load_settings(
            overrides={"model_preset": "muse", "use_free": False})
        self.assertTrue(settings.use_meta)
        for pool in (settings.panel, settings.panel_pool,
                     settings.apply_pool, settings.escalation_pool,
                     settings.specialist_pool):
            self.assertEqual(_direct_members(list(pool)), [])


class BlendedCostCompletenessTests(unittest.TestCase):
    """D12 cure round (#1143 rail, audit build 34298): the admission
    helpers' two unreached branches -- an unpriceable model has no
    blended cost to order on, and a direct id already in the pool is
    skipped instead of duplicated."""

    def test_an_unpriceable_model_has_no_blended_cost(self):
        # No committed price exists for this id in any committed
        # source, so admission must not order on a guess.
        self.assertIsNone(
            config._blended_committed_cost("groq/not-a-real-model-1143"))

    def test_a_priced_model_blends_its_committed_price(self):
        in_tok, out_tok = config.DIRECT_POOL_WORKLOAD
        self.assertEqual(
            config._blended_committed_cost(_GROQ_20B),
            in_tok * 7.5e-08 + out_tok * 3e-07)

    def test_admission_skips_a_direct_id_already_in_the_pool(self):
        pool = [_GROQ_120B, _GROQ_20B]
        merged = config.admit_direct_backends(pool, [_GROQ_20B])
        self.assertEqual(merged, pool)
        self.assertEqual(merged.count(_GROQ_20B), 1)
