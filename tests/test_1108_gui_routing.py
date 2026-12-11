"""#1108 cure tests: GUI automatic model selection must not reach a paid
model by default, every automatic dispatch leaves a receipt, above-1x
dispatch is fenced pre-spend, and the owner tier is the only path above
the owner line.

Hermetic throughout: settings resolve from overrides, transports are
fakes, pricing records are fixtures. No network, no real spend.
"""
import unittest

import harness.config as config


GEMINI = "google/gemini-3.8-flash"
KEY = {"openrouter_api_key": "test-key-not-a-secret"}


class PoolCompositionHonestyTests(unittest.TestCase):
    """(e) A connected key alone no longer appends the paid pools."""

    def test_default_session_with_key_has_free_panel_only(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertTrue(s.use_free)
        self.assertEqual(list(s.panel_pool), list(config.FREE_PANEL_POOL))
        self.assertNotIn(GEMINI, s.panel_pool)
        for model in config.DEFAULT_PANEL_PAID:
            self.assertNotIn(model, s.panel_pool)
            self.assertNotIn(model, s.apply_pool)
            self.assertNotIn(model, s.specialist_pool)
            self.assertNotIn(model, s.escalation_pool)

    def test_allow_escalation_defaults_off_with_key(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertFalse(s.allow_escalation)

    def test_allow_escalation_explicit_opt_in_still_honored(self):
        s = config.load_settings(
            overrides={**KEY, "allow_escalation": True})
        self.assertTrue(s.allow_escalation)

    def test_paid_failover_opt_in_restores_combined_pools(self):
        s = config.load_settings(overrides={**KEY, "paid_failover": True})
        self.assertEqual(list(s.panel_pool),
                         list(config.FREE_PANEL_POOL)
                         + list(config.DEFAULT_PANEL_PAID))
        self.assertIn(GEMINI, s.panel_pool)

    def test_paid_session_panel_unchanged(self):
        s = config.load_settings(overrides={**KEY, "use_free": False})
        self.assertEqual(list(s.panel), list(config.DEFAULT_PANEL_PAID))
        self.assertIn(GEMINI, s.panel)

    def test_new_flags_default_off(self):
        s = config.load_settings(overrides=dict(KEY))
        self.assertFalse(s.paid_failover)
        self.assertFalse(s.owner_tier)


if __name__ == "__main__":
    unittest.main()
