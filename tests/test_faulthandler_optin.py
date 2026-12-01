"""The faulthandler row: present, opt-in, and inert when unset.

``faulthandler`` returned zero hits across the tracked tree before this change,
so a hung tick could only be diagnosed by attaching to the process. The cure
adds an opt-in dump; the requirement that makes it safe is that an unset (or
nonsense) value changes nothing at all -- which is what these tests pin.
"""

from __future__ import annotations

import faulthandler
import os
import unittest
from unittest import mock

from harness import fault_dump


class InertWhenUnsetTests(unittest.TestCase):
    def setUp(self):
        self._was = faulthandler.is_enabled()
        if self._was:
            faulthandler.disable()
        faulthandler.cancel_dump_traceback_later()

    def tearDown(self):
        faulthandler.cancel_dump_traceback_later()
        if self._was:
            faulthandler.enable()
        else:
            faulthandler.disable()

    def test_unset_does_nothing_and_reports_false(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(fault_dump.FAULTHANDLER_ENV, None)
            self.assertFalse(fault_dump.enable_if_requested())
        self.assertFalse(faulthandler.is_enabled())

    def test_explicitly_disabled_values_do_nothing(self):
        for value in ("", "0", "false", "no", "off"):
            with mock.patch.dict(os.environ,
                                 {fault_dump.FAULTHANDLER_ENV: value}):
                self.assertFalse(fault_dump.enable_if_requested(), value)
            self.assertFalse(faulthandler.is_enabled(), value)

    def test_a_nonsense_value_is_not_a_request(self):
        for value in ("maybe", "-5", "0.0"):
            with mock.patch.dict(os.environ,
                                 {fault_dump.FAULTHANDLER_ENV: value}):
                self.assertFalse(fault_dump.enable_if_requested(), value)
            self.assertFalse(faulthandler.is_enabled(), value)

    def test_no_interval_is_scheduled_when_unset(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(fault_dump.FAULTHANDLER_ENV, None)
            self.assertIsNone(fault_dump.dump_interval_seconds())


class OptInTests(unittest.TestCase):
    def setUp(self):
        self._was = faulthandler.is_enabled()
        if self._was:
            faulthandler.disable()

    def tearDown(self):
        faulthandler.cancel_dump_traceback_later()
        if self._was:
            faulthandler.enable()
        else:
            faulthandler.disable()

    def test_truthy_values_enable_the_dump(self):
        for value in ("1", "true", "yes", "on", "TRUE"):
            with mock.patch.dict(os.environ,
                                 {fault_dump.FAULTHANDLER_ENV: value}):
                self.assertTrue(fault_dump.enable_if_requested(), value)
                self.assertTrue(faulthandler.is_enabled(), value)
                self.assertIsNone(fault_dump.dump_interval_seconds(), value)
            faulthandler.disable()

    def test_a_numeric_value_schedules_a_repeating_dump(self):
        with mock.patch.dict(os.environ,
                             {fault_dump.FAULTHANDLER_ENV: "30"}):
            self.assertEqual(fault_dump.dump_interval_seconds(), 30.0)
            self.assertTrue(fault_dump.enable_if_requested())

    def test_enabling_is_reversible_so_a_test_cannot_leak_it(self):
        with mock.patch.dict(os.environ,
                             {fault_dump.FAULTHANDLER_ENV: "1"}):
            fault_dump.enable_if_requested()
        faulthandler.cancel_dump_traceback_later()
        faulthandler.disable()
        self.assertFalse(faulthandler.is_enabled())


if __name__ == "__main__":
    unittest.main()
