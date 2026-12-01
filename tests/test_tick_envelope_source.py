"""D-CONST: the tick envelope has one source of truth, and two proven numbers.

Before the cure ``HARNESS_DRIVER_TICK_ENVELOPE`` was parsed twice with two
fallbacks -- ``1020`` in ``harness/laptop_driver_ctl.py`` and ``1200`` in
``scripts/windows_freebuff_watch.py`` -- so "the tick envelope" meant two
things depending on which module you asked, and nothing declared which was
authoritative.

The cure is single-sourcing, not re-tuning: the name, the parse and both
fallbacks are declared once in ``harness.driver_budget``, and this test proves
the *effective* values are unchanged. Every assertion about a number is about
the number the old inline expression produced.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from harness import driver_budget
from scripts import windows_freebuff_watch as watch


class SingleSourceTests(unittest.TestCase):
    def test_there_is_one_env_var_name(self):
        self.assertEqual(driver_budget.TICK_ENVELOPE_ENV,
                         "HARNESS_DRIVER_TICK_ENVELOPE")

    def test_the_two_declared_fallbacks_are_the_numbers_they_have_always_been(self):
        self.assertEqual(driver_budget.DEFAULT_TICK_ENVELOPE_SECONDS, 1020.0)
        self.assertEqual(driver_budget.STANDALONE_WATCH_FALLBACK_SECONDS, 1200.0)

    def test_the_controller_publishes_its_own_envelope_verbatim(self):
        # line 566 of the controller: str(int(TICK_ENVELOPE_SECONDS)) == "1020"
        self.assertEqual(str(int(driver_budget.DEFAULT_TICK_ENVELOPE_SECONDS)),
                         "1020")


class EffectiveValueIsUnchangedTests(unittest.TestCase):
    """With the variable set -- the runtime path, because the controller sets it
    before it starts the watch -- both readers produce the same number they did
    inline before the cure."""

    def test_the_watch_resolves_through_the_one_parser(self):
        """The watch binds the parser's answer for its own fallback.

        Read without patching: the module binds its constant at import, so the
        comparison is against the parser's answer for the same environment.
        """
        self.assertEqual(
            watch.TICK_ENVELOPE_SECONDS,
            driver_budget.tick_envelope_seconds(
                driver_budget.STANDALONE_WATCH_FALLBACK_SECONDS))

    def test_the_controller_is_not_rewritten_by_this_change(self):
        """The launcher's copy of the budget lives in ``_RUN_WATCH_PY``.

        ``harness/laptop_driver_ctl.py`` embeds the watch script as a string
        literal (lines 43-820), so its ``TICK_ENVELOPE_SECONDS`` is part of the
        *emitted program*, not a controller attribute. Single-sourcing the
        controller's copy would put ``driver_budget`` into a script that has no
        such import -- the generated runner would raise ``NameError``. This
        change therefore keeps its hands off that module, and this test pins it.
        """
        source = Path(watch.__file__).resolve().parents[1].joinpath(
            "harness", "laptop_driver_ctl.py").read_text(encoding="utf-8")
        self.assertIn(
            'float(os.environ.get("HARNESS_DRIVER_TICK_ENVELOPE", "1020") or 1020)',
            source)
        self.assertNotIn("driver_budget", source)

    def test_a_configured_value_still_wins_over_every_fallback(self):
        with mock.patch.dict(os.environ,
                             {driver_budget.TICK_ENVELOPE_ENV: "900"}):
            self.assertEqual(driver_budget.tick_envelope_seconds(), 900.0)
            self.assertEqual(driver_budget.tick_envelope_seconds(
                driver_budget.STANDALONE_WATCH_FALLBACK_SECONDS), 900.0)

    def test_an_unset_variable_keeps_each_module_on_its_historical_number(self):
        clean = {k: v for k, v in os.environ.items()
                 if k != driver_budget.TICK_ENVELOPE_ENV}
        with mock.patch.dict(os.environ, clean, clear=True):
            self.assertEqual(driver_budget.tick_envelope_seconds(), 1020.0)
            self.assertEqual(
                driver_budget.tick_envelope_seconds(
                    driver_budget.STANDALONE_WATCH_FALLBACK_SECONDS), 1200.0)

    def test_a_malformed_envelope_still_refuses_rather_than_defaulting(self):
        """The inline expression raised on ``abc``; the unified parse must too."""
        with mock.patch.dict(os.environ,
                             {driver_budget.TICK_ENVELOPE_ENV: "abc"}):
            with self.assertRaises(ValueError):
                driver_budget.tick_envelope_seconds()


if __name__ == "__main__":
    unittest.main()
