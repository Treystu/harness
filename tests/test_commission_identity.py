"""The Commission's identity is 680847c3, not SCMessenger's 2ae32937.

Provider-side console settle (2026-12-02, #295 c.7357126120) resolved
680847c3-a620-41a4-8b91-da15bada8171 to "Driver Manager Unification
Commission" under DriverUnificationVerification, and 2ae32937 to
SCMessenger's session. Before this table entry the Commission had no pin,
no project and no registry stem at all, so a duty naming its prompt could
only resolve through filed evidence.
"""
import unittest

from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_watch as watch


class CommissionIdentityTests(unittest.TestCase):
    def test_the_commission_has_its_console_uuid_and_project(self):
        self.assertEqual(dispatch.COMMISSION_THREAD, "680847c3")
        self.assertEqual(dispatch.PINNED_UUIDS[dispatch.COMMISSION_THREAD],
                         "680847c3-a620-41a4-8b91-da15bada8171")
        self.assertEqual(dispatch.PROJECT_OF[dispatch.COMMISSION_THREAD],
                         "DriverUnificationVerification")
        self.assertEqual(dispatch.SESSIONS[dispatch.COMMISSION_THREAD][0],
                         "Driver Manager Unification Commission")

    def test_the_commission_and_scmessenger_are_not_the_same_session(self):
        self.assertNotEqual(dispatch.COMMISSION_THREAD, dispatch.SCM_THREAD)
        self.assertNotEqual(dispatch.PINNED_UUIDS[dispatch.COMMISSION_THREAD],
                            dispatch.PINNED_UUIDS[dispatch.SCM_THREAD])

    def test_the_commission_prompt_resolves_to_the_commission(self):
        self.assertEqual(watch.REGISTRY_STEMS["driver-manager-unification"],
                         dispatch.COMMISSION_THREAD)
        self.assertNotEqual(watch.REGISTRY_STEMS["driver-manager-unification"],
                            dispatch.SCM_THREAD)


if __name__ == "__main__":
    unittest.main()
