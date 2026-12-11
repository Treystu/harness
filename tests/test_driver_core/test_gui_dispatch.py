"""#994: the general-GUI dispatch kind, proved where no desktop can refuse it.

Three properties are pinned, matching the issue's fences:

* **claim/parse** -- ``gui_task`` resolves in the declared vocabulary, a
  mission naming it parses under the mission envelope's rules, and the
  executor claims and discharges it through the one mission machine;
* **fail-closed** -- an application that cannot be located discharges
  under the named verdict ``gui_app_not_located`` with zero input sent;
* **the discharge record** -- its shape, its step list, and the screenshot
  bound at each checkpoint (path + fingerprint), so a battery filing can
  link the frames from the receipt's evidence.

Everything runs against a fake hand. No desktop is touched, no input is
sent anywhere, and the frames are small files the fake writes itself.
"""
import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

from driver_core import gui_dispatch as gd
from driver_core import mission as ms
from driver_core import mission_executor as mx
from driver_core.actions import DEFAULT_VOCABULARY, MUTATING
from driver_core.errors import ExecutorError
from driver_core.executor_registry import (
    LAUNCH_DISABLED_NOTE, build_driver_registry,
)

REPO = "Treystu/private-ledger"
ALLOWED = ("treystu", "oversight")
NOW = 1000.0

FULL_PARAMS = {"app": "Notepad", "text": "run 123: reconciled",
               "save_as": "run-123.txt", "close_app": True}
LOCATED = {"foreground_app": "Notepad", "window_title": "Untitled - Notepad"}


def _clock():
    return NOW


class FakeHand:
    """The hand protocol, scripted. Records every call it receives.

    ``input_calls`` is the subsequence that *sends input* (type, save,
    both save commits, close) -- the fail-closed tests assert against
    it, because "no input was sent" is the property the kind exists
    to hold. Both commit acts are in the subsequence: a commit sent on
    a path that should have refused is exactly the input those tests
    exist to catch (hardening item 6).
    """

    def __init__(self, root, *, located=True, launch_detail=None,
                 screenshot_fail_at=None, type_ok=True, save_ok=True,
                 close_ok=True, survives_close=False, focus_results=None):
        self.root = root
        self.calls = []
        self.located = located
        self.launch_detail = launch_detail
        self.screenshot_fail_at = screenshot_fail_at
        self.type_ok = type_ok
        self.save_ok = save_ok
        self.close_ok = close_ok
        self.survives_close = survives_close
        self.focus_results = (list(focus_results)
                              if focus_results is not None else None)
        self._closed = False
        self._frames = 0

    def focus_check(self):
        self.calls.append(("focus_check",))
        if self.focus_results:
            return self.focus_results.pop(0)
        return True, ""

    @property
    def input_calls(self):
        return [call for call in self.calls
                if call[0] in ("type_text", "save_as", "save_commit",
                               "save_commit_enter", "close_app")]

    def launch(self, app):
        self.calls.append(("launch", app))
        if self.launch_detail is not None:
            return None, self.launch_detail
        return {"app": app, "pid": 4242}, ""

    def locate(self, app):
        self.calls.append(("locate", app))
        if self._closed and not self.survives_close:
            return None, "no foreground window"
        if not self.located:
            return None, "the foreground window is 'Other', not the app"
        return dict(LOCATED), ""

    def screenshot(self):
        self.calls.append(("screenshot",))
        self._frames += 1
        if self.screenshot_fail_at == self._frames:
            return None, "capture backend unavailable"
        path = os.path.join(self.root, f"frame-{self._frames}.png")
        with open(path, "wb") as handle:
            handle.write(f"frame-{self._frames}".encode("utf-8"))
        return path, ""

    def type_text(self, text):
        self.calls.append(("type_text", text))
        return self.type_ok, "" if self.type_ok else "no input backend"

    def open_save_dialog(self):
        self.calls.append(("open_save_dialog",))
        return self.save_ok, "" if self.save_ok else "dialog refused"

    def save_dialog_check(self):
        self.calls.append(("save_dialog_check",))
        return True, ""

    def type_save_filename(self, path):
        self.calls.append(("save_as", path))
        return self.save_ok, "" if self.save_ok else "dialog refused"

    def commit_save_dialog(self):
        self.calls.append(("save_commit",))
        return True, ""

    def commit_save_enter(self):
        self.calls.append(("save_commit_enter",))
        return True, ""

    def verify_saved(self, path, expected_text=None):
        self.calls.append(("verify_saved", path))
        return True, ""

    def close_app(self):
        self.calls.append(("close_app",))
        self._closed = True
        return self.close_ok, "" if self.close_ok else "no input backend"


class ParseTests(unittest.TestCase):
    def test_the_full_task_derives_all_four_steps_in_order(self):
        plan = gd.parse_gui_task(FULL_PARAMS)
        self.assertEqual(plan["steps"], ["launch", "type", "save", "close"])
        self.assertEqual(plan["app"], "notepad")

    def test_a_launch_only_task_derives_one_step(self):
        plan = gd.parse_gui_task({"app": "notepad", "text": "",
                                  "save_as": None, "close_app": False})
        self.assertEqual(plan["steps"], ["launch"])

    def test_a_save_without_text_still_saves(self):
        plan = gd.parse_gui_task({"app": "notepad", "text": "",
                                  "save_as": "x.txt", "close_app": True})
        self.assertEqual(plan["steps"], ["launch", "save", "close"])

    def test_an_undeclared_parameter_is_refused_by_name(self):
        with self.assertRaises(gd.GuiTaskRefused) as caught:
            gd.parse_gui_task(dict(FULL_PARAMS, command="rm -rf /"))
        self.assertIn("command", str(caught.exception))

    def test_a_missing_parameter_is_refused_by_name(self):
        params = dict(FULL_PARAMS)
        del params["save_as"]
        with self.assertRaises(gd.GuiTaskRefused) as caught:
            gd.parse_gui_task(params)
        self.assertIn("save_as", str(caught.exception))

    def test_a_blank_app_is_refused(self):
        with self.assertRaises(gd.GuiTaskRefused):
            gd.parse_gui_task(dict(FULL_PARAMS, app="  "))

    def test_non_string_text_is_refused(self):
        with self.assertRaises(gd.GuiTaskRefused):
            gd.parse_gui_task(dict(FULL_PARAMS, text=["a", "b"]))

    def test_a_blank_save_name_is_refused(self):
        with self.assertRaises(gd.GuiTaskRefused):
            gd.parse_gui_task(dict(FULL_PARAMS, save_as=" "))

    def test_a_non_boolean_close_is_refused(self):
        with self.assertRaises(gd.GuiTaskRefused):
            gd.parse_gui_task(dict(FULL_PARAMS, close_app="yes"))


class VocabularyTests(unittest.TestCase):
    def test_gui_task_is_declared_mutating_with_the_kinds_params(self):
        action = DEFAULT_VOCABULARY.resolve("gui_task")
        self.assertEqual(action.action_class, MUTATING)
        self.assertEqual(action.params, gd.GUI_TASK_PARAMS)
        self.assertFalse(action.requires_human_confirmation)

    def test_a_gui_task_mission_parses_under_the_envelope(self):
        mission = ms.parse_mission(
            {"id": "g-1", "author": "Treystu", "action": "gui_task",
             "params": dict(FULL_PARAMS), "epoch": ms.mission_epoch(clock=_clock)},
            allowlist=ALLOWED, now=NOW)
        self.assertEqual(mission["action"], "gui_task")
        self.assertEqual(mission["params"], FULL_PARAMS)

    def test_a_gui_task_mission_missing_a_parameter_is_refused(self):
        params = dict(FULL_PARAMS)
        del params["close_app"]
        with self.assertRaises(ms.MissionRefused) as caught:
            ms.parse_mission(
                {"id": "g-1", "author": "Treystu", "action": "gui_task",
                 "params": params, "epoch": ms.mission_epoch(clock=_clock)},
                allowlist=ALLOWED, now=NOW)
        self.assertIn("close_app", str(caught.exception))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gui-dispatch-")
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def run_task(self, params=FULL_PARAMS, **hand_kwargs):
        hand = FakeHand(self.root, **hand_kwargs)
        record = gd.run_gui_task(gd.parse_gui_task(params), hand=hand,
                                 clock=_clock)
        return record, hand

    def test_a_full_task_completes_with_every_checkpoint_bound(self):
        record, hand = self.run_task()
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        self.assertEqual(record["schema"], gd.DISCHARGE_SCHEMA)
        self.assertEqual(record["kind"], "gui_task")
        # The focus cure records its evidence check before each input
        # step, so the step list carries a "focus" entry ahead of the
        # type, save and close steps it guards; the save-as cure splits
        # the save into its open, dialog-binding, gesture and on-disk
        # verification steps.
        self.assertEqual([s["step"] for s in record["steps"]],
                         ["launch", "locate", "focus", "type", "focus",
                          "save_open", "save_dialog", "save", "save_commit",
                          "save_verify", "focus", "close"])
        self.assertTrue(all(s["ok"] for s in record["steps"]))
        self.assertEqual([s["checkpoint"] for s in record["screenshots"]],
                         list(gd.CHECKPOINTS))
        for shot in record["screenshots"]:
            with open(shot["path"], "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            self.assertEqual(shot["fingerprint"], digest)
            self.assertEqual(shot["captured_at"], NOW)
        self.assertEqual([i["kind"] for i in record["input"]],
                         ["type", "save_as", "save_commit", "close"])
        self.assertEqual(record["started_at"], NOW)
        self.assertEqual(record["finished_at"], NOW)

    def test_an_unlocatable_app_is_a_named_verdict_with_zero_input(self):
        record, hand = self.run_task(located=False)
        self.assertEqual(record["verdict"], gd.VERDICT_APP_NOT_LOCATED)
        self.assertEqual(hand.input_calls, [])
        self.assertEqual(record["input"], [])
        self.assertEqual(record["screenshots"], [])
        self.assertEqual([s["step"] for s in record["steps"]],
                         ["launch", "locate"])
        self.assertFalse(record["steps"][-1]["ok"])

    def test_an_undeclared_app_is_refused_before_any_launch(self):
        record, hand = self.run_task(dict(FULL_PARAMS, app="solitaire"))
        self.assertEqual(record["verdict"], gd.VERDICT_APP_NOT_DECLARED)
        self.assertEqual(hand.calls, [])
        self.assertEqual(record["input"], [])

    def test_a_failed_launch_is_its_own_verdict(self):
        record, hand = self.run_task(launch_detail="launcher refused")
        self.assertEqual(record["verdict"], gd.VERDICT_LAUNCH_FAILED)
        self.assertEqual(hand.input_calls, [])

    def test_a_missing_frame_at_the_first_checkpoint_stops_before_input(self):
        record, hand = self.run_task(screenshot_fail_at=1)
        self.assertEqual(record["verdict"],
                         gd.VERDICT_SCREENSHOT_UNAVAILABLE)
        self.assertEqual(hand.input_calls, [])
        self.assertEqual(record["screenshots"], [])

    def test_a_refused_type_stops_the_task_before_save_and_close(self):
        record, hand = self.run_task(type_ok=False)
        self.assertEqual(record["verdict"], gd.VERDICT_INPUT_REFUSED)
        self.assertEqual([i["kind"] for i in record["input"]], ["type"])
        self.assertFalse(record["input"][0]["ok"])
        self.assertEqual([s["checkpoint"] for s in record["screenshots"]],
                         [gd.CHECKPOINT_AFTER_OPEN])

    def test_a_failed_save_never_closes(self):
        record, hand = self.run_task(save_ok=False)
        self.assertEqual(record["verdict"], gd.VERDICT_SAVE_FAILED)
        self.assertNotIn(("close_app",), hand.calls)

    def test_a_close_that_does_not_land_is_named_not_claimed(self):
        record, hand = self.run_task(survives_close=True)
        self.assertEqual(record["verdict"], gd.VERDICT_CLOSE_UNCONFIRMED)
        self.assertEqual([s["checkpoint"] for s in record["screenshots"]],
                         list(gd.CHECKPOINTS))

    def test_a_launch_only_task_binds_only_the_open_checkpoint(self):
        record, hand = self.run_task(
            {"app": "notepad", "text": "", "save_as": None,
             "close_app": False})
        self.assertEqual(record["verdict"], gd.VERDICT_COMPLETED)
        self.assertEqual([s["checkpoint"] for s in record["screenshots"]],
                         [gd.CHECKPOINT_AFTER_OPEN])
        self.assertEqual(record["input"], [])


class OsalHandTests(unittest.TestCase):
    """The production hand, with the OS boundary faked at osal itself."""

    def setUp(self):
        self.hand = gd.OsalGuiHand()

    def test_launch_refuses_an_undeclared_app_by_name(self):
        output, detail = self.hand.launch("solitaire")
        self.assertIsNone(output)
        self.assertIn("not in the declared launch allowlist", detail)

    def test_launch_hands_the_declared_value_to_the_launcher(self):
        with mock.patch.dict(gd.APP_ALLOWLIST,
                             {"widget": {"windows": "widget.exe"}},
                             clear=True), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"), \
                mock.patch.object(gd.osal, "launch_app",
                                  return_value=({"app": "widget"}, "")) as go:
            output, detail = self.hand.launch("widget")
        self.assertEqual(output, {"app": "widget"})
        go.assert_called_once_with("widget", "widget.exe")

    def test_launch_names_a_platform_the_allowlist_does_not_declare(self):
        with mock.patch.dict(gd.APP_ALLOWLIST,
                             {"widget": {"darwin": "Widget"}}, clear=True), \
                mock.patch.object(gd.osal, "platform_name",
                                  return_value="windows"):
            output, detail = self.hand.launch("widget")
        self.assertIsNone(output)
        self.assertIn("no launch declaration for windows", detail)

    def test_locate_accepts_the_app_in_the_foreground(self):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(dict(LOCATED), "")):
            fields, detail = self.hand.locate("notepad")
        self.assertEqual(fields["foreground_app"], "Notepad")

    def test_locate_refuses_a_different_foreground_and_names_it(self):
        other = {"foreground_app": "Other", "window_title": "Elsewhere"}
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(other, "")):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNone(fields)
        self.assertIn("'Other'", detail)

    def test_locate_passes_a_describe_refusal_through(self):
        with mock.patch.object(gd.osal, "describe_screen",
                               return_value=(None, "no foreground window")):
            fields, detail = self.hand.locate("notepad")
        self.assertIsNone(fields)
        self.assertEqual(detail, "no foreground window")

    def test_open_save_dialog_sends_only_ctrl_s(self):
        sent = []

        def fake_send(kind, value=None, **kwargs):
            sent.append((kind, value))
            return True, ""

        with mock.patch.object(gd.osal, "send_input", side_effect=fake_send):
            ok, detail = self.hand.open_save_dialog()
        self.assertTrue(ok)
        self.assertEqual(sent, [("key", "ctrl+s")])

    def test_the_filename_is_typed_per_character_without_confirmation(self):
        # The save-as cure: the filename one character at a time (the
        # WinUI per-character discipline). Typing only -- the commit is
        # the separate commit_save_dialog act, because run #4 proved
        # Enter-as-commit can report ok and persist nothing.
        sent = []

        def fake_send(kind, value=None, **kwargs):
            sent.append((kind, value))
            return True, ""

        with mock.patch.object(gd.osal, "send_input", side_effect=fake_send):
            ok, detail = self.hand.type_save_filename("run-123.txt")
        self.assertTrue(ok)
        self.assertEqual(sent, [("type", ch) for ch in "run-123.txt"])

    def test_the_filename_typing_stops_at_the_first_refusal(self):
        sent = []

        def fake_send(kind, value=None, **kwargs):
            sent.append((kind, value))
            return (False, "no backend") if kind == "type" else (True, "")

        with mock.patch.object(gd.osal, "send_input", side_effect=fake_send):
            ok, detail = self.hand.type_save_filename("run-123.txt")
        self.assertFalse(ok)
        self.assertIn("'type'", detail)
        self.assertEqual(sent, [("type", "r")])

    def test_type_and_close_go_through_the_one_input_boundary(self):
        # The close path now evidences the foreground process around its
        # gesture; with no evidence available it is the gesture alone,
        # which is the case this test pins.
        with mock.patch.object(gd.osal, "foreground_window_process",
                               return_value=None), \
                mock.patch.object(gd.osal, "send_input",
                                  return_value=(True, "")) as send:
            self.assertEqual(self.hand.type_text("abc"), (True, ""))
            self.assertEqual(self.hand.close_app(), (True, ""))
        self.assertEqual(send.call_args_list,
                         [mock.call("type", value="abc"),
                          mock.call("key", value="alt+f4")])

    def test_a_screenshot_is_the_capture_machinerys_own_result(self):
        with mock.patch.object(gd.osal, "capture_screen",
                               return_value=("/frames/a.png", "")) as cap:
            self.assertEqual(self.hand.screenshot(), ("/frames/a.png", ""))
        cap.assert_called_once_with()


class RegistryTests(unittest.TestCase):
    def test_the_kind_registers_only_behind_both_gates(self):
        self.assertIn("gui_task", build_driver_registry(
            allow_write=True, launch_app=True).names())
        gated = build_driver_registry(allow_write=True, launch_app=False)
        self.assertNotIn("gui_task", gated.names())
        self.assertEqual(gated.note_for("gui_task"), LAUNCH_DISABLED_NOTE)
        self.assertNotIn("gui_task", build_driver_registry(
            allow_write=False, launch_app=True).names())

    def test_the_handler_returns_the_discharge_record_on_completion(self):
        registry = build_driver_registry(allow_write=True, launch_app=True)
        handler = registry.get("gui_task")
        record = {"verdict": gd.VERDICT_COMPLETED, "detail": "done"}
        with mock.patch.object(gd, "run_gui_task", return_value=record):
            action = DEFAULT_VOCABULARY.resolve("gui_task")
            self.assertIs(handler(action, dict(FULL_PARAMS)), record)

    def test_the_handler_refuses_with_the_verdict_named(self):
        registry = build_driver_registry(allow_write=True, launch_app=True)
        handler = registry.get("gui_task")
        record = {"verdict": gd.VERDICT_APP_NOT_LOCATED,
                  "detail": "foreground is 'Other'"}
        with mock.patch.object(gd, "run_gui_task", return_value=record):
            action = DEFAULT_VOCABULARY.resolve("gui_task")
            with self.assertRaises(ExecutorError) as caught:
                handler(action, dict(FULL_PARAMS))
        self.assertIn("gui_app_not_located", str(caught.exception))


class MissionDischargeTests(unittest.TestCase):
    """The kind rides the one claim machine: claim, execute, discharge."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gui-mission-")
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        os.makedirs(os.path.join(self.root, mx.MISSIONS_DIR), exist_ok=True)
        manifest = {"schema": mx.INBOX_SCHEMA, "repo": REPO, "private": True}
        with open(os.path.join(self.root, mx.MANIFEST_FILE), "w",
                  encoding="utf-8") as handle:
            json.dump(manifest, handle)
        self.token = mx.MissionToken(
            "secret-token-value", capabilities=mx.CAPABILITIES, repo=REPO)
        self.frames = os.path.join(self.root, "frames")
        os.makedirs(self.frames)

    def put(self, mission_id="g-1"):
        payload = {"id": mission_id, "author": "Treystu",
                   "action": "gui_task", "params": dict(FULL_PARAMS),
                   "epoch": ms.mission_epoch(clock=_clock)}
        path = os.path.join(self.root, mx.MISSIONS_DIR, mission_id + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def executor(self, hand):
        inbox = mx.MissionInbox(self.root, token=self.token)
        claims = mx.MissionClaimStore(
            os.path.join(self.root, "claims.sqlite3"))
        return mx.MissionExecutor(
            inbox, claims, allowlist=ALLOWED,
            execute=lambda mission: gd.gui_task_execute(
                mission, hand=hand, clock=_clock),
            owner="exec-1", clock=_clock)

    def test_a_gui_mission_discharges_done_with_the_record_as_evidence(self):
        self.put()
        hand = FakeHand(self.frames)
        receipts = self.executor(hand).run()
        self.assertEqual(len(receipts), 1)
        receipt = receipts[0]
        self.assertEqual(receipt["state"], mx.DONE)
        discharge = receipt["evidence"]["discharge"]
        self.assertEqual(discharge["schema"], gd.DISCHARGE_SCHEMA)
        self.assertEqual(discharge["verdict"], gd.VERDICT_COMPLETED)
        self.assertEqual([s["checkpoint"] for s in discharge["screenshots"]],
                         list(gd.CHECKPOINTS))
        filed = os.path.join(self.root, mx.RECEIPTS_DIR, "g-1.json")
        with open(filed, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["state"], mx.DONE)

    def test_an_unlocatable_app_parks_the_mission_and_names_the_verdict(self):
        self.put()
        hand = FakeHand(self.frames, located=False)
        receipts = self.executor(hand).run()
        self.assertEqual(receipts[0]["state"], mx.PARKED)
        self.assertIn("gui_app_not_located", receipts[0]["detail"])
        self.assertEqual(hand.input_calls, [])

    def test_the_adapter_refuses_a_mission_for_another_action(self):
        with self.assertRaises(ms.MissionRefused):
            gd.gui_task_execute({"action": "click", "params": {}},
                                hand=FakeHand(self.frames))


if __name__ == "__main__":
    unittest.main()
