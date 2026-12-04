"""A composer that changed after verification is re-anchored, not abandoned.

Measured 2026-12-03 on the pinned driver, from the duty's own hold record
``~/.harness/driver-watch/state/hold/dyn-7305558847-918dad1a.json``:

    state: held   attempts: 7   cap: 5   dispatch: 7305558847
    reason: parked: deliver: BLOCKED: composer changed between verification and send
    held_at: 2026-12-03T20:37:19Z

The guard was right: a send must never be typed into a composer it has not
verified. What was wrong was ending the duty there - a staged draft that
re-rendered between the read and the send spent the duty's whole cap (7 claims
against a cap of 5) without ever being sent.

``Dispatch.reanchor_composer`` is the cure: bounded, it reads the composer
again, re-verifies the staged draft on that fresh frame, and hands the send a
frame it has verified. These tests pin both halves of the contract: a composer
that changed is re-anchored and the send proceeds, and a lane that keeps
changing still ends in the exact original refusal instead of being typed into.
"""
import unittest

from scripts import windows_freebuff_dispatch as dispatch


class _Audit:
    def __init__(self):
        self.rows = []

    def append(self, kind, **fields):
        self.rows.append((kind, fields))


def _dispatch():
    driver = dispatch.Dispatch.__new__(dispatch.Dispatch)
    driver.thread = "2ae32937"
    driver.standing = True
    driver.text = "LAUNCH-SCMA-2026-12-03-A"
    driver.audit = _Audit()
    return driver


class ReanchorComposerTest(unittest.TestCase):
    def test_a_changed_composer_is_reanchored_and_the_send_continues(self):
        driver = _dispatch()
        frames = ["fresh-1", "fresh-2", "fresh-3"]
        verified = []

        def frame(step):
            self.assertTrue(step.startswith("pre-send-reanchor-draft-"),
                            f"the re-anchor reads a fresh frame, got {step!r}")
            return frames.pop(0)

        def verify_draft(frame):
            # The lane was still re-rendering on the first read; the second read
            # is the draft as it was staged.
            if frame != "fresh-2":
                raise RuntimeError("the composer changed while it was read")
            verified.append(frame)
            return frame

        driver.frame = frame
        driver.verify_draft = verify_draft

        result = driver.reanchor_composer()

        self.assertEqual(result, "fresh-2")
        self.assertEqual(verified, ["fresh-2"])
        escalations = [row for row in driver.audit.rows if row[0] == "escalation"]
        self.assertEqual(len(escalations), 1)
        self.assertEqual(escalations[0][1]["step_id"], "pre-send-reanchor-draft-2")

    def test_a_lane_that_keeps_changing_keeps_the_original_refusal(self):
        driver = _dispatch()

        driver.frame = lambda step: "fresh"
        driver.verify_draft = lambda frame: (_ for _ in ()).throw(
            RuntimeError("the composer changed while it was read"))

        with self.assertRaises(RuntimeError) as caught:
            driver.reanchor_composer()

        self.assertEqual(str(caught.exception),
                         "composer changed between verification and send")
        self.assertEqual(driver.audit.rows, [],
                         "a refused send records no delivery escalation")

    def test_the_bound_is_respected(self):
        driver = _dispatch()
        reads = []

        def frame(step):
            reads.append(step)
            return "fresh"

        driver.frame = frame
        driver.verify_draft = lambda frame: (_ for _ in ()).throw(RuntimeError("still changing"))

        with self.assertRaises(RuntimeError):
            driver.reanchor_composer(attempts=2, settle=0)

        self.assertEqual(len(reads), 2, "the re-anchor is bounded, never an endless loop")

    def test_an_unchanged_composer_takes_the_original_path(self):
        try:
            from PIL import Image
        except ImportError:  # pragma: no cover - PIL ships with the driver
            self.skipTest("deps: PIL is not installed")

        same = Image.new("RGB", (12, 12), (30, 30, 30))
        changed = Image.new("RGB", (12, 12), (30, 30, 30))
        changed.putpixel((4, 4), (250, 250, 250))

        self.assertTrue(dispatch.composer_unchanged(same, Image.new("RGB", (12, 12), (30, 30, 30))),
                        "an unchanged composer must deliver exactly as before")
        self.assertFalse(dispatch.composer_unchanged(same, changed))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
