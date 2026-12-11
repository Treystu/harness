"""Item-12: a delivery is proven by the act's own receipt, not a control-row read.

Reset #0's cause was a delivery whose verdict came from reading the composer
again: on 2026-11-30 and 2026-12-02 the send phase parked five times with
`ui-unreadable`/`control-row-unattributed` and `verify-staged-text` at 0.34-0.42
against 0.90 - and one of those parked rows had been *delivered* (a claim, a send
and a `Delivered` turn), refused only because a promo card sat across the band.
The cure is below: in the send phase the act's receipt decides, an unreadable band
is recorded and never terminal, and a phase that wrote no receipt is refused by
name rather than counted on its surface.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import windows_freebuff_runner as runner
from scripts.windows_freebuff_dispatch import (
    Dispatch,
    UIUnreadable,
    delivery_proof,
    send_receipt,
)

PIN = "576e0297e668668ea879b7d730333e4cec45bdda"
STALE = "728fe5d5" + "0" * 32
THREAD = "315608d2"
PROMPT = "a" * 64


class DeliveryReceiptTests(unittest.TestCase):
    def write_receipt(self, evidence, **over):
        record = send_receipt(thread=THREAD, pin=PIN, prompt_sha256=PROMPT,
                              channel="arrow")
        record.update(over)
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / f"send-receipt-{THREAD}.json").write_text(
            json.dumps(record), encoding="utf-8")
        return record

    def test_a_delivery_with_a_receipt_verifies_clean_without_a_control_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            self.write_receipt(evidence)
            ok, source, why = delivery_proof(evidence, pin=PIN, thread=THREAD,
                                              prompt_sha256=PROMPT)
            self.assertTrue(ok, why)
            self.assertEqual(source, "send-receipt")
            self.assertEqual(why, "")

    def test_a_delivery_with_no_receipt_never_verifies_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, source, why = delivery_proof(Path(tmp), pin=PIN, thread=THREAD,
                                              prompt_sha256=PROMPT)
            self.assertFalse(ok)
            self.assertEqual(source, "")
            self.assertIn("delivery-receipt-missing", why)

    def test_a_receipt_stamped_for_another_pin_does_not_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            self.write_receipt(evidence, pin=STALE)
            ok, _, why = delivery_proof(evidence, pin=PIN, thread=THREAD,
                                         prompt_sha256=PROMPT)
            self.assertFalse(ok)
            self.assertIn("send-receipt-pin-mismatch", why)

    def test_a_receipt_for_another_thread_or_prompt_does_not_verify(self):
        cases = [({"thread": "918dad1a"}, "send-receipt-thread-mismatch"),
                 ({"prompt_sha256": "b" * 64}, "send-receipt-prompt-mismatch")]
        for over, expected in cases:
            with tempfile.TemporaryDirectory() as tmp:
                evidence = Path(tmp)
                self.write_receipt(evidence, **over)
                ok, _, why = delivery_proof(evidence, pin=PIN, thread=THREAD,
                                             prompt_sha256=PROMPT)
                self.assertFalse(ok, over)
                self.assertIn(expected, why)

    def test_a_delivery_without_a_live_pin_is_recorded_unstamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            self.write_receipt(evidence, pin="")
            ok, source, why = delivery_proof(evidence, pin="", thread=THREAD,
                                              prompt_sha256=PROMPT)
            self.assertTrue(ok, why)
            self.assertEqual(source, "send-receipt-unstamped")

    def test_an_unreadable_band_is_advisory_in_the_send_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self.send_phase(Path(tmp))
            frame = Mock()
            self.assertIs(dispatch.verify_draft(frame), frame)
            steps = [call.kwargs.get("step_id")
                     for call in dispatch.audit.append.call_args_list]
            self.assertIn("verify-staged-text-unreadable", steps)
            self.assertFalse(dispatch.sent_any)
            written = self.write_receipt(Path(tmp))
            ok, source, _ = delivery_proof(Path(tmp), pin=written["pin"],
                                            thread=THREAD, prompt_sha256=PROMPT)
            self.assertTrue(ok)
            self.assertEqual(source, "send-receipt")

    def test_an_unreadable_band_still_refuses_before_the_send_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatch = self.send_phase(Path(tmp))
            dispatch.phase = "prepare"
            with self.assertRaises(RuntimeError):
                dispatch.verify_draft(Mock())

    def send_phase(self, evidence):
        dispatch = object.__new__(Dispatch)
        dispatch.output = evidence
        dispatch.audit = Mock()
        dispatch.thread = THREAD
        dispatch.text = "the approved prompt"
        dispatch.phase = "send"
        dispatch.sent_any = False
        dispatch.frame = Mock(return_value=Mock())
        dispatch.verify_lane = Mock()
        dispatch.saw_text = Mock(return_value=False)
        dispatch.reloaded = Mock(return_value=False)
        dispatch.yes = Mock(side_effect=UIUnreadable(
            "verify-staged-text", "an ad card covers the composer band"))
        return dispatch

    def test_the_runner_refuses_a_send_phase_that_wrote_no_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "send"
            evidence.mkdir(parents=True)
            with patch.object(runner, "live_pin", return_value=PIN):
                with self.assertRaises(RuntimeError) as caught:
                    runner.require_delivery_receipt(evidence, THREAD, Mock(), PROMPT)
            self.assertIn("delivery-receipt-missing", str(caught.exception))

    def test_the_runner_accepts_a_send_phase_whose_receipt_stamps_the_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "send"
            self.write_receipt(evidence)
            audit = Mock()
            with patch.object(runner, "live_pin", return_value=PIN):
                self.assertTrue(runner.require_delivery_receipt(
                    evidence, THREAD, audit, PROMPT))
            steps = [call.kwargs.get("step_id")
                     for call in audit.append.call_args_list]
            self.assertIn("delivery-receipt", steps)


if __name__ == "__main__":
    unittest.main()
