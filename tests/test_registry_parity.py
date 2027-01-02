"""Registry parity: declared vocabulary vs the write executor table.

``driver_core/actions.py DEFAULT_VOCABULARY`` and
``driver_core/executor_registry.py:162 WRITE_EXECUTORS`` describe the same fact
in two places and nothing compared them. A drift probe could not even be written:
``set(vocabulary)`` raised ``TypeError: 'Vocabulary' object is not iterable``.

These tests pin the comparison in both directions and prove the guard has teeth
by injecting a drift row into a copy, never into the real registry.
"""

from __future__ import annotations

import unittest

from driver_core.actions import (DEFAULT_VOCABULARY, IRREVERSIBLE, MUTATING,
                                 Action, Vocabulary)
from driver_core.executor_registry import WRITE_EXECUTORS
from driver_core.registry_parity import (declared_write_executors,
                                         parity_gaps, require_parity)

DECLARED_WRITE = ["click", "delete_file", "focus", "launch_app", "press_key",
                  "scroll", "submit_irreversible", "type_text", "write_file"]


def _write_action(name, executor):
    return Action(name, MUTATING, executor, (),
                  f"injected {name}", "composer")


class VocabularyIterationTests(unittest.TestCase):
    def test_a_vocabulary_is_iterable_in_declaration_order(self):
        actions = list(DEFAULT_VOCABULARY)
        self.assertEqual([a.name for a in actions],
                         [a.name for a in DEFAULT_VOCABULARY.actions()])

    def test_membership_is_by_declared_name(self):
        self.assertIn("click", DEFAULT_VOCABULARY)
        self.assertNotIn("click_typo", DEFAULT_VOCABULARY)

    def test_iteration_did_not_change_the_existing_surface(self):
        self.assertEqual(len(list(DEFAULT_VOCABULARY)),
                         len(DEFAULT_VOCABULARY.names()))
        self.assertEqual(DEFAULT_VOCABULARY.names(),
                         tuple(sorted(list(DEFAULT_VOCABULARY.names()))))


class ParityTests(unittest.TestCase):
    def test_the_tree_agrees_today(self):
        self.assertEqual(sorted(declared_write_executors(DEFAULT_VOCABULARY)),
                         DECLARED_WRITE)

    def test_no_gaps_in_the_shipped_tree(self):
        gaps = parity_gaps(DEFAULT_VOCABULARY)
        self.assertEqual(gaps["declared_unhandled"], [])
        self.assertEqual(gaps["handled_undeclared"], [])
        self.assertTrue(gaps["clean"])
        require_parity(DEFAULT_VOCABULARY)

    def test_read_only_actions_are_out_of_scope(self):
        """Read executors are built in; they are not part of the write gate."""
        declared = declared_write_executors(DEFAULT_VOCABULARY)
        self.assertNotIn("read_dom", declared)
        self.assertNotIn("observe", declared)


class DriftInjectionTests(unittest.TestCase):
    """Injected rows, never the real table."""

    def _vocabulary_with(self, *extra):
        return Vocabulary("injected", "0.0.1",
                          list(DEFAULT_VOCABULARY) + list(extra))

    def test_a_declared_but_unhandled_action_is_reported_by_name(self):
        vocabulary = self._vocabulary_with(_write_action("teleport", "teleport"))
        gaps = parity_gaps(vocabulary)
        self.assertEqual(gaps["declared_unhandled"], ["teleport"])
        self.assertEqual(gaps["handled_undeclared"], [])
        self.assertFalse(gaps["clean"])

    def test_a_handler_nothing_declares_is_reported_by_name(self):
        gaps = parity_gaps(DEFAULT_VOCABULARY,
                           handlers=dict(WRITE_EXECUTORS, ghost=object()))
        self.assertEqual(gaps["handled_undeclared"], ["ghost"])
        self.assertFalse(gaps["clean"])

    def test_a_missing_handler_is_reported_by_name(self):
        table = {k: v for k, v in WRITE_EXECUTORS.items() if k != "delete_file"}
        gaps = parity_gaps(DEFAULT_VOCABULARY, handlers=table)
        self.assertEqual(gaps["declared_unhandled"], ["delete_file"])
        self.assertFalse(gaps["clean"])

    def test_require_parity_refuses_a_drifted_pair(self):
        vocabulary = self._vocabulary_with(_write_action("teleport", "teleport"))
        with self.assertRaises(AssertionError) as caught:
            require_parity(vocabulary)
        self.assertIn("teleport", str(caught.exception))

    def test_the_injection_left_the_real_registry_untouched(self):
        self.assertEqual(sorted(WRITE_EXECUTORS), DECLARED_WRITE)
        self.assertNotIn("ghost", WRITE_EXECUTORS)
        self.assertTrue(parity_gaps(DEFAULT_VOCABULARY)["clean"])


if __name__ == "__main__":
    unittest.main()
