"""Hermetic containment: the driver's own probes leave focus and tabs alone.

Measured requirement (2026-12-02): the running work must never switch the
owner's window or browser tab. Three probe families are exercised here against
fixtures only -- status, census and capture -- while the desktop entry points
these probe families could reach are tripwired to raise:

* ``scripts.windows_focus.activate_exact`` (``SetForegroundWindow``),
* ``FreeBuffWindow.discover``/``candidates``/``_visible`` (window
  enumeration),
* ``WindowsWindowScreen.capture`` and ``capture_isolated`` (the frame worker),
* ``Dispatch.click``, ``Dispatch.type_literal`` and ``Dispatch.open_tab_matches``
  (input and tab selection),
* ``harness.osal.open_url`` and ``webbrowser.open`` (browser/tab hand-off).

A probe that touches any of them fails by name instead of moving the desktop.
The probes are the ones the queue actually runs: ``driver_watch_status`` reads
``status.json``, ``surface_reading``/``control_state`` classify a PIL fixture,
and ``composer_card_right`` measures the card edge on that frame.
No process is spawned and no frame is captured.
"""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from harness import laptop_driver_ctl
from harness import osal
from scripts import windows_focus
from scripts import windows_freebuff_dispatch as dispatch
from scripts.windows_freebuff_capture import FreeBuffWindow
from scripts.windows_notepad_window import WindowsWindowScreen


class DesktopTripwire:
    """Every desktop entry point a probe could reach, replaced by a recorder."""

    def __init__(self):
        self.hits = []

    def _trip(self, name):
        def trip(*_args, **_kwargs):
            self.hits.append(name)
            raise AssertionError(f"desktop entry point hit during a probe: {name}")
        return trip

    def __enter__(self):
        self._patches = [
            patch.object(windows_focus, "activate_exact", self._trip("windows_focus.activate_exact")),
            patch.object(dispatch, "activate_exact", self._trip("dispatch.activate_exact")),
            patch.object(FreeBuffWindow, "discover", self._trip("FreeBuffWindow.discover")),
            patch.object(FreeBuffWindow, "candidates", self._trip("FreeBuffWindow.candidates")),
            patch.object(FreeBuffWindow, "_visible", self._trip("FreeBuffWindow._visible")),
            patch.object(WindowsWindowScreen, "capture", self._trip("WindowsWindowScreen.capture")),
            patch.object(WindowsWindowScreen, "capture_isolated",
                         self._trip("WindowsWindowScreen.capture_isolated")),
            patch.object(dispatch.Dispatch, "click", self._trip("Dispatch.click")),
            patch.object(dispatch.Dispatch, "type_literal", self._trip("Dispatch.type_literal")),
            patch.object(dispatch.Dispatch, "open_tab_matches",
                         self._trip("Dispatch.open_tab_matches")),
            patch.object(osal, "open_url", self._trip("osal.open_url")),
            patch("webbrowser.open", self._trip("webbrowser.open")),
        ]
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, *_exc):
        for item in reversed(self._patches):
            item.stop()
        return False


def _fixture_frame():
    """The pinned 1920x1140 composer layout, drawn locally (no capture)."""
    image = Image.new("RGB", (1920, 1140), (250, 236, 231))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((630, 963, 1595, 1102), radius=16, fill=(255, 255, 255))
    draw.rounded_rectangle((1516, 1046, 1530, 1074), radius=6, fill=(90, 84, 82))
    draw.rounded_rectangle((1548, 1062, 1584, 1088), radius=8, fill=(210, 96, 74))
    for y, row in enumerate((
        ".......##......",
        "......####.....",
        ".....######....",
        "....########...",
        "...##########..",
        "..###.###.####.",
        ".###..###..####",
        "###...###...###",
        ".#....###....#.",
        "......###......",
        "......###......",
        "......###......",
        "......###......",
        "......###......",
        ".......##......",
    )):
        for x, mark in enumerate(row):
            if mark == "#":
                draw.point((1559 + x, 1072 + y), fill=(24, 26, 25))
    return image


class StatusProbeContainmentTests(unittest.TestCase):
    """The status reader is a file read; it must never reach the desktop."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="harness-containment-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch = Path(self.tmp) / "driver-watch"
        self.watch.mkdir(parents=True)
        env = patch.dict("os.environ", {
            "HARNESS_DRIVER_WATCH_DIR": str(self.watch),
            "HARNESS_DRIVER_LOG_PATH": str(Path(self.tmp) / "logs" / "driver-watch.log"),
            "HARNESS_DRIVER_WATCH_NO_SCHEDULER": "1",
        })
        env.start()
        self.addCleanup(env.stop)

    def test_the_status_probe_reads_files_only(self):
        (self.watch / "control.json").write_text(
            '{"enabled": true, "paused": false, "driver_root": "C:/none"}', encoding="utf-8")
        (self.watch / "status.json").write_text(
            '{"state": "running_tick", "pid": 30536, "exit_code": null}', encoding="utf-8")
        with DesktopTripwire() as wire:
            reading = laptop_driver_ctl.driver_watch_status()
        self.assertEqual(wire.hits, [])
        # The probe read the record it was pointed at; the state vocabulary is
        # the status reader's contract, not this containment test's.
        self.assertEqual(reading["pid"], 30536)
        self.assertEqual(reading["control_file"], str(self.watch / "control.json"))


class FixtureCensusContainmentTests(unittest.TestCase):
    """Census/classification probes take pixels and text, never the screen."""

    def test_a_fixture_census_is_classified_without_the_desktop(self):
        frame = _fixture_frame()
        with DesktopTripwire() as wire:
            reading = dispatch.surface_reading(frame, "")
            control = dispatch.control_state(frame)
            card_right = dispatch.composer_card_right(frame)
            band = dispatch.control_region(frame)
        self.assertEqual(wire.hits, [])
        # The fixture draws the warm send disc and the card edge, so the
        # classification must find them on the fixture alone.
        self.assertEqual(reading["control"], "running")
        # Measured 2026-12-02: this theme paints the send control as a warm disc
        # with a black up-arrow inside it, and the fixture draws that arrow, so
        # the cured classifier names the send arrow rather than a running turn;
        # the warm count alone (this dict's no-classifier default, asserted
        # above) is the rule that called it running. Supplying the classifier's
        # own answer must agree with it.
        self.assertEqual(control[0], "arrow")
        self.assertEqual(dispatch.surface_reading(frame, "", control=control[0])["control"], "arrow")
        self.assertEqual(card_right, 1595)
        self.assertEqual(band, (1415, 1032, 1587, 1089))

    def test_the_capture_entry_point_is_tripwired_and_never_needed(self):
        """Belt and braces: the tripwire itself is live, so silence means something."""
        with self.assertRaises(AssertionError) as caught:
            with DesktopTripwire():
                WindowsWindowScreen.capture_isolated(object(), "x", Path("x.png"))
        self.assertIn("desktop entry point hit", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
