"""GUI input cure (#995): WinUI typing, the confirmed close, the fence.

The mechanism battery of 2026-12-05 failed its GUI leg against Windows
11's WinUI 3 Notepad: batch ``SendInput`` garbled the typed text, and no
close gesture (Alt+F4, Ctrl+W, WM_CLOSE, UIA close) landed, so every
positive task discharged ``gui_close_unconfirmed``. The cure commissioned
at #995 c.7447575236, designed at c.7447639367 and fenced at
c.7447690746, is pinned here in four parts:

* **typing** -- the WinUI-class target takes a per-character path with a
  delay (one ``SendInput`` call per character); the batch path is
  untouched everywhere it is proven;
* **confirmed close** -- the production hand confirms the foreground
  process is gone after its gesture, and only then falls back to
  termination;
* **the termination fence** -- the fallback consults the
  protected-process registry on identity evidence (image path, command
  line, creation record -- never a PID alone) and refuses a protected
  or unidentified target without the terminator ever being invoked;
* **the discharge** -- a close the fallback could not take discharges
  ``gui_close_unconfirmed``, never delivered-clean.

Everything runs against fakes at the osal boundary. No desktop is
touched, no input is sent anywhere, no process is terminated.
"""
import ctypes
import os
import unittest
from unittest import mock

from driver_core import gui_dispatch as gd
from driver_core import osal
from driver_core.errors import OsalError

NOW = 1000.0
LOCATED = {"foreground_app": "Notepad", "window_title": "Untitled - Notepad"}

SYSLOG_EVIDENCE = {
    "pid": 3856,
    "image_path": "C:\\Python312\\pythonw.exe",
    "image": "pythonw.exe",
    "command_line": "pythonw.exe C:\\Omada\\syslog_receiver.py --port 514",
    "identity": "windows:132000000000000000",
}
NOTEPAD_EVIDENCE = {
    "pid": 4242,
    "image_path": "C:\\Program Files\\WindowsApps\\Microsoft.WindowsNotepad"
                  "\\Notepad.exe",
    "image": "Notepad.exe",
    "command_line": "\"Notepad.exe\" notes.txt",
    "identity": "windows:132111111111111111",
}


def _clock():
    return NOW


# ---- the per-character sender, against the fake ctypes edge --------------


class FakeCtypes:
    """Real ctypes types behind a fake ``WinDLL`` (the #481 pattern)."""

    c_int = ctypes.c_int
    c_ubyte = ctypes.c_ubyte
    c_ushort = ctypes.c_ushort
    c_uint = ctypes.c_uint
    c_ulong = ctypes.c_ulong
    c_long = ctypes.c_long
    c_void_p = ctypes.c_void_p
    Structure = ctypes.Structure
    Union = ctypes.Union
    POINTER = staticmethod(ctypes.POINTER)
    byref = staticmethod(ctypes.byref)
    sizeof = staticmethod(ctypes.sizeof)

    def __init__(self, user32):
        self._user32 = user32

    def WinDLL(self, name, **kwargs):
        return self._user32


def _sender(user32):
    binding = osal._bind_input_events(ctypes_module=FakeCtypes(user32))
    with mock.patch.object(osal, "platform_name", return_value="windows"):
        return osal._WindowsInputApi(bind=lambda: binding)


class PerCharacterTypingTests(unittest.TestCase):
    def setUp(self):
        self.user32 = mock.MagicMock()
        self.user32.SendInput.side_effect = (
            lambda count, records, size: count)
        self.sleeps = []

    def test_one_send_input_call_per_character_with_the_declared_delay(self):
        sender = _sender(self.user32)
        sender.type_text_per_character("ab\U0001D11E",
                                       sleep=self.sleeps.append)
        calls = self.user32.SendInput.call_args_list
        # Three characters: a, b, and one astral character whose
        # surrogate pair travels whole in its own call (4 records).
        self.assertEqual([call.args[0] for call in calls], [2, 2, 4])
        self.assertEqual(self.sleeps,
                         [osal.TYPE_TEXT_PER_CHARACTER_DELAY] * 2)

    def test_a_newline_character_is_a_return_press_not_a_unicode_unit(self):
        sender = _sender(self.user32)
        sender.type_text_per_character("x\ny", sleep=self.sleeps.append)
        calls = self.user32.SendInput.call_args_list
        self.assertEqual(len(calls), 3)
        records = calls[1].args[1]
        # The key-press encoding is the batch path's own (the code rides
        # the scan field, no KEYEVENTF_UNICODE): the per-character path
        # must emit the same records per character the batch emits for
        # the whole string, or it would be a second typing dialect.
        self.assertEqual(records[0].u.ki.wScan, osal.VK_RETURN)
        self.assertEqual(records[0].u.ki.dwFlags, 0)
        self.assertEqual(records[1].u.ki.wScan, osal.VK_RETURN)
        self.assertEqual(records[1].u.ki.dwFlags, osal.KEYEVENTF_KEYUP)

    def test_a_crlf_pair_is_one_return_press(self):
        sender = _sender(self.user32)
        sender.type_text_per_character("a\r\nb", sleep=self.sleeps.append)
        self.assertEqual(self.user32.SendInput.call_count, 3)

    def test_an_untypable_character_refuses_before_the_first_event(self):
        sender = _sender(self.user32)
        with self.assertRaises(OsalError):
            sender.type_text_per_character("a\x01b",
                                           sleep=self.sleeps.append)
        self.user32.SendInput.assert_not_called()
        self.assertEqual(self.sleeps, [])

    def test_a_short_send_mid_string_refuses_and_names_the_count(self):
        outcomes = iter([2, 0])
        self.user32.SendInput.side_effect = (
            lambda count, records, size: next(outcomes))
        sender = _sender(self.user32)
        with self.assertRaises(OsalError) as caught:
            sender.type_text_per_character("ab", sleep=self.sleeps.append)
        self.assertIn("accepted 0 of 2", str(caught.exception))

    def test_the_batch_path_is_untouched_one_call_for_the_whole_string(self):
        sender = _sender(self.user32)
        sender.type_text("hello world")
        self.assertEqual(self.user32.SendInput.call_count, 1)
        count, records, size = self.user32.SendInput.call_args.args
        self.assertEqual(count, 22)
        self.assertEqual(self.user32.keybd_event.call_count, 0)


# ---- the backend's path selection -----------------------------------------


class FakeWindowApi:
    """The window half, with the class/process signals scripted."""

    def __init__(self, *, window_class="Notepad", process_id=None):
        self._window_class = window_class
        self._process_id = process_id

    def find_exact_visible(self, title):
        return [101]

    def focus(self, hwnd, title):
        return True

    def foreground(self):
        return 101

    def title_of(self, hwnd):
        return "Untitled - Notepad"

    def window_class(self, hwnd):
        return self._window_class

    def process_id(self, hwnd):
        return self._process_id


class LegacyWindowApi:
    """A window API with neither signal: the pre-cure shape."""

    def find_exact_visible(self, title):
        return [101]

    def focus(self, hwnd, title):
        return True

    def foreground(self):
        return 101

    def title_of(self, hwnd):
        return "Untitled - Notepad"


class FakeSender:
    def __init__(self, *, per_character=True):
        self.calls = []
        if not per_character:
            self.type_text_per_character = None

    def type_text(self, text):
        self.calls.append(("batch", text))

    def type_text_per_character(self, text):
        self.calls.append(("per_character", text))

    def key(self, codes):
        self.calls.append(("key", tuple(codes)))

    def scroll(self, direction):
        self.calls.append(("scroll", direction))

    def click(self, x, y):
        self.calls.append(("click", x, y))

    def dpi_scale(self, hwnd):
        return 1.0

    def client_to_screen(self, hwnd, x, y):
        return x, y


class TypingPathSelectionTests(unittest.TestCase):
    def _type(self, window, sender, text="hello world"):
        backend = osal.windows_input_backend(
            window_api=window, input_api=sender, full=True)
        ok, detail = backend("type", value=text)
        self.assertTrue(ok, detail)
        return detail

    def test_a_winui_window_class_takes_the_per_character_path(self):
        sender = FakeSender()
        detail = self._type(
            FakeWindowApi(window_class="WinUIDesktopWin32WindowClass"),
            sender)
        self.assertEqual(sender.calls, [("per_character", "hello world")])
        self.assertIn("one at a time", detail)

    def test_a_declared_process_image_takes_the_per_character_path(self):
        sender = FakeSender()
        with mock.patch.object(osal, "process_evidence",
                               return_value=dict(NOTEPAD_EVIDENCE)):
            self._type(FakeWindowApi(window_class="Notepad",
                                     process_id=4242), sender)
        self.assertEqual(sender.calls, [("per_character", "hello world")])

    def test_an_undeclared_target_keeps_the_batch_path(self):
        sender = FakeSender()
        evidence = dict(NOTEPAD_EVIDENCE, image="Code.exe")
        with mock.patch.object(osal, "process_evidence",
                               return_value=evidence):
            detail = self._type(
                FakeWindowApi(window_class="Notepad", process_id=4242),
                sender)
        self.assertEqual(sender.calls, [("batch", "hello world")])
        self.assertNotIn("one at a time", detail)

    def test_a_window_api_without_the_signals_keeps_the_batch_path(self):
        sender = FakeSender()
        self._type(LegacyWindowApi(), sender)
        self.assertEqual(sender.calls, [("batch", "hello world")])

    def test_a_sender_without_the_per_character_path_keeps_the_batch(self):
        sender = FakeSender(per_character=False)
        self._type(
            FakeWindowApi(window_class="WinUIDesktopWin32WindowClass"),
            sender)
        self.assertEqual(sender.calls, [("batch", "hello world")])


# ---- the window API's two new signals -------------------------------------


class FakeWindowCtypes:
    c_int = ctypes.c_int

    @staticmethod
    def create_unicode_buffer(size):
        return ctypes.create_unicode_buffer(size)

    @staticmethod
    def byref(value):
        return ctypes.byref(value)

    @staticmethod
    def set_last_error(value):
        pass

    @staticmethod
    def get_last_error():
        return 0


class FakeWindowUser32:
    def __init__(self, *, window_class="WinUIDesktopWin32WindowClass",
                 pid=4242):
        self._window_class = window_class
        self._pid = pid

    def GetForegroundWindow(self):
        return 101

    def GetClassNameW(self, hwnd, buffer, size):
        buffer.value = self._window_class
        return len(self._window_class)

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        getattr(pid_ref, "_obj", pid_ref).value = self._pid
        return 7


class WindowApiSignalTests(unittest.TestCase):
    def _api(self, user32):
        binding = (FakeWindowCtypes, user32, lambda visit: visit)
        with mock.patch.object(osal, "platform_name",
                               return_value="windows"):
            return osal._WindowsWindowApi(bind=lambda: binding)

    def test_window_class_reads_the_class_name(self):
        api = self._api(FakeWindowUser32())
        self.assertEqual(api.window_class(101),
                         "WinUIDesktopWin32WindowClass")

    def test_process_id_reads_the_owning_process(self):
        api = self._api(FakeWindowUser32())
        self.assertEqual(api.process_id(101), 4242)

    def test_a_partial_binding_reads_as_no_signal_not_a_failure(self):
        class Partial:
            def GetForegroundWindow(self):
                return 101

        api = self._api(Partial())
        self.assertEqual(api.window_class(101), "")
        self.assertIsNone(api.process_id(101))


# ---- the protected-process registry ---------------------------------------


class ProtectedRegistryTests(unittest.TestCase):
    def test_the_registry_declares_the_four_standing_entries(self):
        self.assertEqual(
            [entry["name"] for entry in osal.PROTECTED_PROCESSES],
            ["omada-syslog-receiver", "omada-viz-servers", "freebuff-app",
             "verification-process-watch-collectors"])

    def test_the_syslog_receiver_matches_on_image_and_command_line(self):
        self.assertEqual(osal.protected_process_name(SYSLOG_EVIDENCE),
                         "omada-syslog-receiver")

    def test_matching_is_case_insensitive(self):
        evidence = dict(SYSLOG_EVIDENCE, image="PYTHONW.EXE",
                        command_line="PYTHONW.EXE SYSLOG_RECEIVER.PY")
        self.assertEqual(osal.protected_process_name(evidence),
                         "omada-syslog-receiver")

    def test_the_image_alone_does_not_match_where_fragments_are_declared(self):
        # Any pythonw at all is not the syslog receiver: the near-kill
        # this registry exists to prevent was an image-and-PID guess.
        evidence = dict(SYSLOG_EVIDENCE,
                        command_line="pythonw.exe C:\\Tools\\backup.py")
        self.assertIsNone(osal.protected_process_name(evidence))

    def test_the_viz_servers_match_on_the_omada_command_line(self):
        evidence = {"pid": 777, "image_path": "C:\\Python312\\python.exe",
                    "image": "python.exe",
                    "command_line": "python.exe omada_viz.py --port 8123",
                    "identity": "windows:132222222222222222"}
        self.assertEqual(osal.protected_process_name(evidence),
                         "omada-viz-servers")

    def test_the_freebuff_app_matches_on_its_image_alone(self):
        evidence = {"pid": 888, "image_path": "C:\\FreeBuff\\FreeBuff.exe",
                    "image": "FreeBuff.exe", "command_line": "FreeBuff.exe",
                    "identity": "windows:132333333333333333"}
        self.assertEqual(osal.protected_process_name(evidence),
                         "freebuff-app")

    def test_the_restored_collectors_match(self):
        evidence = {"pid": 23612, "image_path": "C:\\Python312\\python.exe",
                    "image": "python.exe",
                    "command_line": "python.exe process-watch-collector.py",
                    "identity": "windows:132444444444444444"}
        self.assertEqual(osal.protected_process_name(evidence),
                         "verification-process-watch-collectors")

    def test_an_ordinary_application_matches_nothing(self):
        self.assertIsNone(osal.protected_process_name(NOTEPAD_EVIDENCE))
        self.assertIsNone(osal.protected_process_name(None))
        self.assertIsNone(osal.protected_process_name({}))


# ---- the fenced termination ------------------------------------------------


class GuardedTerminationTests(unittest.TestCase):
    def setUp(self):
        self.terminations = []

    def _terminator(self, result=True):
        def terminate():
            self.terminations.append(True)
            return result
        return terminate

    def test_a_protected_target_is_refused_and_never_terminated(self):
        outcome, detail = osal.terminate_guarded(
            3856, evidence=dict(SYSLOG_EVIDENCE),
            terminator=self._terminator())
        self.assertEqual(outcome, "refused_protected")
        self.assertIn("omada-syslog-receiver", detail)
        self.assertEqual(self.terminations, [])

    def test_a_protected_target_is_refused_on_gathered_evidence_too(self):
        with mock.patch.object(osal, "process_evidence",
                               return_value=dict(SYSLOG_EVIDENCE)):
            outcome, detail = osal.terminate_guarded(
                3856, terminator=self._terminator())
        self.assertEqual(outcome, "refused_protected")
        self.assertEqual(self.terminations, [])

    def test_an_unidentified_target_is_refused_and_never_terminated(self):
        with mock.patch.object(osal, "process_evidence", return_value=None):
            outcome, detail = osal.terminate_guarded(
                3856, terminator=self._terminator())
        self.assertEqual(outcome, "refused_unidentified")
        self.assertIn("never terminated", detail)
        self.assertEqual(self.terminations, [])

    def test_evidence_for_a_different_pid_is_unidentified(self):
        # A PID is not identification: evidence gathered for one process
        # authorises nothing about the process now holding another.
        outcome, detail = osal.terminate_guarded(
            9999, evidence=dict(SYSLOG_EVIDENCE),
            terminator=self._terminator())
        self.assertEqual(outcome, "refused_unidentified")
        self.assertEqual(self.terminations, [])

    def test_an_identified_unprotected_target_terminates(self):
        outcome, detail = osal.terminate_guarded(
            4242, evidence=dict(NOTEPAD_EVIDENCE),
            terminator=self._terminator())
        self.assertEqual(outcome, "terminated")
        self.assertEqual(self.terminations, [True])

    def test_a_failed_termination_reports_failed_not_terminated(self):
        outcome, detail = osal.terminate_guarded(
            4242, evidence=dict(NOTEPAD_EVIDENCE),
            terminator=self._terminator(result=False))
        self.assertEqual(outcome, "failed")

    def test_the_default_terminator_is_the_identity_validated_one(self):
        with mock.patch.object(osal, "terminate_owned",
                               return_value=True) as owned:
            outcome, detail = osal.terminate_guarded(
                4242, evidence=dict(NOTEPAD_EVIDENCE))
        self.assertEqual(outcome, "terminated")
        owned.assert_called_once_with(4242, NOTEPAD_EVIDENCE["identity"])

    def test_the_outcomes_are_the_declared_set(self):
        for outcome in ("terminated", "refused_protected",
                        "refused_unidentified", "failed"):
            self.assertIn(outcome, osal.TERMINATE_GUARDED_OUTCOMES)


@unittest.skipUnless(os.path.isdir("/proc/self"),
                     "process evidence is read from /proc on this host")
class ProcessEvidenceTests(unittest.TestCase):
    def test_this_process_evidences_fully(self):
        evidence = osal.process_evidence(os.getpid())
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["pid"], os.getpid())
        self.assertTrue(evidence["identity"].startswith("linux:"))
        self.assertIn("python", evidence["image"])
        self.assertIn("python", evidence["command_line"])

    def test_an_absent_process_is_unidentified(self):
        self.assertIsNone(osal.process_evidence(1 << 24))


# ---- the confirmed close, at the production hand ---------------------------


class ConfirmedCloseHandTests(unittest.TestCase):
    def setUp(self):
        self.hand = gd.OsalGuiHand(sleep=lambda seconds: None)
        self.before = dict(NOTEPAD_EVIDENCE)
        self.other = dict(NOTEPAD_EVIDENCE, pid=5555,
                          identity="windows:132555555555555555")

    def _close(self, foreground_reads, guarded=("terminated", "done")):
        reads = iter(foreground_reads)
        with mock.patch.object(gd.osal, "foreground_window_process",
                               side_effect=lambda: next(reads)), \
                mock.patch.object(gd.osal, "send_input",
                                  return_value=(True, "pressed 1 key")), \
                mock.patch.object(gd.osal, "terminate_guarded",
                                  return_value=guarded) as fence:
            outcome = self.hand.close_app()
        return outcome, fence

    def test_a_gesture_that_lands_needs_no_fallback(self):
        (ok, detail), fence = self._close([self.before, self.other])
        self.assertTrue(ok)
        self.assertIn("confirmed gone", detail)
        fence.assert_not_called()

    def test_a_vanished_foreground_is_a_confirmed_close(self):
        (ok, detail), fence = self._close([self.before, None])
        self.assertTrue(ok)
        self.assertIn("confirmed gone", detail)
        fence.assert_not_called()

    def test_a_winui_window_falls_back_to_guarded_termination(self):
        (ok, detail), fence = self._close(
            [self.before] * (gd.CLOSE_CONFIRM_ATTEMPTS + 1),
            guarded=("terminated",
                     "process 4242 (Notepad.exe) terminated behind the "
                     "protected-process check"))
        self.assertTrue(ok)
        fence.assert_called_once_with(4242, evidence=self.before)
        self.assertIn("did not land", detail)
        self.assertIn("terminated", detail)

    def test_a_refused_fallback_is_reported_not_disguised(self):
        (ok, detail), fence = self._close(
            [self.before] * (gd.CLOSE_CONFIRM_ATTEMPTS + 1),
            guarded=("refused_protected",
                     "process 4242 is the protected omada-syslog-receiver"))
        # The gesture was sent, so the hand does not call it an input
        # refusal; the refusal rides the detail, and the run's locate
        # check discharges the close as unconfirmed (pinned below).
        self.assertTrue(ok)
        self.assertIn("refused_protected", detail)
        self.assertIn("was not taken", detail)

    def test_no_evidence_means_the_gesture_alone_and_no_fallback(self):
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=None) as reads, \
                mock.patch.object(gd.osal, "send_input",
                                  return_value=(True, "pressed 1 key")), \
                mock.patch.object(gd.osal, "terminate_guarded") as fence:
            ok, detail = self.hand.close_app()
        self.assertEqual((ok, detail), (True, "pressed 1 key"))
        self.assertEqual(reads.call_count, 1)
        fence.assert_not_called()

    def test_a_refused_gesture_is_an_input_refusal_with_no_fallback(self):
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=self.before), \
                mock.patch.object(gd.osal, "send_input",
                                  return_value=(False, "no backend")), \
                mock.patch.object(gd.osal, "terminate_guarded") as fence:
            ok, detail = self.hand.close_app()
        self.assertEqual((ok, detail), (False, "no backend"))
        fence.assert_not_called()


# ---- the discharge the runner writes for each close outcome ----------------


class WinUiHand:
    """The hand protocol, scripted as the battery's Notepad behaved.

    The gesture never closes the window. The fallback either terminates
    it (the window is then gone) or is refused by the fence (the window
    stays), which is the whole WinUI arc in the two outcomes that
    matter to the record.
    """

    def __init__(self, root, *, fallback):
        self.root = root
        self.fallback = fallback
        self._gone = False
        self._frames = 0
        self.close_detail = ""

    def launch(self, app):
        return {"app": app, "pid": 4242}, ""

    def focus_check(self):
        return True, ""

    def locate(self, app):
        if self._gone:
            return None, "no foreground window"
        return dict(LOCATED), ""

    def screenshot(self):
        self._frames += 1
        path = os.path.join(self.root, f"frame-{self._frames}.png")
        with open(path, "wb") as handle:
            handle.write(f"frame-{self._frames}".encode("utf-8"))
        return path, ""

    def type_text(self, text):
        return True, ""

    def save_as(self, path):
        return True, ""

    def close_app(self):
        if self.fallback == "terminated":
            self._gone = True
            self.close_detail = (
                "the close gesture did not land on the foreground "
                "window; process 4242 (Notepad.exe) terminated behind "
                "the protected-process check")
        else:
            self.close_detail = (
                "the close gesture did not land on the foreground "
                "window; the termination fallback was not taken "
                "(refused_protected): process 4242 is the protected "
                "omada-syslog-receiver")
        return True, self.close_detail


class RunnerCloseOutcomeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="gui-cure-")
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def _run(self, fallback):
        hand = WinUiHand(self.root, fallback=fallback)
        plan = gd.parse_gui_task(
            {"app": "notepad", "text": "hello world", "save_as": None,
             "close_app": True})
        return gd.run_gui_task(plan, hand=hand, clock=_clock), hand

    def test_a_terminated_fallback_discharges_completed(self):
        record, hand = self._run("terminated")
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        self.assertEqual([s["checkpoint"] for s in record["screenshots"]],
                         list(gd.CHECKPOINTS))
        close_step = [s for s in record["steps"] if s["step"] == "close"]
        self.assertTrue(close_step[0]["ok"])
        self.assertIn("terminated", close_step[0]["detail"])

    def test_a_refused_fallback_discharges_close_unconfirmed(self):
        record, hand = self._run("refused_protected")
        self.assertEqual(record["verdict"], gd.VERDICT_CLOSE_UNCONFIRMED)
        close_step = [s for s in record["steps"] if s["step"] == "close"]
        self.assertIn("refused_protected", close_step[0]["detail"])


if __name__ == "__main__":
    unittest.main()
