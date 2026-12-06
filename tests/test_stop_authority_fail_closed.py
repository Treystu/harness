"""D1/D2 cure for the STOP authority (commissioned by gate c.7463072615).

The #704 pack pinned two defects at pin a16d1037:

* D1 - an ordinary write that flips ``enabled`` on an owner hold leaves the
  record's authority reading ``owner`` but its hold identity reading ``None``, so
  an owner-authorized resume could not name the generation it ended;
* D2 - ``start_refusal`` returned ``''`` for an unreadable control, so only the
  caller's own read stood between an unknown record and a start.

These tests are the cured contract, in the repository that owns the module. They
are deliberately the mirror of the pack's two defect pins, not a weakening of
them: the pack's cured-expectation module states the same behaviour against this
branch head.
"""
import unittest

from driver_core import control_authority as ca

OWNER_HOLD = {
    "enabled": False,
    "paused": False,
    "updated_by": "owner-github-1",
    "updated_at": "2026-12-05T13:35:37Z",
    "stop_authority": "owner",
    "stop_generation": "gen-owner-0001",
    "owner_stop_comment": "7446000000",
}

OWNER_HOLD_FLIPPED = dict(OWNER_HOLD, enabled=True, updated_by="battery-verify")


class D1OwnerHoldKeepsItsIdentity(unittest.TestCase):
    def test_an_owner_hold_reports_its_stored_generation(self):
        self.assertEqual(ca.stop_generation(OWNER_HOLD), "gen-owner-0001")

    def test_a_flipped_enabled_flag_does_not_hide_an_owner_hold(self):
        self.assertTrue(OWNER_HOLD_FLIPPED["enabled"])
        self.assertEqual(ca.stop_authority(OWNER_HOLD_FLIPPED), "owner")
        self.assertEqual(ca.stop_generation(OWNER_HOLD_FLIPPED), "gen-owner-0001")

    def test_an_enabled_operator_record_still_reports_no_hold(self):
        record = {"enabled": True, "stop_authority": "operator",
                  "stop_generation": "old-generation"}
        self.assertIsNone(ca.stop_generation(record))

    def test_a_legacy_owner_hold_still_derives_a_tuple(self):
        legacy = {"enabled": False, "updated_by": "owner-github-1",
                  "updated_at": "2026-12-05T13:35:37Z", "stop_kind": "owner"}
        generation = ca.stop_generation(legacy)
        self.assertIsInstance(generation, tuple)
        self.assertEqual(generation[0], "owner")

    def test_an_owner_authorized_resume_names_the_generation_it_ended(self):
        after = ca.record_start(OWNER_HOLD_FLIPPED, by="owner-cli",
                                owner_authorized=True)
        self.assertTrue(after["enabled"])
        self.assertEqual(after["owner_resumed_stop_generation"], "gen-owner-0001")
        self.assertEqual(after["owner_resumed_stop_comment"], "7446000000")


class D2UnreadableControlFailsClosed(unittest.TestCase):
    def test_none_is_refused_here(self):
        self.assertTrue(ca.start_refusal(None))

    def test_a_non_dict_is_refused_here(self):
        self.assertTrue(ca.start_refusal(["not", "a", "record"]))
        self.assertTrue(ca.start_refusal("control.json"))

    def test_an_empty_record_is_readable_and_proceeds(self):
        # A readable record with no stop is not an unreadable one.
        self.assertEqual(ca.start_refusal({}), "")

    def test_an_owner_authorization_still_clears_an_unreadable_record(self):
        # The owner path is explicit authorization, not a read of the record.
        self.assertEqual(ca.start_refusal(None, owner_authorized=True), "")

    def test_an_owner_hold_still_refuses_by_name(self):
        refusal = ca.start_refusal(OWNER_HOLD)
        self.assertIn("owner STOP", refusal)
        self.assertIn("--owner", refusal)


if __name__ == "__main__":
    unittest.main()
