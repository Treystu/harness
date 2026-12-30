"""Load the suite's hermetic isolation before any test module is imported.

The standard command runs ``unittest discover -s tests``. Discovery imports
files in sorted name order with ``tests`` as the top-level directory, so the
package initializer ``tests/__init__.py`` is not imported for the standard
run. This first module imports the package explicitly so the ledger, home,
config, key, driver, network, and per-test reset guards are active before any
later module imports ``harness.config``.
"""

import os
import unittest

import tests  # noqa: F401  (runs the suite isolation bootstrap)
from tests import CONFIG_ISOLATION_DIR, TEST_USER_HOME


class SuiteIsolationBootstrapTests(unittest.TestCase):
    def test_standard_discovery_pinned_the_hermetic_environment(self):
        self.assertEqual(os.environ.get("HARNESS_CONFIG_DIR"),
                         CONFIG_ISOLATION_DIR)
        self.assertEqual(os.environ.get("HOME"), TEST_USER_HOME)
        self.assertEqual(os.environ.get("USERPROFILE"), TEST_USER_HOME)
