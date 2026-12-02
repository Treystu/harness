"""Item 13: a claim receipt proves the pin it was taken on, or is refused.

Measured 2026-12-02 (#844 c.7342908223, ``dyn-7270029324-f90f01e9``): the claim
receipt was ``{"dispatch", "thread", "sha256", "at"}``. The claim executed on
the live pin and could not prove it, so the CLEAN predicate failed on its face.

These tests pin both halves of the cure:

* positive - a receipt written against a pinned home stamps that home's verified
  pin, and the same stamp passes the runner's own gate;
* negative - an unstamped, unverified or stale-pin claim is refused *by name*,
  before anything is submitted, so no park, hold or fabricated-idle surface read
  can launder it into an accept.
"""
import json
import tempfile
import unittest
from pathlib import Path

from scripts import claim_receipt, driver_runtime_home


def pinned_home(folder, sha="a" * 40):
    """A minimal home that carries a real, verifiable pin."""
    home = Path(folder) / "runtime" / sha[:12]
    (home / "scripts").mkdir(parents=True)
    (home / "scripts" / "windows_freebuff_watch.py").write_text("# pinned bytes\n",
                                                              encoding="utf-8")
    driver_runtime_home.write_pin(home, sha, source="test")
    return home, sha


class ClaimReceiptStampsThePin(unittest.TestCase):
    def test_a_claim_receipt_stamps_the_verified_live_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            home, sha = pinned_home(folder)
            record = claim_receipt.receipt(4242, "315608d2", "d" * 64,
                                           home=home, slug="lane-1")
            self.assertEqual(record["dispatch"], 4242)
            self.assertEqual(record["thread"], "315608d2")
            self.assertEqual(record["lane"], "lane-1")
            self.assertIn("at", record)
            pin = record["pin"]
            self.assertTrue(pin["verified"])
            self.assertEqual(pin["head_sha"], sha)
            self.assertEqual(pin["runtime_home"], str(home))
            self.assertEqual(json.loads(json.dumps(record))["pin"]["head_sha"], sha)

    def test_a_stamped_receipt_verifies_against_the_same_live_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            home, sha = pinned_home(folder)
            record = claim_receipt.receipt(1, "f90f01e9", "e" * 64, home=home)
            ok, reason, detail = claim_receipt.verify(record, claim_receipt.pin_of(home))
            self.assertTrue(ok, f"{reason}: {detail}")
            self.assertEqual((reason, detail), ("", ""))
            self.assertEqual(record["pin"]["head_sha"], sha)


class AnUnprovableClaimIsRefusedByName(unittest.TestCase):
    def test_a_receipt_with_no_pin_is_unstamped(self):
        live = {"head_sha": "a" * 40, "verified": True}
        for record in ({}, {"dispatch": 1, "thread": "t", "sha256": "d"}, None, []):
            ok, reason, detail = claim_receipt.verify(record, live)
            self.assertFalse(ok)
            self.assertEqual(reason, claim_receipt.UNSTAMPED)
            self.assertTrue(detail)

    def test_an_unverified_stamp_is_never_trusted(self):
        live = {"head_sha": "a" * 40, "verified": True}
        record = {"pin": {"head_sha": "a" * 40, "verified": False,
                          "reason": "claim-receipt-pin-unknown: changed: scripts/x.py"}}
        ok, reason, _ = claim_receipt.verify(record, live)
        self.assertFalse(ok)
        self.assertEqual(reason, claim_receipt.PIN_UNKNOWN)

    def test_a_receipt_stamped_on_another_pin_is_a_mismatch(self):
        live = {"head_sha": "b" * 40, "verified": True}
        record = {"pin": {"head_sha": "a" * 40, "verified": True}}
        ok, reason, detail = claim_receipt.verify(record, live)
        self.assertFalse(ok)
        self.assertEqual(reason, claim_receipt.PIN_MISMATCH)
        self.assertIn("aaaaaaaaaaaa", detail)
        self.assertIn("bbbbbbbbbbbb", detail)

    def test_an_unreadable_live_pin_refuses_rather_than_passing(self):
        record = {"pin": {"head_sha": "a" * 40, "verified": True}}
        for live in ({}, {"head_sha": "", "verified": True}, {"head_sha": "a" * 40}):
            ok, reason, _ = claim_receipt.verify(record, live)
            self.assertFalse(ok)
            self.assertEqual(reason, claim_receipt.PIN_UNKNOWN)

    def test_the_short_and_full_sha_forms_are_the_same_pin(self):
        record = {"pin": {"head_sha": "A" * 12, "verified": True}}
        ok, _, _ = claim_receipt.verify(record, {"head_sha": "a" * 40, "verified": True})
        self.assertTrue(ok)


class TheRunnerRefusesBeforeAnyDesktopAction(unittest.TestCase):
    def test_a_mission_without_a_pin_is_refused_unstamped(self):
        ok, reason, _ = claim_receipt.gate({}, home=Path(tempfile.gettempdir()))
        self.assertFalse(ok)
        self.assertEqual(reason, claim_receipt.UNSTAMPED)

    def test_a_mission_pinned_elsewhere_is_refused_on_its_own_home(self):
        with tempfile.TemporaryDirectory() as folder:
            home, sha = pinned_home(folder, sha="c" * 40)
            other = {"head_sha": "d" * 40, "verified": True, "runtime_home": "elsewhere"}
            ok, reason, detail = claim_receipt.gate(other, home=home)
            self.assertFalse(ok)
            self.assertEqual(reason, claim_receipt.PIN_MISMATCH)
            self.assertIn(sha[:12], detail)

    def test_a_mission_pinned_to_this_home_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            home, sha = pinned_home(folder)
            ok, reason, detail = claim_receipt.gate(
                {"head_sha": sha, "verified": True}, home=home)
            self.assertTrue(ok, f"{reason}: {detail}")

    def test_an_unreadable_home_never_implicitly_trusts(self):
        with tempfile.TemporaryDirectory() as folder:
            ok, reason, _ = claim_receipt.gate({"head_sha": "a" * 40, "verified": True},
                                              home=Path(folder) / "absent")
            self.assertFalse(ok)
            self.assertEqual(reason, claim_receipt.PIN_UNKNOWN)

    def test_the_runner_verifies_the_mission_pin_before_it_touches_a_window(self):
        """The gate is called before the window is built - source-level witness.

        A behavioural test of the whole runner would need a desktop; what has to
        hold is that the refusal precedes every desktop call, so this reads the
        order in the source itself.
        """
        source = (Path(claim_receipt.__file__).parent / "windows_freebuff_runner.py").read_text(
            encoding="utf-8")
        gate_at = source.index("claim_receipt.gate(mission.get(\"pin\"))")
        window_at = source.index("freebuff = FreeBuffWindow()")
        self.assertLess(gate_at, window_at)
        self.assertIn("no desktop action taken", source)


if __name__ == "__main__":
    unittest.main()
