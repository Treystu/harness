"""S8 (#1110, reduced per GD-1): resolve_model_spec refuses a SHIPPED
model that has no context spec instead of silently returning
DEFAULT_MODEL_SPEC. Non-shipped unknowns keep the family/default
behavior. The shipped set's one currently-unspecced id is
cohere/north-mini-code:free -- departed from the live catalog (see the
S2 strike), still present in config's free pools; the refusal names it
until the pools or the spec table are cured.
"""
import unittest

from harness.dynamic_allocation import (
    DEFAULT_MODEL_SPEC,
    ModelContextSpec,
    resolve_model_spec,
)


class ShippedSpecRefusal1110Tests(unittest.TestCase):
    def test_shipped_unspecced_model_is_refused_by_name(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_model_spec("cohere/north-mini-code:free")
        self.assertIn("cohere/north-mini-code:free", str(ctx.exception))
        self.assertIn("KNOWN_MODEL_SPECS", str(ctx.exception))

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


if __name__ == "__main__":
    unittest.main()
