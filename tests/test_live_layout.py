"""Layout independence: the live window, the calibrated layout, and the registry.

The driver's surface rectangles were measured on a 1800x1131 window. On
2026-12-01 the live window was 1920x1140, and every read of the composer's
control returned ``warm=0`` because the reader refused any frame it had not been
calibrated on; two claimed duties were refused by name on the same frame:

* live    ``dyn-7304663989-918dad1a`` / ``after-freebuff.png`` (1920x1140)
* legacy  ``dyn-7251861405-315608d2-2026-11-29T110800Z`` / ``after-freebuff.png``

These tests read those two frames when they are on this host (``HARNESS_LIVE_FRAME``
and ``HARNESS_LEGACY_FRAME`` override the paths) and pin the same geometry on
synthetic twins so CI proves it without the captures.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_watch as watch

LIVE_FRAME = Path(os.environ.get("HARNESS_LIVE_FRAME") or (
    Path.home() / "AppData/Local/harness-freebuff-runner"
    / "dyn-7304663989-918dad1a/after-freebuff.png"))
LEGACY_FRAME = Path(os.environ.get("HARNESS_LEGACY_FRAME") or (
    Path.home() / "AppData/Local/harness-freebuff-runner" / "attempts"
    / "dyn-7251861405-315608d2-2026-11-29T110800Z/after-freebuff.png"))

PAGE = (246, 232, 228)     # the page behind the card: not "card light"
CARD = (252, 250, 248)     # the composer card
WARM = (226, 98, 40)       # the running turn's disc


def synthetic_layout(size, card_right, *, running):
    """A frame shaped like the measured layout: page, card, optional warm disc."""
    width, height = size
    image = Image.new("RGB", size, PAGE)
    draw = ImageDraw.Draw(image)
    draw.rectangle([600, int(height * 0.78), card_right, int(height * 0.965)],
                   fill=CARD)
    if running:
        # Inside the control region (the card's last 180 px on the 0.905-0.955
        # height band) and below the 0.905 row the edge detector samples.
        draw.rectangle([card_right - 120, round(height * 0.915),
                        card_right - 86, round(height * 0.945)], fill=WARM)
    return image


class CapturedFrameTests(unittest.TestCase):
    """The driver's own frames, at both layouts, read by the shipped functions."""

    def _frame(self, path):
        if not path.is_file():
            self.skipTest(f"captured frame is not on this host: {path}")
        return Image.open(path)

    def test_the_live_window_reads_its_own_card_edge(self):
        frame = self._frame(LIVE_FRAME)
        self.assertEqual(frame.size, (1920, 1140))
        self.assertEqual(dispatch.composer_card_right(frame), 1595)
        self.assertEqual(dispatch.composer_card_edge(frame), 1595)
        region = dispatch.control_region(frame)
        self.assertEqual(region, (1415, 1032, 1587, 1089))
        self.assertLessEqual(region[2], 1595)

    def test_the_live_window_reads_idle_instead_of_zero_on_an_unknown_size(self):
        frame = self._frame(LIVE_FRAME)
        # The empty composer paints no disc and no arrow: idle, not mid-turn,
        # and never a refusal because the size is not the calibrated one.
        self.assertEqual(dispatch.control_warm(frame), 0)
        self.assertEqual(dispatch.control_state(frame)[0], "arrow")
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))

    def test_the_live_send_target_stays_inside_the_card(self):
        frame = self._frame(LIVE_FRAME)
        column = dispatch.message_column_right(frame)
        self.assertEqual(column, 1595)
        top = dispatch.control_region(frame)[1]
        left, _, right, _ = dispatch.send_control_region(column, (0, top))
        self.assertLessEqual(right, column)
        self.assertGreaterEqual(left, column - 200)
        self.assertLessEqual(dispatch.clip_to_card((640, 950, 1920, 1035),
                                                   dispatch.composer_card_edge(frame))[2],
                             column)

    def test_the_legacy_window_reads_its_own_send_arrow(self):
        frame = self._frame(LEGACY_FRAME)
        self.assertEqual(frame.size, (1800, 1131))
        # A run that reaches the frame edge is not a card edge: the calibrated
        # rectangle is the region read on this layout, and it is unchanged.
        self.assertIsNone(dispatch.composer_card_right(frame))
        self.assertEqual(dispatch.control_region(frame), dispatch.SURFACE_CONTROL_REGION)
        self.assertGreaterEqual(dispatch.control_warm(frame), 1000)
        # This capture is an idle composer's send arrow, not a running turn: the
        # disc carries the black up-arrow, and the inset read returns it at
        # (1172,1064)-(1187,1079) - the same glyph measured on the 2026-12-03
        # canary frames. Before the control could be read without a measured
        # card edge (``composer_control_candidate``) and before the disc's own
        # shadow stopped widening the glyph box, the warm count alone called
        # this "running", which is the read that parked duties with "the
        # requested session is already running; no restart input".
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))
        self.assertEqual(dispatch.control_state(frame), ("arrow", 1231))

    def test_the_live_send_target_without_a_chip_stays_inside_the_card(self):
        frame = self._frame(LIVE_FRAME)
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.locate_chip = Mock(return_value=None)
        left, _, right, _ = instance.send_region(frame)
        self.assertLessEqual(right, dispatch.composer_card_edge(frame))
        self.assertGreaterEqual(left, dispatch.composer_card_edge(frame) - 200)

    def test_the_legacy_send_target_uses_the_measured_column(self):
        frame = self._frame(LEGACY_FRAME)
        column = dispatch.message_column_right(frame)
        self.assertLessEqual(column, 1800)
        top = dispatch.control_region(frame)[1]
        left, _, right, _ = dispatch.send_control_region(column, (0, top))
        self.assertLessEqual(right, column)
        self.assertGreaterEqual(left, column - 200)


class NoSizeGateTests(unittest.TestCase):
    """Synthetic twins: the same geometry on both sizes, and a third size."""

    def _assert_running(self, size, card_right):
        frame = synthetic_layout(size, card_right, running=True)
        self.assertEqual(dispatch.composer_card_right(frame), card_right)
        region = dispatch.control_region(frame)
        self.assertEqual(region, (card_right - 180, round(size[1] * 0.905),
                                  card_right - 8, round(size[1] * 0.955)))
        self.assertGreaterEqual(dispatch.control_warm(frame), dispatch.SURFACE_RUNNING_WARM)
        self.assertTrue(dispatch.Dispatch.stop_visible(frame))
        self.assertEqual(dispatch.control_state(frame)[0], "running")
        column = dispatch.message_column_right(frame)
        self.assertLessEqual(column, card_right)
        left, _, right, _ = dispatch.send_control_region(column, (0, region[1]))
        self.assertLessEqual(right, column)
        self.assertGreaterEqual(left, column - 200)

    def _assert_idle(self, size, card_right):
        frame = synthetic_layout(size, card_right, running=False)
        self.assertEqual(dispatch.composer_card_right(frame), card_right)
        self.assertEqual(dispatch.control_warm(frame), 0)
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))
        self.assertNotEqual(dispatch.control_state(frame)[0], "running")

    def test_the_live_layout_running_and_idle(self):
        self._assert_running((1920, 1140), 1595)
        self._assert_idle((1920, 1140), 1595)

    def test_the_calibrated_layout_running_and_idle(self):
        self._assert_running((1800, 1131), 1265)
        self._assert_idle((1800, 1131), 1265)

    def test_a_third_size_neither_raises_nor_reads_zero(self):
        frame = synthetic_layout((1280, 800), 1040, running=True)
        self.assertEqual(dispatch.composer_card_right(frame), 1040)
        self.assertTrue(dispatch.Dispatch.stop_visible(frame))
        idle = synthetic_layout((1280, 800), 1040, running=False)
        self.assertFalse(dispatch.Dispatch.stop_visible(idle))

    def test_a_uniform_frame_falls_back_to_the_calibrated_rectangle(self):
        # No card edge to measure: the calibrated region is used, scaled by the
        # frame, and never a hard refusal.
        frame = Image.new("RGB", (1600, 1000), CARD)
        self.assertIsNone(dispatch.composer_card_right(frame))
        left, top, right, bottom = dispatch.control_region(frame)
        self.assertEqual((left, top), (round(1080 * 1600 / 1800),
                                       round(1010 * 1000 / 1131)))
        self.assertEqual((right, bottom), (round(1240 * 1600 / 1800),
                                           round(1090 * 1000 / 1131)))
        self.assertFalse(dispatch.Dispatch.stop_visible(frame))


class SessionRegistryTests(unittest.TestCase):
    """Item 12 step 1 (#295): the lane's registry entry is its address."""

    def test_the_registry_path_is_the_installed_runtime_copy(self):
        # K6b (gate c.7463072615): the runtime copy is authoritative, so the
        # dispatch resolves the file the pinned watch writes. The root copy this
        # used to resolve was a lossy mirror (3 of 5 lanes, two pointers nulled).
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARNESS_SESSION_REGISTRY", None)
            os.environ.pop("HARNESS_DRIVER_RUNTIME_ROOT", None)
            path = dispatch.session_registry_path()
        self.assertEqual(path.name, "session-registry.json")
        self.assertEqual(path.parent.name, "runtime")
        self.assertEqual(path.parent.parent.name, "driver-watch")

    def test_an_override_addresses_its_own_registry(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(target)}):
                self.assertEqual(dispatch.session_registry_path(), target)

    def test_a_recorded_uuid_is_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(target)}):
                self.assertEqual(dispatch.recorded_session_uuid("9ecc3453"), "")
                dispatch.record_session_uuid("9ecc3453", "9ECC3453-0000-4000-8000-ABC",
                                             source="test")
                self.assertEqual(dispatch.recorded_session_uuid("9ecc3453"),
                                 "9ecc3453-0000-4000-8000-abc")

    def test_the_append_only_history_resolves_when_the_json_is_lost(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            target.with_suffix(".jsonl").write_text(json.dumps({
                "lane": "9ecc3453", "uuid": "9ecc3453-1111-4000-8000-222222222222",
                "source": "history"}) + "\n", encoding="utf-8")
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(target)}):
                self.assertEqual(dispatch.recorded_session_uuid("9ecc3453"),
                                 "9ecc3453-1111-4000-8000-222222222222")

    def test_an_unbound_lane_gets_a_first_binding_instead_of_a_deadlock(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(target)}), \
                    patch.object(watch, "lookup_local_session_uuid", return_value=None):
                bound, detail = watch.bind_duty_session("9ecc3453")
        self.assertEqual(bound, "")
        self.assertTrue(detail.startswith("unbound-first-binding"), detail)
        self.assertNotIn("no session of record", detail)

    def test_a_registry_entry_resolves_without_the_local_store(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "registry.json"
            target.write_text(json.dumps({"9ecc3453": {
                "lane": "9ecc3453",
                "uuid": "9ecc3453-1111-4000-8000-222222222222"}}), encoding="utf-8")
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(target)}), \
                    patch.object(watch, "lookup_local_session_uuid", return_value=None):
                bound, detail = watch.bind_duty_session("9ecc3453")
        self.assertEqual(bound, "9ecc3453-1111-4000-8000-222222222222")
        self.assertIn("registry", detail)


class EndToEndCurrentLayoutTests(unittest.TestCase):
    """Preflight -> Return submit -> composer empties, on the real live frame."""

    def _preflight_instance(self, folder, frame):
        reading = dispatch.surface_reading(frame, "")
        reading["row_sha256"] = "row"
        # The repeat gate holds the row to the band the locator measured: a
        # reading that can reach it always carries a positive band and
        # input_located True, because an unlocated read is refused by name
        # before the gate. A stub without either is a reading shape production
        # never produces, and the gate refuses it as "did not repeat".
        reading["band"] = [630, 900, 1595, 1010]
        reading["input_located"] = True
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        instance.frame = lambda step: frame
        readings = [reading, dict(reading)]
        instance.measure_surface = lambda f: dict(readings.pop(0) if readings else reading)
        instance.input_text_region = lambda f, step="composer-input": (630, 900, 1595, 1010)
        instance.read_lines = Mock(return_value=[])
        instance.prepare_draft = Mock()
        return instance

    def _submit_instance(self, folder, frame, reading):
        occupied = dispatch.surface_reading(frame, "DELIVERY-PROOF test")
        empty = dispatch.surface_reading(frame, "")
        readings = [occupied, empty]
        instance = object.__new__(dispatch.Dispatch)
        instance.thread = "918dad1a"
        instance.text = "DELIVERY-PROOF test"
        instance.standing = False
        instance.audit = Mock()
        instance.click = Mock()
        # This test pins the verified surface and arrow-free submit contract;
        # lane identity and composer-write ownership have their own focused
        # tests and are not part of this synthetic-frame fixture.
        instance.verify_composer_session = Mock()
        instance._consume_composer_write = Mock()
        instance.send_deadline = time.monotonic() + 60
        instance.frame = lambda step: frame
        instance.measure_surface = lambda f: dict(readings.pop(0) if readings else empty)
        return instance

    def _exercise(self, frame):
        with tempfile.TemporaryDirectory() as folder:
            preflight = self._preflight_instance(folder, frame)
            seen = {}
            preflight.send_draft = Mock(side_effect=lambda: seen.update(
                arrow_free=getattr(preflight, "_arrow_free_submit", False)))
            preflight.deliver_when_free(wait_seconds=5, poll=0)
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(
                encoding="utf-8"))
        self.assertEqual(receipt["state"], "surface-verified-arrow-free")
        self.assertTrue(seen.get("arrow_free"))

        with tempfile.TemporaryDirectory() as folder:
            submit = self._submit_instance(folder, frame, receipt["reading"])
            with patch.object(dispatch.osal, "_WindowsInputApi") as api:
                api.return_value.type_text = Mock()
                submit.send("send", {"thread": "918dad1a",
                                     "text": "DELIVERY-PROOF test",
                                     "submit": "return-key",
                                     "point": [1, 1],
                                     "size": list(frame.size)})
                api.return_value.type_text.assert_called_once_with("\n")
            submit.click.assert_not_called()

    def test_the_live_frame_carries_preflight_to_a_verified_submit(self):
        if not LIVE_FRAME.is_file():
            self.skipTest(f"captured frame is not on this host: {LIVE_FRAME}")
        self._exercise(Image.open(LIVE_FRAME))

    def test_the_live_layout_as_a_synthetic_frame_carries_the_same_chain(self):
        self._exercise(synthetic_layout((1920, 1140), 1595, running=False))


class CardTopAttributionTests(unittest.TestCase):
    """A control-row read is the input's own only when the card top is measured.

    Measured 2026-12-01 on dyn-7305558847 (1920x1140): the control-row band
    started at y=908 while the composer card's own interior starts at 937, so the
    band carried 29 rows of the transcript above the card. The owner's real draft
    was read and then refused as ``control-row-unattributed`` - a MISREAD, the
    retry class - so the duty re-armed instead of parking with the draft intact.
    """

    CHIP = (824, 1072, 1350, 1088)
    CARD_SPAN_TOP = (1920, 1140)

    def _locator(self, frame):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.prompt_hit = Mock(return_value=None)
        instance.locate_chip = Mock(return_value=("Plan Mission", self.CHIP))
        return instance

    def test_the_live_card_top_is_measured_below_the_transcript(self):
        if not LIVE_FRAME.is_file():
            self.skipTest(f"captured frame is not on this host: {LIVE_FRAME}")
        frame = Image.open(LIVE_FRAME).convert("RGB")
        self.assertEqual(frame.size, self.CARD_SPAN_TOP)
        edge = dispatch.composer_card_edge(frame)
        self.assertEqual(edge, 1595)
        # This capture's own card top. The refused attempt (dyn-7305558847)
        # measured 937 on the same 1920x1140 window with the draft in place.
        self.assertEqual(dispatch.composer_card_top(frame, self.CHIP[1],
                                                    card_right=edge), 963)

    def test_the_band_follows_the_card_where_the_fixed_strip_would_not(self):
        # A shorter window than the calibration: the card's top is at 0.78 of the
        # height, so a strip measured off the control row alone starts above it -
        # the transcript side - while the measured band starts inside the card.
        frame = synthetic_layout((1280, 800), 1000, running=False)
        chip = (824, 760, 1000, 774)
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.prompt_hit = Mock(return_value=None)
        instance.locate_chip = Mock(return_value=("Plan Mission", chip))
        band, source, attributed = instance.locate_input_band(frame)
        self.assertEqual(source, "control-row")
        self.assertTrue(attributed)
        card_top = round(frame.size[1] * 0.78)
        self.assertEqual(band[1], card_top)
        self.assertEqual(band[3], chip[1] - dispatch.INPUT_ROW_GAP)
        self.assertEqual(band[2], 1000)
        fixed = dispatch.input_row_band(chip, frame.size, card_right=1000)
        self.assertLess(fixed[1], card_top)

    def test_the_calibrated_layout_measures_its_own_card_top(self):
        frame = synthetic_layout((1800, 1131), 1265, running=True)
        self.assertEqual(dispatch.composer_card_top(frame, 1064, card_right=1265),
                         round(frame.size[1] * 0.78))

    def test_an_unmeasurable_card_is_never_attributed(self):
        # A uniform frame carries neither edge: the fixed strip is kept and the
        # read it produces stays unattributable, so it still refuses by name.
        flat = Image.new("RGB", (1920, 1140), (250, 250, 250))
        band, source, attributed = self._locator(flat).locate_input_band(flat)
        self.assertEqual(source, "control-row")
        self.assertFalse(attributed)
        self.assertEqual(band, dispatch.input_row_band(self.CHIP, flat.size))


class SendSubmitContractTests(unittest.TestCase):
    """The arrow-free submit is a declared parameter, or it can never run.

    ``Action.check_params`` refuses a key the action does not declare, and the
    executor calls it before any input. The live 1920x1140 window paints warm=0,
    so preflight accepts ``surface-verified-arrow-free`` and the send is the only
    submit there is: an undeclared ``submit`` made every delivery on that window
    die at parameter validation, after preflight had already accepted it.
    """

    PARAMS = {"thread": "918dad1a", "text": "DELIVERY-PROOF test",
              "control": "Harness Send (up arrow)", "point": [1500, 1060],
              "size": [1920, 1140]}

    def test_the_send_declares_its_submit_mode(self):
        self.assertIn("submit", dispatch.SEND.params)
        for mode in dispatch.SEND_SUBMIT_MODES:
            checked = dispatch.SEND.check_params(dict(self.PARAMS, submit=mode))
            self.assertEqual(checked["submit"], mode)

    def test_the_arrow_free_params_pass_the_action_contract(self):
        # This is the exact call the executor makes before it types anything.
        checked = dispatch.SEND.check_params(dict(self.PARAMS, submit="return-key"))
        self.assertEqual(checked["submit"], "return-key")

    def test_an_unknown_submit_mode_is_refused_before_input(self):
        instance = object.__new__(dispatch.Dispatch)
        instance.thread = "918dad1a"
        instance.text = "DELIVERY-PROOF test"
        instance.standing = False
        instance.audit = Mock()
        instance.click = Mock()
        instance.send_deadline = time.monotonic() + 60
        with self.assertRaises(RuntimeError) as caught:
            instance.send(dispatch.SEND, dict(self.PARAMS, submit="telepathy"))
        self.assertIn("unknown submit mode", str(caught.exception))
        instance.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
