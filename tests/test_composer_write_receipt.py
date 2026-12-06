"""Interrupted writes are recoverable only with observed, bound ownership proof."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from scripts.composer_write_receipt import ComposerWriteReceipt, digest
from scripts.windows_freebuff_dispatch import Dispatch


class ComposerWriteReceiptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.text = "continue in full with this approved duty payload"
        self.binding = {"task": "dyn-duty-lane", "lane": "315608d2",
                        "payload": digest(self.text), "epoch": "boot:renderer:birth",
                        "renderer": "101", "editor": "root:page:composer",
                        "pin": "a" * 40}
        self.proof = ComposerWriteReceipt(Path(self.directory.name), self.binding)

    def test_crash_after_intent_is_not_proof_even_if_text_matches(self):
        self.proof.record("intent")
        self.assertFalse(self.proof.owns(self.text, self.text))

    def test_observed_partial_is_recoverable_by_same_duty_after_restart(self):
        partial = self.text[:13]
        self.proof.record("intent")
        self.proof.observe(self.text, 13, partial)
        restarted = ComposerWriteReceipt(Path(self.directory.name), self.binding)
        self.assertTrue(restarted.owns(self.text, partial))
        self.assertFalse(restarted.owns(self.text, self.text))

    def test_complete_canonical_owned_text_is_recoverable(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        self.assertTrue(self.proof.owns(self.text, self.text))

    def test_manual_identical_text_without_receipt_is_preserved(self):
        self.assertFalse(self.proof.owns(self.text, self.text))

    def test_unproven_lane_refuses_composer_write_session(self):
        dispatch = object.__new__(Dispatch)
        dispatch._selection_proves_lane = Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError,
                                    "composer-write-session-not-proved"):
            dispatch.verify_composer_session()
        dispatch._selection_proves_lane.assert_called_once_with()

    def test_same_prefix_nonce_or_shared_prose_is_not_ownership(self):
        for manual in ("DELIVERY-PROOF deadbeef-12345678", self.text[:35], self.text):
            with self.subTest(manual=manual):
                dispatch = object.__new__(Dispatch)
                dispatch.text = self.text
                dispatch.composer_write_proof = Mock(return_value=(self.proof, manual))
                self.assertFalse(dispatch.own_draft_visible())

    def test_other_lane_task_payload_epoch_or_pin_cannot_adopt(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        for key in self.binding:
            with self.subTest(key=key):
                changed = dict(self.binding, **{key: "b" * 40 if key == "pin" else "different"})
                other = ComposerWriteReceipt(Path(self.directory.name), changed)
                self.assertFalse(other.owns(self.text, self.text))

    def test_failed_or_partial_observation_stays_uncertain(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text[:15])
        self.assertFalse(self.proof.owns(self.text, self.text[:15]))

    def test_submit_attempt_invalidates_cleanup_even_if_text_remains(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        self.proof.record("submit-attempted")
        self.assertFalse(self.proof.owns(self.text, self.text))
        other = ComposerWriteReceipt(Path(self.directory.name), dict(self.binding, epoch="new"))
        with self.assertRaisesRegex(RuntimeError, "submit-already-attempted"):
            other.start()

    def test_multiline_value_is_byte_exact_and_requires_intent(self):
        text = "line one\n\nline two\t🙂"
        proof = ComposerWriteReceipt(Path(self.directory.name), dict(self.binding, payload=digest(text)))
        with self.assertRaisesRegex(RuntimeError, "intent-unavailable"):
            proof.observe(text, len(text), text)
        proof.start()
        proof.observe(text, len(text), text)
        self.assertTrue(proof.owns(text, text))
        self.assertFalse(proof.owns(text, " ".join(text.split())))

    def dispatch(self):
        dispatch = object.__new__(Dispatch)
        dispatch.text = self.text
        dispatch.audit = Mock()
        dispatch.verify_composer_session = Mock()
        dispatch.composer_renderer = 101
        return dispatch

    def test_typing_failure_records_only_the_observed_posted_prefix(self):
        dispatch = self.dispatch()
        partial = self.text[:9]
        dispatch.composer_write_proof = Mock(side_effect=[(self.proof, ""), (self.proof, partial)])
        def fail(*_):
            dispatch._composer_posted = 9
            raise RuntimeError("renderer interrupted")
        dispatch._type_text_impl = fail
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            dispatch.type_text(None, {"text": self.text})
        self.assertTrue(self.proof.owns(self.text, partial))

    def test_input_change_before_typing_performs_no_input(self):
        dispatch = self.dispatch()
        dispatch.composer_write_proof = Mock(return_value=(self.proof, "manual request"))
        dispatch._type_text_impl = Mock()
        with self.assertRaisesRegex(RuntimeError, "changed before typing"):
            dispatch.type_text(None, {"text": self.text})
        dispatch._type_text_impl.assert_not_called()

    def test_renderer_epoch_change_after_typing_never_confirms_ownership(self):
        dispatch = self.dispatch()
        self.proof.record("intent")
        other = ComposerWriteReceipt(Path(self.directory.name), dict(self.binding, epoch="new"))
        dispatch.composer_write_proof = Mock(return_value=(other, self.text))
        dispatch._observe_composer_write(len(self.text), self.binding)
        self.assertFalse(self.proof.owns(self.text, self.text))
        self.assertFalse(other.owns(self.text, self.text))

    def test_changed_final_read_prevents_submit(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        dispatch = self.dispatch()
        dispatch.composer_write_proof = Mock(return_value=(self.proof, self.text + " manual edit"))
        with self.assertRaisesRegex(RuntimeError, "write-not-proved"):
            dispatch._consume_composer_write()
        self.assertTrue(self.proof.owns(self.text, self.text))

    def test_changed_final_clear_read_performs_no_delete(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        dispatch = self.dispatch()
        dispatch.label = "Lane 1"
        dispatch._owned_clear_guard = self.binding
        dispatch.composer_write_proof = Mock(return_value=(self.proof, "manual replacement"))
        dispatch.user = Mock()
        with self.assertRaisesRegex(RuntimeError, "changed-at-clear"):
            dispatch.clear_composer(None, {"control": "Lane 1 composer"})
        dispatch.user.PostMessageW.assert_not_called()

    def test_submit_requires_complete_observed_write_and_consumes_before_input(self):
        self.proof.start()
        self.proof.observe(self.text, len(self.text), self.text)
        dispatch = self.dispatch()
        dispatch.composer_write_proof = Mock(return_value=(self.proof, self.text))
        dispatch._consume_composer_write()
        self.assertFalse(self.proof.owns(self.text, self.text))

    def test_clear_partial_is_single_try_and_does_not_reacquire(self):
        partial = self.text[:13]
        self.proof.start()
        self.proof.observe(self.text, len(partial), partial)
        dispatch = self.dispatch()
        dispatch.label = "Lane 1"
        dispatch._owned_clear_guard = self.binding
        dispatch.composer_write_proof = Mock(side_effect=[(self.proof, partial), (self.proof, partial)])
        dispatch.renderer_alive = Mock(return_value=True)
        dispatch.control_running = Mock(return_value=False)
        dispatch.frame = Mock()
        dispatch._dismiss_with_keys = Mock()
        dispatch.reacquire_renderer = Mock()
        with self.assertRaisesRegex(RuntimeError, "clear-unconfirmed"):
            dispatch.clear_composer(None, {"control": "Lane 1 composer"})
        dispatch._dismiss_with_keys.assert_called_once_with(101)
        dispatch.reacquire_renderer.assert_not_called()
        self.assertFalse(self.proof.owns(self.text, partial))

    def test_live_route_disagreement_cannot_fall_back_to_a_title(self):
        dispatch = self.dispatch()
        dispatch.thread = "315608d2"
        dispatch.routes = Mock(return_value=["different-session"])
        dispatch.open_tab_matches = Mock(return_value=True)
        self.assertIsNone(dispatch._selection_proves_lane())
        dispatch.open_tab_matches.assert_not_called()

    def test_native_write_readback_and_arrow_submit_consume_same_receipt(self):
        dispatch = self.dispatch()
        dispatch.thread = self.binding["lane"]
        dispatch.standing = False
        dispatch.send_deadline = time.monotonic() + 60
        dispatch.renderer_alive = Mock(return_value=True)
        editor = []

        def native_post(handle, message, unit, lparam):
            self.assertEqual((handle, message, lparam), (101, 0x0102, 1))
            editor.append(chr(unit))
            return True

        dispatch.post_renderer_input = native_post
        dispatch.composer_write_proof = Mock(side_effect=lambda **_: (self.proof, "".join(editor)))

        def click(*_):
            self.assertEqual("".join(editor), self.text)
            self.assertEqual(self.proof.current()["write_state"], "submit-attempted")
            editor.clear()

        dispatch.click = Mock(side_effect=click)
        with patch("scripts.windows_freebuff_dispatch.time.sleep"):
            dispatch.type_text(None, {"text": self.text})
        dispatch.send(None, {"thread": dispatch.thread, "text": self.text})
        dispatch.click.assert_called_once()
        self.assertEqual(editor, [])

    def test_native_value_unavailable_never_means_empty(self):
        dispatch = self.dispatch()
        dispatch.composer_write_proof = Mock(side_effect=RuntimeError("native value unavailable"))
        dispatch._type_text_impl = Mock()
        with self.assertRaisesRegex(RuntimeError, "native value unavailable"):
            dispatch.type_text(None, {"text": self.text})
        dispatch._type_text_impl.assert_not_called()
