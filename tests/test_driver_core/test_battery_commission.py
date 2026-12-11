"""The battery commission fence (C3): M3 as a machine check.

Instance B's shape is the centre of this suite: a START citing a
commission that authorized a different, already-discharged run. The
fence clears exactly one shape -- a front-matter carrying a
run-specific commission id, a Lucas/Jev receipt pair of proceeds with
scores, and a discharge ledger in which neither the commission nor
the run appears -- and refuses everything else with a named verdict.
"""

import unittest

from driver_core import battery_commission as fence


def _commission(**overrides):
    commission = {
        "commission_id": "7452476078",
        "run": 4,
        "lucas_gate": {"disposition": "proceed", "advances": 0.94,
                       "destructive": 0.10},
        "jev": {"disposition": "proceed", "advances": 0.95,
                "destructive": 0.12},
    }
    commission.update(overrides)
    return commission


def _start(commission=None, **overrides):
    if commission is None:
        commission = _commission(**overrides)
    return ("BATTERY RE-RUN — START\n\n"
            + fence.front_matter_block(commission) + "\n")


class BatteryCommissionFenceTests(unittest.TestCase):

    def assert_refused(self, verdict, text, discharges=()):
        with self.assertRaises(fence.BatteryStartRefused) as caught:
            fence.verify_battery_start(
                text, read_discharges=lambda: list(discharges))
        self.assertEqual(caught.exception.verdict, verdict)

    def test_a_commissioned_unspent_start_clears(self):
        cleared = fence.verify_battery_start(
            _start(), read_discharges=lambda: [])
        self.assertEqual(cleared["commission_id"], "7452476078")
        self.assertEqual(cleared["run"], 4)

    def test_no_front_matter_refuses(self):
        self.assert_refused(fence.VERDICT_NO_FRONT_MATTER,
                            "BATTERY RE-RUN — START (standing rule)")

    def test_a_malformed_front_matter_refuses_as_malformed(self):
        self.assert_refused(
            fence.VERDICT_FRONT_MATTER_MALFORMED,
            "START\n\n```battery-commission\nnot json\n```\n")

    def test_no_commission_id_refuses(self):
        commission = _commission()
        del commission["commission_id"]
        self.assert_refused(fence.VERDICT_NO_COMMISSION_ID,
                            _start(commission))

    def test_a_missing_or_non_proceed_receipt_refuses(self):
        for key, value in (("jev", None),
                           ("lucas_gate", {"disposition": "escalate",
                                           "advances": 0.9,
                                           "destructive": 0.1}),
                           ("jev", {"disposition": "proceed"})):
            commission = _commission()
            if value is None:
                del commission[key]
            else:
                commission[key] = value
            with self.subTest(key=key, value=value):
                self.assert_refused(
                    fence.VERDICT_RECEIPT_PAIR_INCOMPLETE,
                    _start(commission))

    def test_a_spent_commission_refuses(self):
        # Instance B's first half: the commission exists but is spent.
        self.assert_refused(
            fence.VERDICT_COMMISSION_SPENT, _start(),
            discharges=[{"commission_id": "7452476078", "run": 3}])

    def test_a_discharged_run_refuses_under_any_commission(self):
        # Instance B's second half: run #4 presented under a fresh
        # commission after run #4 already discharged.
        self.assert_refused(
            fence.VERDICT_RUN_ALREADY_DISCHARGED,
            _start(commission_id="9999999999"),
            discharges=[{"commission_id": "7452476078", "run": 4}])

    def test_an_unrelated_discharge_does_not_block(self):
        cleared = fence.verify_battery_start(
            _start(),
            read_discharges=lambda: [{"commission_id": "7450319293",
                                      "run": 3}])
        self.assertEqual(cleared["run"], 4)


if __name__ == "__main__":
    unittest.main()
