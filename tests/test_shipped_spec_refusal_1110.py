"""S8 (#1110, reduced per GD-1): resolve_model_spec refuses a SHIPPED
model that has no context spec instead of silently returning
DEFAULT_MODEL_SPEC. Non-shipped unknowns keep the family/default
behavior.

Landing interaction (#1115 x #892, 2026-12-10): on the merged tree the
original example id (cohere/north-mini-code:free) no longer ships --
the snapshot-composed pools dropped it -- and two live gaps surfaced
instead: nemotron-3-ultra-550b-a55b:free (specced in
dynamic_allocation) and the delisted flint-v1.0 in ESCALATION_POOL_FREE
(replaced by its successor flint-v1.1 in config). The refusal case is
therefore pinned hermetically (a synthetic shipped id), and a coverage
case pins the invariant itself: every shipped id resolves.
"""
import unittest
from unittest import mock

import harness.config as config
from harness.dynamic_allocation import (
    DEFAULT_MODEL_SPEC,
    ModelContextSpec,
    resolve_model_spec,
)


class ShippedSpecRefusal1110Tests(unittest.TestCase):
    def test_shipped_unspecced_model_is_refused_by_name(self):
        shipped = set(config.shipped_model_ids())
        shipped.add("acme/shipped-but-unspecced:free")
        with mock.patch.object(config, "shipped_model_ids",
                               return_value=shipped):
            with self.assertRaises(ValueError) as ctx:
                resolve_model_spec("acme/shipped-but-unspecced:free")
        self.assertIn("acme/shipped-but-unspecced:free", str(ctx.exception))
        self.assertIn("KNOWN_MODEL_SPECS", str(ctx.exception))

    def test_every_shipped_model_resolves_a_spec(self):
        for model_id in sorted(config.shipped_model_ids()):
            with self.subTest(model_id=model_id):
                self.assertIsInstance(resolve_model_spec(model_id),
                                      ModelContextSpec)

    def test_gpt5_mini_and_luna_have_catalog_specs(self):
        self.assertEqual(
            resolve_model_spec("openai/gpt-5-mini"),
            ModelContextSpec(400_000, 128_000))
        self.assertEqual(
            resolve_model_spec("openai/gpt-5.6-luna"),
            ModelContextSpec(1_050_000, 128_000))

    def test_non_shipped_unknown_keeps_default_behavior(self):
        self.assertEqual(
            resolve_model_spec("unknown-provider/foo-bar"),
            DEFAULT_MODEL_SPEC)

    def test_family_fallbacks_for_non_shipped_unknowns(self):
        # D12 coverage (PR #1115 landing): the substring family
        # fallbacks in resolve_model_spec, exercised with non-shipped
        # ids no KNOWN_MODEL_SPECS family entry claims first.
        self.assertEqual(
            resolve_model_spec("acme/gemini-clone"),
            ModelContextSpec(1_048_576, 65_536))
        self.assertEqual(
            resolve_model_spec("acme/deepseek-clone"),
            ModelContextSpec(131_072, 8_192))
        self.assertEqual(
            resolve_model_spec("acme/gpt-4-clone"),
            ModelContextSpec(128_000, 16_384))


if __name__ == "__main__":
    unittest.main()
