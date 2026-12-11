"""#1110 S5+S6: one stage vocabulary, owned by plan_contracts.

Before this strike the stage words had three homes: plan_contracts'
STAGE_ORDER (the declared owner), a restated 4-tuple in config, and a
divergent 3-stage tuple under the same concept-name in jev_packs. Now
both consumers derive from STAGE_ORDER structurally, so the vocabulary
cannot drift again without a test noticing.
"""
import unittest

from harness.config import DEFAULT_HOURGLASS_STAGES
from harness.jev_packs import HOURGLASS_STAGES
from harness.plan_contracts import STAGE_ORDER, STAGE_VERIFICATION


class StageVocabularyTests(unittest.TestCase):
    def test_config_default_is_stage_order_itself(self):
        self.assertIs(DEFAULT_HOURGLASS_STAGES, STAGE_ORDER)
        self.assertEqual(DEFAULT_HOURGLASS_STAGES,
                         ("context", "planning", "execution", "verification"))

    def test_jev_packs_restart_targets_derive_from_stage_order(self):
        self.assertEqual(HOURGLASS_STAGES,
                         tuple(s for s in STAGE_ORDER
                               if s != STAGE_VERIFICATION))
        self.assertEqual(HOURGLASS_STAGES,
                         ("context", "planning", "execution"))
        self.assertNotIn(STAGE_VERIFICATION, HOURGLASS_STAGES)


if __name__ == "__main__":
    unittest.main()
