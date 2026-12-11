"""Restart reliability: the F10 module path and the owner's composer ruling.

F10: standing-20261129-061753-315608d2 parked with
``No module named 'scripts'`` because the phase helper inherited the Task
Scheduler's cwd. The phase child now carries the runtime home on PYTHONPATH and
runs from it, so cwd can never decide which code a restart imports.

The composer ruling (#295 c.7253161952) makes a foreign draft a Branch B event,
never a park: valid text is sent as-is, anything else is relayed, cleared and
replaced with the run's continuation text.
"""
import contextlib
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from itertools import cycle as _cycle

from PIL import Image
from unittest.mock import Mock, patch

from scripts import windows_freebuff_dispatch as dispatch
from scripts import windows_freebuff_runner as runner
from scripts import windows_freebuff_watch as watch


def write_phase_send_receipt(command):
    """The phase child writes its own send receipt beside its frames (item-12).

    The runner refuses a send phase that returns success without a stamped
    receipt, so a fake child writes exactly what the real one writes:
    ``send-receipt-<thread>.json`` in its own evidence directory.
    """
    if "-Evidence" not in command or "-Thread" not in command:
        return
    evidence = Path(command[command.index("-Evidence") + 1])
    thread = command[command.index("-Thread") + 1]
    if evidence.name not in {"send", "deliver"}:
        return
    record = dispatch.send_receipt(thread=thread, pin=dispatch.live_pin(),
                                    prompt_sha256="", channel="arrow")
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"send-receipt-{thread}.json").write_text(
        json.dumps(record), encoding="utf-8")


class _FakeProcess:
    pid = 4242
    returncode = 0

    def communicate(self, timeout=None):
        return "Platform state: ok", ""


class ForeignCwdModulePathTests(unittest.TestCase):
    def test_the_runtime_home_is_first_on_the_child_module_path(self):
        env = runner.phase_child_env({})
        root = Path(runner.__file__).resolve().parent.parent
        self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], str(root))

    def test_the_dispatch_module_imports_from_a_foreign_cwd(self):
        env = runner.phase_child_env({"PYTHONPATH": ""})
        with tempfile.TemporaryDirectory() as tmp:
            probe = subprocess.run(
                [sys.executable, "-c",
                 "import importlib.util as u;"
                 "print(u.find_spec('scripts.windows_freebuff_dispatch').origin)"],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertTrue(probe.stdout.strip().endswith("windows_freebuff_dispatch.py"),
                        probe.stdout)

    def test_every_phase_child_runs_from_the_pinned_home(self):
        captured = {}

        class _Capturing(_FakeProcess):
            def __init__(self, *args, **kwargs):
                captured.update(kwargs)
                write_phase_send_receipt(args[0])

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(runner.subprocess, "Popen", _Capturing):
            runner.run_phases(Path(tmp), "9ecc3453", Mock(),
                              phases=("send",), standing=True)
        root = str(Path(runner.__file__).resolve().parent.parent)
        self.assertEqual(captured["cwd"], root)
        self.assertEqual(captured["env"]["PYTHONPATH"].split(os.pathsep)[0], root)


class ComposerRulingTests(unittest.TestCase):
    def test_text_valid_for_the_lane_is_sent_as_is(self):
        self.assertEqual(dispatch.restart_composer_action("staged", True),
                         "send-as-is")

    def test_foreign_text_is_preserved_at_a_restart(self):
        self.assertEqual(dispatch.restart_composer_action("foreign", True),
                         "preserve")

    def test_foreign_text_is_preserved_on_a_one_shot_too(self):
        self.assertEqual(dispatch.restart_composer_action("foreign", False),
                         "preserve")

    def test_the_preserve_path_is_the_only_foreign_branch(self):
        source = Path(dispatch.__file__).read_text(encoding="utf-8")
        self.assertIn('step_id="composer-foreign-preserved"', source)
        self.assertNotIn('step_id="composer-foreign-replaced"', source)
        self.assertNotIn('"clear-foreign-composer"', source)
        self.assertNotIn('step_id="foreign-staged-send-only"', source)


LAUNCH_V2 = """DISPATCH ID: LAUNCH-24-7-2026-11-28-v2 (oversight, owner's order 2026-11-28 20:14 HST). Supersedes c.7251735393.
INSTRUCTION: deliver to Lane 1 (lane-1.md), verbatim and in full, the text in the fenced block designated STEERING-24-7-LAUNCH; the block's opener is the next non-empty line after this instruction. No other fenced block anywhere is executable text.
```
STEERING-24-7-LAUNCH
Standing duty, 24/7, no human touch.
```
"""


def _owner_comment(body, cid=7251861405):
    return {"id": cid, "user": {"id": watch.OWNER_ID},
            "created_at": "2026-11-29T06:27:01Z", "body": body}


class LaunchDutyGrammarTests(unittest.TestCase):
    """G7-1: the oversight's standing duty is a claimable delivery."""

    def test_v2_parses_as_a_launch_duty_for_lane_1(self):
        now = datetime(2026, 11, 29, 9, 30, tzinfo=timezone.utc)
        parsed = watch.parse_dynamic_dispatch(_owner_comment(LAUNCH_V2), now=now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["kind"], "launch-duty")
        self.assertEqual(parsed["mode"], "custom-text")
        self.assertEqual(parsed["thread"], watch.THREAD)
        self.assertEqual(parsed["dispatch_id"], "LAUNCH-24-7-2026-11-28-v2")
        self.assertTrue(parsed["text"].startswith("STEERING-24-7-LAUNCH"))
        self.assertIn("no human touch", parsed["text"])

    def test_an_instruction_without_the_announced_fence_is_not_executable(self):
        body = "DISPATCH ID: LAUNCH-X\nINSTRUCTION: deliver to Lane 1 (lane-1.md) the block.\nEvidence below.\n```\nnot input\n```\n"
        now = datetime(2026, 11, 29, 9, 30, tzinfo=timezone.utc)
        self.assertIsNone(watch.parse_dynamic_dispatch(_owner_comment(body), now=now))

    def test_a_fence_without_an_instruction_line_is_not_a_duty(self):
        body = "DISPATCH ID: LAUNCH-X\n```\nnot input\n```\n"
        now = datetime(2026, 11, 29, 9, 30, tzinfo=timezone.utc)
        self.assertIsNone(watch.parse_dynamic_dispatch(_owner_comment(body), now=now))

    def test_another_dispatch_id_is_not_a_launch_duty(self):
        body = LAUNCH_V2.replace("DISPATCH ID: LAUNCH-24-7-2026-11-28-v2",
                                 "DISPATCH ID: COMPOSER-RULING-2026-11-28")
        now = datetime(2026, 11, 29, 9, 30, tzinfo=timezone.utc)
        self.assertIsNone(watch.parse_dynamic_dispatch(_owner_comment(body), now=now))

    def test_a_revocation_that_names_the_duty_closes_it(self):
        comments = [_owner_comment(LAUNCH_V2)] + [
            _owner_comment("REVOCATION: this revokes LAUNCH-24-7-2026-11-28-v2 by name.", 7259999999)]
        self.assertTrue(watch.launch_duty_revoked(
            comments, "LAUNCH-24-7-2026-11-28-v2", filed_at="2026-11-29T06:27:01Z"))

    def test_a_duty_never_revokes_itself(self):
        # v2's first line describes its own revocation mechanism beside its own
        # ID; the first pinned tick read that as a revocation (#844 c.7254035472).
        comments = [_owner_comment(LAUNCH_V2)]
        self.assertFalse(watch.launch_duty_revoked(
            comments, "LAUNCH-24-7-2026-11-28-v2",
            filed_at="2026-11-29T06:27:01Z", duty_id=7251861405))
        self.assertFalse(watch.launch_duty_revoked(
            comments, "LAUNCH-24-7-2026-11-28-v2", filed_at="2026-11-29T06:27:01Z"))

    def test_a_revocation_mention_mid_line_does_not_close_it(self):
        comments = [_owner_comment(LAUNCH_V2)] + [
            _owner_comment("Sweep: LAUNCH-24-7-2026-11-28-v2 was revoked, per the ruling.", 7259999998)]
        self.assertFalse(watch.launch_duty_revoked(
            comments, "LAUNCH-24-7-2026-11-28-v2", filed_at="2026-11-29T06:27:01Z"))

    def test_a_revocation_that_does_not_name_the_duty_does_not_close_it(self):
        comments = [_owner_comment(LAUNCH_V2)] + [
            _owner_comment("REVOCATION: some other duty, not this one.", 7259999999)]
        self.assertFalse(watch.launch_duty_revoked(
            comments, "LAUNCH-24-7-2026-11-28-v2", filed_at="2026-11-29T06:27:01Z"))


class LaunchNoInputRetryTests(unittest.TestCase):
    """A claim that typed nothing does not spend the duty."""

    def test_a_no_input_audit_is_not_a_delivery(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            (out / "runner.jsonl").write_text(
                '{"event": "verification", "step_id": "already-running"}\n', encoding="utf-8")
            self.assertFalse(watch._delivered(out))

    def test_a_missing_audit_is_not_treated_as_a_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(watch._delivered(Path(folder)))


class RunnerExecutesDutyTests(unittest.TestCase):
    """d1f7ce66 12:21:11Z: the lane's composer could not be cleared; the duty
    must still run, so the runner executes it and records that it did."""

    def test_a_marker_with_runner_execute_is_honoured(self):
        self.assertTrue(watch.duty_runner_executes({"runner_execute": True}))
        self.assertFalse(watch.duty_runner_executes({"armed_at": "x"}))
        self.assertFalse(watch.duty_runner_executes(None))

    def test_a_previous_deliver_failure_is_recognised_from_its_durable_record(self):
        """c49b10d8: the per-claim runner.jsonl held no result, so the scan saw
        nothing. The child's own deliver/failure.json survives rotation."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            parked = state / "attempts" / "dyn-1-abc-20261129T1252" / "deliver"
            parked.mkdir(parents=True)
            (parked / "failure.json").write_text(json.dumps({
                "reason": "deliver-when-free: the lane never painted an idle send control",
                "probes": 600, "wait_seconds": 600, "at": "2026-11-29T12:52:50+00:00"}),
                encoding="utf-8")
            self.assertTrue(watch.delivery_already_failed(state / "dyn-1-abc", state, "dyn-1-abc"))
            self.assertFalse(watch.delivery_already_failed(state / "dyn-2", state, "dyn-2"))

    def test_a_per_claim_runner_log_alone_never_arms_the_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            parked = state / "attempts" / "dyn-1-abc-20261129T1303"
            parked.mkdir(parents=True)
            (parked / "runner.jsonl").write_text(
                '{"kind":"result","state":"parked: deliver: BLOCKED"}\n', encoding="utf-8")
            self.assertFalse(watch.delivery_already_failed(state / "dyn-1-abc", state, "dyn-1-abc"))

    def test_the_park_step_arms_the_runner_in_the_same_step(self):
        """c49b10d8 13:23:50Z: the timeout parked without a marker, so the next
        claim watched the lane again. Arming happens where the park happens."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                armed = watch.arm_runner_execute(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver: the lane never painted an idle send control")
            on_disk = json.loads((state / "retry-dyn-1-abc.json").read_text(encoding="utf-8"))
            self.assertTrue(watch.duty_runner_executes(armed))
            self.assertTrue(on_disk["runner_execute"])
            self.assertIn("idle send control", on_disk["last_error"])

    def test_a_spent_duty_is_not_claimed_again_even_with_an_armed_retry(self):
        """79a6ae22 14:47:13-14:47:44Z: the armed retry kept the executed duty
        claimable, so eight claims each re-ran it and posted a LAUNCH RESULT."""
        known = {"retry-dyn-1-abc.json",
                 "parked-dyn-1-abc-2026-11-29T144713Z.json"}
        self.assertTrue(watch.claim_settled(known, "dyn-1-abc"))
        self.assertFalse(watch.claim_settled({"retry-dyn-1-abc.json"}, "dyn-1-abc"))

    def test_the_execution_record_names_the_instruction_and_the_sha_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            record = watch.execute_duty_in_runner(
                out, 7251861405, "315608d2", "STEERING-24-7-LAUNCH\nStanding duty.",
                "BLOCKED: clear-foreign-composer: executor failed")
            written = json.loads((out / "runner-executed.json").read_text(encoding="utf-8"))
            self.assertEqual(written["executor"], "runner")
            self.assertEqual(written["instruction_sha256"], record["instruction_sha256"])
            self.assertIn("clear-foreign-composer", written["reason"])


class DutyDischargeTests(unittest.TestCase):
    """#295 c.7258946387: v3 was claimed in 9 s, runner-executed at 06:07, and
    the lane stopped minutes later with nothing armed. A duty is discharged by
    delivery to its lane or by a named failure — never by the runner."""

    def test_runner_execution_re_arms_instead_of_spending_the_duty(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "retry-dyn-1-abc.json").write_text("{\"runner_execute\": true}", encoding="utf-8")
            with patch.object(watch, "checkpoint"):
                rearmed = watch.rearm_duty(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver: the lane never painted an idle send control",
                    executed_at="2026-11-29T06:07:00Z", claim="claim-dyn-1-abc.json")
            on_disk = json.loads((state / "rearm-dyn-1-abc.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk["state"], "re-armed")
            self.assertEqual(on_disk["awaiting"], "lane-stop")
            self.assertTrue(on_disk["delivery_pending"])
            self.assertEqual(on_disk["runner_executed_at"], "2026-11-29T06:07:00Z")
            self.assertFalse((state / "retry-dyn-1-abc.json").exists())
            self.assertEqual(rearmed["dispatch"], 7)
            self.assertFalse(watch.claim_settled({"rearm-dyn-1-abc.json"}, "dyn-1-abc"))

    def test_a_re_armed_duty_is_discharged_by_verified_delivery(self):
        known = {"rearm-dyn-1-abc.json",
                 "delivered-dyn-1-abc-2026-11-29T15:00:00Z.json"}
        self.assertTrue(watch.claim_settled(known, "dyn-1-abc"))
        self.assertTrue(watch.duty_discharged(known, "dyn-1-abc"))
        self.assertTrue(watch.duty_discharged({"failure-dyn-1-abc-1.json"}, "dyn-1-abc"))
        self.assertFalse(watch.duty_discharged({"delivered-dyn-2-x.json"}, "dyn-1-abc"))

    def test_a_boundary_hold_never_arms_the_runner(self):
        """The held duty stays owed to the lane; the fallback is for a lane that
        cannot be read, never for one that was simply still working."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "retry-dyn-1-abc.json").write_text("{\"runner_execute\": true}", encoding="utf-8")
            with patch.object(watch, "checkpoint"):
                held = watch.rearm_duty(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver-when-free: the lane was still mid-turn at the turn boundary",
                    claim="claim-dyn-1-abc.json", state="held")
            self.assertEqual(held["state"], "held")
            self.assertFalse(watch.duty_runner_executes(held))
            self.assertFalse((state / "retry-dyn-1-abc.json").exists())
            self.assertFalse(watch.claim_settled({"rearm-dyn-1-abc.json"}, "dyn-1-abc"))

    def test_the_send_paths_already_running_block_is_a_hold_not_a_failure(self):
        """Measured a2170461 17:47:15Z: the v3 duty was claimed cold and the send
        path answered 'the requested session is already running; no restart
        input' 33 s later, which parked it. That message IS the mid-turn case."""
        self.assertIn("already running",
                      "deliver: BLOCKED: the requested session is already running; "
                      "no restart input")
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                held = watch.rearm_duty(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver: BLOCKED: the requested session is already running; "
                    "no restart input", claim="claim-dyn-1-abc.json", state="held")
            self.assertEqual(held["state"], "held")
            self.assertFalse(watch.duty_runner_executes(held))

    def test_a_second_runner_execution_needs_a_failure_after_the_last_one(self):
        """Otherwise the old failure keeps re-authorising executions and the
        79a6ae22 re-claim storm returns at a slower cadence."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            item = "dyn-1-abc"
            old = state / "attempts" / f"{item}-20261129T060000" / "deliver"
            old.mkdir(parents=True)
            (old / "failure.json").write_text(json.dumps({
                "reason": "deliver-when-free: idle control never painted",
                "at": "2026-11-29T06:00:00+00:00"}), encoding="utf-8")
            self.assertFalse(watch.delivery_already_failed(
                state / item, state, item, since="2026-11-29T06:07:00Z"))
            self.assertTrue(watch.delivery_already_failed(
                state / item, state, item, since="2026-11-29T05:00:00Z"))
            fresh = state / "attempts" / f"{item}-20261129T071500" / "deliver"
            fresh.mkdir(parents=True)
            (fresh / "failure.json").write_text(json.dumps({
                "reason": "deliver-when-free: idle control never painted",
                "at": "2026-11-29T07:15:00+00:00"}), encoding="utf-8")
            self.assertTrue(watch.delivery_already_failed(
                state / item, state, item, since="2026-11-29T07:00:00Z"))


class DutyHoldTests(unittest.TestCase):
    """#295 item 4: a held duty reaches a TERMINAL held state.

    Measured on #844 2026-11-29 17:48-18:14Z: the hold was re-claimed and
    re-filed 6-9 times a minute for 26 minutes, and the only thing that stopped
    it was oversight's revocation at 18:14:42Z. Two causes, both cured here: the
    watch could not see its own receipts in the at-most-once check, and a hold
    left no record that it had already been spoken for.
    """

    def test_a_repeated_hold_files_once_and_claims_nothing_after(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                _first, filed = watch.hold_duty(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver: the requested session is already running",
                    fingerprint="turn:already running", claim="claim-dyn-1-abc.json")
                again, refiled = watch.hold_duty(
                    state, "dyn-1-abc", 7, "315608d2",
                    "deliver: the requested session is already running",
                    fingerprint="turn:already running", claim="claim-dyn-1-abc.json")
            self.assertTrue(filed)
            self.assertFalse(refiled)
            self.assertEqual(again["observed"], 2)
            self.assertEqual(watch.duty_hold(state, "dyn-1-abc")["state"], "held")
            self.assertFalse((state / "claim-dyn-1-abc.json").exists())

    def test_a_changed_cause_is_a_new_filing(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                watch.hold_duty(state, "dyn-1-abc", 7, "315608d2", "no session",
                                fingerprint="bind:no session of record")
                _record, filed = watch.hold_duty(
                    state, "dyn-1-abc", 7, "315608d2", "already running",
                    fingerprint="turn:already running")
            self.assertTrue(filed)
            self.assertEqual(watch.duty_hold(state, "dyn-1-abc")["fingerprint"],
                             "turn:already running")

    def test_a_lane_stop_releases_only_that_lanes_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                watch.hold_duty(state, "dyn-1-abc", 7, "315608d2", "mid-turn",
                                fingerprint="turn:already running")
                watch.hold_duty(state, "dyn-2-xyz", 8, "9ecc3453", "mid-turn",
                                fingerprint="turn:already running")
            self.assertEqual(watch.clear_lane_holds(state, "315608d2"), ["dyn-1-abc"])
            self.assertFalse(watch.duty_hold(state, "dyn-1-abc"))
            self.assertTrue(watch.duty_hold(state, "dyn-2-xyz"))

    def test_releasing_a_hold_makes_the_duty_claimable_again(self):
        """The hold is terminal, not final: a stop or a rotation re-opens it."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "checkpoint"):
                watch.hold_duty(state, "dyn-1-abc", 7, "315608d2", "mid-turn",
                                fingerprint="turn:already running")
            self.assertEqual(watch.clear_duty_hold(state, "dyn-1-abc"), True)
            self.assertTrue(watch.duty_rearmed(state, "dyn-1-abc"))
            self.assertFalse(watch.claim_settled({"rearm-dyn-1-abc.json"}, "dyn-1-abc"))

    def test_the_at_most_once_check_sees_the_watchs_own_receipts(self):
        comments = [{"body": "Vision watch ack #7259935099 / `315608d2`: claimed "
                             "2026-11-29T17:48:01Z (filed 2026-11-29T17:45:02Z); "
                             "executing now."},
                    {"body": "Vision watch result #7259935099 / `315608d2`: held: no "
                             "session of record could be verified for this lane."}]
        self.assertTrue(watch.filed_on_issue(comments, 7259935099))

    def test_a_deferral_receipt_does_not_close_the_duty(self):
        comments = [{"body": "Vision watch result #7259935099 / `315608d2`: held."}]
        self.assertFalse(watch.filed_on_issue(comments, 7259935099, retry=True))

    def test_session_of_record_survives_a_lost_registry_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session-registry.json"
            path.with_suffix(".jsonl").write_text(
                json.dumps({"lane": "30cf9748", "uuid": "30cf9748-cf02-4a43-8639-76d5d4d02d3e",
                            "source": "local-storage-first-binding", "recorded_at":
                            "2026-11-29T17:46:41Z"}) + "\n", encoding="utf-8")
            with patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(path)}):
                record = watch.session_of_record("30cf9748")
            self.assertEqual(record["uuid"], "30cf9748-cf02-4a43-8639-76d5d4d02d3e")


class DischargedPendingTests(unittest.TestCase):
    """#882 Codex review c.4732347838: a delivered duty is not still owed.

    The delivery writes a delivered-* receipt and leaves the re-arm marker in
    place, so a scan that counted every marker kept the lane eligible for a
    liveness restart on work that was already finished.
    """

    def test_a_delivered_duty_no_longer_marks_its_lane_as_owed(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "rearm-dyn-1-abc.json").write_text(
                json.dumps({"thread": "315608d2", "state": "re-armed"}), encoding="utf-8")
            self.assertEqual(watch.duty_lanes_pending(state), {"315608d2": 1})
            (state / "delivered-dyn-1-abc-20261129T220000Z.json").write_text(
                "{}", encoding="utf-8")
            self.assertEqual(watch.duty_lanes_pending(state), {})

    def test_a_named_failure_also_spends_the_duty(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "rearm-dyn-1-abc.json").write_text(
                json.dumps({"thread": "315608d2"}), encoding="utf-8")
            (state / "failure-dyn-1-abc-1.json").write_text("{}", encoding="utf-8")
            self.assertEqual(watch.duty_lanes_pending(state), {})

    def test_an_owed_duty_on_another_lane_is_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "rearm-dyn-1-abc.json").write_text(
                json.dumps({"thread": "315608d2"}), encoding="utf-8")
            (state / "delivered-dyn-2-xyz-20261129T220000Z.json").write_text(
                "{}", encoding="utf-8")
            (state / "rearm-dyn-2-xyz.json").write_text(
                json.dumps({"thread": "9ecc3453"}), encoding="utf-8")
            self.assertEqual(watch.duty_lanes_pending(state), {"315608d2": 1})
class SleepGuardTests(unittest.TestCase):
    """E1/E4 (#295 c.7251869349): a wait over 30 s in a turn fails by name.

    E4 asked for the interception surface to be verified before it was built. On
    this host a shim at the head of PATH intercepts `sleep` from a fresh shell,
    and ~/bin precedes /usr/bin, so the surface binds. The shim is a pass-through
    unless the lane guard is set, so the owner's shells are untouched.
    """

    def _guard(self):
        return Path(watch.__file__).resolve().parent / "windows_sleep_guard.sh"

    @unittest.skipUnless(shutil.which("sh"), "the shim is a POSIX shell script")
    def test_the_guard_caps_and_records_an_over_long_wait(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "sleep-violations.jsonl"
            env = dict(os.environ, HARNESS_LANE_SLEEP_GUARD="1",
                       HARNESS_SLEEP_CAP="1", HARNESS_SLEEP_VIOLATIONS=str(marker))
            started = time.monotonic()
            done = subprocess.run(["sh", str(self._guard()), "5"], env=env, timeout=20)
            elapsed = time.monotonic() - started
            self.assertEqual(done.returncode, 0)
            self.assertLess(elapsed, 5, "the requested 5 s was not capped")
            record = json.loads(marker.read_text(encoding="utf-8").strip())
            self.assertEqual(record["requested"], 5)
            self.assertEqual(record["capped"], 1)

    @unittest.skipUnless(shutil.which("sh"), "the shim is a POSIX shell script")
    def test_the_guard_is_a_pass_through_outside_a_lane(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "sleep-violations.jsonl"
            env = dict(os.environ, HARNESS_SLEEP_VIOLATIONS=str(marker))
            env.pop("HARNESS_LANE_SLEEP_GUARD", None)
            done = subprocess.run(["sh", str(self._guard()), "0"], env=env, timeout=20)
            self.assertEqual(done.returncode, 0)
            self.assertFalse(marker.exists())

    def test_a_violation_is_filed_once_not_every_tick(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "harness-freebuff-runner").mkdir()
            (root / "harness-freebuff-runner" / "sleep-violations.jsonl").write_text(
                json.dumps({"at": "2026-11-29T21:00:00Z", "requested": 180,
                            "capped": 30, "form": "seconds"}) + "\n", encoding="utf-8")
            known = set()
            with patch.dict(os.environ, {"LOCALAPPDATA": str(root)}), \
                    patch.object(watch, "checkpoint"), \
                    patch.object(watch, "issue_comment") as comment:
                first = watch.poll_sleep_violations(known)
                again = watch.poll_sleep_violations(known)
            self.assertEqual(first, 1)
            self.assertEqual(again, 0)
            self.assertEqual(comment.call_count, 1)
            self.assertIn("180", comment.call_args.args[0])


class SessionOfRecordTests(unittest.TestCase):
    def test_a_verified_session_binds_on_the_happy_path(self):
        """The stored session and the live one agree: bind it, do not hold.

        Measured on f561ddc6 at 21:56:41Z: live and recorded were identical and
        bind still answered "no session of record could be verified", because the
        verified case had no branch and fell through to the final return.
        """
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"):
            with patch.object(watch, "lookup_local_session_uuid",
                              return_value="aaaa1111-2222-3333-4444-555566667777"):
                watch.bind_duty_session("315608d2", dispatch=7)
                bound, detail = watch.bind_duty_session("315608d2", dispatch=8)
            self.assertEqual(bound, "aaaa1111-2222-3333-4444-555566667777")
            self.assertIn("re-verified", detail)

    """#295 item 4: v2 executed against the retired session 315608d2 because a
    lane's identity was a static map. The registry is written from the app's own
    evidence and re-verified at every claim."""

    def _registry(self, folder):
        return patch.dict(os.environ, {"HARNESS_SESSION_REGISTRY": str(Path(folder) / "reg.json")})

    def test_a_retired_session_is_refused_at_bind_time(self):
        """A7: the app's store still reports the retired session after a rebind.

        The registry alone would re-adopt it - the on-disk record for Lane 1
        still named 315608d2 when the row moved to 30cf9748 - so the bind asks
        the retirement table before any branch writes and refuses on either
        piece of evidence.
        """
        retired = "315608d2-1531-456b-918a-f7e97db56496"
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "lookup_local_session_uuid", return_value=retired):
            bound, detail = watch.bind_duty_session("30cf9748", dispatch=7)
            self.assertEqual(bound, "")
            self.assertIn("retired session 315608d2", detail)
            self.assertIn("30cf9748", detail)
            # A refused id is not a binding: nothing was recorded.
            self.assertEqual(watch.session_of_record("30cf9748"), {})

    def test_a_retired_session_of_record_is_refused_when_storage_is_unreadable(self):
        retired = "315608d2-1531-456b-918a-f7e97db56496"
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"):
            (Path(folder) / "reg.json").write_text(
                json.dumps({"30cf9748": {"uuid": retired}}), encoding="utf-8")
            with patch.object(watch, "lookup_local_session_uuid", return_value=None):
                bound, detail = watch.bind_duty_session("30cf9748", dispatch=7)
            self.assertEqual(bound, "")
            self.assertIn("retired session 315608d2", detail)

    def test_the_first_binding_is_recorded_from_local_evidence(self):
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "lookup_local_session_uuid",
                             return_value="aaaa1111-2222-3333-4444-555566667777"):
            bound, detail = watch.bind_duty_session("315608d2", dispatch=7)
            self.assertEqual(bound, "aaaa1111-2222-3333-4444-555566667777")
            self.assertIn("local evidence", detail)
            self.assertEqual(watch.session_of_record("315608d2")["uuid"], bound)
            self.assertEqual(watch.session_of_record("315608d2")["source"],
                             "local-storage-first-binding")

    def test_a_rotated_session_holds_the_duty_instead_of_binding_it(self):
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"):
            with patch.object(watch, "lookup_local_session_uuid",
                              return_value="aaaa1111-2222-3333-4444-555566667777"):
                watch.bind_duty_session("315608d2", dispatch=7)
            with patch.object(watch, "lookup_local_session_uuid",
                              return_value="bbbb9999-2222-3333-4444-555566667777"):
                bound, detail = watch.bind_duty_session("315608d2", dispatch=8)
            self.assertEqual(bound, "")
            self.assertIn("rotated", detail)
            self.assertIn("aaaa1111 -> bbbb9999", detail)
            self.assertEqual(watch.session_of_record("315608d2")["uuid"][:8], "bbbb9999")

    def test_a_stable_session_binds_from_the_registry_when_storage_is_unreadable(self):
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"):
            with patch.object(watch, "lookup_local_session_uuid",
                              return_value="aaaa1111-2222-3333-4444-555566667777"):
                watch.bind_duty_session("315608d2", dispatch=7)
            with patch.object(watch, "lookup_local_session_uuid", return_value=None):
                bound, detail = watch.bind_duty_session("315608d2", dispatch=8)
            self.assertEqual(bound[:8], "aaaa1111")
            self.assertIn("registry", detail)

    def test_no_session_evidence_anywhere_is_a_first_binding_not_a_hold(self):
        """Item 12 step 1 (#295): an unknown lane resolves, it does not deadlock.

        Lane 2 ``9ecc3453`` held with "no session of record" while it was open
        and running (2026-11-30 08:16Z) because the watch demanded a UUID it had
        no way to prove. Nothing is bound here, so nothing is guessed: the
        claim proceeds and the dispatch - the only component that can prove the
        open session - records the UUID the next claim resolves.
        """
        with tempfile.TemporaryDirectory() as folder, self._registry(folder), \
                patch.object(watch, "checkpoint"), \
                patch.object(watch, "lookup_local_session_uuid", return_value=None):
            bound, detail = watch.bind_duty_session("315608d2", dispatch=7)
            self.assertEqual(bound, "")
            self.assertTrue(detail.startswith("unbound-first-binding"), detail)
            self.assertNotIn("no session of record", detail)


class LaneLivenessRestartTests(unittest.TestCase):
    """#295 item 3: repo stillness is not lane liveness. A stopped lane with a
    duty still owed restarts in place, with no dispatch filed."""

    def setUp(self):
        # A test is its own tick. The watch pins TICK_STARTED at module import,
        # so in a full discovery run the operator's envelope (1020 s here) is
        # spent before these claim tests reach a unit and every claim defers:
        # measured 2026-12-09 at b1aacf53, 12 red. Rebasing the clock keeps the
        # admission rules themselves under test in
        # tests/test_tick_envelope_admission.py, which sets its own start.
        tick_started = patch.object(watch, "TICK_STARTED", time.monotonic())
        tick_marks = patch.object(watch, "TICK_STEP_MARKS", [])
        self.addCleanup(tick_started.stop)
        self.addCleanup(tick_marks.stop)
        tick_started.start()
        tick_marks.start()

    def test_pending_duties_are_counted_per_lane_from_durable_markers(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "rearm-dyn-1-abc.json").write_text(
                json.dumps({"thread": "315608d2"}), encoding="utf-8")
            (state / "retry-dyn-2-def.json").write_text(
                json.dumps({"thread": "315608d2"}), encoding="utf-8")
            (state / "retry-dyn-3-ghi.json").write_text(
                json.dumps({"thread": "9ecc3453"}), encoding="utf-8")
            (state / "parked-dyn-4-jkl-x.json").write_text("{}", encoding="utf-8")
            self.assertEqual(watch.duty_lanes_pending(state),
                             {"315608d2": 2, "9ecc3453": 1})

    def test_an_unreadable_composer_is_never_a_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(watch, "run_phases", side_effect=RuntimeError("no window")):
                self.assertEqual(watch.lane_liveness("315608d2", state)["state"],
                                 "unreadable")

    def test_a_stopped_lane_with_a_duty_fires_the_standing_restart_and_names_it(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "rearm-dyn-1-abc.json").write_text(
                json.dumps({"thread": "315608d2"}), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": folder}), \
                    patch.object(watch, "duty_lanes_pending", return_value={"315608d2": 1}), \
                    patch.object(watch, "lane_liveness", return_value={"state": "idle"}), \
                    patch.object(watch, "require_driver_runtime"), \
                    patch.object(watch, "desktop_idle", return_value=True), \
                    patch.object(watch, "foreground_blocker", return_value=None), \
                    patch.object(watch, "guard_approval"), \
                    patch.object(watch, "execute", return_value=True) as fired, \
                    patch.object(watch, "heartbeat") as beat, \
                    patch.object(watch, "checkpoint"), \
                    patch.object(watch, "_monitor_enabled", return_value=False), \
                    patch.object(watch, "pause_requested", return_value=False), \
                    patch.object(watch, "current_evidence", return_value={}):
                outcome = watch.poll_lane_liveness_restarts(
                    set(), control={"enabled": True, "watched_lanes": ["315608d2"]})
            self.assertTrue(outcome)
            fired.assert_called_once()
            self.assertEqual(fired.call_args[0][2]["thread"], "315608d2")
            self.assertTrue(fired.call_args[0][2]["skip_pre_ack"])
            message = beat.call_args[0][1]
            self.assertIn("standing restart fired", message)
            self.assertIn("315608d2", message)
            self.assertIn("no dispatch filed", message)

    def test_a_running_lane_never_restarts(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"LOCALAPPDATA": folder}), \
                    patch.object(watch, "duty_lanes_pending", return_value={"315608d2": 1}), \
                    patch.object(watch, "lane_liveness", return_value={"state": "running"}), \
                    patch.object(watch, "pause_requested", return_value=False), \
                    patch.object(watch, "_monitor_enabled", return_value=False), \
                    patch.object(watch, "execute") as fired:
                self.assertFalse(watch.poll_lane_liveness_restarts(
                    set(), control={"enabled": True, "watched_lanes": ["315608d2"]}))
            fired.assert_not_called()


class CrossModuleImportTests(unittest.TestCase):
    def test_every_name_dispatch_imports_from_the_watch_exists(self):
        """b8601c27 11:49:11Z: 'cannot import name ISSUE' killed a delivery."""
        import re
        source = Path(dispatch.__file__).read_text(encoding="utf-8")
        for group in re.findall(r"from \.windows_freebuff_watch import ([^\n]+)", source):
            for name in group.replace("(", "").replace(")", "").split(","):
                name = name.strip()
                if name:
                    self.assertTrue(hasattr(watch, name), f"watch has no {name}")


class StaleAttemptTests(unittest.TestCase):
    def test_a_dead_claims_evidence_is_parked_before_the_next_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            out = state / "dyn-1-abc"
            (out / "deliver").mkdir(parents=True)
            (out / "runner.jsonl").write_text("{}\n", encoding="utf-8")
            parked = watch.stale_attempt(out, state, "dyn-1-abc")
            self.assertIsNotNone(parked)
            self.assertFalse(out.exists())
            self.assertTrue((parked / "runner.jsonl").exists())

    def test_a_clean_item_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            out = state / "dyn-2-abc"
            self.assertIsNone(watch.stale_attempt(out, state, "dyn-2-abc"))


class RetryReadyTests(unittest.TestCase):
    def test_a_watch_only_attempt_goes_straight_back_to_watching(self):
        self.assertTrue(watch.retry_ready({"armed_at": "2026-11-29T11:00:00Z", "ready": True}))

    def test_a_fresh_marker_still_honours_the_cooldown(self):
        now = watch._utc_stamp(datetime.now(timezone.utc))
        self.assertFalse(watch.retry_ready({"armed_at": now}))

    def test_an_old_marker_is_ready(self):
        self.assertTrue(watch.retry_ready({"armed_at": "2026-11-29T00:00:00Z"}))


class AttemptRotationNamingTests(unittest.TestCase):
    """A parked attempt is named by the rotation, never by the attempt it holds.

    Measured 2026-11-30: ``attempts/dyn-7263199512-315608d2-2026-11-30T082522Z``
    holds a ``runner.jsonl`` whose first record is ``02:04:44Z``, which reads as
    six-hour-stale evidence. It is not: ``_rotate_attempt`` renames the previous
    claim's dispatch directory aside at rotation time (the 08:25:22Z claim), so
    the directory name is *when the park happened* and the bytes are the older
    attempt underneath it. This test pins that meaning so the name is never
    read back as the attempt's own time.
    """

    def test_the_parked_name_is_the_rotation_stamp_and_the_bytes_are_the_old_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            out = state / "dyn-1-a"
            out.mkdir(parents=True)
            record = '{"at":"2026-11-30T02:04:44Z","kind":"claim"}\n'
            (out / "runner.jsonl").write_text(record, encoding="utf-8")
            parked = watch._rotate_attempt(out, state, "dyn-1-a")
            self.assertIsNotNone(parked)
            self.assertEqual(parked.parent, state / "attempts")
            self.assertFalse(out.exists())
            self.assertEqual((parked / "runner.jsonl").read_text(encoding="utf-8"), record)
            stamp = parked.name[len("dyn-1-a-"):]
            self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{6}Z$")
            self.assertNotIn("020444", stamp)


class DutyPhasesTests(unittest.TestCase):
    def test_a_launch_duty_runs_only_the_queue_until_free_phase(self):
        self.assertEqual(watch.duty_phases({"kind": "launch-duty"}), ("deliver",))

    def test_an_ordinary_restart_keeps_the_default_phases(self):
        self.assertIsNone(watch.duty_phases({"kind": "restart"}))


class PinRefreshTests(unittest.TestCase):
    """The tick that began on c49b10d8 kept executing that home while its 600 s
    claims held watch.lock, so a home installed afterwards only took effect
    when the process was killed by hand. A tick re-reads the pin instead."""

    def setUp(self):
        # Pin refresh tests start without an active duty. Exercise the real
        # deploy-frozen check against a fresh store rather than leases from
        # another unit; PinFreezeTests covers the foreign-lease refusal.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fixture_store = watch.driver_state_store.Store(
            root=Path(tmp.name) / "state", sha="0" * 40)
        claim_store = patch.object(watch, "_claim_store", return_value=fixture_store)
        self.addCleanup(claim_store.stop)
        claim_store.start()

    def _homes(self, folder, *shas):
        homes = Path(folder) / "runtime"
        for sha in shas:
            (homes / sha[:12]).mkdir(parents=True, exist_ok=True)
        return homes

    def _pin_patches(self, folder, homes, sha, verified):
        stack = contextlib.ExitStack()
        stack.enter_context(patch.dict(
            os.environ, {"HARNESS_DRIVER_RUNTIME_ROOT": str(homes / ("a" * 40)[:12])}))
        stack.enter_context(patch.object(watch, "_driver_checkout", return_value=Path(folder)))
        stack.enter_context(patch.object(watch, "_checkout_head", return_value=sha))
        stack.enter_context(patch.object(
            watch, "_head_reachable_from_origin_main", return_value=True))
        stack.enter_context(patch.object(
            watch.driver_runtime_home, "read_pin", return_value={"sha": sha}))
        stack.enter_context(patch.object(
            watch.driver_runtime_home, "verify", return_value=verified))
        # Step 5: the adoption seam also runs the tree-hash gate; these
        # tests mock the pin boundary, so the gate's answer is mocked too
        # (the gate itself is pinned by tests/test_driver_core_tree_hash.py).
        stack.enter_context(patch.object(
            watch.driver_runtime_home, "verify_tree_hash",
            return_value={"ok": True, "defect": "", "pin": sha,
                          "expected": "e" * 64, "computed": "e" * 64,
                          "differing_files": [], "detail": "matches the pin"}))
        return stack

    def test_a_newly_installed_home_is_adopted_without_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            old_sha, new_sha = "a" * 40, "b" * 40
            homes = self._homes(folder, old_sha, new_sha)
            with self._pin_patches(folder, homes, new_sha, (True, "")):
                old, new, adopted = watch.refresh_runtime_pin(force=True)
                self.assertEqual(Path(old).name, old_sha[:12])
                self.assertEqual(str(new), str(homes / new_sha[:12]))
                self.assertEqual(adopted, new_sha[:12])
                self.assertEqual(os.environ["HARNESS_DRIVER_RUNTIME_ROOT"],
                                 str(homes / new_sha[:12]))
            log = (Path(folder) / "pin-refresh.log").read_text(encoding="utf-8")
            self.assertIn("adopted " + new_sha[:12], log)

    def test_an_unverified_home_is_never_adopted(self):
        with tempfile.TemporaryDirectory() as folder:
            old_sha, new_sha = "a" * 40, "b" * 40
            homes = self._homes(folder, old_sha, new_sha)
            with self._pin_patches(folder, homes, new_sha, (False, "drift")):
                old, new, adopted = watch.refresh_runtime_pin(force=True)
                self.assertEqual(str(old), str(new))
                self.assertEqual(adopted, "")

    def test_the_same_pin_is_not_re_adopted(self):
        with tempfile.TemporaryDirectory() as folder:
            sha = "a" * 40
            homes = self._homes(folder, sha)
            with self._pin_patches(folder, homes, sha, (True, "")):
                old, new, adopted = watch.refresh_runtime_pin(force=True)
                self.assertEqual(str(old), str(new))
                self.assertEqual(adopted, "")

    def test_an_unmerged_head_is_refused_by_name_and_never_adopted(self):
        """R13 (#295): the checkout was left on `aa7c3ada` and adoption pinned
        that unmerged commit for ~18 minutes. A verified home is not enough: the
        commit must be on origin/main, and the refusal names itself."""
        with tempfile.TemporaryDirectory() as folder:
            old_sha, new_sha = "a" * 40, "b" * 40
            homes = self._homes(folder, old_sha, new_sha)
            with self._pin_patches(folder, homes, new_sha, (True, "")):
                with patch.object(watch, "_head_reachable_from_origin_main",
                                  return_value=False):
                    old, new, adopted = watch.refresh_runtime_pin(force=True)
                self.assertEqual(str(old), str(new))
                self.assertEqual(adopted, "")
                self.assertNotEqual(os.environ["HARNESS_DRIVER_RUNTIME_ROOT"],
                                    str(homes / new_sha[:12]))
            log = (Path(folder) / "pin-refresh.log").read_text(encoding="utf-8")
            self.assertIn("refused " + new_sha[:12], log)
            self.assertIn("not reachable from origin/main", log)

    def test_reachability_is_read_from_git_not_assumed(self):
        """The gate is `git merge-base --is-ancestor`, so a merged pin adopts
        and an unmerged HEAD does not, on a real repository."""
        import shutil
        import subprocess

        if shutil.which("git") is None:
            self.skipTest("deps: git is required to read reachability")
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "checkout"
            repo.mkdir()

            def git(*args):
                return subprocess.run(["git", "-C", str(repo), *args], check=True,
                                      capture_output=True, text=True).stdout.strip()

            git("init", "-q")
            identity = ("-c", "user.email=ci@example.invalid", "-c", "user.name=ci")
            git(*identity, "commit", "-q", "--allow-empty", "-m", "merged")
            merged = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/origin/main", merged)
            git(*identity, "commit", "-q", "--allow-empty", "-m", "unmerged")
            unmerged = git("rev-parse", "HEAD")
            self.assertTrue(watch._head_reachable_from_origin_main(repo, merged))
            # The re-test after the targeted fetch also fails: a temp repo has
            # no reachable remote, so the unmerged commit stays refused.
            self.assertFalse(watch._head_reachable_from_origin_main(repo, unmerged))


class DeliverWhenFreeTests(unittest.TestCase):
    """A delivery is gated on a surface the phase actually verified.

    The old class asserted a send on two frames without the running cue; a
    repaint gap satisfies that, and it is how the 00:55:16Z and 01:00:42Z
    attempts reached clear-foreign-composer inside a live turn. The detailed
    regression lives in tests/test_surface_preflight.py.
    """

    def _instance(self, folder):
        instance = object.__new__(dispatch.Dispatch)
        instance.audit = Mock()
        instance.output = Path(folder)
        from PIL import Image
        blank = Image.new("RGB", (1800, 1131), (252, 250, 248))
        instance.frame = lambda step: blank
        # The own-draft probe reads an empty input band: nothing of this
        # dispatch's is in the editor on these fixtures.
        instance.input_text_region = lambda frame, step="composer-input": (630, 900, 1265, 1010)
        instance.read_lines = Mock(return_value=[])
        return instance

    def test_a_mid_turn_surface_never_prepares_or_sends(self):
        """Waiting for the boundary never becomes permission to send unverified."""
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder)
            instance.measure_surface = lambda frame: {
                "control": "running", "warm": 1231, "composer": "empty",
                "text": "", "pane": [], "row_sha256": "row"}
            instance.prepare_draft = Mock(side_effect=AssertionError("sent mid-turn"))
            instance.send_draft = Mock(side_effect=AssertionError("sent mid-turn"))
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.deliver_when_free(wait_seconds=0.05, poll=0)
            self.assertEqual(caught.exception.check, "lane-in-turn")
            instance.prepare_draft.assert_not_called()
            instance.send_draft.assert_not_called()

    def test_the_deliver_window_is_the_boundary_wait(self):
        """#844 c.7267614626: the window, not the 20 s probe budget, is clamped.

        The clamp to `UI_PROBE_BUDGET_SECONDS` is what left every attempt at
        `probes: 1`, `budget_seconds: 20.0`: the one channel that can reach a
        turn boundary made a single 3 s read.
        """
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder)
            seen = {}
            instance.surface_preflight = lambda **kwargs: seen.update(kwargs)
            instance.prepare_draft = Mock()
            instance.send_draft = Mock()
            instance.deliver_when_free(wait_seconds=900, poll=0)
            self.assertEqual(seen["budget"], dispatch.DELIVER_BOUNDARY_SECONDS)
            self.assertTrue(seen["await_boundary"])

    def test_a_stability_fault_is_still_bounded_and_named(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder)
            instance.measure_surface = lambda frame: {
                "control": "arrow", "warm": 219, "composer": "empty",
                "text": "", "pane": [], "row_sha256": "changes"}
            a = Image.new("RGB", (1800, 1131), (252, 250, 248))
            b = a.copy()
            b.putpixel((700, 1000), (0, 0, 0))
            frames = _cycle([a, b])
            instance.frame = lambda step: next(frames)
            with self.assertRaises(dispatch.UIUnreadable) as caught:
                instance.deliver_when_free(wait_seconds=0.05, poll=0)
            self.assertLessEqual(caught.exception.budget, dispatch.DELIVER_BOUNDARY_SECONDS)
            record = json.loads((Path(folder) / "failure.json").read_text(encoding="utf-8"))
            self.assertEqual(record["fault"], "UI_UNREADABLE")
            self.assertEqual(record["check"], "surface-unstable")

    def test_a_verified_surface_prepares_and_sends(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = self._instance(folder)
            instance.measure_surface = lambda frame: {
                "control": "arrow", "warm": 219, "composer": "empty",
                "text": "", "pane": [], "row_sha256": "row",
                # The repeat gate holds the row to the band the locator
                # measured; a reading that reaches it always carries both.
                "band": [630, 958, 1539, 1012], "input_located": True,
                "placeholder": None}
            calls = []
            instance.prepare_draft = lambda: calls.append("prepare")
            instance.send_draft = lambda: calls.append("send")
            instance.deliver_when_free(wait_seconds=20, poll=0)
            self.assertEqual(calls, ["prepare", "send"])
            receipt = json.loads((Path(folder) / "surface-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["state"], "surface-verified")


class StopCueTests(unittest.TestCase):
    """Measured 2026-11-29 22:18Z: the running-turn cue is the composer's warm
    square at (1145,1036)-(1179,1072); the old fixed patch sat inside the in-app
    browser pane, so a live turn read as idle and the watch claimed mid-turn."""

    def _frame(self, square=False):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (1800, 1131), (252, 250, 248))
        if square:
            ImageDraw.Draw(image).rectangle([1145, 1036, 1179, 1072], fill=(226, 98, 40))
        return image

    def test_a_running_turn_reads_as_busy(self):
        self.assertTrue(dispatch.Dispatch.stop_visible(self._frame(square=True)))

    def test_an_idle_composer_does_not(self):
        self.assertFalse(dispatch.Dispatch.stop_visible(self._frame(square=False)))

    def test_the_browser_pane_is_not_read_as_the_cue(self):
        """The old patch was here: a dark web page at x>=1500 must not count."""
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (1800, 1131), (252, 250, 248))
        ImageDraw.Draw(image).rectangle([1495, 1060, 1530, 1090], fill=(20, 20, 20))
        self.assertFalse(dispatch.Dispatch.stop_visible(image))


class PhaseErrorTests(unittest.TestCase):
    """#889 Codex review c.4732401948: the boundary must survive the runner."""

    def test_a_mid_turn_window_keeps_its_own_type(self):
        error = runner.phase_error(
            "deliver", "deliver-when-free: the lane was still mid-turn at the turn boundary")
        self.assertIsInstance(error, dispatch.LaneTurnBoundary)
        self.assertIn("mid-turn", str(error))

    def test_an_ordinary_failure_is_a_plain_runtime_error(self):
        error = runner.phase_error("send", "the staged text did not verify")
        self.assertIs(type(error), RuntimeError)


class ClaimGateTests(unittest.TestCase):
    """Measured 2026-11-29 22:24:43Z-22:30:37Z on 2d842398: every tick deferred the
    first launch duty (#7251861405) because the lane was in a turn, and returned
    "deferred" - so the armed duty #7263199512 was never reached."""

    def test_a_launch_duty_is_not_stopped_at_the_claim(self):
        self.assertFalse(watch.claim_defers_while_lane_turns("launch-duty"))


class SilentDriverExitTests(unittest.TestCase):
    """R5: a child that writes nothing still names itself.

    Measured 2026-11-30T01:17Z on 43e747e0: the deliver child exited nonzero
    with empty stdout and stderr one second after recording
    ``session-list-1-0``, and the result could only say "driver exited
    unsuccessfully" - an unnamed crash class riding underneath the refusal
    loop. The last audit record is the evidence a silent exit leaves, so the
    class is now named from rc + phase + that step, and filed as a receipt.
    """

    def _evidence(self, folder, steps=("select", "session-list-1-0")):
        deliver = Path(folder) / "deliver"
        deliver.mkdir(parents=True)
        (deliver / "driver.jsonl").write_text(
            "".join(json.dumps({"seq": index, "step_id": step,
                                "kind": "capture"}) + "\n"
                    for index, step in enumerate(steps)), encoding="utf-8")
        return deliver

    def test_the_last_step_is_read_from_the_childs_own_audit(self):
        with tempfile.TemporaryDirectory() as folder:
            deliver = self._evidence(folder)
            self.assertEqual(runner.last_audit_step(deliver), "session-list-1-0")

    def test_a_silent_exit_names_rc_phase_and_the_last_step(self):
        with tempfile.TemporaryDirectory() as folder:
            deliver = self._evidence(folder)
            message = runner.silent_exit_message(deliver, 1, "deliver")
            self.assertIn("driver-exit rc=1", message)
            self.assertIn("phase=deliver", message)
            self.assertIn("last_step=session-list-1-0", message)
            self.assertNotIn("driver exited unsuccessfully", message)

    def test_the_exit_receipt_records_the_silent_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            deliver = self._evidence(folder)
            runner.write_exit_receipt(deliver, 1, "deliver", "session-list-1-0")
            payload = json.loads((deliver / "driver-exit.json").read_text(
                encoding="utf-8"))
            self.assertEqual(payload["rc"], 1)
            self.assertEqual(payload["phase"], "deliver")
            self.assertEqual(payload["last_step"], "session-list-1-0")
            self.assertTrue(payload["silent"])

    def test_a_missing_audit_is_named_not_guessed(self):
        with tempfile.TemporaryDirectory() as folder:
            deliver = Path(folder) / "deliver"
            deliver.mkdir()
            self.assertIsNone(runner.last_audit_step(deliver))
            message = runner.silent_exit_message(deliver, 1, "deliver")
            self.assertIn("last_step=none", message)

    def test_an_uncaught_exception_prints_a_named_blocked_line(self):
        """The other half of R5: the child names its own uncaught class."""
        import io

        instance = Mock()
        instance.audit = Mock()
        instance.deliver_when_free.side_effect = AttributeError("no attribute 'x'")
        with tempfile.TemporaryDirectory() as folder:
            argv = ["dispatch", "--evidence", folder, "--phase", "deliver",
                    "--thread", dispatch.THREAD]
            buffer = io.StringIO()
            with patch.object(dispatch, "Dispatch", return_value=instance), \
                    patch.object(sys, "argv", argv), \
                    patch.dict(os.environ, {"TYPESAFE_API_KEY": "test-key"}), \
                    contextlib.redirect_stdout(buffer):
                code = dispatch.main()
        self.assertEqual(code, 2)
        self.assertIn("BLOCKED: uncaught AttributeError", buffer.getvalue())


class RunnerLeaseTests(unittest.TestCase):
    """R3: the runner executes inside the watch's lease, never a second one.

    Census 2026-11-30 (#295 c.7266405738): restart 11 acks/10 parks and watch
    16 acks/8 parks for the same duties. The store lease is the one authority;
    the runner reads it and refuses a terminal hold or a foreign live lease.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {
            "HARNESS_DRIVER_STATE_DIR": str(Path(self._tmp.name) / "state"),
            "HARNESS_DRIVER_WATCH_DIR": self._tmp.name}, clear=False)
        self._env.start()
        self.store = runner.driver_state_store.Store(
            root=Path(self._tmp.name) / "state", sha="a" * 40)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_the_same_dispatchs_lease_is_its_own(self):
        self.store.claim("dyn-77-abc", dispatch=77, thread="abc")
        ok, why = runner.store_claim_state("dyn-77-abc", 77)
        self.assertTrue(ok, why)

    def test_a_foreign_live_lease_refuses(self):
        self.store.claim("dyn-77-abc", dispatch=1, thread="abc")
        ok, why = runner.store_claim_state("dyn-77-abc", 2)
        self.assertFalse(ok)
        self.assertIn("live claim", why)

    def test_a_terminal_hold_refuses(self):
        self.store.hold("dyn-77-abc", "refused", fingerprint="ui-unreadable:x",
                        attempts=5, cap=5, dispatch=77, thread="abc")
        ok, why = runner.store_claim_state("dyn-77-abc", 77)
        self.assertFalse(ok)
        self.assertIn("terminal HELD", why)


class PinFreezeTests(unittest.TestCase):
    """R4: the pin only moves at a duty boundary."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {
            "HARNESS_DRIVER_STATE_DIR": str(Path(self._tmp.name) / "state"),
            "HARNESS_DRIVER_WATCH_DIR": self._tmp.name}, clear=False)
        self._env.start()
        self.store = watch.driver_state_store.Store(
            root=Path(self._tmp.name) / "state", sha="a" * 40)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_no_lease_is_the_boundary(self):
        self.assertFalse(watch.deploy_frozen(exclude=""))

    def test_another_live_lease_freezes_the_deploy(self):
        self.store.claim("dyn-1-a", dispatch=1, thread="a")
        self.assertTrue(watch.deploy_frozen(exclude="dyn-2-b"))
        self.assertFalse(watch.deploy_frozen(exclude="dyn-1-a"))


class FilingCircuitBreakerTests(unittest.TestCase):
    """R6: an identical filing inside the hour is the same state, not news."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {
            "HARNESS_DRIVER_WATCH_DIR": self._tmp.name}, clear=False)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_an_identical_filing_inside_the_hour_is_suppressed(self):
        with patch.object(watch, "post_queue_comment",
                          return_value={"html_url": "x"}) as post, \
                patch.object(watch, "_clear_comments_etag"):
            watch.issue_comment("the same filing")
            watch.issue_comment("the same filing")
        self.assertEqual(post.call_count, 1)
        suppressed = Path(self._tmp.name, "filed-suppressed.jsonl")
        self.assertTrue(suppressed.exists())

    def test_a_distinct_filing_still_posts(self):
        with patch.object(watch, "post_queue_comment",
                          return_value={"html_url": "x"}) as post, \
                patch.object(watch, "_clear_comments_etag"):
            watch.issue_comment("one state")
            watch.issue_comment("another state")
        self.assertEqual(post.call_count, 2)

    def test_the_ledger_expires_after_the_window(self):
        watch.record_filing("filing", now=datetime(2026, 11, 30, 1, 0, 0,
                                                    tzinfo=timezone.utc))
        later = datetime(2026, 11, 30, 2, 30, 0, tzinfo=timezone.utc)
        self.assertFalse(watch.filed_recently("filing", now=later))


class ClaimGateRemainderTests(unittest.TestCase):
    """The rest of the claim gate's contract (see ClaimGateTests above)."""

    def test_a_restart_still_waits_for_the_lane(self):
        self.assertTrue(watch.claim_defers_while_lane_turns("restart"))

    def test_other_kinds_keep_their_existing_path(self):
        self.assertFalse(watch.claim_defers_while_lane_turns("launch"))


class RetryMarkerTests(unittest.TestCase):
    """The retry gate must agree with the checkpoint it reads."""

    def test_armed_locally_when_the_marker_file_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            watch._write_local(state, "retry-dyn-1-abc.json", {"armed_at": "2026-11-29T10:15:40Z"})
            self.assertTrue(watch._retry_armed(state, "dyn-1-abc", set()))
            self.assertEqual(
                json.loads((state / "retry-dyn-1-abc.json").read_text(encoding="utf-8"))["armed_at"],
                "2026-11-29T10:15:40Z")

    def test_a_finished_attempt_is_parked_so_the_next_one_starts_clean(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            out = state / "dyn-1-abc"
            (out / "search").mkdir(parents=True)
            (out / "prompt.txt").write_text("steer", encoding="utf-8")
            moved = watch._rotate_attempt(out, state, "dyn-1-abc")
            self.assertIsNotNone(moved)
            self.assertFalse(out.exists())
            self.assertTrue((moved / "search").is_dir())
            self.assertEqual((moved / "prompt.txt").read_text(encoding="utf-8"), "steer")

    def test_armed_from_the_ledger_even_when_the_local_copy_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(watch._retry_armed(Path(folder), "dyn-1-abc",
                                               {"retry-dyn-1-abc.json"}))
            self.assertFalse(watch._retry_armed(Path(folder), "dyn-1-abc", set()))


class RegistryPinTests(unittest.TestCase):
    """G7-2: the registry the pin reads carries every registered lane."""

    def test_every_ledger_prompt_is_present_with_its_ledger_bytes(self):
        repo_root = Path(watch.__file__).resolve().parent.parent
        root = repo_root / "dispatch" / "laptop-driver" / "standing-prompts"
        expected = {
            # Every registered prompt is pinned: the ten rows of the #960 table
            # cannot drift without this test failing.
            # Gate Three canon batch (2026-12-05): every active registry file's
            # canon line advanced to 60ac8437..., so each digest moved with it.
            # lane-1.md already carried the adopted sha and is byte-identical.
            "lane-1.md": "0e37f30b5584401093f4befe12b65dbb180f951a1af0f5451e67df990d97888f",
            "scm-lane-a.md": "b026efa1fe3d3cfb23009c9f6ddf2bbe9973dacdbbddb585ee8dc37d39e0c24a",
            "scm-lane-b.md": "1d6e20a2d5c2c6438a43813182d23ec60a9fe62f96e1c29485e8f752a169b16b",
            "lane-2.md": "1e1becd4a9580e34bd18fcd6af5393b6670b6ace1046df6dcae9906f5dbbd2cf",
            "harness-audit.md": "2256ad5f40bc24040970d63115d29f8038cfde4bf32a72daf69f0d5e7b3aa63f",
            "audit-workspace.md": "35e26f959d0352575f3ae9fde2eaba1a3330b918f5bc72d499a042bd2e53e33b",
            "bigenergyco.md": "cda7df8e5a501b508b204b540b32230b73925a9184ba9417fb00d7a0eb747bc7",
            "bigenergyco-full-burndown.md": "071db563a1dac383d7582d52cd27fcfd1b11cd02e58e9a8fc73900537364abde",
            "driver-fixes-verify.md": "83a84b07c1c7190a32c73d7d68a028ba9035d1410f94c7cdacc2607b47137b40",
            "driver-manager-unification.md": "8e9f7a0431d41f7a44698f16c5aca2823912161bb70334d4021c492a7c7f0a3d",
        }
        for name in ("lane-2.md", "scm-lane-b.md", "harness-audit.md",
                     "audit-workspace.md", "bigenergyco.md", "driver-fixes-verify.md",
                     "driver-manager-unification.md", "bigenergyco-full-burndown.md"):
            self.assertTrue((root / name).is_file(), name)
        for name, digest in expected.items():
            # Line endings are a platform fact: the blob is LF, a Windows
            # checkout is CRLF. Compare the normalized bytes.
            data = (root / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)

    def test_the_lane_1_migration_record_keeps_its_admitted_bytes(self):
        """The prompt was edited; its admitted 2026-11-22 bytes were not.

        ``history/`` sits outside the registry loader's ``*.md`` glob, so the
        archive cannot be resolved as a lane prompt; it exists only so the
        digest the ledger recorded still verifies after a text change.
        """
        repo_root = Path(watch.__file__).resolve().parent.parent
        root = repo_root / "dispatch" / "laptop-driver" / "standing-prompts"
        archived = root / "history" / "lane-1-2026-11-22.md"
        self.assertTrue(archived.is_file())
        data = archived.read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "173aafce5b7e69f6f0898a4839ec8b268710bb3ec7eaa0bdd16dac76eda9fa8c")
        # The 2026-12-03 cure replaced the check-in steer with the standing
        # mission text; the steer's admitted bytes are archived the same way,
        # verifying against the digest the pin carried until this change.
        archived_steer = root / "history" / "lane-1-2026-12-03.md"
        self.assertTrue(archived_steer.is_file())
        data = archived_steer.read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "468a26d8aab122e7acbf7448a56faa2be2411a5c3936668b5501e674d7af70f3")
        # Registration and installed-runtime parity: the installer copies the
        # published bytes into the pinned home, and the parser resolves those
        # exact bytes. The archive is not a registration.
        import tempfile
        from scripts import driver_runtime_home, standing_prompts
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            driver_runtime_home.copy_registry(root, home)
            resolved = standing_prompts.resolve(home, "lane-1")
            self.assertEqual(
                hashlib.sha256(resolved["text"].encode("utf-8")
                               .replace(b"\r\n", b"\n")).hexdigest(),
                "0e37f30b5584401093f4befe12b65dbb180f951a1af0f5451e67df990d97888f")
            self.assertNotIn("lane-1-2026-11-22", standing_prompts.registered(home))
            self.assertNotIn("lane-1-2026-12-03", standing_prompts.registered(home))


if __name__ == "__main__":
    unittest.main()
